#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skill-distiller — turn scattered memory into a reviewable pitfall playbook.

Pipeline: collect memory files → rule-extract candidates → dedupe →
(optional) LLM rewrite → conflicts → JSON/CSV + SKILL.md + references + review.html

Exit codes
----------
0  ok
2  environment/config problem (e.g. --refine without a reachable gateway key)
3  no usable entries
4  failed to write output
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from llmtools import __version__  # noqa: E402
from llmtools.config import Settings  # noqa: E402
from llmtools.gateway import Gateway  # noqa: E402
from llmtools.state import SchemaBroken, SchemaTooNew, State  # noqa: E402
from llmtools.util import now  # noqa: E402
from sd import render  # noqa: E402
from sd.extract import (collect, dedupe, display_source, extract_entry,  # noqa: E402
                        read_text_any, split_blocks)
from sd.quality import dedupe_refined, find_conflicts, health_score, summarize  # noqa: E402
from sd.refine import refine_entries  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="skill-distiller",
        description="Distill pitfalls from memory files into a reviewable playbook.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  distill.py
  distill.py --refine --refine-workers 5
  distill.py --incremental --refine        # only rewrite entries that changed
  distill.py --search "tailscale 互信"
""")
    ap.add_argument("--version", action="version", version=f"llmtools {__version__}")
    ap.add_argument("--root", default=str(Path.home() / "WorkBuddy"))
    ap.add_argument("--memory", action="append", default=[], help="extra memory files")
    ap.add_argument("--no-global-memory", action="store_true",
                    help="do not read ~/.workbuddy/MEMORY.md (useful for a clean one-tree run)")
    ap.add_argument("--out", default=str(HERE / "output"))
    ap.add_argument("--max-skill", type=int, default=80)
    ap.add_argument("--min-quality", type=int, default=0, help="drop entries below this quality score")
    ap.add_argument("--json", action="store_true", help="machine-readable summary on stdout")

    g = ap.add_argument_group("refine")
    g.add_argument("--refine", action="store_true", help="use a gateway model to rewrite each entry")
    g.add_argument("--refine-model", default="", help="default from config (yun/u2-flash)")
    g.add_argument("--refine-base", default="", help="default: the configured gateway")
    g.add_argument("--refine-workers", type=int, default=4)
    g.add_argument("--refine-timeout", type=int, default=90)
    g.add_argument("--refine-fallback", default="", help="comma-separated models tried on failure")
    g.add_argument("--incremental", action="store_true",
                   help="reuse already-refined entries from the state db; only rewrite what changed")
    g.add_argument("--recheck-skips", action="store_true",
                   help="re-evaluate blocks previously judged non-incidents (costs calls re-seeing them)")
    g.add_argument("--gateway-key", default="")

    g = ap.add_argument_group("library")
    g.add_argument("--search", default="", metavar="QUERY", help="search the stored library and exit")
    g.add_argument("--search-limit", type=int, default=15)
    g.add_argument("--no-state", action="store_true", help="do not persist entries to the state db")
    return ap


def _print_search(state: State, query: str, limit: int) -> int:
    rows = state.search(query, limit=limit)
    if not rows:
        print(f"没有匹配「{query}」的条目（库内 {state.entry_stats()['active']} 条）")
        return 0
    print(f"命中 {len(rows)} 条：")
    for row in rows:
        print(f"\n[{row['id'] or row['hash']}] {row['domain']} · {row['severity']} · Q{row['quality']}")
        print(f"  {row['title']}")
        for label, key in (("现象", "symptom"), ("根因", "cause"), ("正解", "fix")):
            if row.get(key):
                print(f"  {label}：{row[key][:110]}")
    return 0


def _reuse_from_state(state: State, hashes: set[str]) -> dict[str, dict]:
    """Stored, already-refined entries keyed by hash — the core of --incremental."""
    out = {}
    for row in state.all_entries(include_stale=True):
        if row["hash"] in hashes and row.get("refined"):
            out[row["hash"]] = {
                "id": "", "hash": row["hash"], "title": row["title"], "domain": row["domain"],
                "severity": row["severity"], "symptom": row["symptom"], "cause": row["cause"],
                "fix": row["fix"], "criterion": row["criterion"], "forbid": row["forbid"],
                "quality": row["quality"], "source": row["source"], "text": "",
                "refined": True, "refined_by": "state-cache", "needs_review": False,
                "section": "", "cached": True,
            }
    return out


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings.load({"refine_model": args.refine_model or None,
                              "refine_fallback": args.refine_fallback or None})

    try:
        state = None if args.no_state else State(settings.state_db)
    except (SchemaTooNew, SchemaBroken) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.search:
        if state is None:
            print("ERROR: --search needs the state db (remove --no-state)", file=sys.stderr)
            return 2
        return _print_search(state, args.search, args.search_limit)

    quiet = args.json
    files = collect(Path(args.root), args.memory, include_global=not args.no_global_memory)
    raw = []
    encodings: Counter = Counter()
    unreadable: list[str] = []
    for path in files:
        try:
            text, enc = read_text_any(path)
        except OSError as exc:
            # A permission error on one memory file must not silently shrink the
            # corpus: the entry count changing between runs is the only symptom.
            unreadable.append(f"{path}: {exc}")
            continue
        encodings[enc] += 1
        label = display_source(path, args.root)
        for heading, block in split_blocks(text):
            entry = extract_entry(heading, block, label)
            if entry and entry["quality"] >= args.min_quality:
                raw.append(entry)

    if unreadable and not quiet:
        print(f"warn: 跳过 {len(unreadable)} 个无法读取的记忆文件", file=sys.stderr)
        for line in unreadable[:5]:
            print(f"  - {line}", file=sys.stderr)
    odd = {k: v for k, v in encodings.items() if k not in ("utf-8", "utf-8-sig", "utf-8/replace")}
    if odd and not quiet:
        print(f"note: 非 UTF-8 编码的记忆文件 {odd}（已按该编码解码）")

    entries = dedupe(raw)
    if not entries:
        print("ERROR: no entry survived extraction. Check --root / --memory.", file=sys.stderr)
        return 3

    reused: dict[str, dict] = {}
    if args.incremental and state:
        # Only entries whose text is byte-identical can be reused: the hash covers
        # the text, so a changed block is a different hash and gets rewritten.
        reused = _reuse_from_state(state, {e["hash"] for e in entries})
        if not args.recheck_skips:
            skipped_before = state.skipped_hashes()
            if skipped_before:
                before = len(entries)
                entries = [e for e in entries if e["hash"] not in skipped_before]
                if not quiet and before != len(entries):
                    print(f"incremental: {before - len(entries)} 条此前已判定为非经验，跳过（--recheck-skips 可重判）")
        if not quiet:
            print(f"incremental: {len(reused)}/{len(entries)} 条目命中缓存，无需重新改写")

    refine_stats = None
    if args.refine:
        key = args.gateway_key or settings.api_key
        if not key:
            print("ERROR: no gateway key; set LLMTOOLS_API_KEY or pass --gateway-key.", file=sys.stderr)
            return 2
        base = args.refine_base or settings.base_url
        model = args.refine_model or settings.refine_model
        todo = [e for e in entries if e["hash"] not in reused]
        if not quiet:
            print(f"refining {len(todo)} entries via {model} (workers={args.refine_workers})")
        gw = Gateway(base, key, timeout=args.refine_timeout)
        chain = [m.strip() for m in (args.refine_fallback or settings.refine_fallback).split(",") if m.strip()]

        def progress(done, total, fails, skips):
            print(f"  refined {done}/{total} (fail {fails}, skip {skips})")

        refined, refine_stats = refine_entries(
            todo, gw, model, workers=args.refine_workers, timeout=args.refine_timeout,
            fallback_models=chain, progress=None if quiet else progress)
        gw.close()
        by_hash = {e["hash"]: e for e in refined}
        if state:
            # A transient model failure must not downgrade an entry that was
            # already refined in an earlier run — otherwise the library changes
            # quality from one run to the next for no real reason.
            failed_map = {e["hash"]: e for e in refined if not e.get("refined")}
            cached = _reuse_from_state(state, set(failed_map))
            for key, prev in cached.items():
                base = dict(failed_map[key])
                for field in ("title", "domain", "severity", "symptom", "cause", "fix",
                              "criterion", "forbid", "quality"):
                    base[field] = prev[field]
                base.update({"refined": True, "refined_by": "state-cache", "needs_review": False})
                by_hash[key] = base
        # An entry missing from `refined` was judged "not an incident" and skipped.
        # Falling back to the original would quietly put it back in the library.
        dropped = {e["hash"] for e in todo if e["hash"] not in by_hash}
        if args.incremental and state and dropped:
            state.mark_skip(dropped)
        merged = []
        for entry in entries:
            if entry["hash"] in dropped:
                continue
            merged.append(reused.get(entry["hash"]) or by_hash[entry["hash"]])
        entries = merged
        if not quiet:
            print(f"refine ok={refine_stats['ok']} fail={refine_stats['fail']} "
                  f"skip={refine_stats['skipped']} {refine_stats['fail_kinds'][:3]}")
    elif reused:
        # No --refine but --incremental: keep what the store already knows instead
        # of silently degrading every entry back to the rule-extracted version.
        entries = [reused.get(e["hash"], e) for e in entries]
        if not quiet:
            print(f"incremental: 复用 {len(reused)} 条已改写条目（未调用模型）")

    entries.sort(key=lambda e: (-e["quality"], e["domain"]))
    for i, entry in enumerate(entries, 1):
        entry["id"] = f"P{i:03d}"

    # The rewrite normalises phrasing, so two different memories can land on the
    # same advice. Pre-refine dedupe cannot see that — it compares raw blocks.
    post_merge = 0
    if refine_stats:
        entries, post_merge = dedupe_refined(entries)
        if post_merge and not quiet:
            print(f"post-refine dedupe: {post_merge} 条被改写成同一结论，已合并")
        for i, entry in enumerate(entries, 1):
            entry["id"] = f"P{i:03d}"

    conflicts = find_conflicts(entries)
    stats = summarize(entries)
    health = health_score(stats, len(conflicts))

    state_stats = {}
    if state:
        run_id = state.start_run("distill", note="refine" if args.refine else "rules")
        state_stats = state.upsert_entries(entries, run_id)
        state.finish_run(run_id, {"entries": len(entries), "files": len(files),
                                  "refined": stats["refined"], **state_stats})

    outdir = Path(args.out)
    meta = {"generated": now("%Y-%m-%d %H:%M"), "files": len(files), "raw": len(raw),
            "entries": len(entries), "health": health, "state": state_stats,
            "encodings": dict(encodings), "unreadable": len(unreadable),
            "post_refine_merged": post_merge}
    if refine_stats:
        meta["refine"] = refine_stats
    try:
        render.write_json_csv(entries, outdir / "knowledge")
        render.write_skill(entries, outdir / "skill", meta, max_items=args.max_skill, conflicts=conflicts)
        render.write_html(entries, outdir, meta, conflicts=conflicts)
    except Exception as exc:
        print(f"ERROR: failed to write output: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 4

    summary = {
        "generated": meta["generated"],
        "files": len(files),
        "encodings": dict(encodings),
        "unreadable": unreadable,
        "raw": len(raw),
        "entries": len(entries),
        "refined": stats["refined"],
        "unrefined": stats["unrefined"],
        "health": health,
        "conflicts": len(conflicts),
        "post_refine_merged": post_merge,
        "domains": dict(Counter(e["domain"] for e in entries).most_common()),
        "state": state_stats,
        "output": str(outdir),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"files={len(files)} raw={len(raw)} kept={len(entries)} health={health}")
        if state_stats:
            print(f"state: new={state_stats.get('new', 0)} updated={state_stats.get('updated', 0)} "
                  f"unchanged={state_stats.get('unchanged', 0)} stale={state_stats.get('stale', 0)}")
        print("domains=" + ", ".join(f"{k}:{v}" for k, v in Counter(e["domain"] for e in entries).most_common()))
        print("severity=" + ", ".join(f"{k}:{v}" for k, v in Counter(e["severity"] for e in entries).most_common()))
        if conflicts:
            print(f"conflicts={len(conflicts)}（同症状不同解法，需人工裁决）")
        print(f"output={outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
