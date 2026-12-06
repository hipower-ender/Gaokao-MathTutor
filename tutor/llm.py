"""A small DeepSeek client built on the standard library.

DeepSeek's API is OpenAI-compatible: POST {base_url}/chat/completions.
Everything is requested as a stream, so long "thinking" calls never sit on an
idle connection and the tutor's words can be shown as they arrive.

Request fields used here (https://api-docs.deepseek.com, read 2026-12-05):
  thinking          {"type": "enabled" | "disabled"}   (enabled is the API default)
  reasoning_effort  "low" | "high" | "max"             (only with thinking enabled)
  stream_options    {"include_usage": true}            (token counts in the last chunk)
Streamed chunks carry delta.reasoning_content (the model's thinking) and
delta.content (the answer).
"""
from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request
from typing import Any, Dict, Iterator, List, Optional, Tuple


class LLMError(Exception):
    """A failure the student can be told about. `message_zh` is shown in the app.

    `code` names the failures the page reacts to: "key_required" (free mode and no
    key was sent), "key_invalid" (the API refused the key) and "balance" (the key's
    account has run out of money).
    """

    def __init__(self, message_zh: str, detail: str = "", code: str = "") -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh
        self.detail = detail
        self.code = code


# https://api-docs.deepseek.com/quick_start/error_codes
HTTP_ERRORS_ZH = {
    400: "请求格式有误（400）。",
    401: "API Key 无效（401）。请检查 .env 里的 DEEPSEEK_API_KEY。",
    402: "DeepSeek 账户余额不足（402）。请到开放平台充值。",
    422: "请求参数有误（422）。",
    429: "请求太频繁（429），请稍后再试。",
    500: "DeepSeek 服务器出错（500），请稍后再试。",
    503: "DeepSeek 服务器繁忙（503），请稍后再试。",
}
# The same failures when the key is the student's own (free mode).
OWN_KEY_ERRORS_ZH = {
    401: "这个 API Key 无效（401）。请在“我的 Key”里检查后重新保存。",
    402: "你的 DeepSeek 账户余额不足（402）。请到 DeepSeek 开放平台充值后再试。",
}
ERROR_CODES = {401: "key_invalid", 402: "balance"}
KEY_REQUIRED_ZH = "这是免费版，做题用的是你自己的 DeepSeek 账户。请先填写你的 API Key。"


def clean_key(raw: Any) -> str:
    """A key in a form that is safe to put in a request header, or "" if it is not one.

    Printable ASCII with no spaces, of a sane length. Nothing else is checked here:
    whether the key works is for the API to say.
    """
    key = raw.strip() if isinstance(raw, str) else ""
    if not 8 <= len(key) <= 200 or not all(33 <= ord(ch) <= 126 for ch in key):
        return ""
    return key


def _ssl_context() -> ssl.SSLContext:
    # Python installed from python.org on macOS ships without root certificates
    # until "Install Certificates.command" is run. If certifi is around, use it.
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


