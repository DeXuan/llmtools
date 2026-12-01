"""End-to-end CLI tests: exit codes, artefacts, and the two commands that are
easy to break silently (history and incremental)."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def checkup():
    return _load("model_checkup_cli", ROOT / "model-checkup" / "model_checkup.py")


@pytest.fixture(scope="module")
def distiller():
    return _load("distill_cli", ROOT / "skill-distiller" / "distill.py")


@pytest.fixture()
def env(tmp_path, monkeypatch, combo_db):
    monkeypatch.setenv("LLMTOOLS_STATE", str(tmp_path / "state.db"))
    monkeypatch.setenv("LLMTOOLS_ROUTER_DB", str(combo_db))
    monkeypatch.delenv("LLMTOOLS_API_KEY", raising=False)
    monkeypatch.delenv("MODEL_CHECKUP_API_KEY", raising=False)
    return tmp_path


# ------------------------------------------------------------------ checkup
def test_checkup_end_to_end(checkup, fake_gateway, env, capsys):
    out = env / "out"
    rc = checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                       "--models", "ok/alpha,noagent/delta,ratelimit/zeta",
                       "--out", str(out), "--no-state", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total"] == 3
    assert payload["usable"] == 2
    assert payload["agent_ready"] == 1
    assert (out / "model-report.html").exists()
    assert (out / "config-snippets" / "litellm-config.yaml").exists()


def test_checkup_exit_3_when_nothing_survives(checkup, fake_gateway, env):
    rc = checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                       "--models", "ratelimit/zeta", "--out", str(env / "o2"), "--no-state"])
    assert rc == 3


def test_checkup_exit_2_without_key(checkup, fake_gateway, env, monkeypatch):
    import llmtools.config as cfg
    monkeypatch.setattr(cfg, "key_from_router_db", lambda *a, **k: "")
    rc = checkup.main(["--base-url", fake_gateway.base, "--models", "ok/alpha",
                       "--out", str(env / "o3"), "--no-state"])
    assert rc == 2


def test_checkup_writes_run_history(checkup, fake_gateway, env, capsys):
    common = ["--base-url", fake_gateway.base, "--api-key", "k",
              "--models", "ok/alpha", "--out", str(env / "o4")]
    assert checkup.main(common) == 0
    capsys.readouterr()
    assert checkup.main(["--history", "5"]) == 0
    text = capsys.readouterr().out
    assert "可用率" in text
    assert "100%" in text


def test_checkup_rebuild_creates_combo(checkup, fake_gateway, env, combo_db):
    out = env / "o5"
    rc = checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                       "--models", "ok/alpha,noagent/delta", "--out", str(out),
                       "--rebuild-combo", "test-combo", "--allow-no-agent"])
    assert rc == 0
    con = sqlite3.connect(combo_db)
    try:
        rows = dict(con.execute("select name, models from combos").fetchall())
    finally:
        con.close()
    assert json.loads(rows["test-combo"]) == ["ok/alpha", "noagent/delta"]


def test_checkup_rebuild_respects_latency_cap(checkup, fake_gateway, env, combo_db):
    rc = checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                       "--models", "ok/alpha,noagent/delta", "--out", str(env / "o6"),
                       "--rebuild-combo", "fast-only", "--rebuild-max-latency", "1000"])
    assert rc == 0
    con = sqlite3.connect(combo_db)
    try:
        models = json.loads(con.execute(
            "select models from combos where name='fast-only'").fetchone()[0])
    finally:
        con.close()
    assert models == ["ok/alpha"]


def test_checkup_render_only_reuses_models_json(checkup, fake_gateway, env):
    out = env / "o7"
    assert checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                         "--models", "ok/alpha", "--out", str(out), "--no-state"]) == 0
    assert checkup.main(["--render-only", "--out", str(out), "--no-state"]) == 0
    assert (out / "model-report.html").exists()


def test_checkup_rejects_missing_combo(checkup, fake_gateway, env):
    rc = checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                       "--combo", "does-not-exist", "--out", str(env / "o8"), "--no-state"])
    assert rc == 2


def test_checkup_demo_mode_needs_no_network(checkup, env):
    assert checkup.main(["--demo", "--out", str(env / "demo"), "--no-state"]) == 0
    data = json.loads((env / "demo" / "models.json").read_text(encoding="utf-8"))
    assert data["meta"]["note"] == "DEMO DATA"


def test_checkup_demo_refuses_to_write_the_live_combo(checkup, env, combo_db):
    """Demo rows are fabricated. Writing them into the real router db would take
    working models out of rotation on the strength of numbers nobody measured."""
    rc = checkup.main(["--demo", "--out", str(env / "demo2"), "--no-state",
                       "--rebuild-combo", "ghost-combo"])
    assert rc == 2

    con = sqlite3.connect(combo_db)
    try:
        names = {r[0] for r in con.execute("select name from combos")}
    finally:
        con.close()
    assert "ghost-combo" not in names


def test_checkup_demo_dry_run_reports_the_plan(checkup, env, combo_db):
    out = env / "demo3"
    rc = checkup.main(["--demo", "--out", str(out), "--no-state",
                       "--rebuild-combo", "preview", "--dry-run"])
    assert rc == 0
    meta = json.loads((out / "models.json").read_text(encoding="utf-8"))["meta"]
    assert meta["rebuild"]["action"] == "dry-run"
    assert meta["rebuild"]["plan"].startswith("create")

    con = sqlite3.connect(combo_db)
    try:
        assert con.execute("select count(*) from combos where name='preview'").fetchone()[0] == 0
    finally:
        con.close()


def test_checkup_render_only_rejects_a_corrupt_models_json(checkup, env, capsys):
    out = env / "bad"
    out.mkdir()
    (out / "models.json").write_text('{"meta": {}}', encoding="utf-8")
    assert checkup.main(["--render-only", "--out", str(out), "--no-state"]) == 2

    (out / "models.json").write_text("not json at all", encoding="utf-8")
    assert checkup.main(["--render-only", "--out", str(out), "--no-state"]) == 2
    assert "ERROR" in capsys.readouterr().err


def test_checkup_out_pointing_at_a_file_is_exit_2(checkup, fake_gateway, env):
    blocker = env / "iam-a-file"
    blocker.write_text("x", encoding="utf-8")
    rc = checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                       "--models", "ok/alpha", "--out", str(blocker), "--no-state"])
    assert rc == 2


def test_checkup_json_mode_still_reports_the_failure(checkup, fake_gateway, env, monkeypatch, capsys):
    """A script parsing stdout must not get an empty string when the run dies."""
    import llmtools.config as cfg
    monkeypatch.setattr(cfg, "key_from_router_db", lambda *a, **k: "")
    rc = checkup.main(["--base-url", fake_gateway.base, "--models", "ok/alpha",
                       "--out", str(env / "noKey"), "--no-state", "--json"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["exit"] == 2
    assert "API key" in payload["error"]


def test_checkup_all_does_not_shrink_to_one_model_per_provider(checkup, gateway, tmp_path):
    gw_models = [
        {"id": "p/a", "owned_by": "p"},
        {"id": "p/b", "owned_by": "p"},
        {"id": "q/c", "owned_by": "q"},
    ]
    gateway.models = lambda timeout=20: gw_models

    args = checkup.build_parser().parse_args(["--all", "--out", str(tmp_path / "o")])
    assert checkup._pick_models(gateway, args, None) == ["p/a", "p/b", "q/c"]

    # The default scan is deliberately one-per-provider so it stays broad.
    args = checkup.build_parser().parse_args(["--limit", "5", "--out", str(tmp_path / "o")])
    assert checkup._pick_models(gateway, args, None) == ["p/a", "q/c"]


def test_checkup_basic_mode_does_not_invent_an_error_kind(checkup, fake_gateway, env):
    out = env / "basic"
    rc = checkup.main(["--base-url", fake_gateway.base, "--api-key", "k",
                       "--models", "ok/alpha", "--mode", "basic",
                       "--out", str(out), "--no-state", "--json"])
    assert rc == 0
    row = json.loads((out / "models.json").read_text(encoding="utf-8"))["results"][0]
    assert row["status"] == "usable"
    assert row["error_kind"] == ""
    assert row["agent_ready"] is False


# ---------------------------------------------------------------- distiller
MEMORY = """# 2026-03-01

