# adapters/jcode_adapter/bus.py
# Purpose: What jcode's desktop helpers (desktop.py) ask of the person's desktop, over one lasting connection to
#   its session bus (D-Bus):
#   * the talk key, by the desktop's own global shortcuts (org.freedesktop.portal.GlobalShortcuts: KDE,
#     GNOME 48 and later, Hyprland), which tells when it is pressed and when it is let go. The desktop asks the
#     person for the key and keeps it; Haskap is told of that one alone, and of no other key;
#   * a notification, which says that jcode listens before anything is recorded;
#   * the icon in the status area (org.kde.StatusNotifierItem), which a click pauses.
#   It is opened when one of them is switched on, and not before: jeepney, which speaks the protocol, is
#   loaded here alone.
# Used by: adapters/jcode_adapter/desktop.py, tests/entries/test_jcode_desktop.py (on a bus of its own).

from __future__ import annotations

import contextlib
import itertools
import os
import queue
import re
import secrets
import threading
import time

PORTAL, PORTAL_AT = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
SHORTCUTS, REQUEST = "org.freedesktop.portal.GlobalShortcuts", "org.freedesktop.portal.Request"
NOTES, NOTES_AT = "org.freedesktop.Notifications", "/org/freedesktop/Notifications"
WATCHER, ITEM, ITEM_AT = "org.kde.StatusNotifierWatcher", "org.kde.StatusNotifierItem", "/StatusNotifierItem"
DBUS, DBUS_AT = "org.freedesktop.DBus", "/org/freedesktop/DBus"
PROPERTIES = "org.freedesktop.DBus.Properties"
# The name Haskap's desktop app is installed by, which the desktop keeps the key under.
APP = "Haskap"
# The shortcut's id, and the keys offered for it (the desktop's own way to write them).
KEY, OFFERED = "jcode-talk", "CTRL+ALT+space"
# How long an answer may take, and one the person gives, in seconds.
ANSWER_S, PERSON_S = 5.0, 600.0


# What the desktop refused: ``name`` its error's.
class Refused(Exception):
    def __init__(self, name: str, said: str = "") -> None:
        super().__init__(f"{name}: {said}" if said else name)
        self.name = name


# Whether this desktop can be asked at all (its session bus is there).
def there() -> bool:
    return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))


# Loaded at the first use. Returns: the library's module.
def _lib():
    import jeepney

    return jeepney


