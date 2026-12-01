"""HTML report + client config snippets for the gateway checkup."""
from __future__ import annotations

import json
from pathlib import Path

from . import ui
from .probes import ACTIONS
from .util import esc, now, percentile

VERDICT_TEXT = {
    "bad": "可用率过低，这个组合已经不适合继续当主力队列。建议按本报告重建，不要只做局部替换。",
    "warn": "部分模型已失效，建议移除失败项，并保留 agent_ready=true 的模型作为第一梯队。",
    "ok": "整体可用率正常。把 agent_ready=true 的模型放在前面，纯对话模型放后面。",
}

_CN_DIGITS = "一二三四五六七八九十"


def _cn(index: int) -> str:
    """1 -> 一, 10 -> 十, 11 -> 十一. Section numbers must stay contiguous.

    Optional sections (rebuild, history, exports) are dropped when empty, and a
    hard-coded 四/五/六 made the document jump 三 -> 六 on every demo run.
    """
    if index <= 10:
        return _CN_DIGITS[index - 1]
    if index < 20:
        return "十" + _CN_DIGITS[index - 11]
    return str(index)


def _section(title: str, html: str, small: str = "") -> dict | None:
    if not html:
        return None
    return {"title": title, "html": html, "small": small}


def _verdict(results, usable, rebuild) -> tuple[str, str]:
    ratio = len(usable) / max(1, len(results))
    cls = "bad" if ratio < 0.3 else ("warn" if ratio < 0.7 else "ok")
    text = VERDICT_TEXT[cls]
    if rebuild and rebuild.get("action") in ("created", "updated") and rebuild.get("count"):
        text = (f"本轮 {len(results)} 个候选里只有 {len(usable)} 个仍能正常路由"
                f"（{round(ratio * 100)}%），其余失效或已不可用。已按本报告把 "
                f"{rebuild['count']} 个实测通过的模型重建为组合 {rebuild['combo']}，失败项不再参与路由。")
        cls = "ok" if ratio >= 0.3 else "warn"
    elif ratio < 0.3:
        text += " 当前建议：先跑全量扫描（--all）找替补，再重建组合。"
    return text, cls


def _rank_rows(results) -> str:
    rows = []
    ordered = sorted(results, key=lambda r: (-float(r.get("score") or 0), r.get("latency_ms") or 0))
    for i, r in enumerate(ordered, 1):
        usable = r.get("status") == "usable"
        badge = ui.tag("ok", "可用") if usable else ui.tag("bad", "失败")
        agent = ui.tag("ok", "是") if r.get("agent_ready") else ui.tag("dim", "否")
        rate = float(r.get("pass_rate") or 0)
        stab = r.get("stability") or ("stable" if rate >= 1 else "flaky" if rate > 0 else "down")
        stab_map = {"stable": ("ok", "稳定"), "flaky": ("warn", "抖动"), "down": ("bad", "不可用")}
        stab_tag = ui.tag(*stab_map.get(stab, ("dim", stab)))
        rows.append(f"""<tr>
<td class="rank">{i}</td>
<td class="model" data-v="{esc(r.get('model',''))}"><b>{esc(r.get('model'))}</b><span>{esc(r.get('provider'))}</span></td>
<td data-v="{1 if usable else 0}">{badge}</td>
<td data-v="{1 if r.get('agent_ready') else 0}">{agent}</td>
<td data-v="{rate:.2f}">{stab_tag} <span class="num" style="color:var(--dim);font-size:11px">{round(rate*100)}%</span></td>
<td class="num" data-v="{r.get('latency_ms') or 0}">{r.get('latency_ms') or 0} ms</td>
<td class="num" data-v="{r.get('tok_s') or 0}">{r.get('tok_s') or 0}</td>
<td class="num score" data-v="{r.get('score') or 0}">{r.get('score') or 0}</td>
<td class="err">{esc(r.get('error_kind') or '—')}</td>
</tr>""")
    return "".join(rows)


