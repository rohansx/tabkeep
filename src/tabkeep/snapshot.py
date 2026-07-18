"""Snapshot pipeline: KWin + Konsole DBus + /proc + intent detectors -> State.

This module composes the four external sources into a single State object:

    KWin         → which windows exist, their geometry, app_id, pid
    /proc        → shell child PIDs, their cwd, command line
    Konsole DBus → per-konsole-pid tab list (title, cwd, session_pid)
    Intent       → per-tab: is `claude`, `opencode`, `pi`, ... running?
                   if so, what's its session id?

Everything is injectable. Production callers use real implementations
(`real_kwin`, `real_proc`, ...). Tests pass fakes (see conftest.py).

Adding new terminals
--------------------
Add the app_id to TERMINAL_APP_IDS. If the terminal exposes its tabs via
DBus or another IPC, register a per-terminal `_collect_tabs_*` adapter.
Otherwise we fall back to "one tab per shell child of the terminal PID"
which works for ghostty/alacritty/foot.
"""

from __future__ import annotations

from typing import Protocol

from .schema import (
    State, Window, Tab, Geometry, Intent,
    TriggerKind,
)


# -- App IDs we consider "terminals" -----------------------------------

# Lowercase by convention. Wayland app_id values for common terminals:
#   konsole → "konsole"
#   kitty → "kitty"
#   ghostty → "ghostty"
#   alacritty → "Alacritty"
#   foot → "foot"
#   wezterm → "org.wezfurlong.wezterm"
#   gnome-terminal → "gnome-terminal" or "gnome-terminal-server"
#   tilix → "tilix"
#
# On X11 we use WM_CLASS which often matches these too. We lowercase before
# comparing so we don't have to enumerate every casing variant.
TERMINAL_APP_IDS: frozenset[str] = frozenset({
    "konsole",
    "kitty",
    "ghostty",
    "alacritty",
    "foot",
    "wezterm",
    "gnome-terminal",
    "gnome-terminal-server",
    "tilix",
    "org.wezfurlong.wezterm",
})


# -- Protocols for injectable sources ---------------------------------

class ProcSource(Protocol):
    def info(self, pid: int) -> "ProcInfo | None": ...
    def children(self, pid: int) -> list[int]: ...


class ProcInfo(Protocol):
    cwd: str
    comm: str
    cmdline: list[str]
    ppid: int


class KWinSource(Protocol):
    def list_windows(self) -> list["KWinWindow"]: ...


class KWinWindow(Protocol):
    handle: str
    app_id: str
    pid: int
    geometry: tuple[int, int, int, int]  # (x, y, w, h)
    desktop: int
    activity: str


class KonsoleDBus(Protocol):
    def list_tabs(self, window: "KWinWindow") -> list["KonsoleTab"]: ...


class KonsoleTab(Protocol):
    title: str
    cwd: str
    session_pid: int


class IntentDetector(Protocol):
    def detect(self, *, shell_pid: int, cwd: str, proc: ProcSource) -> dict | None: ...


# -- Public API --------------------------------------------------------

def snapshot(
    *,
    kwin: KWinSource,
    proc: ProcSource,
    konsole: KonsoleDBus,
    intent_detectors: list[IntentDetector],
    trigger: TriggerKind = "manual",
    host: str = "",
) -> State:
    """Walk all terminal windows and return a State.

    Pipeline:
      1. list KWin windows, filter to terminals
      2. for each terminal window, collect its tabs
      3. for each tab, run intent detectors
      4. build Window + State
    """
    windows: list[Window] = []
    for w in kwin.list_windows():
        if w.app_id.lower() not in TERMINAL_APP_IDS:
            continue
        tabs = _collect_tabs(w, konsole, proc, intent_detectors)
        geom = Geometry(
            x=w.geometry[0], y=w.geometry[1],
            w=w.geometry[2], h=w.geometry[3],
            desktop=getattr(w, "desktop", 0),
            activity=getattr(w, "activity", ""),
        )
        windows.append(Window(
            terminal=w.app_id.lower(),
            terminal_pid=int(w.pid),
            kwin_handle=str(w.handle),
            geometry=geom,
            tabs=tuple(tabs),
        ))
    return State.now(trigger=trigger, host=host, windows=tuple(windows))


# -- Tab collection (per-terminal) --------------------------------------

# Cached shells — verified to be actual interactive shells, not random
# children of the terminal process.
_SHELL_COMMS: tuple[str, ...] = ("bash", "zsh", "fish", "sh", "dash", "ash")


def _collect_tabs(
    window: KWinWindow,
    konsole: KonsoleDBus,
    proc: ProcSource,
    detectors: list[IntentDetector],
) -> list[Tab]:
    if window.app_id.lower() == "konsole":
        return _collect_tabs_konsole(window, konsole, proc, detectors)
    return _collect_tabs_generic(window, proc, detectors)


def _collect_tabs_konsole(
    window: KWinWindow,
    konsole: KonsoleDBus,
    proc: ProcSource,
    detectors: list[IntentDetector],
) -> list[Tab]:
    tabs: list[Tab] = []
    for kt in konsole.list_tabs(window):
        # Konsole DBus is authoritative for cwd + title.
        # session_pid is the foreground shell PID — useful for intent lookup.
        intent = _detect_intent(kt.session_pid, kt.cwd, proc, detectors)
        tabs.append(Tab(
            title=kt.title,
            cwd=kt.cwd,
            shell_pid=int(kt.session_pid),
            profile=getattr(kt, "profile", ""),
            intent=intent,
        ))
    return tabs


def _collect_tabs_generic(
    window: KWinWindow,
    proc: ProcSource,
    detectors: list[IntentDetector],
) -> list[Tab]:
    """One tab per shell child of the terminal process.

    Works for ghostty / alacritty / foot / wezterm etc. where each shell
    is a direct child of the terminal binary.
    """
    tabs: list[Tab] = []
    for child_pid in proc.children(window.pid):
        info = proc.info(child_pid)
        if info is None:
            continue
        if not info.comm.lower().startswith(_SHELL_COMMS):
            continue
        intent = _detect_intent(child_pid, info.cwd, proc, detectors)
        tabs.append(Tab(
            title="",
            cwd=info.cwd,
            shell_pid=int(child_pid),
            intent=intent,
        ))
    return tabs


# -- Intent detection --------------------------------------------------

def _detect_intent(
    shell_pid: int,
    cwd: str,
    proc: ProcSource,
    detectors: list[IntentDetector],
) -> Intent:
    """Run each detector in order; first hit wins.

    Detectors may look at /proc/<shell_pid>/cmdline, walk the process tree,
    or query tool-specific state (e.g. ~/.claude/projects/<cwd>/).
    """
    for det in detectors:
        try:
            result = det.detect(shell_pid=shell_pid, cwd=cwd, proc=proc)
        except Exception:
            # A misbehaving detector must not block the snapshot
            continue
        if result:
            return Intent.from_dict(result)
    return Intent.none()
