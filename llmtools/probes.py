"""What we send, how failures are classified, how survivors are scored.

The core product belief: a short "reply OK" test is not evidence that a model can
serve an agent. A model can answer a one-liner and still fail once a long system
prompt, a tool schema and a multi-step instruction arrive. So every model gets a
basic probe and, if it survives, an agent-shaped probe that requires a real
``tool_calls`` payload — not a polite paragraph explaining that it cannot help.
"""
from __future__ import annotations

import concurrent.futures as cf
import time
from collections import Counter

from .util import percentile

AGENT_SYSTEM = (
    "You are a careful operations agent running on a Windows workstation. "
    "You have tools. When a task needs live data, call the tool first instead of guessing. "
    "After the tool returns, give one short conclusion. Do not invent tool output. "
    "Keep the final answer under 60 Chinese characters."
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get current weather for a city.",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "description": "City name"}},
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_service",
            "description": "Check whether a local service port is listening.",
            "parameters": {
                "type": "object",
                "properties": {"port": {"type": "integer"}},
                "required": ["port"],
            },
        },
    },
]

AGENT_USER = "先调用 get_weather 查询上海现在的天气，然后只回一句：要不要带伞，为什么。"
BASIC_MSGS = [{"role": "user", "content": "Reply with exactly: OK"}]

# Failure → what to actually do about it. Single source of truth: the report and
# the console summary both read this table.
ACTIONS = {
    "限流": "降并发、等冷却；同一 provider 加 key 或换模型",
    "无可用实例": "该账号/套餐下没有此模型实例，换模型或换 provider",
    "余额不足": "充值，或把该 provider 从组合里摘掉",
    "免费期结束/转收费": "从免费组合移除，别再让它参与轮换",
    "EOL/已下线": "从组合与客户端配置中删除",
    "无凭证/模型不存在": "补凭证，或修正模型 ID 拼写",
    "鉴权失败": "检查 key 是否失效、是否发到了错误网关",
    "无权限/套餐不含": "换套餐或换模型",
    "超时": "先单发复测；持续超时说明上游不可用",
    "空响应": "多为 reasoning-only 或 max_tokens 太小，单独加长复测",
    "上游/网关错误": "看上游状态；连续 5xx 先把该 provider 摘掉",
    "不支持工具调用": "只能做纯对话，不能放进 agent 队列",
    "非 JSON 响应": "网关返回了 HTML/错误页，检查反代与 Host",
    "响应解析失败": "返回体结构异常，抓原始响应核对",
    "未调用工具": "能对话但不肯调工具，别放进 agent 队列",
    "跳过": "基础调用没过，未进入 agent 探测",
    "基础调用失败": "基础调用没过，未进入 agent 探测",
    "其他": "看原始错误体，补一条分类规则",
}


def classify_error(code: str, body: str) -> str:
    low = (body or "").lower()
    if "insufficient" in low or "credits" in low or "balance" in low:
        return "余额不足"
    if "no available model instance" in low or "no available instance" in low:
        return "无可用实例"
    if "free launch period" in low or "no longer available" in low or "unavailable for free" in low:
        return "免费期结束/转收费"
    if "end of life" in low or "gone" in low or code == "http_410":
        return "EOL/已下线"
    if "no active credentials" in low or "model_not_found" in low or code == "http_404":
        return "无凭证/模型不存在"
    if "missing api key" in low or "unauthorized" in low or code == "http_401":
        return "鉴权失败"
    if "permission" in low or "not available in the current token plan" in low or code == "http_403":
        return "无权限/套餐不含"
    if "rate" in low or "rpm" in low or "tpm" in low or code == "http_429":
        return "限流"
    if code in ("TimeoutError", "timeout", "URLError") or "timed out" in low:
        return "超时"
    if "error sending request" in low or "connection" in low or "502" in low or "503" in low or "500" in low:
        return "上游/网关错误"
    if "tool" in low and ("not support" in low or "invalid" in low):
        return "不支持工具调用"
    if code == "bad_json":
        return "非 JSON 响应"
    return "其他"


def provider_of(model_id: str) -> str:
    return model_id.split("/", 1)[0] if "/" in model_id else "unknown"