## localhost 502 是代理劫持造成的假故障

访问本地服务返回 502，报错 upstream connect failed，一度误以为服务挂了。根因是系统代理 HTTP_PROXY 劫持了本地回环请求，代理层自己伪造了 502。正解是 curl 加 --noproxy '*' 再试，拿到真正的 ECONNREFUSED 才说明服务没起。判据：绕过代理后仍然拒绝连接，才算服务未启动。不要用普通 curl 判断 localhost 是否存活。

## 定时任务假绿：返回 OK 但落盘没更新

计划任务返回 OK，但产物时间戳没有变化，数据实际没更新，属于静默失败。根因是脚本在写入前就退出。正解是查产物时间戳和文件大小。判据：文件 mtime 变化才算成功。不要只看退出码。
"""


@pytest.fixture()
def memory_root(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    target = root / ".workbuddy" / "memory"
    target.mkdir(parents=True)
    (target / "2026-03-01.md").write_text(MEMORY, encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    return root


def test_distiller_end_to_end(distiller, memory_root, env, capsys):
    out = env / "d1"
    rc = distiller.main(["--root", str(memory_root), "--out", str(out), "--no-state", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["entries"] == 2
    assert payload["files"] == 1
    assert (out / "knowledge" / "pitfalls.json").exists()
    assert (out / "knowledge" / "pitfalls.csv").exists()
    assert (out / "skill" / "SKILL.md").exists()
    assert (out / "review.html").exists()
    skill = (out / "skill" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---")
    assert "references/" in skill


def test_distiller_exit_3_on_empty_input(distiller, tmp_path, env, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    # Isolate from the real ~/.workbuddy/MEMORY.md, which always exists on a dev box.
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    assert distiller.main(["--root", str(empty), "--out", str(env / "d2"), "--no-state"]) == 3


def test_distiller_min_quality_filters(distiller, memory_root, env):
    rc = distiller.main(["--root", str(memory_root), "--out", str(env / "d3"),
                         "--no-state", "--min-quality", "999"])
    assert rc == 3


def test_distiller_writes_state_and_searches(distiller, memory_root, env, capsys):
    out = env / "d4"
    assert distiller.main(["--root", str(memory_root), "--out", str(out)]) == 0
    capsys.readouterr()
    assert distiller.main(["--search", "代理"]) == 0
    text = capsys.readouterr().out
    assert "命中" in text
    assert "代理" in text


def test_distiller_incremental_reuses_unchanged(distiller, memory_root, env, capsys):
    out = env / "d5"
    assert distiller.main(["--root", str(memory_root), "--out", str(out)]) == 0
    capsys.readouterr()
    # Without --refine, incremental still has to keep the same library.
    assert distiller.main(["--root", str(memory_root), "--out", str(out), "--incremental"]) == 0
    text = capsys.readouterr().out
    assert "stale=0" in text


def test_distiller_incremental_does_not_downgrade_refined_entries(
        distiller, memory_root, env, monkeypatch, capsys):
    """`--incremental` without `--refine` must not rewrite refined entries back to
    the raw heading — that silently destroys the previous run's work."""
    out = env / "d5b"
    assert distiller.main(["--root", str(memory_root), "--out", str(out)]) == 0
    capsys.readouterr()

    from llmtools.state import State
    from llmtools.config import Settings
    state = State(Settings.load({}).state_db)
    rows = state.all_entries()
    assert rows
    refined = dict(rows[0])
    refined.update({"title": "模型改写后的标题", "refined": 1, "hash": rows[0]["hash"]})
    state.upsert_entries([refined])

    assert distiller.main(["--root", str(memory_root), "--out", str(out), "--incremental"]) == 0
    titles = [r["title"] for r in State(Settings.load({}).state_db).all_entries()]
    assert "模型改写后的标题" in titles


