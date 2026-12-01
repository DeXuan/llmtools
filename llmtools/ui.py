"""Shared visual layer: one dark theme, one set of components, no external assets.

Both reports used to carry their own copy of the CSS, which drifted apart (one had
a badge bug the other didn't). Reports are single files opened from disk, often on
a phone, sometimes printed — so everything here is inline, responsive and
print-aware, and no network request is ever made.
"""
from __future__ import annotations

import html

BASE_CSS = """
:root{
  --bg:#0b0d12; --panel:#141820; --panel2:#1b202a; --line:#2b3240;
  --txt:#e8ecf3; --sub:#9aa5b5; --dim:#7d8899;
  --blue:#0a84ff; --green:#30d158; --orange:#ff9f0a; --red:#ff453a;
  --cyan:#64d2ff; --purple:#bf5af2; --pink:#ff375f;
  --radius:14px; --radius-lg:18px;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--txt);
  font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI Variable","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased}
.wrap{max-width:1180px;margin:0 auto;padding:28px 18px 72px}
/* Keyboard focus must be visible everywhere. Nothing sets outline:none without
   a replacement ring, so Tab never lands on an invisible control. */
:focus-visible{outline:2px solid var(--cyan);outline-offset:2px}
th.sortable button:focus-visible{outline-offset:-3px;border-radius:6px}
/* Visually hidden, still announced: used for <caption> on data tables. */
.sr-only{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;
  clip:rect(0 0 0 0);clip-path:inset(50%);white-space:nowrap;border:0}
header{position:relative;border:1px solid var(--line);border-radius:var(--radius-lg);padding:24px 26px;
  background:linear-gradient(135deg,#141b28,#10131a 62%,#171322);overflow:hidden}
header::after{content:"";position:absolute;inset:0;pointer-events:none;
  background:radial-gradient(720px 220px at 88% -30%,rgba(10,132,255,.20),transparent 70%)}
.kicker{color:var(--cyan);font-size:11px;letter-spacing:2px;font-weight:700}
h1{margin:8px 0 6px;font-size:30px;letter-spacing:-.4px;line-height:1.2}
.lede{color:var(--sub);margin:0;max-width:790px}
.meta{color:var(--dim);font-size:12px;margin-top:12px;line-height:1.7;word-break:break-word}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0 22px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:14px 16px}
.kpi b{display:block;font-size:26px;line-height:1.25;font-variant-numeric:tabular-nums}
.kpi span{color:var(--sub);font-size:12px}
.kpi:nth-child(1) b{color:var(--cyan)}.kpi:nth-child(2) b{color:var(--green)}
.kpi:nth-child(3) b{color:var(--orange)}.kpi:nth-child(4) b{color:var(--purple)}
h2{font-size:19px;margin:32px 0 12px;padding-left:11px;border-left:3px solid var(--blue);letter-spacing:-.2px}
h2 small{color:var(--dim);font-weight:400;font-size:12px;margin-left:8px;letter-spacing:0}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:18px 20px}
.verdict{border:1px solid var(--line);border-radius:var(--radius);padding:15px 18px;margin:0 0 6px;
  font-size:13px;background:var(--panel);line-height:1.75}
.verdict b{display:block;font-size:11px;letter-spacing:1.5px;margin-bottom:5px;color:var(--sub)}
.verdict.bad{border-color:rgba(255,69,58,.35)}.verdict.bad b{color:#ff766e}
.verdict.warn{border-color:rgba(255,159,10,.35)}.verdict.warn b{color:#ffb340}
.verdict.ok{border-color:rgba(48,209,88,.35)}.verdict.ok b{color:#5ee08a}
.table-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:var(--radius);background:var(--panel);
  -webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%;min-width:880px;font-size:13px}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid var(--line);vertical-align:middle}
th{background:var(--panel2);color:var(--sub);font-weight:600;white-space:nowrap;position:sticky;top:0;z-index:2}
/* The header cell itself is not focusable — a <button> inside it is. Padding
   moves onto the button so the whole cell stays the hit area, exactly as when
   the click handler lived on the <th>. */
th.sortable{padding:0}
th.sortable button{display:block;width:100%;margin:0;padding:10px 12px;background:none;border:0;
  color:inherit;font:inherit;font-weight:600;text-align:left;white-space:nowrap;cursor:pointer}
th.sortable button:hover{color:var(--txt)}
th.sortable button::after{content:"↕";opacity:.35;margin-left:5px;font-size:11px}
th.sortable[data-dir="asc"] button::after{content:"↑";opacity:.9}
th.sortable[data-dir="desc"] button::after{content:"↓";opacity:.9}
tr:last-child td{border-bottom:none}
tbody tr:hover{background:rgba(255,255,255,.025)}
.rank{color:var(--dim);font-variant-numeric:tabular-nums}
.model b{display:block;font-size:13px;word-break:break-all;line-height:1.45}
.model span{color:var(--dim);font-size:11px}
.num{text-align:right;font-variant-numeric:tabular-nums}
.score{color:var(--cyan);font-weight:700}
.tag{display:inline-block;padding:1px 8px;border-radius:20px;font-size:11px;font-weight:700;
  white-space:nowrap;line-height:1.6;vertical-align:middle}
.tag.ok{color:#5ee08a;background:rgba(48,209,88,.13);border:1px solid rgba(48,209,88,.3)}
.tag.bad{color:#ff766e;background:rgba(255,69,58,.13);border:1px solid rgba(255,69,58,.32)}
.tag.warn{color:#ffb340;background:rgba(255,159,10,.13);border:1px solid rgba(255,159,10,.32)}
.tag.dim{color:#9aa5b5;background:rgba(154,165,181,.1);border:1px solid var(--line)}
.tag.info{color:var(--cyan);background:rgba(100,210,255,.1);border:1px solid rgba(100,210,255,.28)}
.err{color:var(--sub);font-size:12px}
.actions{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}
.action{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.action b{display:block;font-size:12px;color:var(--txt);margin-bottom:3px;line-height:1.55}
.action span{display:block;color:var(--sub);font-size:12px;line-height:1.6}
.action span.tag{display:inline-block;margin:0 2px}
.bar-row{display:grid;grid-template-columns:170px 1fr 46px;gap:10px;align-items:center;
  margin:7px 0;font-size:12px;color:var(--sub)}
.bar-track{height:9px;background:#222936;border-radius:6px;overflow:hidden}
.bar-fill{display:block;height:100%;border-radius:6px;transition:width .4s ease}
.bar-row b{text-align:right;color:var(--sub);font-weight:400;font-variant-numeric:tabular-nums}
.picks{display:grid;grid-template-columns:repeat(5,1fr);gap:10px}
.pick{background:var(--panel);border:1px solid var(--line);border-radius:13px;padding:14px}
.pick-top span{color:var(--dim);font-size:11px;margin-right:5px}
.pick-top b{font-size:12px;line-height:1.4;display:block;margin-top:3px;word-break:break-all}
.pick-meta{color:var(--sub);font-size:11px;margin-top:7px}
.pick-agent{color:var(--green);font-size:11px;margin-top:5px}
pre{background:#0e1219;border:1px solid var(--line);border-radius:10px;padding:13px 15px;
  overflow-x:auto;font-size:12px;line-height:1.65;margin:0;color:#c9d4e4}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.copy{position:relative}
.copy button{position:absolute;top:8px;right:8px;background:rgba(255,255,255,.06);color:var(--sub);
  border:1px solid var(--line);border-radius:7px;font-size:11px;padding:3px 9px;cursor:pointer}
.copy button:hover{color:var(--txt);border-color:var(--blue)}
.empty{text-align:center;color:var(--dim);padding:46px 0;font-size:13px}
footer{margin-top:34px;border-top:1px solid var(--line);padding-top:14px;color:var(--dim);font-size:12px;line-height:1.8}
.spark{display:block;width:100%;height:auto;overflow:visible}
.legend{display:flex;gap:16px;flex-wrap:wrap;color:var(--dim);font-size:11px;margin-top:8px}
.legend i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:5px;vertical-align:middle}
@media(max-width:900px){
  .kpis{grid-template-columns:repeat(2,1fr)}
  .picks{grid-template-columns:repeat(2,1fr)}
  .actions{grid-template-columns:1fr}
  h1{font-size:23px}
  .wrap{padding:20px 13px 60px}
  .bar-row{grid-template-columns:120px 1fr 38px}
}
@media(max-width:520px){
  .picks{grid-template-columns:1fr}
  .kpi b{font-size:22px}
}
@media print{
  :root{--bg:#fff;--panel:#fff;--panel2:#f4f5f7;--line:#d8dbe2;--txt:#111;--sub:#444;--dim:#666}
  body{background:#fff}
  header::after{display:none}
  .copy button{display:none}
  .table-wrap{overflow:visible}
  table{min-width:0}
  h2{break-after:avoid}
  .pick,.kpi,.panel,.card{break-inside:avoid}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
"""

