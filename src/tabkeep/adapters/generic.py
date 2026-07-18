"""Generic terminal adapter — works for any terminal that supports
"open at CWD + run command".

Spawn one OS process per tab. For Konsole/Kitty/etc., prefer their
specific adapters (which can group tabs in one OS window) — but the
generic adapter is always a safe fallback.

How spawning works
------------------
The adapter takes a `spawn` callable so tests can intercept the actual
process execution. In production, `spawn` is `subprocess.Popen` (async,
fire-and-forget so restore doesn't block).
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .base import TerminalAdapter
from ..schema import Window


# Common per-terminal "open a new window/tab at CWD, run a command" flags.
# The adapter picks the right one based on `terminal`.
_OPEN_FLAGS: dict[str, tuple[str, ...]] = {
    "ghostty":   ("--working-directory={cwd}", "--command={cmd}"),
    "kitty":     ("--directory", "{cmd}"),
    "alacritty": ("--working-directory", "{cmd}"),
    "foot":      ("--working-directory={cwd}", "--exec={cmd}"),
    "wezterm":   ("start", "--cwd", "{cmd}"),
    "gnome-terminal": ("--working-directory={cwd}", "--", "{cmd}"),
    "gnome-terminal-server": ("--working-directory={cwd}", "--", "{cmd}"),
    "tilix":     ("--working-directory={cwd}", "-e", "{cmd}"),
    "konsole":   ("--workdir", "{cmd}"),  # fallback if no KonsoleAdapter
}


def _shell_safe_cd(cwd: str) -> str:
    """Wrap a cd into a one-liner safe to pass via -e / bash -c."""
    # Use bash explicitly so `cd` works; quote the path to handle spaces.
    return f"cd {shlex.quote(cwd)}"


class GenericAdapter(TerminalAdapter):
    """Spawns one OS process per tab using the terminal's CLI.

    Parameters
    ----------
    spawn : callable(terminal, cwd, replay, title)
        Called once per tab. In production use subprocess.Popen; tests
        pass a recording spy.
    dry_run : bool
        If True, spawn is never called and a description is printed.
    """

    def __init__(self, *, spawn: Callable[..., None] | None = None,
                 dry_run: bool = False):
        self.spawn = spawn or self._real_spawn
        self.dry_run = dry_run

    # -- TerminalAdapter API ---------------------------------------

    def restore_window(self, window: Window) -> None:
        for tab in window.tabs:
            self._restore_tab(window.terminal, tab)

    # -- Internals --------------------------------------------------

    def _restore_tab(self, terminal: str, tab) -> None:
        cmd = self._compose_command(terminal, tab.cwd, tab.intent.replay)
        title = tab.title or ""
        if self.dry_run:
            print(f"[dry-run] {terminal} cwd={tab.cwd} replay={tab.intent.replay!r}")
            return
        self.spawn(terminal=terminal, cwd=tab.cwd, replay=cmd, title=title)

    def _compose_command(self, terminal: str, cwd: str, replay: str) -> str:
        """Build the full command string passed to the terminal.

        Convention: the shell first `cd`s to cwd, then runs `replay`
        (if any). We bake both into a single `bash -lc` invocation
        so it works with terminals that don't have a built-in cwd flag.
        """
        cd_part = _shell_safe_cd(cwd)
        if replay:
            return f"bash -lc {shlex.quote(f'{cd_part} && {replay}')}"
        return f"bash -lc {shlex.quote(cd_part)}"

    @staticmethod
    def _real_spawn(*, terminal: str, cwd: str, replay: str, title: str) -> None:
        """Production spawn — fire and forget via subprocess.Popen."""
        flags = _OPEN_FLAGS.get(terminal.lower())
        try:
            if flags:
                # Substitute placeholders
                cmd_str = " ".join(replay) if isinstance(replay, (list, tuple)) else replay
                # The replay we built is already a `bash -lc ...` line,
                # so the terminal just needs to exec it. We pass the
                # whole thing as the terminal's argument.
                argv = [terminal.lower()]
                # Use -- separator for terminals that need it
                if terminal.lower() in ("gnome-terminal", "gnome-terminal-server", "tilix"):
                    argv.extend(["--working-directory", cwd, "-e", "bash", "-c", cmd_str])
                elif terminal.lower() == "ghostty":
                    argv.extend(["--working-directory=" + cwd, "-e", "bash", "-c", cmd_str])
                elif terminal.lower() == "kitty":
                    argv.extend(["--directory", cwd, "bash", "-c", cmd_str])
                elif terminal.lower() == "alacritty":
                    argv.extend(["--working-directory", cwd, "-e", "bash", "-c", cmd_str])
                elif terminal.lower() == "foot":
                    argv.extend(["--working-directory=" + cwd, "bash", "-c", cmd_str])
                elif terminal.lower() == "wezterm":
                    argv.extend(["start", "--cwd", cwd, "--", "bash", "-c", cmd_str])
                elif terminal.lower() == "konsole":
                    argv.extend(["--workdir", cwd, "-e", "bash", "-c", cmd_str])
                else:
                    argv.extend(["-e", "bash", "-c", cmd_str])
            else:
                argv = [terminal.lower(), "-e", "bash", "-c", replay]
            subprocess.Popen(argv, start_new_session=True,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            print(f"tabkeep: terminal '{terminal}' not found in PATH",
                  file=sys.stderr)
        except Exception as e:
            print(f"tabkeep: failed to spawn {terminal}: {e}",
                  file=sys.stderr)
