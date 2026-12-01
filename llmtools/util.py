"""Small, dependency-free helpers shared by both CLIs."""
from __future__ import annotations

import datetime as dt
import html
import json
import math
import re
import urllib.request

# Secret shapes we must never let reach a report, a log or a git commit.
SECRET_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    (re.compile(r"ghp_[A-Za-z0-9]{20,}"), "ghp-***"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{8,}"), "github_pat-***"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AKIA***"),
    (re.compile(r"xox[bap]-[A-Za-z0-9\-]{10,}"), "xox-***"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "***PRIVATE-KEY***"),
    (re.compile(r"(?i)(api[_-]?key|access[_-]?token|secret|password|passwd)\s*[:=]\s*[\"']?"
                r"[A-Za-z0-9_\-\.]{12,}[\"']?"), r"\1=***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9_\-\.=]{12,}"), r"\1***"),
]


def now(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    return dt.datetime.now().strftime(fmt)


def today() -> str:
    return dt.date.today().isoformat()


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def cut_text(text: str, limit: int = 36) -> str:
    """Truncate on a natural boundary so words and filenames are not cut in half."""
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


def percentile(values, pct: float) -> float:
    """Nearest-rank percentile (index = ceil(p/100 * n) - 1).

    Returns 0 for an empty input rather than raising. The naive
    ``round(p/100*(n-1))`` variant reports the 51st of 100 values as the median.
    """
    data = sorted(v for v in values if v is not None)
    if not data:
        return 0
    n = len(data)
    idx = max(0, min(n - 1, math.ceil(pct / 100 * n) - 1))
    return data[idx]


def redact(text: str, key: str = "") -> str:
    """Remove a live API key (exact match) plus anything shaped like a credential."""
    text = "" if text is None else str(text)
    if key and len(key) >= 8:
        text = text.replace(key, "***")
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def bypass_proxy_opener():
    """localhost calls must ignore HTTP(S)_PROXY.

    On this machine the system proxy answers localhost requests with a fabricated
    502, which looks exactly like "the service is down". Bypassing it is the only
    way to see the real ECONNREFUSED.
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def parse_body(raw: str):
    """Accept a plain JSON body or an SSE stream.

    Some gateways ignore ``stream: false`` and answer with ``data: {...}`` lines.
    Treating that as "unparseable" produces false failures, so merge the deltas.
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        pass
    merged: list[str] = []
    last = None
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            obj = json.loads(chunk)
        except Exception:
            continue
        last = obj
        try:
            delta = obj["choices"][0].get("delta") or {}
        except Exception:
            continue
        piece = delta.get("content") or ""
        if piece:
            merged.append(piece)
    if merged:
        return {"choices": [{"message": {"content": "".join(merged)}}]}
    return last


def _repair_json(text: str) -> str:
    """Fix the two ways a model breaks JSON when the source is config-heavy.

    1. An invalid backslash escape: a shell/regex fragment such as
       ``\\.(bak|prev)`` arrives as ``\\.`` which ``json.loads`` rejects.
       Doubling every backslash that does not start a legal escape is safe.
    2. A trailing comma before ``}`` or ``]``.
    """
    text = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", text)
    text = re.sub(r",\s*([}\]])", r"\1", text)
    return text


def extract_json(text: str):
    """Pull the first JSON object out of a model answer (tolerates fences and prose)."""
    text = (text or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    raw = text[start:end + 1]
    for cand in (raw, raw.replace("\n", " "), _repair_json(raw), _repair_json(raw.replace("\n", " "))):
        try:
            return json.loads(cand)
        except Exception:
            continue
    return None


def human_ms(ms) -> str:
    ms = float(ms or 0)
    if ms < 1000:
        return f"{round(ms)} ms"
    return f"{ms / 1000:.1f} s"


def cjk_segment(text: str) -> str:
    """Space out CJK characters so SQLite's tokenizers can match them.

    FTS5's default tokenizer treats a run of Chinese as a single token, so
    "代理" would never match "系统代理劫持". Splitting per character makes
    prefix/substring search behave the way a user expects.
    """
    text = (text or "").lower()
    out = []
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            out.append(" " + ch + " ")
        else:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()
