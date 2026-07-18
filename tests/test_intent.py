"""Tests for the intent detectors (Claude Code, opencode, pi, raw)."""

from __future__ import annotations

from pathlib import Path
import sys
import json
import time

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from tests.conftest import FakeProc  # noqa: E402

from tabkeep.intent import (  # noqa: E402
    ClaudeCodeDetector, OpencodeDetector, PiDetector, RawCommandDetector,
    encode_cwd_for_path, encode_cwd_pi, default_detectors,
)


# -- Path encoding -------------------------------------------------------

class TestEncodeCwd:
    def test_claude_style(self):
        # No trailing dash for Claude
        assert encode_cwd_for_path("/home/rsx/projx") == "-home-rsx-projx"

    def test_pi_style(self):
        # pi: extra leading dash + double trailing dash (observed on disk)
        assert encode_cwd_pi("/home/rsx/projx") == "--home-rsx-projx--"

    def test_deep_path(self):
        assert encode_cwd_for_path("/home/rsx/Desktop/projx") \
            == "-home-rsx-Desktop-projx"


# -- Claude Code detector -----------------------------------------------

CLAUDE_UUID = "abc12345-1234-5678-9abc-def012345678"


def _make_claude_home(tmp_path: Path, *, cwd: str, sessions: dict[str, int]):
    """Create ~/.claude/projects/<encoded-cwd>/ with .jsonl files.

    sessions: {uuid: mtime_offset_seconds_from_now}. Most recent wins
    unless there's a tie, in which case we use sort stability.
    """
    claude_home = tmp_path / ".claude"
    proj = claude_home / "projects" / encode_cwd_for_path(cwd)
    proj.mkdir(parents=True)
    now = time.time()
    # Write older-then-newer so mtime ordering is unambiguous
    for uuid, age_sec in sorted(sessions.items(), key=lambda kv: -kv[1]):
        path = proj / f"{uuid}.jsonl"
        path.write_text(json.dumps({"type": "session",
                                     "sessionId": uuid}) + "\n")
        # age_sec is "seconds before now"
        mtime = now - age_sec
        os_utime = path.parent
        # Actually need to set mtime on the file
        import os
        os.utime(path, (mtime, mtime))
    return claude_home


class TestClaudeCodeDetector:
    def test_detects_claude_running_in_tab(self, tmp_path):
        cwd = "/home/rsx/projx"
        claude_home = _make_claude_home(tmp_path, cwd=cwd, sessions={
            CLAUDE_UUID: 60,             # older
            "older00-1111-2222-3333-444455556666": 3600,  # older still
        })

        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"], ppid=0),
            200: FakeProc.Info(cwd=cwd, comm="claude", cmdline=["claude"], ppid=100),
        })

        det = ClaudeCodeDetector(claude_home=claude_home)
        result = det.detect(shell_pid=100, cwd=cwd, proc=proc)

        assert result is not None
        assert result["kind"] == "claude"
        assert result["session_id"] == CLAUDE_UUID
        assert result["replay"] == f"claude --resume {CLAUDE_UUID}"

    def test_no_detection_when_claude_not_running(self, tmp_path):
        cwd = "/home/rsx/projx"
        claude_home = _make_claude_home(tmp_path, cwd=cwd, sessions={
            CLAUDE_UUID: 60,
        })
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
        })
        det = ClaudeCodeDetector(claude_home=claude_home)
        assert det.detect(shell_pid=100, cwd=cwd, proc=proc) is None

    def test_no_detection_when_no_sessions_dir(self, tmp_path):
        cwd = "/home/rsx/projx"
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="claude", cmdline=["claude"], ppid=100),
        })
        det = ClaudeCodeDetector(claude_home=tmp_path / "empty")
        # claude IS running but we have no storage → no detection
        assert det.detect(shell_pid=100, cwd=cwd, proc=proc) is None

    def test_ignores_non_uuid_filenames(self, tmp_path):
        cwd = "/home/rsx/projx"
        claude_home = tmp_path / ".claude"
        proj = claude_home / "projects" / encode_cwd_for_path(cwd)
        proj.mkdir(parents=True)
        # Only non-UUID file present
        (proj / "not-a-uuid.jsonl").write_text("{}")
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="claude", cmdline=["claude"], ppid=100),
        })
        det = ClaudeCodeDetector(claude_home=claude_home)
        assert det.detect(shell_pid=100, cwd=cwd, proc=proc) is None


# -- opencode detector --------------------------------------------------

def _make_opencode_db(tmp_path: Path, *, rows: list[tuple[str, str, int]]) -> Path:
    """Create a fake opencode.db with a `session` table.

    rows: list of (session_id, directory, time_updated).
    Most-recently-updated wins for a given CWD.
    """
    import sqlite3
    db_path = tmp_path / "opencode.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE session (id TEXT, directory TEXT, time_updated INTEGER)")
    for sid, directory, t in rows:
        conn.execute("INSERT INTO session VALUES (?, ?, ?)", (sid, directory, t))
    conn.commit()
    conn.close()
    return db_path


