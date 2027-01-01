# tests/support/desktop_bus.py
# Purpose: A desktop standing in on a D-Bus session bus of the test's own: its global shortcuts (the portal, which asks
#   a person who answers as the test says), its notifications and its status area. Nothing of the desktop of whoever
#   runs the tests is asked, told or changed: the programs the test starts find this bus alone.
# Used by: tests/entries/test_jcode_desktop.py, tests/entries/test_jcode_voice.py, tests/ui/test_entry_desktop_ui.py.

from __future__ import annotations

import contextlib
import itertools
import os
import subprocess
import threading
import time
from pathlib import Path

# (Its policy is the one desktops have: it brings an answer nobody asked for too.)
CONF = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:path={at}</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy>
</busconfig>
"""
PORTAL, NOTES, WATCHER = ("org.freedesktop.portal.Desktop", "org.freedesktop.Notifications",
                          "org.kde.StatusNotifierWatcher")
SHORTCUTS, ITEM = "org.freedesktop.portal.GlobalShortcuts", "org.kde.StatusNotifierItem"


# Waits until ``what()`` is true. Returns: What it gave. Errors: AssertionError after ``most`` seconds.
def until(what, most: float = 10.0):
    end = time.monotonic() + most
    while not (got := what()):
        assert time.monotonic() < end, f"it never came: {what}"
        time.sleep(0.02)
    return got


# The bus and what stands on it. ``names``: which of the three there are. ``keys``: what the person gives the key
# ("" for none; None: they close the question). ``asks``: an event the question waits for. ``inhibited``:
# notifications are kept back.
class Desktop:

    def __init__(self, folder: Path, names=(PORTAL, NOTES, WATCHER), keys: str | None = "Ctrl+Alt+Space") -> None:
        folder.mkdir(parents=True, exist_ok=True)
        # (A Unix socket's path is short.)
        self.at = Path(f"/tmp/hk-bus-{os.getpid()}-{time.monotonic_ns() % 10**9}")
        (folder / "bus.conf").write_text(CONF.format(at=self.at), "utf-8")
        self.program = subprocess.Popen(["dbus-daemon", f"--config-file={folder / 'bus.conf'}", "--nofork"],
                                        stderr=subprocess.DEVNULL)
        self.address = f"unix:path={self.at}"
        self.keys, self.inhibited, self.shows = keys, False, True
        self.asks = threading.Event()
        self.asks.set()
        self.notes: list[dict] = []         # each notification as it was shown, changed ones again
        self.gone: list[int] = []
        self.bound: list[tuple] = []        # the shortcuts asked for: (session, id, its options)
        self.sessions: dict[str, bool] = {}     # its sessions, and whether each is open
        self.configured: list[str] = []
        self.items: list[str] = []
        self.apps: list[str] = []
        self._ids, self._serial, self._send = itertools.count(1), itertools.count(5000), threading.Lock()
        self._answers: dict[int, list] = {}
        until(self.at.exists)
        from jeepney.io.blocking import open_dbus_connection

        self.conn = open_dbus_connection(self.address)
        for name in names:
            self.own(name)
        threading.Thread(target=self._run, daemon=True).start()

    def own(self, name: str) -> None:
        from jeepney import DBusAddress, new_method_call

        self._say(new_method_call(DBusAddress("/org/freedesktop/DBus", "org.freedesktop.DBus", "org.freedesktop.DBus"),
                                  "RequestName", "su", (name, 4)))

    def close(self) -> None:
        self.program.terminate()
        self.program.wait(5)
        self.at.unlink(missing_ok=True)

    def _say(self, msg) -> int:
        with self._send:
            n = next(self._serial)
            self.conn.send(msg, serial=n)
        return n

    def signal(self, path: str, interface: str, member: str, signature: str, body: tuple) -> None:
        from jeepney import DBusAddress, new_signal

        self._say(new_signal(DBusAddress(path, None, interface), member, signature, body))

    # Calls ``member`` of the icon ``name``. Returns: What it answers, None when it answers nothing.
    def ask(self, name: str, interface: str, member: str, signature: str | None = None, body: tuple = ()):
        from jeepney import DBusAddress, new_method_call

        got: list = []
        msg = new_method_call(DBusAddress("/StatusNotifierItem", name, interface), member, signature, body)
        with self._send:
            n = next(self._serial)
            self._answers[n] = got
            self.conn.send(msg, serial=n)
        end = time.monotonic() + 5
        while not got and time.monotonic() < end:
            time.sleep(0.01)
        return got[0] if got else None

    # Returns: What the icon shows now: {"title", "text", "pictures"}; None with no icon there.
    def icon(self) -> dict | None:
        for name in reversed(self.items):
            got = self.ask(name, "org.freedesktop.DBus.Properties", "GetAll", "s", (ITEM,))
            if isinstance(got, tuple) and got and isinstance(got[0], dict):
                return {"title": got[0]["Title"][1], "text": got[0]["ToolTip"][1][3], "pictures": got[0]["IconPixmap"][1]}
        return None

    def click(self) -> None:
        self.ask(self.items[-1], ITEM, "Activate", "ii", (0, 0))

    # Presses or lets go the key the person gave.
    def key(self, down: bool, session: str = "", name: str = "") -> None:
        session = session or next(s for s, open_ in reversed(self.sessions.items()) if open_)
        self.signal("/org/freedesktop/portal/desktop", SHORTCUTS, "Activated" if down else "Deactivated", "osta{sv}",
                    (session, name or self.bound[-1][1], 1, {}))

    def _run(self) -> None:
        from jeepney import HeaderFields, MessageType

        while True:
            try:
                msg = self.conn.receive()
            except (OSError, ValueError, EOFError):
                return
            f = msg.header.fields
            if msg.header.message_type in (MessageType.method_return, MessageType.error):
                got = self._answers.pop(f.get(HeaderFields.reply_serial), None)
                if got is not None:
                    got.append(msg.body if msg.header.message_type is MessageType.method_return
                               else str(f.get(HeaderFields.error_name)))
            elif msg.header.message_type is MessageType.method_call:
                threading.Thread(target=self._answer, args=(
                    msg, f.get(HeaderFields.member), f.get(HeaderFields.interface), f.get(HeaderFields.path),
                    f.get(HeaderFields.sender)), daemon=True).start()

    def _answer(self, msg, member, interface, path, sender) -> None:
        from jeepney import new_error, new_method_return

        # (Whoever asked may be gone, and the bus with it, as a test ends.)
        with contextlib.suppress(OSError):
            got = self._does(msg, member, interface, path, sender)
            if got is not None:
                self._say(new_method_return(msg, *got) if got else new_error(
                    msg, "org.freedesktop.DBus.Error.UnknownMethod"))

    # Returns: (signature, body), () for what it does not have; None once it answered itself.
    def _does(self, msg, member, interface, path, sender):
        from jeepney import new_method_return

        body = msg.body
        if member == "Get":
            return {(SHORTCUTS, "version"): ("v", (("u", 2),)), (NOTES, "Inhibited"): ("v", (("b", self.inhibited),)),
                    (WATCHER, "IsStatusNotifierHostRegistered"): ("v", (("b", self.shows),))}.get(tuple(body), ())
        if member == "Register":
            self.apps.append(body[0])
            return None, ()
        if member == "Notify":
            n = body[1] or next(self._ids)
            self.notes.append({"id": n, "title": body[3], "text": body[4]})
            return "u", (n,)
        if member == "CloseNotification":
            self.gone.append(body[0])
            return None, ()
        if member == "RegisterStatusNotifierItem":
            self.items.append(body[0])
            return None, ()
        if member == "ConfigureShortcuts":
            self.configured.append(body[0])
            return None, ()
        if member == "Close" and path in self.sessions:
            self.sessions[path] = False
            return None, ()
        if interface == SHORTCUTS and member in ("CreateSession", "BindShortcuts"):
            options = body[-1]
            at = f"/org/freedesktop/portal/desktop/request/{sender[1:].replace('.', '_')}/{options['handle_token'][1]}"
            self._say(new_method_return(msg, "o", (at,)))
            if member == "CreateSession":
                session = f"/org/freedesktop/portal/desktop/session/{len(self.sessions)}"
                self.sessions[session] = True
                code, got = 0, {"session_handle": ("s", session)}
            else:
                self.bound += [(body[0], name, more) for name, more in body[1]]
                self.asks.wait(60)
                code = 1 if self.keys is None else 0
                got = {} if code else {"shortcuts": ("a(sa{sv})", [
                    (name, {"description": more["description"], "trigger_description": ("s", self.keys)})
                    for name, more in body[1]])}
            self.signal(at, "org.freedesktop.portal.Request", "Response", "ua{sv}", (code, got))
            return None
        return ()
