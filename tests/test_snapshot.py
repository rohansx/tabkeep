"""FIRST FAILING TEST: end-to-end snapshot pipeline (L3: Claude resume).

This test exercises the whole composition: KWin -> konsole DBus -> per-tab
shell CWD + intent detection. We want it to fail with a clear
NotImplementedError / ModuleNotFoundError, then drive the implementation.
"""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

# Make src/ importable without uv-installed package (in case venv not on path)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from tests.conftest import (    # noqa: E402
    FakeKWin, FakeWindow, FakeProc, FakeKonsoleDBus, FakeKonsoleTab,
    FakeIntentDetector,
)


def test_snapshot_l3_claude_session_resume():
    """One konsole window, 2 tabs:
       - tab 1: bare shell at /home/rsx/projx
       - tab 2: claude running in /home/rsx/projx on session abc-123

    Expected: State with 1 window, 2 tabs, the second tab's intent.kind ==
    'claude' and intent.session_id == 'abc-123'.
    """
    from tabkeep.snapshot import snapshot

    kwin = FakeKWin(windows=[
        FakeWindow(handle="0x1a00001", app_id="konsole", pid=1000,
                   geometry=(100, 100, 1200, 800), desktop=0),
    ])
    proc = FakeProc({
        1000: FakeProc.Info(cwd="/home/rsx", comm="konsole",
                            cmdline=["/usr/bin/konsole"]),
        1100: FakeProc.Info(cwd="/home/rsx/projx", comm="bash",
                            cmdline=["bash"], ppid=1000),
        1101: FakeProc.Info(cwd="/home/rsx/projx", comm="bash",
                            cmdline=["bash"], ppid=1000),
        1200: FakeProc.Info(cwd="/home/rsx/projx", comm="claude",
                            cmdline=["/usr/bin/claude"], ppid=1101),
    })
    konsole = FakeKonsoleDBus({
        1000: [
            FakeKonsoleTab(title="projx", cwd="/home/rsx/projx",
                           session_pid=1100),
            FakeKonsoleTab(title="claude-projx", cwd="/home/rsx/projx",
                           session_pid=1101),
        ]
    })
    detectors = [
        FakeIntentDetector(name="claude", cwd_to_session={
            "/home/rsx/projx": "abc-123-def",
        }),
    ]

    state = snapshot(kwin=kwin, proc=proc, konsole=konsole,
                     intent_detectors=detectors, trigger="manual",
                     host="laptop")

    # One terminal window
    assert len(state.windows) == 1
    w = state.windows[0]
    assert w.terminal == "konsole"
    assert w.terminal_pid == 1000
    assert w.geometry and w.geometry.x == 100 and w.geometry.w == 1200

    # Two tabs, in order
    assert len(w.tabs) == 2

    bare, claude_tab = w.tabs
    assert bare.title == "projx"
    assert bare.cwd == "/home/rsx/projx"
    assert bare.intent.kind == "none"  # no tool running under this shell

    # The L3 assertion: we captured the Claude session ID
    assert claude_tab.title == "claude-projx"
    assert claude_tab.intent.kind == "claude"
    assert claude_tab.intent.session_id == "abc-123-def"
    assert claude_tab.intent.replay == "claude --resume abc-123-def"


def test_snapshot_ignores_non_terminal_windows():
    """Browser + terminal in same KWin session — only terminal is kept."""
    from tabkeep.snapshot import snapshot

    kwin = FakeKWin(windows=[
        FakeWindow(handle="0x1", app_id="firefox", pid=2000,
                   geometry=(0, 0, 100, 100)),
        FakeWindow(handle="0x2", app_id="konsole", pid=1000,
                   geometry=(0, 0, 800, 600)),
        FakeWindow(handle="0x3", app_id="ghostty", pid=3000,
                   geometry=(0, 0, 800, 600)),
    ])
    proc = FakeProc({
        1000: FakeProc.Info(cwd="/", comm="konsole", cmdline=["konsole"]),
        3000: FakeProc.Info(cwd="/", comm="ghostty", cmdline=["ghostty"]),
    })
    konsole = FakeKonsoleDBus({1000: [
        FakeKonsoleTab(title="t", cwd="/tmp", session_pid=1100),
    ]})

    state = snapshot(kwin=kwin, proc=proc, konsole=konsole,
                     intent_detectors=[], trigger="manual")

    terminals = {w.terminal for w in state.windows}
    assert terminals == {"konsole", "ghostty"}
    assert len(state.windows) == 2


def test_snapshot_handles_window_with_no_tabs():
    """Empty konsole (just spawned, no tabs) — emit a window with no tabs."""
    from tabkeep.snapshot import snapshot

    kwin = FakeKWin(windows=[
        FakeWindow(handle="0x1", app_id="konsole", pid=1000,
                   geometry=(0, 0, 800, 600)),
    ])
    proc = FakeProc({
        1000: FakeProc.Info(cwd="/", comm="konsole", cmdline=["konsole"]),
    })
    konsole = FakeKonsoleDBus({1000: []})

    state = snapshot(kwin=kwin, proc=proc, konsole=konsole,
                     intent_detectors=[], trigger="manual")

    assert len(state.windows) == 1
    assert state.windows[0].tabs == ()
