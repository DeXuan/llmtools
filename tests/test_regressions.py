"""Regressions for defects found by the review pass, plus the gaps it flagged.

Each test names the failure it prevents. They are grouped here rather than spread
across the module tests so the "this used to break" intent stays readable.
"""
from __future__ import annotations

import json

import pytest

from llmtools.probes import ACTIONS, demo_results, probe_model
from llmtools.report import write_html
from llmtools.routerdb import ComboStore
from llmtools.state import State
from llmtools.util import percentile
from sd.extract import read_text_any, split_blocks
from sd.quality import find_conflicts


# ------------------------------------------------------------- routerdb safety
def test_put_without_a_combos_table_is_reported_not_raised(tmp_path):
    """A 9router db on a machine where no combo was ever created has no `combos`
    table. That used to escape as an OperationalError traceback."""
    import sqlite3
    path = tmp_path / "bare.sqlite"
    con = sqlite3.connect(path)
    con.execute("create table apiKeys(id text)")
    con.commit()
    con.close()

    info = ComboStore(path).put("v2", ["ok/a"])
    assert info["action"].startswith("skipped")
    assert "combos table" in info["action"]


def test_dry_run_against_a_missing_db_says_not_found(tmp_path):
    """Ordering bug: dry_run was answered before availability was checked, so a
    rehearsal against a nonexistent database claimed success."""
    info = ComboStore(tmp_path / "absent.sqlite").put("v2", ["ok/a"], dry_run=True)
    assert info["action"].startswith("skipped")
    assert "not found" in info["action"]


def test_dry_run_against_an_existing_combo_reports_skip(tmp_path):
    import sqlite3
    path = tmp_path / "data.sqlite"
    con = sqlite3.connect(path)
    con.execute("""create table combos(id text primary key, name text unique, kind text,
                   models text, createdAt text, updatedAt text)""")
    con.execute("insert into combos values('1','v1',null,'[\"a\"]','t','t')")
    con.commit()
    con.close()

    store = ComboStore(path)
    info = store.put("v1", ["ok/b"], dry_run=True)
    assert info["action"] == "dry-run"
    assert "skip" in info["plan"]
    assert info["existing"] == ["a"]

    info = store.put("v1", ["ok/b"], dry_run=True, overwrite=True)
    assert info["plan"].startswith("update")
    # A rehearsal must still not write.
    assert store.get("v1") == ["a"]


# ---------------------------------------------------------------- state: M1
def test_near_duplicate_merge_keeps_the_surviving_row_active(state):
    """The merged row keeps the OLD hash. Forgetting to mark it as "seen this
    run" made the next sweep mark it stale — the entry vanished from the library
    on the run after the merge."""
    state.upsert_entries([{"hash": "h1", "title": "代理劫持导致 localhost 误判",
                           "domain": "代理/网络", "severity": "mid", "symptom": "s",
                           "cause": "c", "fix": "f", "criterion": "", "forbid": "",
                           "quality": 10, "source": "a.md", "refined": 1}])
    stats = state.upsert_entries([{"hash": "h2", "title": "代理劫持导致 localhost 的误判",
                                   "domain": "代理/网络", "severity": "mid", "symptom": "s",
                                   "cause": "c", "fix": "f", "criterion": "", "forbid": "",
                                   "quality": 10, "source": "a.md", "refined": 1}])
    assert stats["updated"] == 1
    assert stats["stale"] == 0
    assert state.entry_stats()["active"] == 1


# ------------------------------------------------------------------ conflicts
def test_conflict_is_found_when_the_wording_differs():
    """Bucketing on the first 24 chars of the symptom meant two phrasings of the
    same problem were never compared. Recall on real data was ~0."""
    entries = [
        {"id": "P001", "domain": "代理/网络",
         "symptom": "访问 localhost 返回 502 且一直失败",
         "fix": "改 hosts 文件指向 127.0.0.1"},
        {"id": "P002", "domain": "代理/网络",
         "symptom": "访问本机 localhost 时返回 502 一直失败",
         "fix": "加 --noproxy 绕过系统代理"},
    ]
    conflicts = find_conflicts(entries)
    assert len(conflicts) == 1
    assert {conflicts[0]["a"], conflicts[0]["b"]} == {"P001", "P002"}


