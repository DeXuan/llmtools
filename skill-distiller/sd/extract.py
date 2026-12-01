"""Extraction: turn raw memory markdown into candidate pitfall records.

This is the rule-based half of the pipeline. It is deliberately conservative: a
false entry costs a human review, a missed one costs nothing. Everything that
looks like a report, a changelog or an article digest is dropped before an LLM
ever sees it, because the model is asked to *rewrite* what it is given and will
happily invent structure for a paragraph about reading counts.
"""
from __future__ import annotations

import difflib
import glob
import hashlib
import os
import re
from pathlib import Path

from llmtools.util import redact

DOMAINS = [
    ("Windows/批处理", r"\.bat|\.ps1|powershell|cmd\.exe|chcp|GBK|CRLF|UAC|注册表|计划任务|taskkill|net stop|环境变量|编码"),
    ("代理/网络", r"HTTP_PROXY|HTTPS_PROXY|反向代理|正向代理|proxy|localhost|127\.0\.0\.1|ECONNREFUSED|502|DNS|端口|防火墙|curl|TLS|证书|抓包"),
    ("Tailscale/SSH", r"tailscale|ssh|互信|免密|私钥|MobaXterm|DERP|100\.\d+\.\d+\.\d+|节点|隧道"),
    ("容器/服务器", r"docker|容器|nginx|systemd|journalctl|shell|镜像|/usr|监听|daemon|进程|sudo|权限|目录"),
    ("模型/网关", r"9router|模型|model|API|token|额度|429|401|404|410|stream|provider|hermes|openclaw|claude|combo|fallback"),
    ("前端/看板", r"html|css|svg|DOM|XSS|分页|响应式|对比度|localStorage|toISOString|白屏|JSON\.parse|看板|grid|flex|布局|图标|filament|渲染|标签|样式"),
    ("基金/数据", r"基金|持仓|QDII|净值|定投|收益|申购|限额|Excel|CSV|日期"),
    ("自动化/备份", r"定时|cron|备份|自动化|脚本|告警|巡检|部署|DEPLOY_FAIL|静默失败|发布|落盘"),
    ("工程/测试", r"测试|断言|假绿|回归|覆盖率|自检|门禁|基线|A/B|竞态|E2E|QA"),
]

DOMAIN_SLUG = {
    "Windows/批处理": "windows-batch",
    "代理/网络": "proxy-network",
    "Tailscale/SSH": "tailscale-ssh",
    "容器/服务器": "container-server",
    "模型/网关": "model-gateway",
    "前端/看板": "frontend-dashboard",
    "基金/数据": "fund-data",
    "自动化/备份": "automation-backup",
    "工程/测试": "engineering-test",
    "其他": "misc",
}

SIGNAL_PATTERNS = {
    "symptom": re.compile(r"报错|错误|失败|超时|异常|踩坑|坑|症状|现象|表现为|假活|假绿|不生效|无法|连不上|打不开|白屏|崩溃|卡死|404|401|403|410|429|500|502|ECONN|TIMEOUT|FAIL|挂掉|消失|乱码|错位"),
    "cause": re.compile(r"根因|原因|因为|由于|导致|本质|其实是|问题在于|来源|触发条件|复现"),
    "fix": re.compile(r"正解|改为|改成|修复|解决|方案|应该|只需|直接|换成|加一个|补一步|正确做法|处理|绕开|降级|重装|重启"),
    "criterion": re.compile(r"判据|验证|确认|实测|证明|检查|核对|必须|断言|证据|复跑|对照|看是否|用.*确认"),
    "forbid": re.compile(r"不要|禁止|别|切忌|不能|避免|绝不|严禁|别再|勿"),
}
SEVERITY_HI = re.compile(r"🔴|致命|严重|数据丢失|安全|XSS|生产|P0|不可逆")
SEVERITY_MID = re.compile(r"⚠️|注意|小心|容易|坑")
PATH_RE = re.compile(r"[A-Za-z]:\\\\?[^\s，。；]+|/[A-Za-z0-9_.\-/]{2,}")
CODE_RE = re.compile(r"`[^`]{2,80}`")

HEADING_SKIP = re.compile(r"^(工作日志|今日|日志|记录|总结|备注|TODO|待办|本轮|续|收尾|其它|其他)$")

