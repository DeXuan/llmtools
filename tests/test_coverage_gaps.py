"""Coverage for the thin spots: gateway retry policy, util repair paths,
state without FTS5, WAL backups, and single-point/empty rendering.

Every test here answers "which regression does this stop?" — the docstrings say
so. Nothing in this file touches the network or a real user profile: the fake
gateway from ``conftest.py`` and the local sockets below are all we use.
"""
from __future__ import annotations

import sqlite3
import socket
import threading
import time

import pytest

from llmtools import ui
from llmtools.gateway import Gateway
from llmtools.routerdb import ComboStore
from llmtools.state import State
from llmtools.util import (cjk_segment, cut_text, extract_json, percentile,
                           redact)


# ===================================================================== gateway
def test_keepalive_reuses_the_same_socket(fake_gateway):
    """Two consecutive calls must ride the *same* TCP connection.

    The regression this guards is the v1 behaviour: a fresh handshake per model,
    which cost 100ms x 50 on a remote HTTPS gateway. Comparing the pooled
    ``HTTPConnection``, its socket object and the socket's file descriptor (not
    just the latency) is what proves the pool actually worked — a silent
    reconnect or a ``Connection: close`` from the server would change all three.
    """
    gw = Gateway(fake_gateway.base, "k", timeout=5, retries=0)
    gw.close()  # start from an empty pool so the assertions describe our socket
    try:
        assert gw._connect().sock is None  # pooled but not yet connected

        assert gw.chat("ok/alpha", [{"role": "user", "content": "hi"}])["ok"] is True
        conn = gw._connect()
        sock, fd = conn.sock, conn.sock.fileno()
        assert sock is not None and fd >= 0

        assert gw.chat("ok/alpha", [{"role": "user", "content": "hi"}])["ok"] is True
        again = gw._connect()
        assert again is conn, "the second call rebuilt the connection"
        assert again.sock is sock, "the socket was replaced between calls"
        assert again.sock.fileno() == fd, "the socket was closed and reopened"
    finally:
        gw.close()


@pytest.mark.parametrize("model,status", [
    ("ratelimit/zeta", 429),
    ("fail401/eps", 401),
    ("eol/eta", 410),
])
def test_http_error_status_is_never_retried(fake_gateway, model, status):
    """A 429 must stay a 429 after exactly one request.

    Retrying a status code is how a probe tool hides the rate limit it exists to
    expose: one 429 becomes ``retries + 1`` requests, and against a shared
    gateway that is how you amplify your own throttling. The count is a delta so
    it does not matter what earlier tests already sent.
    """
    gw = Gateway(fake_gateway.base, "k", timeout=5, retries=3)
    before = fake_gateway.server.calls.get(model, 0)
    try:
        res = gw.chat(model, [{"role": "user", "content": "hi"}])
    finally:
        gw.close()
    after = fake_gateway.server.calls.get(model, 0)

    assert after - before == 1, "a status code error was retried"
    assert res["ok"] is False
    assert res["status"] == status
    assert res["err_code"] == f"http_{status}"


class _DeadEnd:
    """A listener that accepts a connection and immediately closes it.

    This is the "stale pooled socket" shape: the TCP handshake succeeds, so the
    failure only shows up while reading the response. Only that class of error is
    safe to retry, so it is what we need to prove the retry path is real.
    """

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                break
            self.accepted += 1
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)


@pytest.fixture()
def dead_end():
    srv = _DeadEnd()
    yield srv
    srv.close()


def test_transport_disconnect_is_retried_exactly_retries_plus_one(dead_end):
    """A dropped idle socket gets ``retries + 1`` attempts and then gives up.

    Both halves matter: without the retry a stale pool entry is reported as a
    dead model; without the bound the tool would retry forever. ``accepted`` on
    the server side is the ground truth for "how many requests actually left the
    process".
    """
    gw = Gateway(f"http://127.0.0.1:{dead_end.port}/v1", "k", timeout=2, retries=2)
    try:
        reply = gw.request("POST", "/chat/completions", {"model": "x"})
        assert reply.attempts == 3
        assert reply.error in {"RemoteDisconnected", "ConnectionAbortedError",
                               "ConnectionResetError", "BadStatusLine"}, reply.error
        assert dead_end.accepted == 3, "the request did not leave the process 3 times"

        chat = gw.chat("ok/alpha", [{"role": "user", "content": "hi"}])
        assert chat["ok"] is False and chat["err_code"]
    finally:
        gw.close()


