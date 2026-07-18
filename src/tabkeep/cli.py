"""tabkeep CLI — save, restore, status, list, clean, edit.

Subcommands (kept minimal on purpose):
    save      Snapshot current terminal windows -> state.json
    restore   Re-open windows from state.json
    status    Show summary of the latest state
    list      Show all historical snapshots
    clean     Remove old snapshots (keep N most recent)
    edit      Open state.json in $EDITOR

KWin / Konsole DBus integration is optional: if it can't be imported
(e.g. on a non-KDE system, or DBus unavailable), the CLI falls back
to "no KWin data" — useful for unit tests and CI.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path

from . import __version__
from . import paths
from .schema import State
from .snapshot import snapshot, TERMINAL_APP_IDS
from .restore import restore
from .adapters.generic import GenericAdapter
from .adapters.konsole import KonsoleAdapter
from .adapters.ghostty import GhosttyAdapter
from .real_proc import RealProcSource
from .real_proc_terminals import ProcWindowSource, CompositeWindowSource
from .intent import default_detectors


# -- Subcommands --------------------------------------------------------

def cmd_save(args: argparse.Namespace) -> int:
    paths.ensure_dirs()

    detectors = default_detectors(
        claude=True, opencode=True, pi=True, raw=args.raw_intent,
    )

    # Konsole (rich D-Bus tabs) is optional; ghostty & friends are found
    # by scanning /proc. Combine whatever is available.
    konsole = _try_konsole()
    window_source = CompositeWindowSource([konsole, ProcWindowSource()])

    # `konsole` is only consulted for konsole windows' tabs; a null stub
    # is fine when Konsole isn't running.
    state = snapshot(
        kwin=window_source,
        proc=RealProcSource(),
        konsole=konsole or _NullKonsole(),
        intent_detectors=detectors,
        trigger=args.trigger or "manual",
        host=socket.gethostname(),
    )

    # Timer saves must never destroy state the user hasn't had a chance
    # to restore. Manual saves always win.
    state_file = paths.state_file()
    if args.trigger == "timer" and state_file.is_file():
        reason = timer_save_skip_reason(
            new_has_windows=bool(state.windows),
            prev_saved_ts=_state_saved_ts(state_file),
            boot_ts=_boot_time(),
            restored_since_boot=_restored_since_boot(),
        )
        if reason:
            print(f"tabkeep: {reason}; keeping previous state "
                  f"(run `tabkeep restore` or `tabkeep save` to resume)")
            return 0

    # Atomic write: tmp + rename, so a crash mid-write doesn't corrupt state.
    tmp = state_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state.to_dict(), indent=2))
    tmp.replace(state_file)

    # Also keep a time-stamped copy in history/
    if not args.no_history:
        ts = state.saved_at.replace(":", "").replace("+", "_")
        hist = paths.history_dir() / f"state-{ts}.json"
        hist.write_text(json.dumps(state.to_dict(), indent=2))

    n_windows = len(state.windows)
    n_tabs = sum(len(w.tabs) for w in state.windows)
    print(f"saved: {n_windows} window(s), {n_tabs} tab(s) → {state_file}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    state_file = Path(args.state_file) if args.state_file else paths.state_file()
    if not state_file.is_file():
        print(f"tabkeep: no state file at {state_file}", file=sys.stderr)
        return 1

    state = State.from_dict(json.loads(state_file.read_text()))

    restore(
        state,
        adapter_map={
            "konsole": KonsoleAdapter(dry_run=args.dry_run),
            "ghostty": GhosttyAdapter(dry_run=args.dry_run),
        },
        fallback=GenericAdapter(dry_run=args.dry_run),
        dry_run=args.dry_run,
    )

    if not args.dry_run:
        # Marks pre-boot state as consumed so timer saves may resume.
        paths.ensure_dirs()
        _restore_marker().touch()

    n = sum(len(w.tabs) for w in state.windows)
    print(f"restored {n} tab(s) from {state_file}"
          + (" [dry-run]" if args.dry_run else ""))
    return 0


# -- Timer-save guard ---------------------------------------------------

def timer_save_skip_reason(*, new_has_windows: bool, prev_saved_ts: float,
                           boot_ts: float,
                           restored_since_boot: bool) -> str | None:
    """Why a timer save must not overwrite state.json (None = go ahead).

    Two protected situations:
    - the new snapshot is empty (Konsole already closed, e.g. shutdown)
    - state.json predates this boot and hasn't been restored yet — the
      post-reboot Konsole would clobber the very tabs the user wants back
    """
    if not new_has_windows:
        return "no terminal windows found"
    if prev_saved_ts < boot_ts and not restored_since_boot:
        return "state is from before this boot and not restored yet"
    return None


def _boot_time() -> float:
    """Boot time as a unix timestamp (btime from /proc/stat)."""
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except OSError:
        pass
    return 0.0


def _state_saved_ts(state_file: Path) -> float:
    """saved_at of an existing state file as a unix timestamp (0.0 if unreadable)."""
    try:
        from datetime import datetime
        raw = json.loads(state_file.read_text()).get("saved_at", "")
        return datetime.fromisoformat(raw).timestamp()
    except (OSError, ValueError, json.JSONDecodeError):
        return 0.0


def _restore_marker() -> Path:
    return paths.state_dir() / "restored"


def _restored_since_boot() -> bool:
    marker = _restore_marker()
    return marker.is_file() and marker.stat().st_mtime >= _boot_time()


def cmd_status(args: argparse.Namespace) -> int:
    state_file = paths.state_file()
    if not state_file.is_file():
        print("tabkeep: no state saved yet", file=sys.stderr)
        return 1

    state = State.from_dict(json.loads(state_file.read_text()))
    print(f"version:    {state.version}")
    print(f"saved_at:   {state.saved_at}")
    print(f"trigger:    {state.trigger}")
    print(f"host:       {state.host or '?'}")
    print(f"windows:    {len(state.windows)}")
    for i, w in enumerate(state.windows):
        print(f"  [{i}] {w.terminal} pid={w.terminal_pid} "
              f"geom={w.geometry} tabs={len(w.tabs)}")
        for j, t in enumerate(w.tabs):
            intent = f" → {t.intent.kind}"
            if t.intent.session_id:
                intent += f"({t.intent.session_id[:8]}…)"
            print(f"      [{j}] {t.title!r} cwd={t.cwd}{intent}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    paths.ensure_dirs()
    files = sorted(paths.history_dir().glob("state-*.json"))
    for f in files:
        try:
            s = State.from_dict(json.loads(f.read_text()))
            n = sum(len(w.tabs) for w in s.windows)
            print(f"{s.saved_at}  {s.trigger:6}  {len(s.windows)}w {n}t  {f.name}")
        except Exception as e:
            print(f"{f.name}: error: {e}", file=sys.stderr)
    return 0


def cmd_clean(args: argparse.Namespace) -> int:
    files = sorted(paths.history_dir().glob("state-*.json"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    keep = set(files[: args.keep])
    removed = 0
    for f in files:
        if f not in keep:
            f.unlink()
            removed += 1
    print(f"removed {removed} old snapshot(s); kept {len(keep)}")
    return 0


def cmd_edit(args: argparse.Namespace) -> int:
    editor = os.environ.get("EDITOR", "vi")
    state_file = paths.state_file()
    if not state_file.is_file():
        print("tabkeep: no state file to edit", file=sys.stderr)
        return 1
    os.execvp(editor, [editor, str(state_file)])


def cmd_version(args: argparse.Namespace) -> int:
    print(f"tabkeep {__version__}")
    return 0


# -- DBus sources (lazy) -----------------------------------------------

def _try_konsole():
    """Return a live Konsole DBus source, or None if Konsole/DBus is absent."""
    try:
        from .real_konsole import RealKonsole
        return RealKonsole()
    except Exception:
        return None


class _NullKonsole:
    """Stand-in when Konsole isn't running — never asked for tabs in practice."""

    def list_windows(self) -> list:
        return []

    def list_tabs(self, window) -> list:
        return []