TABLE_SORT_JS = """
(function(){
  document.querySelectorAll('table.sortable').forEach(function(t){
    var tb=t.tBodies[0]; if(!tb) return;
    var ths=t.querySelectorAll('th');
    ths.forEach(function(th,i){
      th.classList.add('sortable');
      // aria-sort is the only sort state a screen reader can announce; keeping
      // it in sync with the visual arrow is what makes the button meaningful.
      if(!th.hasAttribute('aria-sort')) th.setAttribute('aria-sort','none');
      // The handler lives on the <th> so a mouse click anywhere in the cell and
      // a keyboard activation of the inner <button> (Enter/Space fire a click
      // that bubbles) both go through this one path.
      th.addEventListener('click',function(){
        // First click sorts descending. On a leaderboard the useful end is the
        // top, and the previous ascending-first order put every 0-score failure
        // at the top of the "得分" column — the opposite of what was asked for.
        var dir = th.dataset.dir==='desc' ? 'asc' : 'desc';
        ths.forEach(function(o){
          o.removeAttribute('data-dir');
          o.setAttribute('aria-sort','none');
        });
        th.dataset.dir=dir;
        th.setAttribute('aria-sort', dir==='asc' ? 'ascending' : 'descending');
        var rows=Array.prototype.slice.call(tb.rows);
        rows.sort(function(a,b){
          var x=a.cells[i], y=b.cells[i]; if(!x||!y) return 0;
          var vx=x.dataset.v!==undefined?x.dataset.v:x.innerText.trim();
          var vy=y.dataset.v!==undefined?y.dataset.v:y.innerText.trim();
          var nx=parseFloat(vx), ny=parseFloat(vy);
          if(!isNaN(nx)&&!isNaN(ny)) return dir==='asc'?nx-ny:ny-nx;
          return dir==='asc'?vx.localeCompare(vy,'zh'):vy.localeCompare(vx,'zh');
        });
        rows.forEach(function(r){tb.appendChild(r)});
      });
    });
  });
})();
"""

