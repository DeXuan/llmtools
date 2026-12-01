"""Settings resolution: the order of precedence is a contract, not a detail.

If the file silently beats the environment, `LLMTOOLS_BASE_URL=... python
model_checkup.py` keeps probing the old gateway and every result is wrong while
nothing looks broken.
"""
from __future__ import annotations

import pytest

from llmtools.config import DEFAULTS, Settings, load_config_file, state_db_path


@pytest.fixture()
def clean_env(monkeypatch):
    for key in ("BASE_URL", "TIMEOUT", "WORKERS", "REFINE_MODEL", "API_KEY", "STATE", "ROUTER_DB"):
        monkeypatch.delenv(f"LLMTOOLS_{key}", raising=False)
    monkeypatch.delenv("MODEL_CHECKUP_API_KEY", raising=False)
    return monkeypatch


def test_defaults_when_nothing_is_set(clean_env, tmp_path):
    settings = Settings.load({}, config_path=tmp_path / "absent.toml")
    assert settings.base_url == DEFAULTS["base_url"]
    assert settings.timeout == DEFAULTS["timeout"]


def test_env_overrides_config_file(clean_env, tmp_path):
    cfg = tmp_path / "llmtools.toml"
    cfg.write_text('[llmtools]\nbase_url = "http://file/v1"\ntimeout = 11\n', encoding="utf-8")
    clean_env.setenv("LLMTOOLS_BASE_URL", "http://env/v1")

    settings = Settings.load({}, config_path=cfg)
    # The file wins for keys the env does not set; the env wins where both exist.
    assert settings.base_url == "http://env/v1"
    assert settings.timeout == 11


def test_cli_overrides_env_and_file(clean_env, tmp_path):
    cfg = tmp_path / "llmtools.toml"
    cfg.write_text('[llmtools]\nbase_url = "http://file/v1"\n', encoding="utf-8")
    clean_env.setenv("LLMTOOLS_BASE_URL", "http://env/v1")

    settings = Settings.load({"base_url": "http://cli/v1"}, config_path=cfg)
    assert settings.base_url == "http://cli/v1"


def test_blank_cli_values_do_not_erase_lower_layers(clean_env, tmp_path):
    cfg = tmp_path / "llmtools.toml"
    cfg.write_text('[llmtools]\nbase_url = "http://file/v1"\n', encoding="utf-8")
    settings = Settings.load({"base_url": "", "timeout": None}, config_path=cfg)
    assert settings.base_url == "http://file/v1"


def test_top_level_toml_keys_are_accepted(clean_env, tmp_path):
    """A config without the [llmtools] table must still work."""
    cfg = tmp_path / "llmtools.toml"
    cfg.write_text('base_url = "http://plain/v1"\n', encoding="utf-8")
    assert load_config_file(cfg)["base_url"] == "http://plain/v1"


def test_broken_toml_never_raises(clean_env, tmp_path):
    cfg = tmp_path / "llmtools.toml"
    cfg.write_text("this is not [ valid toml", encoding="utf-8")
    assert load_config_file(cfg) == {}
    # ...and the CLI still works on defaults.
    assert Settings.load({}, config_path=cfg).base_url == DEFAULTS["base_url"]


def test_non_numeric_timeout_falls_back_instead_of_crashing(clean_env, tmp_path):
    cfg = tmp_path / "llmtools.toml"
    cfg.write_text('[llmtools]\ntimeout = "not-a-number"\nworkers = "2"\n', encoding="utf-8")
    settings = Settings.load({}, config_path=cfg)
    assert settings.timeout == DEFAULTS["timeout"]
    assert settings.workers == 2


def test_workers_is_never_below_one(clean_env, tmp_path):
    settings = Settings.load({"workers": 0}, config_path=tmp_path / "absent.toml")
    assert settings.timeout >= 1
    assert Settings.load({"workers": -5}, config_path=tmp_path / "absent.toml").workers == 1


def test_state_db_env_override(clean_env, tmp_path):
    clean_env.setenv("LLMTOOLS_STATE", str(tmp_path / "custom.db"))
    assert state_db_path() == tmp_path / "custom.db"


def test_api_key_precedence(clean_env, tmp_path, monkeypatch):
    import llmtools.config as cfg
    monkeypatch.setattr(cfg, "key_from_router_db", lambda *a, **k: "from-db")

    assert Settings.load({}, config_path=tmp_path / "absent.toml").api_key == "from-db"
    clean_env.setenv("MODEL_CHECKUP_API_KEY", "from-legacy-env")
    assert Settings.load({}, config_path=tmp_path / "absent.toml").api_key == "from-legacy-env"
    clean_env.setenv("LLMTOOLS_API_KEY", "from-env")
    assert Settings.load({}, config_path=tmp_path / "absent.toml").api_key == "from-env"
    assert Settings.load({"api_key": "from-cli"}, config_path=tmp_path / "absent.toml").api_key == "from-cli"