ARTICLE_NOISE = re.compile(r"公众号|爆款|选题|阅读量|标题四要素|排版|发布 mp-|文章|稿件|成稿|推文|种草|长文|粉丝|流量|转化率")
ROUND_NOISE = re.compile(r"第\s*\d+\s*轮|第\s*\d+\s*次执行|批次\s*B\d+|巡检（第|^\s*\d+\s*[·.]\s*\S{0,20}巡检")
STRONG_MARK = re.compile(r"坑|踩坑|根因|正解|判据|症状|现象|假活|假绿|不生效|静默失败|报错|失败|超时|踩过|勿重蹈")
FAIL_MARK = re.compile(r"报错|失败|超时|异常|不生效|假活|假绿|静默失败|白屏|崩溃|卡死|连不上|打不开|404|401|403|410|429|500|502|ECONN|TIMEOUT|FAIL|挂掉|乱码|错位")


def clean_md(text: str) -> str:
    """Strip markdown and credentials.

    Order matters: redact first. A pasted key must never survive into a report,
    a CSV or a git commit, and cleaning first would change the token shape and
    let a mangled secret slip past the pattern.

    The redaction itself is delegated to ``llmtools.util.redact`` so there is one
    credential pattern list in the project instead of two that drift apart — the
    distiller used to miss ``github_pat_`` and AWS keys that the report layer
    already caught.
    """
    text = redact((text or "").replace("\u200b", "").replace("\ufeff", ""))
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"`{1,3}", "", text)
    text = re.sub(r"\*\*|__|~~", "", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text)
    text = re.sub(r"^\s*[-*+•]\s+", "", text)
    text = re.sub(r"^\s*\d+[.)、]\s+", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def norm_key(text: str) -> str:
    text = clean_md(text).lower()
    text = re.sub(r"[0-9]+", "#", text)
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "", text)
    return text[:220]


def classify(text: str) -> str:
    scores = []
    for name, pattern in DOMAINS:
        hits = len(re.findall(pattern, text, re.I))
        if hits:
            scores.append((hits, name))
    if not scores:
        return "其他"
    scores.sort(reverse=True)
    return scores[0][1]


