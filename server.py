#!/usr/bin/env python3
"""Web server for the guided Gaokao math tutor. Standard library only.

    python3 server.py            start on http://127.0.0.1:8000
    python3 server.py --open     also open the browser
    python3 server.py --demo     scripted replies, no API key needed
    python3 server.py --free     free version: each student uses their own DeepSeek key,
                                 and no key on this computer is ever used
    python3 server.py --debug    adds /api/debug?id=<session> (hidden solution, tokens, cost)

Without DEEPSEEK_API_KEY in .env the server starts in demo mode by itself
(unless it is the free version, which needs no key of its own).
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterator, Optional
from urllib.parse import parse_qs, urlparse

from tutor.agent import Agent
from tutor.config import Settings
from tutor.llm import KEY_REQUIRED_ZH, DeepSeek, LLMError, clean_key
from tutor.store import Store, valid_id

MAX_BODY_BYTES = 12 * 1024 * 1024
# In the free version the student's own key arrives in this header with every request
# that may reach the model. It is used for that request and never stored or logged.
KEY_HEADER = "X-Api-Key"
STATUS_FOR_CODE = {"key_required": 401, "key_invalid": 401, "balance": 402}

EXAMPLES = [
    {
        "label": "导数：单调区间与最值",
        "text": "已知函数 $f(x)=x^3-3x^2-9x+2$。\n(1) 求 $f(x)$ 的单调区间；\n(2) 求 $f(x)$ 在区间 $[-2,2]$ 上的最大值和最小值。",
    },
    {
        "label": "数列：裂项求和",
        "text": "已知等差数列 $\\{a_n\\}$ 满足 $a_2=5$，$a_5=14$。\n(1) 求 $\\{a_n\\}$ 的通项公式；\n(2) 设 $b_n=\\dfrac{1}{a_n a_{n+1}}$，求数列 $\\{b_n\\}$ 的前 $n$ 项和 $T_n$。",
    },
    {
        "label": "椭圆：弦长",
        "text": "已知椭圆 $C:\\dfrac{x^2}{4}+\\dfrac{y^2}{3}=1$ 的右焦点为 $F$，过 $F$ 且斜率为 $1$ 的直线 $l$ 与 $C$ 交于 $A$，$B$ 两点，求 $|AB|$。",
    },
]


class App:
    """Everything the request handlers share."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = Store(settings.data_dir, settings.reveal_lock)
        # The free version keeps no key of its own, so a call that somehow reached the
        # model without a student's key would stop before the network instead of
        # being charged to whoever runs the server.
        own = "" if settings.key_mode == "user" else settings.api_key
        self.llm = DeepSeek(own, settings.base_url, settings.request_timeout)
        self.agent = Agent(settings, self.store, self.llm)

    def agent_for(self, headers: Any) -> Agent:
        """The agent this request should use: in the free version, one that pays with the sender's key."""
        if self.settings.key_mode != "user":
            return self.agent
        key = clean_key(headers.get(KEY_HEADER))
        if not key:
            raise LLMError(KEY_REQUIRED_ZH, code="key_required")
        return self.agent.with_llm(self.llm.with_key(key))

    def check_key(self, headers: Any) -> Dict[str, Any]:
        """Whether the sender's key works and has money behind it. Asking costs nothing."""
        if self.settings.key_mode != "user":
            return {"ok": True, "available": None, "balance": ""}
        key = clean_key(headers.get(KEY_HEADER))
        if not key:
            raise LLMError("这不像一个 API Key：请整段复制，前后不要带空格。", code="key_invalid")
        found = self.llm.with_key(key).balance()
        if found["available"] is False:
            raise LLMError("这个 Key 可以用，但账户里没有余额了。请到 DeepSeek 开放平台充值后再试。", code="balance")
        return {"ok": True, "available": found["available"], "balance": found["balance"]}