def test_distiller_refine_without_key_exits_2(distiller, memory_root, env, monkeypatch):
    import llmtools.config as cfg
    monkeypatch.setattr(cfg, "key_from_router_db", lambda *a, **k: "")
    rc = distiller.main(["--root", str(memory_root), "--out", str(env / "d6"),
                         "--no-state", "--refine"])
    assert rc == 2


def test_distiller_refine_success_path(distiller, memory_root, fake_gateway, env, capsys):
    """End-to-end --refine, with a rewriter that behaves. This is the path that
    actually produces a usable playbook, and until now only the failure branches
    were covered."""
    out = env / "d7"
    rc = distiller.main(["--root", str(memory_root), "--out", str(out), "--no-state", "--json",
                         "--refine", "--refine-model", "refine/worker",
                         "--refine-base", fake_gateway.base, "--gateway-key", "k",
                         "--refine-workers", "2"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["entries"] == 2
    assert payload["refined"] == 2
    assert payload["unrefined"] == 0

    rows = json.loads((out / "knowledge" / "pitfalls.json").read_text(encoding="utf-8"))
    assert all(row["refined"] for row in rows)
    # The rewrite's fields must land in the artefacts, not just in the summary.
    # SKILL.md is an index only (progressive disclosure); entities live in
    # references/<domain>.md.
    refs = "".join(p.read_text(encoding="utf-8") for p in (out / "skill" / "references").glob("*.md"))
    assert "现象：" in refs and "根因：" in refs
    assert payload["post_refine_merged"] == 0


def test_distiller_merges_entries_the_rewriter_collapsed(distiller, memory_root, fake_gateway, env, capsys):
    """Two different memories, one rewritten conclusion. The pre-refine dedupe
    compares raw blocks and cannot see this, so the library used to ship the same
    lesson twice."""
    rc = distiller.main(["--root", str(memory_root), "--out", str(env / "d9"), "--no-state", "--json",
                         "--refine", "--refine-model", "refinesame/worker",
                         "--refine-base", fake_gateway.base, "--gateway-key", "k",
                         "--refine-workers", "1"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["entries"] == 1
    assert payload["post_refine_merged"] == 1


def test_distiller_reads_a_gbk_memory_file(distiller, tmp_path, env, monkeypatch, capsys):
    """A note saved by cmd.exe-era tooling is GBK. Reading it as UTF-8 with
    errors="ignore" deletes every Chinese character and reports nothing."""
    root = tmp_path / "gbkws"
    target = root / ".workbuddy" / "memory"
    target.mkdir(parents=True)
    (target / "2026-04-02.md").write_bytes(MEMORY.encode("gbk"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home2"))

    rc = distiller.main(["--root", str(root), "--out", str(env / "d8"), "--no-state", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["entries"] == 2
    assert payload["encodings"].get("gb18030") == 1
    assert payload["unreadable"] == []