def _combo_block(rebuild: dict | None, stress: dict | None):
    if not rebuild and not stress:
        return None
    cells = []
    if rebuild:
        action_cn = {"created": "已创建", "updated": "已覆盖", "dry-run": "仅演练，未写库"}.get(
            rebuild.get("action", ""), rebuild.get("action", ""))
        if rebuild.get("plan"):
            action_cn += f" · 计划：{rebuild['plan']}"
        verify = rebuild.get("verify") or {}
        if verify.get("ok"):
            route = ui.tag("ok", "通过")
        elif verify:
            route = ui.tag("bad", "失败")
        else:
            route = ui.tag("dim", "未验证")
        extra = f' <span style="color:var(--dim);font-size:11px">{round(verify["ms"])} ms</span>' if verify.get("ms") else ""
        backup = Path(rebuild["backup"]).name if rebuild.get("backup") else "未改动数据库，无需备份"
        cells.append(f"""<div class="action"><b>组合 {esc(rebuild.get('combo',''))}</b>
<span>{esc(action_cn)} · 写入 {rebuild.get('count', 0)} 个模型 · 路由自检 {route}{extra}</span>
<span style="color:var(--dim);font-size:11px">{esc(rebuild.get('ts',''))} · {esc(backup)}</span></div>""")
    if stress:
        ok_rate = float(stress.get("ok_rate") or 0)
        tool_rate = float(stress.get("tool_rate") or 0)
        tool_cls = "ok" if tool_rate >= 95 else ("warn" if tool_rate >= 70 else "bad")
        fails = "、".join(f"{k}×{v}" for k, v in stress.get("fail_kinds", [])) or "无"
        cells.append(f"""<div class="action"><b>并发压测 {esc(stress.get('combo',''))} · 有响应 {ok_rate}% ·
真调工具 {ui.tag(tool_cls, f'{tool_rate}%')}</b>
<span>路由 {stress.get('ok')}/{stress.get('rounds')} · 工具 {stress.get('tool_ok')}/{stress.get('rounds')}
（{stress.get('workers')} 并发 agent 请求）· P50 {round(stress.get('p50') or 0)} ms ·
P95 {round(stress.get('p95') or 0)} ms · 最慢 {round(stress.get('max') or 0)} ms</span>
<span style="color:var(--dim);font-size:11px">{esc(stress.get('ts',''))} · 失败构成：{esc(fails)} ·
整轮耗时 {round((stress.get('wall_ms') or 0)/1000, 1)} s</span></div>""")
    return _section("组合重建与压测", '<div class="panel">' + "".join(cells) +
                    '<div style="color:var(--dim);font-size:12px;margin-top:10px">'
                    '组合的故障切换会把失败转成延迟：单次成功率好看，不代表没有长尾。P95 比成功率更能反映体感。</div></div>')


def _history_block(history):
    if not history:
        return None
    rates = [h.get("usable_rate") or 0 for h in history]
    first, last = rates[0], rates[-1]
    delta = last - first
    arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
    color = "#30d158" if delta > 0 else ("#ff453a" if delta < 0 else "#9aa5b5")
    points = "".join(f"<title>{esc(h['started_at'])} · 可用率 {h['usable_rate']}%</title>" for h in history)
    rows = "".join(
        f'<div class="bar-row"><span>{esc(h["started_at"][5:16])}</span>'
        f'<span class="bar-track" aria-hidden="true"><span class="bar-fill" '
        f'style="width:{h["usable_rate"]}%;background:linear-gradient(90deg,#0a84ff,#64d2ff)"></span></span>'
        f'<b>{h["usable_rate"]}%</b></div>'
        for h in history[-8:]
    )
    return _section("历史趋势", f"""<div class="panel">
<div style="color:var(--sub);font-size:13px;margin-bottom:8px">
可用率从 <b>{first}%</b> 走到 <b>{last}%</b>
<span style="color:{color};font-weight:700">{arrow} {abs(delta)} 个百分点</span>
{points}
</div>
{ui.sparkline(rates)}
<div class="legend"><span><i style="background:#64d2ff"></i>每次体检的可用率</span>
<span>悬停数据点可看时间</span></div>
<div style="margin-top:14px;border-top:1px solid var(--line);padding-top:12px">{rows}</div>
</div>""", small=f"最近 {len(history)} 次体检")


