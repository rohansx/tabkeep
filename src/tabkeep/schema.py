"""tabkeep snapshot/state schema.

This module is the single source of truth for what we persist. It contains
no I/O — pure data classes that can be serialized to JSON via `to_dict` /
`from_dict`. Keeping I/O out of the schema lets us test it without touching
the filesystem and lets us evolve the wire format independently from the
in-memory representation.

Schema (v1)
-----------
::

    {
      "version": 1,
      "saved_at": "2026-07-18T12:34:56+00:00",
      "trigger": "manual|timer|logout",
      "host": "machine",
      "windows": [
        {
          "terminal": "konsole",          // app_id / WM_CLASS
          "terminal_pid": 12345,
          "kwin_handle": "0x1a00001",     // opaque id for geometry
          "geometry": {"x": 0, "y": 0, "w": 1200, "h": 800,
                       "desktop": 0, "activity": "default"},
          "tabs": [
            {
              "title": "claude-projx",
              "cwd": "/home/user/projx",
              "shell_pid": 67890,
              "profile": "Breeze",
              "intent": {
                "kind": "claude",
                "session_id": "86932e32-b6af-4ae8-94b2-3dd8d44e431a",
                "replay": "claude -r 86932e32-b6af-4ae8-94b2-3dd8d44e431a",
                "extra": {...}             // tool-specific
              }
            }
          ]
        }
      ]
    }
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Literal
from datetime import datetime, timezone


# -- Geometry -------------------------------------------------------------

@dataclass(frozen=True)
class Geometry:
    """Window placement on screen."""

    x: int
    y: int
    w: int
    h: int
    desktop: int = 0
    activity: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Geometry":
        return cls(
            x=int(d["x"]),
            y=int(d["y"]),
            w=int(d["w"]),
            h=int(d["h"]),
            desktop=int(d.get("desktop", 0)),
            activity=str(d.get("activity", "")),
        )


# -- Intent ---------------------------------------------------------------

IntentKind = Literal["claude", "opencode", "pi", "raw", "none"]


@dataclass(frozen=True)
class Intent:
    """What was happening in a tab — enough to recreate it on restore.

    `kind` picks which tool's resume semantics apply. `session_id` is the
    per-tool identifier (Claude's UUID, opencode's ses_*, pi's id). `replay`
    is the exact argv (without cd) that re-launches the tool in that
    session. `extra` holds anything tool-specific that future restore logic
    might want (model, working mode, etc).
    """

    kind: IntentKind
    session_id: str = ""
    replay: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind}
        if self.session_id:
            d["session_id"] = self.session_id
        if self.replay:
            d["replay"] = self.replay
        if self.extra:
            d["extra"] = self.extra
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Intent":
        return cls(
            kind=d["kind"],
            session_id=str(d.get("session_id", "")),
            replay=str(d.get("replay", "")),
            extra=dict(d.get("extra", {})),
        )

    @classmethod
    def none(cls) -> "Intent":
        return cls(kind="none")


# -- Tab ------------------------------------------------------------------

@dataclass(frozen=True)
class Tab:
    """One tab inside one window."""

    title: str
    cwd: str
    shell_pid: int = 0
    profile: str = ""
    intent: Intent = field(default_factory=Intent.none)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "cwd": self.cwd,
            "shell_pid": self.shell_pid,
            "profile": self.profile,
            "intent": self.intent.to_dict(),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Tab":
        return cls(
            title=str(d.get("title", "")),
            cwd=str(d["cwd"]),
            shell_pid=int(d.get("shell_pid", 0)),
            profile=str(d.get("profile", "")),
            intent=Intent.from_dict(d.get("intent", {"kind": "none"})),
        )


# -- Window ---------------------------------------------------------------

@dataclass(frozen=True)
class Window:
    """One top-level terminal window (which may contain many tabs)."""

    terminal: str                  # "konsole", "kitty", "ghostty", "alacritty"...
    terminal_pid: int = 0
    kwin_handle: str = ""          # opaque KWin window id ("0x1a00001")
    geometry: Geometry | None = None
    tabs: tuple[Tab, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "terminal": self.terminal,
            "terminal_pid": self.terminal_pid,
            "kwin_handle": self.kwin_handle,
            "geometry": self.geometry.to_dict() if self.geometry else None,
            "tabs": [t.to_dict() for t in self.tabs],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Window":
        geom_d = d.get("geometry")
        return cls(
            terminal=str(d["terminal"]),
            terminal_pid=int(d.get("terminal_pid", 0)),
            kwin_handle=str(d.get("kwin_handle", "")),
            geometry=Geometry.from_dict(geom_d) if geom_d else None,
            tabs=tuple(Tab.from_dict(t) for t in d.get("tabs", [])),
        )


# -- Top-level State ------------------------------------------------------

TriggerKind = Literal["manual", "timer", "logout", "crash"]


@dataclass(frozen=True)
class State:
    """Top-level persisted snapshot."""

    version: int = 1
    saved_at: str = ""
    trigger: TriggerKind = "manual"
    host: str = ""
    windows: tuple[Window, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "saved_at": self.saved_at,
            "trigger": self.trigger,
            "host": self.host,
            "windows": [w.to_dict() for w in self.windows],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "State":
        return cls(
            version=int(d.get("version", 1)),
            saved_at=str(d.get("saved_at", "")),
            trigger=d.get("trigger", "manual"),
            host=str(d.get("host", "")),
            windows=tuple(Window.from_dict(w) for w in d.get("windows", [])),
        )

    @classmethod
    def now(cls, trigger: TriggerKind, host: str = "",
            windows: tuple[Window, ...] = ()) -> "State":
        return cls(
            version=1,
            saved_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            trigger=trigger,
            host=host,
            windows=windows,
        )
