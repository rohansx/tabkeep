"""Tests for ghostty support: proc window source + restore adapter."""

from __future__ import annotations

from tabkeep.adapters.ghostty import GhosttyAdapter
from tabkeep.real_proc_terminals import (
    ProcWindowSource, CompositeWindowSource,
)
from tabkeep.schema import Intent, Tab, Window
from tests.conftest import FakeProc


# -- ProcWindowSource ---------------------------------------------------

def _proc(table):
    return FakeProc({pid: FakeProc.Info(**kw) for pid, kw in table.items()})


class TestProcWindowSource:
    def test_finds_ghostty_with_shell_children(self):
        proc = _proc({
            100: dict(cwd="/", comm="ghostty", cmdline=["ghostty"]),
            200: dict(cwd="/a", comm="fish", cmdline=["fish"], ppid=100),
            201: dict(cwd="/b", comm="fish", cmdline=["fish"], ppid=100),
        })
        src = ProcWindowSource(proc=proc, scan_pids=lambda: [100, 200, 201])
        wins = src.list_windows()
        assert len(wins) == 1
        assert wins[0].app_id == "ghostty"
        assert wins[0].pid == 100

    def test_ignores_ghostty_client_without_shells(self):
        # transient `ghostty +new-window` client: no shell child
        proc = _proc({
            100: dict(cwd="/", comm="ghostty", cmdline=["ghostty", "+new-window"]),
        })
        src = ProcWindowSource(proc=proc, scan_pids=lambda: [100])
        assert src.list_windows() == []

    def test_ignores_non_terminal_processes(self):
        proc = _proc({
            100: dict(cwd="/", comm="firefox", cmdline=["firefox"]),
            200: dict(cwd="/a", comm="bash", cmdline=["bash"], ppid=100),
        })
        src = ProcWindowSource(proc=proc, scan_pids=lambda: [100, 200])
        assert src.list_windows() == []


class TestCompositeWindowSource:
    def test_chains_sources(self):
        class Src:
            def __init__(self, ws): self._ws = ws
            def list_windows(self): return list(self._ws)

        comp = CompositeWindowSource([Src(["a", "b"]), None, Src(["c"])])
        assert comp.list_windows() == ["a", "b", "c"]

    def test_one_source_failing_does_not_sink_others(self):
        class Boom:
            def list_windows(self): raise RuntimeError("nope")
        class Ok:
            def list_windows(self): return ["x"]

        assert CompositeWindowSource([Boom(), Ok()]).list_windows() == ["x"]


# -- GhosttyAdapter -----------------------------------------------------

def _tab(*, cwd="/home/rsx/p", replay=""):
    kind = "claude" if replay else "none"
    return Tab(title="", cwd=cwd, intent=Intent(kind=kind, replay=replay))


def _adapter(spawned):
    return GhosttyAdapter(spawn=spawned.append, sleep=lambda s: None,
                          shell="/usr/bin/fish")


class TestGhosttyAdapter:
    def test_plain_tab_new_window_with_cd_and_exec(self):
        spawned = []
        _adapter(spawned).restore_window(
            Window(terminal="ghostty", tabs=(_tab(cwd="/a"),)))
        argv = spawned[0]
        assert argv[:3] == ["ghostty", "+new-window", "--working-directory=/a"]
        assert argv[3:6] == ["-e", "sh", "-c"]
        assert argv[6] == "cd /a; exec /usr/bin/fish"

    def test_replay_tab_runs_then_execs_shell(self):
        spawned = []
        _adapter(spawned).restore_window(Window(terminal="ghostty", tabs=(
            _tab(cwd="/a", replay="claude --resume xyz"),
        )))
        assert spawned[0][6] == "cd /a && claude --resume xyz; exec /usr/bin/fish"

    def test_one_window_per_tab(self):
        spawned = []
        _adapter(spawned).restore_window(Window(terminal="ghostty", tabs=(
            _tab(cwd="/a"), _tab(cwd="/b"), _tab(cwd="/c"),
        )))
        assert len(spawned) == 3
        assert [a[2] for a in spawned] == [
            "--working-directory=/a", "--working-directory=/b",
            "--working-directory=/c"]

    def test_cwd_with_spaces_is_quoted(self):
        spawned = []
        _adapter(spawned).restore_window(Window(terminal="ghostty", tabs=(
            _tab(cwd="/home/my projects"),
        )))
        assert spawned[0][6] == "cd '/home/my projects'; exec /usr/bin/fish"

    def test_dry_run_spawns_nothing(self, capsys):
        spawned = []
        adapter = GhosttyAdapter(spawn=spawned.append, dry_run=True,
                                 sleep=lambda s: None, shell="/usr/bin/fish")
        adapter.restore_window(Window(terminal="ghostty", tabs=(_tab(),)))
        assert spawned == []
        assert "dry-run" in capsys.readouterr().out

    def test_empty_cwd_tabs_skipped(self):
        spawned = []
        _adapter(spawned).restore_window(Window(terminal="ghostty", tabs=(
            _tab(cwd=""),
        )))
        assert spawned == []
