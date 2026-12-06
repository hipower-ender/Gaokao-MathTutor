#!/usr/bin/env python3
"""End-to-end check with no network and no API key.

Starts the stand-in DeepSeek API and the real app server on free ports, then
walks one student through a whole problem over HTTP: intake, the hidden solver
and draft, tutor turns, the hint ladder, the solved marker, the summary, a variant
problem, photo transcription, history, what happens when the solver is slow, the
answer-now service with its follow-up check, the optional answer lock, and errors.

    python3 tests/test_offline.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import make_server  # noqa: E402
from tutor import notebook  # noqa: E402
from tutor.agent import MARKER, figure_lines, parse_solution, safe_length  # noqa: E402
from tutor.config import Settings, estimate_cost_usd  # noqa: E402
from tutor.llm import clean_key  # noqa: E402
from tutor.mock_upstream import DEMO_PROBLEM, EMPTY_BALANCE_KEY, JUDGE_AGREES, start_mock  # noqa: E402

STUDENT = "student_test_01"
OTHER = "student_test_02"
checks = 0


def check(condition, label):
    global checks
    checks += 1
    if not condition:
        print("FAIL  " + label)
        sys.exit(1)
    print("ok    " + label)


def headers_with(key):
    """Request headers; `key` is a student's own key, as the page sends it in the free version."""
    headers = {"Content-Type": "application/json"}
    if key:
        headers["X-Api-Key"] = key
    return headers