def _export_block(exports: dict):
    if not exports:
        return None
    blocks = []
    for name, content in exports.items():
        blocks.append(f'<div style="margin-bottom:14px"><div style="color:var(--sub);font-size:12px;'
                      f'margin-bottom:6px">{esc(name)}</div>{ui.code_block(content)}</div>')
    return _section("导出清单", '<div class="panel">' + "".join(blocks) + "</div>",
                    small="可直接复制到客户端")


def _alert_block(alerts) -> str:
    """Alarms go above the ranking: a model that failed N runs in a row is more
    urgent than the exact score ordering below it."""
    if not alerts:
        return ""
    items = "".join(
        f'<div class="action"><b>{esc(title)}</b><span>{esc(detail)}</span></div>'
        for title, detail in alerts
    )
    return ('<div class="verdict warn" style="margin:8px 0 0"><b>需要立即处理</b>'
            f'<div class="actions" style="margin-top:8px">{items}</div></div>')


def write_html(results, outdir: Path, meta: dict, history=None, exports=None, alerts=None) -> Path:
    usable = [r for r in results if r.get("status") == "usable"]
    agent_ready = [r for r in usable if r.get("agent_ready")]
    latencies = [r.get("latency_ms") or 0 for r in usable]
    avg = round(sum(latencies) / len(latencies)) if latencies else 0
    # Same nearest-rank definition as stress_combo, so the KPI and the stress
    # panel never disagree on what "P95" means.
    p95 = round(percentile(latencies, 95)) if latencies else 0
    flaky = sum(1 for r in results if 0 < float(r.get("pass_rate") or 0) < 1)

    errs = {}
    for r in results:
        if r.get("status") != "usable":
            key = r.get("error_kind") or "未知"
            errs[key] = errs.get(key, 0) + 1
    err_pairs = sorted(errs.items(), key=lambda kv: -kv[1])
    action_cards = "".join(
        f'<div class="action"><b>{esc(k)} × {v}</b><span>{esc(ACTIONS.get(k, "看原始错误体"))}</span></div>'
        for k, v in err_pairs
    )

    verdict, verdict_cls = _verdict(results, usable, meta.get("rebuild"))
    top_cards = "".join(
        f'<div class="pick"><div class="pick-top"><span>#{i}</span><b>{esc(r.get("model"))}</b></div>'
        f'<div class="pick-meta">{r.get("latency_ms")} ms · {r.get("tok_s")} tok/s · 得分 {r.get("score")}</div>'
        f'<div class="pick-agent">{"Agent 工具调用：通过" if r.get("agent_ready") else "Agent 工具调用：未通过"}</div></div>'
        for i, r in enumerate(usable[:5], 1)
    )

    flaky_note = ""
    if flaky:
        flaky_note = (f' · <span style="color:#ffb340">{flaky} 个模型存在抖动（重复探测通过率不足 100%）</span>')

    # Precomputed so no f-string expression has to carry a backslash escape,
    # which older Pythons reject outright.
    no_failures = '<div style="color:var(--sub)">本次没有失败模型</div>'
    no_models = '<div style="color:var(--sub)">没有可用模型；先修凭证或换网关。</div>'
    # Every header cell is a real <button> so the sort is reachable with Tab +
    # Enter/Space; a screen reader announces scope and aria-sort with it.
    head_cells = "".join(
        f'<th scope="col"><button type="button">{esc(name)}</button></th>'
        for name in ("#", "模型", "状态", "Agent", "稳定性", "延迟", "tok/s", "得分", "失败分类")
    )
    # tabindex on the scroll container: at 430px the table is wider than the
    # viewport, and a keyboard-only user cannot scroll a div that cannot be
    # focused. role=region gives that focus stop a name.
    ranking = ('<div class="table-wrap" role="region" aria-label="模型排名表格，可横向滚动" tabindex="0">'
               '<table class="sortable">'
               f'<caption class="sr-only">模型体检排名，共 {len(results)} 个模型，'
               '列依次为序号、模型、可用状态、Agent 工具调用、稳定性、延迟、生成速度、得分、失败分类。'
               '表头按钮可排序，首次点击为降序。</caption>'
               f'<thead><tr>{head_cells}</tr></thead><tbody>{_rank_rows(results)}</tbody></table></div>')
    failures = (f'<div class="panel">{ui.bar_rows(err_pairs, "var(--red)") or no_failures}'
                f'<div class="actions" style="margin-top:14px">{action_cards}</div></div>')
    picks = f'<div class="picks">{top_cards or no_models}</div>'

    sections = [s for s in (
        _section("排名", ranking, small="点击表头按钮排序，首次点击为降序"),
        _section("失败分布与处理建议", failures),
        _section("建议优先配置", picks),
        _combo_block(meta.get("rebuild"), meta.get("stress")),
        _history_block(history),
        _export_block(exports),
    ) if s]

    body = "".join(
        f'<h2>{_cn(i)}、{s["title"]}'
        + (f'<small>{s["small"]}</small>' if s.get("small") else "")
        + f'</h2>{s["html"]}'
        for i, s in enumerate(sections, 1)
    )

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>模型体检报告 · {esc(meta.get('generated',''))}</title>
<style>{ui.css()}</style></head><body><div class="wrap">
<header><div class="kicker">MODEL CHECKUP</div><h1>模型体检报告</h1>
<p class="lede">按 agent 的真实用法探测：先发短问答，再发长 system + 工具 schema + 多步指令。
短问答通过但工具调用失败，会单独标出来。</p>
<div class="meta">生成于 {esc(meta.get('generated',''))} · 网关 {esc(meta.get('base',''))} ·
模式 {esc(meta.get('mode',''))} · 超时 {esc(meta.get('timeout',''))}s · {esc(meta.get('note',''))}{flaky_note}</div></header>
<main>
{ui.kpis([(len(results), "探测模型"), (len(usable), "基础可用"),
          (len(agent_ready), "Agent 工具通过"), (f"{p95} ms", "可用模型 P95 延迟")])}