# The connection. ``on_end()`` is called once when it ends by itself.
class Bus:

    def __init__(self, on_end=lambda: None) -> None:
        from jeepney.io.blocking import open_dbus_connection

        self._conn = open_dbus_connection("SESSION", auth_timeout=ANSWER_S)
        self.name = self._conn.unique_name
        self._send = threading.Lock()
        self._serials = itertools.count(1000)
        self._waiting: dict[int, queue.SimpleQueue] = {}
        self._signals: list[tuple[str, str, str, object]] = []
        # Who had each name signals are heard from (a program's own name on the bus is never another's).
        self._owners: dict[str, set[str]] = {}
        self._objects: dict[tuple[str, str], object] = {}
        self._on_end, self._closed = on_end, False
        self._work: queue.SimpleQueue = queue.SimpleQueue()
        # (What is heard is worked on beside the reading: working on it may ask the desktop something.)
        threading.Thread(target=self._read, daemon=True, name="haskap-bus").start()
        threading.Thread(target=self._do, daemon=True, name="haskap-bus-work").start()

    def close(self) -> None:
        self._closed = True
        with contextlib.suppress(OSError):
            self._conn.sock.shutdown(2)
        self._work.put(None)

    def _post(self, msg) -> int:
        with self._send:
            serial = next(self._serials)
            self._conn.send(msg, serial=serial)
        return serial

    # Calls ``member`` of ``interface`` at ``path`` of ``dest``. An answer counts from ``dest`` alone, or from the bus (which
    #   says that nobody has that name): any program can send one under a number that it guessed, but under its own name.
    # Returns: What it answers. Errors: Refused, TimeoutError, OSError.
    def call(self, dest: str, path: str, interface: str, member: str, signature: str | None = None,
             body: tuple = (), wait: float = ANSWER_S) -> tuple:
        lib = _lib()
        msg = lib.new_method_call(lib.DBusAddress(path, dest, interface), member, signature, body)
        got: queue.SimpleQueue = queue.SimpleQueue()
        with self._send:
            serial = next(self._serials)
            self._waiting[serial] = got
            self._conn.send(msg, serial=serial)
        end = time.monotonic() + wait
        try:
            while (reply := got.get(timeout=max(0.0, end - time.monotonic()))) is not None:
                one = reply.header.fields.get(lib.HeaderFields.sender)
                if one in (DBUS, dest) or dest != DBUS and self._is_from(dest, one):
                    break
        except queue.Empty:
            raise TimeoutError(f"{member} was not answered") from None
        finally:
            self._waiting.pop(serial, None)
        if reply is None:
            raise ConnectionError("the desktop's bus ended")
        if reply.header.message_type is lib.MessageType.error:
            raise Refused(str(reply.header.fields.get(lib.HeaderFields.error_name) or ""),
                          str(reply.body[0]) if reply.body else "")
        return reply.body

    # Has ``fn(path, body, sender)`` called for each signal ``member`` of ``interface`` from ``sender``, and from no other
    #   program (one can send a signal to this connection itself, which the bus brings whatever was asked for here).
    def on(self, sender: str, interface: str, member: str, fn) -> None:
        self._signals.append((sender, interface, member, fn))
        self.call(DBUS, DBUS_AT, DBUS, "AddMatch", "s",
                  (f"type='signal',sender='{sender}',interface='{interface}',member='{member}'",))
        self._is_from(sender, "")

    # Returns: Whether ``one``, a program's own name on the bus, is who has or had the name ``name`` there.
    def _is_from(self, name: str, one: str) -> bool:
        if name == DBUS:
            return one == name
        had = self._owners.setdefault(name, set())
        if one not in had:
            with contextlib.suppress(Refused, TimeoutError, OSError):
                had.add(self.call(DBUS, DBUS_AT, DBUS, "GetNameOwner", "s", (name,))[0])
        return one in had

    # Answers calls of ``interface`` at ``path`` with ``fn(member, body)`` -> (signature, body), None for one it
    # does not have.
    def serve(self, path: str, interface: str, fn) -> None:
        self._objects[path, interface] = fn

    def signal(self, path: str, interface: str, member: str, signature: str | None = None, body: tuple = ()) -> None:
        lib = _lib()
        with contextlib.suppress(OSError):
            self._post(lib.new_signal(lib.DBusAddress(path, None, interface), member, signature, body))

    def _read(self) -> None:
        lib = _lib()
        fields = lib.HeaderFields
        with contextlib.suppress(OSError, ValueError, EOFError):
            while True:
                msg = self._conn.receive()
                kind = msg.header.message_type
                if kind in (lib.MessageType.method_return, lib.MessageType.error):
                    waits = self._waiting.get(msg.header.fields.get(fields.reply_serial))
                    if waits is not None:
                        waits.put(msg)
                else:
                    self._work.put(msg)
        for waits in list(self._waiting.values()):
            waits.put(None)
        self._work.put(None)
        with contextlib.suppress(OSError):
            self._conn.close()
        if not self._closed:
            self._on_end()

    def _do(self) -> None:
        lib = _lib()
        fields = lib.HeaderFields
        while (msg := self._work.get()) is not None:
            f = msg.header.fields
            path, interface, member = f.get(fields.path), f.get(fields.interface), f.get(fields.member)
            try:
                if msg.header.message_type is lib.MessageType.signal:
                    for name, i, m, fn in list(self._signals):
                        if (i, m) == (interface, member) and self._is_from(name, f.get(fields.sender)):
                            fn(path, msg.body, f.get(fields.sender))
                    continue
                fn = self._objects.get((path, interface))
                got = fn(member, msg.body) if fn is not None else None
                self._post(lib.new_method_return(msg, *got) if got is not None else lib.new_error(
                    msg, "org.freedesktop.DBus.Error.UnknownMethod"))
            except OSError:
                return
            except Exception:  # noqa: BLE001 - one that cannot be worked on ends nothing
                if msg.header.message_type is lib.MessageType.method_call:
                    with contextlib.suppress(OSError):
                        self._post(lib.new_error(msg, "org.freedesktop.DBus.Error.Failed"))


