"""Real /proc source — reads cwd, comm, cmdline, ppid from /proc/<pid>/.

On Linux, every process has:
    /proc/<pid>/cwd      -> symlink to current working directory
    /proc/<pid>/comm     -> process name (truncated to 15 chars)
    /proc/<pid>/cmdline  -> NUL-separated argv
    /proc/<pid>/status   -> human-readable key:value pairs (we use PPid)
    /proc/<pid>/task/     -> per-thread subdirs (we walk these for children)

The children() function uses /proc/<pid>/task/<tid>/children since
Linux 3.5 — this gives us the *child processes* of a pid directly,
which is much cheaper than scanning all of /proc and matching PPid.

If `/proc/<pid>/task/<tid>/children` doesn't exist, we fall back to
linear scan of /proc (slower but works on older kernels / containers).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcInfo:
    cwd: str
    comm: str
    cmdline: list[str]
    ppid: int


def _read_cmdline(pid: int) -> list[str]:
    """argv as a list of strings. Empty list if process is a zombie / unreadable."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return []
    if not raw:
        return []
    # NUL-separated; trailing NUL is omitted, so handle that
    parts = raw.split(b"\x00")
    # Drop the trailing empty entry (cmdlines end with \0)
    if parts and parts[-1] == b"":
        parts = parts[:-1]
    return [p.decode("utf-8", errors="replace") for p in parts]


def _read_comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return ""


def _read_cwd(pid: int) -> str:
    """Read /proc/<pid>/cwd. Returns "" if unreadable."""
    try:
        target = Path(f"/proc/{pid}/cwd").resolve()
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        return ""
    return str(target)


def _read_ppid(pid: int) -> int:
    """PPid from /proc/<pid>/status. 0 if unreadable or "0"."""
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return 0
    for line in text.splitlines():
        if line.startswith("PPid:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return 0
    return 0


def info(pid: int) -> ProcInfo | None:
    """Read process metadata. Returns None if process is gone."""
    cwd = _read_cwd(pid)
    comm = _read_comm(pid)
    if not comm and not cwd:
        return None
    return ProcInfo(
        cwd=cwd,
        comm=comm,
        cmdline=_read_cmdline(pid),
        ppid=_read_ppid(pid),
    )


def children(pid: int) -> list[int]:
    """Return direct child PIDs of `pid`.

    Tries the fast path first: /proc/<pid>/task/<main_tid>/children.
    Falls back to scanning all of /proc if unavailable (containers,
    old kernels).
    """
    try:
        task_dir = Path(f"/proc/{pid}/task")
        if task_dir.is_dir():
            # A child forked by a multithreaded process is listed under the
            # `children` file of the *thread* that forked it — so aggregate
            # across every tid, don't stop at the first non-empty one.
            found = False
            out: list[int] = []
            for tid_dir in task_dir.iterdir():
                children_file = tid_dir / "children"
                if children_file.is_file():
                    found = True
                    for tok in children_file.read_text().split():
                        try:
                            out.append(int(tok))
                        except ValueError:
                            pass
            if found:
                return out
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        pass

    # Fallback: scan all /proc/*/status for PPid == pid
    out: list[int] = []
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                cp = int(entry.name)
            except ValueError:
                continue
            if _read_ppid(cp) == pid:
                out.append(cp)
    except (FileNotFoundError, PermissionError, OSError):
        pass
    return out


# Adapter class so callers can pass an instance instead of module functions.

class RealProcSource:
    """Concrete ProcSource wrapping the module-level functions.

    Useful for dependency injection and for tests that want to mock.
    """

    def info(self, pid: int) -> ProcInfo | None:
        return info(pid)

    def children(self, pid: int) -> list[int]:
        return children(pid)
