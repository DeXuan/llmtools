"""Output writers: JSON/CSV, a progressive-disclosure SKILL.md, and review.html.

SKILL.md is intentionally short. An agent skill is loaded into a context window,
so dumping 60 entries into it crowds out the actual task. The body carries the
usage rules and a scenario index; the full entries live in ``references/`` and are
read only when a scenario matches. This is the same three-level split (metadata →
body → bundled resources) that agent-skill tooling converged on.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

from llmtools import ui
from llmtools.util import esc

from .extract import DOMAIN_SLUG
from .quality import health_score, summarize

SEVERITY_ORDER = {"high": 3, "mid": 2, "low": 1}

QUICK_CRITERIA = [
    ("本地服务连不上", "绕过系统代理再试（`curl --noproxy '*'`），拿到真正的 ECONNREFUSED 才说明服务没起"),
    ("进程在但端口不监听", "`netstat -ano` 查 LISTENING，不要只看计划任务返回 OK"),
    ("定时任务成功但数据没更新", "查产物时间戳与文件大小，不要只看退出码"),
    ("测试全绿但功能坏了", "检查门禁是否有通过签名，避免白屏/超时被当成通过"),
    ("模型调用失败", "区分 401/404/410/429/超时，不要一律当网络问题"),
    ("组合成功率好看但体感卡", "看 P95：故障切换会把失败转成几十秒长尾"),
]


def _slug(domain: str) -> str:
    return DOMAIN_SLUG.get(domain) or re.sub(r"[^a-z0-9]+", "-", domain.lower()).strip("-") or "misc"


def write_json_csv(entries: list[dict], outdir: Path) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "pitfalls.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    cols = ["id", "domain", "severity", "title", "symptom", "cause", "fix",
            "criterion", "forbid", "quality", "refined", "needs_review", "source"]
    with open(outdir / "pitfalls.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(cols)
        for entry in entries:
            writer.writerow([entry.get(c, "") if c != "refined" else int(bool(entry.get("refined")))
                             for c in cols])


def write_skill(entries: list[dict], outdir: Path, meta: dict, max_items: int = 80,
                conflicts: list[dict] | None = None) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    refs = outdir / "references"
    refs.mkdir(parents=True, exist_ok=True)

    chosen = entries[:max_items]
    stats = summarize(entries)
    health = health_score(stats, len(conflicts or []))
    by_domain = Counter(e["domain"] for e in entries)
    domains = [d for d, _ in by_domain.most_common()]

    # ------------------------------------------------------------ references
    written = set()
    for domain in domains:
        rows = [e for e in entries if e["domain"] == domain]
        lines = [f"# {domain}", "",
                 f"{len(rows)} 条经验。由 `skill-distiller` 自动生成，请勿手工编辑（下次运行会覆盖）。", ""]
        for entry in rows:
            lines += [f'<a id="{entry["id"]}"></a>', f'## {entry["id"]} · {entry["title"]}', "",
                      f'- 严重度：{entry["severity"]} · 质量分：{entry["quality"]}'
                      + ("" if entry.get("refined") else " · **机器未改写，待人工确认**")]
            for label, key in (("现象", "symptom"), ("根因", "cause"), ("正解", "fix"),
                               ("判据", "criterion"), ("禁区", "forbid")):
                if entry.get(key):
                    lines.append(f"- {label}：{entry[key]}")
            sources = _short_sources(entry.get("source", ""))
            lines.append(f"- 来源：{sources}")
            lines.append("")
        name = f"{_slug(domain)}.md"
        (refs / name).write_text("\n".join(lines), encoding="utf-8")
        written.add(name)

    # A domain that disappeared this run would otherwise leave a reference file
    # that no longer matches the library.
    for stale in refs.glob("*.md"):
        if stale.name not in written:
            stale.unlink(missing_ok=True)

    # ---------------------------------------------------------------- SKILL.md
    doc = [
        "---",
        "name: pitfall-playbook",
        "description: 从个人历史会话与长期记忆中提炼的排障经验库。遇到报错、超时、假活、假绿、"
        "静默失败、配置不生效等相似症状时，先用本技能里的判据验证根因，再按正解修复。",
        "metadata:",
        '  version: "2.0.0"',
        f'  generated: "{meta.get("generated", "")}"',
        f"  entries: {len(entries)}",
        f"  health: {health}",
        "---",
        "",
        "# 排障经验库（Pitfall Playbook）",
        "",
        f"共 {len(entries)} 条，覆盖 {len(domains)} 个场景。本文件是索引与用法；"
        f"完整条目在 `references/` 下按场景分文件，需要时再读。",
        "",
        "## 什么时候用",
        "",
        "出现「报错 / 超时 / 假活 / 假绿 / 静默失败 / 配置不生效 / 连不上」时，"
        "先在本库找同症状条目，而不是直接从零排查。",
        "",
        "## 使用方式",
        "",
        "1. 先看「现象」是否与当前问题匹配，不要只按关键词硬套。",
        "2. 按「判据」做最小验证，确认根因后再动手；跳过判据直接修，容易把假活当成已修复。",
        "3. 「正解」里的命令与路径需要在当前环境重新确认，不要照搬过期配置。",
        "4. 「禁区」是历史上真实踩过的坑，优先级高于个人直觉。",
        "5. 标记「机器未改写」的条目只是定位到了问题，措辞未经整理，使用前先核对。",
        "",
        "## 快速判据",
        "",
        "| 症状 | 先验证什么 |",
        "| --- | --- |",
    ]
    doc += [f"| {symptom} | {check} |" for symptom, check in QUICK_CRITERIA]
    doc += ["", "## 场景索引", "", "| 场景 | 条数 | 完整条目 |", "| --- | ---: | --- |"]
    for domain in domains:
        doc.append(f"| {domain} | {by_domain[domain]} | "
                   f"[references/{_slug(domain)}.md](references/{_slug(domain)}.md) |")

    doc += ["", "## 高严重度条目", ""]
    highs = [e for e in chosen if e["severity"] == "high"][:12]
    if highs:
        for entry in highs:
            doc.append(f'- **{entry["title"]}** — {entry["symptom"] or entry["cause"]}'
                       f'（[{entry["id"]}](references/{_slug(entry["domain"])}.md#{entry["id"]})）')
    else:
        doc.append("本次没有高严重度条目。")

    if conflicts:
        doc += ["", "## 待裁决冲突", "",
                f"有 {len(conflicts)} 组同症状但解法不同的条目，使用前需要人工判断哪条作废：", "",
                "| 症状 | 条目 A | 条目 B |", "| --- | --- | --- |"]
        for c in conflicts[:8]:
            doc.append(f'| {c["symptom"][:30]} | {c["title_a"][:26]} | {c["title_b"][:26]} |')

    doc += ["", "## 维护", "",
            "运行 `run-skill-distiller-ai.bat`（或 `python distill.py --refine`）重新生成。",
            "带「机器未改写」标记的条目说明模型改写失败，需人工补写后再合并。", ""]
    path = outdir / "SKILL.md"
    path.write_text("\n".join(doc), encoding="utf-8")
    return path


def _short_sources(source: str) -> str:
    out = []
    for one in (source or "").split("|"):
        one = one.strip().replace("/", "\\")
        match = re.search(r"(memory\\[^\\]+|MEMORY\.md)$", one)
        out.append(match.group(1) if match else one[-38:])
    return " | ".join(out)


def _card(entry: dict) -> str:
    sev_cls = {"high": "sev-hi", "mid": "sev-mid", "low": "sev-lo"}[entry["severity"]]
    fields = []
    for label, key in (("现象", "symptom"), ("根因", "cause"), ("正解", "fix"),
                       ("判据", "criterion"), ("禁区", "forbid")):
        if entry.get(key):
            fields.append(f'<div class="field"><span>{label}</span><p>{esc(entry[key])}</p></div>')

    if not entry.get("refined"):
        flag = '<span class="flag warn">机器未改写·待人工</span>'
    elif entry.get("needs_review"):
        flag = '<span class="flag">需确认口径</span>'
    else:
        flag = ""

    section = (entry.get("section") or "").strip()
    raw = (entry.get("text") or "").strip()
    details = (f'<details class="raw"><summary>查看原文</summary><p>{esc(raw[:600])}</p></details>'
               if raw and len(raw) > 120 else "")
    copy_payload = "\n".join(
        [f'### {entry["title"]}'] +
        [f'{label}：{entry[key]}' for label, key in
         (("现象", "symptom"), ("根因", "cause"), ("正解", "fix"), ("判据", "criterion"), ("禁区", "forbid"))
         if entry.get(key)]
    )

    return f"""<article class="card" data-domain="{esc(entry['domain'])}" data-sev="{SEVERITY_ORDER[entry['severity']]}"
 data-q="{entry['quality']}" data-id="{esc(entry['id'])}"
 data-text="{esc((entry['title'] + ' ' + (entry.get('symptom') or '') + ' ' + (entry.get('fix') or '') + ' ' + raw[:200]).lower())}">
