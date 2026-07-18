"""Intent detectors — one per tool that has resumable sessions.

Each detector answers the same question: "given a tab whose shell is at
PID X with CWD Y, is <my tool> running under that shell, and if so what
is its session ID + replay command?"

Detection has two phases:
  1. Process walk — is the tool's process a descendant of the shell?
     We walk /proc from shell_pid, looking for a process whose comm
     (or argv0) matches our tool. This is fast and avoids race conditions
     with stale session files.
  2. Session lookup — once we know the tool is running, look up the
     actual session ID from the tool's own storage (JSONL / SQLite /
     whatever). We pick the most recently touched session in the CWD's
     project directory.

All detectors share the same interface so they're pluggable in the
snapshot pipeline.
"""

from __future__ import annotations

import json
import os
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Protocol


# -- Base protocol (matches snapshot.IntentDetector) --------------------

class _ProcLike(Protocol):
    def info(self, pid: int) -> object | None: ...
    def children(self, pid: int) -> list[int]: ...


class _InfoLike(Protocol):
    cwd: str
    comm: str
    cmdline: list[str]
    ppid: int


# Result type returned by detect(): a plain dict that snapshot.py
# converts into an Intent.
IntentDict = dict


# -- Path helpers --------------------------------------------------------

def encode_cwd_for_path(cwd: str) -> str:
    """Encode a CWD the way Claude Code names project dirs.

    Every `/` → `-` (the leading `/` gives the leading dash):
        /home/rsx/projx → -home-rsx-projx
    """
    return cwd.replace("/", "-")


def encode_cwd_pi(cwd: str) -> str:
    """Encode a CWD the way pi names session dirs.

    Observed on disk: extra leading dash and double trailing dash:
        /home/rsx/Desktop/homn → --home-rsx-Desktop-homn--
    """
    return f"-{cwd.replace('/', '-')}--"


def descendants_of(pid: int, proc: _ProcLike, *,
                   max_depth: int = 8) -> list[int]:
    """BFS over /proc, return all descendant PIDs (not including `pid`)."""
    out: list[int] = []
    seen: set[int] = {pid}
    frontier = [pid]
    for _ in range(max_depth):
        next_frontier: list[int] = []
        for p in frontier:
            for c in proc.children(p):
                if c in seen:
                    continue
                seen.add(c)
                out.append(c)
                next_frontier.append(c)
        if not next_frontier:
            break
        frontier = next_frontier
    return out


def comm_of(pid: int, proc: _ProcLike) -> str:
    info = proc.info(pid)
    return info.comm if info else ""


def argv0_of(pid: int, proc: _ProcLike) -> str:
    info = proc.info(pid)
    if not info or not info.cmdline:
        return ""
    return Path(info.cmdline[0]).name  # basename only


# -- ABC -----------------------------------------------------------------

class IntentDetector(ABC):
    """Base class. Subclasses set `kind` and `process_names` and either
    implement `_lookup_session` or override `detect()` entirely."""

    #: kind tag written into Intent.kind
    kind: str = ""

    #: comm / argv0 names that identify this tool's process
    process_names: tuple[str, ...] = ()

    def _lookup_session(self, cwd: str, tool_pid: int) -> tuple[str, str] | None:
        """Return (session_id, replay_command) or None. Override in subclasses
        that need a session lookup. Default returns None."""
        return None

    def detect(self, *, shell_pid: int, cwd: str, proc: _ProcLike) -> IntentDict | None:
        for pid in descendants_of(shell_pid, proc):
            name = comm_of(pid, proc) or argv0_of(pid, proc)
            if name in self.process_names:
                session = self._lookup_session(cwd, pid)
                if session:
                    sid, replay = session
                    return {
                        "kind": self.kind,
                        "session_id": sid,
                        "replay": replay,
                    }
        return None


# -- Claude Code ---------------------------------------------------------

class ClaudeCodeDetector(IntentDetector):
    """Detect Claude Code (`claude` CLI) running in a tab.

    Storage layout:
        ~/.claude/projects/<encoded-cwd>/<uuid>.jsonl
    where <encoded-cwd> = CWD with every `/` replaced by `-` (no
    trailing dash — the dir name has the natural leading dash from
    the leading `/`, but no trailing one).

    To pick the "right" session, we pick the most recently *modified*
    JSONL in the CWD's project dir. This matches Claude Code's own
    "most recent in current directory" behavior of `-c` / `--continue`.
    """

    kind = "claude"
    process_names = ("claude", "node")  # node wrapper for older versions

    def __init__(self, *, claude_home: Path | None = None):
        self.claude_home = claude_home or Path.home() / ".claude"

    def _project_dir(self, cwd: str) -> Path:
        return self.claude_home / "projects" / encode_cwd_for_path(cwd)

    def _lookup_session(self, cwd: str, tool_pid: int) -> tuple[str, str] | None:
        proj = self._project_dir(cwd)
        if not proj.is_dir():
            return None
        # Pick the JSONL with the largest mtime (most recent activity)
        candidates = list(proj.glob("*.jsonl"))
        if not candidates:
            return None
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        latest = candidates[0]
        sid = latest.stem  # filename without .jsonl extension
        if not _looks_like_uuid(sid):
            return None
        return sid, f"claude --resume {sid}"