# The talk key by the desktop's shortcuts: ``on_key(down)`` is called at each press and letting go,
# ``on_state(state, trigger)`` with "waits" (the desktop asks the person), "on" (and the key, as the desktop
# writes it), "none" (the person gave it no key), "missing" (this desktop has no such shortcuts) or "ended".
class Key:

    def __init__(self, bus: Bus, words: str, on_key, on_state) -> None:
        self.bus, self.words, self.on_key, self.on_state = bus, words, on_key, on_state
        self.session, self.version, self.over = "", 0, False
        self._answers: dict[str, queue.SimpleQueue] = {}
        threading.Thread(target=self._begin, daemon=True, name="haskap-key").start()

    # Asks the portal for ``member`` and waits for the answer it gives later, as a signal.
    # Returns: (0 done | 1 the person closed it | 2 it ended, its results).
    def _ask(self, member: str, signature: str, body: tuple, options: dict, wait: float = ANSWER_S) -> tuple:
        token = "haskap" + secrets.token_hex(8)
        at = f"{PORTAL_AT}/request/{self.bus.name[1:].replace('.', '_')}/{token}"
        got = self._answers[at] = queue.SimpleQueue()
        try:
            path = self.bus.call(PORTAL, PORTAL_AT, SHORTCUTS, member, signature,
                                 (*body, {**options, "handle_token": ("s", token)}), wait=ANSWER_S)[0]
            # (An older portal names it itself.)
            self._answers[path] = got
            return got.get(timeout=wait)
        except queue.Empty:
            raise TimeoutError(member) from None
        finally:
            for k in [k for k, v in self._answers.items() if v is got]:
                del self._answers[k]

    def _begin(self) -> None:
        try:
            self._bind()
        except Refused as exc:
            self._say("missing" if re.search(r"UnknownMethod|UnknownInterface|ServiceUnknown|NotFound", exc.name)
                      else "ended", str(exc))
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            self._say("ended", str(exc))

    def _say(self, state: str, more: str = "") -> None:
        if not self.over:
            self.on_state(state, more)

    def _bind(self) -> None:
        bus = self.bus
        self.version = bus.call(PORTAL, PORTAL_AT, PROPERTIES, "Get", "ss", (SHORTCUTS, "version"))[0][1]

        def answered(path, body, _sender):
            waits = self._answers.get(path)
            if waits is not None:
                waits.put(body)

        bus.on(PORTAL, REQUEST, "Response", answered)
        bus.on(PORTAL, SHORTCUTS, "Activated", lambda p, body, s: self._pressed(body, True))
        bus.on(PORTAL, SHORTCUTS, "Deactivated", lambda p, body, s: self._pressed(body, False))
        bus.on(PORTAL, SHORTCUTS, "ShortcutsChanged", lambda p, body, s: self._changed(body))
        bus.on(PORTAL, "org.freedesktop.portal.Session", "Closed",
               lambda path, body, s: self._say("ended") if path == self.session else None)
        # (Says which app this is: the desktop keeps its key under that name. One started from its source may
        # have none installed, and the desktop then finds its own.)
        with contextlib.suppress(Refused, TimeoutError):
            bus.call(PORTAL, PORTAL_AT, "org.freedesktop.host.portal.Registry", "Register", "sa{sv}", (APP, {}))
        code, got = self._ask("CreateSession", "a{sv}", (), {
            "session_handle_token": ("s", "haskap" + secrets.token_hex(8))})
        if code != 0:
            raise Refused("the desktop gave no session")
        self.session = got["session_handle"][1]
        if self.over:
            # (Switched off while it was asked.)
            self.close()
            return
        self._say("waits")
        # (It asks the person when it does not know the key yet; known, it gives it at once.)
        code, got = self._ask("BindShortcuts", "oa(sa{sv})sa{sv}", (self.session, [(KEY, {
            "description": ("s", self.words), "preferred_trigger": ("s", OFFERED)})], ""), {}, wait=PERSON_S)
        rows = got.get("shortcuts", ("", []))[1] if code == 0 else []
        self._changed((self.session, rows))

    def _changed(self, body: tuple) -> None:
        session, rows = body
        if session != self.session:
            return
        mine = next((row for name, row in rows if name == KEY), None)
        trigger = str(mine.get("trigger_description", ("s", ""))[1]) if mine is not None else ""
        self._say("none" if mine is None or not trigger.strip() else "on", trigger.strip()[:120])

    def _pressed(self, body: tuple, down: bool) -> None:
        if body[0] == self.session and body[1] == KEY and not self.over:
            self.on_key(down)

    # Opens the desktop's own place to choose another key. Returns: Whether it has one.
    def choose(self) -> bool:
        if self.version < 2 or not self.session:
            return False
        try:
            self.bus.call(PORTAL, PORTAL_AT, SHORTCUTS, "ConfigureShortcuts", "osa{sv}", (self.session, "", {}))
        except (Refused, TimeoutError, OSError):
            return False
        return True

    def close(self) -> None:
        self.over = True
        if self.session:
            with contextlib.suppress(Refused, TimeoutError, OSError):
                self.bus.call(PORTAL, self.session, "org.freedesktop.portal.Session", "Close")