class Handler(BaseHTTPRequestHandler):
    server_version = "GaokaoTutor/0.1"
    app: App  # set in make_server()

    def log_message(self, fmt: str, *args: Any) -> None:
        if self.app.settings.debug:
            sys.stderr.write("%s  %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------------------------------------------------------------- replies

    def _json(self, obj: Any, status: int = 200) -> None:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _fail(self, message: str, status: int = 400, code: str = "") -> None:
        self._json({"error": message, "code": code}, status)

    def _fail_llm(self, err: LLMError) -> None:
        self._fail(err.message_zh, STATUS_FOR_CODE.get(err.code, 502), err.code)

    def _events(self, events: Iterator[Dict[str, Any]]) -> None:
        """Send server-sent events until the generator ends, then close the connection."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")  # tells nginx not to buffer, once deployed
        self.end_headers()
        try:
            for item in events:
                block = "event: %s\ndata: %s\n\n" % (item["event"], json.dumps(item["data"], ensure_ascii=False))
                self.wfile.write(block.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the student closed the page; the agent rolls the turn back
        finally:
            events.close()  # type: ignore[attr-defined]

    def _body(self) -> Optional[Dict[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._fail("请求内容为空或太大。", 413 if length > MAX_BODY_BYTES else 400)
            return None
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            self._fail("请求格式有误。")
            return None
        if not isinstance(data, dict):
            self._fail("请求格式有误。")
            return None
        return data

    def _session_for(self, session_id: Any, student_id: Any):
        """The session, if it exists and belongs to this student."""
        if not valid_id(session_id) or not valid_id(student_id):
            return None
        session = self.app.store.get(session_id)
        if session is None or session.student_id != student_id:
            return None
        return session

    # ------------------------------------------------------------------- GET

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        settings = self.app.settings

        if url.path == "/api/config":
            self._json({
                "app_name": settings.app_name,
                "demo": settings.demo,
                "figure": settings.figure_enabled,
                # "user": the page must send the student's own key (the free version).
                "key_mode": settings.key_mode,
                # Changes whenever a page file changes, so an open tab can tell it is out of date.
                "version": str(int(max(p.stat().st_mtime for p in settings.public_dir.glob("*.*")))),
                "examples": EXAMPLES,
            })
        elif url.path == "/api/sessions":
            student = query.get("student")
            if not valid_id(student):
                self._fail("缺少学生标识。")
                return
            self._json({"sessions": self.app.store.list_for_student(student)})
        elif url.path == "/api/notebook":
            student = query.get("student")
            if not valid_id(student):
                self._fail("缺少学生标识。")
                return
            self._json(self.app.agent.notebook(student))
        elif url.path == "/api/session":
            session = self._session_for(query.get("id"), query.get("student"))
            if session is None:
                self._fail("找不到这道题的记录。", 404)
                return
            self._json({
                "id": session.id,
                "mode": session.mode,
                "problem": session.problem,
                "messages": session.visible_messages(),
                "state": session.state(),
            })
        elif url.path == "/api/figure":
            session = self._session_for(query.get("id"), query.get("student"))
            if session is None:
                self._fail("找不到这道题的记录。", 404)
                return
            try:
                # Asking for the figure can start model work, so it needs the student's key too.
                agent = self.app.agent_for(self.headers)
            except LLMError as err:
                self._fail_llm(err)
                return
            self._json(agent.figure(session, want=query.get("want") == "1"))
        elif url.path == "/api/debug":
            if not settings.debug:
                self._fail("用 --debug 启动后才能查看。", 403)
                return
            session = self.app.store.get(query.get("id", ""))
            if session is None:
                self._fail("找不到这道题的记录。", 404)
                return
            self._json(self.app.agent.debug(session))
        elif url.path.startswith("/api/"):
            self._fail("没有这个接口。", 404)
        else:
            self._static(url.path)

    def _static(self, path: str) -> None:
        public = self.app.settings.public_dir.resolve()
        relative = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (public / relative).resolve()
        if public not in target.parents or not target.is_file():
            self.send_error(404)
            return
        payload = target.read_bytes()
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".woff2":
            content_type = "font/woff2"
        if content_type.startswith("text/") or target.suffix in (".js", ".json"):
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        # Vendored libraries never change; our own files should always be fresh while developing.
        self.send_header("Cache-Control", "public, max-age=604800" if "/vendor/" in path else "no-cache")
        self.end_headers()
        self.wfile.write(payload)

    # ------------------------------------------------------------------ POST

    def do_POST(self) -> None:
        url = urlparse(self.path)
        data = self._body()
        if data is None:
            return
        try:
            if url.path == "/api/key/check":
                self._json(self.app.check_key(self.headers))
                return
            agent = self.app.agent_for(self.headers)
            if url.path == "/api/ocr":
                text = agent.transcribe(data.get("image", ""), data.get("kind", "problem"))
                self._json({"text": text})
            elif url.path == "/api/session":
                if not valid_id(data.get("student")):
                    self._fail("缺少学生标识。")
                    return
                mode = data.get("mode") if data.get("mode") in ("answer", "grade") else "guide"
                redo_of = data.get("redo_of") if valid_id(data.get("redo_of")) else ""
                session = agent.start(data["student"], str(data.get("problem", "")), mode,
                                      redo_of=redo_of, practice_point=str(data.get("practice_point", "")))
                self._json({
                    "id": session.id,
                    "mode": session.mode,
                    "problem": session.problem,
                    "messages": session.visible_messages(),
                    "state": session.state(),
                })
            elif url.path == "/api/chat":
                session = self._session_for(data.get("id"), data.get("student"))
                if session is None:
                    self._fail("找不到这道题的记录。", 404)
                    return
                self._events(agent.chat(session, str(data.get("action", "")), str(data.get("text", ""))))
            elif url.path == "/api/practice":
                if not valid_id(data.get("student")):
                    self._fail("缺少学生标识。")
                    return
                self._json(agent.practice(data["student"], str(data.get("point", ""))))
            elif url.path == "/api/variant":
                session = self._session_for(data.get("id"), data.get("student"))
                if session is None:
                    self._fail("找不到这道题的记录。", 404)
                    return
                self._json({"problem": agent.variant(session)})
            else:
                self._fail("没有这个接口。", 404)
        except LLMError as err:
            self._fail_llm(err)


def make_server(settings: Settings) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": App(settings)})
    server = ThreadingHTTPServer((settings.host, settings.port), handler)
    server.daemon_threads = True
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Guided Gaokao math tutor")
    parser.add_argument("--host", help="address to listen on (default 127.0.0.1; use 0.0.0.0 to reach it from a phone on the same Wi-Fi)")
    parser.add_argument("--port", type=int, help="port (default 8000)")
    parser.add_argument("--demo", action="store_true", help="scripted replies, no API key needed")
    parser.add_argument("--free", action="store_true",
                        help="free version: every student uses their own DeepSeek key; the key in .env is never used")
    parser.add_argument("--debug", action="store_true", help="log requests and enable /api/debug")
    parser.add_argument("--open", action="store_true", help="open the app in the browser")
    args = parser.parse_args()

    settings = Settings()
    if args.host:
        settings.host = args.host
    if args.port:
        settings.port = args.port
    settings.debug = args.debug
    if args.free:
        settings.key_mode = "user"
    free = settings.key_mode == "user"
    ignored_key = free and bool(settings.api_key)
    if free:
        settings.api_key = ""  # never used in the free version, so do not even keep it

    if args.demo or (not settings.api_key and not free):
        from tutor.mock_upstream import start_mock

        _, settings.base_url = start_mock()
        settings.api_key = "demo"
        settings.demo = True
        settings.data_dir = settings.data_dir / "demo"

    try:
        server = make_server(settings)
    except OSError as err:
        sys.exit("Could not start on port %d (%s). Try: python3 server.py --port 8001" % (settings.port, err))

    shown_host = "127.0.0.1" if settings.host in ("0.0.0.0", "") else settings.host
    url = "http://%s:%d" % (shown_host, settings.port)
    print("\n  %s is running at  %s" % (settings.app_name, url))
    if free:
        print("  FREE VERSION: each student pays with their own DeepSeek key, entered in the page.")
        print("  No key on this computer is used%s." % (" (the one in .env is ignored)" if ignored_key else ""))
    if settings.demo:
        why = "--demo" if args.demo else "no DEEPSEEK_API_KEY in .env"
        print("  DEMO MODE (%s): replies are a fixed script, no model is connected." % why)
    else:
        print("  solver: %s (effort %s)   tutor: %s   vision: %s" % (
            settings.solver_model, settings.solver_effort, settings.tutor_model, settings.vision_model))
    print("  Press Ctrl+C to stop.\n")

    if args.open:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.")


if __name__ == "__main__":
    main()