def test_unreachable_port_fails_fast_without_retrying():
    """A refused/blackholed port must return a failure immediately, not loop.

    A closed port is not a stale socket: retrying it buys nothing and multiplies
    wall time by ``retries + 1``. The bound is asserted two ways — one attempt in
    the reply and a total elapsed time below two timeouts — so it holds whether
    the OS answers with RST (instant) or swallows the packet (timeout).
    """
    gw = Gateway("http://127.0.0.1:9/v1", "k", timeout=0.3, retries=3)
    started = time.perf_counter()
    try:
        reply = gw.request("POST", "/chat/completions", {"model": "x"})
        res = gw.chat("ok/alpha", [{"role": "user", "content": "hi"}])
    finally:
        gw.close()
    elapsed = time.perf_counter() - started

    assert reply.attempts == 1
    assert reply.error
    assert res["ok"] is False and res["err_code"]
    assert elapsed < 1.2, f"retried an unreachable port ({elapsed:.2f}s)"


def test_reasoning_only_reply_counts_as_healthy(gateway):
    """A model that answers only in ``reasoning_content`` is not a dead model.

    Historical bug: such a reply looked "empty" and three healthy models per scan
    were killed by it. The current contract is visible in ``gateway.py``: the
    reasoning text is folded into ``content`` (so the distiller can still parse
    JSON out of it) and ``ok`` stays True. Asserting both keeps anyone from
    "fixing" this back into an empty-response check.
    """
    res = gateway.chat("reason/gamma", [{"role": "user", "content": "hi"}])
    assert res["ok"] is True
    assert res["status"] == 200
    assert res["reasoning_chars"] == len("thinking...")
    assert res["content"] == "thinking..."
    assert res["err_code"] == ""


# ======================================================================== util
def test_extract_json_repairs_invalid_backslash_escape():
    """A shell/regex fragment arrives as ``\\.`` which JSON rejects.

    Without the repair, one config-heavy entry loses its whole fix field — the
    model's answer is thrown away as "unparseable".
    """
    out = extract_json(r'{"fix":"grep -v \.(bak|prev)$ 而后重试"}')
    assert out is not None
    assert out["fix"].startswith("grep -v \\.(bak|prev)$")


def test_extract_json_tolerates_trailing_comma():
    """Models emit ``[1,2,]``/``{"a":1,}``; both must parse, not return None."""
    assert extract_json('{"a":[1,2,],"b":{"c":3,},}') == {"a": [1, 2], "b": {"c": 3}}


def test_extract_json_strips_fence_with_surrounding_prose():
    """A fenced object wrapped in commentary is the most common real answer."""
    raw = '结果如下：\n```json\n{"title":"代理劫持 502"}\n```\n以上。'
    assert extract_json(raw) == {"title": "代理劫持 502"}


def test_extract_json_returns_none_without_a_complete_object():
    """No object, or a truncated one, must return None instead of guessing."""
    assert extract_json("抱歉，我无法回答这个问题") is None
    assert extract_json('{"title": "没写完') is None


def test_cjk_segment_spaces_out_characters_without_splitting_latin():
    """FTS matching depends on per-character CJK tokens and intact ASCII tokens.

    Splitting latin as well would make ``tailscale`` unsearchable; not splitting
    CJK would make ``代理`` unable to hit ``系统代理劫持``.
    """
    seg = cjk_segment("Tailscale 互信 502")
    assert seg == "tailscale 互 信 502"
    assert cjk_segment("abc-DEF_123") == "abc-def_123"


def test_percentile_uses_nearest_rank_at_the_boundaries():
    """Empty input, a single sample, and p0/p50/p95/p100 of n=100.

    The naive ``round(p/100*(n-1))`` variant reports the median of 1..100 as 51;
    nearest-rank must report 50. The 0-for-empty case keeps reports from crashing
    on a first run with no history.
    """
    data = list(range(1, 101))
    assert percentile([], 95) == 0
    assert percentile([None, None], 50) == 0
    assert percentile([7], 50) == 7
    assert percentile(data, 0) == 1
    assert percentile(data, 50) == 50
    assert percentile(data, 95) == 95
    assert percentile(data, 100) == 100