# -- Argparse ----------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tabkeep",
        description="Save & restore terminal tabs (CWD + intent + geometry) across sessions.",
    )
    p.add_argument("--version", action="store_true",
                   help="print version and exit")
    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("save", help="snapshot current terminal windows")
    sp.add_argument("--trigger", choices=("manual", "timer", "logout", "crash"),
                   default="manual")
    sp.add_argument("--raw-intent", action="store_true",
                   help="also capture raw command lines (off by default)")
    sp.add_argument("--no-history", action="store_true",
                   help="don't keep a time-stamped copy in history/")
    sp.set_defaults(func=cmd_save)

    rp = sub.add_parser("restore", help="re-open tabs from the last snapshot")
    rp.add_argument("--state-file", help="path to state.json (default: latest)")
    rp.add_argument("--dry-run", action="store_true",
                    help="print what would be restored, don't spawn")
    rp.set_defaults(func=cmd_restore)

    sub.add_parser("status", help="show summary of the latest snapshot"
                  ).set_defaults(func=cmd_status)

    sub.add_parser("list", help="list all historical snapshots"
                  ).set_defaults(func=cmd_list)

    cp = sub.add_parser("clean", help="remove old snapshots, keep N most recent")
    cp.add_argument("--keep", type=int, default=10,
                    help="number of snapshots to keep (default: 10)")
    cp.set_defaults(func=cmd_clean)

    sub.add_parser("edit", help="open state.json in $EDITOR"
                  ).set_defaults(func=cmd_edit)

    sub.add_parser("version", help="print version"
                  ).set_defaults(func=cmd_version)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.version:
        return cmd_version(args)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