class TestOpencodeDetector:
    def test_detects_opencode(self, tmp_path):
        cwd = "/home/rsx/projx"
        db = _make_opencode_db(tmp_path, rows=[
            ("ses_AAAAAAAAAAAA1aaaaaaaaaaaa", "/other", 100),
            ("ses_BBBBBBBBBBBB2bbbbbbbbbbbb", cwd, 200),
            ("ses_CCCCCCCCCCCC3cccccccccccc", cwd, 300),  # newest in cwd
        ])
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="opencode",
                                cmdline=["/usr/bin/opencode"], ppid=100),
        })
        det = OpencodeDetector(opencode_home=tmp_path, sqlite_path=db)
        result = det.detect(shell_pid=100, cwd=cwd, proc=proc)
        assert result is not None
        assert result["kind"] == "opencode"
        assert result["session_id"] == "ses_CCCCCCCCCCCC3cccccccccccc"
        assert result["replay"] == "opencode -s ses_CCCCCCCCCCCC3cccccccccccc"

    def test_no_detection_when_no_db(self, tmp_path):
        cwd = "/home/rsx/projx"
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="opencode",
                                cmdline=["opencode"], ppid=100),
        })
        det = OpencodeDetector(opencode_home=tmp_path,
                                sqlite_path=tmp_path / "missing.db")
        assert det.detect(shell_pid=100, cwd=cwd, proc=proc) is None

    def test_no_detection_for_other_cwd(self, tmp_path):
        cwd = "/home/rsx/projx"
        db = _make_opencode_db(tmp_path, rows=[
            ("ses_AAAAAAAAAAAA1aaaaaaaaaaaa", "/elsewhere", 999),
        ])
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="opencode",
                                cmdline=["opencode"], ppid=100),
        })
        det = OpencodeDetector(opencode_home=tmp_path, sqlite_path=db)
        assert det.detect(shell_pid=100, cwd=cwd, proc=proc) is None


# -- pi detector --------------------------------------------------------

def _make_pi_home(tmp_path: Path, *, cwd: str,
                   sessions: dict[str, int]) -> Path:
    """Create ~/.pi/agent/sessions/<encoded-cwd-with-trailing>/."""
    pi_home = tmp_path / ".pi"
    proj = pi_home / "agent" / "sessions" / encode_cwd_pi(cwd)
    proj.mkdir(parents=True)
    import os
    now = time.time()
    for uuid, age_sec in sorted(sessions.items(), key=lambda kv: -kv[1]):
        path = proj / f"2026-07-18T12-00-00-000Z_{uuid}.jsonl"
        path.write_text("{}\n")
        mtime = now - age_sec
        os.utime(path, (mtime, mtime))
    return pi_home


class TestPiDetector:
    def test_detects_pi(self, tmp_path):
        cwd = "/home/rsx/projx"
        pi_home = _make_pi_home(tmp_path, cwd=cwd, sessions={
            "0a1b2c3d-4e5f-6789-abcd-ef0123456789": 60,
        })
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="pi", cmdline=["/usr/bin/pi"], ppid=100),
        })
        det = PiDetector(pi_home=pi_home)
        result = det.detect(shell_pid=100, cwd=cwd, proc=proc)
        assert result is not None
        assert result["kind"] == "pi"
        assert result["session_id"] == "0a1b2c3d-4e5f-6789-abcd-ef0123456789"
        assert result["replay"] == "pi --session 0a1b2c3d-4e5f-6789-abcd-ef0123456789"

    def test_pi_not_detected_when_not_running(self, tmp_path):
        cwd = "/home/rsx/projx"
        pi_home = _make_pi_home(tmp_path, cwd=cwd, sessions={
            "0a1b2c3d-4e5f-6789-abcd-ef0123456789": 60,
        })
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
        })
        det = PiDetector(pi_home=pi_home)
        assert det.detect(shell_pid=100, cwd=cwd, proc=proc) is None


# -- Generic / raw ------------------------------------------------------

class TestRawCommandDetector:
    def test_detects_allowed_command(self):
        cwd = "/home/rsx/projx"
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="npm", cmdline=["npm", "run", "dev"], ppid=100),
        })
        det = RawCommandDetector()
        result = det.detect(shell_pid=100, cwd=cwd, proc=proc)
        assert result is not None
        assert result["kind"] == "raw"
        assert "npm run dev" in result["replay"]

    def test_ignores_disallowed_command(self):
        cwd = "/home/rsx/projx"
        proc = FakeProc({
            100: FakeProc.Info(cwd=cwd, comm="bash", cmdline=["bash"]),
            200: FakeProc.Info(cwd=cwd, comm="rm", cmdline=["rm", "-rf", "/"], ppid=100),
        })
        det = RawCommandDetector()
        assert det.detect(shell_pid=100, cwd=cwd, proc=proc) is None


# -- Registry -----------------------------------------------------------

class TestDefaultRegistry:
    def test_default_includes_three(self):
        dets = default_detectors()
        kinds = [d.kind for d in dets]
        assert kinds == ["claude", "opencode", "pi"]

    def test_raw_opt_in(self):
        dets = default_detectors(raw=True)
        assert dets[-1].kind == "raw"

    def test_can_disable_each(self):
        dets = default_detectors(claude=False, opencode=False, pi=True)
        assert [d.kind for d in dets] == ["pi"]
