"""Ghostty adapter — restore surfaces via `ghostty +new-window`.

Ghostty has no IPC to open a *tab* or to target an existing window, so
each saved surface is restored as its own window (documented ceiling).

Per surface:

    ghostty +new-window --working-directory=<cwd> \
        -e sh -c 'cd <cwd> && <replay>; exec <shell>'

- `--working-directory` sets ghostty's own cwd, and the `cd` inside the
  command re-asserts it (ghostty's `window-inherit-working-directory` can
  otherwise override --working-directory when a window already exists in
  the single-instance daemon).
- the trailing `; exec <shell>` keeps the surface alive after the agent
  (claude/opencode/pi) exits — you drop into your shell instead of the
  window closing.
- `-e` disables further flag parsing, so no shell-quoting of the command
  is needed (argv is passed as a list to the spawn function).
"""

from __future__ import annotations

import os
import pwd
import shlex
import subprocess
import sys
import time
from typing import Callable

from .base import TerminalAdapter
from ..schema import Tab, Window

# ponytail: small gap so rapid +new-window clients don't race the daemon
_GAP_S = 0.3


def _user_shell() -> str:
    try:
        shell = pwd.getpwuid(os.getuid()).pw_shell
        if shell:
            return shell
    except (KeyError, OSError):
        pass
    return os.environ.get("SHELL", "/bin/sh")


class GhosttyAdapter(TerminalAdapter):
    """Restores each saved ghostty surface as a new ghostty window."""

    def __init__(self, *, dry_run: bool = False,
                 spawn: Callable[[list[str]], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 shell: str | None = None):
        self.dry_run = dry_run
        self.spawn = spawn or self._real_spawn
        self.sleep = sleep
        self.shell = shell or _user_shell()

    def restore_window(self, window: Window) -> None:
        tabs = [t for t in window.tabs if t.cwd]
        for i, tab in enumerate(tabs):
            argv = self._argv(tab)
            if self.dry_run:
                print(f"[dry-run] ghostty {' '.join(argv[1:])}")
                continue
            self.spawn(argv)
            if i < len(tabs) - 1:
                self.sleep(_GAP_S)

    def _argv(self, tab: Tab) -> list[str]:
        inner = f"cd {shlex.quote(tab.cwd)}"
        replay = tab.intent.replay.replace("\n", " ").strip()
        if replay:
            inner += f" && {replay}"
        inner += f"; exec {shlex.quote(self.shell)}"
        return ["ghostty", "+new-window",
                f"--working-directory={tab.cwd}",
                "-e", "sh", "-c", inner]

    @staticmethod
    def _real_spawn(argv: list[str]) -> None:
        try:
            subprocess.Popen(argv, start_new_session=True,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            print("tabkeep: ghostty not found in PATH", file=sys.stderr)