<div class="card-top"><span class="pid">{esc(entry['id'])}</span><span class="dom">{esc(entry['domain'])}</span>
<span class="sev {sev_cls}">{entry['severity'].upper()}</span>{flag}<span class="q">Q{entry['quality']}</span></div>
<h3>{esc(entry['title'])}</h3>
{''.join(fields)}
{details}
<div class="src">{esc(_short_sources(entry.get('source', '')))}
{(' · 出自小节：' + esc(section[:46])) if section else ''}
{(' · 改写模型 ' + esc(entry.get('refined_by', ''))) if entry.get('refined_by') else ''}</div>
<button class="mini" data-copy="{esc(copy_payload)}" type="button">复制五段</button>
</article>"""


FILTER_JS = """
(function(){
  var grid=document.getElementById('grid'), cards=[].slice.call(grid.children);
  var q=document.getElementById('q'), empty=document.getElementById('empty');
  var state={domain:'all', text:'', sevOnly:false, sort:'q'};

  function sevRank(el){ return parseInt(el.dataset.sev||'0',10); }
  function num(el){ return parseFloat(el.dataset.q||'0'); }

  function apply(){
    var shown=0;
    cards.forEach(function(c){
      var okD = state.domain==='all' || c.dataset.domain===state.domain;
      var okQ = !state.text || c.dataset.text.indexOf(state.text)>-1;
      var okS = !state.sevOnly || sevRank(c)>=3;
      var show = okD && okQ && okS;
      c.style.display = show ? '' : 'none';
      if(show) shown++;
    });
    empty.style.display = shown ? 'none' : 'block';
    document.getElementById('count').textContent = shown + ' / ' + cards.length;
  }

  function sortBy(mode){
    var sorted = cards.slice();
    if(mode==='q'){ sorted.sort(function(a,b){return num(b)-num(a)}); }
    else if(mode==='sev'){ sorted.sort(function(a,b){return sevRank(b)-sevRank(a) || num(b)-num(a)}); }
    else if(mode==='id'){ sorted.sort(function(a,b){return (a.dataset.id||'').localeCompare(b.dataset.id||'')}); }
    else if(mode==='domain'){ sorted.sort(function(a,b){
      return (a.dataset.domain||'').localeCompare(b.dataset.domain||'','zh') || num(b)-num(a)}); }
    cards = sorted;
    cards.forEach(function(c){ grid.appendChild(c) });
    apply();
  }

  q.addEventListener('input', function(e){ state.text=e.target.value.trim().toLowerCase(); apply(); });
  document.addEventListener('keydown', function(e){
    if(e.key==='/' && document.activeElement!==q){ e.preventDefault(); q.focus(); }
  });
  document.getElementById('sort').addEventListener('change', function(e){ sortBy(e.target.value) });
  var sevBtn=document.getElementById('sevOnly');
  sevBtn.addEventListener('click', function(){
    state.sevOnly=!state.sevOnly;
    sevBtn.classList.toggle('active', state.sevOnly);
    sevBtn.setAttribute('aria-pressed', state.sevOnly ? 'true' : 'false');
    sevBtn.textContent = state.sevOnly ? '仅看高严重度 ✓' : '仅看高严重度';
    apply();
  });
  // [data-d] only: the severity toggle also carries .chip, and treating it as a
  // domain filter used to blank the grid (state.domain became undefined).
  document.querySelectorAll('.chip[data-d]').forEach(function(b){
    b.addEventListener('click', function(){
      document.querySelectorAll('.chip[data-d]').forEach(function(x){
        x.classList.remove('active'); x.setAttribute('aria-pressed','false'); });
      b.classList.add('active'); b.setAttribute('aria-pressed','true');
      state.domain = b.dataset.d;
      apply();
    });
  });
  document.querySelectorAll('.mini').forEach(function(b){
    b.addEventListener('click', function(){
      var text=b.dataset.copy||'', done=function(){b.textContent='已复制';setTimeout(function(){b.textContent='复制五段'},1400)};
      if(navigator.clipboard&&navigator.clipboard.writeText){ navigator.clipboard.writeText(text).then(done,done); }
      else { var ta=document.createElement('textarea'); ta.value=text; document.body.appendChild(ta);
             ta.select(); try{document.execCommand('copy')}catch(e){} document.body.removeChild(ta); done(); }
    });
  });
  sortBy('q');
})();
"""

EXTRA_CSS = """
.toolbar{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin:18px 0}
#q{flex:1;min-width:210px;background:var(--panel);border:1px solid var(--line);border-radius:10px;
  padding:10px 13px;color:var(--txt);font-size:14px;outline:none}
