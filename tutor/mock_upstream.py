"""A stand-in for the DeepSeek API, for demo mode and offline tests.

It speaks the same wire format (POST /chat/completions, chunked server-sent
events with reasoning_content, content and a final usage chunk), so the real
client code in llm.py is exercised end to end. Its replies are a fixed script
for one example problem; it does no mathematics.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Tuple

from .agent import MARKER

DEMO_SIGNATURE = "x^3-3x^2-9x+2"
# A made-up key the stand-in treats as an account with no money left (402).
EMPTY_BALANCE_KEY = "empty-balance"

DEMO_PROBLEM = (
    "已知函数 $f(x)=x^3-3x^2-9x+2$。\n"
    "(1) 求 $f(x)$ 的单调区间；\n"
    "(2) 求 $f(x)$ 在区间 $[-2,2]$ 上的最大值和最小值。"
)

DEMO_SOLUTION = """【模块】函数与导数
【考点】利用导数研究函数的单调性、闭区间上函数的最值
【难度】基础
【题目问题】无
【思路】三次函数的单调性由导数的符号决定，先求导并因式分解。闭区间上的最值只可能出现在区间内的极值点和两个端点，逐个比较函数值即可。
【解答】
第 1 步（求导并分解）：$f'(x)=3x^2-6x-9=3(x-3)(x+1)$。
第 2 步（判断符号）：令 $f'(x)>0$，得 $x<-1$ 或 $x>3$；令 $f'(x)<0$，得 $-1<x<3$。
第 3 步（写单调区间）：$f(x)$ 的单调递增区间为 $(-\\infty,-1)$ 和 $(3,+\\infty)$，单调递减区间为 $(-1,3)$。
第 4 步（找候选点）：在 $[-2,2]$ 内，极值点只有 $x=-1$；再加上端点 $x=-2$、$x=2$。
第 5 步（比较函数值）：$f(-2)=0$，$f(-1)=7$，$f(2)=-20$。
【答案】(1) 增区间 $(-\\infty,-1)$，$(3,+\\infty)$；减区间 $(-1,3)$。(2) 最大值 $7$，最小值 $-20$。
【易错点】
- 两个增区间不能用并集符号 $\\cup$ 连接。
- 求最值时漏掉端点，或把区间外的极值点 $x=3$ 也算进去。
【检验】$f(x)$ 在 $[-2,-1]$ 上递增、在 $[-1,2]$ 上递减，所以最大值在 $x=-1$ 处取到，最小值在两个端点中较小者处取到，与计算一致。
【图像】
范围 x -3 5
范围 y -30 12
函数 x^3-3x^2-9x+2
解 点 -1 7 极大值点
解 点 3 -25 极小值点
解 点 -2 0
解 点 2 -20
【把握】高"""

DEMO_FIGURE = "范围 x -3 5\n函数 x^3-3x^2-9x+2"

DEMO_DRAFT = """【考点】利用导数研究单调性、闭区间上的最值
【关键步骤】
1. $f'(x)=3x^2-6x-9=3(x-3)(x+1)$。
2. $f'(x)>0$ 得 $x<-1$ 或 $x>3$；$f'(x)<0$ 得 $-1<x<3$。
3. 在 $[-2,2]$ 上比较 $f(-2)=0$，$f(-1)=7$，$f(2)=-20$。
【答案】(1) 增区间 $(-\\infty,-1)$，$(3,+\\infty)$；减区间 $(-1,3)$。(2) 最大值 $7$，最小值 $-20$。"""

GENERIC_DRAFT = "【考点】演示\n【关键步骤】\n1. 演示模式下没有真实的解答。\n【答案】演示模式下不提供答案。"

GENERIC_SOLUTION = """【模块】其他
【考点】演示
【难度】基础
【题目问题】无
【思路】演示模式下没有连接模型，这里没有真实的解答。
【解答】
第 1 步（演示）：无。
【答案】演示模式下不提供答案。
【易错点】
- 无
【检验】无
【把握】低"""

DEMO_TURNS = [
    "好，那我们从第 (1) 问开始。要判断 $f(x)$ 在哪里增、在哪里减，你觉得应该先求什么？",
    "对，先求导。你来算：$f'(x)=$ ？算出来之后，试着把它因式分解。",
    "$f'(x)=3x^2-6x-9=3(x-3)(x+1)$，分解得很干净。接下来：$f'(x)>0$ 时 $x$ 在什么范围？把单调区间写出来。",
    "单调区间没问题：在 $(-\\infty,-1)$ 和 $(3,+\\infty)$ 上递增，在 $(-1,3)$ 上递减。注意两个增区间之间用“和”或逗号隔开，不要写成并集 $\\cup$，这是阅卷时常见的扣分点。\n\n第 (2) 问：在 $[-2,2]$ 上找最值，需要比较哪几个点的函数值？",
    "三个点找对了。分别算出 $f(-2)$、$f(-1)$、$f(2)$，然后告诉我最大值和最小值。",
    "$f(-2)=0$，$f(-1)=7$，$f(2)=-20$，所以最大值是 $7$，最小值是 $-20$，完全正确。你在第 (2) 问主动把极值点 $x=-1$ 和两个端点放在一起比较，而且没有把区间外的 $x=3$ 算进去，这一步做得很到位。\n" + MARKER,
]

DEMO_HINTS = {
    1: "这是一个“单调性”问题。高中阶段判断三次函数的增减，最直接的工具是什么？想一想导数的符号和单调性之间的关系。",
    2: "先求 $f'(x)$，把它因式分解，再分别解不等式 $f'(x)>0$ 和 $f'(x)<0$。导数为正的区间是增区间，为负的区间是减区间。",
    3: "$f'(x)=3x^2-6x-9=3(x^2-2x-3)$。括号里的二次式还能分解成两个一次因式的乘积。这一步由你来完成，然后写出 $f'(x)>0$ 的解集。",
}

DEMO_FULL = """**答案**：(1) 增区间 $(-\\infty,-1)$，$(3,+\\infty)$，减区间 $(-1,3)$；(2) 最大值 $7$，最小值 $-20$。

