"""Rendered artefacts: structure, self-containment, progressive disclosure."""
from __future__ import annotations

import csv
import json
import re

import pytest

from llmtools import ui
from llmtools.report import write_configs, write_html


def sample_results():
    return [
        {"model": "ok/alpha", "provider": "ok", "status": "usable", "agent_ready": True,
         "latency_ms": 900, "tok_s": 12.0, "score": 88.0, "pass_rate": 1.0, "stability": "stable",
         "error_kind": "", "error_body": "", "agent_kind": "",
         "basic": {"ok": True, "ms": 900, "completion_tokens": 10},
         "agent": {"ok": True, "ms": 1000, "tool_calls": 1}},
        {"model": "noagent/delta", "provider": "noagent", "status": "usable", "agent_ready": False,
         "latency_ms": 1500, "tok_s": 4.0, "score": 61.0, "pass_rate": 0.5, "stability": "flaky",
         "error_kind": "未调用工具", "error_body": "", "agent_kind": "未调用工具",
         "basic": {"ok": True, "ms": 1500, "completion_tokens": 6},
         "agent": {"ok": True, "ms": 1600, "tool_calls": 0}},
        {"model": "ratelimit/zeta", "provider": "ratelimit", "status": "failed", "agent_ready": False,
         "latency_ms": 0, "tok_s": 0, "score": 0, "pass_rate": 0.0, "stability": "down",
         "error_kind": "限流", "error_body": "rpm", "agent_kind": "",
         "basic": {"ok": False, "ms": 30}, "agent": {"ok": False, "ms": 0, "tool_calls": 0}},
    ]


META = {"generated": "2026-12-01 13:00:00", "base": "http://127.0.0.1:20128/v1",
        "mode": "both", "timeout": 45, "note": "TEST", "footer": "foot"}


def test_report_is_self_contained(tmp_path):
    path = write_html(sample_results(), tmp_path, META)
    doc = path.read_text(encoding="utf-8")
    # No remote assets: a report opened from a phone with no network must render.
    assert not re.search(r'src\s*=\s*"https?://', doc)
    assert not re.search(r'href\s*=\s*"https?://', doc)
    assert "<link" not in doc
    assert doc.count("<div") == doc.count("</div>")


def test_report_has_expected_sections(tmp_path):
    doc = write_html(sample_results(), tmp_path, META).read_text(encoding="utf-8")
    for heading in ("一、排名", "二、失败分布与处理建议", "三、建议优先配置"):
        assert heading in doc
    assert "限流" in doc


def test_section_numbers_stay_contiguous_when_optional_blocks_are_absent(tmp_path):
    """Rebuild / history / exports are optional. Numbering them by hand made the
    document jump 三 -> 六 whenever one of them was missing."""
    import re
    doc = write_html(sample_results(), tmp_path, META).read_text(encoding="utf-8")
    nums = re.findall(r"<h2>([一二三四五六七八九十]+)、", doc)
    assert nums == ["一", "二", "三"], nums


def test_report_shows_flaky_badge(tmp_path):
    doc = write_html(sample_results(), tmp_path, META).read_text(encoding="utf-8")
    assert "抖动" in doc


def test_report_includes_history_and_exports_when_given(tmp_path):
    history = [{"started_at": "2026-11-30 10:00:00", "run_id": 1, "note": "", "total": 3,
                "usable": 1, "agent": 1, "usable_rate": 33, "avg_ms": 800},
               {"started_at": "2026-12-01 10:00:00", "run_id": 2, "note": "", "total": 3,
                "usable": 2, "agent": 1, "usable_rate": 67, "avg_ms": 900}]
    path = write_html(sample_results(), tmp_path, META, history=history,
                      exports={"litellm-config.yaml": "model_list: []"}, alerts=[("模型 X 连续 3 轮不可用", "建议移除")])
    doc = path.read_text(encoding="utf-8")
    assert "四、历史趋势" in doc
    assert "五、导出清单" in doc
    assert "需要立即处理" in doc
    assert "<svg" in doc


def test_rebuild_and_stress_block_renders(tmp_path):
    meta = dict(META)
    meta["rebuild"] = {"combo": "v2", "count": 2, "action": "created", "ts": "2026-12-01 13:00",
                       "backup": "data.sqlite.bak-x", "verify": {"ok": True, "ms": 800}}
    meta["stress"] = {"combo": "v2", "rounds": 8, "workers": 4, "ok": 8, "ok_rate": 100.0,
                      "tool_ok": 7, "tool_rate": 87.5, "p50": 1200, "p95": 2500, "max": 2600,
                      "wall_ms": 6000, "fail_kinds": [], "ts": "2026-12-01 13:01"}
    doc = write_html(sample_results(), tmp_path, meta).read_text(encoding="utf-8")
    assert "四、组合重建与压测" in doc
    assert "87.5%" in doc
    assert "已按本报告" in doc