#q:focus{border-color:var(--blue)}
/* outline:none above is only safe because keyboard focus gets an explicit ring */
#q:focus-visible{outline:2px solid var(--cyan);outline-offset:2px}
.chip{background:var(--panel);border:1px solid var(--line);color:var(--sub);border-radius:20px;
  padding:7px 12px;font-size:12px;cursor:pointer;font-family:inherit}
.chip:hover{color:var(--txt)}
.chip.active{border-color:var(--blue);color:#fff;background:rgba(10,132,255,.18)}
.chip b{color:var(--dim);font-weight:400;margin-left:4px}
select#sort{background:var(--panel);border:1px solid var(--line);color:var(--sub);border-radius:10px;
  padding:9px 11px;font-size:12px;font-family:inherit;cursor:pointer}
#count{color:var(--dim);font-size:12px;margin-left:auto;font-variant-numeric:tabular-nums}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:13px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:16px 17px}
.card-top{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:7px}
.pid{font-size:11px;color:var(--dim);font-variant-numeric:tabular-nums}
.dom{font-size:11px;color:var(--cyan);background:rgba(100,210,255,.1);
  border:1px solid rgba(100,210,255,.25);padding:1px 7px;border-radius:20px}
.sev{font-size:10px;font-weight:700;padding:1px 7px;border-radius:20px}
.sev-hi{color:#ff766e;background:rgba(255,69,58,.15);border:1px solid rgba(255,69,58,.35)}
.sev-mid{color:#ffb340;background:rgba(255,159,10,.13);border:1px solid rgba(255,159,10,.3)}
.sev-lo{color:#9aa5b5;background:rgba(154,165,181,.1);border:1px solid var(--line)}
.flag{font-size:10px;color:#bf5af2;border:1px solid rgba(191,90,242,.4);border-radius:20px;
  padding:1px 7px;white-space:nowrap}
.flag.warn{color:#ffb340;border-color:rgba(255,159,10,.45);background:rgba(255,159,10,.08)}
.q{margin-left:auto;font-size:11px;color:var(--dim)}
.card h3{margin:2px 0 9px;font-size:15px;line-height:1.45}
.field{display:grid;grid-template-columns:38px 1fr;gap:7px;margin:5px 0}
.field span{color:var(--dim);font-size:11px;padding-top:2px}
.field p{margin:0;color:var(--sub);font-size:13px}
.raw{margin-top:9px;border-top:1px dashed var(--line);padding-top:8px}
.raw summary{color:var(--dim);font-size:11px;cursor:pointer}
.raw summary:focus-visible{outline:2px solid var(--cyan);outline-offset:2px;border-radius:4px}
.raw p{margin:6px 0 0;color:#7c8798;font-size:12px;line-height:1.7}
.src{margin-top:10px;padding-top:9px;border-top:1px solid var(--line);color:var(--dim);
  font-size:11px;word-break:break-all}
.mini{margin-top:9px;background:rgba(255,255,255,.05);border:1px solid var(--line);
  color:var(--sub);border-radius:8px;font-size:11px;padding:4px 10px;cursor:pointer;font-family:inherit}
.mini:hover{color:var(--txt);border-color:var(--blue)}
.conflict{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:9px}
.conflict .action b{color:#ffb340}
@media(max-width:820px){.grid{grid-template-columns:1fr}.conflict{grid-template-columns:1fr}}
"""


def write_html(entries: list[dict], outdir: Path, meta: dict, conflicts=None) -> Path:
    domains = [d for d, _ in Counter(e["domain"] for e in entries).most_common()]
    stats = summarize(entries)
    health = health_score(stats, len(conflicts or []))
    refine_meta = meta.get("refine") or {}
    refine_line = ""
    if refine_meta:
        refine_line = (f" · 模型改写 {stats['refined']}/{len(entries)}"
                       f"（{esc(refine_meta.get('model', ''))}，本次剔除非经验 {refine_meta.get('skipped', 0)} 条）")

    chips = "".join(
        f'<button class="chip" data-d="{esc(d)}" type="button">{esc(d)} '
        f'<b>{sum(1 for e in entries if e["domain"] == d)}</b></button>' for d in domains)
    cards = "\n".join(_card(e) for e in entries)

    conflict_block = ""
    if conflicts:
        rows = "".join(
            f'<div class="action"><b>{esc(c["title_a"])} ↔ {esc(c["title_b"])}'
            f'<span style="color:var(--dim);font-weight:400"> · 相似度 {c["similarity"]}</span></b>'
            f'<span>症状：{esc(c["symptom"][:60])}</span>'
            f'<div class="conflict"><div><span style="color:var(--cyan)">A 的解法</span>'
            f'<span>{esc(c["fix_a"][:90])}</span></div>'
            f'<div><span style="color:var(--cyan)">B 的解法</span><span>{esc(c["fix_b"][:90])}</span></div></div></div>'
            for c in conflicts[:8])
        conflict_block = (f'<h2>冲突检测<small>{len(conflicts)} 组同症状不同解法</small></h2>'
                          f'<div class="panel">{rows}'
                          '<div style="color:var(--dim);font-size:12px;margin-top:10px">'
                          '同症状给出互斥解法，至少有一条是错的。逐条确认后删掉作废的那条，'
                          '否则读者会按先看到的那条执行。</div></div>')

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>排障经验库 · {len(entries)} 条</title>
<style>{ui.css()}{EXTRA_CSS}</style></head><body><div class="wrap">
<header><div class="kicker">PITFALL PLAYBOOK</div><h1>排障经验库</h1>
<p class="lede">把散落在记忆和会话里的「现象 → 根因 → 正解 → 判据 → 禁区」抽成可检索的条目。
先用判据验证，再动手修。</p>
<div class="meta">生成于 {esc(meta.get('generated', ''))} · 扫描 {meta.get('files', 0)} 个记忆文件 ·
原始候选 {meta.get('raw', 0)} 条 · 去重后 {len(entries)} 条{refine_line}</div></header>
{ui.kpis([(len(entries), "去重条目"), (len(domains), "场景分类"),
          (stats["high"], "高严重度"), (f"{health}/100", "库健康度")])}
<main>
<div class="toolbar">
  <input id="q" type="search" aria-label="搜索条目（现象、根因、命令、路径）"
         placeholder="搜索现象、根因、命令、路径…（按 / 聚焦）">
  <select id="sort" aria-label="排序">
    <option value="q">按质量分</option><option value="sev">按严重度</option>
    <option value="domain">按场景</option><option value="id">按编号</option>
  </select>
  <button class="chip" id="sevOnly" type="button" aria-pressed="false">仅看高严重度</button>
  <span id="count" role="status" aria-live="polite"></span>
</div>
<div class="toolbar" style="margin-top:0" role="group" aria-label="按场景筛选">
  <button class="chip active" data-d="all" type="button" aria-pressed="true">全部 <b>{len(entries)}</b></button>{chips}
</div>
<div class="grid" id="grid">{cards}</div>
<div class="empty" id="empty">没有匹配的条目</div>
{conflict_block}
</main>
<footer>完整数据：knowledge/pitfalls.json · 技能文件：skill/SKILL.md ·
分场景参考：skill/references/ · 来源中“|”表示多条记录合并</footer>
</div>
<script>{FILTER_JS}</script>
</body></html>"""
    path = outdir / "review.html"
    path.write_text(doc, encoding="utf-8")
    return path