# One notification, changed in place.
class Note:

    def __init__(self, bus: Bus) -> None:
        self.bus, self.id = bus, 0

    # Shows ``text`` under ``title``. Returns: Whether the desktop took it.
    def show(self, title: str, text: str, last_s: float = 0) -> bool:
        try:
            self.id = self.bus.call(NOTES, NOTES_AT, NOTES, "Notify", "susssasa{sv}i", (
                "Haskap", self.id, "haskap-desktop", title, text, [],
                {"urgency": ("y", 1), "transient": ("b", True), "desktop-entry": ("s", APP)},
                int(last_s * 1000)), wait=2.0)[0]
        except (Refused, TimeoutError, OSError):
            return False
        return bool(self.id)

    # Returns: Whether the desktop shows notifications now. (One that keeps them back while the person does not want
    #   to be disturbed says so; one that says nothing of it shows them.)
    def seen(self) -> bool:
        try:
            return self.bus.call(NOTES, NOTES_AT, PROPERTIES, "Get", "ss", (NOTES, "Inhibited"), wait=2.0)[0][1] is not True
        except (Refused, TimeoutError, OSError):
            return True

    def close(self) -> None:
        if self.id:
            with contextlib.suppress(Refused, TimeoutError, OSError):
                self.bus.call(NOTES, NOTES_AT, NOTES, "CloseNotification", "u", (self.id,), wait=2.0)
            self.id = 0


# The icon in the status area, one for a bus, there from ``appear`` to ``vanish``: ``draw()`` gives what it shows
# ({"title", "text", "pictures": [(side, its ARGB bytes)]}), ``click()`` is what a click on it does.
class Icon:

    def __init__(self, bus: Bus, draw, click) -> None:
        self.bus, self.draw, self.click = bus, draw, click
        self.own, self.named, self.shown = f"{ITEM}-{os.getpid()}-1", False, False
        bus.serve(ITEM_AT, ITEM, self._called)
        bus.serve(ITEM_AT, PROPERTIES, self._read)
        # (A desktop whose status area starts anew is told of it again.)
        bus.on("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
               lambda p, body, s: self._tell() if self.named and body[0] == WATCHER and body[2] else None)

    # Puts it there. Returns: Whether the desktop shows it.
    def appear(self) -> bool:
        if not self.named:
            try:
                self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                              "su", (self.own, 4))
            except (Refused, TimeoutError, OSError):
                return False
            self.named = True
            self._tell()
        return self.shown

    # Takes it away.
    def vanish(self) -> None:
        if self.named:
            self.named = self.shown = False
            with contextlib.suppress(Refused, TimeoutError, OSError):
                self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ReleaseName",
                              "s", (self.own,))

    # Returns: Whether the desktop has a status area that shows it.
    def _tell(self) -> bool:
        try:
            self.bus.call(WATCHER, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem", "s", (self.own,))
            self.shown = bool(self.bus.call(WATCHER, "/StatusNotifierWatcher", PROPERTIES, "Get", "ss", (
                WATCHER, "IsStatusNotifierHostRegistered"))[0][1])
        except (Refused, TimeoutError, OSError):
            self.shown = False
        return self.shown

    def _called(self, member: str, _body: tuple):
        if member in ("Activate", "SecondaryActivate", "ContextMenu"):
            threading.Thread(target=self.click, daemon=True).start()
        elif member != "Scroll":
            return None
        return None, ()

    def _read(self, member: str, body: tuple):
        if member == "GetAll":
            return "a{sv}", (self._properties(),)
        if member == "Get" and body[1] in (got := self._properties()):
            return "v", (got[body[1]],)
        return None

    def _properties(self) -> dict:
        now = self.draw()
        pictures = [(side, side, data) for side, data in now["pictures"]]
        return {"Category": ("s", "ApplicationStatus"), "Id": ("s", "haskap-jcode"), "Title": ("s", now["title"]),
                "Status": ("s", "Active"), "WindowId": ("i", 0), "IconName": ("s", ""),
                "IconPixmap": ("a(iiay)", pictures), "OverlayIconName": ("s", ""), "AttentionIconName": ("s", ""),
                "ToolTip": ("(sa(iiay)ss)", ("", [], now["title"], now["text"])), "ItemIsMenu": ("b", False)}

    # Says that what it shows has changed.
    def changed(self) -> None:
        for what in ("NewIcon", "NewToolTip", "NewTitle"):
            self.bus.signal(ITEM_AT, ITEM, what)
