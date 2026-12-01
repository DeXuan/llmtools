"""Gateway transport tests against the in-process fake server."""
from __future__ import annotations

import time

import pytest

from llmtools.gateway import Gateway


def test_models_lists_everything(gateway, fake_gateway):
    ids = [m["id"] for m in gateway.models()]
    assert "ok/alpha" in ids
    assert len(ids) == len(fake_gateway.models)


def test_chat_success_shape(gateway):
    res = gateway.chat("ok/alpha", [{"role": "user", "content": "hi"}], max_tokens=16)
    assert res["ok"] is True
    assert res["content"].startswith("OK")
    assert res["completion_tokens"] == 12
    assert res["ms"] > 0


def test_chat_reasoning_only_counts_as_answered(gateway):
    """Reasoning models put the answer in reasoning_content; that is not an error."""
    res = gateway.chat("reason/gamma", [{"role": "user", "content": "hi"}], max_tokens=16)
    assert res["ok"] is True
    assert res["reasoning_chars"] > 0


def test_chat_maps_http_errors_without_raising(gateway):
    res = gateway.chat("fail401/eps", [{"role": "user", "content": "hi"}])
    assert res["ok"] is False
    assert res["status"] == 401
    assert res["err_code"] == "http_401"


def test_chat_handles_sse_body_even_when_stream_false(gateway):
    res = gateway.chat("sse/one", [{"role": "user", "content": "hi"}])
    assert res["ok"] is True
    assert res["content"] == "OK"


def test_chat_flags_non_json_body(gateway):
    res = gateway.chat("badjson/one", [{"role": "user", "content": "hi"}])
    assert res["ok"] is False
    assert res["err_code"] == "bad_json"


def test_chat_reports_timeout_without_hanging(gateway):
    started = time.perf_counter()
    res = gateway.chat("slow/theta", [{"role": "user", "content": "hi"}], timeout=0.15)
    assert res["ok"] is False
    assert res["err_code"] == "TimeoutError"
    assert time.perf_counter() - started < 2


def test_keepalive_connection_is_reused(fake_gateway):
    """A pooled socket must survive many requests; reconnecting each time is the bug
    this replaced. If the server closed it we would see a transport error here."""
    gw = Gateway(fake_gateway.base, "k", timeout=5, retries=1)
    try:
        for _ in range(12):
            assert gw.chat("ok/alpha", [{"role": "user", "content": "hi"}])["ok"] is True
    finally:
        gw.close()


def test_unreachable_gateway_returns_error_not_exception():
    gw = Gateway("http://127.0.0.1:9/v1", "k", timeout=1, retries=0)
    res = gw.chat("ok/alpha", [{"role": "user", "content": "hi"}])
    assert res["ok"] is False
    assert res["err_code"]


def test_models_raises_on_broken_gateway():
    gw = Gateway("http://127.0.0.1:9/v1", "k", timeout=1, retries=0)
    with pytest.raises(RuntimeError):
        gw.models()
