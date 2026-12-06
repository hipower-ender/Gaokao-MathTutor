"""Sessions: one per problem a student works on.

Each session is kept in memory and written to data/sessions/<id>.json after
every change, so transcripts survive a restart and can be read later to see
where the tutor did well or badly.

The hidden reference solution lives only here, on the server. It is never sent
to the browser.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,40}$")
_USAGE_LOCK = threading.Lock()


def _title(problem: str, limit: int = 160) -> str:
    """The start of a problem for the history list, never cut inside a $formula$."""
    title = " ".join(problem.split())
    if len(title) > limit:
        title = title[:limit]
        if title.count("$") % 2 == 1:
            title = title[:title.rfind("$")]
        title = title.rstrip() + "…"
    return title


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(ID_PATTERN.match(value))


class Session:
    FIELDS = (
        "id", "student_id", "created", "problem", "mode", "messages",
        "solution_status", "solution_text", "solution_meta", "solution_seconds",
        "draft_status", "draft_text", "draft_seconds", "figure_status", "figure_text",
        "hint_level", "hints_used", "student_turns", "revealed", "solved", "answer_check", "usage",
        "review_status", "review", "redo_of", "practice_point", "score",
    )

    def __init__(self, id: str, student_id: str, problem: str) -> None:
        self.id = id
        self.student_id = student_id
        self.created = time.time()
        self.problem = problem
        # guide (step by step) | answer (the answer straight away) | grade (mark my written solution)
        self.mode = "guide"
        self.reveal_lock = False  # from settings, not saved
        # Each message: {"role", "content", "kind", "level"?, "ref"?}
        #   kind (user):      start | say | hint | reveal | summary | correct | grade
        #   kind (assistant): opening | say | hint | reveal | summary | correct | grade
        self.messages: List[Dict[str, Any]] = []
        self.solution_status = "pending"  # pending | ready | failed
        self.solution_text = ""
        self.solution_meta: Dict[str, str] = {}
        self.solution_seconds = 0.0
        self.draft_status = "pending"     # pending | ready | failed | skipped
        self.draft_text = ""
        self.draft_seconds = 0.0
        # The quick figure description, written only if the student asks for the figure
        # before the solver has finished: idle | pending | ready | none | failed
        self.figure_status = "idle"
        self.figure_text = ""
        self.hint_level = 0      # hints pressed in a row at the current sticking point (0-3)
        self.hints_used = 0      # total for this problem
        self.student_turns = 0   # messages the student actually wrote
        self.revealed = False    # the full solution was shown
        self.solved = False      # the student reached the answer
        # Second opinion on a given answer:
        #   none | full (written from the solver's solution, nothing to check) | pending
        #   | passed | corrected | unavailable
        self.answer_check = "none"
        self.usage: Dict[str, Dict[str, int]] = {}  # tokens per model
        # 错题本
        self.review_status = "none"   # none | pending | ready | failed | skipped
        self.review: Dict[str, str] = {}  # 卡点 / 错因 / 建议, written once the problem is finished
        self.redo_of = ""             # id of the first session on this problem, when this is a re-do
        self.practice_point = ""      # the weak point this problem was generated to practise
        self.score: Optional[Dict[str, float]] = None  # {"got", "full"} from the latest 批改

    # With the lock on, the answer unlocks after a real attempt or two hints.
    def can_reveal(self) -> bool:
        return (not self.reveal_lock) or self.student_turns >= 1 or self.hints_used >= 2

    def finished(self) -> bool:
        return self.solved or self.revealed

    def add_usage(self, model: str, call: Dict[str, int]) -> None:
        if not call:
            return
        with _USAGE_LOCK:  # the draft, the solver and the tutor can finish at the same moment
            total = self.usage.setdefault(model, {"prompt": 0, "completion": 0, "cache_hit": 0, "reasoning": 0, "calls": 0})
            for key in ("prompt", "completion", "cache_hit", "reasoning"):
                total[key] += call.get(key, 0)
            total["calls"] += 1

    def state(self) -> Dict[str, Any]:
        """What the browser needs to draw the buttons. Nothing secret."""
        return {
            "hint_level": self.hint_level,
            "hints_used": self.hints_used,
            "can_reveal": self.can_reveal(),
            "solved": self.solved,
            "revealed": self.revealed,
            "answer_check": self.answer_check,
            "score": self.score,
            "summarized": any(m["role"] == "assistant" and m.get("kind") == "summary" for m in self.messages),
        }

    def visible_messages(self) -> List[Dict[str, Any]]:
        shown = []
        for m in self.messages:
            if m.get("kind") == "start":
                continue
            content = m["content"]
            if m["role"] == "user" and m.get("kind") == "grade":
                content = content.split("\n", 1)[-1]  # drop the 〔批改〕 instruction line
            shown.append({"role": m["role"], "content": content, "kind": m.get("kind", "say"), "level": m.get("level", 0)})
        return shown

    def to_dict(self) -> Dict[str, Any]:
        return {name: getattr(self, name) for name in self.FIELDS}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Session":
        session = cls(data["id"], data["student_id"], data["problem"])
        for name in cls.FIELDS:
            if name in data:
                setattr(session, name, data[name])
        return session


class Store:
    def __init__(self, data_dir: Path, reveal_lock: bool = False) -> None:
        self.reveal_lock = reveal_lock
        self.dir = Path(data_dir) / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._sessions: Dict[str, Session] = {}
        self._turn_locks: Dict[str, threading.Lock] = {}
        self._solved_events: Dict[str, threading.Event] = {}
        self._reference_events: Dict[str, threading.Event] = {}
        self._guard = threading.Lock()

    def create(self, student_id: str, problem: str, mode: str = "guide") -> Session:
        session = Session(secrets.token_urlsafe(9), student_id, problem)
        session.mode = mode
        session.reveal_lock = self.reveal_lock
        with self._guard:
            self._sessions[session.id] = session
        self.save(session)
        return session

    def get(self, session_id: str) -> Optional[Session]:
        if not valid_id(session_id):
            return None
        with self._guard:
            session = self._sessions.get(session_id)
            if session is not None:
                return session
            path = self.dir / (session_id + ".json")
            if not path.exists():
                return None
            try:
                session = Session.from_dict(json.loads(path.read_text(encoding="utf-8")))
            except (ValueError, KeyError):
                return None
            session.reveal_lock = self.reveal_lock
            self._sessions[session_id] = session
            return session

    def save(self, session: Session) -> None:
        path = self.dir / (session.id + ".json")
        tmp = path.with_suffix(".tmp")
        with self._guard:
            tmp.write_text(json.dumps(session.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(str(tmp), str(path))

    def turn_lock(self, session_id: str) -> threading.Lock:
        """Held while one tutor reply is being produced, so turns never interleave."""
        with self._guard:
            return self._turn_locks.setdefault(session_id, threading.Lock())

    def solution_event(self, session_id: str) -> threading.Event:
        """Set once the hidden solver has finished (or failed) for this session."""
        with self._guard:
            return self._solved_events.setdefault(session_id, threading.Event())

    def reference_event(self, session_id: str) -> threading.Event:
        """Set once the tutor has something to check against (draft or full solution),
        or once it is clear that nothing is coming."""
        with self._guard:
            return self._reference_events.setdefault(session_id, threading.Event())

    def list_for_student(self, student_id: str, limit: Optional[int] = 50) -> List[Dict[str, Any]]:
        """One summary row per problem this student has opened, newest first."""
        items = []
        for path in self.dir.glob("*.json"):
            session = self.get(path.stem)
            if session is None or session.student_id != student_id:
                continue
            items.append({
                "id": session.id,
                "created": session.created,
                # The same problem text submitted twice counts as one problem in the 错题本.
                "key": hashlib.sha1(" ".join(session.problem.split()).encode("utf-8")).hexdigest()[:12],
                "title": _title(session.problem),
                "module": session.solution_meta.get("模块", ""),
                "points": session.solution_meta.get("考点", ""),
                "difficulty": session.solution_meta.get("难度", ""),
                "hints_used": session.hints_used,
                "mode": session.mode,
                "solved": session.solved,
                "revealed": session.revealed,
                "review": session.review,
                "score": session.score,
                "redo_of": session.redo_of,
                "practice_point": session.practice_point,
            })
        items.sort(key=lambda item: item["created"], reverse=True)
        return items if limit is None else items[:limit]