# -- opencode ------------------------------------------------------------

class OpencodeDetector(IntentDetector):
    """Detect opencode running in a tab.

    Storage: SQLite at ~/.local/share/opencode/opencode.db.
    We query for the most-recent session whose `directory` matches the
    tab's CWD. (We don't bother reading the messages — we just need the
    session id.)

    Listing: `opencode session list --format json` works too, but
    parsing the DB is faster and doesn't shell out.
    """

    kind = "opencode"
    process_names = ("opencode",)

    #: Matches ses_<26 char base62>
    _SES_RE = re.compile(r"^ses_[A-Za-z0-9]{20,40}$")

    def __init__(self, *, opencode_home: Path | None = None,
                 sqlite_path: Path | None = None):
        self.opencode_home = opencode_home or Path.home() / ".local/share/opencode"
        self.sqlite_path = sqlite_path or (self.opencode_home / "opencode.db")

    def _lookup_session(self, cwd: str, tool_pid: int) -> tuple[str, str] | None:
        if not self.sqlite_path.is_file():
            return None
        try:
            import sqlite3
        except ImportError:
            return None
        try:
            with sqlite3.connect(str(self.sqlite_path)) as conn:
                # Newest session for this directory
                row = conn.execute(
                    "SELECT id FROM session WHERE directory = ? "
                    "ORDER BY time_updated DESC LIMIT 1",
                    (cwd,),
                ).fetchone()
        except Exception:
            return None
        if not row:
            return None
        sid = row[0]
        if not self._SES_RE.match(sid):
            return None
        return sid, f"opencode -s {sid}"


# -- pi ------------------------------------------------------------------

class PiDetector(IntentDetector):
    """Detect `pi` (the AI coding assistant) running in a tab.

    Storage: ~/.pi/agent/sessions/<encoded-cwd>/<timestamp>_<uuid>.jsonl
    The dir name encodes CWD with an extra leading dash and a double
    trailing dash: /home/rsx/Desktop/homn → --home-rsx-Desktop-homn--
    """

    kind = "pi"
    process_names = ("pi", "node")

    def __init__(self, *, pi_home: Path | None = None):
        self.pi_home = pi_home or Path.home() / ".pi"

    def _project_dir(self, cwd: str) -> Path:
        return self.pi_home / "agent" / "sessions" / encode_cwd_pi(cwd)

    def _lookup_session(self, cwd: str, tool_pid: int) -> tuple[str, str] | None:
        proj = self._project_dir(cwd)
        if not proj.is_dir():
            return None
        candidates = list(proj.glob("*_*.jsonl"))
        if not candidates:
            return None
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        latest = candidates[0]
        # Filename: "<iso8601-timestamp>_<uuid>.jsonl"
        # We just want the UUID-ish portion at the end.
        stem = latest.stem
        if "_" not in stem:
            return None
        sid = stem.rsplit("_", 1)[-1]
        if not _looks_like_uuid(sid):
            return None
        # `pi --resume` is an interactive picker; `--session <id>` is exact
        return sid, f"pi --session {sid}"


# -- Generic fallback ---------------------------------------------------

class RawCommandDetector(IntentDetector):
    """Last-resort: capture the foreground command line for replay.

    This doesn't restore sessions, but it lets restore.py at least replay
    a sensible command in a tab where no known tool was detected (e.g.
    `npm run dev`, `python manage.py runserver`, `htop`).

    Disabled by default — re-running arbitrary commands is dangerous.
    Enable explicitly via config or `--enable-raw` flag.
    """

    kind = "raw"
    process_names = ()  # empty: matched manually

    def __init__(self, *, allowed: tuple[str, ...] = ("npm", "pnpm", "yarn",
                                                       "cargo", "go",
                                                       "python", "node",
                                                       "ruby", "make")):
        self.allowed = allowed

    def detect(self, *, shell_pid: int, cwd: str, proc: _ProcLike) -> IntentDict | None:
        for pid in descendants_of(shell_pid, proc):
            info = proc.info(pid)
            if not info or not info.cmdline:
                continue
            prog = Path(info.cmdline[0]).name
            if prog in self.allowed:
                cmd = " ".join(info.cmdline)
                return {"kind": "raw", "session_id": "", "replay": cmd}
        return None


# -- Utils ---------------------------------------------------------------

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _looks_like_uuid(s: str) -> bool:
    return bool(_UUID_RE.match(s))


# -- Default registry ---------------------------------------------------

def default_detectors(*, claude: bool = True, opencode: bool = True,
                       pi: bool = True, raw: bool = False) -> list[IntentDetector]:
    """Return the standard detector list. Order matters — first match wins."""
    out: list[IntentDetector] = []
    if claude:
        out.append(ClaudeCodeDetector())
    if opencode:
        out.append(OpencodeDetector())
    if pi:
        out.append(PiDetector())
    if raw:
        out.append(RawCommandDetector())
    return out