def score_result(usable: bool, pass_rate: float, agent_ok: bool, tool_ok: bool,
                 tok_s: float, latency_ms: float) -> float:
    """0-100. Weights encode the product opinion: agent capability > raw speed.

    A flaky model loses points even when its median latency looks good — a model
    that works 2 out of 3 times is a pager waiting to happen.

    Weights leave headroom instead of saturating at 100: with base 55 + 20 + 10
    every healthy model scored exactly 100, which made the ranking useless.
    """
    if not usable:
        return 0.0
    score = 40 + 12 * pass_rate
    if agent_ok:
        score += 18
    if tool_ok:
        score += 8
    score += min(10.0, max(0.0, tok_s))
    score += max(0.0, 5.0 - latency_ms / 2000)
    if 0 < pass_rate < 1:
        score -= 8
    return round(max(0.0, min(100.0, score)), 1)


def stability_of(pass_rate: float) -> str:
    if pass_rate >= 1:
        return "stable"
    if pass_rate > 0:
        return "flaky"
    return "down"


def probe_model(gw, model: str, timeout: int, mode: str = "both", repeat: int = 1) -> dict:
    repeat = max(1, repeat)
    attempts = []
    for _ in range(repeat):
        attempts.append(gw.chat(model, BASIC_MSGS, max_tokens=96, timeout=timeout))

    ok_attempts = [a for a in attempts if a.get("ok")]
    pass_rate = len(ok_attempts) / repeat
    last = ok_attempts[-1] if ok_attempts else attempts[-1]
    # Keep models.json small: the full text is only useful while parsing it.
    last = {**last, "content": (last.get("content") or "")[:180]}
    latency = percentile([a.get("ms", 0) for a in ok_attempts], 50)
    tok_s = 0.0
    if ok_attempts:
        rates = [(a.get("completion_tokens") or 0) / (a["ms"] / 1000)
                 for a in ok_attempts if a.get("ms")]
        tok_s = round(percentile(rates, 50), 2) if rates else 0.0

    result = {
        "model": model,
        "provider": provider_of(model),
        "tested_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "repeat": repeat,
        "pass_count": len(ok_attempts),
        "pass_rate": round(pass_rate, 3),
        "stability": stability_of(pass_rate),
        "basic": last,
        "agent": {"ok": False, "kind": "跳过", "ms": 0, "tool_calls": 0},
    }

    if mode in ("agent", "both") and ok_attempts:
        agent = gw.chat(model, [{"role": "system", "content": AGENT_SYSTEM},
                                {"role": "user", "content": AGENT_USER}],
                        tools=TOOLS, max_tokens=256, timeout=timeout)
        result["agent"] = agent

    usable = bool(ok_attempts)
    agent_res = result["agent"]
    agent_ok = bool(agent_res.get("ok"))
    tool_ok = int(agent_res.get("tool_calls") or 0) > 0

    if not usable:
        error_kind = classify_error(last.get("err_code", ""), last.get("err_body", ""))
    elif agent_res.get("kind") == "跳过":
        # --mode basic never sends the agent probe. Reporting that as "其他" made
        # every reachable model look like it had an unexplained failure.
        error_kind = ""
    elif agent_res.get("ok") and not tool_ok:
        # It answered the prompt but never called the tool. Reporting this as
        # "no error" is what let non-agent models look healthy in v1.
        error_kind = "未调用工具"
    elif not agent_ok:
        error_kind = classify_error(agent_res.get("err_code", ""), agent_res.get("err_body", ""))
    else:
        error_kind = ""

    result.update({
        "status": "usable" if usable else "failed",
        "agent_ready": bool(agent_ok and tool_ok),
        "latency_ms": round(latency),
        "tok_s": tok_s,
        "score": score_result(usable, pass_rate, agent_ok, tool_ok, tok_s, latency),
        "error_kind": error_kind,
        "error_body": "" if usable else (last.get("err_body") or ""),
        "agent_kind": "" if agent_ok else agent_res.get("kind", "") or agent_res.get("err_code", ""),
    })
    return result


