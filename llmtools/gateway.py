"""OpenAI-compatible HTTP client.

Two things matter for a probe tool and both were wrong in v1:

1. `urllib` opens a new TCP (and TLS) connection per request. Probing 50 models
   paid 50 handshakes. A thread-local keep-alive pool removes that cost, which
   matters most for remote HTTPS gateways where a handshake is ~100ms.
2. A dropped idle connection looks exactly like an upstream failure. Retrying
   transport errors (only) keeps a stale pooled socket from being reported as a
   dead model. "Transport error" here means *the socket died mid-conversation* —
   RemoteDisconnected, BadStatusLine, ConnectionResetError, BrokenPipeError. A
   refused connection is deliberately NOT retried: nothing is listening, and
   retrying only delays a diagnosis the user needs immediately.
   HTTP status codes are never retried either: a 429 must stay a 429, otherwise
   the tool hides the rate limit it exists to expose.
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from .util import parse_body, redact

UA = "llmtools/2.0 (+https://github.com/DeXuan/llmtools)"

_LOCAL = threading.local()


def _pool() -> dict:
    pool = getattr(_LOCAL, "pool", None)
    if pool is None:
        pool = {}
        _LOCAL.pool = pool
    return pool


@dataclass
class Reply:
    status: int
    body: str
    ms: float
    attempts: int = 1
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and 200 <= self.status < 300

    def json(self):
        return parse_body(self.body)


class Gateway:
    def __init__(self, base_url: str, api_key: str = "", timeout: int = 45, retries: int = 1):
        self.base_url = (base_url or "").rstrip("/")
        parsed = urlparse(self.base_url)
        self.scheme = parsed.scheme or "http"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.prefix = parsed.path.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.retries = max(0, retries)

    # ---------------------------------------------------------------- transport
    def _key(self):
        return (self.scheme, self.host, self.port)

    def _connect(self):
        pool = _pool()
        conn = pool.get(self._key())
        if conn is None:
            if self.scheme == "https":
                conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout)
            else:
                conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            pool[self._key()] = conn
        return conn

    def _drop(self):
        pool = _pool()
        conn = pool.pop(self._key(), None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def close(self):
        self._drop()

    def request(self, method: str, path: str, payload=None, timeout: int | None = None) -> Reply:
        body = None
        headers = {"Accept": "application/json", "User-Agent": UA}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key

        timeout = timeout or self.timeout
        url = self.prefix + path
        last_exc: Exception | None = None

        for attempt in range(1, self.retries + 2):
            conn = self._connect()
            try:
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                started = time.perf_counter()
                conn.request(method, url, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                ms = (time.perf_counter() - started) * 1000
                if resp.will_close:
                    self._drop()
                text = raw.decode("utf-8", "replace")
                return Reply(status=resp.status, body=text, ms=ms, attempts=attempt)
            except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                    ConnectionResetError, BrokenPipeError, ConnectionAbortedError) as exc:
                # A pooled socket died while idle. Reconnect once before blaming the model.
                self._drop()
                last_exc = exc
                continue
            except (socket.timeout, TimeoutError) as exc:
                self._drop()
                return Reply(status=0, body="", ms=timeout * 1000, attempts=attempt,
                             error=type(exc).__name__)
            except OSError as exc:
                self._drop()
                return Reply(status=0, body="", ms=0, attempts=attempt, error=type(exc).__name__)

        name = type(last_exc).__name__ if last_exc else "Unknown"
        return Reply(status=0, body="", ms=0, attempts=self.retries + 1, error=name)

    # ------------------------------------------------------------------- calls
    def models(self, timeout: int | None = None) -> list:
        reply = self.request("GET", "/models", timeout=timeout)
        if not reply.ok:
            raise RuntimeError(f"GET /models failed: {reply.status or reply.error} "
                               f"{redact(reply.body, self.api_key)[:200]}")
        data = reply.json() or {}
        items = data.get("data")
        return items if isinstance(items, list) else []

    def chat(self, model: str, messages: list, tools: list | None = None,
             max_tokens: int = 48, timeout: int | None = None, temperature: float = 0) -> dict:
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        reply = self.request("POST", "/chat/completions", payload, timeout=timeout)
        if reply.error:
            return {"ok": False, "ms": reply.ms, "status": 0,
                    "err_code": reply.error, "err_body": reply.error,
                    "content": "", "tool_calls": 0, "finish": "", "reasoning_chars": 0,
                    "prompt_tokens": 0, "completion_tokens": 0}

        data = reply.json()
        if reply.status >= 400 or not isinstance(data, dict):
            return {"ok": False, "ms": reply.ms, "status": reply.status,
                    "err_code": f"http_{reply.status}" if reply.status >= 400 else "bad_json",
                    "err_body": redact(reply.body, self.api_key)[:400],
                    "content": "", "tool_calls": 0, "finish": "", "reasoning_chars": 0,
                    "prompt_tokens": 0, "completion_tokens": 0}

        try:
            choice = (data.get("choices") or [{}])[0] or {}
        except Exception:
            choice = {}
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        # Reasoning-only models put the whole answer in a sibling field. Treating
        # that as "empty response" used to kill 3 healthy models per scan.
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        tool_calls = msg.get("tool_calls") or []
        usage = data.get("usage") or {}
        effective = content or reasoning
        return {
            "ok": bool(effective or tool_calls),
            "ms": reply.ms,
            "status": reply.status,
            # Full text: the distiller parses JSON out of this. Callers that store
            # it (probe results) truncate it themselves.
            "content": (effective or "")[:8000],
            "reasoning_chars": len(reasoning),
            "tool_calls": len(tool_calls),
            "finish": choice.get("finish_reason") or "",
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "err_code": "",
            "err_body": "",
        }