COPY_JS = """
(function(){
  document.querySelectorAll('.copy button').forEach(function(b){
    b.addEventListener('click',function(){
      var pre=b.parentElement.querySelector('pre'); if(!pre) return;
      var txt=pre.innerText, done=function(){b.textContent='已复制';setTimeout(function(){b.textContent='复制'},1400)};
      if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(txt).then(done,done);}
      else{var ta=document.createElement('textarea');ta.value=txt;document.body.appendChild(ta);
        ta.select();try{document.execCommand('copy')}catch(e){}document.body.removeChild(ta);done();}
    });
  });
})();
"""


def css() -> str:
    return BASE_CSS


def kpis(items) -> str:
    cells = []
    for value, label in items:
        cells.append(f'<div class="kpi"><b>{html.escape(str(value))}</b><span>{html.escape(str(label))}</span></div>')
    return '<div class="kpis">' + "".join(cells) + "</div>"


def tag(kind: str, text: str) -> str:
    return f'<span class="tag {html.escape(kind)}">{html.escape(str(text))}</span>'


def bar_rows(pairs, color: str = "var(--red)") -> str:
    """Categorical bar chart. Bar width is scaled to the largest value (a
    magnitude comparison), so ``role="progressbar"`` would be wrong — a progress
    bar implies one completion state, not N categories. ``role="img"`` plus a
    label carrying the real number and its share of the total is honest, and it
    collapses the three visual pieces into one spoken sentence."""
    pairs = list(pairs)
    if not pairs:
        return ""
    peak = max(v for _, v in pairs) or 1
    total = sum(float(v or 0) for _, v in pairs) or 1
    out = []
    for label, value in pairs:
        width = round(value / peak * 100)
        share = round(float(value or 0) / total * 100)
        out.append(
            f'<div class="bar-row" role="img" aria-label="{html.escape(str(label))}：{html.escape(str(value))}，占 {share}%">'
            f'<span>{html.escape(str(label))}</span>'
            f'<span class="bar-track" aria-hidden="true"><span class="bar-fill" style="width:{width}%;background:{color}"></span></span>'
            f"<b>{value}</b></div>"
        )
    return "".join(out)


def sparkline(values, width: int = 640, height: int = 90, color: str = "#64d2ff") -> str:
    """Tiny dependency-free trend chart. Values are 0-100 percentages."""
    data = [max(0.0, min(100.0, float(v or 0))) for v in (values or [])]
    if not data:
        return '<div class="empty">还没有历史记录</div>'
    n = len(data)
    pad = 4
    step = (width - pad * 2) / max(1, n - 1) if n > 1 else 0
    pts = []
    for i, v in enumerate(data):
        x = pad + i * step
        y = pad + (height - pad * 2) * (1 - v / 100)
        pts.append((x, y))
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = f"{pad},{height - pad} " + line + f" {pad + (n - 1) * step:.1f},{height - pad}"
    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.6" fill="{color}"><title>{data[i]:.0f}%</title></circle>'
        for i, (x, y) in enumerate(pts)
    )
    # The label has to carry the shape of the data, not just its name: a graph
    # whose only accessible name is "可用率趋势" tells a screen-reader user nothing.
    label = (f"可用率趋势：共 {n} 次体检，最低 {min(data):.0f}%，"
             f"最高 {max(data):.0f}%，最新 {data[-1]:.0f}%")
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" role="img" aria-label="{label}">'
        f"<title>{label}</title>"
        f'<defs><linearGradient id="sg" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{color}" stop-opacity=".35"/>'
        f'<stop offset="100%" stop-color="{color}" stop-opacity="0"/></linearGradient></defs>'
        f'<polygon points="{area}" fill="url(#sg)"/>'
        f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>{dots}</svg>'
    )


def code_block(text: str) -> str:
    return (f'<div class="copy"><button type="button">复制</button>'
            f"<pre><code>{html.escape(text)}</code></pre></div>")