**解：**

(1) $f'(x)=3x^2-6x-9=3(x-3)(x+1)$。

令 $f'(x)>0$，得 $x<-1$ 或 $x>3$；令 $f'(x)<0$，得 $-1<x<3$。

所以 $f(x)$ 的单调递增区间为 $(-\\infty,-1)$ 和 $(3,+\\infty)$，单调递减区间为 $(-1,3)$。

(2) 由 (1) 知，$f(x)$ 在 $[-2,-1]$ 上单调递增，在 $[-1,2]$ 上单调递减。

$$f(-2)=0,\\quad f(-1)=7,\\quad f(2)=-20$$

所以 $f(x)$ 在 $[-2,2]$ 上的最大值为 $7$，最小值为 $-20$。

最关键的一步是把 $f'(x)$ 因式分解，符号一目了然。"""

DEMO_CORRECTION = "刚才的解答在第 (2) 问有一处需要更正，下面是核对后的完整解答。\n\n" + DEMO_FULL

JUDGE_AGREES = "一致\n两份答案的最终结果相同。"

DEMO_GRADE_PARTIAL = """**估分**：10 / 13

- ✓ 求导并因式分解（3 分）：“$f'(x)=3x^2-6x-9=3(x-3)(x+1)$”。
- ✓ 解不等式并写出单调区间（4 分）。
- 半对 列出候选点并比较函数值（4 分，得 2 分）：算了 $f(-2)$ 和 $f(-1)$，漏了端点 $x=2$。
- ✓ 下结论（2 分中得 1 分）：最大值正确，最小值没有写。

第一处实质性错误在第 (2) 问：比较函数值时漏掉了右端点 $x=2$，所以没有得到最小值。

书写上，两个增区间之间不要用 $\\cup$。

最该先改的：把 $f(2)$ 补上，再写出最小值。"""

DEMO_GRADE_FULL = """**估分**：13 / 13

- ✓ 求导并因式分解（3 分）。
- ✓ 解不等式并写出单调区间（4 分）。
- ✓ 列出候选点并比较函数值（4 分）。
- ✓ 下结论（2 分）。

没有实质性错误，书写也规范。"""

