#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""model-checkup — probe an OpenAI-compatible gateway the way an agent uses it.

Why this exists
---------------
Short "reply OK" tests lie. A model can answer a one-liner and still fail when a
long system prompt + tool schema + multi-step instruction arrive. This tool probes
both, classifies failures, ranks survivors, rebuilds the routing combo from the
survivors, and stress-tests the result.

Exit codes
----------
0  ok
2  environment/config problem (no key, unreadable combo, gateway unreachable,
   --out pointing at a file, --demo asked to write the live db)
3  no usable model (or fewer than --min-usable)
4  failed to render/write output
5  the rebuilt combo does not route after the write (report is still produced)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmtools import __version__  # noqa: E402
from llmtools.config import Settings  # noqa: E402
from llmtools.gateway import Gateway  # noqa: E402
from llmtools.probes import (  # noqa: E402
    ACTIONS, demo_results, probe_model, provider_of, stress_combo, verify_combo,
)
from llmtools.report import write_configs, write_html  # noqa: E402
from llmtools.routerdb import ComboStore  # noqa: E402
from llmtools.state import SchemaBroken, SchemaTooNew, State  # noqa: E402
from llmtools.util import now  # noqa: E402

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "output"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="model-checkup",
        description="Probe an OpenAI-compatible gateway with basic + agent-style tests.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  model_checkup.py --limit 12
  model_checkup.py --combo local-free --all --workers 8 --timeout 40
  model_checkup.py --repeat 3 --all
  model_checkup.py --render-only --rebuild-combo local-free-v2 --overwrite-combo
  model_checkup.py --history 10