def test_config_snippets_use_placeholder_never_a_key(tmp_path):
    write_configs(sample_results(), tmp_path, META["base"], META)
    target = tmp_path / "config-snippets"
    for name in ("workbuddy-custom-models.json", "claude-code.env",
                 "hermes-config.yaml", "litellm-config.yaml", "README.md"):
        assert (target / name).exists(), name
    blob = "\n".join(p.read_text(encoding="utf-8") for p in target.iterdir())
    assert "LLMTOOLS_API_KEY" in blob
    assert not re.search(r"sk-[A-Za-z0-9_\-]{12,}", blob)
    # Only usable models reach the client config.
    assert "ratelimit/zeta" not in (target / "claude-code.env").read_text(encoding="utf-8")


def test_litellm_config_is_valid_yaml(tmp_path):
    write_configs(sample_results(), tmp_path, META["base"], META)
    text = (tmp_path / "config-snippets" / "litellm-config.yaml").read_text(encoding="utf-8")
    assert "model_list:" in text
    assert "router_settings:" in text
    assert "cooldown_time" in text
    try:
        import yaml  # optional
    except Exception:
        pytest.skip("pyyaml not installed")
    parsed = yaml.safe_load(text)
    assert parsed["model_list"][0]["litellm_params"]["api_base"] == META["base"]


def test_sparkline_svg_is_wellformed():
    svg = ui.sparkline([10, 50, 100])
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert svg.count("<polyline") == 1


def test_sparkline_handles_no_history():
    assert "还没有历史记录" in ui.sparkline([])


def test_kpis_escape_html():
    assert "&lt;script&gt;" in ui.kpis([("<script>", "x")])


# ------------------------------------------------------------------ distiller
def make_entries():
    return [
        {"id": "P001", "hash": "a", "title": "代理劫持导致 502 误判", "domain": "代理/网络",
         "severity": "high", "symptom": "localhost 返回 502", "cause": "系统代理劫持",
         "fix": "curl --noproxy '*'", "criterion": "拿到 ECONNREFUSED", "forbid": "不要只看 502",
         "quality": 18, "refined": True, "refined_by": "m", "needs_review": False,
         "source": "C:/x/.workbuddy/memory/2026-03-01.md", "text": "原文", "section": ""},
        {"id": "P002", "hash": "b", "title": "定时任务假绿", "domain": "自动化/备份",
         "severity": "mid", "symptom": "返回 OK 但没更新", "cause": "脚本提前退出",
         "fix": "查 mtime", "criterion": "mtime 变化", "forbid": "",
         "quality": 12, "refined": False, "refined_by": "", "needs_review": True,
         "source": "C:/x/.workbuddy/memory/2026-03-02.md", "text": "原文2", "section": ""},
    ]


def test_skill_md_has_frontmatter_and_index(tmp_path):
    from sd.render import write_skill
    path = write_skill(make_entries(), tmp_path, {"generated": "2026-12-01 13:00"}, max_items=10)
    doc = path.read_text(encoding="utf-8")
    assert doc.startswith("---\n")
    assert "name: pitfall-playbook" in doc
    assert "description:" in doc
    assert "## 场景索引" in doc
    assert "references/proxy-network.md" in doc
    # Progressive disclosure: the body must stay small, details live in references.
    assert len(doc.encode("utf-8")) < 12000


def test_skill_references_written_per_domain(tmp_path):
    from sd.render import write_skill
    write_skill(make_entries(), tmp_path, {"generated": "x"}, max_items=10)
    refs = tmp_path / "references"
    assert (refs / "proxy-network.md").exists()
    assert (refs / "automation-backup.md").exists()
    body = (refs / "proxy-network.md").read_text(encoding="utf-8")
    assert "P001" in body and "拿到 ECONNREFUSED" in body


def test_skill_removes_stale_reference_files(tmp_path):
    from sd.render import write_skill
    refs = tmp_path / "references"
    refs.mkdir(parents=True)
    (refs / "gone-domain.md").write_text("old", encoding="utf-8")
    write_skill(make_entries(), tmp_path, {"generated": "x"}, max_items=10)
    assert not (refs / "gone-domain.md").exists()


def test_skill_marks_conflicts(tmp_path):
    from sd.render import write_skill
    conflicts = [{"a": "P001", "b": "P002", "title_a": "A", "title_b": "B",
                  "symptom": "同症状", "fix_a": "x", "fix_b": "y", "similarity": 0.2}]
    doc = write_skill(make_entries(), tmp_path, {"generated": "x"}, conflicts=conflicts).read_text(encoding="utf-8")
    assert "待裁决冲突" in doc


def test_json_and_csv_exports(tmp_path):
    from sd.render import write_json_csv
    write_json_csv(make_entries(), tmp_path)
    assert json.loads((tmp_path / "pitfalls.json").read_text(encoding="utf-8"))[0]["id"] == "P001"
    with open(tmp_path / "pitfalls.csv", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["title"] == "代理劫持导致 502 误判"
    assert rows[1]["refined"] == "0"


def test_review_html_has_controls_and_no_external_assets(tmp_path):
    from sd.render import write_html
    doc = write_html(make_entries(), tmp_path, {"generated": "x", "files": 2, "raw": 5}).read_text(encoding="utf-8")
    assert 'id="sort"' in doc
    assert 'id="sevOnly"' in doc
    assert 'id="q"' in doc
    assert "data-copy=" in doc
    assert not re.search(r'src\s*=\s*"https?://', doc)
    assert doc.count("<article") == doc.count("</article>")
