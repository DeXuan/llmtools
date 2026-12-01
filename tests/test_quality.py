"""Quality checks that operate on the whole library."""
from __future__ import annotations

from sd.quality import find_conflicts, health_score, summarize


def entry(id_, symptom, fix, **kw):
    base = {"id": id_, "title": f"条目{id_}", "symptom": symptom, "fix": fix,
            "refined": True, "severity": "mid", "needs_review": False, "domain": "代理/网络"}
    base.update(kw)
    return base


def test_detects_conflicting_fixes_for_same_symptom():
    entries = [
        entry("P001", "localhost 请求返回 502 且一直失败", "改 hosts 文件指向 127.0.0.1"),
        entry("P002", "localhost 请求返回 502 且一直失败", "加 --noproxy 绕过系统代理"),
    ]
    conflicts = find_conflicts(entries)
    assert len(conflicts) == 1
    assert {conflicts[0]["a"], conflicts[0]["b"]} == {"P001", "P002"}
    assert conflicts[0]["similarity"] < 0.6


def test_identical_fixes_are_not_a_conflict():
    entries = [
        entry("P001", "localhost 请求返回 502 且一直失败", "加 --noproxy 绕过系统代理"),
        entry("P002", "localhost 请求返回 502 且一直失败", "加 --noproxy 绕过系统代理"),
    ]
    assert find_conflicts(entries) == []


def test_different_symptoms_are_not_compared():
    entries = [
        entry("P001", "端口没有监听但进程还在运行", "netstat 查 LISTENING"),
        entry("P002", "定时任务成功但产物没更新", "查文件 mtime 与大小"),
    ]
    assert find_conflicts(entries) == []


def test_entries_without_fix_are_ignored():
    entries = [
        entry("P001", "localhost 请求返回 502 且一直失败", ""),
        entry("P002", "localhost 请求返回 502 且一直失败", "加 --noproxy 绕过代理"),
    ]
    assert find_conflicts(entries) == []


def test_summarize_counts():
    entries = [
        entry("P001", "a", "x", refined=True),
        entry("P002", "b", "y", refined=False, needs_review=True),
        entry("P003", "c", "", refined=True, severity="high"),
    ]
    stats = summarize(entries)
    assert stats["total"] == 3
    assert stats["refined"] == 2
    assert stats["unrefined"] == 1
    assert stats["high"] == 1
    assert stats["empty_fix"] == 1
    assert stats["review"] == 1


def test_health_score_penalises_unrefined_and_conflicts():
    good = summarize([entry(f"P{i:03d}", "s", "f") for i in range(10)])
    assert health_score(good, 0) == 100

    half = summarize([entry(f"P{i:03d}", "s", "f", refined=i % 2 == 0) for i in range(10)])
    assert health_score(half, 0) < health_score(good, 0)

    same = summarize([entry(f"P{i:03d}", "s", "f") for i in range(10)])
    assert health_score(same, 3) < health_score(same, 0)


def test_health_score_of_empty_library_is_zero():
    assert health_score(summarize([]), 0) == 0
