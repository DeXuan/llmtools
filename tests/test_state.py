"""State store: history, quarantine, change detection, search, skip cache."""
from __future__ import annotations

import pytest


def _entry(hash_, title, symptom="", fix="", domain="代理/网络", quality=10, refined=True):
    return {
        "hash": hash_, "title": title, "domain": domain, "severity": "mid",
        "symptom": symptom, "cause": "", "fix": fix, "criterion": "", "forbid": "",
        "quality": quality, "refined": refined, "source": "a.md", "text": title,
    }


def _probe(model, status="usable", agent=True, ms=100):
    return {"model": model, "status": status, "agent_ready": agent, "latency_ms": ms,
            "tok_s": 5.0, "score": 80.0, "pass_rate": 1.0, "error_kind": "",
            "tested_at": "2026-01-01 00:00:00"}


def test_run_history_aggregates(state):
    run = state.start_run("checkup", note="t")
    state.record_probes(run, [_probe("ok/a"), _probe("ok/b"), _probe("bad/c", status="failed", agent=False)])
    state.finish_run(run, {"x": 1})
    rows = state.recent_runs("checkup")
    assert len(rows) == 1
    assert rows[0]["total"] == 3
    assert rows[0]["usable"] == 2
    assert rows[0]["usable_rate"] == 67
    assert rows[0]["note"] == "t"


def test_history_is_ordered_oldest_first(state):
    for _ in range(3):
        run = state.start_run("checkup")
        state.record_probes(run, [_probe("ok/a")])
    rows = state.recent_runs("checkup", limit=3)
    assert [r["run_id"] for r in rows] == sorted(r["run_id"] for r in rows)


def test_history_respects_kind(state):
    run = state.start_run("distill")
    state.record_probes(run, [_probe("ok/a")])
    assert state.recent_runs("checkup") == []


def test_failure_streak_counts_consecutive_runs(state):
    for _ in range(3):
        run = state.start_run("checkup")
        state.record_probes(run, [_probe("bad/x", status="failed", agent=False)])
    assert state.failure_streak("bad/x") == 3


def test_failure_streak_resets_after_success(state):
    run = state.start_run("checkup")
    state.record_probes(run, [_probe("m/x", status="failed", agent=False)])
    run = state.start_run("checkup")
    state.record_probes(run, [_probe("m/x")])
    assert state.failure_streak("m/x") == 0


def test_quarantine_lists_models_over_threshold(state):
    for _ in range(3):
        run = state.start_run("checkup")
        state.record_probes(run, [_probe("dead/x", status="failed", agent=False), _probe("ok/a")])
    bad = state.quarantined(threshold=3)
    assert [b["model"] for b in bad] == ["dead/x"]
    assert bad[0]["streak"] == 3


def test_upsert_counts_new_then_unchanged(state):
    first = state.upsert_entries([_entry("h1", "代理劫持 502")])
    assert first["new"] == 1
    second = state.upsert_entries([_entry("h1", "代理劫持 502")])
    assert second["unchanged"] == 1
    assert second["new"] == 0


def test_upsert_marks_vanished_entries_stale(state):
    state.upsert_entries([_entry("h1", "A"), _entry("h2", "B")])
    stats = state.upsert_entries([_entry("h1", "A")])
    assert stats["stale"] == 1
    active = [e["hash"] for e in state.all_entries()]
    assert active == ["h1"]


def test_unrefined_entry_is_upgraded_later(state):
    """A first run may store an entry before it is refined; the refined version
    must replace it instead of being silently treated as "unchanged"."""
    state.upsert_entries([_entry("h1", "raw heading", refined=False)])
    assert "raw heading" in state.all_entries()[0]["title"]
    stats = state.upsert_entries([_entry("h1", "整理后的标题", refined=True)])
    assert stats["updated"] == 1
    assert state.all_entries()[0]["title"] == "整理后的标题"


def test_near_duplicate_title_updates_in_place(state):
    state.upsert_entries([_entry("h1", "代理劫持导致 localhost 误判")])
    stats = state.upsert_entries([_entry("h2", "代理劫持导致 localhost 的误判")])
    assert stats["updated"] == 1
    assert stats["new"] == 0
    assert state.entry_stats()["total"] == 1


def test_search_matches_chinese_substring(state):
    state.upsert_entries([
        _entry("h1", "代理劫持 502 误判", symptom="访问 localhost 返回 502"),
        _entry("h2", "定时任务假绿", symptom="返回 OK 但落盘没更新", domain="自动化/备份"),
    ])
    hits = state.search("代理")
    assert len(hits) == 1
    assert hits[0]["hash"] == "h1"


def test_search_ands_terms_but_falls_back_to_or(state):
    state.upsert_entries([
        _entry("h1", "代理劫持 502 误判", symptom="localhost 返回 502"),
        _entry("h2", "代理配置未生效", symptom="请求走了直连"),
    ])
    both = state.search("代理 502")
    assert len(both) == 1 and both[0]["hash"] == "h1"
    # No single entry contains both terms -> OR fallback still returns something.
    assert state.search("代理 定时任务") != []


def test_search_returns_empty_for_blank(state):
    assert state.search("   ") == []


def test_skip_cache_roundtrip(state):
    state.mark_skip(["h9", "h8"])
    assert state.skipped_hashes() == {"h9", "h8"}
    assert state.clear_skips() == 2
    assert state.skipped_hashes() == set()


def test_known_hashes(state):
    state.upsert_entries([_entry("h1", "x")])
    assert state.known_hashes() == {"h1"}


def test_entry_stats_separates_active_and_stale(state):
    state.upsert_entries([_entry("h1", "A"), _entry("h2", "B")])
    state.upsert_entries([_entry("h1", "A")])
    stats = state.entry_stats()
    assert stats["total"] == 2
    assert stats["active"] == 1
    assert stats["stale"] == 1
