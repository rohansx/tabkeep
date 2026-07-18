"""Tests for the D-Bus-driven Konsole restore adapter."""

from __future__ import annotations

from tabkeep.adapters.konsole import KonsoleAdapter
from tabkeep.schema import Intent, Tab, Window


class FakeBus:
    """Records calls; answers NameHasOwner / currentSession / newSession."""

    def __init__(self):
        self.calls: list[tuple] = []
        self._next_sid = 1

    def call(self, service, path, interface, method,
             signature=None, body=()):
        self.calls.append((service, path, method, body))
        if method == "NameHasOwner":
            return (True,)
        if method == "currentSession":
            return (1,)
        if method == "newSession":
            self._next_sid += 1
            return (self._next_sid,)
        if method == "processId":
            return (100,)
        if method == "foregroundProcessId":
            return (100,)   # shell idle in foreground
        return ()

    def named(self, method):
        return [c for c in self.calls if c[2] == method]


def _tab(*, title="t", cwd="/home/rsx/p", replay="", profile="Built-in") -> Tab:
    kind = "claude" if replay else "none"
    return Tab(title=title, cwd=cwd, profile=profile,
               intent=Intent(kind=kind, replay=replay))


def _adapter(bus, spawned):
    return KonsoleAdapter(bus=bus, sleep=lambda s: None,
                          spawn=lambda argv: (spawned.append(argv), 4242)[1])


class TestKonsoleAdapter:
    def test_spawns_window_at_first_tab_cwd(self):
        bus, spawned = FakeBus(), []
        _adapter(bus, spawned).restore_window(Window(terminal="konsole", tabs=(
            _tab(cwd="/a"), _tab(cwd="/b"),
        )))
        assert spawned == [["konsole", "--workdir", "/a"]]
        # talks to the spawned pid's service
        assert all(c[0].endswith("-4242") or c[0].startswith("org.freedesktop")
                   for c in bus.calls)

    def test_one_new_session_per_extra_tab(self):
        bus, spawned = FakeBus(), []
        _adapter(bus, spawned).restore_window(Window(terminal="konsole", tabs=(
            _tab(cwd="/a"), _tab(cwd="/b"), _tab(cwd="/c", profile="P"),
        )))
        news = bus.named("newSession")
        assert [c[3] for c in news] == [("Built-in", "/b"), ("P", "/c")]

    def test_replay_sent_via_run_command_with_cd(self):
        bus, spawned = FakeBus(), []
        _adapter(bus, spawned).restore_window(Window(terminal="konsole", tabs=(
            _tab(cwd="/a", replay="claude --resume xyz"),
            _tab(cwd="/b"),
        )))
        runs = bus.named("runCommand")
        # every tab gets an explicit cd; replay tabs chain the resume
        assert [c[3] for c in runs] == [("cd /a && claude --resume xyz",),
                                        ("cd /b",)]
        assert runs[0][1] == "/Sessions/1"   # first tab = currentSession

    def test_waits_for_shell_before_typing(self):
        class SlowBus(FakeBus):
            def __init__(self):
                super().__init__()
                self.fg_answers = [999, 999, 100]  # busy, busy, idle

            def call(self, service, path, interface, method,
                     signature=None, body=()):
                if method == "foregroundProcessId":
                    self.calls.append((service, path, method, body))
                    return (self.fg_answers.pop(0)
                            if self.fg_answers else 100,)
                return super().call(service, path, interface, method,
                                    signature, body)

        bus, spawned = SlowBus(), []
        _adapter(bus, spawned).restore_window(Window(terminal="konsole", tabs=(
            _tab(cwd="/a", replay="claude --resume xyz"),
        )))
        polls = bus.named("foregroundProcessId")
        assert len(polls) == 3               # kept polling until idle
        assert bus.named("runCommand")       # then typed the command

    def test_titles_set(self):
        bus, spawned = FakeBus(), []
        _adapter(bus, spawned).restore_window(Window(terminal="konsole", tabs=(
            _tab(title="one", cwd="/a"), _tab(title="two", cwd="/b"),
        )))
        assert [c[3] for c in bus.named("setTitle")] == [(1, "one"), (1, "two")]

    def test_dry_run_spawns_nothing(self, capsys):
        bus, spawned = FakeBus(), []
        adapter = KonsoleAdapter(bus=bus, dry_run=True,
                                 spawn=lambda argv: 1, sleep=lambda s: None)
        adapter.restore_window(Window(terminal="konsole", tabs=(_tab(),)))
        assert bus.calls == []
        assert "dry-run" in capsys.readouterr().out

    def test_empty_window_skipped(self):
        bus, spawned = FakeBus(), []
        _adapter(bus, spawned).restore_window(
            Window(terminal="konsole", tabs=()))
        assert spawned == []

    def test_run_command_denied_degrades_to_cwd_only(self, capsys):
        class DenyBus(FakeBus):
            def call(self, service, path, interface, method,
                     signature=None, body=()):
                if method == "runCommand":
                    raise RuntimeError("Access denied")
                return super().call(service, path, interface, method,
                                    signature, body)

        bus, spawned = DenyBus(), []
        _adapter(bus, spawned).restore_window(Window(terminal="konsole", tabs=(
            _tab(replay="claude --resume xyz"),
        )))
        err = capsys.readouterr().err
        assert "EnableSecuritySensitiveDBusAPI" in err
