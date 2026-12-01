"""Shared fixtures: a fake OpenAI-compatible gateway running in-process.

Tests must not depend on the real 9router. A local HTTP server gives us the thing
that actually matters — real sockets, real keep-alive behaviour, real timeouts,
real SSE — while keeping every model's behaviour deterministic.

Model naming convention drives behaviour:
    ok/<name>         always answers
    reason/<name>     only returns reasoning_content (no content)
    noagent/<name>    answers, but never emits tool_calls
    fail401/...       401
    ratelimit/...     429
    eol/...           410 "end of life"
    slow/<name>       sleeps before answering
    flaky/<name>      fails on odd-numbered attempts
    sse/<name>        ignores stream:false and answers with SSE
    badjson/...       200 with an HTML body
    refine/<name>     a valid rewriter answer (JSON, no prose)
    refinesame/...    a rewriter that answers the same thing for every input
    echo/<name>       echoes the user message back verbatim
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "skill-distiller"))

MODELS = ["ok/alpha", "ok/beta", "reason/gamma", "noagent/delta",
          "fail401/eps", "ratelimit/zeta", "eol/eta", "slow/theta", "flaky/iota"]

REFINED_FIXED = json.dumps({
    "title": "代理劫持把本机服务误判成宕机",
    "symptom": "访问 localhost 返回 502 upstream connect failed",
    "cause": "系统代理劫持了回环请求并伪造 502",
    "fix": "curl 加 --noproxy '*' 重试",
    "criterion": "拿到真正的 ECONNREFUSED 才算服务未启动",
    "forbid": "不要用普通 curl 判断本机服务存活",
}, ensure_ascii=False)


def _user_text(payload) -> str:
    for msg in payload.get("messages") or []:
        if msg.get("role") == "user":
            return msg.get("content") or ""
    return ""


def _prompt_source(payload) -> str:
    """The memory block the refine prompt handed over, between the <<< >>> fences."""
    user = _user_text(payload)
    match = re.search(r"<<<\s*(.*?)\s*>>>", user, re.S)
    return (match.group(1) if match else user).strip()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # exercise keep-alive for real

    def log_message(self, *args):  # silence request spam during tests
        pass

    # ------------------------------------------------------------------ helpers
    def _send(self, code: int, payload, ctype="application/json", extra=None):
        body = payload.encode("utf-8") if isinstance(payload, str) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _count(self, model: str) -> int:
        with self.server.lock:
            self.server.calls[model] = self.server.calls.get(model, 0) + 1
            return self.server.calls[model]

    # --------------------------------------------------------------------- GET
    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._send(200, {"object": "list",
                             "data": [{"id": m, "owned_by": m.split("/")[0]} for m in MODELS]})
            return
        self._send(404, {"error": "not found"})

    # -------------------------------------------------------------------- POST
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except Exception:
            self._send(400, {"error": "bad json"})
            return

        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._send(404, {"error": "not found"})
            return

        model = payload.get("model", "")
        has_tools = bool(payload.get("tools"))
        n = self._count(model)

        if model.startswith("fail401"):
            self._send(401, {"error": {"message": "missing api key"}})
            return
        if model.startswith("ratelimit"):
            self._send(429, {"error": {"message": "rate limit exceeded, rpm"}})
            return
        if model.startswith("eol"):
            self._send(410, {"error": {"message": "model reached end of life"}})
            return
        if model.startswith("badjson"):
            self._send(200, "<html>gateway error page</html>", ctype="text/html")
            return
        if model.startswith("flaky") and n % 2 == 1:
            self._send(503, {"error": {"message": "upstream unavailable"}})
            return

        if model.startswith("slow"):
            time.sleep(0.6)

        wants_tool = has_tools and not model.startswith("noagent") and not model.startswith("reason")

        if model.startswith("sse"):
            chunks = [
                'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n',
                "data: [DONE]\n\n",
            ]
            body = "".join(chunks).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if model.startswith("echo"):
            # Refinement tests: return whatever the request asked for, verbatim.
            self._send(200, {"choices": [{"message": {"content": _user_text(payload)},
                                          "finish_reason": "stop"}]})
            return

        if model.startswith("refinesame"):
            # A rewriter that collapses every input onto the same advice. Used to
            # prove that post-refine dedupe works: the source blocks differ, the
            # rewritten结论 does not.
            self._send(200, {"choices": [{"message": {"content": REFINED_FIXED},
                                          "finish_reason": "stop"}],
                             "usage": {"prompt_tokens": 200, "completion_tokens": 90}})
            return

        if model.startswith("refine"):
            # A well-behaved rewriter: valid JSON, no prose, no fences. The answer
            # is derived from the source block so two different memories do not
            # come back identical — which would (correctly) trip the dedupe.
            source = _prompt_source(payload)
            body = json.dumps({
                "title": source[:22] or "代理劫持把本机服务误判成宕机",
                "symptom": f"现象：{source[:18]}",
                "cause": f"根因：{source[18:40] or '系统代理劫持回环请求'}",
                "fix": f"正解：{source[40:70] or 'curl 加 --noproxy 重试'}",
                "criterion": "拿到真正的 ECONNREFUSED 才算服务未启动",
                "forbid": "不要用普通 curl 判断本机服务存活",
            }, ensure_ascii=False)
            self._send(200, {
                "choices": [{"message": {"content": body}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 90},
            })
            return

        message = {"role": "assistant", "content": "OK"}
        if model.startswith("reason"):
            message = {"role": "assistant", "content": "", "reasoning_content": "thinking..."}
        if wants_tool:
            message["tool_calls"] = [{
                "id": "call_1", "type": "function",
                "function": {"name": "get_weather", "arguments": '{"city":"Shanghai"}'},
            }]
            message["content"] = ""
        self._send(200, {
            "id": "chatcmpl-test",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 12},
        })


@pytest.fixture(scope="session")
def fake_gateway():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.lock = threading.Lock()
    server.calls = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}/v1"
    yield type("GW", (), {"base": base, "models": MODELS, "server": server})()
    server.shutdown()
    server.server_close()


@pytest.fixture()
def gateway(fake_gateway):
    from llmtools.gateway import Gateway
    gw = Gateway(fake_gateway.base, "test-key", timeout=5, retries=0)
    yield gw
    gw.close()


@pytest.fixture()
def state(tmp_path):
    from llmtools.state import State
    return State(tmp_path / "state.db")


@pytest.fixture()
def combo_db(tmp_path):
    """A minimal stand-in for the 9router database."""
    import sqlite3
    path = tmp_path / "data.sqlite"
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE combos(
        id TEXT PRIMARY KEY, name TEXT UNIQUE, kind TEXT, models TEXT,
        createdAt TEXT, updatedAt TEXT)""")
    con.execute("""CREATE TABLE apiKeys(
        id TEXT PRIMARY KEY, name TEXT, key TEXT, isActive INTEGER, createdAt TEXT)""")
    con.commit()
    con.close()
    return path
