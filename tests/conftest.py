"""Shared pytest fixtures for tabkeep tests.

We build *fakes* for every external system the snapshot pipeline touches
(KWin DBus, /proc, Konsole DBus, intent detectors) so tests stay hermetic.
"""

from __future__ import annotations

import pytest


# -- KWin fake ---------------------------------------------------------

class FakeWindow:
    """Stand-in for org.kde.KWin window metadata."""

    __slots__ = ("handle", "app_id", "pid", "geometry",
                 "desktop", "activity")

    def __init__(self, *, handle: str, app_id: str, pid: int,
                 geometry: tuple[int, int, int, int],
                 desktop: int = 0, activity: str = ""):
        self.handle = handle
        self.app_id = app_id
        self.pid = pid
        self.geometry = geometry  # (x, y, w, h)
        self.desktop = desktop
        self.activity = activity


class FakeKWin:
    """Drop-in for the KWin DBus client. Yields windows in order given."""

    def __init__(self, windows: list[FakeWindow]):
        self._windows = list(windows)

    def list_windows(self) -> list[FakeWindow]:
        return list(self._windows)


# -- /proc fake --------------------------------------------------------

class FakeProc:
    """Map of pid -> ProcInfo. Children inferred from ppid."""

    class Info:
        __slots__ = ("cwd", "comm", "cmdline", "ppid")

        def __init__(self, cwd: str, comm: str, cmdline: list[str],
                     ppid: int = 0):
            self.cwd = cwd
            self.comm = comm
            self.cmdline = cmdline
            self.ppid = ppid

    def __init__(self, table: dict[int, "FakeProc.Info"]):
        self._t = dict(table)

    def info(self, pid: int) -> "FakeProc.Info | None":
        return self._t.get(pid)

    def children(self, pid: int) -> list[int]:
        return [p for p, info in self._t.items() if info.ppid == pid]


# -- Konsole DBus fake -------------------------------------------------

class FakeKonsoleTab:
    __slots__ = ("title", "cwd", "session_pid")

    def __init__(self, *, title: str, cwd: str, session_pid: int):
        self.title = title
        self.cwd = cwd
        self.session_pid = session_pid


class FakeKonsoleDBus:
    """Map of konsole_pid -> list of tabs."""

    def __init__(self, table: dict[int, list[FakeKonsoleTab]]):
        self._t = {k: list(v) for k, v in table.items()}

    def list_tabs(self, window) -> list[FakeKonsoleTab]:
        return list(self._t.get(window.pid, []))


# -- Intent detector fake ---------------------------------------------

class FakeIntentDetector:
    """Pretends to be an IntentDetector for a named tool.

    Mimics the real detector's logic: walk descendants of `shell_pid`,
    check if any descendant's `comm` matches this tool's name. Only
    return a session if the tool process is actually present.

    `cwd_to_session` maps the tool's storage CWD -> session_id that will
    be reported (the real detector reads the tool's session DB; the fake
    just looks it up by cwd).
    """

    def __init__(self, name: str, cwd_to_session: dict[str, str]):
        self.name = name
        self._map = dict(cwd_to_session)

    def detect(self, *, shell_pid: int, cwd: str,
               proc: "FakeProc") -> dict | None:
        # Walk descendants looking for a process whose comm matches.
        stack = [shell_pid]
        seen: set[int] = set()
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            info = proc.info(pid)
            if info is None:
                continue
            if info.comm == self.name:
                # Tool process present → report session
                sid = self._map.get(cwd, "")
                return {
                    "kind": self.name,
                    "session_id": sid,
                    "replay": f"{self.name} --resume {sid}",
                }
            stack.extend(proc.children(pid))
        return None


@pytest.fixture
def make_fakes():
    """Factory fixture so tests can build fakes inline."""

    def _make(*, kwin: FakeKWin, proc: FakeProc,
              konsole: FakeKonsoleDBus,
              detectors: list[FakeIntentDetector]):
        return {"kwin": kwin, "proc": proc, "konsole": konsole,
                "detectors": detectors}

    return _make
