"""Tests for the schema dataclasses — pure data, no I/O.

These tests verify round-trip serialization (State -> dict -> State is
identity) and basic shape invariants.
"""

from __future__ import annotations

import json
import pytest

from tabkeep.schema import (
    Geometry, Intent, Tab, Window, State,
)


# -- Geometry ----------------------------------------------------------

class TestGeometry:
    def test_round_trip(self):
        g = Geometry(x=10, y=20, w=800, h=600, desktop=2, activity="focus")
        d = g.to_dict()
        g2 = Geometry.from_dict(d)
        assert g == g2

    def test_defaults(self):
        g = Geometry.from_dict({"x": 0, "y": 0, "w": 100, "h": 100})
        assert g.desktop == 0
        assert g.activity == ""

    def test_omitted_keys_use_defaults(self):
        g = Geometry.from_dict({"x": 1, "y": 2, "w": 3, "h": 4})
        assert g == Geometry(x=1, y=2, w=3, h=4)


# -- Intent ------------------------------------------------------------

class TestIntent:
    def test_none_factory(self):
        i = Intent.none()
        assert i.kind == "none"
        assert i.session_id == ""
        assert i.replay == ""
        assert i.extra == {}

    def test_claude_round_trip(self):
        i = Intent(
            kind="claude",
            session_id="abc-123",
            replay="claude -r abc-123",
            extra={"model": "opus"},
        )
        i2 = Intent.from_dict(i.to_dict())
        assert i == i2

    def test_omits_empty_fields_in_dict(self):
        i = Intent(kind="none")
        d = i.to_dict()
        assert d == {"kind": "none"}
        # round-trip still works
        assert Intent.from_dict(d) == i


# -- Tab ---------------------------------------------------------------

class TestTab:
    def test_minimal(self):
        t = Tab(title="x", cwd="/tmp")
        d = t.to_dict()
        assert d["title"] == "x"
        assert d["cwd"] == "/tmp"
        assert d["shell_pid"] == 0
        assert d["profile"] == ""
        assert d["intent"] == {"kind": "none"}

    def test_round_trip(self):
        t = Tab(
            title="claude-projx",
            cwd="/home/rsx/Desktop/projx",
            shell_pid=12345,
            profile="Breeze",
            intent=Intent(kind="claude",
                          session_id="abc",
                          replay="claude -r abc"),
        )
        assert Tab.from_dict(t.to_dict()) == t


# -- Window ------------------------------------------------------------

class TestWindow:
    def test_empty(self):
        w = Window(terminal="konsole")
        d = w.to_dict()
        assert d["terminal"] == "konsole"
        assert d["tabs"] == []
        assert d["geometry"] is None

    def test_round_trip_with_tabs(self):
        w = Window(
            terminal="konsole",
            terminal_pid=999,
            kwin_handle="0x1a00001",
            geometry=Geometry(x=0, y=0, w=1200, h=800),
            tabs=(
                Tab(title="a", cwd="/tmp/a"),
                Tab(title="b", cwd="/tmp/b",
                    intent=Intent(kind="opencode",
                                  session_id="ses_xyz",
                                  replay="opencode -s ses_xyz")),
            ),
        )
        assert Window.from_dict(w.to_dict()) == w


# -- State -------------------------------------------------------------

class TestState:
    def test_now_serializes_to_json(self):
        s = State.now(
            trigger="manual",
            host="laptop",
            windows=(
                Window(
                    terminal="konsole",
                    tabs=(Tab(title="t", cwd="/tmp"),),
                ),
            ),
        )
        # Must be JSON-clean (no sets, no Path, etc.)
        payload = json.dumps(s.to_dict())
        parsed = json.loads(payload)
        assert parsed["version"] == 1
        assert parsed["host"] == "laptop"
        assert parsed["windows"][0]["tabs"][0]["cwd"] == "/tmp"

    def test_empty_state_round_trip(self):
        s = State()
        assert State.from_dict(s.to_dict()) == s

    def test_windows_are_tuple(self):
        # Tuple for immutability + hashability
        s = State(windows=(Window(terminal="kitty"),))
        assert isinstance(s.windows[0].tabs, tuple)
