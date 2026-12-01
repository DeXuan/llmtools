"""SQLite state store: run history, probe history, distilled entries, search.

Before this existed, every run was amnesia. Three concrete things it unlocks:

* **Trend** — "is the combo rotting?" needs the last N runs, not one snapshot.
  A model at 60% availability for a week is a different problem from one that
  failed once.
* **Quarantine** — consecutive-failure streaks are the signal for "stop routing
  to this", which is what gateway routers (LiteLLM, new-api) do internally.
* **Incremental distillation** — memory files change by a few lines per day, so
  re-refining 60 unchanged entries with an LLM every run is pure waste.

Change detection follows the ADD / UPDATE / NOOP pattern that memory layers use:
identical hash means nothing changed; a near-duplicate title means the entry was
reworded in place; anything else is genuinely new. Entries that disappear are
marked stale instead of deleted, so history stays auditable.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import sqlite3
from pathlib import Path

from .util import cjk_segment, now, today

SCHEMA_VERSION = 1

# from_version -> fn(connection). Empty on purpose: every change so far has been
# additive, and ``CREATE TABLE IF NOT EXISTS`` already covers those. The registry
# exists so that the *first* destructive change cannot be shipped without a
# handler — ``_ensure_version`` refuses to move a version that has no entry here
# instead of pretending the write succeeded.
MIGRATIONS: dict = {}


class SchemaTooNew(RuntimeError):
    """The state database was written by a newer llmtools.

    Refusing is deliberate. Running an older reader against a newer schema drops
    or mis-reads columns and then writes the result back, which loses library
    data permanently. A loud error is recoverable; silent corruption is not.
    """


class SchemaBroken(RuntimeError):
    """The state database claims a version this build cannot bring forward."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    note TEXT DEFAULT '',
    meta TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS probes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    model TEXT NOT NULL,
    status TEXT,
    agent_ready INTEGER,
    latency_ms INTEGER,
    tok_s REAL,
    score REAL,
    pass_rate REAL,
    error_kind TEXT,
    ts TEXT
);
CREATE INDEX IF NOT EXISTS idx_probes_run ON probes(run_id);
CREATE INDEX IF NOT EXISTS idx_probes_model ON probes(model, run_id);
CREATE TABLE IF NOT EXISTS entries(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash TEXT UNIQUE NOT NULL,
    title TEXT,
    domain TEXT,
    severity TEXT,
    symptom TEXT,
    cause TEXT,
    fix TEXT,
    criterion TEXT,
    forbid TEXT,
    quality INTEGER DEFAULT 0,
    refined INTEGER DEFAULT 0,
    status TEXT DEFAULT 'active',
    source TEXT DEFAULT '',
    search_blob TEXT DEFAULT '',
    first_seen TEXT,
    last_seen TEXT,
    seen_count INTEGER DEFAULT 1,
    run_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_entries_status ON entries(status);
CREATE INDEX IF NOT EXISTS idx_entries_domain ON entries(domain);
CREATE TABLE IF NOT EXISTS combo_history(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    combo TEXT NOT NULL,
    ts TEXT NOT NULL,
    action TEXT,
    count INTEGER,
    models TEXT
);
CREATE TABLE IF NOT EXISTS meta(
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS skips(
    hash TEXT PRIMARY KEY,
    ts TEXT
);
"""


class State:
    def __init__(self, path: str | Path | None = None):
        from .config import state_db_path
        self.path = Path(path) if path else state_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.has_fts = False
        self._init_schema()

    # ------------------------------------------------------------------ plumbing
    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.path), timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    def _table_names(self, con) -> set[str]:
        try:
            rows = con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        except sqlite3.OperationalError:
            return set()
        return {r[0] for r in rows}

    def _init_schema(self):
        con = self._conn()
        try:
            # Decide *before* touching the file. A backup taken after
            # CREATE TABLE IF NOT EXISTS has already run would be a copy of a
            # file this process just modified, which is not a backup.
            self._prepare_version(con)
            con.executescript(SCHEMA)
            try:
                # FTS5 is an optional module in some Python builds. When present it
                # keeps search fast as the library grows past a few thousand rows.
                con.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(search_blob, tokenize='unicode61')"
                )
                self.has_fts = True
            except sqlite3.OperationalError:
                self.has_fts = False
            self._migrate(con)
            con.commit()
        finally:
            con.close()

    # ------------------------------------------------------------- schema guard
    def _read_version(self, con) -> int | None:
        try:
            row = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        except sqlite3.OperationalError:
            return None
        if not row or row[0] in (None, ""):
            return None
        try:
            return int(row[0])
        except (TypeError, ValueError):
            return None

    def _prepare_version(self, con):
        """Decide whether this file can be opened, and copy it before changing it.

        The version used to be *written* and never read, so an upgrade could meet
        an older file, fail on a missing column mid-run, and leave a half-written
        library behind. Three cases:
          * newer than this build -> refuse, touch nothing;
          * older, or pre-versioning -> copy first, then migrate;
          * equal / brand new -> nothing to do.
        """
        stored = self._read_version(con)
        self._stored_schema = stored
        if stored is not None and stored > SCHEMA_VERSION:
            raise SchemaTooNew(
                f"{self.path} was written by a newer llmtools (schema {stored} > {SCHEMA_VERSION}). "
                "Upgrade the tooling, or point LLMTOOLS_STATE at a different file."
            )
        if stored is None:
            # No version row. Either a brand-new file or one made before versioning
            # existed — tell them apart by whether there is anything to lose.
            if not self._table_names(con):
                return
            self.backup(tag="pre-versioning")
            return
        if stored < SCHEMA_VERSION:
            self.backup(tag=f"schema{stored}-to-{SCHEMA_VERSION}")

    def _migrate(self, con):
        stored = getattr(self, "_stored_schema", None)
        if stored is not None and stored < SCHEMA_VERSION:
            for version in range(stored, SCHEMA_VERSION):
                step = MIGRATIONS.get(version)
                if step is None:
                    raise SchemaBroken(
                        f"no migration registered from schema {version} to {version + 1}. "
                        "This build cannot safely open the file; restore the backup and upgrade."
                    )
                step(con)
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema', ?)",
                    (str(SCHEMA_VERSION),))

    def backup(self, tag: str = "manual") -> Path:
        """Consistent copy next to the original, safe under WAL."""
        # Microseconds: two runs inside the same second must not collide.
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dst = self.path.with_name(f"{self.path.name}.bak-{tag}-{stamp}")
        src = sqlite3.connect(str(self.path), timeout=10)
        out = sqlite3.connect(str(dst))
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()
        return dst

    # ---------------------------------------------------------------------- runs
    def start_run(self, kind: str, note: str = "") -> int:
        con = self._conn()
        try:
            cur = con.execute("INSERT INTO runs(kind, started_at, note) VALUES(?,?,?)", (kind, now(), note))
            con.commit()
            return int(cur.lastrowid)
        finally:
            con.close()

    def finish_run(self, run_id: int, meta: dict | None = None):
        con = self._conn()
        try:
            con.execute("UPDATE runs SET finished_at=?, meta=? WHERE id=?",
                        (now(), json.dumps(meta or {}, ensure_ascii=False), run_id))
            con.commit()
        finally:
            con.close()

    def record_probes(self, run_id: int, results: list):
        """One row per model per run — the raw material for trend and quarantine."""
        con = self._conn()
        try:
            con.executemany(
                "INSERT INTO probes(run_id, model, status, agent_ready, latency_ms, tok_s, score, pass_rate, error_kind, ts)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                [(run_id, r.get("model", ""), r.get("status", ""), 1 if r.get("agent_ready") else 0,
                  int(r.get("latency_ms") or 0), float(r.get("tok_s") or 0), float(r.get("score") or 0),
                  float(r.get("pass_rate") or 0), r.get("error_kind", ""), r.get("tested_at") or now())
                 for r in results],
            )
            con.commit()
        finally:
            con.close()

    def recent_runs(self, kind: str = "checkup", limit: int = 10) -> list[dict]:
        con = self._conn()
        try:
            rows = con.execute(
                """SELECT r.id, r.started_at, r.finished_at, r.note, r.meta,
                          COUNT(p.id) AS total,
                          SUM(CASE WHEN p.status='usable' THEN 1 ELSE 0 END) AS usable,
                          SUM(CASE WHEN p.agent_ready=1 THEN 1 ELSE 0 END) AS agent,
                          AVG(CASE WHEN p.status='usable' THEN p.latency_ms END) AS avg_ms
                   FROM runs r LEFT JOIN probes p ON p.run_id=r.id
                   WHERE r.kind=?
                   GROUP BY r.id ORDER BY r.id DESC LIMIT ?""",
                (kind, limit),
            ).fetchall()
        finally:
            con.close()
        out = []
        for r in reversed(rows):  # oldest → newest, so charts read left to right
            total = r["total"] or 0
            usable = r["usable"] or 0
            out.append({
                "run_id": r["id"],
                "started_at": r["started_at"],
                "note": r["note"] or "",
                "total": total,
                "usable": usable,
                "agent": r["agent"] or 0,
                "usable_rate": round(usable / total * 100) if total else 0,
                "avg_ms": round(r["avg_ms"] or 0),
            })
        return out

    def failure_streak(self, model: str, window: int = 8) -> int:
        """Consecutive recent runs where this model was not usable."""
        con = self._conn()
        try:
            rows = con.execute(
                """SELECT p.status FROM probes p JOIN runs r ON r.id=p.run_id
                   WHERE r.kind='checkup' AND p.model=? ORDER BY p.run_id DESC LIMIT ?""",
                (model, window),
            ).fetchall()
        finally:
            con.close()
        streak = 0
        for row in rows:
            if row["status"] == "usable":
                break
            streak += 1
        return streak

    def quarantined(self, threshold: int = 3, window: int = 8) -> list[dict]:
        con = self._conn()
        try:
            models = [r["model"] for r in con.execute(
                "SELECT DISTINCT model FROM probes p JOIN runs r ON r.id=p.run_id WHERE r.kind='checkup'"
            ).fetchall()]
        finally:
            con.close()
        out = []
        for m in models:
            streak = self.failure_streak(m, window)
            if streak >= threshold:
                out.append({"model": m, "streak": streak})
        out.sort(key=lambda x: -x["streak"])
        return out

    def record_combo(self, combo: str, action: str, models: list[str]):
        con = self._conn()
        try:
            con.execute("INSERT INTO combo_history(combo, ts, action, count, models) VALUES(?,?,?,?,?)",
                        (combo, now(), action, len(models), json.dumps(models, ensure_ascii=False)))
            con.commit()
        finally:
            con.close()

    def _sync_fts(self, con: sqlite3.Connection, hash_: str) -> None:
        """Refresh the search index for one row (FTS is a mirror, not a trigger)."""
        if not self.has_fts:
            return
        con.execute(
            "INSERT OR REPLACE INTO entries_fts(rowid, search_blob) "
            "SELECT id, search_blob FROM entries WHERE hash=?", (hash_,))

    # ------------------------------------------------------------------- entries
    def upsert_entries(self, entries: list[dict], run_id: int | None = None) -> dict:
        """Merge a distilled batch into the store and report what actually changed."""
        con = self._conn()
        stats = {"new": 0, "updated": 0, "unchanged": 0, "stale": 0}
        try:
            existing = {r["hash"]: dict(r) for r in con.execute("SELECT * FROM entries").fetchall()}
            seen_hashes = set()
            stamp = today()
            for e in entries:
                h = e.get("hash") or ""
                seen_hashes.add(h)
                blob = cjk_segment(" ".join(str(e.get(k, "")) for k in
                                            ("title", "domain", "symptom", "cause", "fix", "criterion", "forbid", "text")))
                if h in existing:
                    # The text is identical, but the *entry* may have improved: a
                    # first run can store it unrefined, a later run refines it.
                    # Leaving the row untouched would pin refined=0 forever and
                    # force a re-refine on every future run.
                    if e.get("refined") and not existing[h].get("refined"):
                        con.execute(
                            """UPDATE entries SET title=?, domain=?, severity=?, symptom=?, cause=?, fix=?,
                               criterion=?, forbid=?, quality=?, refined=1, search_blob=?,
                               last_seen=?, seen_count=seen_count+1, status='active' WHERE hash=?""",
                            (e.get("title", ""), e.get("domain", ""), e.get("severity", ""), e.get("symptom", ""),
                             e.get("cause", ""), e.get("fix", ""), e.get("criterion", ""), e.get("forbid", ""),
                             int(e.get("quality") or 0), blob, stamp, h),
                        )
                        self._sync_fts(con, h)
                        stats["updated"] += 1
                        continue
                    con.execute(
                        "UPDATE entries SET last_seen=?, seen_count=seen_count+1, status='active' WHERE hash=?",
                        (stamp, h),
                    )
                    stats["unchanged"] += 1
                    continue
                near = self._near_duplicate(e, existing.values())
                if near is not None:
                    con.execute(
                        """UPDATE entries SET title=?, domain=?, severity=?, symptom=?, cause=?, fix=?,
                           criterion=?, forbid=?, quality=?, refined=?, source=?, search_blob=?,
                           last_seen=?, seen_count=seen_count+1, status='active' WHERE hash=?""",
                        (e.get("title", ""), e.get("domain", ""), e.get("severity", ""), e.get("symptom", ""),
                         e.get("cause", ""), e.get("fix", ""), e.get("criterion", ""), e.get("forbid", ""),
                         int(e.get("quality") or 0), 1 if e.get("refined") else 0, e.get("source", ""),
                         blob, stamp, near["hash"]),
                    )
                    self._sync_fts(con, near["hash"])
                    # The surviving row is the OLD hash. It must count as seen this
                    # run, otherwise the cleanup pass below marks it stale and the
                    # entry vanishes from every query while still in the table.
                    seen_hashes.add(near["hash"])
                    stats["updated"] += 1
                    continue
                cur = con.execute(
                    """INSERT OR IGNORE INTO entries(hash, title, domain, severity, symptom, cause, fix, criterion, forbid,
                       quality, refined, status, source, search_blob, first_seen, last_seen, seen_count, run_id)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,'active',?,?,?,?,1,?)""",
                    (h, e.get("title", ""), e.get("domain", ""), e.get("severity", ""), e.get("symptom", ""),
                     e.get("cause", ""), e.get("fix", ""), e.get("criterion", ""), e.get("forbid", ""),
                     int(e.get("quality") or 0), 1 if e.get("refined") else 0, e.get("source", ""),
                     blob, stamp, stamp, run_id),
                )
                rowid = cur.lastrowid
                if self.has_fts:
                    con.execute("INSERT INTO entries_fts(rowid, search_blob) VALUES(?,?)", (rowid, blob))
                stats["new"] += 1

            for h in existing:
                if h not in seen_hashes and existing[h]["status"] == "active":
                    con.execute("UPDATE entries SET status='stale' WHERE hash=?", (h,))
                    stats["stale"] += 1
            con.commit()
        finally:
            con.close()
        return stats

    @staticmethod
    def _near_duplicate(entry: dict, pool) -> dict | None:
        """Same idea, reworded. 0.88 keeps genuine rewording apart from new topics."""
        key = cjk_segment(entry.get("title", ""))[:80]
        if not key:
            return None
        best, best_ratio = None, 0.0
        for cand in pool:
            other = cjk_segment(cand.get("title") or "")[:80]
            if not other:
                continue
            if abs(len(other) - len(key)) > 24:
                continue
            ratio = difflib.SequenceMatcher(None, key, other).ratio()
            if ratio > best_ratio:
                best, best_ratio = cand, ratio
        return best if best_ratio >= 0.88 else None

    def search(self, query: str, limit: int = 20, include_stale: bool = False) -> list[dict]:
        """Search the library. Multiple space-separated terms are ANDed.

        Phrase-matching the whole query would require the terms to appear next to
        each other in that order, so "tailscale 互信" found nothing even though
        the entry contains both words.
        """
        terms = [t for t in re.split(r"\s+", (query or "").strip()) if t]
        if not terms:
            return []
        con = self._conn()
        try:
            where_status = "" if include_stale else " AND e.status='active'"
            if self.has_fts:
                phrases = ['"' + cjk_segment(t).replace('"', "") + '"' for t in terms]
                for joiner in (" AND ", " OR "):
                    try:
                        rows = con.execute(
                            f"""SELECT e.* FROM entries_fts f JOIN entries e ON e.id=f.rowid
                                WHERE entries_fts MATCH ?{where_status}
                                ORDER BY rank LIMIT ?""",
                            (joiner.join(phrases), limit),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        rows = []
                    if rows:
                        return [dict(r) for r in rows]
                # AND found nothing, OR found nothing → fall through to LIKE
            clause = " AND ".join("(lower(search_blob) LIKE ? OR lower(title) LIKE ?)" for _ in terms)
            params: list = []
            for term in terms:
                # search_blob stores per-character CJK tokens; search the segmented
                # form too or the fallback only ever matches the title.
                params += [f"%{cjk_segment(term).lower()}%", f"%{term.lower()}%"]
            rows = con.execute(
                f"SELECT * FROM entries e WHERE {clause}{where_status} ORDER BY quality DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def all_entries(self, include_stale: bool = False) -> list[dict]:
        con = self._conn()
        try:
            sql = "SELECT * FROM entries" + ("" if include_stale else " WHERE status='active'")
            rows = con.execute(sql + " ORDER BY quality DESC, domain").fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def entry_stats(self) -> dict:
        con = self._conn()
        try:
            total = con.execute("SELECT COUNT(*) c FROM entries").fetchone()["c"]
            active = con.execute("SELECT COUNT(*) c FROM entries WHERE status='active'").fetchone()["c"]
            refined = con.execute("SELECT COUNT(*) c FROM entries WHERE refined=1").fetchone()["c"]
        finally:
            con.close()
        return {"total": total, "active": active, "refined": refined,
                "stale": max(0, total - active)}

    def known_hashes(self) -> set[str]:
        con = self._conn()
        try:
            return {r["hash"] for r in con.execute("SELECT hash FROM entries").fetchall()}
        finally:
            con.close()

    # -------------------------------------------------------------------- skips
    def mark_skip(self, hashes) -> None:
        """Remember blocks the model judged "not an incident".

        Without this they are re-sent on every run, which costs calls and makes
        the library size (and health score) jitter by a couple of entries each
        time — indistinguishable from real drift.
        """
        hashes = [(h,) + (today(),) for h in hashes]
        if not hashes:
            return
        con = self._conn()
        try:
            con.executemany("INSERT OR REPLACE INTO skips(hash, ts) VALUES(?,?)", hashes)
            con.commit()
        finally:
            con.close()

    def skipped_hashes(self) -> set[str]:
        con = self._conn()
        try:
            return {r["hash"] for r in con.execute("SELECT hash FROM skips").fetchall()}
        finally:
            con.close()

    def clear_skips(self) -> int:
        con = self._conn()
        try:
            cur = con.execute("DELETE FROM skips")
            con.commit()
            return cur.rowcount or 0
        finally:
            con.close()
