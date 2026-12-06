"""Configuration and local submission state persistence."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_URL = "https://www.goldbach.tech"


def config_dir() -> Path:
    """Return and ensure the user config directory for goldbach-v3."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    d = base / "goldbach-v3"
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_dir() -> Path:
    """Return and ensure the user state directory for goldbach-v3."""
    base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    d = base / "goldbach-v3"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_config() -> dict[str, Any]:
    """Load persisted JSON config, returning an empty dict on missing or corrupt files."""
    p = config_dir() / "config.json"
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_config(cfg: dict[str, Any]) -> Path:
    """Persist config JSON with restrictive permissions where supported."""
    p = config_dir() / "config.json"
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def record_local_submission(entry: dict[str, Any]) -> None:
    """Append a submission record to local JSONL history."""
    p = state_dir() / "submissions.jsonl"
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