<div class="verdict {verdict_cls}"><b>诊断结论</b>{esc(verdict)}</div>
{_alert_block(alerts)}
{body}
</main>
<footer>{esc(meta.get("footer", ""))}</footer>
</div>
<script>{ui.TABLE_SORT_JS}</script>
<script>{ui.COPY_JS}</script>
</body></html>"""
    path = outdir / "model-report.html"
    path.write_text(doc, encoding="utf-8")
    return path


def _litellm_yaml(base: str, models: list[str], combo: str = "") -> str:
    """Config tied to how LiteLLM's router actually behaves: it needs a fallback
    chain and a cooldown, otherwise a dead model keeps receiving traffic."""
    lines = ["# LiteLLM proxy / Router config generated by llmtools",
             "# pip install 'litellm[proxy]'  ->  litellm --config litellm-config.yaml",
             "", "model_list:"]
    for m in models[:10]:
        lines += [f"  - model_name: {m}", "    litellm_params:",
                  f"      model: openai/{m}", f"      api_base: {base}",
                  "      api_key: os.environ/LLMTOOLS_API_KEY"]
    lines += ["", "router_settings:",
              "  routing_strategy: latency-based-routing",
              "  num_retries: 2",
              "  # a model must fail this many times before the router cools it down",
              "  allowed_fails: 1",
              "  cooldown_time: 30"]
    if len(models) > 1:
        lines += ["  fallbacks:"] + [f"  - {m}: {[x for x in models if x != m][:3]}" for m in models[:3]]
    if combo:
        lines += ["", f"# '{combo}' already applies failover inside the gateway.",
                  f"# Point clients at the combo instead of replicating this list locally."]
    return "\n".join(lines) + "\n"


def write_configs(results, outdir: Path, base: str, meta: dict | None = None) -> dict:
    usable = [r for r in results if r.get("status") == "usable"]
    sort_key = lambda r: (-float(r.get("score") or 0), r.get("latency_ms") or 0)
    ranked = sorted(usable, key=sort_key)
    models = [r["model"] for r in ranked]

    rebuild = (meta or {}).get("rebuild") or {}
    combo = rebuild.get("combo", "") if rebuild.get("action") in ("created", "updated") else ""
    top = combo or (models[0] if models else "PUT-A-MODEL-ID-HERE")

    outdir = Path(outdir)
    target = outdir / "config-snippets"
    target.mkdir(parents=True, exist_ok=True)

    entries = []
    if combo:
        entries.append({
            "_comment": f"9router combo '{combo}' — routes across {len(models)} verified models with failover",
            "name": combo, "provider": "openai-compatible", "baseUrl": base,
            "apiKey": "${LLMTOOLS_API_KEY}", "model": combo,
        })
    entries += [{"name": m, "provider": "openai-compatible", "baseUrl": base,
                 "apiKey": "${LLMTOOLS_API_KEY}", "model": m} for m in models[:8]]
    (target / "workbuddy-custom-models.json").write_text(
        json.dumps({"_comment": "Generic OpenAI-compatible template. Confirm the schema of your client build before importing.",
                    "models": entries}, ensure_ascii=False, indent=2), encoding="utf-8")

    claude = "\n".join([
        "# Claude Code / Anthropic-compatible clients",
        f'export ANTHROPIC_BASE_URL="{base}"',
        'export ANTHROPIC_AUTH_TOKEN="${LLMTOOLS_API_KEY}"',
        f'export ANTHROPIC_MODEL="{top}"',
        (f"# '{top}' is a gateway combo: a failed upstream is retried on the next member."
         if combo else "# Single model. Build a combo first if you want failover."),
        "# Do not append /v1 twice if the client does it for you.",
        "",
    ])
    (target / "claude-code.env").write_text(claude, encoding="utf-8")

    hermes = "\n".join([
        "# Hermes / OpenClaw style provider block",
        "provider: openai-api",
        f"base_url: {base}",
        "api_key_env: LLMTOOLS_API_KEY",
        f"model: {top}",
        "request_timeout_seconds: 30",
        "fallback_providers:",
    ] + [f"  - {m}" for m in models[:4]] + [""])
    (target / "hermes-config.yaml").write_text(hermes, encoding="utf-8")

    litellm = _litellm_yaml(base, models, combo)
    (target / "litellm-config.yaml").write_text(litellm, encoding="utf-8")

    readme = "\n".join([
        "# 配置片段说明",
        "",
        f"- 生成时间：{now()}",
        f"- 网关：{base}",
        "- 所有密钥均为 `${LLMTOOLS_API_KEY}` 占位符，不包含真实 key。",
        "- 模型按本次体检得分排序，只写入基础调用通过的模型。",
        ("- 首选 `model` 是 9router 组合名，不是单模型：上游失败时由网关自动切到下一个成员。"
         if combo else "- 本次没有生成组合，`model` 指向单模型。"),
        "- `litellm-config.yaml` 是给自建 LiteLLM 网关用的：它需要 fallback 链 + cooldown，"
        "否则挂掉的模型会继续接流量。",
        "- `agent_ready=true` 表示模型在长 system + 工具 schema 下真的发起了 tool_calls。",
        "",
    ])
    (target / "README.md").write_text(readme, encoding="utf-8")

    return {
        "claude-code.env": claude,
        "litellm-config.yaml": litellm,
    }