DEMO_REVIEW = "【卡点】第 (2) 问求最值时，不确定要比较哪几个点的函数值\n【错因】思路没打开\n【建议】闭区间上求最值，先列出区间内的极值点和两个端点，再逐个比较。"

DEMO_SUMMARY = """**考点**：利用导数求单调区间、闭区间上的最值。

**关键一步**：求导后先因式分解，再看符号。只要题目问“单调”“最值”“极值”，而函数又不是基本初等函数，就先想到求导。

**易错点**：两个增区间不能用 $\\cup$ 连接；求闭区间最值时，只比较区间内的极值点和两个端点。

**下次怎么想**：闭区间最值 = 区间内的极值点 + 端点，列出来逐个比。"""

DEMO_VARIANT = (
    "已知函数 $f(x)=x^3-6x^2+9x+1$。\n"
    "(1) 求 $f(x)$ 的单调区间；\n"
    "(2) 求 $f(x)$ 在区间 $[0,4]$ 上的最大值和最小值。"
)

DEMO_WORK = "$f'(x)=3x^2-6x-9$\n\n令 $f'(x)=0$，得 $x=-1$ 或 $x=3$"

GENERIC_REPLY = (
    "（演示模式）现在没有连接模型，所以我没法真的看你的这一步。在 .env 里填入 DEEPSEEK_API_KEY "
    "并重新启动之后，这里会是老师针对你这一步的回应。\n\n想看完整的引导流程，可以回到首页选第一道示例题。"
)


