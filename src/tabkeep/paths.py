"""XDG-aware filesystem paths used by tabkeep.

Conventions follow the XDG Base Directory Specification:
- $XDG_STATE_HOME/tabkeep/        (default ~/.local/state/tabkeep) — state files
- $XDG_CONFIG_HOME/tabkeep/        (default ~/.config/tabkeep)    — config
- $XDG_DATA_HOME/tabkeep/          (default ~/.local/share/tabkeep) — runtime data
"""

from __future__ import annotations

import os
from pathlib import Path

_APP = "tabkeep"


def _xdg(env: str, default: Path) -> Path:
    raw = os.environ.get(env)
    return Path(raw).expanduser() if raw else default


def state_dir() -> Path:
    """Per-user mutable state (most recent snapshot, history)."""
    return _xdg("XDG_STATE_HOME", Path.home() / ".local/state") / _APP


def config_dir() -> Path:
    """Per-user config (user overrides, adapter settings)."""
    return _xdg("XDG_CONFIG_HOME", Path.home() / ".config") / _APP


def data_dir() -> Path:
    """Per-user runtime data (caches, log)."""
    return _xdg("XDG_DATA_HOME", Path.home() / ".local/share") / _APP


def state_file() -> Path:
    """Latest snapshot — atomic-written by snapshot(), read by restore()."""
    return state_dir() / "state.json"


def history_dir() -> Path:
    """Time-stamped snapshots, one per save. Useful for diff/undo."""
    return state_dir() / "history"


def ensure_dirs() -> None:
    for d in (state_dir(), config_dir(), data_dir(), history_dir()):
        d.mkdir(parents=True, exist_ok=True)