def verify_combo(gw, name: str, timeout: int = 60) -> dict:
    res = gw.chat(name, BASIC_MSGS, max_tokens=32, timeout=timeout)
    return {"ok": bool(res.get("ok")), "ms": res.get("ms", 0),
            "kind": "" if res.get("ok") else classify_error(res.get("err_code", ""), res.get("err_body", "")),
            "content": (res.get("content") or "")[:120],
            "err": (res.get("err_body") or "")[:200]}


def stress_combo(gw, name: str, rounds: int = 12, workers: int = 4, timeout: int = 60) -> dict:
    """Hammer a combo concurrently.

    Two metrics, deliberately separate:
      route — got any well-formed answer
      tool  — actually emitted tool_calls
    Only the second one predicts agent usability. A model that replies "I cannot
    look that up" counts as routed but not tool-capable, and counting it as a
    success is exactly how a broken combo looks healthy.
    """
    msgs = [{"role": "system", "content": AGENT_SYSTEM}, {"role": "user", "content": AGENT_USER}]

    def one(_):
        r = gw.chat(name, msgs, tools=TOOLS, max_tokens=256, timeout=timeout)
        kind = "" if r.get("ok") else classify_error(r.get("err_code", ""), r.get("err_body", ""))
        return {"ok": bool(r.get("ok")), "tool": bool(r.get("tool_calls")), "ms": r.get("ms", 0), "kind": kind}

    started = time.time()
    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        rows = list(pool.map(one, range(max(1, rounds))))
    wall = round((time.time() - started) * 1000)

    ok_rows = [r for r in rows if r["ok"]]
    tool_rows = [r for r in rows if r["tool"]]
    lat = [r["ms"] for r in ok_rows]
    fails = Counter(r["kind"] for r in rows if not r["ok"])
    return {
        "combo": name,
        "rounds": len(rows),
        "workers": workers,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": len(ok_rows),
        "fail": len(rows) - len(ok_rows),
        "ok_rate": round(len(ok_rows) / max(1, len(rows)) * 100, 1),
        "tool_ok": len(tool_rows),
        "tool_rate": round(len(tool_rows) / max(1, len(rows)) * 100, 1),
        "p50": percentile(lat, 50),
        "p95": percentile(lat, 95),
        "max": max(lat) if lat else 0,
        "wall_ms": wall,
        "fail_kinds": fails.most_common(6),
    }


def demo_results() -> list[dict]:
    """Deterministic sample data so the renderer and the UI can be exercised offline."""
    rows = [
        ("openrouter/openrouter/free", "usable", 1540, 12.4, True, 91, 1.0),
        ("nvidia/nvidia/nemotron-3-ultra-550b-a55b", "usable", 2380, 8.1, True, 84, 1.0),
        ("sensenova/deepseek-v4-flash", "usable", 3120, 6.2, False, 73, 0.83),
        ("st/deepseek-v4.1-flash", "usable", 4900, 4.4, False, 66, 0.67),
        ("nvidia/minimaxai/minimax-m3", "failed", 410, 0, False, 0, 0.0),
        ("openrouter/minimax/minimax-m3:free", "failed", 503, 0, False, 0, 0.0),
        ("gemini/gemini-2.5-flash", "failed", 30000, 0, False, 0, 0.0),
    ]
    out = []
    for model, status, ms, tok_s, agent, score, rate in rows:
        out.append({
            "model": model, "provider": provider_of(model), "tested_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "repeat": 3, "pass_count": round(rate * 3), "pass_rate": rate, "stability": stability_of(rate),
            "basic": {"ok": status == "usable", "ms": ms, "completion_tokens": round(tok_s * ms / 1000)},
            "agent": {"ok": agent, "ms": ms * 1.2, "tool_calls": 1 if agent else 0,
                      "kind": "" if agent else ("未调用工具" if status == "usable" else "")},
            "status": status, "agent_ready": agent, "latency_ms": ms, "tok_s": tok_s, "score": score,
            "error_kind": "" if status == "usable" else
                          ("EOL/已下线" if "minimax" in model else "限流" if "openrouter" in model else "超时"),
            "error_body": "" if status == "usable" else "demo failure body",
            "agent_kind": "" if agent else "未调用工具",
        })
    return out