def call(base, path, body=None, key=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(base + path, data=data, headers=headers_with(key))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def chat(base, session_id, action, text="", student=STUDENT, key=None):
    """Send one turn and collect the events, with the time each one arrived."""
    body = json.dumps({"id": session_id, "student": student, "action": action, "text": text}).encode("utf-8")
    request = urllib.request.Request(base + "/api/chat", data=body, headers=headers_with(key))
    events = []
    started = time.time()
    with urllib.request.urlopen(request, timeout=60) as response:
        name = None
        for raw in response:
            line = raw.decode("utf-8").rstrip("\n")
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                events.append((name, json.loads(line[6:]), time.time() - started))
    return events


def text_of(events):
    return "".join(data["text"] for name, data, _ in events if name == "delta")


def last(events, name):
    return next(data for n, data, _ in reversed(events) if n == name)


def system_of(request):
    return request["messages"][0]["content"] if isinstance(request["messages"][0]["content"], str) else ""


def tutor_request(mock):
    """The most recent request the tutor role sent to the model."""
    return next(r for r in reversed(mock.requests) if MARKER in system_of(r))


def wait_for(predicate, seconds=3.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def main():
    # --- pure functions -------------------------------------------------
    check(safe_length("abc") == 3, "safe_length passes ordinary text through")
    check(safe_length("abc[[SOL") == 3, "safe_length holds back a partial marker")
    check(safe_length("abc" + MARKER + "x") == 3, "safe_length stops at a full marker")
    check(safe_length("see [1] and [") == len("see [1] and ["[:-1]), "safe_length holds back a lone trailing bracket only")
    meta = parse_solution("【模块】数列\n【考点】a、b\n【解答】\n第 1 步：x\n【答案】42\n【把握】高")
    check(meta["模块"] == "数列" and meta["答案"] == "42" and meta["把握"] == "高", "parse_solution splits sections")
    check(estimate_cost_usd({"deepseek-flash": {"prompt": 1_000_000, "cache_hit": 0, "completion": 1_000_000}}) == 0.75,
          "cost estimate uses the listed prices")
    check(estimate_cost_usd({"unknown-model": {"prompt": 1, "completion": 1}}) is None, "cost estimate is None for unlisted models")

    def entry(id, created, solved, hints, revealed, redo_of=""):
        return {"id": id, "created": created, "solved": solved, "hints_used": hints, "revealed": revealed,
                "redo_of": redo_of, "title": id, "module": "", "points": "p", "difficulty": ""}
    day, now = 86400, 100 * 86400
    first = entry("a", now - 10 * day, False, 0, True)
    check([d["id"] for d in notebook.due_for_redo([first], [1, 4], now)] == ["a"], "a problem whose answer was looked at comes back after a day")
    again = entry("b", now - 2 * day, True, 0, False, "a")
    check(notebook.due_for_redo([again, first], [1, 4], now) == [], "after one unaided re-do it waits four more days")
    check([d["id"] for d in notebook.due_for_redo([again, first], [1, 4], now + 3 * day)] == ["a"], "then it comes back")
    third = entry("c", now + 3 * day, True, 0, False, "a")
    check(notebook.due_for_redo([third, again, first], [1, 4], now + 30 * day) == [], "two unaided re-dos in a row retire it")
    check(notebook.due_for_redo([entry("d", now - 9 * day, True, 0, False)], [1, 4], now) == [], "a problem solved unaided first time never comes back")
    check(notebook.split_points("等差数列通项公式、裂项相消法求和。") == ["等差数列通项公式", "裂项相消法求和"], "考点 are split on 、")
    spec = "范围 x -3 3\n圆 x^2+y^2=4\n解 直线 y=x+sqrt(2)\n圆 心在原点\n函数\n画一个图\n解：点 1 2 A"
    check(figure_lines(spec, True) == ["范围 x -3 3", "曲线 x^2+y^2=4", "解 曲线 y=x+sqrt(2)", "解 点 1 2 A"],
          "figure instructions: a named shape with an equation is read as a curve, anything else is dropped")
    check(figure_lines(spec, False) == ["范围 x -3 3", "曲线 x^2+y^2=4"], "lines marked as found by solving can be left out")

    # --- servers ----------------------------------------------------------
    mock, mock_url = start_mock(delay=0.01)
    tmp = tempfile.mkdtemp(prefix="tutor-test-")
    settings = Settings({"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_BASE_URL": mock_url, "DATA_DIR": tmp,
                         "HOST": "127.0.0.1", "PORT": "0", "TUTOR_THINKING": "on"})
    settings.debug = False
    server = make_server(settings)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_address[1]

    status, config = call(base, "/api/config")
    check(status == 200 and len(config["examples"]) == 3 and config["figure"] is True and config["version"].isdigit(), "config endpoint")

    with urllib.request.urlopen(base + "/") as response:
        check(response.status == 200 and b"<html" in response.read(), "index.html is served")
    with urllib.request.urlopen(base + "/vendor/katex/katex.min.js") as response:
        check(response.status == 200, "vendored KaTeX is served")
    try:
        urllib.request.urlopen(base + "/../server.py")
        check(False, "path traversal is blocked")
    except urllib.error.HTTPError as err:
        check(err.code == 404, "path traversal is blocked")

    # --- photo of a problem -------------------------------------------------
    pixel = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    status, ocr = call(base, "/api/ocr", {"image": pixel, "kind": "problem"})
    check(status == 200 and ocr["text"] == DEMO_PROBLEM, "photo of a problem is transcribed")
    sent = mock.requests[-1]
    check(sent["model"] == settings.vision_model and sent["thinking"] == {"type": "disabled"}
          and sent["messages"][0]["content"][1]["image_url"]["url"] == pixel, "vision request has the documented shape")
    status, ocr = call(base, "/api/ocr", {"image": pixel, "kind": "work"})
    check(status == 200 and "f'(x)" in ocr["text"], "photo of handwritten work is transcribed")
    status, bad = call(base, "/api/ocr", {"image": "data:text/html;base64,AAAA"})
    check(status == 502 and "图片" in bad["error"], "non-image upload is refused")

    # --- start a problem ------------------------------------------------------
    status, bad = call(base, "/api/session", {"student": STUDENT, "problem": "1"})
    check(status == 502, "too-short problem is refused")
    status, started = call(base, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM})
    sid = started["id"]
    check(status == 200 and started["messages"][0]["kind"] == "opening" and len(started["messages"]) == 1,
          "new session returns only the opening line")
    check(started["state"]["can_reveal"] is True and started["mode"] == "guide", "the answer button is available from the start")
    check("solution" not in json.dumps(started), "hidden solution is not in the response")

    status, _ = call(base, "/api/session?id=%s&student=%s" % (sid, OTHER))
    check(status == 404, "another student cannot open the session")

    # --- the figure is the student's choice ----------------------------------------
    is_figure_call = lambda r: "绘图助手" in system_of(r)
    sid_path = Path(tmp) / "sessions" / (sid + ".json")
    wait_for(lambda: json.loads(sid_path.read_text(encoding="utf-8"))["solution_status"] == "ready")
    status, figure = call(base, "/api/figure?id=%s&student=%s" % (sid, STUDENT))
    check(not any(is_figure_call(r) for r in mock.requests), "no figure is prepared for a student who has not asked for one")
    figure_url = "/api/figure?id=%s&student=%s&want=1" % (sid, STUDENT)
    status, figure = call(base, figure_url)
    check(figure["status"] in ("pending", "ready") and wait_for(lambda: call(base, figure_url)[1]["status"] == "ready"),
          "asking for the figure has the fast model describe it")
    status, figure = call(base, figure_url)
    check(figure["final"] and figure["source"] == "quick" and figure["lines"] == ["范围 x -3 5", "函数 x^3-3x^2-9x+2"],
          "an unfinished problem's figure shows only what the problem gives")
    check("解" not in json.dumps(figure, ensure_ascii=False) and "极大值" not in json.dumps(figure, ensure_ascii=False),
          "the solver's figure, which holds the solved points, is not sent before the problem is finished")
    status, _ = call(base, "/api/figure?id=%s&student=%s" % (sid, OTHER))
    check(status == 404, "another student cannot fetch the figure")

    # --- hint ladder ------------------------------------------------------------
    events = chat(base, sid, "hint")
    check(last(events, "done")["hint_level"] == 1 and "导数" in text_of(events), "hint 1 arrives")
    is_solver = lambda r: "【把握】" in system_of(r) and MARKER not in system_of(r)
    is_draft = lambda r: "解答草稿" in system_of(r) and MARKER not in system_of(r)
    check(wait_for(lambda: any(is_solver(r) for r in mock.requests) and any(is_draft(r) for r in mock.requests)),
          "the solver and the draft both started when the problem was submitted")
    solver_request = next(r for r in mock.requests if is_solver(r))
    draft_request = next(r for r in mock.requests if is_draft(r))
    check(draft_request["model"] == settings.draft_model and draft_request["reasoning_effort"] == "low", "draft ran on the fast model")
    check(solver_request["model"] == settings.solver_model and solver_request["thinking"] == {"type": "enabled"}
          and solver_request["reasoning_effort"] == "high", "solver ran on the strong model with thinking on")
    sent = tutor_request(mock)
    check(sent["model"] == settings.tutor_model and sent["reasoning_effort"] == "low", "tutor ran on the fast model")
    system = system_of(sent)
    check("【参考解答】" in system and "最大值 $7$" in system, "tutor was given a hidden reference solution")
    check(sent["messages"][-1]["content"] == "〔提示 1〕", "hint button reaches the tutor as an instruction")
    check(sent["messages"][1]["role"] == "user", "conversation sent to the model starts with a user turn")

    events = chat(base, sid, "hint")
    check(last(events, "done")["hint_level"] == 2, "hint 2 arrives")
    events = chat(base, sid, "hint")
    events = chat(base, sid, "hint")
    check(last(events, "done")["hint_level"] == 3 and last(events, "done")["hints_used"] == 4, "hint level stops at 3")

    # --- streaming really is incremental ----------------------------------------
    events = chat(base, sid, "say", "我觉得应该先求导")
    deltas = [(data, at) for name, data, at in events if name == "delta"]
    check(len(deltas) >= 3 and deltas[-1][1] - deltas[0][1] > 0.03, "tutor reply streams in pieces over time")
    check(any(name == "status" for name, _, _ in events), "a status line is shown while the model thinks")
    check(last(events, "done")["hint_level"] == 0, "writing a step resets the hint ladder")
    check(text_of(events).startswith("好，那我们从第 (1) 问开始"), "first tutor turn follows the script")

    # --- to the answer ------------------------------------------------------------
    for step in ("f'(x)=3x^2-6x-9", "=3(x-3)(x+1)", "增区间(-∞,-1),(3,+∞) 减区间(-1,3)", "-2, -1, 2 三个点"):
        events = chat(base, sid, "say", step)
        check(last(events, "done")["solved"] is False, "not solved yet after: " + step)
    events = chat(base, sid, "say", "最大值7，最小值-20")
    done = last(events, "done")
    check(done["solved"] is True, "solved marker is detected")
    check(MARKER not in text_of(events) and "[[" not in text_of(events) and MARKER not in done["content"], "marker never reaches the student")
    check(done["content"].endswith("到位。"), "saved reply is the text without the marker")
    status, figure = call(base, figure_url)
    check(figure["source"] == "solver" and len(figure["lines"]) == 7 and "解 点 -1 7 极大值点" in figure["lines"],
          "once solved, the figure is the solver's, with what solving found")

    events = chat(base, sid, "summary")
    check("关键一步" in text_of(events) and last(events, "done")["summarized"] is True, "method summary")

    status, variant = call(base, "/api/variant", {"id": sid, "student": STUDENT})
    check(status == 200 and "x^3-6x^2+9x+1" in variant["problem"], "variant problem")

    # --- persistence, history, debug ------------------------------------------------
    status, again = call(base, "/api/session?id=%s&student=%s" % (sid, STUDENT))
    kinds = [m["kind"] for m in again["messages"]]
    check(status == 200 and kinds[0] == "opening" and kinds.count("hint") == 8 and again["state"]["solved"], "session reloads with its transcript")
    sid_file = Path(tmp) / "sessions" / (sid + ".json")
    check(wait_for(lambda: json.loads(sid_file.read_text(encoding="utf-8"))["review_status"] == "ready"),
          "a 错题本 note is written once the problem is finished")
    saved = json.loads(sid_file.read_text(encoding="utf-8"))
    check(saved["review"] == {"卡点": "第 (2) 问求最值时，不确定要比较哪几个点的函数值", "错因": "思路没打开",
                              "建议": "闭区间上求最值，先列出区间内的极值点和两个端点，再逐个比较。"}, "the note has its three parts")
    check(saved["solution_status"] == "ready" and saved["solution_meta"]["模块"] == "函数与导数", "solution is saved on the server")
    check(saved["usage"][settings.tutor_model]["calls"] == 14 and saved["usage"][settings.solver_model]["calls"] == 2, "token usage is recorded per model")
    check(saved["draft_status"] == "ready" and "【关键步骤】" in saved["draft_text"], "draft is saved on the server")
    check("draft" not in json.dumps(again) and "关键步骤" not in json.dumps(again, ensure_ascii=False), "draft is not sent to the browser")
    roles = [m["role"] for m in saved["messages"]]
    check(all(a != b for a, b in zip(roles, roles[1:])), "saved conversation alternates user and assistant")

    status, history = call(base, "/api/sessions?student=" + STUDENT)
    check(status == 200 and history["sessions"][0]["id"] == sid and history["sessions"][0]["solved"]
          and history["sessions"][0]["module"] == "函数与导数", "history lists the problem with its topic")
    status, history = call(base, "/api/sessions?student=" + OTHER)
    check(history["sessions"] == [], "history is per student")
    status, _ = call(base, "/api/debug?id=" + sid)
    check(status == 403, "debug endpoint is off unless --debug")

    # --- a slow solver does not hold the student up; the optional answer lock -------------
    quick_tmp = tempfile.mkdtemp(prefix="tutor-test-")
    quick_settings = Settings({"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_BASE_URL": mock_url, "DATA_DIR": quick_tmp,
                               "HOST": "127.0.0.1", "PORT": "0", "REFERENCE_WAIT_SECONDS": "1", "VERIFY_WAIT_SECONDS": "8",
                               "REVEAL_LOCK": "on", "REVIEW_INTERVAL_DAYS": "0,0"})
    quick_server = make_server(quick_settings)
    threading.Thread(target=quick_server.serve_forever, daemon=True).start()
    quick = "http://127.0.0.1:%d" % quick_server.server_address[1]

    mock.slow = [("【把握】", 2.5)]  # the solver takes 2.5 s; the draft is instant
    status, started = call(quick, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM})
    sid3 = started["id"]
    check(started["state"]["can_reveal"] is False, "with REVEAL_LOCK on, the answer starts locked")
    quick_figure = "/api/figure?id=%s&student=%s&want=1" % (sid3, STUDENT)
    figure_calls = sum(1 for r in mock.requests if is_figure_call(r))
    call(quick, quick_figure)
    check(wait_for(lambda: call(quick, quick_figure)[1]["source"] == "quick", 2.0) and call(quick, quick_figure)[1]["final"] is True
          and sum(1 for r in mock.requests if is_figure_call(r)) == figure_calls + 1,
          "the figure does not wait for the slow solver, and asking repeatedly makes one call")
    events = chat(quick, sid3, "reveal")
    check(events[-1][0] == "error" and "试一步" in events[-1][1]["message"], "locked answer is refused before any attempt")
    began = time.time()
    events = chat(quick, sid3, "hint")
    elapsed = time.time() - began
    check(elapsed < 2.0, "first reply does not wait for the slow solver (%.1f s)" % elapsed)
    system = system_of(tutor_request(mock))
    check("【关键步骤】" in system and "解答草稿" in system and "【把握】" not in system, "that reply was checked against the draft, marked as a draft")
    events = chat(quick, sid3, "hint")
    check(last(events, "done")["can_reveal"] is True, "two hints unlock the answer")
    began = time.time()
    events = chat(quick, sid3, "reveal")
    elapsed = time.time() - began
    done = last(events, "done")
    check(elapsed < 1.5 and done["revealed"] and done["answer_check"] == "pending",
          "the answer does not wait for the slow solver either (%.1f s)" % elapsed)
    events = chat(quick, sid3, "verify")
    check(any(name == "status" and "核对" in data["text"] for name, data, _ in events) and last(events, "done")["answer_check"] == "passed",
          "the answer is checked once the solver finishes, and passes")
    judge_request = next(r for r in reversed(mock.requests) if "【待判答案】" in system_of(r))
    check("【标准答案】" in judge_request["messages"][1]["content"] and "**答案**" in judge_request["messages"][1]["content"],
          "the judge compares the solver's answer with the one the student was given")
    saved = json.loads((Path(quick_tmp) / "sessions" / (sid3 + ".json")).read_text(encoding="utf-8"))
    used = [m["ref"] for m in saved["messages"] if m["role"] == "assistant" and "ref" in m]
    check(used == ["draft", "draft", "draft"] and saved["answer_check"] == "passed", "each saved reply records which reference it was checked against")

    status, book = call(quick, "/api/notebook?student=" + STUDENT)
    check([d["id"] for d in book["due"]] == [sid3] and book["due"][0]["last_outcome"] == "revealed", "with the interval set to zero, the looked-at problem is due at once")

    # A check that gave up before a slow solver finished is retried later.
    hasty_settings = Settings({"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_BASE_URL": mock_url, "HOST": "127.0.0.1", "PORT": "0",
                               "DATA_DIR": tempfile.mkdtemp(prefix="tutor-test-"), "VERIFY_WAIT_SECONDS": "1"})
    hasty_server = make_server(hasty_settings)
    threading.Thread(target=hasty_server.serve_forever, daemon=True).start()
    hasty = "http://127.0.0.1:%d" % hasty_server.server_address[1]
    status, started = call(hasty, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM, "mode": "answer"})
    chat(hasty, started["id"], "reveal")
    events = chat(hasty, started["id"], "verify")
    check(last(events, "done")["answer_check"] == "unavailable", "a check that runs out of patience says it could not finish")
    time.sleep(2.0)
    events = chat(hasty, started["id"], "verify")
    check(last(events, "done")["answer_check"] == "passed", "asking again once the solver has finished completes the check")
    hasty_server.shutdown()

    mock.slow = [("【把握】", 3.0), ("解答草稿", 3.0)]  # nothing ready in time
    status, started = call(quick, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM})
    began = time.time()
    events = chat(quick, started["id"], "hint")
    elapsed = time.time() - began
    sent = tutor_request(mock)
    check(0.9 <= elapsed < 2.5 and "参考解答暂时不可用" in system_of(sent) and sent["reasoning_effort"] == "high",
          "with nothing ready after the wait limit the tutor goes on alone, thinking harder (%.1f s)" % elapsed)
    mock.slow = []
    quick_server.shutdown()

    # --- 直接看答案: answer now, check afterwards ------------------------------------------
    mock.slow = [("【把握】", 1.5)]
    status, started = call(base, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM, "mode": "answer"})
    sid5 = started["id"]
    check(started["mode"] == "answer" and started["messages"] == [], "answer mode opens with no tutor preamble")
    began = time.time()
    events = chat(base, sid5, "reveal")
    elapsed = time.time() - began
    check(elapsed < 1.2 and text_of(events).startswith("**答案**"), "the answer streams at once, answer line first (%.1f s)" % elapsed)
    sent = tutor_request(mock)
    check("参考解答暂时不可用" in system_of(sent) and sent["reasoning_effort"] == settings.answer_effort
          and sent["messages"][1]["content"] == "〔完整解答〕", "with no solution yet, the fast model writes the answer itself")
    check(last(events, "done")["answer_check"] == "pending", "that answer is marked as waiting for a second opinion")
    mock.judge_verdict = "不一致\n第 (2) 问的最小值不同。"
    events = chat(base, sid5, "verify")
    check(any(name == "verdict" for name, _, _ in events) and last(events, "done")["answer_check"] == "corrected"
          and text_of(events).startswith("刚才的解答"), "a disagreement produces a corrected solution")
    mock.judge_verdict = JUDGE_AGREES
    saved = json.loads((Path(tmp) / "sessions" / (sid5 + ".json")).read_text(encoding="utf-8"))
    check([(m["role"], m["kind"]) for m in saved["messages"]] == [("user", "reveal"), ("assistant", "reveal"), ("user", "correct"), ("assistant", "correct")]
          and saved["messages"][-1]["ref"] == "full" and saved["draft_status"] == "skipped",
          "the correction is written from the solver's solution and saved in order")
    events = chat(base, sid5, "verify")
    check(last(events, "done")["answer_check"] == "corrected" and text_of(events) == "", "checking twice changes nothing")
    events = chat(base, sid5, "say", "第二问为什么不用看 x=3？")
    check(events[-1][0] == "done" and text_of(events), "the student can keep asking after the answer")
    mock.slow = []

    # --- 错题本 ------------------------------------------------------------------------------
    status, book = call(base, "/api/notebook?student=" + STUDENT)
    check(status == 200 and book["totals"]["helped"] == 1 and book["totals"]["revealed"] == 1 and book["totals"]["independent"] == 0,
          "the notebook counts how each problem ended")
    top = book["weak_points"][0]
    check(top["point"] == "利用导数研究函数的单调性" and top["module"] == "函数与导数" and top["score"] == 3
          and top["marks"] == ["helped", "revealed"], "weak points are ranked from the record, oldest attempt first")
    noted = next(e for e in book["entries"] if e["id"] == sid)
    check(noted["outcome"] == "helped" and noted["review"]["错因"] == "思路没打开" and book["entries"][0]["id"] == sid5
          and book["entries"][0]["outcome"] == "revealed" and book["due"] == [], "entries carry their outcome and note; nothing is due yet")
    check("solution_text" not in json.dumps(book) and "【解答】" not in json.dumps(book, ensure_ascii=False), "the notebook does not leak hidden solutions")
    status, made = call(base, "/api/practice", {"student": STUDENT})
    check(status == 200 and made["point"] == top["point"] and "x^3-6x^2+9x+1" in made["problem"], "practice is written for the weakest point")
    asked = next(r for r in reversed(mock.requests) if "针对性练习题" in system_of(r))["messages"][1]["content"]
    check("【考点】" + top["point"] in asked and "不确定要比较哪几个点" in asked and "已知函数" in asked,
          "the practice request names the point, the student's sticking point and what they have already done")
    status, none = call(base, "/api/practice", {"student": OTHER})
    check(status == 502 and "薄弱" in none["error"], "practice with an empty notebook explains what to do first")
    status, redo = call(base, "/api/session", {"student": STUDENT, "redo_of": sid5})
    check(status == 200 and redo["problem"] == DEMO_PROBLEM and redo["mode"] == "guide", "a re-do reopens the same problem as a guided session")
    status, _ = call(base, "/api/session", {"student": OTHER, "redo_of": sid5})
    check(status == 502, "another student cannot re-do it")

    # --- 批改 --------------------------------------------------------------------------------
    mock.slow = [("【把握】", 1.5)]
    status, started = call(base, "/api/session", {"student": OTHER, "problem": DEMO_PROBLEM, "mode": "grade"})
    sid6 = started["id"]
    check(started["mode"] == "grade" and "批改" in started["messages"][0]["content"] and started["state"]["score"] is None,
          "grade mode opens by asking for the written solution")
    events = chat(base, sid6, "grade", "", student=OTHER)
    check(events[-1][0] == "error", "an empty solution is refused")
    work = "f'(x)=3x^2-6x-9=3(x-3)(x+1)\n增区间(-∞,-1)∪(3,+∞)，减区间(-1,3)\nf(-2)=0, f(-1)=7，最大值7"
    began = time.time()
    events = chat(base, sid6, "grade", work, student=OTHER)
    elapsed = time.time() - began
    done = last(events, "done")
    check(done["score"] == {"got": 10.0, "full": 13.0} and text_of(events).startswith("**估分**") and done["solved"] is False,
          "partial work gets a step-by-step mark and a score")
    sent = tutor_request(mock)
    check(sent["messages"][-1]["content"] == "〔批改〕\n" + work and sent["reasoning_effort"] == "high" and "【把握】" in system_of(sent)
          and any(name == "status" and "评分标准" in data["text"] for name, data, _ in events),
          "marking waits for the solver's solution and thinks harder (%.1f s)" % elapsed)
    status, again = call(base, "/api/session?id=%s&student=%s" % (sid6, OTHER))
    shown = [m for m in again["messages"] if m["kind"] == "grade"]
    check(shown[0]["role"] == "user" and shown[0]["content"] == work and "〔批改〕" not in json.dumps(again, ensure_ascii=False),
          "the student's work is shown without the instruction line")
    status, book = call(base, "/api/notebook?student=" + OTHER)
    check(book["totals"]["helped"] == 1 and book["entries"][0]["score"] == {"got": 10.0, "full": 13.0},
          "a marked problem counts in the notebook by its score")
    events = chat(base, sid6, "grade", work + "\nf(2)=-20，最小值-20", student=OTHER)
    done = last(events, "done")
    check(done["score"]["got"] == 13.0 and done["solved"] is True, "a corrected solution marked at full marks counts as solved")
    mock.slow = []

    status, plain = call(base, "/api/session", {"student": OTHER, "problem": "已知等差数列 {a_n} 满足 a_2=5，a_5=14，求通项公式。"})
    plain_figure = "/api/figure?id=%s&student=%s&want=1" % (plain["id"], OTHER)
    check(wait_for(lambda: call(base, plain_figure)[1]["status"] == "none") and call(base, plain_figure)[1]["lines"] == [],
          "a problem with nothing to draw says so")

    # --- failures roll back cleanly ----------------------------------------------------
    status, started = call(base, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM})
    sid2 = started["id"]
    chat(base, sid2, "say", "没思路")
    server.RequestHandlerClass.app.llm.api_key = "bad-key"
    events = chat(base, sid2, "say", "求导？")
    check(events[-1][0] == "error" and "401" in events[-1][1]["message"], "a bad API key gives a readable error")
    server.RequestHandlerClass.app.llm.api_key = "test-key"
    status, again = call(base, "/api/session?id=%s&student=%s" % (sid2, STUDENT))
    check(len(again["messages"]) == 3, "the failed turn was rolled back")
    events = chat(base, sid2, "say", "求导？")
    check(last(events, "done")["solved"] is False and text_of(events).startswith("对，先求导"), "retrying after a failure continues the conversation")
    sid2_file = Path(tmp) / "sessions" / (sid2 + ".json")
    wait_for(lambda: json.loads(sid2_file.read_text(encoding="utf-8"))["solution_status"] == "ready")
    events = chat(base, sid2, "reveal")
    check(last(events, "done")["answer_check"] == "full" and "【把握】" in system_of(tutor_request(mock)),
          "an answer written from the solver's finished solution needs no second check")

    # --- the free version: every student pays with their own key ---------------------------
    # All keys here are made-up strings; the stand-in API accepts anything not starting "bad-".
    key_a, key_b, bad = "student-key-aaaa", "student-key-bbbb", "bad-key-0000"
    check(clean_key("  " + key_a + "\n") == key_a and clean_key("has space in it") == "" and clean_key("短") == ""
          and clean_key("x" * 201) == "" and clean_key(None) == "", "a key is accepted only if it can go in a header")
    tmp_free = tempfile.mkdtemp(prefix="tutor-free-")
    free_settings = Settings({"DEEPSEEK_API_KEY": "owner-key-never-used", "KEY_MODE": "user", "DEEPSEEK_BASE_URL": mock_url,
                              "DATA_DIR": tmp_free, "HOST": "127.0.0.1", "PORT": "0"})
    free_settings.debug = True
    free_server = make_server(free_settings)
    threading.Thread(target=free_server.serve_forever, daemon=True).start()
    fbase = "http://127.0.0.1:%d" % free_server.server_address[1]
    del mock.keys[:]

    status, config = call(fbase, "/api/config")
    check(config["key_mode"] == "user", "the free version tells the page to ask for a key")
    status, refused = call(fbase, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM})
    check(status == 401 and refused["code"] == "key_required", "without a key no problem is started")
    status, refused = call(fbase, "/api/ocr", {"image": "data:image/png;base64,AAAA", "kind": "problem"})
    check(status == 401 and refused["code"] == "key_required" and mock.keys == [], "and nothing at all reaches the model")

    status, checked = call(fbase, "/api/key/check", {}, key=key_a)
    check(status == 200 and checked["available"] is True and checked["balance"] == "12.34 CNY", "a key can be checked, and shows its balance")
    status, checked = call(fbase, "/api/key/check", {}, key=bad)
    check(status == 401 and checked["code"] == "key_invalid" and "我的 Key" in checked["error"], "a wrong key is reported as wrong")
    status, checked = call(fbase, "/api/key/check", {}, key=EMPTY_BALANCE_KEY)
    check(status == 402 and checked["code"] == "balance", "a key with no money behind it is reported as that")
    status, checked = call(fbase, "/api/key/check", {}, key="not a key")
    check(status == 401 and checked["code"] == "key_invalid", "something that is not a key is refused before any request")

    del mock.keys[:]
    status, started = call(fbase, "/api/session", {"student": STUDENT, "problem": DEMO_PROBLEM}, key=key_a)
    fsid = started["id"]
    fsid_file = Path(tmp_free) / "sessions" / (fsid + ".json")
    check(status == 200 and wait_for(lambda: json.loads(fsid_file.read_text(encoding="utf-8"))["solution_status"] == "ready"),
          "with a key the problem starts and the hidden solver finishes")
    check(len(mock.keys) >= 2 and set(mock.keys) == {key_a}, "the solver and the draft were paid for with the student's key")
    events = chat(fbase, fsid, "say", "没思路", key=key_b)
    check(last(events, "done")["solved"] is False and key_b in mock.keys, "each turn uses the key that came with it")
    status, refused = call(fbase, "/api/chat", {"id": fsid, "student": STUDENT, "action": "say", "text": "求导？"})
    check(status == 401 and refused["code"] == "key_required", "a turn without a key is refused")
    events = chat(fbase, fsid, "say", "求导？", key=bad)
    check(events[-1][0] == "error" and events[-1][1]["code"] == "key_invalid" and "我的 Key" in events[-1][1]["message"],
          "a turn with a wrong key says so and points at the key screen")
    events = chat(fbase, fsid, "say", "求导？", key=EMPTY_BALANCE_KEY)
    check(events[-1][0] == "error" and events[-1][1]["code"] == "balance" and "充值" in events[-1][1]["message"],
          "a turn on an empty account says to top up")
    status, again = call(fbase, "/api/session?id=%s&student=%s" % (fsid, STUDENT))
    check(status == 200 and len(again["messages"]) == 3, "refused turns were rolled back, and reading a problem needs no key")
    status, book = call(fbase, "/api/notebook?student=" + STUDENT)
    check(status == 200 and book["totals"]["open"] == 1, "the notebook needs no key either")

    figure_path = "/api/figure?id=%s&student=%s&want=1" % (fsid, STUDENT)
    status, refused = call(fbase, figure_path)
    check(status == 401 and refused["code"] == "key_required", "asking for the figure needs the key, because it can start model work")
    check(wait_for(lambda: call(fbase, figure_path, key=key_a)[1]["status"] == "ready"), "and with the key the figure arrives")

    status, started = call(fbase, "/api/session", {"student": OTHER, "problem": DEMO_PROBLEM}, key=bad)
    bad_file = Path(tmp_free) / "sessions" / (started["id"] + ".json")
    check(wait_for(lambda: json.loads(bad_file.read_text(encoding="utf-8"))["solution_status"] == "failed")
          and json.loads(bad_file.read_text(encoding="utf-8"))["solution_meta"]["code"] == "key_invalid",
          "a problem started with a wrong key records why its solver failed")
    events = chat(fbase, started["id"], "say", "没思路", student=OTHER, key=key_a)
    check(events[-1][0] == "done" and wait_for(lambda: json.loads(bad_file.read_text(encoding="utf-8"))["solution_status"] == "ready"),
          "once a working key arrives, that problem's solver runs again")

    time.sleep(0.3)  # let the background notes finish writing
    status, behind = call(fbase, "/api/debug?id=" + fsid)
    written = "".join(path.read_text(encoding="utf-8") for path in Path(tmp_free).rglob("*") if path.is_file())
    written += json.dumps(behind, ensure_ascii=False)
    check(status == 200 and not any(k in written for k in (key_a, key_b, bad, EMPTY_BALANCE_KEY)),
          "no key is written to disk or shown by the debug endpoint")
    check("owner-key-never-used" not in mock.keys and "" not in mock.keys,
          "the key in .env was never sent, so the person running the server paid for nothing")
    free_server.shutdown()

    mock.shutdown()
    mock.server_close()
    events = chat(base, sid2, "say", "f'(x)=...")
    check(events[-1][0] == "error" and "连接不上" in events[-1][1]["message"], "an unreachable API gives a readable error")

    server.shutdown()
    print("\nAll %d checks passed." % checks)


if __name__ == "__main__":
    main()
