"""Combo store: read, create, refuse-to-clobber, backup."""
from __future__ import annotations

import json
import sqlite3

from llmtools.routerdb import ComboStore


def _rows(path):
    con = sqlite3.connect(path)
    try:
        return {r[0]: json.loads(r[1]) for r in con.execute("select name, models from combos")}
    finally:
        con.close()


def test_missing_db_is_handled(combo_db, tmp_path):
    store = ComboStore(tmp_path / "nope.sqlite")
    assert store.available() is False
    assert store.get("x") == []
    assert store.put("x", ["a"])["action"].startswith("skipped")


def test_create_new_combo(combo_db):
    store = ComboStore(combo_db)
    info = store.put("v2", ["ok/a", "ok/b"])
    assert info["action"] == "created"
    assert info["count"] == 2
    assert _rows(combo_db)["v2"] == ["ok/a", "ok/b"]


def test_refuses_to_overwrite_by_default(combo_db):
    store = ComboStore(combo_db)
    store.put("v2", ["ok/a"])
    info = store.put("v2", ["ok/b"])
    assert info["action"].startswith("skipped")
    assert info["existing"] == ["ok/a"]
    assert _rows(combo_db)["v2"] == ["ok/a"]


def test_overwrite_replaces_members(combo_db):
    store = ComboStore(combo_db)
    store.put("v2", ["ok/a"])
    info = store.put("v2", ["ok/b", "ok/c"], overwrite=True)
    assert info["action"] == "updated"
    assert _rows(combo_db)["v2"] == ["ok/b", "ok/c"]


def test_write_creates_backup_first(combo_db):
    store = ComboStore(combo_db)
    info = store.put("v2", ["ok/a"])
    assert info["backup"].endswith(".sqlite") is False
    assert "bak-" in info["backup"]
    from pathlib import Path
    assert Path(info["backup"]).exists()


def test_dry_run_touches_nothing(combo_db):
    store = ComboStore(combo_db)
    info = store.put("ghost", ["ok/a"], dry_run=True)
    assert info["action"] == "dry-run"
    assert "ghost" not in _rows(combo_db)


def test_empty_model_list_is_refused(combo_db):
    store = ComboStore(combo_db)
    assert store.put("v2", [])["action"].startswith("skipped")
    assert "v2" not in _rows(combo_db)


def test_names_and_get(combo_db):
    store = ComboStore(combo_db)
    store.put("a", ["m1"])
    store.put("b", ["m2"])
    assert store.names() == ["a", "b"]
    assert store.get("b") == ["m2"]
    assert store.get("missing") == []
