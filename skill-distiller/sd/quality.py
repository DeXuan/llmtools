"""Quality checks that need the whole library, not one entry at a time.

`find_conflicts` is the one that earns its keep. The same symptom appearing twice
with two incompatible fixes means at least one of them is wrong, and a playbook
that gives contradictory advice is worse than no playbook — a reader follows
whichever line they hit first.
"""
from __future__ import annotations

import difflib
import re

from .extract import norm_key


def _norm_fix(text: str) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "", (text or "").lower())
    return text[:120]


def find_conflicts(entries: list[dict], threshold: float = 0.55,
                   symptom_threshold: float = 0.6) -> list[dict]:
    """Entries that describe the same symptom but prescribe different fixes.

    Pairwise, not bucketed by a prefix. The previous version grouped on the first
    24 characters of the normalised symptom, so two phrasings of the same problem
    that diverged at character 3 landed in different buckets and were never
    compared — recall was effectively zero on real data, where no two records are
    worded identically. Libraries here are tens of entries, so O(n^2) is cheap.
    """
    pool = []
    for entry in entries:
        symptom = _norm_fix(entry.get("symptom") or "")
        if len(symptom) < 8:
            continue
        pool.append((symptom, entry))

    conflicts = []
    for i in range(len(pool)):
        sym_a, a = pool[i]
        for j in range(i + 1, len(pool)):
            sym_b, b = pool[j]
            if abs(len(sym_a) - len(sym_b)) > 60:
                continue
            if difflib.SequenceMatcher(None, sym_a, sym_b).ratio() < symptom_threshold:
                continue
            fix_a, fix_b = _norm_fix(a.get("fix") or ""), _norm_fix(b.get("fix") or "")
            if not fix_a or not fix_b:
                continue
            ratio = difflib.SequenceMatcher(None, fix_a, fix_b).ratio()
            if ratio < threshold:
                conflicts.append({
                    "a": a.get("id", ""), "b": b.get("id", ""),
                    "title_a": a.get("title", ""), "title_b": b.get("title", ""),
                    "symptom": a.get("symptom", ""),
                    "fix_a": a.get("fix", ""), "fix_b": b.get("fix", ""),
                    "similarity": round(ratio, 2),
                })
    conflicts.sort(key=lambda c: c["similarity"])
    return conflicts


def dedupe_refined(entries: list[dict], threshold: float = 0.88):
    """Collapse entries the model rewrote into the same advice.

    The pre-refine dedupe compares raw blocks, so two genuinely different memories
    stay separate — correct. But the rewriter *normalises* phrasing, which is the
    whole point of it, and two different memories about the same failure can come
    back as nearly the same sentence. The library then ships one lesson twice,
    which looks like sloppiness and doubles the reading cost.

    Compare the refined fields instead of the source text. Returns
    ``(kept_entries, merged_count)``.
    """
    def signature(entry: dict) -> str:
        return _norm_fix(" ".join(str(entry.get(field) or "")
                                  for field in ("title", "symptom", "cause", "fix")))

    ordered = sorted(entries, key=lambda e: (-int(e.get("quality") or 0), not e.get("refined")))
    kept: list[tuple[str, dict]] = []
    out: list[dict] = []
    merged = 0

    for entry in ordered:
        sig = signature(entry)
        twin = None
        if len(sig) >= 12:
            for cand_sig, cand in kept:
                if abs(len(sig) - len(cand_sig)) > 80:
                    continue
                if difflib.SequenceMatcher(None, sig, cand_sig).ratio() >= threshold:
                    twin = cand
                    break
        if twin is None:
            kept.append((sig, entry))
            out.append(entry)
            continue

        merged += 1
        src = entry.get("source") or ""
        if src and src not in (twin.get("source") or ""):
            twin["source"] = f"{twin.get('source') or ''} | {src}".strip(" |")
        for field in ("symptom", "cause", "fix", "criterion", "forbid"):
            if not twin.get(field) and entry.get(field):
                twin[field] = entry[field]
        twin["quality"] = max(int(twin.get("quality") or 0), int(entry.get("quality") or 0))

    return out, merged


def summarize(entries: list[dict]) -> dict:
    total = len(entries)
    refined = sum(1 for e in entries if e.get("refined"))
    high = sum(1 for e in entries if e.get("severity") == "high")
    review = sum(1 for e in entries if e.get("needs_review"))
    empty_fix = sum(1 for e in entries if not (e.get("fix") or "").strip())
    return {
        "total": total,
        "refined": refined,
        "unrefined": total - refined,
        "high": high,
        "review": review,
        "empty_fix": empty_fix,
        "refined_rate": round(refined / total * 100) if total else 0,
    }


def health_score(stats: dict, conflicts: int) -> int:
    """One number for "is this library trustworthy yet?".

    Refined ratio dominates because an unrefined entry is a heading, not advice.
    Conflicts and empty fixes are subtractive: they are active defects, not gaps.
    """
    if not stats.get("total"):
        return 0
    score = 60 * stats.get("refined_rate", 0) / 100
    score += 25 * (1 - min(1.0, stats.get("empty_fix", 0) / max(1, stats["total"])))
    score += 15 * (1 - min(1.0, conflicts / max(1, stats["total"])))
    return round(max(0, min(100, score)))
