"""The tutoring agent.

One problem goes through three roles, each a separate model call with its own
prompt file in prompts/:

  reader  (optional)  photo -> problem text. The student checks it before starting.
  solver  (hidden)    works the whole problem once with the strong model and writes
                      a reference solution the student never sees.
  draft   (hidden)    the fast model's short solution, started at the same moment.
                      The tutor uses it until the solver's full solution arrives,
                      so the student is not kept waiting for the strong model.
  tutor   (visible)   every turn. Reads the conversation plus the reference solution
                      and makes one small move: a question, a check of the student's
                      step, or a hint at the requested level.

The solver is what lets the tutor judge a student's step against a worked answer
rather than improvising the mathematics mid-conversation. Prompt files are re-read
on every call, so they can be edited while the server is running.
"""
from __future__ import annotations

import copy
import re
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from . import notebook
from .config import Settings, estimate_cost_usd
from .llm import DeepSeek, LLMError
from .store import Session, Store

# The tutor ends its message with this when the student has reached the answer.
# The server strips it out; the student never sees it.
MARKER = "[[SOLVED]]"

OPENING = (
    "题目收到了。先别急着要答案，说说看：你现在想到了什么，或者卡在了哪一步？\n\n"
    "完全没思路也没关系，直接告诉我，或者点下面的「给点提示」。"
)

SECTION_NAMES = ("模块", "考点", "难度", "题目问题", "思路", "解答", "答案", "易错点", "检验", "图像", "把握")
FIGURE_KEYWORDS = ("范围", "函数", "曲线", "点", "线段")
# The models sometimes name the shape instead of writing 曲线; an equation after it is enough.
FIGURE_SYNONYMS = ("圆", "椭圆", "双曲线", "抛物线", "直线", "方程")
_DERIVED_RE = re.compile(r"^解[\s:：]*")
_SECTION_RE = re.compile(r"^\s*【(" + "|".join(SECTION_NAMES) + r")】", re.M)
_REVIEW_RE = re.compile(r"^\s*【(卡点|错因|建议)】(.*)$", re.M)
_SCORE_RE = re.compile(r"估分\**\s*[:：]\s*\**\s*(\d+(?:\.\d+)?)\s*/\s*(?:满分\s*)?(\d+(?:\.\d+)?)")

GRADE_OPENING = "把你的完整解答拍照或打字发上来。我按高考阅卷的方式逐步批改，告诉你每个得分点拿到没有，再给一个估分。"

MAX_PROBLEM_CHARS = 6000
MAX_MESSAGE_CHARS = 4000
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_PREFIXES = ("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,", "data:image/gif;base64,")
# LLMError codes that mean "the key is the problem", not the model or the network.
KEY_FAILURES = ("key_required", "key_invalid", "balance")


def parse_solution(text: str) -> Dict[str, str]:
    """Split the solver's output into its 【…】 sections."""
    sections: Dict[str, str] = {}
    matches = list(_SECTION_RE.finditer(text))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        sections.setdefault(match.group(1), text[match.end():end].strip())
    return sections


def parse_score(text: str) -> Optional[Dict[str, float]]:
    """Read "估分：10 / 13" out of a marking reply."""
    match = _SCORE_RE.search(text)
    if not match:
        return None
    got, full = float(match.group(1)), float(match.group(2))
    return {"got": min(got, full), "full": full} if full > 0 else None


def figure_lines(text: str, include_derived: bool) -> List[str]:
    """Keep only well-formed plotting instructions. Lines marked 解 describe things
    found by solving; they are left out unless include_derived is true."""
    lines: List[str] = []
    for raw in text.splitlines():
        line = " ".join(raw.replace("\u3000", " ").split())
        derived = bool(_DERIVED_RE.match(line))
        body = _DERIVED_RE.sub("", line) if derived else line
        head, _, tail = body.partition(" ")
        if head in FIGURE_SYNONYMS and "=" in tail:
            body = "曲线 " + tail
        elif head not in FIGURE_KEYWORDS or not tail or len(body) > 200:
            continue
        if derived and not include_derived:
            continue
        lines.append(("解 " if derived else "") + body)
        if len(lines) >= 40:
            break
    return lines