class DeepSeek:
    def __init__(self, api_key: str, base_url: str, timeout: int = 300, own_key: bool = False) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # True when the key belongs to the student using the app (free mode), which
        # changes what an error message tells them to do.
        self.own_key = own_key
        self._ssl = _ssl_context()

    def with_key(self, api_key: str) -> "DeepSeek":
        """A client for the same API that pays with a student's own key.

        The key lives only in the returned object, for as long as a request (and the
        background work it starts) needs it. It is never written to disk or logged.
        """
        twin = DeepSeek.__new__(DeepSeek)
        twin.api_key = api_key
        twin.base_url = self.base_url
        twin.timeout = self.timeout
        twin.own_key = True
        twin._ssl = self._ssl
        return twin

    def _open(self, request: urllib.request.Request, timeout: float):
        """Open a request, turning every failure into an LLMError the student can read."""
        if not self.api_key:
            # Free mode with no key sent: stop here, so nothing is ever charged to anyone else.
            raise LLMError(KEY_REQUIRED_ZH, code="key_required")
        try:
            return urllib.request.urlopen(request, timeout=timeout, context=self._ssl)
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", "replace")[:500]
            message = (self.own_key and OWN_KEY_ERRORS_ZH.get(err.code)) or HTTP_ERRORS_ZH.get(
                err.code, "模型服务返回错误（%d）。" % err.code)
            failure = LLMError(message, detail, ERROR_CODES.get(err.code, ""))
            failure.status = err.code  # type: ignore[attr-defined]
            raise failure
        except urllib.error.URLError as err:
            reason = err.reason
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise LLMError(
                    "这台电脑的 Python 缺少根证书，无法建立安全连接。"
                    "请运行 Python 安装目录里的 Install Certificates.command，或执行 pip install certifi 后重启。",
                    str(reason),
                )
            raise LLMError("连接不上模型服务，请检查网络。", str(reason))
        except (socket.timeout, TimeoutError) as err:
            raise LLMError("连接模型服务超时，请稍后再试。", str(err))

    def balance(self) -> Dict[str, Any]:
        """Ask the API whether this key's account can pay for calls. The question is free.

        GET {base_url}/user/balance (https://api-docs.deepseek.com/api/get-user-balance):
        {"is_available": true, "balance_infos": [{"currency": "CNY", "total_balance": "110.00", ...}]}
        Returns {"available": True | False | None, "balance": "110.00 CNY"}; available is
        None when the service has no such endpoint, so nothing could be learnt.
        """
        request = urllib.request.Request(
            self.base_url + "/user/balance",
            headers={"Accept": "application/json", "Authorization": "Bearer " + self.api_key},
            method="GET",
        )
        try:
            with self._open(request, min(self.timeout, 30)) as response:
                data = json.loads(response.read().decode("utf-8", "replace"))
        except LLMError as err:
            if getattr(err, "status", 0) in (404, 405):
                return {"available": None, "balance": ""}
            raise
        except (ValueError, OSError):
            return {"available": None, "balance": ""}
        if not isinstance(data, dict) or "is_available" not in data:
            return {"available": None, "balance": ""}
        parts = []
        for info in data.get("balance_infos") or []:
            if isinstance(info, dict) and info.get("total_balance") is not None:
                parts.append("%s %s" % (info.get("total_balance"), info.get("currency") or ""))
        return {"available": bool(data.get("is_available")), "balance": "、".join(part.strip() for part in parts)}

    def stream(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        thinking: bool,
        effort: Optional[str] = None,
        usage: Optional[Dict[str, int]] = None,
    ) -> Iterator[Tuple[str, str]]:
        """Yield ("reasoning", text) and ("content", text) pieces as they arrive.

        If `usage` is given it is filled with the call's token counts at the end.
        """
        body: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "thinking": {"type": "enabled" if thinking else "disabled"},
        }
        if thinking and effort:
            body["reasoning_effort"] = effort

        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Authorization": "Bearer " + self.api_key,
            },
            method="POST",
        )
        response = self._open(request, self.timeout)

        try:
            with response:
                for raw in response:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue  # blank separators and ": keep-alive" comments
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if usage is not None and chunk.get("usage"):
                        _record_usage(usage, chunk["usage"])
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("reasoning_content"):
                            yield "reasoning", delta["reasoning_content"]
                        if delta.get("content"):
                            yield "content", delta["content"]
        except (socket.timeout, TimeoutError) as err:
            raise LLMError("模型回复中断（超时），请重试。", str(err))
        except (ConnectionError, OSError) as err:
            raise LLMError("模型回复中断（网络问题），请重试。", str(err))

    def complete(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        thinking: bool,
        effort: Optional[str] = None,
        usage: Optional[Dict[str, int]] = None,
    ) -> str:
        """Run a call to the end and return only the answer text."""
        parts = [text for kind, text in self.stream(messages, model, thinking, effort, usage) if kind == "content"]
        return "".join(parts).strip()


def _record_usage(sink: Dict[str, int], raw: Dict[str, Any]) -> None:
    details = raw.get("completion_tokens_details") or {}
    sink["prompt"] = int(raw.get("prompt_tokens") or 0)
    sink["completion"] = int(raw.get("completion_tokens") or 0)
    sink["cache_hit"] = int(raw.get("prompt_cache_hit_tokens") or 0)
    sink["reasoning"] = int(details.get("reasoning_tokens") or 0)
