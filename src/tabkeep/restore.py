"""Restore pipeline — State -> re-create terminal windows + tabs.

Two modes:
- `adapter=` mode: one adapter handles every window (useful for tests
  and for "just use the generic restore" workflows).
- `adapter_map=` + `fallback=` mode: per-terminal dispatch. For each
  window, pick the adapter whose key matches `window.terminal`. If no
  match, use the fallback (default: GenericAdapter).

In dry-run mode, no processes are spawned; commands are printed instead.
The adapter itself is responsible for the print — restore() simply
sets `adapter.dry_run = True` before calling `restore_window()`.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Mapping

from .schema import State
from .adapters.base import TerminalAdapter
from .adapters.generic import GenericAdapter


def restore(
    state: State,
    *,
    adapter: TerminalAdapter | None = None,
    adapter_map: Mapping[str, TerminalAdapter] | None = None,
    fallback: TerminalAdapter | None = None,
    dry_run: bool = False,
) -> None:
    """Re-create every terminal window in `state`.

    Parameters
    ----------
    state : State
        The persisted snapshot.
    adapter : TerminalAdapter, optional
        If given, used for *all* windows (overrides adapter_map).
    adapter_map : dict[str, TerminalAdapter], optional
        Per-terminal dispatch table. Keys are `window.terminal` values.
    fallback : TerminalAdapter, optional
        Used for windows whose terminal isn't in `adapter_map`.
        Defaults to a fresh GenericAdapter().
    dry_run : bool
        If True, set dry_run=True on every adapter before invoking it.
        The adapter is responsible for the actual print.

    Returns
    -------
    None. Side-effect: spawns processes (or prints, in dry-run mode).
    """
    if adapter is not None:
        _restore_with(adapter, state, dry_run)
        return

    map_ = dict(adapter_map or {})
    fb = fallback if fallback is not None else GenericAdapter()

    for window in state.windows:
        if not window.tabs:
            continue
        chosen = map_.get(window.terminal.lower(), fb)
        _restore_with(chosen, window, dry_run)


def _restore_with(adapter: TerminalAdapter, target, dry_run: bool) -> None:
    """Apply dry_run and call restore_window on a state or window."""
    if dry_run and getattr(adapter, "dry_run", False) is False:
        adapter.dry_run = True
    if isinstance(target, State):
        for window in target.windows:
            if window.tabs:
                adapter.restore_window(window)
    else:
        adapter.restore_window(target)