def safe_length(text: str) -> int:
    """How much of a partly streamed reply can be shown without leaking the marker."""
    found = text.find(MARKER)
    if found != -1:
        return found
    for k in range(min(len(MARKER) - 1, len(text)), 0, -1):
        if text.endswith(MARKER[:k]):
            return len(text) - k
    return len(text)


def _event(name: str, **data: Any) -> Dict[str, Any]:
    return {"event": name, "data": data}


class Agent:
    def __init__(self, settings: Settings, store: Store, llm: DeepSeek) -> None:
        self.settings = settings
        self.store = store
        self.llm = llm
        self._solving: Set[Tuple[str, str]] = set()
        self._solving_guard = threading.Lock()

    def with_llm(self, llm: DeepSeek) -> "Agent":
        """This agent, talking to the model through another client.

        Free mode uses it once per request, with a client that carries the student's
        own key. The twin shares the store and the record of work in progress, and
        the background work it starts keeps using the same key.
        """
        twin = copy.copy(self)
        twin.llm = llm
        return twin

    def _prompt(self, name: str) -> str:
        return (self.settings.prompts_dir / (name + ".md")).read_text(encoding="utf-8").strip()

    # ------------------------------------------------------------------ reader

    def transcribe(self, data_url: str, kind: str) -> str:
        """Turn a photo of a problem (kind="problem") or of handwritten work (kind="work") into text."""
        if not isinstance(data_url, str) or not data_url.startswith(IMAGE_PREFIXES):
            raise LLMError("只支持 JPG、PNG、WebP、GIF 图片。")
        if len(data_url) * 3 // 4 > MAX_IMAGE_BYTES:
            raise LLMError("图片太大了，请裁剪后再试。")
        prompt = self._prompt("reader_work" if kind == "work" else "reader_problem")
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }]
        text = self.llm.complete(messages, self.settings.vision_model, thinking=False)
        if not text or text.startswith("〔未识别"):
            what = "解题步骤" if kind == "work" else "题目"
            raise LLMError("没有在图片里认出%s。请换一张更清晰的照片，或者直接打字。" % what)
        return text

    # ------------------------------------------------------------------ solver

    def start(self, student_id: str, problem: str, mode: str = "guide",
              redo_of: str = "", practice_point: str = "") -> Session:
        """Open a session. mode "guide" leads the student step by step; mode "answer"
        is for a student who wants the answer now (the browser asks for it right away).
        redo_of names an earlier session whose problem the student is doing again."""
        root = ""
        if redo_of:
            original = self.store.get(redo_of)
            if original is None or original.student_id != student_id:
                raise LLMError("找不到要重做的那道题。")
            problem = original.problem
            root = original.redo_of or original.id
        problem = (problem or "").strip()
        if len(problem) < 4:
            raise LLMError("题目太短了，请把题目写完整。")
        if len(problem) > MAX_PROBLEM_CHARS:
            raise LLMError("题目太长了，请只发一道题。")
        session = self.store.create(student_id, problem, mode)
        session.redo_of = root
        session.practice_point = (practice_point or "").strip()[:60]
        if mode == "answer":
            # The answer is written straight away by the fast model, so a separate
            # draft would only duplicate it.
            session.draft_status = "skipped"
        elif mode == "grade":
            session.messages.append({"role": "user", "content": "老师，请批改我这道题的解答。", "kind": "start"})
            session.messages.append({"role": "assistant", "content": GRADE_OPENING, "kind": "opening"})
        else:
            # The opening line is fixed text, so the student gets an instant reply
            # while the solver is still working in the background.
            session.messages.append({"role": "user", "content": "老师，我想请你带我做这道题。", "kind": "start"})
            session.messages.append({"role": "assistant", "content": OPENING, "kind": "opening"})
        self.store.save(session)
        self.ensure_solver(session)
        return session

    def ensure_solver(self, session: Session) -> None:
        """Start the solver and the draft for this session unless they have run or are running."""
        if session.solution_status == "failed" and session.solution_meta.get("code") in KEY_FAILURES:
            # The solver was turned away over the key (none, wrong, or out of money).
            # The request now in hand may carry one that works, so it gets another go.
            session.solution_status = "pending"
            session.solution_meta = {}
            if session.draft_status == "failed":
                session.draft_status = "pending"
            self.store.solution_event(session.id).clear()
            self.store.reference_event(session.id).clear()
        if session.solution_status != "pending":
            if session.draft_status == "pending":
                session.draft_status = "skipped"
            self.store.solution_event(session.id).set()
            self.store.reference_event(session.id).set()
            return
        if session.draft_status == "pending" and not self.settings.draft_enabled:
            session.draft_status = "skipped"
        if session.draft_status == "ready":
            self.store.reference_event(session.id).set()
        with self._solving_guard:
            start_full = ("full", session.id) not in self._solving
            start_draft = session.draft_status == "pending" and ("draft", session.id) not in self._solving
            if start_full:
                self._solving.add(("full", session.id))
            if start_draft:
                self._solving.add(("draft", session.id))
        if start_full:
            threading.Thread(target=self._solve, args=(session,), daemon=True).start()
        if start_draft:
            threading.Thread(target=self._draft, args=(session,), daemon=True).start()

    def _request_figure(self, session: Session) -> None:
        """Start the quick figure description, once, for a student who asked to see the figure."""
        if session.figure_status not in ("idle", "pending"):
            return
        with self._solving_guard:
            if ("figure", session.id) in self._solving:
                return
            self._solving.add(("figure", session.id))
        session.figure_status = "pending"
        threading.Thread(target=self._figure, args=(session,), daemon=True).start()

    def _figure(self, session: Session) -> None:
        """Ask the fast model what the problem itself gives that is worth drawing."""
        usage: Dict[str, int] = {}
        try:
            text = self.llm.complete(
                [
                    {"role": "system", "content": self._prompt("figure")},
                    {"role": "user", "content": session.problem},
                ],
                self.settings.tutor_model, thinking=True, effort="low", usage=usage,
            )
            lines = figure_lines(text, include_derived=False)
            session.figure_text = "\n".join(lines)
            session.figure_status = "ready" if lines else "none"
        except LLMError as err:
            # A key problem is the student's to fix, after which they can ask again.
            session.figure_status = "idle" if err.code in KEY_FAILURES else "failed"
        except Exception:
            session.figure_status = "failed"
        finally:
            session.add_usage(self.settings.tutor_model, usage)
            self.store.save(session)
            with self._solving_guard:
                self._solving.discard(("figure", session.id))

    def figure(self, session: Session, want: bool = False) -> Dict[str, Any]:
        """Plotting instructions for the page to draw. want=True means the student has
        asked to see the figure; nothing is prepared for a student who has not.

        While a problem is unfinished the figure comes only from the quick description,
        which the fast model is told to limit to what the problem itself gives. The
        solver's description also contains what solving found (extrema, intersections),
        and it does not always mark those, so it is used only once the problem is
        finished. That way the figure cannot give the answer away.

        status: ready | pending | none (this problem has nothing to draw) | off.
        "final" tells the page it can stop asking."""
        if not self.settings.figure_enabled:
            return {"status": "off", "lines": [], "source": "", "final": True}
        self.ensure_solver(session)
        finished = session.finished()
        lines: List[str] = []
        source = ""
        if finished and session.solution_status == "ready":
            lines = figure_lines(session.solution_meta.get("图像", ""), include_derived=True)
            source = "solver" if lines else ""
        if want and not lines and not (finished and session.solution_status == "ready"):
            self._request_figure(session)
        if not lines and session.figure_status == "ready":
            lines = figure_lines(session.figure_text, include_derived=False)
            source = "quick"
        waiting = session.figure_status == "pending" or (finished and session.solution_status == "pending")
        return {
            "status": "ready" if lines else ("pending" if waiting else "none"),
            "lines": lines,
            "source": source,
            "final": not waiting,
        }

    def _draft(self, session: Session) -> None:
        started = time.time()
        usage: Dict[str, int] = {}
        try:
            text = self.llm.complete(
                [
                    {"role": "system", "content": self._prompt("draft")},
                    {"role": "user", "content": session.problem},
                ],
                self.settings.draft_model,
                thinking=True,
                effort=self.settings.draft_effort,
                usage=usage,
            )
            session.draft_text = text
            session.draft_status = "ready" if text else "failed"
        except Exception:  # the draft is a convenience; the solver is still on its way
            session.draft_status = "failed"
        finally:
            session.draft_seconds = round(time.time() - started, 1)
            session.add_usage(self.settings.draft_model, usage)
            self.store.save(session)
            with self._solving_guard:
                self._solving.discard(("draft", session.id))
            if session.draft_status == "ready" or session.solution_status != "pending":
                self.store.reference_event(session.id).set()

    def solve_text(self, problem: str, usage: Optional[Dict[str, int]] = None) -> str:
        """Run the solver on a problem and return its raw 【…】 formatted solution."""
        text = self.llm.complete(
            [
                {"role": "system", "content": self._prompt("solver")},
                {"role": "user", "content": problem},
            ],
            self.settings.solver_model,
            thinking=True,
            effort=self.settings.solver_effort,
            usage=usage,
        )
        if not text:
            raise LLMError("解题模型没有返回内容。")
        return text

    def _solve(self, session: Session) -> None:
        started = time.time()
        usage: Dict[str, int] = {}
        try:
            text = self.solve_text(session.problem, usage)
            session.solution_text = text
            session.solution_meta = parse_solution(text)
            session.solution_status = "ready"
        except LLMError as err:
            session.solution_status = "failed"
            session.solution_meta = {"error": err.message_zh, "detail": err.detail, "code": err.code}
        except Exception as err:  # never leave the session stuck on "pending"
            session.solution_status = "failed"
            session.solution_meta = {"error": repr(err)}
        finally:
            session.solution_seconds = round(time.time() - started, 1)
            session.add_usage(self.settings.solver_model, usage)
            self.store.save(session)
            with self._solving_guard:
                self._solving.discard(("full", session.id))
            self.store.solution_event(session.id).set()
            if session.solution_status == "ready" or session.draft_status != "pending":
                self.store.reference_event(session.id).set()

    # ------------------------------------------------------------------- tutor

    def _tutor_messages(self, session: Session) -> Tuple[List[Dict[str, str]], str]:
        """The conversation to send, and which reference it carries: "full", "draft" or "none"."""
        kind = "none"
        if session.solution_status == "ready":
            kind = "full"
            reference = session.solution_text
            meta = session.solution_meta
            if meta.get("把握", "").startswith("低"):
                reference += "\n\n（注意：写这份参考解答的老师对答案把握不高。请你自己逐步验算，不要完全依赖它。）"
            issue = meta.get("题目问题", "")
            if issue and not issue.startswith("无"):
                reference += "\n\n（注意：参考解答指出题目可能有问题，见【题目问题】。请先向学生核对题目，再开始引导。）"
        elif session.draft_status == "ready":
            kind = "draft"
            reference = session.draft_text + (
                "\n\n（注意：这只是一份快速写出的解答草稿，完整解答还没写好，草稿可能有错。"
                "判断学生的步骤时请自己验算；拿不准时宁可多问一句，不要轻易说学生错。）"
            )
        else:
            reference = "（参考解答暂时不可用。请你自己仔细推导和验算每一步；拿不准时，宁可多问学生一句。）"

        # Fixed instructions first, per-problem material after: DeepSeek caches
        # repeated prompt prefixes, so later turns pay the cache-hit price for all of it.
        system = self._prompt("tutor") + "\n\n---\n\n【题目】\n" + session.problem + "\n\n【参考解答】\n" + reference
        messages = [{"role": "system", "content": system}]
        messages.extend({"role": m["role"], "content": m["content"]} for m in session.messages)
        return messages, kind

    def chat(self, session: Session, action: str, text: str = "") -> Iterator[Dict[str, Any]]:
        """One request from the browser. Yields events: state, status, delta, verdict, done, error.

        action: "say" (the student wrote something), "hint", "reveal" (give the
        answer now), "summary", "grade" (mark the student's full written solution),
        or "verify" (check an answer that was given before the solver had finished).
        """
        if action == "verify":
            yield from self._verify(session)
        elif action in ("say", "hint", "reveal", "summary", "grade"):
            yield from self._locked_turn(session, action, text)
        else:
            yield _event("error", message="未知操作。")

    def _locked_turn(self, session: Session, action: str, text: str = "", patience: float = 0.0) -> Iterator[Dict[str, Any]]:
        """Run one tutor turn while holding the session's turn lock, so turns never interleave."""
        lock = self.store.turn_lock(session.id)
        acquired = lock.acquire(timeout=patience) if patience else lock.acquire(blocking=False)
        if not acquired:
            yield _event("error", message="上一条回复还没结束，请稍等。")
            return
        try:
            yield from self._turn(session, action, text)
        finally:
            lock.release()

    def _turn(self, session: Session, action: str, text: str) -> Iterator[Dict[str, Any]]:
        snapshot = (len(session.messages), session.hint_level, session.hints_used,
                    session.student_turns, session.revealed, session.answer_check)
        committed = False
        try:
            # 1. Record what the student did.
            level = 0
            if action == "say":
                content = (text or "").strip()
                if not content:
                    yield _event("error", message="先写点什么再发送。")
                    return
                if len(content) > MAX_MESSAGE_CHARS:
                    yield _event("error", message="这条消息太长了，请分几次发。")
                    return
                session.student_turns += 1
                session.hint_level = 0  # the student moved, so the hint ladder starts over
            elif action == "hint":
                session.hint_level = min(session.hint_level + 1, 3)
                session.hints_used += 1
                level = session.hint_level
                content = "〔提示 %d〕" % level
            elif action == "reveal":
                if not session.can_reveal():
                    yield _event("error", message="先自己试一步，或者用两次提示，再看答案。")
                    return
                session.revealed = True
                content = "〔完整解答〕"
            elif action == "summary":
                if not session.finished():
                    yield _event("error", message="做完这道题之后才能看方法总结。")
                    return
                content = "〔方法总结〕"
            elif action == "grade":
                written = (text or "").strip()
                if not written:
                    yield _event("error", message="先把完整解答写上来，或者拍照。")
                    return
                if len(written) > MAX_PROBLEM_CHARS:
                    yield _event("error", message="这份解答太长了，请只交一道题的解答。")
                    return
                session.student_turns += 1
                content = "〔批改〕\n" + written
            elif action == "correct":  # internal: only _verify asks for this
                if session.answer_check not in ("pending", "unavailable"):
                    yield _event("done", content="", **session.state())
                    return
                content = "〔核对更正〕"
            else:
                yield _event("error", message="未知操作。")
                return

            session.messages.append({"role": "user", "content": content, "kind": action, "level": level})
            yield _event("state", **session.state())

            # 2. A step or a hint waits a few seconds for something to check against
            #    (usually the draft). The answer never waits: it uses whatever exists.
            #    Marking holds out for the solver's solution: marks need a careful standard.
            self.ensure_solver(session)
            ready, limit, waiting = None, 0, ""
            if action == "grade":
                ready, limit, waiting = self.store.solution_event(session.id), self.settings.grade_wait_seconds, "老师正在准备评分标准…"
            elif action in ("say", "hint"):
                ready, limit, waiting = self.store.reference_event(session.id), self.settings.reference_wait_seconds, "老师正在演算这道题…"
            waited = 0
            while ready is not None and waited < limit and not ready.wait(timeout=1.0):
                waited += 1
                yield _event("status", text=waiting)
            messages, reference = self._tutor_messages(session)

            # 3. Ask the tutor model and pass its words on as they arrive.
            if action == "grade":
                thinking, effort = True, self.settings.grade_effort
            elif reference == "full":
                thinking, effort = self.settings.tutor_thinking, self.settings.tutor_effort
            elif action == "reveal":  # the fast model has to work the answer out itself
                thinking, effort = True, self.settings.answer_effort
            elif reference == "draft":
                thinking, effort = self.settings.tutor_thinking, self.settings.tutor_effort
            else:
                thinking, effort = True, "high"
            usage: Dict[str, int] = {}
            full = ""
            shown = 0
            announced = False
            for kind, piece in self.llm.stream(messages, self.settings.tutor_model, thinking, effort, usage):
                if kind == "reasoning":
                    if not announced:
                        announced = True
                        yield _event("status", text="老师在想…")
                    continue
                full += piece
                upto = safe_length(full)
                if upto > shown:
                    yield _event("delta", text=full[shown:upto])
                    shown = upto

            solved_now = MARKER in full
            clean = full.replace(MARKER, "").strip()
            if not clean:
                raise LLMError("老师这次没有回复内容，请再发一次。")

            # 4. Save the turn.
            session.messages.append({"role": "assistant", "content": clean, "kind": action, "level": level, "ref": reference})
            if solved_now and action in ("say", "hint"):
                session.solved = True
            if action == "reveal":
                # Written from the solver's own solution: nothing left to check.
                # Otherwise the browser follows up with "verify".
                session.answer_check = "full" if reference == "full" else "pending"
            elif action == "correct":
                session.answer_check = "corrected"
            elif action == "grade":
                score = parse_score(clean)
                if score:
                    session.score = score
                    if score["got"] >= score["full"]:
                        session.solved = True  # full marks on their own written solution
            session.add_usage(self.settings.tutor_model, usage)
            self.store.save(session)
            committed = True
            self._maybe_diagnose(session)
            yield _event("done", content=clean, **session.state())
        except LLMError as err:
            yield _event("error", message=err.message_zh, code=err.code)
        finally:
            if not committed:
                # Undo the half-finished turn (model error, or the student closed the
                # page mid-reply) so the conversation never has two student turns in a row.
                del session.messages[snapshot[0]:]
                (session.hint_level, session.hints_used, session.student_turns,
                 session.revealed, session.answer_check) = snapshot[1:]
                self.store.save(session)

    def _verify(self, session: Session) -> Iterator[Dict[str, Any]]:
        """Second opinion on an answer that was given before the solver had finished.

        Waits for the solver's own solution, asks a judge whether the two agree, and
        if they do not, has the tutor write a corrected solution from the solver's.
        The turn lock is taken only for that correction, so the student can keep
        talking while the check is running.
        """
        # "unavailable" means an earlier check gave up waiting; the solver may have finished since.
        if session.answer_check not in ("pending", "unavailable"):
            yield _event("done", content="", **session.state())
            return
        self.ensure_solver(session)
        ready = self.store.solution_event(session.id)
        waited = 0
        while waited < self.settings.verify_wait_seconds and not ready.wait(timeout=1.0):
            waited += 1
            yield _event("status", text="第二位老师正在独立核对答案…")

        given = next((m["content"] for m in reversed(session.messages)
                      if m["role"] == "assistant" and m.get("kind") == "reveal"), "")
        result = "unavailable"
        if session.solution_status == "ready" and given:
            standard = session.solution_meta.get("答案") or session.solution_text[-800:]
            usage: Dict[str, int] = {}
            try:
                verdict = self.llm.complete(
                    [
                        {"role": "system", "content": self._prompt("judge")},
                        {"role": "user", "content": "【题目】\n%s\n\n【标准答案】\n%s\n\n【待判答案】\n%s" % (session.problem, standard, given)},
                    ],
                    self.settings.tutor_model, thinking=True, effort="low", usage=usage,
                )
                session.add_usage(self.settings.tutor_model, usage)
                first_line = verdict.splitlines()[0] if verdict else ""
                if "不一致" in first_line:
                    result = "mismatch"
                elif "一致" in first_line:
                    result = "passed"
            except LLMError:
                pass

        if session.answer_check not in ("pending", "unavailable"):  # another request settled it meanwhile
            yield _event("done", content="", **session.state())
            return
        if result == "mismatch":
            yield _event("verdict", result="mismatch")
            yield from self._locked_turn(session, "correct", patience=120.0)
            return
        session.answer_check = result
        self.store.save(session)
        yield _event("done", content="", **session.state())

    # ---------------------------------------------------------------- 错题本

    def _maybe_diagnose(self, session: Session) -> None:
        """Once a problem is finished, write its 错题本 note in the background."""
        if not (session.finished() or session.score) or session.review_status != "none":
            return
        if session.student_turns == 0:
            session.review_status = "skipped"  # the student wrote nothing, so there is nothing to diagnose
            self.store.save(session)
            return
        session.review_status = "pending"
        threading.Thread(target=self._diagnose, args=(session,), daemon=True).start()

    def _diagnose(self, session: Session) -> None:
        usage: Dict[str, int] = {}
        try:
            lines = []
            for m in session.messages:
                if m.get("kind") == "start":
                    continue
                lines.append(("学生：" if m["role"] == "user" else "老师：") + m["content"])
            reference = session.solution_text or session.draft_text or "（暂无）"
            material = "【题目】\n%s\n\n【参考解答】\n%s\n\n【辅导过程】\n%s" % (session.problem, reference, "\n".join(lines))
            text = self.llm.complete(
                [
                    {"role": "system", "content": self._prompt("diagnose")},
                    {"role": "user", "content": material},
                ],
                self.settings.tutor_model, thinking=True, effort="low", usage=usage,
            )
            review = {name: value.strip() for name, value in _REVIEW_RE.findall(text)}
            session.review = review
            session.review_status = "ready" if review else "failed"
        except Exception:
            session.review_status = "failed"
        finally:
            session.add_usage(self.settings.tutor_model, usage)
            self.store.save(session)

    def notebook(self, student_id: str) -> Dict[str, Any]:
        entries = self.store.list_for_student(student_id, limit=None)
        return notebook.summarize(entries, self.settings.review_intervals)

    def practice(self, student_id: str, point: str = "") -> Dict[str, str]:
        """Write a new problem aimed at one of the student's weak points."""
        entries = self.store.list_for_student(student_id, limit=None)
        weak = notebook.weak_points(entries, limit=50)
        chosen = next((row for row in weak if row["point"] == point), None) if point else (weak[0] if weak else None)
        if chosen is None:
            raise LLMError("错题本里还没有薄弱考点。先做几道题，这里才知道该练什么。")
        related = [e for e in entries if chosen["point"] in notebook.split_points(e["points"])]
        seen = "\n\n".join("- " + e["title"] for e in related[:3]) or "（无）"
        causes = "；".join(sorted({e["review"].get("卡点", "") for e in related if e["review"].get("卡点", "") not in ("", "无")})) or "（无记录）"
        material = "【考点】%s\n【模块】%s\n【难度】%s\n【学生的错因】%s\n【学生做过的同考点题目】\n%s" % (
            chosen["point"], chosen["module"] or "（未知）", chosen["difficulty"] or "中档", causes, seen)
        text = self.llm.complete(
            [
                {"role": "system", "content": self._prompt("practice")},
                {"role": "user", "content": material},
            ],
            self.settings.tutor_model, thinking=True, effort="high",
        )
        if not text:
            raise LLMError("练习题没有生成出来，请再试一次。")
        return {"problem": text, "point": chosen["point"]}

    # ----------------------------------------------------------------- variant

    def variant(self, session: Session) -> str:
        """Write a follow-up problem that tests the same idea."""
        if not session.finished():
            raise LLMError("先把这道题做完，再做变式题。")
        usage: Dict[str, int] = {}
        material = "【原题】\n" + session.problem + "\n\n【原题解答】\n" + (session.solution_text or "（暂无）")
        text = self.llm.complete(
            [
                {"role": "system", "content": self._prompt("variant")},
                {"role": "user", "content": material},
            ],
            self.settings.solver_model,
            thinking=True,
            effort=self.settings.solver_effort,
            usage=usage,
        )
        session.add_usage(self.settings.solver_model, usage)
        self.store.save(session)
        if not text:
            raise LLMError("变式题没有生成出来，请再试一次。")
        return text

    # ------------------------------------------------------------------- debug

    def debug(self, session: Session) -> Dict[str, Any]:
        """Everything behind the curtain, for the developer (server started with --debug)."""
        return {
            "problem": session.problem,
            "solution_status": session.solution_status,
            "solution_seconds": session.solution_seconds,
            "solution_meta": session.solution_meta,
            "solution_text": session.solution_text,
            "draft_status": session.draft_status,
            "draft_seconds": session.draft_seconds,
            "draft_text": session.draft_text,
            "figure_status": session.figure_status,
            "figure_text": session.figure_text,
            "review_status": session.review_status,
            "review": session.review,
            "messages": session.messages,
            "usage": session.usage,
            "estimated_cost_usd_offpeak": estimate_cost_usd(session.usage),
        }
