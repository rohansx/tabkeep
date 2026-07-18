"""Real Konsole D-Bus source — windows + tabs, no KWin needed.

Konsole exposes everything we need on the session bus:

    org.kde.konsole-<pid>            one bus name per Konsole process
      /Windows/<n>                   org.kde.konsole.Window.sessionList() -> ["1", "2", ...]
      /Sessions/<n>                  org.kde.konsole.Session.processId()  -> shell pid
                                     org.kde.konsole.Session.title(1)     -> displayed title
                                     org.kde.konsole.Session.profile()    -> profile name

The shell's cwd comes from /proc/<processId>/cwd.

One Konsole *process* can host several *windows* (default KDE setup runs
a single process), so we enumerate /Windows/<n> per service and group
sessions by window — the thing the KWin-based design never got working.

`RealKonsole` satisfies both the KWinSource protocol (list_windows) and
the KonsoleDBus protocol (list_tabs) from snapshot.py.

ponytail: geometry is not exposed over Konsole's D-Bus, so windows get a
zero Geometry; add a KWin source later if per-window placement matters.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from jeepney import DBusAddress, new_method_call
from jeepney.io.blocking import open_dbus_connection

_KONSOLE_PREFIX = "org.kde.konsole-"


@dataclass(frozen=True)
class KonsoleWindowInfo:
    """Satisfies snapshot.KWinWindow for a single Konsole window."""

    handle: str                      # "org.kde.konsole-3129:/Windows/1"
    pid: int
    service: str
    window_path: str
    session_ids: tuple[str, ...]
    app_id: str = "konsole"
    geometry: tuple[int, int, int, int] = (0, 0, 0, 0)
    desktop: int = 0
    activity: str = ""


@dataclass(frozen=True)
class KonsoleTabInfo:
    """Satisfies snapshot.KonsoleTab."""

    title: str
    cwd: str
    session_pid: int
    profile: str = ""


class RealKonsole:
    """Live Konsole D-Bus client. One instance = one bus connection."""

    def __init__(self) -> None:
        self._bus = open_dbus_connection(bus="SESSION")

    # -- low-level ------------------------------------------------------

    def call(self, service: str, path: str, interface: str, method: str,
              signature: str | None = None, body: tuple = ()) -> tuple:
        addr = DBusAddress(path, bus_name=service, interface=interface)
        msg = new_method_call(addr, method, signature, body)
        return self._bus.send_and_get_reply(msg).body

    def _child_nodes(self, service: str, path: str) -> list[str]:
        (xml_text,) = self.call(
            service, path, "org.freedesktop.DBus.Introspectable", "Introspect")
        root = ET.fromstring(xml_text)
        return [n.get("name", "") for n in root.findall("node") if n.get("name")]

    def _konsole_services(self) -> list[str]:
        (names,) = self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "ListNames")
        return [n for n in names if n.startswith(_KONSOLE_PREFIX)]

    # -- KWinSource protocol -------------------------------------------

    def list_windows(self) -> list[KonsoleWindowInfo]:
        windows: list[KonsoleWindowInfo] = []
        for service in self._konsole_services():
            try:
                pid = int(service.removeprefix(_KONSOLE_PREFIX))
            except ValueError:
                continue
            for node in self._child_nodes(service, "/Windows"):
                path = f"/Windows/{node}"
                try:
                    (sessions,) = self.call(
                        service, path, "org.kde.konsole.Window", "sessionList")
                except Exception:
                    continue
                windows.append(KonsoleWindowInfo(
                    handle=f"{service}:{path}",
                    pid=pid,
                    service=service,
                    window_path=path,
                    session_ids=tuple(str(s) for s in sessions),
                ))
        return windows

    # -- KonsoleDBus protocol ------------------------------------------

    def list_tabs(self, window: KonsoleWindowInfo) -> list[KonsoleTabInfo]:
        tabs: list[KonsoleTabInfo] = []
        for sid in window.session_ids:
            path = f"/Sessions/{sid}"
            try:
                (shell_pid,) = self.call(
                    window.service, path, "org.kde.konsole.Session", "processId")
                (title,) = self.call(
                    window.service, path, "org.kde.konsole.Session", "title",
                    "i", (1,))
                (profile,) = self.call(
                    window.service, path, "org.kde.konsole.Session", "profile")
            except Exception:
                continue
            if shell_pid <= 0:
                continue
            try:
                cwd = str(Path(f"/proc/{shell_pid}/cwd").resolve())
            except OSError:
                cwd = ""
            if not cwd:
                continue
            tabs.append(KonsoleTabInfo(
                title=str(title),
                cwd=cwd,
                session_pid=int(shell_pid),
                profile=str(profile),
            ))
        return tabs
