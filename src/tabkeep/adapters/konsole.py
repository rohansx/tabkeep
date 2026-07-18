"""Konsole adapter — restore a window's tabs by driving Konsole over D-Bus.

Mechanism (live-tested on Konsole 26.04):
1. spawn `konsole --workdir <first-tab-cwd>` and wait for its bus name
   `org.kde.konsole-<pid>` to appear
2. `Window.currentSession()` gives the first tab; every further tab is
   `Window.newSession(profile, cwd)`
3. per tab: `Session.setTitle(1, title)` and, when the tab had a
   resumable tool, `Session.runCommand("claude --resume <id>")` — the
   command runs *inside* the shell, so quitting the tool drops back to
   the shell instead of closing the tab.

Requires konsolerc `[KonsoleWindow] EnableSecuritySensitiveDBusAPI=true`;
without it runCommand fails with "Access denied" and tabs are restored
cwd-only (a warning is printed).

Alternative rejected: `konsole --tabs-from-file` always opens an extra
default tab, ignores `workdir:` on command-less lines, and cannot parse
quoted commands.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
import time
from typing import Callable, Protocol

from .base import TerminalAdapter
from ..schema import Tab, Window

_WIN_IFACE = "org.kde.konsole.Window"
_SES_IFACE = "org.kde.konsole.Session"

_POLL_S = 0.15
_SHELL_READY_TIMEOUT_S = 8.0
_SERVICE_TIMEOUT_S = 10.0


class BusLike(Protocol):
    def call(self, service: str, path: str, interface: str, method: str,
             signature: str | None = None, body: tuple = ()) -> tuple: ...


class KonsoleAdapter(TerminalAdapter):
    """Restores one Konsole window (with all its tabs) per Window."""

    def __init__(self, *, dry_run: bool = False, bus: BusLike | None = None,
                 spawn: Callable[[list[str]], int] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.dry_run = dry_run
        self._bus = bus
        self.spawn = spawn or self._real_spawn
        self.sleep = sleep

    # -- TerminalAdapter API -------------------------------------------

    def restore_window(self, window: Window) -> None:
        tabs = [t for t in window.tabs if t.cwd]
        if not tabs:
            return
        if self.dry_run:
            print(f"[dry-run] konsole window ({len(tabs)} tabs):")
            for t in tabs:
                replay = f" && {t.intent.replay}" if t.intent.replay else ""
                print(f"  cwd={t.cwd}{replay}")
            return

        pid = self.spawn(["konsole", "--workdir", tabs[0].cwd])
        service = f"org.kde.konsole-{pid}"
        if not self._wait_for_service(service):
            print(f"tabkeep: {service} never appeared on the bus; "
                  f"window skipped", file=sys.stderr)
            return

        (first_sid,) = self._call(service, "/Windows/1", _WIN_IFACE,
                                  "currentSession")
        self._setup_tab(service, first_sid, tabs[0])

        for tab in tabs[1:]:
            (sid,) = self._call(service, "/Windows/1", _WIN_IFACE,
                                "newSession", "ss", (tab.profile, tab.cwd))
            self._setup_tab(service, sid, tab)

    # -- Internals ------------------------------------------------------

    def _setup_tab(self, service: str, sid: int, tab: Tab) -> None:
        path = f"/Sessions/{sid}"
        title = tab.title.replace("\n", " ").strip()
        if title:
            self._call(service, path, _SES_IFACE, "setTitle", "is", (1, title))
        # Typing into a tab whose shell isn't idle yet loses input (zsh
        # startup tools like fastfetch eat stdin) — wait for the shell to
        # be the foreground process before sending anything.
        self._wait_shell_ready(service, path)
        # Always cd explicitly: newSession's workdir can be overridden by
        # profile settings ("start in same directory as current tab").
        command = f"cd {shlex.quote(tab.cwd)}"
        replay = tab.intent.replay.replace("\n", " ").strip()
        if replay:
            command += f" && {replay}"
        try:
            self._call(service, path, _SES_IFACE, "runCommand",
                       "s", (command,))
        except Exception as e:
            print(f"tabkeep: runCommand failed ({e}) — enable "
                  f"'[KonsoleWindow] EnableSecuritySensitiveDBusAPI=true' "
                  f"in konsolerc; tab restored cwd-only", file=sys.stderr)

    def _wait_shell_ready(self, service: str, path: str) -> None:
        """Block until the tab's shell is running and idle in the foreground."""
        deadline = time.monotonic() + _SHELL_READY_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                (shell_pid,) = self._call(service, path, _SES_IFACE,
                                          "processId")
                if shell_pid > 0:
                    (fg,) = self._call(service, path, _SES_IFACE,
                                       "foregroundProcessId")
                    if fg <= 0 or fg == shell_pid:
                        return
            except Exception:
                pass
            self.sleep(_POLL_S)

    def _call(self, service: str, path: str, interface: str, method: str,
              signature: str | None = None, body: tuple = ()) -> tuple:
        if self._bus is None:
            from ..real_konsole import RealKonsole
            self._bus = RealKonsole()
        return self._bus.call(service, path, interface, method,
                              signature, body)

    def _wait_for_service(self, service: str) -> bool:
        deadline = time.monotonic() + _SERVICE_TIMEOUT_S
        while time.monotonic() < deadline:
            (owned,) = self._call(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "NameHasOwner", "s", (service,))
            if owned:
                return True
            self.sleep(0.2)
        return False

    @staticmethod
    def _real_spawn(argv: list[str]) -> int:
        proc = subprocess.Popen(argv, start_new_session=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        return proc.pid