PEM = ("-----BEGIN RSA PRIVATE KEY-----\n"
       "MIIEowIBAAKCAQEAsecretbody\n"
       "-----END RSA PRIVATE KEY-----")


@pytest.mark.parametrize("raw,needle,leaked", [
    ("token sk-abcdefgh12345", "sk-***", "abcdefgh12345"),
    ("ghp_" + "a" * 36, "ghp-***", "a" * 20),
    ("github_pat_" + "B" * 30, "github_pat-***", "B" * 20),
    ("AKIAIOSFODNN7EXAMPLE", "AKIA***", "IOSFODNN7EXAMPLE"),
    ("xoxb-1234567890-abcdefghij", "xox-***", "1234567890"),
    (PEM, "***PRIVATE-KEY***", "MIIEowIBAAKCAQEAsecretbody"),
    ('api_key="abcdefghijklmnop"', "api_key=***", "abcdefghijklmnop"),
    ("Authorization: Bearer abcdefghijklmnop", "Bearer ***", "abcdefghijklmnop"),
])
def test_redact_covers_every_credential_shape(raw, needle, leaked):
    """Eight credential families, all of which have appeared in real logs.

    A miss here means a live key lands in an HTML report, a JSON export or a git
    commit — the one class of bug that cannot be fixed after publication.
    """
    out = redact(raw)
    assert needle in out
    assert leaked not in out


def test_cut_text_breaks_on_cjk_punctuation():
    """Chinese titles must break at ，。；：、 rather than mid-phrase."""
    out = cut_text("这是一句比较长的话，后面还有很多内容需要被截断掉", 12)
    assert out == "这是一句比较长的话"
    assert len(out) <= 12


def test_cut_text_breaks_on_english_word_boundary():
    """English text must break between words; a half word looks like corruption."""
    out = cut_text("the quick brown fox jumps over the lazy dog", 12)
    assert out == "the quick"
    assert not out.endswith(" ")
    assert cut_text("短标题", 36) == "短标题"


# ======================================================================= state
class _NoFtsConn:
    """A connection proxy that behaves like a build without the FTS5 module.

    ``sqlite3.Connection`` is a C type and cannot be monkeypatched, so the
    ``connect`` factory is wrapped instead. Everything except the FTS statement
    is forwarded untouched.
    """

    def __init__(self, conn: sqlite3.Connection):
        object.__setattr__(self, "_conn", conn)

    def execute(self, sql, *args, **kwargs):
        if isinstance(sql, str) and "entries_fts" in sql:
            raise sqlite3.OperationalError("no such module: fts5")
        return object.__getattribute__(self, "_conn").execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_conn"), name, value)


@pytest.fixture()
def no_fts_state(monkeypatch, tmp_path):
    """A State built on a Python whose SQLite has no FTS5 (some minimal builds)."""
    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda *a, **kw: _NoFtsConn(real_connect(*a, **kw)))
    return State(tmp_path / "nofts.db")


def test_state_starts_when_fts5_is_unavailable(no_fts_state):
    """Missing FTS5 must degrade to LIKE search, not crash at import/startup.

    ``_init_schema`` catches ``OperationalError`` for exactly this; if that
    except ever widens or disappears, every CLI command dies on such a Python.
    """
    assert no_fts_state.has_fts is False
    stats = no_fts_state.upsert_entries([_entry("h1", "代理劫持 502")])
    assert stats["new"] == 1
    assert no_fts_state.entry_stats()["active"] == 1


def test_search_without_fts_still_matches_body_text(no_fts_state):
    """The LIKE fallback must search ``search_blob``, not just the title.

    The bug this pins down: falling back to ``title LIKE %term%`` only, so a
    Chinese word that appears in the symptom matched nothing. The term below
    exists only in the symptom, and only in segmented form on disk.
    """
    no_fts_state.upsert_entries([_entry(
        "h1", "标题里没有关键词", domain="自动化/备份",
        symptom="访问 localhost 被系统代理劫持返回 502")])
    hits = no_fts_state.search("代理")
    assert [h["hash"] for h in hits] == ["h1"]
    assert [h["hash"] for h in no_fts_state.search("502")] == ["h1"]
    assert no_fts_state.search("完全不存在的词") == []
    assert no_fts_state.search("   ") == []


