"""Rule extraction: what is kept, what is thrown away, and how blocks split."""
from __future__ import annotations

from pathlib import Path

from sd.extract import (classify, clean_md, collect, cut_text, dedupe,
                        extract_entry, split_blocks)

PITFALL = (
    "访问本地服务返回 502，报错 upstream connect failed，一度误以为服务挂了。"
    "根因是系统代理 HTTP_PROXY 劫持了本地回环请求，代理层自己伪造了 502。"
    "正解是 curl 加 --noproxy '*' 再试，拿到真正的 ECONNREFUSED 才说明服务没起。"
    "判据：绕过代理后仍然拒绝连接，才算服务未启动。不要用普通 curl 判断 localhost 是否存活。"
)


def test_extract_keeps_a_real_pitfall():
    entry = extract_entry("localhost 502 是代理劫持造成的假故障", PITFALL, "memory\\2026-03-01.md")
    assert entry is not None
    assert entry["symptom"]
    assert entry["cause"]
    assert entry["fix"]
    assert entry["domain"] == "代理/网络"
    assert len(entry["hash"]) == 12


def test_extract_drops_article_metrics():
    article = ("公众号文章已发布，阅读量 1234，涨粉 56，转发 78，收藏 21，"
               "标题四要素都命中，封面用了深色底。排版检查通过，推文效果不错。")
    assert extract_entry("发布记录", article, "memory\\2026-03-01.md") is None


def test_extract_drops_plain_progress_report():
    report = "本轮完成三件事：更新了配置，清理了缓存，重启了服务。明天继续跟进。"
    assert extract_entry("工作日志", report, "memory\\2026-03-01.md") is None


def test_extract_drops_short_block():
    assert extract_entry("坑", "太短了。", "memory\\x.md") is None


def test_extract_drops_table_dump():
    table = "| a | b |\n| --- | --- |\n" + "x" * 60
    assert extract_entry("坑", table, "memory\\x.md") is None


def test_fields_are_deduplicated_across_columns():
    """The same sentence must not land in four fields at once."""
    entry = extract_entry("坑：代理劫持", PITFALL, "memory\\x.md")
    values = [entry[k] for k in ("symptom", "cause", "fix", "criterion", "forbid") if entry[k]]
    assert len(values) == len(set(values))


def test_clean_md_redacts_credentials_before_stripping():
    out = clean_md("token sk-abcdefgh12345 泄露，api_key=abcdefghijklmnop 也一样")
    assert "abcdefgh12345" not in out
    assert "abcdefghijklmnop" not in out


def test_clean_md_strips_markdown_noise():
    assert clean_md("- **加粗** `code` [链接](http://x)") == "加粗 code 链接"


def test_classify_picks_dominant_domain():
    assert classify("tailscale ssh 互信 私钥 节点") == "Tailscale/SSH"
    assert classify("docker nginx systemd 容器") == "容器/服务器"
    assert classify("完全无关的一句话") == "其他"


def test_cut_text_keeps_chinese_boundary():
    assert cut_text("很长的标题，需要被截断", 8) == "很长的标题"


def test_split_blocks_splits_on_headings():
    para = "这一段落足够长，用来验证按二级标题切块是否生效，长度必须超过二十八个字符。"
    doc = f"# A\n\n{para}\n\n## B\n\n{para}\n"
    blocks = list(split_blocks(doc))
    assert len(blocks) == 2
    assert blocks[1][0] == "B"


def test_split_blocks_splits_overlong_blocks():
    sentence = "这是一句用来测试超长段落切分的中文句子，长度足够。"
    doc = "## 坑\n\n" + sentence * 40
    blocks = list(split_blocks(doc))
    assert len(blocks) > 1
    assert all(len(text) <= 760 for _, text in blocks)


def test_dedupe_merges_same_lesson_from_two_sources():
    a = extract_entry("localhost 502 是代理劫持造成的假故障", PITFALL, "memory\\a.md")
    b = extract_entry("localhost 502 是代理劫持造成的假故障", PITFALL, "memory\\b.md")
    merged = dedupe([a, b])
    assert len(merged) == 1
    assert "a.md" in merged[0]["source"] and "b.md" in merged[0]["source"]
    assert merged[0]["id"] == "P001"


def test_dedupe_keeps_distinct_lessons_apart():
    other = ("定时任务返回 OK，但产物时间戳没有变化，数据实际没更新。"
             "根因是脚本在写入前就退出，静默失败。正解是查产物时间戳和文件大小。"
             "判据：文件 mtime 变化才算成功。不要只看退出码。")
    a = extract_entry("localhost 502 是代理劫持造成的假故障", PITFALL, "memory\\a.md")
    b = extract_entry("定时任务假绿：返回 OK 但落盘没更新", other, "memory\\a.md")
    assert len(dedupe([a, b])) == 2


def test_collect_finds_memory_files(tmp_path):
    memory_dir = tmp_path / "ws" / ".workbuddy" / "memory"
    memory_dir.mkdir(parents=True)
    (memory_dir / "2026-03-01.md").write_text("# x\n", encoding="utf-8")
    files = collect(tmp_path, [])
    assert any(p.name == "2026-03-01.md" for p in files)


def test_collect_deduplicates_same_path(tmp_path):
    memory_dir = tmp_path / ".workbuddy" / "memory"
    memory_dir.mkdir(parents=True)
    target = memory_dir / "2026-03-01.md"
    target.write_text("# x\n", encoding="utf-8")
    files = collect(tmp_path, [str(target), str(target)])
    names = [p.name for p in files]
    assert names.count("2026-03-01.md") == 1