def scripted_reply(body: Dict[str, Any], judge_verdict: str = JUDGE_AGREES) -> str:
    messages: List[Dict[str, Any]] = body.get("messages") or []
    system = next((m["content"] for m in messages if m.get("role") == "system" and isinstance(m.get("content"), str)), "")
    last = messages[-1] if messages else {"content": ""}
    last_content = last.get("content")

    if isinstance(last_content, list):  # a photo: the reader role
        prompt = " ".join(part.get("text", "") for part in last_content if part.get("type") == "text")
        return DEMO_WORK if "解题步骤" in prompt else DEMO_PROBLEM
    if "变式题" in system and "命题人" in system:
        return DEMO_VARIANT
    if "绘图助手" in system and MARKER not in system:  # the quick figure
        return DEMO_FIGURE if DEMO_SIGNATURE in str(last_content) else "无"
    if "【卡点】" in system and MARKER not in system:  # the 错题本 diagnosis
        return DEMO_REVIEW
    if "针对性练习题" in system and MARKER not in system:  # practice for a weak point
        return DEMO_VARIANT
    if "【待判答案】" in system and MARKER not in system:  # the judge role
        return judge_verdict
    if "解答草稿" in system and MARKER not in system:  # the draft role
        return DEMO_DRAFT if DEMO_SIGNATURE in str(last_content) else GENERIC_DRAFT
    if "【把握】" in system and MARKER not in system:  # the solver role
        return DEMO_SOLUTION if DEMO_SIGNATURE in str(last_content) else GENERIC_SOLUTION
    if MARKER in system:  # the tutor role
        if DEMO_SIGNATURE not in system:
            return GENERIC_REPLY
        text = str(last_content)
        if text.startswith("〔提示"):
            level = next((n for n in (1, 2, 3) if str(n) in text), 1)
            return DEMO_HINTS[level]
        if text.startswith("〔完整解答〕"):
            return DEMO_FULL
        if text.startswith("〔核对更正〕"):
            return DEMO_CORRECTION
        if text.startswith("〔批改〕"):
            return DEMO_GRADE_FULL if "-20" in text else DEMO_GRADE_PARTIAL
        if text.startswith("〔方法总结〕"):
            return DEMO_SUMMARY
        written = [m for m in messages if m.get("role") == "user" and not str(m.get("content")).startswith("〔")]
        turn = max(len(written) - 2, 0)  # minus the hidden opening request and this message
        return DEMO_TURNS[min(turn, len(DEMO_TURNS) - 1)]
    return "（演示模式）"


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _chunk(self, payload: bytes) -> None:
        self.wfile.write(("%X\r\n" % len(payload)).encode("ascii") + payload + b"\r\n")
        self.wfile.flush()

    def _sse(self, obj: Any) -> None:
        text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
        self._chunk(("data: " + text + "\n\n").encode("utf-8"))

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if not self.path.endswith("/chat/completions"):
            self._plain(404, {"error": {"message": "not found"}})
            return
        if self._refused():
            return
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            self._plain(400, {"error": {"message": "invalid json"}})
            return
        self.server.requests.append(body)  # type: ignore[attr-defined]
        delay = self.server.delay  # type: ignore[attr-defined]

        reply = scripted_reply(body, self.server.judge_verdict)  # type: ignore[attr-defined]
        # Tests can make the hidden roles slow: server.slow = [("text in the system prompt", seconds)].
        system = next((m.get("content") for m in body.get("messages") or [] if m.get("role") == "system"), "")
        if isinstance(system, str) and MARKER not in system:
            for needle, seconds in self.server.slow:  # type: ignore[attr-defined]
                if needle in system:
                    time.sleep(seconds)
                    break
        thinking = (body.get("thinking") or {}).get("type") != "disabled"

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self._chunk(b": keep-alive\n\n")
            reasoning_tokens = 0
            if thinking:
                for piece in ("先看题目考什么，", "再对照学生这一步。"):
                    self._sse({"choices": [{"index": 0, "delta": {"reasoning_content": piece}}]})
                    reasoning_tokens += len(piece)
                    time.sleep(delay * 4)
            step = 6
            for i in range(0, len(reply), step):
                self._sse({"choices": [{"index": 0, "delta": {"content": reply[i:i + step]}}]})
                time.sleep(delay)
            prompt_tokens = sum(len(str(m.get("content"))) for m in body.get("messages") or [])
            self._sse({
                "choices": [],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": len(reply) + reasoning_tokens,
                    "prompt_cache_hit_tokens": prompt_tokens // 2,
                    "completion_tokens_details": {"reasoning_tokens": reasoning_tokens},
                },
            })
            self._sse("[DONE]")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True

    def _refused(self) -> bool:
        """Answer 401 for a missing or bad key and 402 for one with no money. Notes every key seen."""
        sent = self.headers.get("Authorization", "")
        self.server.keys.append(sent[7:] if sent.startswith("Bearer ") else sent)  # type: ignore[attr-defined]
        if sent in ("", "Bearer ") or sent.startswith("Bearer bad-"):
            self._plain(401, {"error": {"message": "Authentication Fails"}})
            return True
        if sent == "Bearer " + EMPTY_BALANCE_KEY:
            self._plain(402, {"error": {"message": "Insufficient Balance"}})
            return True
        return False

    def do_GET(self) -> None:
        """GET /user/balance, in the shape of https://api-docs.deepseek.com/api/get-user-balance."""
        if not self.path.endswith("/user/balance"):
            self._plain(404, {"error": {"message": "not found"}})
            return
        sent = self.headers.get("Authorization", "")
        self.server.keys.append(sent[7:] if sent.startswith("Bearer ") else sent)  # type: ignore[attr-defined]
        if sent in ("", "Bearer ") or sent.startswith("Bearer bad-"):
            self._plain(401, {"error": {"message": "Authentication Fails"}})
        elif sent == "Bearer " + EMPTY_BALANCE_KEY:
            self._plain(200, {"is_available": False, "balance_infos": [
                {"currency": "CNY", "total_balance": "0.00", "granted_balance": "0.00", "topped_up_balance": "0.00"}]})
        else:
            self._plain(200, {"is_available": True, "balance_infos": [
                {"currency": "CNY", "total_balance": "12.34", "granted_balance": "0.00", "topped_up_balance": "12.34"}]})

    def _plain(self, status: int, obj: Any) -> None:
        payload = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True


def start_mock(delay: float = 0.02) -> Tuple[ThreadingHTTPServer, str]:
    """Start the stand-in API on a free local port. Returns (server, base_url)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    server.daemon_threads = True
    server.requests = []  # type: ignore[attr-defined]
    server.keys = []  # type: ignore[attr-defined]  # every key a request arrived with, in order
    server.delay = delay  # type: ignore[attr-defined]
    server.slow = []  # type: ignore[attr-defined]
    server.judge_verdict = JUDGE_AGREES  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]