def test_quarantine_needs_a_consecutive_streak(state):
    """One failure is not a trend; ``threshold`` consecutive rounds is.

    Quarantining on a single blip would take a healthy model out of rotation
    after one transient timeout.
    """
    run = state.start_run("checkup")
    state.record_probes(run, [_probe("bad/x", status="failed")])
    assert state.quarantined(threshold=2) == []

    run = state.start_run("checkup")
    state.record_probes(run, [_probe("bad/x", status="failed")])
    listed = state.quarantined(threshold=2)
    assert listed == [{"model": "bad/x", "streak": 2}]


def test_quarantine_resets_after_a_single_success(state):
    """A success anywhere in the streak window clears it.

    Otherwise a model that recovers stays blacklisted for up to ``window`` runs,
    and the operator trusts the list less than the raw data.
    """
    for status in ("failed", "failed", "usable", "failed"):
        run = state.start_run("checkup")
        state.record_probes(run, [_probe("m/x", status=status)])

    assert state.failure_streak("m/x") == 1
    assert state.quarantined(threshold=2) == []


def test_stale_entries_are_kept_and_can_revive(state):
    """Disappearing entries are marked stale, never deleted, and revive on return.

    Deleting on disappearance would destroy the audit trail; failing to revive
    would leave a re-appearing entry invisible to every query while still being
    in the table.
    """
    first = state.upsert_entries([_entry("a", "A"), _entry("b", "B")])
    assert first["new"] == 2

    dropped = state.upsert_entries([_entry("a", "A")])
    assert dropped["stale"] == 1
    assert [e["hash"] for e in state.all_entries()] == ["a"]
    kept = {e["hash"]: e["status"] for e in state.all_entries(include_stale=True)}
    assert kept == {"a": "active", "b": "stale"}

    revived = state.upsert_entries([_entry("a", "A"), _entry("b", "B")])
    assert revived["stale"] == 0
    active = {e["hash"]: e["seen_count"] for e in state.all_entries()}
    assert set(active) == {"a", "b"}
    assert active["b"] >= 2


# ==================================================================== routerdb
def _wal_combo_db(path, rows):
    """A 9router-shaped database in WAL mode — the mode the live app actually uses."""
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("""CREATE TABLE combos(
            id TEXT PRIMARY KEY, name TEXT UNIQUE, kind TEXT, models TEXT,
            createdAt TEXT, updatedAt TEXT)""")
        for name, models in rows:
            con.execute("INSERT INTO combos(id,name,kind,models,createdAt,updatedAt)"
                        " VALUES(?,?,?,?,?,?)",
                        (f"id-{name}", name, None, _json(models), "t", "t"))
        con.commit()
    finally:
        con.close()
    return path


def _json(value):
    import json
    return json.dumps(value)


def test_backup_of_a_wal_database_is_readable_and_complete(tmp_path):
    """Backups taken while the source is in WAL mode must be standalone files.

    A file copy of a WAL database loses the pages still in the -wal file; the
    SQLite backup API does not. Opening the result with plain ``sqlite3.connect``
    and comparing row counts is the only way to know the backup is usable when it
    is needed (i.e. after a bad write).
    """
    src = _wal_combo_db(tmp_path / "9router.sqlite",
                        [("c0", ["m0"]), ("c1", ["m1", "m2"]), ("c2", ["m3"])])
    store = ComboStore(src)

    bak = store.backup("test")
    assert bak.exists() and bak != src

    con = sqlite3.connect(str(bak))
    try:
        rows = {r[0]: r[1] for r in con.execute("select name, models from combos")}
    finally:
        con.close()

    assert len(rows) == 3
    assert _json(["m1", "m2"]) in rows.values()
    assert _json(["m0"]) in rows.values()


def test_overwrite_backs_up_the_old_value_first(combo_db):
    """``put(overwrite=True)`` must snapshot the pre-write state.

    The backup exists so an operator can put a broken combo back. The assertion
    reads the *old* model list out of the backup file, which is the only thing
    that proves the snapshot was taken before the UPDATE, not after it.
    """
    store = ComboStore(combo_db)
    store.put("v2", ["old/a"])
    info = store.put("v2", ["new/a", "new/b"], overwrite=True,
                     tag="overwrite-check")

    assert info["action"] == "updated"
    assert store.get("v2") == ["new/a", "new/b"]

    from pathlib import Path
    backup = Path(info["backup"])
    assert backup.exists()
    con = sqlite3.connect(str(backup))
    try:
        old = con.execute("select models from combos where name='v2'").fetchone()[0]
    finally:
        con.close()
    assert _json(["old/a"]) == old