def test_unrelated_symptoms_do_not_become_conflicts():
    entries = [
        {"id": "P001", "domain": "代理/网络", "symptom": "端口没有监听但进程还在运行",
         "fix": "netstat 查 LISTENING"},
        {"id": "P002", "domain": "自动化/备份", "symptom": "定时任务成功但产物没更新",
         "fix": "查文件 mtime 与大小"},
    ]
    assert find_conflicts(entries) == []


# -------------------------------------------------------------------- blocks
def test_a_long_block_without_punctuation_is_kept_not_dropped():
    """A pasted log or a one-line config has no sentence boundary. The old
    splitter produced one over-limit block which `extract_entry` then rejected,
    so the content disappeared with no diagnostic."""
    block = "ERR" * 400  # 1200 chars, zero punctuation
    chunks = [b for _, b in split_blocks(block)]
    assert chunks, "the block must survive as at least one chunk"
    assert all(len(c) <= 760 for c in chunks)
    assert sum(len(c) for c in chunks) >= 1000


def test_display_source_never_leaks_the_home_directory(tmp_path, monkeypatch):
    """`source` lands in pitfalls.json/csv and in the generated SKILL.md. Absolute
    paths there publish the author's username and drive layout."""
    from sd.extract import display_source

    root = tmp_path / "ws"
    inside = root / ".workbuddy" / "memory" / "2026-03-01.md"
    inside.parent.mkdir(parents=True)
    inside.write_text("x", encoding="utf-8")
    assert display_source(inside, root) == ".workbuddy/memory/2026-03-01.md"

    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    global_mem = home / ".workbuddy" / "MEMORY.md"
    global_mem.parent.mkdir(parents=True)
    global_mem.write_text("x", encoding="utf-8")
    assert display_source(global_mem, tmp_path / "somewhere-else") == "~/.workbuddy/MEMORY.md"

    # Anything outside both trees degrades to a bare name rather than a full path.
    stray = tmp_path / "loose.md"
    stray.write_text("x", encoding="utf-8")
    label = display_source(stray, tmp_path / "ws")
    assert ":" not in label and "\\" not in label


# ------------------------------------------------------------------ encodings
def test_read_text_any_handles_gbk_and_utf8(tmp_path):
    gbk = tmp_path / "gbk.md"
    gbk.write_bytes("系统代理劫持导致 502 误判".encode("gbk"))
    text, enc = read_text_any(gbk)
    assert "系统代理劫持" in text
    assert enc == "gb18030"

    utf8 = tmp_path / "utf8.md"
    utf8.write_bytes("\ufeff系统代理劫持".encode("utf-8"))
    text, enc = read_text_any(utf8)
    assert text.startswith("系统代理劫持")
    assert enc == "utf-8-sig"


# -------------------------------------------------------------------- probes
def test_basic_mode_never_labels_a_healthy_model_as_other(gateway):
    row = probe_model(gateway, "ok/alpha", timeout=5, mode="basic")
    assert row["status"] == "usable"
    assert row["error_kind"] == ""
    assert row["agent_ready"] is False


def test_every_failure_kind_has_an_action():
    """The report and the console both print ACTIONS[kind]; a kind without an
    entry silently degrades to "看原始错误体"."""
    kinds = {r["error_kind"] for r in demo_results() if r["error_kind"]}
    missing = kinds - set(ACTIONS)
    assert not missing, f"failure kinds with no advice: {missing}"


# -------------------------------------------------------------------- report
def test_report_p95_matches_the_shared_percentile(tmp_path):
    """The KPI used a different index formula from the stress panel, so the same
    numbers produced two different "P95"s in one document."""
    rows = [
        {"model": f"ok/m{i}", "provider": "ok", "status": "usable", "agent_ready": True,
         "latency_ms": ms, "tok_s": 1, "score": 50, "pass_rate": 1.0, "stability": "stable",
         "error_kind": "", "basic": {}, "agent": {}}
        for i, ms in enumerate([100, 200, 300, 400, 500, 600, 700, 800, 900, 1000])
    ]
    write_html(rows, tmp_path, {"generated": "t", "base": "b", "mode": "both",
                                "timeout": 1, "note": "x"})
    html = (tmp_path / "model-report.html").read_text(encoding="utf-8")
    assert f"{round(percentile([100, 200, 300, 400, 500, 600, 700, 800, 900, 1000], 95))} ms" in html


def test_percentile_uses_nearest_rank():
    values = list(range(1, 101))
    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 95
    assert percentile(values, 100) == 100
    assert percentile([], 95) == 0
