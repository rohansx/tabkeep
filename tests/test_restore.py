"""Tests for the restore pipeline.

restore(state) takes a State and re-creates windows + tabs. The
adapter-based design means:
- GenericAdapter (default): spawn a fresh terminal, cd to tab.cwd, replay
  intent (e.g. `claude --resume <uuid>`)
- KonsoleAdapter (when state has konsole windows): use Konsole DBus to
  add tabs to a running or new konsole window — preserves window-level
  tab ordering
- KittyAdapter (future): use `kitty @` to add tabs

Each adapter takes a "spawn" function so tests can verify what *would*
have been spawned without actually doing it.
"""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from tabkeep.schema import (  # noqa: E402
    Geometry, Intent, Tab, Window, State,
)


# -- Helpers -----------------------------------------------------------

class SpawnSpy:
    """Records (terminal, cwd, intent_replay) tuples passed to adapter.spawn()."""

    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, *, terminal: str, cwd: str, replay: str,
                title: str = "") -> None:
        self.calls.append({"terminal": terminal, "cwd": cwd,
                            "replay": replay, "title": title})


def _bare_tab(cwd="/home/rsx/projx", title="projx"):
    return Tab(title=title, cwd=cwd, intent=Intent.none())


def _claude_tab(cwd="/home/rsx/projx", sid="abc-123", title="claude"):
    return Tab(title=title, cwd=cwd,
               intent=Intent(kind="claude", session_id=sid,
                              replay=f"claude --resume {sid}"))


def _window(terminal, *tabs):
    return Window(terminal=terminal, tabs=tabs)


# -- Generic restore ---------------------------------------------------

class TestRestoreGeneric:
    def test_restores_bare_tab_as_new_shell(self):
        from tabkeep.restore import restore
        from tabkeep.adapters.generic import GenericAdapter

        spy = SpawnSpy()
        adapter = GenericAdapter(spawn=spy)
        state = State(windows=(_window("ghostty", _bare_tab()),))

        restore(state, adapter=adapter)
        assert len(spy.calls) == 1
        assert spy.calls[0]["terminal"] == "ghostty"
        assert spy.calls[0]["cwd"] == "/home/rsx/projx"

    def test_restores_claude_tab_with_resume_command(self):
        from tabkeep.restore import restore
        from tabkeep.adapters.generic import GenericAdapter

        spy = SpawnSpy()
        adapter = GenericAdapter(spawn=spy)
        state = State(windows=(_window("ghostty",
                                        _claude_tab(sid="abc-123")),))

        restore(state, adapter=adapter)
        # GenericAdapter wraps the replay in bash -lc "cd ... && <replay>"
        # so we check the wrapped form contains the resume command.
        replay = spy.calls[0]["replay"]
        assert "claude --resume abc-123" in replay
        assert "cd" in replay  # cwd wrapper is present

    def test_restores_multiple_tabs(self):
        from tabkeep.restore import restore
        from tabkeep.adapters.generic import GenericAdapter

        spy = SpawnSpy()
        adapter = GenericAdapter(spawn=spy)
        state = State(windows=(_window("ghostty",
                                        Tab(title="a", cwd="/tmp/a"),
                                        Tab(title="b", cwd="/tmp/b"),
                                        Tab(title="c", cwd="/tmp/c")),))

        restore(state, adapter=adapter)
        assert [c["cwd"] for c in spy.calls] == ["/tmp/a", "/tmp/b", "/tmp/c"]

    def test_restores_multiple_windows(self):
        from tabkeep.restore import restore
        from tabkeep.adapters.generic import GenericAdapter

        spy = SpawnSpy()
        adapter = GenericAdapter(spawn=spy)
        state = State(windows=(
            _window("ghostty", Tab(title="a", cwd="/tmp/a")),
            _window("kitty",
                    Tab(title="b", cwd="/tmp/b"),
                    Tab(title="c", cwd="/tmp/c")),
        ))

        restore(state, adapter=adapter)
        assert len(spy.calls) == 3
        terms = [c["terminal"] for c in spy.calls]
        assert terms == ["ghostty", "kitty", "kitty"]

    def test_skips_empty_windows(self):
        from tabkeep.restore import restore
        from tabkeep.adapters.generic import GenericAdapter

        spy = SpawnSpy()
        adapter = GenericAdapter(spawn=spy)
        state = State(windows=(
            _window("ghostty"),  # empty — skipped
            _window("ghostty", Tab(title="a", cwd="/tmp/a")),
        ))

        restore(state, adapter=adapter)
        assert len(spy.calls) == 1


# -- Per-terminal adapter dispatch --------------------------------------

class TestAdapterDispatch:
    """restore() should pick the right adapter per window.terminal."""

    def test_dispatches_per_terminal(self):
        from tabkeep.restore import restore
        from tabkeep.adapters.base import TerminalAdapter

        class CountingAdapter(TerminalAdapter):
            def __init__(self):
                self.calls = []
            def restore_window(self, window):
                self.calls.append(window.terminal)

        konsole = CountingAdapter()
        kitty = CountingAdapter()
        adapters = {"konsole": konsole, "kitty": kitty}

        state = State(windows=(
            _window("konsole", Tab(title="a", cwd="/tmp")),
            _window("kitty",
                    Tab(title="b", cwd="/tmp"),
                    Tab(title="c", cwd="/tmp")),
        ))

        restore(state, adapter_map=adapters)

        assert len(konsole.calls) == 1
        assert len(kitty.calls) == 1
        assert konsole.calls[0] == "konsole"
        assert kitty.calls[0] == "kitty"

    def test_unknown_terminal_falls_back_to_generic(self):
        from tabkeep.restore import restore
        from tabkeep.adapters.generic import GenericAdapter

        # The map only knows konsole; wezterm is unknown → fallback used.
        spy = SpawnSpy()
        konsole_adapter = GenericAdapter(spawn=spy)
        fallback_adapter = GenericAdapter(spawn=spy)
        adapter_map = {"konsole": konsole_adapter}

        state = State(windows=(
            _window("wezterm", Tab(title="a", cwd="/tmp")),
        ))

        restore(state, adapter_map=adapter_map, fallback=fallback_adapter)
        assert len(spy.calls) == 1
        assert spy.calls[0]["terminal"] == "wezterm"


# -- Dry-run mode -------------------------------------------------------

class TestDryRun:
    def test_dry_run_does_not_spawn(self, capsys):
        from tabkeep.restore import restore
        from tabkeep.adapters.generic import GenericAdapter

        spy = SpawnSpy()
        adapter = GenericAdapter(spawn=spy)

        state = State(windows=(
            _window("ghostty",
                    Tab(title="a", cwd="/tmp",
                        intent=Intent(kind="claude", session_id="x",
                                       replay="claude -r x"))),
        ))

        restore(state, adapter=adapter, dry_run=True)
        assert spy.calls == []  # nothing actually spawned

        out = capsys.readouterr().out
        assert "ghostty" in out
        assert "claude -r x" in out