# ================================================================== ui / render
def test_sparkline_with_a_single_point():
    """One data point has no line to draw; it must still be a valid SVG.

    A divide-by-(n-1) without the guard produces ``nan`` coordinates, which a
    browser renders as an empty chart — the first run of a new install.
    """
    svg = ui.sparkline([42])
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert svg.count("<polyline") == 1
    assert svg.count("<circle") == 1
    assert "nan" not in svg.lower()


def test_sparkline_without_history_returns_a_placeholder():
    """Empty history must render the "no history yet" note, not a broken chart.

    The contract is a placeholder div (not an empty string): the report layout
    keeps the section height stable on a first run.
    """
    out = ui.sparkline([])
    assert "<svg" not in out
    assert "还没有历史记录" in out
    assert out.startswith("<div")


def _entry(hash_, title, domain="代理/网络", symptom="", fix="", quality=10,
           refined=True, id_=None, severity="mid"):
    return {
        "hash": hash_, "id": id_ or hash_.upper(), "title": title, "domain": domain,
        "severity": severity, "symptom": symptom, "cause": "", "fix": fix,
        "criterion": "", "forbid": "", "quality": quality, "refined": refined,
        "source": "C:/x/.workbuddy/memory/a.md", "text": title, "section": "",
    }


def test_write_skill_removes_the_reference_of_a_vanished_domain(tmp_path):
    """A domain that no entry uses this run must not keep its old .md file.

    The file is generated, so a leftover one describes entries that no longer
    exist — an agent reading ``references/`` would act on removed advice. Two
    consecutive runs are the realistic shape: write both domains, then one.
    """
    from sd.render import write_skill

    out = tmp_path / "skill"
    write_skill([_entry("a", "代理劫持 502"), _entry("b", "定时任务假绿", domain="自动化/备份")],
                out, {"generated": "run-1"}, max_items=10)
    refs = out / "references"
    assert (refs / "proxy-network.md").exists()
    assert (refs / "automation-backup.md").exists()

    write_skill([_entry("a", "代理劫持 502")], out, {"generated": "run-2"}, max_items=10)
    assert (refs / "proxy-network.md").exists()
    assert not (refs / "automation-backup.md").exists(), "stale reference survived"
    assert "automation-backup" not in (out / "SKILL.md").read_text(encoding="utf-8")


def test_review_html_div_tags_stay_balanced_without_conflicts(tmp_path):
    """The plain case: every opened div is closed.

    Unbalanced tags silently collapse the card grid, and it is the kind of thing
    no one notices until they open the report.
    """
    from sd.render import write_html

    doc = write_html([_entry("a", "代理劫持 502")], tmp_path, {"generated": "x"}).read_text(encoding="utf-8")
    assert "<div" in doc
    assert doc.count("<div") == doc.count("</div>")


def test_review_html_div_tags_stay_balanced_with_conflicts(tmp_path):
    """The conflict block is hand-written nested markup — the likeliest place to
    drop a closing tag. It must also still contain the section heading."""
    from sd.render import write_html

    conflicts = [{"a": "A", "b": "B", "title_a": "甲", "title_b": "乙",
                  "symptom": "同症状不同解法", "fix_a": "x", "fix_b": "y",
                  "similarity": 0.21}]
    doc = write_html([_entry("a", "代理劫持 502"), _entry("b", "代理配置未生效")],
                     tmp_path, {"generated": "x"}, conflicts=conflicts).read_text(encoding="utf-8")
    assert "冲突检测" in doc
    assert doc.count("<div") == doc.count("</div>")
    assert doc.count("<article") == doc.count("</article>")


# ------------------------------------------------------------------- helpers
def _probe(model, status="usable", agent=None, ms=100):
    return {"model": model, "status": status,
            "agent_ready": status == "usable" if agent is None else agent,
            "latency_ms": ms, "tok_s": 5.0, "score": 80.0, "pass_rate": 1.0,
            "error_kind": "", "tested_at": "2026-01-01 00:00:00"}
