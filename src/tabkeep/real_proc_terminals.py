"""Proc-based terminal window source — for terminals with no query IPC.

Some terminals (ghostty foremost) expose no way to enumerate their
windows/tabs/cwds over IPC. But on Linux every terminal surface forks a
shell, so we can recover the essential data from /proc alone:

    find terminal processes  →  their shell children  →  each shell's cwd

For ghostty with `gtk-single-instance` (the default) a single long-lived
daemon parents *every* surface across all windows, so this yields one
"window" holding a flat list of every shell — we lose per-window/tab
grouping and titles, but keep the part that matters: each surface's cwd
and the agent session running in it (intent detection is /proc-based and
works unchanged).

`ProcWindowSource` satisfies snapshot.KWinSource. The tabs themselves are
collected by snapshot's generic path (`proc.children` filtered to shells).

Only ghostty is enabled by default. Terminals with real IPC (kitty,
wezterm) deserve proper adapters, not this flat fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .real_proc import RealProcSource

# Shell comms that mark a terminal surface (matches snapshot._SHELL_COMMS).
_SHELL_COMMS: tuple[str, ...] = ("bash", "zsh", "fish", "sh", "dash", "ash")

# comm values (lowercased) we treat as proc-discoverable terminals.
DEFAULT_TERMINALS: frozenset[str] = frozenset({"ghostty"})


@dataclass(frozen=True)
class ProcWindow:
    """Satisfies snapshot.KWinWindow for a proc-discovered terminal."""

    app_id: str
    pid: int
    handle: str
    geometry: tuple[int, int, int, int] = (0, 0, 0, 0)
    desktop: int = 0
    activity: str = ""


def _scan_proc_pids() -> list[int]:
    out: list[int] = []
    try:
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                out.append(int(entry.name))
    except OSError:
        pass
    return out


class ProcWindowSource:
    """Discovers terminals (default: ghostty) by scanning /proc."""

    def __init__(self, *, proc: RealProcSource | None = None,
                 terminals: frozenset[str] = DEFAULT_TERMINALS,
                 scan_pids=_scan_proc_pids):
        self.proc = proc or RealProcSource()
        self.terminals = terminals
        self._scan = scan_pids

    def list_windows(self) -> list[ProcWindow]:
        windows: list[ProcWindow] = []
        for pid in self._scan():
            info = self.proc.info(pid)
            if info is None:
                continue
            name = info.comm.lower()
            if name not in self.terminals:
                continue
            # Skip transient CLI clients / launchers: a real surface host
            # has at least one shell child.
            if not self._has_shell_child(pid):
                continue
            windows.append(ProcWindow(
                app_id=name, pid=pid, handle=f"proc:{name}:{pid}"))
        return windows

    def _has_shell_child(self, pid: int) -> bool:
        for child in self.proc.children(pid):
            ci = self.proc.info(child)
            if ci and ci.comm.lower().startswith(_SHELL_COMMS):
                return True
        return False


class CompositeWindowSource:
    """Chains several window sources into one KWinSource."""

    def __init__(self, sources):
        self._sources = [s for s in sources if s is not None]

    def list_windows(self) -> list:
        out: list = []
        for src in self._sources:
            try:
                out.extend(src.list_windows())
            except Exception:
                continue
        return out
