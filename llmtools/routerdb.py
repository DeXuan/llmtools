"""Read/write access to the 9router SQLite database.

Kept separate from the HTTP client because it is a different failure domain: the
gateway can be up while the database is locked, or the database can be present on
a machine whose gateway runs elsewhere.

Safety rules baked in here (learned the hard way):
  * reads use ``mode=ro`` so a probe run can never corrupt the live config
  * any write backs up first via SQLite's backup API (consistent under WAL)
  * the default write path refuses to overwrite an existing combo
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from pathlib import Path


class ComboStore:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)

    def available(self) -> bool:
        return self.path.exists()

    def _ro(self):
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)

    def names(self) -> list[str]:
        if not self.available():
            return []
        try:
            con = self._ro()
            try:
                return [r[0] for r in con.execute("select name from combos order by name")]
            finally:
                con.close()
        except Exception:
            return []

    def get(self, name: str) -> list[str]:
        if not self.available():
            return []
        try:
            con = self._ro()
            try:
                row = con.execute("select models from combos where name=? limit 1", (name,)).fetchone()
            finally:
                con.close()
            if not row or not row[0]:
                return []
            data = json.loads(row[0])
            return [m for m in data if isinstance(m, str)] if isinstance(data, list) else []
        except Exception:
            return []

    def backup(self, tag: str = "llmtools") -> Path:
        # Microseconds, not seconds: two rebuilds inside the same second would
        # otherwise write the second backup over the first.
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dst = self.path.with_name(f"{self.path.name}.bak-{tag}-{stamp}")
        src = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)
        out = sqlite3.connect(str(dst))
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()
        return dst

    def put(self, name: str, models: list[str], overwrite: bool = False,
            dry_run: bool = False, tag: str = "llmtools-rebuild") -> dict:
        info = {"combo": name, "count": len(models), "models": list(models),
                "backup": "", "action": "", "existing": None, "plan": "",
                "ts": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        if not models:
            info["action"] = "skipped: no usable model"
            return info
        # Availability comes before dry_run: a rehearsal against a database that
        # is not there should say "not found", not "dry-run".
        if not self.available():
            info["action"] = f"skipped: db not found ({self.path})"
            return info

        if dry_run:
            existing = self.get(name)
            info["action"] = "dry-run"
            info["existing"] = existing or None
            if existing and not overwrite:
                info["plan"] = "skip (combo exists, needs --overwrite-combo)"
            elif existing:
                info["plan"] = f"update ({len(existing)} -> {len(models)} models)"
            else:
                info["plan"] = f"create ({len(models)} models)"
            return info

        con = sqlite3.connect(str(self.path), timeout=15)
        try:
            try:
                row = con.execute("select id, models from combos where name=? limit 1", (name,)).fetchone()
            except sqlite3.OperationalError as exc:
                # A 9router db on a machine where no combo was ever created has no
                # `combos` table; that is a schema fact, not a crash.
                info["action"] = f"skipped: no combos table in {self.path.name} ({exc})"
                return info
            if row and not overwrite:
                info["action"] = "skipped: combo exists (use --overwrite-combo)"
                try:
                    info["existing"] = json.loads(row[1]) if row[1] else []
                except Exception:
                    info["existing"] = []
                return info
            info["backup"] = str(self.backup(tag))
            stamp = dt.datetime.now().isoformat(timespec="microseconds")
            payload = json.dumps(info["models"], ensure_ascii=False)
            if row:
                con.execute("update combos set models=?, updatedAt=? where id=?", (payload, stamp, row[0]))
                info["action"] = "updated"
            else:
                con.execute(
                    "insert into combos (id, name, kind, models, createdAt, updatedAt) values (?,?,?,?,?,?)",
                    (str(uuid.uuid4()), name, None, payload, stamp, stamp),
                )
                info["action"] = "created"
            con.commit()
        finally:
            con.close()
        return info