""",
    )
    ap.add_argument("--version", action="version", version=f"llmtools {__version__}")
    g = ap.add_argument_group("target")
    g.add_argument("--base-url", default="")
    g.add_argument("--api-key", default="", help="default: env LLMTOOLS_API_KEY / MODEL_CHECKUP_API_KEY / 9router db")
    g.add_argument("--models", default="", help="comma-separated model ids")
    g.add_argument("--combo", default="", help="load candidates from an existing 9router combo")
    g.add_argument("--provider", default="", help="only ids with this prefix")
    g.add_argument("--limit", type=int, default=12)
    g.add_argument("--all", action="store_true")
    g.add_argument("--include-combos", action="store_true")

    g = ap.add_argument_group("probe")
    g.add_argument("--mode", choices=["basic", "agent", "both"], default="both")
    g.add_argument("--workers", type=int, default=0, help="default from config (3)")
    g.add_argument("--timeout", type=int, default=0, help="default from config (45)")
    g.add_argument("--repeat", type=int, default=1,
                   help="probe each model N times to measure stability (catches flaky models)")
    g.add_argument("--retries", type=int, default=1,
                   help="transport-level retries (never retries HTTP status codes)")

    g = ap.add_argument_group("output")
    g.add_argument("--out", default=str(DEFAULT_OUT))
    g.add_argument("--demo", action="store_true")
    g.add_argument("--render-only", action="store_true", help="re-render from existing output/models.json")
    g.add_argument("--json", action="store_true", help="machine-readable summary on stdout")
    g.add_argument("--no-state", action="store_true", help="do not write run history to the state db")
    g.add_argument("--min-usable", type=int, default=1, help="exit 3 when fewer models survive")
    g.add_argument("--history", type=int, default=0, metavar="N",
                   help="print the last N runs and exit (no probing)")

    g = ap.add_argument_group("combo rebuild")
    g.add_argument("--rebuild-combo", default="", metavar="NAME",
                   help="write the surviving models into an 9router combo (default: never overwrite)")
    g.add_argument("--rebuild-order", choices=["score", "latency"], default="score")
    g.add_argument("--allow-no-agent", action="store_true", help="include models that failed the tool-call test")
    g.add_argument("--overwrite-combo", action="store_true")
    g.add_argument("--rebuild-max-latency", type=int, default=0, metavar="MS",
                   help="skip models slower than this when rebuilding (0 = no limit)")
    g.add_argument("--dry-run", action="store_true", help="show what would be written, change nothing")
    g.add_argument("--no-verify", action="store_true", help="skip the post-rebuild routing check")

    g = ap.add_argument_group("stress")
    g.add_argument("--stress-combo", default="", metavar="NAME")
    g.add_argument("--stress-rounds", type=int, default=12)
    g.add_argument("--stress-workers", type=int, default=4)

    g = ap.add_argument_group("history")
    g.add_argument("--quarantine", type=int, default=0, metavar="N",
                   help="flag models that failed N runs in a row (0 = off)")
    g.add_argument("--history-window", type=int, default=12, help="how many runs to plot")
    return ap


def _print_history(state: State, limit: int) -> None:
    rows = state.recent_runs("checkup", limit=limit)
    if not rows:
        print("还没有体检历史（state db: %s）" % state.path)
        return
    print(f"{'时间':<20} {'模型':>5} {'可用':>5} {'可用率':>7} {'Agent':>6} {'平均延迟':>9}  备注")
    for r in rows:
        print(f"{r['started_at']:<20} {r['total']:>5} {r['usable']:>5} "
              f"{str(r['usable_rate']) + '%':>7} {r['agent']:>6} {str(r['avg_ms']) + 'ms':>9}  {r['note']}")


def _pick_models(gw: Gateway, args, store: ComboStore) -> list[str]:
    if args.models:
        return [m.strip() for m in args.models.split(",") if m.strip()]
    if args.combo:
        models = store.get(args.combo)
        if not models:
            raise RuntimeError(f"combo '{args.combo}' not found or empty in {store.path}")
        return models if args.all else models[: args.limit]
    all_models = gw.models(timeout=min(20, args.timeout))
    picked, seen = [], set()
    for m in all_models:
        mid = m.get("id", "")
        if not mid:
            continue
        if not args.include_combos and (m.get("owned_by") == "combo" or "/" not in mid):
            continue
        if args.provider and not mid.startswith(args.provider):
            continue
        # One model per provider keeps a default scan broad instead of spending
        # every slot on one vendor. --all means "everything", so the dedupe must
        # not silently shrink it to one id per provider.
        prov = provider_of(mid)
        if not args.all and prov in seen:
            continue
        seen.add(prov)
        picked.append(mid)
        if not args.all and len(picked) >= args.limit:
            break
    return picked


def _fail(args, code: int, message: str) -> int:
    """Report a fatal problem on both channels and hand back the exit code.

    ``--json`` callers are usually scripts; printing only to stderr leaves them
    with an empty stdout and no way to tell "timed out" from "no key".
    """
    print(f"ERROR: {message}", file=sys.stderr)
    if getattr(args, "json", False):
        print(json.dumps({"ok": False, "exit": code, "error": message},
                         ensure_ascii=False, indent=2))
    return code


def _safe_probe(gw, model, timeout, mode, repeat):
    try:
        return probe_model(gw, model, timeout, mode, repeat)
    except Exception as exc:  # a probe must never kill the whole run
        return {"model": model, "provider": provider_of(model), "tested_at": now(),
                "repeat": repeat, "pass_count": 0, "pass_rate": 0.0, "stability": "down",
                "basic": {"ok": False}, "agent": {"ok": False}, "status": "failed",
                "agent_ready": False, "latency_ms": 0, "tok_s": 0, "score": 0,
                "error_kind": "脚本异常", "error_body": f"{type(exc).__name__}: {exc}",
                "agent_kind": ""}


def _load_saved(outdir: Path, args):
    """Read back a previous models.json for --render-only.

    A truncated or hand-edited file used to crash with an AttributeError deep in
    the renderer, which looked like a bug in the report rather than in the input.
    """
    src = outdir / "models.json"
    if not src.exists():
        return None, _fail(args, 2, f"{src} not found; run a real probe first")
    try:
        saved = json.loads(src.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, _fail(args, 2, f"{src} is not valid JSON: {exc}")
    if not isinstance(saved, dict) or not isinstance(saved.get("results"), list):
        return None, _fail(args, 2, f"{src} has no 'results' list; it is not a checkup artifact")
    results = [r for r in saved["results"] if isinstance(r, dict) and r.get("model")]
    if not results:
        return None, _fail(args, 2, f"{src} contains 0 usable rows")
    old = saved.get("meta") if isinstance(saved.get("meta"), dict) else {}
    return (results, old), 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    settings = Settings.load({
        "base_url": args.base_url,
        "api_key": args.api_key,
        "timeout": args.timeout or None,
        "workers": args.workers or None,
    })
    args.base_url = settings.base_url
    args.timeout = settings.timeout
    args.workers = settings.workers

    store = ComboStore(settings.router_db)
    try:
        state = None if args.no_state else State(settings.state_db)
    except (SchemaTooNew, SchemaBroken) as exc:
        return _fail(args, 2, str(exc))

    if args.history:
        if state is None:
            return _fail(args, 2, "--history needs the state db (remove --no-state)")
        _print_history(state, args.history)
        return 0

    outdir = Path(args.out)
    if outdir.exists() and not outdir.is_dir():
        return _fail(args, 2, f"--out points at a file, not a directory: {outdir}")
    try:
        outdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _fail(args, 2, f"cannot create output directory {outdir}: {exc}")

    gw = None
    try:
        gw = Gateway(args.base_url, settings.api_key, timeout=args.timeout, retries=args.retries)
        return _run(args, settings, store, state, outdir, gw)
    finally:
        if gw is not None:
            gw.close()


def _collect(args, settings, store, state, gw):
    """Get the rows to report on: re-read, fabricate, or actually probe.

    Returns (results, note, run_id, carry). ``carry`` holds meta keys the renderer
    must not lose — a re-render still describes the rebuild that really happened.
    """
    quiet = args.json
    note = "REAL PROBE"
    carry: dict = {}
    run_id = None

    if args.render_only:
        loaded, code = _load_saved(Path(args.out), args)
        if loaded is None:
            return None, None, None, None, code
        results, old = loaded
        note = old.get("note", "REAL PROBE") or "REAL PROBE"
        # Re-render what was actually measured, not today's defaults. Otherwise a
        # basic-mode report comes back claiming "模式 both" and a different gateway.
        if old.get("base"):
            args.base_url = str(old["base"])
        if old.get("mode"):
            args.mode = str(old["mode"])
        if old.get("timeout"):
            args.timeout = int(old["timeout"])
        carry = {k: old[k] for k in ("rebuild", "stress") if k in old}
        return results, note, run_id, carry, 0

    if args.demo:
        return demo_results(), "DEMO DATA", None, carry, 0

    if not settings.api_key:
        return None, None, None, None, _fail(
            args, 2, "no API key. Set LLMTOOLS_API_KEY / MODEL_CHECKUP_API_KEY or pass --api-key.")
    try:
        models = _pick_models(gw, args, store)
    except Exception as exc:
        return None, None, None, None, _fail(args, 2, f"{exc}")
    if not models:
        return None, None, None, None, _fail(args, 2, "no candidate models selected.")

    if not quiet:
        print(f"probing={len(models)} workers={args.workers} timeout={args.timeout}s "
              f"repeat={args.repeat}")
    run_id = state.start_run("checkup", note=note) if state else None
    results = []
    with cf.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(_safe_probe, gw, m, args.timeout, args.mode, args.repeat): m
                for m in models}
        for fut in cf.as_completed(futs):
            r = fut.result()
            results.append(r)
            if not quiet:
                extra = f" pass={round(float(r.get('pass_rate') or 0) * 100)}%" if args.repeat > 1 else ""
                print(f"  {r['model']}: {r['status']} {r['latency_ms']}ms "
                      f"score={r['score']}{extra} {r['error_kind']}")
    results.sort(key=lambda r: (-float(r.get("score") or 0), r.get("latency_ms") or 0))
    if state:
        state.record_probes(run_id, results)
    return results, note, run_id, carry, 0


def _rebuild(args, store, state, gw, results):
    """Write the surviving models back into a combo. Returns the info dict."""
    quiet = args.json
    picked = [r for r in results
              if r.get("status") == "usable" and (r.get("agent_ready") or args.allow_no_agent)]
    if args.rebuild_max_latency:
        picked = [r for r in picked if (r.get("latency_ms") or 0) <= args.rebuild_max_latency]
    key_fn = ((lambda r: (r.get("latency_ms") or 10 ** 9, -float(r.get("score") or 0)))
              if args.rebuild_order == "latency"
              else (lambda r: (-float(r.get("score") or 0), r.get("latency_ms") or 10 ** 9)))
    picked.sort(key=key_fn)

    info = store.put(args.rebuild_combo, [r["model"] for r in picked],
                     overwrite=args.overwrite_combo, dry_run=args.dry_run)
    info["max_latency"] = args.rebuild_max_latency
    if not quiet:
        print(f"rebuild[{args.rebuild_combo}]: {info['action']} count={info['count']}"
              + (f" plan={info['plan']}" if info.get("plan") else ""))
        if info.get("backup"):
            print(f"  backup={info['backup']}")
        if info.get("existing"):
            print(f"  existing kept ({len(info['existing'])} models)")

    if info["action"] in ("created", "updated") and not args.no_verify:
        info["verify"] = verify_combo(gw, args.rebuild_combo, timeout=max(45, args.timeout))
        v = info["verify"]
        if not quiet:
            print(f"  route-check: {'OK' if v['ok'] else 'FAIL'} {v['ms']:.0f}ms {v['kind']}")
        if not v["ok"]:
            print("ERROR: rebuilt combo does not route. Keeping the report for analysis.",
                  file=sys.stderr)
    if info["action"] in ("created", "updated") and state:
        state.record_combo(args.rebuild_combo, info["action"], info["models"])
    return info


def _stress(args, settings, gw):
    """Concurrent stress run. Returns (stats | None, exit_code)."""
    if not settings.api_key:
        return None, _fail(args, 2, "--stress-combo needs an API key.")
    if not args.json:
        print(f"stress[{args.stress_combo}] rounds={args.stress_rounds} workers={args.stress_workers}")
    st = stress_combo(gw, args.stress_combo, args.stress_rounds, args.stress_workers,
                      max(45, args.timeout))
    if not args.json:
        print(f"  route={st['ok']}/{st['rounds']} ({st['ok_rate']}%) "
              f"tool={st['tool_ok']}/{st['rounds']} ({st['tool_rate']}%) "
              f"p50={round(st['p50'])}ms p95={round(st['p95'])}ms max={round(st['max'])}ms")
        if st["fail_kinds"]:
            print(f"  fails={st['fail_kinds']}")
    return st, 0


def _run(args, settings, store: ComboStore, state, outdir: Path, gw: Gateway) -> int:
    quiet = args.json
    results, note, run_id, carry, code = _collect(args, settings, store, state, gw)
    if results is None:
        return code

    # ---------------------------------------------------------------- rebuild
    if args.rebuild_combo and args.demo and not args.dry_run:
        # demo data is fabricated; writing it into the live router db would take
        # real models out of rotation on the strength of numbers that never existed.
        return _fail(args, 2, "--demo rows must not be written into the live 9router db; "
                             "add --dry-run, or run a real probe with --rebuild-combo")

    rebuild_info = None
    if args.rebuild_combo:
        rebuild_info = _rebuild(args, store, state, gw, results)
    elif args.demo and not args.dry_run and not quiet:
        print("note: --demo data is sample-shaped; pass --rebuild-combo --dry-run to preview a rebuild")

    meta = {"generated": now(), "base": args.base_url, "mode": args.mode,
            "timeout": args.timeout, "note": note}
    for k, v in carry.items():
        meta.setdefault(k, v)
    if rebuild_info:
        meta["rebuild"] = rebuild_info

    if args.stress_combo:
        st, code = _stress(args, settings, gw)
        if code:
            return code
        meta["stress"] = st

    alerts = []
    if args.quarantine and state:
        dead = state.quarantined(threshold=args.quarantine)
        meta["quarantine"] = dead
        for item in dead[:10]:
            alerts.append((f"{item['model']} 连续 {item['streak']} 轮不可用",
                           "建议从组合移除；连续失败通常不是偶发限流"))

    # ----------------------------------------------------------------- output
    try:
        (outdir / "models.json").write_text(
            json.dumps({"meta": meta, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        exports = write_configs(results, outdir, args.base_url, meta)
        history = state.recent_runs("checkup", limit=args.history_window) if state else []
        meta["footer"] = (
            "配置片段已写入 config-snippets/。默认只跑只读探测；只有显式传 --rebuild-combo 才会写 9router "
            "数据库，写前自动备份为 data.sqlite.bak-<tag>-<时间戳>，且默认不覆盖同名组合。"
            "密钥只从环境或本地数据库读取，报告里不含真实 key。")
        write_html(results, outdir, meta, history=history, exports=exports, alerts=alerts)
    except Exception as exc:
        return _fail(args, 4, f"failed to write report: {type(exc).__name__}: {exc}")

    usable = [r for r in results if r.get("status") == "usable"]
    agent_ready = [r for r in usable if r.get("agent_ready")]
    if state:
        # render-only / demo still deserve a history row, otherwise the trend chart
        # silently skips them and looks like a gap.
        if run_id is None:
            run_id = state.start_run("checkup", note=note)
            state.record_probes(run_id, results)
        state.finish_run(run_id, {"usable": len(usable), "total": len(results),
                                  "agent": len(agent_ready), "note": note})

    exit_code = 0
    if rebuild_info and rebuild_info.get("verify") and not rebuild_info["verify"]["ok"]:
        exit_code = 5
    elif len(usable) < max(1, args.min_usable):
        exit_code = 3

    summary = {
        "ok": exit_code == 0,
        "exit": exit_code,
        "generated": meta["generated"],
        "base": args.base_url,
        "mode": args.mode,
        "total": len(results),
        "usable": len(usable),
        "agent_ready": len(agent_ready),
        "output": str(outdir),
        "report": str(outdir / "model-report.html"),
        "rebuild": None if not rebuild_info else {
            "combo": rebuild_info["combo"], "action": rebuild_info["action"],
            "count": rebuild_info["count"], "verify_ok": (rebuild_info.get("verify") or {}).get("ok"),
        },
        "stress": None if "stress" not in meta else {
            "ok_rate": meta["stress"]["ok_rate"], "tool_rate": meta["stress"]["tool_rate"],
            "p50": round(meta["stress"]["p50"]), "p95": round(meta["stress"]["p95"]),
        },
        "quarantine": meta.get("quarantine", []),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"usable={len(usable)}/{len(results)} agent_ready={len(agent_ready)}")
        failed = [(r.get("error_kind") or "未知") for r in results if r.get("status") != "usable"]
        if failed:
            counts = {}
            for k in failed:
                counts[k] = counts.get(k, 0) + 1
            top = "、".join(f"{k}×{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:4])
            print(f"failures: {top}")
            for kind, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:3]:
                print(f"  - {kind}: {ACTIONS.get(kind, '看原始错误体')}")
        print(f"output={outdir}")
        if exit_code == 3:
            print(f"exit 3: 可用模型少于 --min-usable={max(1, args.min_usable)}")
        elif exit_code == 5:
            print("exit 5: 重建后的组合路由自检失败，建议 --dry-run 复看或回滚备份")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())

