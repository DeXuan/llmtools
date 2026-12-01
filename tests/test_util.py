"""Unit tests for the shared helpers."""
from __future__ import annotations

import pytest

from llmtools.util import (cjk_segment, cut_text, extract_json, human_ms,
                           parse_body, percentile, redact)


@pytest.mark.parametrize("raw,needle", [
    ("token is sk-abcdefgh12345", "sk-***"),
    ("api_key=abcdefghijklmnop", "api_key=***"),
    ("Authorization: Bearer abcdefghijklmnop", "Bearer ***"),
    ("github_pat_11ABCDEFG0123456789", "github_pat-***"),
    ("AKIAIOSFODNN7EXAMPLE", "AKIA***"),
])
def test_redact_covers_credential_shapes(raw, needle):
    out = redact(raw)
    assert needle in out
    assert "abcdefgh12345" not in out


def test_redact_removes_exact_live_key():
    key = "0123456789abcdefLIVE"
    assert key not in redact(f"failed with {key} in header", key)


def test_cut_text_respects_punctuation_boundary():
    text = "这是一句比较长的话，后面还有很多内容需要被截断掉"
    out = cut_text(text, 12)
    assert len(out) <= 12
    assert not out.endswith("，")


def test_cut_text_keeps_short_text_intact():
    assert cut_text("短标题", 36) == "短标题"


def test_percentile_handles_empty_and_bounds():
    assert percentile([], 95) == 0
    assert percentile([10], 95) == 10
    assert percentile(list(range(1, 101)), 50) == 50
    assert percentile(list(range(1, 101)), 95) == 95


def test_parse_body_accepts_plain_json():
    assert parse_body('{"choices":[{"message":{"content":"hi"}}]}')["choices"][0]["message"]["content"] == "hi"


def test_parse_body_merges_sse_deltas():
    raw = ('data: {"choices":[{"delta":{"content":"O"}}]}\n\n'
           'data: {"choices":[{"delta":{"content":"K"}}]}\n\n'
           "data: [DONE]\n")
    parsed = parse_body(raw)
    assert parsed["choices"][0]["message"]["content"] == "OK"


def test_parse_body_returns_none_for_empty():
    assert parse_body("   ") is None


def test_extract_json_strips_code_fence():
    assert extract_json('```json\n{"title":"x"}\n```') == {"title": "x"}


def test_extract_json_tolerates_trailing_comma():
    assert extract_json('{"a":1,"b":2,}') == {"a": 1, "b": 2}


def test_extract_json_repairs_invalid_backslash_escape():
    # A regex fragment arrives as "\." which is not a legal JSON escape.
    out = extract_json(r'{"fix":"if ($uri ~ \"\.(bak|prev)\")"}')
    assert out is not None
    assert "bak" in out["fix"]


def test_extract_json_returns_none_when_no_object():
    assert extract_json("sorry, I cannot help") is None


def test_cjk_segment_splits_chinese_but_keeps_latin():
    assert cjk_segment("代理 502") == "代 理 502"


def test_human_ms_switches_unit():
    assert human_ms(420) == "420 ms"
    assert human_ms(2500) == "2.5 s"
