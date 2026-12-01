"""Runtime settings: CLI flag > environment > config file > built-in defaults.

Why a config file at all: the CLIs grew to ~25 flags, and the useful ones are
stable per machine (gateway URL, preferred refine model, state location). Making
people retype them is how tools stop being used.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

try:  # Python 3.11+
    import tomllib as _toml
except Exception:  # pragma: no cover - keeps 3.9/3.10 usable
    _toml = None

ENV_PREFIX = "LLMTOOLS_"

DEFAULTS = {
    "base_url": "http://127.0.0.1:20128/v1",
    "timeout": 45,
    "workers": 3,
    "refine_model": "yun/u2-flash",
    # A gateway combo is the best fallback: it already fails over between members,
    # so one dead upstream does not turn into a failed rewrite. The single model
    # after it covers machines where no combo exists.
    "refine_fallback": "local-free-v2,7niu/qiniu/conatus-free,nvidia/nvidia/nemotron-3.5-lightning-30b-a3b",
}

CONFIG_CANDIDATES = (
    Path.home() / ".llmtools" / "config.toml",
    Path("llmtools.toml"),
    Path("./ai-tools/llmtools.toml"),
)


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(Path.home()))


def router_db_path() -> Path:
    """Location of the 9router SQLite database (read-only access)."""
    override = os.environ.get(f"{ENV_PREFIX}ROUTER_DB")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "9router" / "db" / "data.sqlite"
    return _home() / ".9router" / "db" / "data.sqlite"


def state_db_path() -> Path:
    override = os.environ.get(f"{ENV_PREFIX}STATE")
    if override:
        return Path(override)
    return _home() / ".llmtools" / "state.db"


def load_config_file(path: Path | None = None) -> dict:
    """Read a TOML config. Returns {} when absent or unreadable — never raises.

    A broken config file must not brick the tool; the CLI still works on flags.
    """
    if _toml is None:
        return {}
    candidates = [path] if path else list(CONFIG_CANDIDATES)
    for cand in candidates:
        try:
            if cand and cand.exists():
                with open(cand, "rb") as fh:
                    data = _toml.load(fh)
                if isinstance(data, dict):
                    return data.get("llmtools", data) or {}
        except Exception:
            continue
    return {}


def key_from_router_db(path: Path | None = None) -> str:
    """Read the first active API key from the local 9router database."""
    db = Path(path) if path else router_db_path()
    if not db.exists():
        return ""
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        try:
            row = con.execute(
                "select key from apiKeys where isActive=1 order by createdAt limit 1"
            ).fetchone()
        finally:
            con.close()
        return row[0] if row and row[0] else ""
    except Exception:
        return ""


def _as_int(value, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


@dataclass
class Settings:
    base_url: str = DEFAULTS["base_url"]
    api_key: str = field(default="", repr=False)
    timeout: int = DEFAULTS["timeout"]
    workers: int = DEFAULTS["workers"]
    refine_model: str = DEFAULTS["refine_model"]
    refine_fallback: str = DEFAULTS["refine_fallback"]
    state_db: Path = field(default_factory=state_db_path)
    router_db: Path = field(default_factory=router_db_path)
    config_path: Path | None = None

    @classmethod
    def load(cls, cli: dict | None = None, config_path: Path | None = None) -> "Settings":
        cli = {k: v for k, v in (cli or {}).items() if v not in (None, "")}
        file_cfg = load_config_file(config_path)
        merged = dict(DEFAULTS)
        for key in DEFAULTS:
            # Precedence is lowest-to-highest in this order. Applying the file
            # after the environment (the previous order) made a stale
            # llmtools.toml silently beat `LLMTOOLS_BASE_URL`, which is the one
            # thing developers change to point at a different gateway.
            if key in file_cfg and isinstance(file_cfg[key], (str, int, float)):
                merged[key] = file_cfg[key]
            env_val = os.environ.get(f"{ENV_PREFIX}{key.upper()}")
            if env_val not in (None, ""):
                merged[key] = env_val
            if key in cli:
                merged[key] = cli[key]

        api_key = (
            cli.get("api_key")
            or os.environ.get(f"{ENV_PREFIX}API_KEY")
            or os.environ.get("MODEL_CHECKUP_API_KEY")
            or key_from_router_db()
        )
        return cls(
            base_url=str(merged["base_url"]),
            api_key=api_key,
            timeout=_as_int(merged["timeout"], DEFAULTS["timeout"]),
            workers=max(1, _as_int(merged["workers"], DEFAULTS["workers"])),
            refine_model=str(merged["refine_model"]),
            refine_fallback=str(merged["refine_fallback"]),
            state_db=state_db_path(),
            router_db=router_db_path(),
            config_path=config_path,
        )