def cut_text(text: str, limit: int = 36) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = max(head.rfind(ch) for ch in "，。；：、,; ")
    if cut >= max(4, limit // 3):
        head = head[:cut]
    else:
        space = head.rfind(" ")
        if space >= max(4, limit // 3):
            head = head[:space]
    return head.rstrip(" -—:：，。、；;|")


def clean_field(text: str) -> str:
    text = clean_md(text)
    text = re.sub(r"^(症状|现象|表现|根因|原因|正解|解法|修复|方案|判据|验证|确认|禁区|禁止|注意)\s*[:：]\s*", "", text)
    text = re.sub(r"^[①②③④⑤⑥⑦⑧⑨⑩\-—•\s]+", "", text)
    return text[:260].strip()


def pick_sentence(sentences, pattern):
    for sentence in sentences:
        if pattern.search(sentence) and 6 <= len(sentence) <= 240:
            return sentence.strip(" -—:：")
    return ""


def _chunk_long(block: str, limit: int = 620, minimum: int = 28):
    """Split an over-long block on sentence boundaries, then hard-wrap the rest.

    A block with no punctuation at all (a pasted log, a one-line config value)
    offers no boundary to split on. Splitting on length is crude but still far
    better than dropping the whole block, which is what used to happen: it failed
    the ``<= 760`` check in ``extract_entry`` and vanished without a trace.
    """
    parts = [p.strip() for p in re.split(r"(?<=[。；;！？!?])", block) if p.strip()]
    pieces: list[str] = []
    for part in parts:
        while len(part) > limit:
            pieces.append(part[:limit])
            part = part[limit:]
        if part:
            pieces.append(part)
    buf = ""
    for part in pieces:
        if buf and len(buf) + len(part) > limit:
            if len(buf) >= minimum:
                yield buf
            buf = part
        else:
            buf += part
    if len(buf) >= minimum:
        yield buf


def split_blocks(text: str):
    """Yield (heading, block) pairs from a markdown document.

    Blocks longer than ~760 chars are split on sentence boundaries, because a
    single block that wanders across three topics produces an entry whose fields
    each come from a different subject — the worst quality failure we saw.
    """
    heading = ""
    current: list[str] = []
    in_bullet = False

    def flush():
        nonlocal current, in_bullet
        if current:
            block = clean_md("\n".join(current))
            if 28 <= len(block) <= 760:
                yield heading, block
            elif len(block) > 760:
                for chunk in _chunk_long(block):
                    yield heading, chunk
        current = []
        in_bullet = False

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            if current:
                yield from flush()
            continue
        if re.match(r"^\s{0,3}#{1,6}\s+", line):
            if current:
                yield from flush()
            heading = clean_md(line)
            continue
        if re.match(r"^\s*[-*+•]\s+", line) or re.match(r"^\s*\d+[.)、]\s+", line):
            if current:
                yield from flush()
            current = [line]
            in_bullet = True
            continue
        if in_bullet and (raw.startswith("  ") or raw.startswith("\t")):
            current.append(line)
            continue
        if current:
            current.append(line)
        else:
            current = [line]
            in_bullet = False
    if current:
        yield from flush()


def extract_entry(heading: str, block: str, source: str):
    """Decide whether one block is a pitfall record, and pre-fill its fields."""
    text = block.strip()
    if len(text) < 32 or len(text) > 760:
        return None
    if text.startswith(("```", "|---", "| ---")):
        return None
    digits = sum(ch.isdigit() for ch in text)
    if digits / max(1, len(text)) > 0.17 and not (PATH_RE.search(text) or CODE_RE.search(text)):
        return None
    if ROUND_NOISE.search(text) and not re.search(r"根因|正解|判据|踩坑|勿重蹈", text):
        return None
    article_hits = len(ARTICLE_NOISE.findall(text))
    if article_hits >= 2 and not re.search(r"根因|正解|判据|报错|失败|超时|不生效", text):
        return None

    heading_pitfall = bool(re.search(r"坑|教训|bug|故障|排错|根因|修复|复盘|异常|报错|假绿|假活|踩雷|问题", heading, re.I))
    strong_core = (bool(re.search(r"根因|坑|踩坑|勿重蹈", text))
                   and bool(re.search(r"正解|判据|修复|解决|必须|不要|禁止", text))
                   and bool(FAIL_MARK.search(text)))
    if "MEMORY.md" not in source and not heading_pitfall and not strong_core:
        return None
    if article_hits >= 1 and not heading_pitfall and not strong_core:
        return None
    if not FAIL_MARK.search(text) and not heading_pitfall:
        return None

    counts = {k: len(p.findall(text)) for k, p in SIGNAL_PATTERNS.items()}
    signal_types = sum(1 for v in counts.values() if v)
    if signal_types < 3:
        return None
    if not (counts["symptom"] or counts["cause"]):
        return None
    if not (counts["fix"] or counts["criterion"] or counts["forbid"]):
        return None
    if not FAIL_MARK.search(text) and not STRONG_MARK.search(text):
        return None

    sentences = [s.strip() for s in re.split(r"(?<=[。；;！？!?])\s*|\n+", text) if s.strip()]
    values = {
        "symptom": clean_field(pick_sentence(sentences, SIGNAL_PATTERNS["symptom"])),
        "cause": clean_field(pick_sentence(sentences, SIGNAL_PATTERNS["cause"])),
        "fix": clean_field(pick_sentence(sentences, SIGNAL_PATTERNS["fix"])),
        "criterion": clean_field(pick_sentence(sentences, SIGNAL_PATTERNS["criterion"])),
        "forbid": clean_field(pick_sentence(sentences, SIGNAL_PATTERNS["forbid"])),
    }
    # The same sentence often trips several patterns. Keeping it in one field only
    # avoids the "four columns, identical text" output that made v1 unreadable.
    used: dict[str, str] = {}
    for field in ("cause", "fix", "criterion", "symptom", "forbid"):
        value = values[field]
        if not value:
            continue
        if value in used:
            values[field] = ""
        else:
            used[value] = field
    if not (values["symptom"] or values["cause"]):
        return None
    if not (values["fix"] or values["criterion"] or values["forbid"]):
        return None

    title_src = heading if (heading and not HEADING_SKIP.search(heading)
                            and not ROUND_NOISE.search(heading) and len(heading) >= 6) else ""
    if not title_src:
        title_src = values["symptom"] or values["cause"] or sentences[0]
    title = clean_md(title_src)
    title = re.sub(r"^[\d.、)\s]+", "", title)
    title = re.sub(r"^(一|二|三|四|五|六|七|八|九|十)、", "", title)[:46].strip(" -—:：")

    severity = "high" if SEVERITY_HI.search(text) else ("mid" if SEVERITY_MID.search(text) else "low")
    quality = signal_types * 2
    if STRONG_MARK.search(text):
        quality += 2
    if PATH_RE.search(text) or CODE_RE.search(text):
        quality += 2
    if 60 <= len(text) <= 420:
        quality += 1
    if severity == "high":
        quality += 2
    if article_hits >= 2:
        quality -= 4
    if ROUND_NOISE.search(text):
        quality -= 3
    if "MEMORY.md" in source:
        quality += 1

    return {
        "title": title or "未命名条目",
        "domain": classify(text),
        "severity": severity,
        **values,
        "text": text[:1200],
        "source": source,
        "quality": quality,
        "needs_review": bool(re.search(r"必须", text) and re.search(r"不要|禁止", text)),
        "hash": hashlib.sha1(norm_key(text).encode("utf-8")).hexdigest()[:12],
        "id": "",
        "refined": False,
    }


def _home_dir() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(Path.home()))


def display_source(path, root) -> str:
    """A source label that identifies the file without leaking the home directory.

    Absolute paths in a shipped artefact publish the author's username, drive
    layout and project folder names — the kind of detail that turns a tool repo
    into an accidental OSINT post. Keep the part that locates the file *inside*
    the scanned tree; collapse anything outside it to a home-relative or bare
    name. The label is not part of any hash, so changing it does not disturb
    previously stored entries.
    """
    p = Path(path)
    for base, prefix in ((Path(root), ""), (_home_dir(), "~/")):
        try:
            return prefix + p.resolve().relative_to(base.resolve()).as_posix()
        except (ValueError, OSError):
            continue
    return p.name


def read_text_any(path) -> tuple[str, str]:
    """Read a memory file in whatever encoding it was saved in.

    A note saved by cmd.exe-era tooling is GBK, not UTF-8. Reading it with
    ``errors="ignore"`` deletes every non-ASCII byte without raising, so the file
    contributed a handful of mojibake fragments and nothing anywhere said so.
    Decode strictly, try the usual suspects, and report which one won.
    """
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8/replace"


def collect(root: Path, extra_files, include_global: bool = True) -> list[Path]:
    files = []
    for item in extra_files:
        path = Path(item)
        if path.exists():
            files.append(path)
    if include_global:
        global_memory = _home_dir() / ".workbuddy" / "MEMORY.md"
        if global_memory.exists():
            files.append(global_memory)
    files += [Path(p) for p in glob.glob(str(root / "**" / ".workbuddy" / "memory" / "*.md"), recursive=True)]
    seen, unique = set(), []
    for path in files:
        resolved = str(path.resolve()).lower()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def dedupe(entries: list[dict]) -> list[dict]:
    """Collapse the same lesson recorded on several days.

    Comparison happens inside a domain: two different domains can legitimately
    describe similar-sounding symptoms (a 502 from a proxy and a 502 from a
    gateway), and merging them loses the distinction.
    """
    by_domain: dict[str, list[dict]] = {}
    for entry in entries:
        by_domain.setdefault(entry["domain"], []).append(entry)

    out: list[dict] = []
    for items in by_domain.values():
        items.sort(key=lambda e: (-e["quality"], -len(e["text"])))
        kept: list[dict] = []
        for entry in items:
            key = norm_key(entry["text"])[:120]
            duplicate = None
            for candidate in kept:
                if candidate["hash"] == entry["hash"]:
                    duplicate = candidate
                    break
                if abs(len(candidate["text"]) - len(entry["text"])) > 600:
                    continue
                if difflib.SequenceMatcher(None, key, norm_key(candidate["text"])[:120]).ratio() >= 0.86:
                    duplicate = candidate
                    break
            if duplicate:
                if entry["source"] not in duplicate["source"]:
                    duplicate["source"] += " | " + entry["source"]
                for field in ("symptom", "cause", "fix", "criterion", "forbid"):
                    if not duplicate[field] and entry[field]:
                        duplicate[field] = entry[field]
                duplicate["quality"] = max(duplicate["quality"], entry["quality"])
                continue
            kept.append(entry)
            out.append(entry)

    out.sort(key=lambda e: (-e["quality"], e["domain"], e["title"]))
    for i, entry in enumerate(out, 1):
        entry["id"] = f"P{i:03d}"
    return out
