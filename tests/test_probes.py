"""Probe / scoring / stress behaviour."""
from __future__ import annotations

import pytest

from llmtools.probes import (classify_error, demo_results, probe_model,
                             provider_of, score_result, stability_of, stress_combo,
                             verify_combo)


@pytest.mark.parametrize("code,body,expected", [
    ("http_410", "model reached end of life", "EOL/已下线"),
    ("http_404", "no active credentials for provider", "无凭证/模型不存在"),
    ("http_401", "missing api key", "鉴权失败"),
    ("http_403", "not available in the current token plan", "无权限/套餐不含"),
    ("http_429", "rate limit", "限流"),
    ("http_500", "error sending request", "上游/网关错误"),
    ("TimeoutError", "timed out", "超时"),
    ("http_400", "free launch period ended", "免费期结束/转收费"),
    ("http_400", "Insufficient credits", "余额不足"),
    ("http_400", "no available model instance", "无可用实例"),
    ("bad_json", "<html>", "非 JSON 响应"),
    ("http_418", "teapot", "其他"),
])
def test_classify_error(code, body, expected):
    assert classify_error(code, body) == expected


def test_provider_of_handles_missing_slash():
    assert provider_of("nvidia/model-x") == "nvidia"
    assert provider_of("bare-model") == "unknown"


def test_score_prefers_agent_capable_model():
    plain = score_result(True, 1.0, agent_ok=False, tool_ok=False, tok_s=5, latency_ms=1000)
    agentic = score_result(True, 1.0, agent_ok=True, tool_ok=True, tok_s=5, latency_ms=1000)
    assert agentic > plain


def test_score_punishes_flaky_model():
    stable = score_result(True, 1.0, True, True, 5, 1000)
    flaky = score_result(True, 0.5, True, True, 5, 1000)
    assert stable > flaky


def test_score_is_zero_when_unusable_and_never_exceeds_100():
    assert score_result(False, 0, False, False, 0, 0) == 0
    assert score_result(True, 1.0, True, True, 50, 1) <= 100


def test_stability_labels():
    assert stability_of(1.0) == "stable"
    assert stability_of(0.5) == "flaky"
    assert stability_of(0) == "down"


def test_probe_marks_agent_ready_only_with_tool_calls(gateway):
    res = probe_model(gateway, "ok/alpha", timeout=5, mode="both")
    assert res["status"] == "usable"
    assert res["agent_ready"] is True
    assert res["error_kind"] == ""


def test_probe_flags_talker_that_never_calls_tools(gateway):
    """A model that answers but refuses to call tools must not enter an agent pool."""
    res = probe_model(gateway, "noagent/delta", timeout=5, mode="both")
    assert res["status"] == "usable"
    assert res["agent_ready"] is False
    assert res["error_kind"] == "未调用工具"


def test_probe_reasoning_model_is_usable_but_not_agent_ready(gateway):
    res = probe_model(gateway, "reason/gamma", timeout=5, mode="both")
    assert res["status"] == "usable"
    assert res["agent_ready"] is False


def test_probe_records_failure_reason(gateway):
    res = probe_model(gateway, "ratelimit/zeta", timeout=5, mode="both")
    assert res["status"] == "failed"
    assert res["error_kind"] == "限流"
    assert res["score"] == 0


def test_probe_repeat_detects_flakiness(gateway):
    res = probe_model(gateway, "flaky/iota", timeout=5, mode="basic", repeat=2)
    assert res["pass_count"] == 1
    assert res["pass_rate"] == 0.5
    assert res["stability"] == "flaky"
    assert res["status"] == "usable"  # usable, but visibly unreliable


def test_verify_combo(gateway):
    assert verify_combo(gateway, "ok/beta", timeout=5)["ok"] is True


def test_stress_reports_route_and_tool_separately(gateway):
    stats = stress_combo(gateway, "ok/alpha", rounds=6, workers=3, timeout=5)
    assert stats["ok_rate"] == 100.0
    assert stats["tool_rate"] == 100.0
    assert stats["p95"] >= stats["p50"]
    assert stats["rounds"] == 6


def test_stress_counts_non_tool_answer_as_routed_only(gateway):
    stats = stress_combo(gateway, "noagent/delta", rounds=4, workers=2, timeout=5)
    assert stats["ok_rate"] == 100.0
    assert stats["tool_rate"] == 0.0


def test_stress_surfaces_failure_kinds(gateway):
    stats = stress_combo(gateway, "ratelimit/zeta", rounds=3, workers=1, timeout=5)
    assert stats["ok_rate"] == 0.0
    assert stats["fail_kinds"][0][0] == "限流"


def test_demo_results_are_self_consistent():
    rows = demo_results()
    assert len(rows) == 7
    assert all({"model", "status", "score", "pass_rate"} <= set(r) for r in rows)
    assert sum(1 for r in rows if r["status"] == "usable") == 4
