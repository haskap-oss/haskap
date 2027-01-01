# adapters/jcode_adapter/desktop.py
# Purpose: jcode's desktop helpers, in Haskap's own process: a talk key that works in every window
#   (`jcode companion` on a computer of its own), an icon in the status area and the meter of a Waybar
#   status bar, each off until the person switches it on in jcode's Setup. It knows the jcode screens
#   that may hear the person by their sockets (talk.py, which records, outside the jail, and says how it
#   stands), sends a press of the key to one of them, and shows what they say: nothing here opens the microphone.
#   * The key goes to the screen that listens all the time, else to the one opened last, and the
#     notification names it. Nothing is recorded before something on the screen says so.
#   * With no screen open it can start one that listens all the time, when the person switched that on.
#   * The meter's file, and the socket jcode's count of sessions is read from, are written the way jcode's own
#     scripts for Waybar read them (catalog_upstream/jcode/scripts/waybar); Waybar's own files are left alone.
# Used by: harness/entries/desktop_helpers.py (view, take, Helpers), tests/entries/test_jcode_desktop.py.

from __future__ import annotations

import collections
import contextlib
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from adapters.jcode_adapter import keys, talk
from harness.ui.words import tr

# jcode's own scripts for Waybar, in its source.
SCRIPTS = ("scripts/waybar/jarvis-voice-status.py", "scripts/waybar/jcode-sessions-status")
# How often it looks for screens that opened or went, at the bar's clicks and, after a desktop that did not
# answer, at the desktop again, in seconds.
LOOK_S, CLICK_S, AGAIN_S = 1.0, 0.25, 15.0
# How long it waits to fetch jcode's scripts again after it could not.
FETCH_S = 300.0
# The meter's samples: how many a second while it records, how many are kept, and how much louder than
# the sound they are drawn (crates/jcode-tui/src/tui/app/jarvis_status.rs).
SAMPLE_S, SAMPLES, LOUDER = 0.05, 64, 12.0
# How long a screen it started may take to open before the key starts another.
OPENS_S = 600.0
# What a press came to that ends it (talk.SAID without the two of a recording that goes on).
GOING = ("records", "writes")
ICON_SIDES = (22, 32, 48)


# ---- What the Setup shows, and what the person chose there -----------------------------------------


# Returns: ``got`` as the choices it holds, each of them usable: {"key": "" (off) | "desktop" (the desktop's own
#   shortcut) | keys.CHOICES, "keyboards": [id], "open", "icon", "bar"}.
def choices(got) -> dict:
    got = got if isinstance(got, dict) else {}
    key, boards = got.get("key"), got.get("keyboards")
    return {"key": key if key == "desktop" or key in keys.CHOICES else "",
            "keyboards": [k for k in boards if keys.chosen_well(k)][:8] if isinstance(boards, list) else [],
            **{k: got.get(k) is True for k in ("open", "icon", "bar")}}


# Returns: Whether anything of ``chosen`` (choices) is on.
def any_on(chosen: dict) -> bool:
    return bool(chosen["key"] or chosen["icon"] or chosen["bar"])


# Takes one change of the person's in the Setup: ``body`` {"row": "key" | "open" | "icon" | "bar", "on": bool} |
# {"row": "key", "choice": id} | {"row": "key", "many": [keyboard]}.
# Returns: The choices after it. Errors: ValueError for one it does not have.
def take(chosen: dict, body: dict) -> dict:
    row, out = body.get("row"), dict(chosen)
    if row in ("open", "icon", "bar") and isinstance(body.get("on"), bool):
        out[row] = body["on"]
    elif row == "key" and isinstance(body.get("on"), bool):
        out["key"] = (out["key"] or "desktop") if body["on"] else ""
    elif row == "key" and (body.get("choice") == "desktop" or body.get("choice") in keys.CHOICES):
        out["key"] = body["choice"]
        # (One keyboard is the one they mean.)
        here = keys.keyboards()
        if out["key"] != "desktop" and not out["keyboards"] and len(here) == 1:
            out["keyboards"] = [here[0]["id"]]
    elif row == "key" and isinstance(body.get("many"), list) \
            and all(any(k["id"] == x for k in keys.keyboards()) for x in body["many"]):
        out["keyboards"] = list(body["many"])
    else:
        raise ValueError(tr("That is not one of its choices."))
    return choices(out)


# Returns: The rows of the Setup (harness/entries/desktop_helpers.py says what a row has), for what the person
#   ``chosen`` and how it stands now (``now``: Helpers.now(), {} while none runs).
def view(chosen: dict, now: dict) -> list[dict]:
    from adapters.jcode_adapter import voice

    nari = voice.NARI in voice.offered()
    bare = chosen["key"] in keys.CHOICES
    here = keys.keyboards() if chosen["key"] else []
    key = {"id": "key", "name": tr("Talk key"), "on": bool(chosen["key"]),
           "about": tr("Hold a key in any window to speak to the jcode screen that is open. Let it go, and your words "
                       "are sent to jcode. What you say goes to Nari Labs on your account, which turns it into words. "
                       "A notification says so while your microphone records."),
           "state": "", "busy": "", "problem": ""}
    if chosen["key"]:
        key["choice"] = chosen["key"]
        key["choices"] = [
            {"id": "desktop", "name": tr("A shortcut of your desktop"),
             "about": tr("Your desktop asks you which keys, and tells Haskap of those alone.")},
            *({"id": k, "name": name, "about": tr(
                "No desktop gives an app this key, so Haskap would read it from the keyboard itself. That takes the "
                "right to read your keyboard (on Linux, the group \"input\"). With it, every program you start "
                "can read every key you press, passwords too. Haskap does not ask you for it and never changes it: "
                "this works only if you gave it to your account yourself.")}
              for k, name in (("copilot", tr("The Copilot key")), ("fn", tr("Fn")), ("rightshift", tr("Right Shift"))))]
        if bare and here:
            key["many_name"] = tr("The keyboards it is read from")
            key["many"] = [{**k, "on": k["id"] in chosen["keyboards"]} for k in here]
        state = now.get("key", "")
        if not nari:
            key["problem"] = tr("Connect Nari Labs above first: it turns what you say into words.")
        elif bare and not here:
            key["problem"] = tr("Haskap found no keyboard on this computer.")
        elif bare and not chosen["keyboards"]:
            key["problem"] = tr("Choose the keyboard it is read from.")
        elif bare and not keys.may_read(chosen["keyboards"]):
            key["problem"] = tr("Your account does not have the right to read this keyboard.")
        elif state == "on":
            key["state"] = tr("On: hold {keys}", keys=now["trigger"]) if now.get("trigger") else tr("On")
        elif state == "waits":
            key["busy"] = tr("Your desktop asks you which keys…")
        elif state == "none":
            key["problem"] = tr("Your desktop gave it no keys.")
        elif state == "missing":
            key["problem"] = tr("Your desktop gives apps no shortcuts of their own.")
        elif state == "away":
            key["problem"] = tr("That key is on none of the chosen keyboards, or they are unplugged.")
        elif state == "ended":
            key["problem"] = tr("Your desktop did not answer. Haskap asks again in a moment.")
        else:
            key["busy"] = tr("Starting…")
        if chosen["key"] == "desktop" and state in ("on", "none"):
            key["buttons"] = [{"id": "choose", "name": tr("Change the keys")}]
    rows = [key]
    if chosen["key"]:
        rows.append({"id": "open", "name": tr("Open jcode when none is open"), "on": chosen["open"],
                     "about": tr("Holding the key while no jcode screen is open starts one on your project, which listens "
                                 "all the time. It asks you about the microphone first, so hold the key again once "
                                 "you answered.")})
    icon = {"id": "icon", "name": tr("Icon in the status area"), "on": chosen["icon"], "busy": "", "problem": "",
            "about": tr("Shows whether your microphone records for jcode, and how loud you are, while a jcode screen that "
                        "may hear you is open. A click pauses it or lets it go on.")}
    if chosen["icon"]:
        state = now.get("icon", "")
        if state == "missing":
            icon["problem"] = tr("Your desktop has no status area for icons.")
        elif state == "ended":
            icon["problem"] = tr("Your desktop did not answer. Haskap asks again in a moment.")
    rows.append(icon)
    bar = {"id": "bar", "name": tr("Meter for Waybar"), "on": chosen["bar"],
           "about": tr("jcode's own meter for the Waybar status bar: whether your microphone records for jcode, how loud "
                       "you are, and how many sessions are open. A click pauses it or lets it go on.")}
    if chosen["bar"]:
        bar["notes"] = tr("Haskap changes nothing in Waybar's own files. Add what you want of this to them, and its name "
                          "to one of Waybar's lists of modules.")
        if _scripts() is not None:
            bar["code"] = _bar_lines()
        elif now.get("bar") == "away":
            bar["problem"] = tr("Haskap could not fetch jcode's scripts for it. It tries again in a few minutes.")
        else:
            bar["busy"] = tr("Starting…")
        if talk.status_folder(make=True) is None:
            bar["problem"] = tr("This computer has no folder of its own for running programs, which the meter needs.")
    rows.append(bar)
    return rows


# Returns: jcode's scripts for Waybar (SCRIPTS), None while its source is not here.
def _scripts() -> list[Path] | None:
    from harness.entries import registry

    e = registry.get("jcode")
    found = [e.source_dir / s for s in SCRIPTS] if e is not None and e.source_dir is not None else []
    return found if found and all(s.is_file() for s in found) else None


# Returns: What the person adds to Waybar's files, as jcode's guide writes it: [{"name", "text"}].
def _bar_lines() -> list[dict]:
    import shlex

    # (Started as they are kept here, which may not be as programs.)
    meter, count = (f"python3 {shlex.quote(str(s))}" for s in _scripts() or SCRIPTS)

    def said(name: str, doc: dict) -> str:
        return json.dumps({name: doc}, indent=2, ensure_ascii=False)[2:-2]

    return [
        {"name": tr("The meter"), "text": said("custom/jarvis-voice", {
            "exec": meter, "return-type": "json", "format": "{}", "tooltip": True, "on-click": f"{meter} --toggle"})},
        {"name": tr("The sessions"), "text": said("custom/jcode-sessions", {
            "exec": count, "return-type": "json", "restart-interval": 5, "format": "{}", "tooltip": True})},
        {"name": tr("The meter drawn smoothly, for the Waybar that jcode's author changed"),
         "text": said("waveform/jarvis", {"exec": f"{meter} --native", "width": 86, "height": 18, "fps": 60,
                                          "on-click": f"{meter} --toggle"})}]


# ---- The screens that are open ----------------------------------------------------------------------


# One jcode screen's socket (talk.Talk), for as long as it is open. What it says comes to ``put(kind, self, ...)``.
class _Screen:

    def __init__(self, at: Path, put) -> None:
        self.at, self.run, self.always, self.state, self.loud = at, "", False, {}, 0.0
        self.opened = at.stat().st_mtime
        self.name = ""
        self.conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.conn.settimeout(3)
            # (By its folder's descriptor: a Unix socket's path is capped at 108 bytes.)
            folder = os.open(at.parent, os.O_PATH | os.O_DIRECTORY)
            try:
                self.conn.connect(f"/proc/self/fd/{folder}/{at.name}")
            finally:
                os.close(folder)
            self.f = self.conn.makefile("rb")
            first = talk.message(self.f) or {}
            self.run, self.always = str(first.get("run") or ""), first.get("always") is True
            if not self.run:
                raise OSError("it said nothing")
            self.conn.settimeout(None)
        except BaseException:
            self.conn.close()
            raise
        threading.Thread(target=self._read, args=(put,), daemon=True, name="jcode-desktop").start()

    def _read(self, put) -> None:
        with contextlib.suppress(OSError, ValueError):
            while (got := talk.message(self.f)) is not None:
                put("heard", self, got)
        put("gone", self)

    # Returns: Whether it went.
    def tell(self, doc: dict) -> bool:
        return talk.tell(self.conn, doc)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.conn.shutdown(socket.SHUT_RDWR)
        self.conn.close()


# Returns: What came of a press (talk.SAID), as the notification says it: (its title, its text). ``name`` is the
#   screen's.
def _said(code: str, name: str) -> tuple[str, str]:
    sent = tr("Not sent to {name}", name=name)
    nothing = tr("Nothing was recorded")
    return {
        "records": (tr("jcode listens: {name}", name=name), tr("Speak, and let the key go when you are done.")),
        "writes": (tr("jcode listens: {name}", name=name), tr("Your microphone is off again. Your words are on their way…")),
        "sent": (tr("Sent to {name}", name=name), ""),
        "nothing": (sent, tr("No words were heard.")),
        "cancelled": (sent, tr("It was stopped.")),
        "long": (sent, tr("It records for two minutes at most.")),
        "lost": (sent, tr("jcode did not take the words: its screen is closing, or still opening.")),
        "nari-key": (sent, tr("Nari Labs refused your key. Connect it again on jcode's page.")),
        "nari-credits": (sent, tr("Your Nari Labs account has no credit left.")),
        "nari-busy": (sent, tr("Nari Labs is busy. Try again in a moment.")),
        "nari-refused": (sent, tr("Nari Labs could not turn it into words.")),
        "nari-network": (sent, tr("Nari Labs could not be reached.")),
        "nari-late": (sent, tr("Nari Labs took too long.")),
        "paused": (nothing, tr("You paused it. Click its icon, or the meter, to go on.")),
        "locked": (nothing, tr("This computer is locked.")),
        "nari": (nothing, tr("Connect Nari Labs on jcode's page first.")),
        "asks": (nothing, tr("Haskap asks you first whether jcode may use the microphone in this run. Answer it there, "
                             "then hold the key again.")),
        "refused": (nothing, tr("You said no to the microphone in this run.")),
        "recorder": (nothing, tr("Haskap found no working microphone on this computer.")),
        "unseen": (nothing, tr("Your desktop shows no notifications now, so nothing would have said that it records.")),
        "other": (nothing, tr("Another jcode of yours records now.")),
        "busy": (nothing, tr("jcode still works on what you said before.")),
        "woken": (tr("{name} listens to you", name=name), ""),
        "hold": (nothing, tr("Hold the key while you speak.")),
    }.get(code, (sent, ""))


# The name jcode's sessions are counted under for the bar: a socket that answers what jcode's script for
# Waybar asks a jcode server (its "debug" requests "sessions" and "server:info"), and tells it of a change.
# What it says is how many there are and how many answer now, no name of theirs.
class _Count:

    def __init__(self, folder: Path) -> None:
        self.sessions, self.agents = [], 0
        self.near: list[socket.socket] = []
        for old in folder.glob("jcode-haskap-*-debug.sock"):
            pid = old.name.split("-")[2]
            if pid.isdigit() and not Path("/proc", pid).exists():
                old.unlink(missing_ok=True)
        self.at = folder / f"jcode-haskap-{os.getpid()}-debug.sock"
        self.at.unlink(missing_ok=True)
        self.listener = talk.listening(self.at)
        threading.Thread(target=self._accept, daemon=True, name="jcode-count").start()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.listener.shutdown(socket.SHUT_RDWR)
        self.listener.close()
        self.at.unlink(missing_ok=True)
        for c in list(self.near):
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)

    def set(self, sessions: list, agents: int) -> None:
        if (sessions, agents) == (self.sessions, self.agents):
            return
        self.sessions, self.agents = sessions, agents
        for c in list(self.near):
            if not talk.tell(c, {"type": "event", "event": "status_change"}):
                with contextlib.suppress(ValueError):
                    self.near.remove(c)

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True, name="jcode-count").start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(5)
            f = conn.makefile("rb")
            try:
                while (got := talk.message(f)) is not None:
                    asked = str(got.get("command") or "")
                    follows = asked.startswith("events:subscribe")
                    out = {"sessions": [{"session_id": f"haskap-{os.getpid()}-{i}", "is_processing": busy}
                                        for i, busy in enumerate(self.sessions)],
                           "server:info": {"id": f"haskap-{os.getpid()}", "spawned_swarm_agent_count": self.agents},
                           }.get(asked, {} if follows else None)
                    if not talk.tell(conn, {"type": "debug_response", "id": got.get("id"), "ok": out is not None,
                                            "output": json.dumps(out if out is not None else "unknown command")}):
                        return
                    if follows:
                        conn.settimeout(None)
                        self.near.append(conn)
            except OSError:
                pass
            finally:
                with contextlib.suppress(ValueError):
                    self.near.remove(conn)


# ---- What runs while one of them is on --------------------------------------------------------------


# One thread does it all, one thing after the other (``q``): what the desktop, the keyboard and the screens
# say comes there.
class Helpers:

    # ``state``: the UI's (harness.ui.server.UIState); ``entry``: jcode's; ``chosen``: choices.
    def __init__(self, state, entry, chosen: dict) -> None:
        self.state, self.entry, self.chosen = state, entry, chosen
        self.q: queue.SimpleQueue = queue.SimpleQueue()
        self.screens: dict[str, _Screen] = {}
        self.bus = self.key = self.note = self.icon = self.reads = self.count = None
        self.asked = None                           # which asking for the key counts (_key_on)
        self.said: dict[str, str] = {}              # how it stands: now()
        self.holds: _Screen | None = None           # the screen a press went to, until that came to something
        self.down = 0.0                             # when the desktop's key went down, until it counts as held
        self.looked = self.failed = -1e9
        self.opening, self.opened_at = "", -1e9     # the run the key started, and when
        self.shown: tuple = ()
        self.levels: collections.deque = collections.deque(maxlen=SAMPLES)
        self.sequence, self.wrote, self.meter = 0, 0.0, ()
        self.marked, self.token = False, ""
        self.fetched = -1e9                         # when jcode's scripts were asked for last
        self.over = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="jcode-desktop")
        self.thread.start()

    # Returns: How it stands, for view(): {"key": "waits" | "on" | "none" | "missing" | "ended" | "away", "trigger",
    #   "icon": "missing" | "ended", "bar": "away" (jcode's scripts could not be fetched)}.
    def now(self) -> dict:
        return dict(self.said)

    # Takes other choices of the person's.
    def set(self, chosen: dict) -> None:
        self.q.put(("chosen", chosen))

    # Does what the button ``what`` of the Setup's row "key" says.
    def press(self, what: str) -> None:
        if what == "choose":
            self.q.put(("choose",))

    def close(self) -> None:
        self.q.put(("close",))
        self.thread.join(5)

    def _run(self) -> None:
        try:
            while not self.over:
                try:
                    what, *more = self.q.get(timeout=self._wait())
                except queue.Empty:
                    what = ""
                try:
                    if what:
                        getattr(self, "_on_" + what)(*more)
                    if not self.over:
                        self._tick(time.monotonic())
                except Exception as exc:  # noqa: BLE001 - the next time may do
                    print(f"jcode desktop: {type(exc).__name__}: {exc}", file=sys.stderr)
        finally:
            for s in list(self.screens.values()):
                s.close()
            self._bar_off()
            self._bus_off()
            self._reads_off()

    def _wait(self) -> float:
        if self.down:
            return 0.02
        if self.chosen["bar"] and self.screens:
            return SAMPLE_S if any(s.state.get("records") for s in self.screens.values()) else CLICK_S
        return LOOK_S

    def _tick(self, now: float) -> None:
        if self.down and now - self.down >= keys.ARM:
            self.down = 0.0
            self._held()
        if now - self.looked >= LOOK_S:
            self.looked = now
            self._look()
            if (self.chosen["key"] or self.chosen["icon"]) and self.bus is None and now - self.failed >= AGAIN_S:
                self._bus_on()
            self._reads_on()
            if self.chosen["bar"] and now - self.fetched >= FETCH_S and _scripts() is None:
                self.fetched = now
                threading.Thread(target=self._fetch, daemon=True, name="jcode-scripts").start()
        self._icon_now()
        if self.chosen["bar"]:
            self._bar_now(now)

    # Fetches jcode's source as it is pinned, which its scripts are in: an install does, but a newer Haskap may have
    # pinned more of it since.
    def _fetch(self) -> None:
        from harness.entries import upstream

        try:
            upstream.restore_from(self.entry.source_dir)
            self.said.pop("bar", None)
        except (OSError, ValueError, subprocess.SubprocessError):
            self.said["bar"] = "away"

    def _on_close(self) -> None:
        self.over = True

    def _on_chosen(self, chosen: dict) -> None:
        was, self.chosen = self.chosen, chosen
        if was["key"] != chosen["key"] or was["keyboards"] != chosen["keyboards"]:
            self._reads_off()
            if self.key is not None:
                self.key.close()
            self.key = self.asked = None
            self.said.pop("key", None)
            self.said.pop("trigger", None)
            if chosen["key"] == "desktop" and self.bus is not None:
                self._key_on()
        if not chosen["icon"]:
            self.said.pop("icon", None)
        if not chosen["bar"]:
            self._bar_off()
        if not (chosen["key"] or chosen["icon"]):
            self._bus_off()
        self.failed = self.looked = -1e9

    def _on_choose(self) -> None:
        if self.key is not None and not self.key.choose():
            # (A desktop that has no place for it: asked anew, it may ask the person again.)
            self.key.close()
            self._key_on()

    # ---- the desktop, the keyboard

    def _bus_on(self) -> None:
        from adapters.jcode_adapter import bus

        try:
            if not bus.there():
                raise OSError("no session bus")
            self.bus = b = bus.Bus(on_end=lambda: self.q.put(("bus_ended",)))
        except (OSError, ValueError, TimeoutError):
            self.failed = time.monotonic()
            self._ended()
            return
        self.note = bus.Note(b)
        try:
            self.icon = bus.Icon(b, self._picture, lambda: self.q.put(("click",)))
        except (bus.Refused, OSError, TimeoutError):
            self.icon = None
        if self.chosen["key"] == "desktop":
            self._key_on()

    def _key_on(self) -> None:
        from adapters.jcode_adapter import bus

        # (What one that was switched off still says is nothing any more.)
        self.asked = this = object()

        def mine(kind, *more):
            if self.asked is this:
                self.q.put((kind, *more))

        self.said["key"] = "waits"
        self.key = bus.Key(self.bus, tr("Talk to jcode (hold)"), lambda down: mine("shortcut", down),
                                    lambda state, more: mine("keyed", state, more))

    def _ended(self) -> None:
        if self.chosen["key"] == "desktop":
            self.said["key"] = "ended"
        if self.chosen["icon"]:
            self.said["icon"] = "ended"

    def _bus_off(self) -> None:
        if self.key is not None:
            self.key.close()
        if self.icon is not None:
            self.icon.vanish()
        if self.note is not None:
            self.note.close()
        if self.bus is not None:
            self.bus.close()
        self.bus = self.key = self.icon = self.note = self.asked = None

    def _on_bus_ended(self) -> None:
        if self.bus is not None:
            self.bus = self.key = self.icon = self.note = self.asked = None
            self.failed = time.monotonic()
            self._ended()
            # (A key whose letting go nobody tells of any more.)
            self._off()

    def _on_keyed(self, state: str, more: str) -> None:
        self.said["key"] = state
        self.said["trigger"] = more if state == "on" else ""
        if state != "on":
            self._off()
        if state == "ended" and self.key is not None:
            # (Asked again with the next connection.)
            self._bus_off()
            self.failed = time.monotonic()

    def _reads_on(self) -> None:
        if self.reads is None and self.chosen["key"] in keys.CHOICES and keys.may_read(self.chosen["keyboards"]):
            names = {"copilot": tr("The Copilot key"), "fn": tr("Fn"), "rightshift": tr("Right Shift")}
            self.said["trigger"] = names[self.chosen["key"]]
            self.reads = keys.Listener(self.chosen["keyboards"], self.chosen["key"],
                                       lambda what: self.q.put(("bare", what)),
                                       lambda state: self.q.put(("read", state)))

    def _reads_off(self) -> None:
        if self.reads is not None:
            self.reads.close()
            self.reads = None
            self._off()

    def _on_read(self, state: str) -> None:
        if self.reads is not None:
            self.said["key"] = state

    def _on_bare(self, what: str) -> None:
        if self.reads is not None:
            {"down": self._held, "up": self._let_go, "tap": self._tapped, "off": self._off}[what]()

    def _on_shortcut(self, down: bool) -> None:
        if down:
            self.down = self.down or time.monotonic()
        elif self.down:
            self.down = 0.0
            self._tapped()
        else:
            self._let_go()

    # ---- what the key does

    # Returns: The screen the key is for: the one that listens all the time, else the one opened last.
    def _pick(self) -> _Screen | None:
        return max(self.screens.values(), key=lambda s: (s.always, s.opened), default=None)

    def _held(self) -> None:
        self._look()
        s = self._pick()
        if s is None:
            self._none()
            return
        if self.holds is not None and self.holds is not s:
            self._tell(*_said("busy", self._name(self.holds)))
            return
        # (Said before the microphone opens: with nothing that says so, it does not.)
        shown = self._tell(*_said("records", self._name(s)), stays=True)
        self.holds = s
        if not s.tell({"do": "press", "shown": shown or bool(self.icon is not None and self.icon.shown)}):
            self._over(s, "lost")

    def _let_go(self) -> None:
        if self.holds is not None:
            self.holds.tell({"do": "release"})

    def _off(self) -> None:
        self.down = 0.0
        if self.holds is not None:
            self.holds.tell({"do": "cancel"})

    def _tapped(self) -> None:
        self._look()
        s = self._pick()
        if s is None:
            self._none()
        elif self.holds is None:
            s.tell({"do": "tap"})

    # A press with no screen open.
    def _none(self) -> None:
        now = time.monotonic()
        if self.opening and now - self.opened_at < OPENS_S and self._runs(self.opening):
            self._tell(tr("jcode is opening"), tr("Haskap asks you there whether it may use the microphone. Hold the key "
                                                  "again once you answered."))
        elif self.chosen["open"] and now - self.opened_at > 5:
            self.opening, self.opened_at = "", now
            self._tell(tr("jcode is opening"), "", stays=True)
            threading.Thread(target=self._open, daemon=True, name="jcode-open").start()
        elif not self.chosen["open"]:
            self._tell(tr("No jcode screen is open"), tr("Open jcode's terminal in Haskap first, or let the key open it: "
                                                         "jcode's page, Setup."))

    # Starts a screen that listens all the time on the person's project, as a start from jcode's page does.
    def _open(self) -> None:
        from harness.entries import schedules
        from harness.ui import host_runs

        # (jcode does it so on Niri, whose windows alone it knows.)
        task = "jarvis: always screen" if os.environ.get("NIRI_SOCKET") else "jarvis: always"
        try:
            status, got = host_runs.start(self.state, self.entry.id, {
                "entry_point": "terminal", "model": schedules._model_for(self.state, self.entry.id), "task": task,
                "works_on": "project", "request_id": "jcode-key-" + secrets.token_hex(8)})
        except Exception as exc:  # noqa: BLE001 - said as any other
            status, got = 500, {"error": type(exc).__name__}
        self.q.put(("began", str(got.get("run_id") or "") if status in (200, 202) else "", str(got.get("error") or "")))

    def _on_began(self, run: str, why: str) -> None:
        self.opening, self.opened_at = run, time.monotonic() if run else -1e9
        if run:
            self._tell(tr("jcode is opening"), tr("Haskap asks you there whether it may use the microphone. Hold the key "
                                                  "again once you answered."), last=20)
        else:
            self._tell(tr("jcode could not be opened"), why)

    # Returns: Whether run ``run`` goes on.
    def _runs(self, run: str) -> bool:
        from harness.ui import host_runs

        d = host_runs._describe(host_runs.root_of(self.state) / run)
        return d is not None and d.get("state") in ("running", "starting", "waiting")

    # Shows a notification; one that ``stays`` is there until the next. Returns: Whether it is seen.
    def _tell(self, title: str, text: str, stays: bool = False, last: float = 8) -> bool:
        return self.note is not None and self.note.show(title, text, 0 if stays else last) and self.note.seen()

    # ---- what the screens say

    # Finds the screens that opened; a socket nobody listens at any more is taken away.
    def _look(self) -> None:
        from harness import paths

        folder = paths.state_dir() / talk.FOLDER
        try:
            names = [n for n in os.listdir(folder) if n.endswith(".sock")]
        except OSError:
            return
        for n in names:
            if n in self.screens:
                continue
            at = folder / n
            try:
                self.screens[n] = s = _Screen(at, lambda *what: self.q.put(what))
                if self.opening and self.opening in Path(s.run).parts:
                    self.opening = ""
            except (ConnectionRefusedError, FileNotFoundError):
                pid = n.split("-")[0]
                if not pid.isdigit() or not Path("/proc", pid).exists():
                    at.unlink(missing_ok=True)
            except OSError:
                continue

    # Returns: How screen ``s`` is called: by the project it works on, and when it was opened where two are on one.
    def _name(self, s: _Screen) -> str:
        from harness.ui import host_runs

        if not s.name:
            root = host_runs.root_of(self.state).resolve()
            run = next((p for p in (Path(s.run), *Path(s.run).parents) if p.parent.resolve() == root), None)
            d = (host_runs._describe(run) if run is not None else None) or {}
            s.name = talk.line(os.path.basename(str(d.get("repo") or "").rstrip("/"))) or "jcode"
        if any(x is not s and x.name == s.name for x in self.screens.values()):
            return f"{s.name} ({time.strftime('%H:%M', time.localtime(s.opened))})"
        return s.name

    def _on_heard(self, s: _Screen, got: dict) -> None:
        if isinstance(got.get("state"), dict):
            s.state = got["state"]
        elif "level" in got:
            s.loud = float(got["level"])
        elif got.get("said") in talk.SAID:
            self._over(s, got["said"])

    # Says what came of a press that went to ``s``.
    def _over(self, s: _Screen, code: str) -> None:
        if code not in GOING and self.holds is s:
            self.holds = None
        title, text = _said(code, self._name(s))
        self._tell(title, text, stays=code in GOING, last=3 if code in ("sent", "woken") else 8)

    def _on_gone(self, s: _Screen) -> None:
        self.screens = {n: x for n, x in self.screens.items() if x is not s}
        s.close()
        if self.holds is s:
            self._over(s, "cancelled")

    # ---- the icon and the meter

    # Returns: The screen they show: the one that records, else the one the key is for.
    def _shows(self) -> _Screen | None:
        return next((s for s in self.screens.values() if s.state.get("records")), None) or self._pick()

    # Goes on or pauses, as a click on either of them asks.
    def _on_click(self) -> None:
        s = self._shows()
        if s is not None:
            s.tell({"do": "on" if s.state.get("held") else "retry" if s.state.get("word") == "error"
                    and s.state.get("retry") else "pause"})

    def _icon_now(self) -> None:
        if self.icon is None:
            return
        s = self._shows() if self.chosen["icon"] else None
        if s is None:
            if self.icon.named:
                self.icon.vanish()
                self.shown = ()
            return
        if not self.icon.named:
            self.said["icon"] = "on" if self.icon.appear() else "missing"
        now = (self._name(s), *self._looks(s))
        if now != self.shown:
            self.shown = now
            self.icon.changed()

    # Returns: How the icon looks for ``s``: ("records" | "paused" | "error" | "waits", how loud in sixths,
    #   why it stopped).
    def _looks(self, s: _Screen) -> tuple[str, int, str]:
        st = s.state
        if st.get("records"):
            return "records", min(6, int(min(1.0, s.loud * LOUDER) * 6.99)), ""
        why = " ".join(x for x in (st.get("reason"), st.get("hint")) if x)
        return ("paused" if st.get("held") or st.get("word") == "paused" else
                "error" if st.get("word") == "error" else "waits"), 0, why

    def _picture(self) -> dict:
        name, look, loud, why = self.shown or ("jcode", "waits", 0, "")
        return {"title": f"jcode · {name}" if name != "jcode" else name,
                "text": {"records": tr("Your microphone records. Click to pause."),
                         "paused": tr("Paused: your microphone is off. Click to go on."),
                         "error": tr("Its listening stopped. Click to try again.") + (f"\n{why}" if why else ""),
                         "waits": tr("Your microphone is off. Click to pause.")}[look],
                "pictures": _pictures(look, loud)}

    # Writes the file jcode's meter for Waybar reads (jarvis_status.rs), and takes its clicks.
    def _bar_now(self, now: float) -> None:
        folder = talk.status_folder(make=True)
        if folder is None:
            return
        if self.count is None:
            with contextlib.suppress(OSError):
                self.count = _Count(folder.parent)
        if self.count is not None:
            self.count.set([x for s in self.screens.values() for x in s.state.get("sessions", ())],
                           sum(s.state.get("agents", 0) for s in self.screens.values()))
        s = self._shows()
        if s is None:
            self._meter_off(folder)
            return
        mine = folder / str(os.getpid())
        pause, st = mine.with_suffix(".paused"), s.state
        clicked = os.path.lexists(pause)
        if clicked != self.marked:
            # (Somebody made it, or took it away: a click.)
            self.marked = clicked
            s.tell({"do": "pause" if clicked else "on"})
        elif bool(st.get("held")) != self.marked:
            self.marked = bool(st.get("held"))
            _mark(pause, self.marked)
        bad = st.get("word") == "error" and st.get("retry")
        if not bad:
            self.token = ""
        elif not self.token:
            self.token = secrets.token_hex(8)
        elif os.path.lexists(again := folder / f"{os.getpid()}.retry-{self.token}"):
            again.unlink(missing_ok=True)
            self.token = ""
            s.tell({"do": "retry"})
        records = bool(st.get("records"))
        state = (s.at, records, st.get("word"), self.token)
        if state == self.meter and now - self.wrote < (SAMPLE_S if records else LOOK_S):
            return
        self.meter, self.wrote = state, now
        if not records:
            self.levels.clear()
        self.levels.append(round(min(1.0, s.loud * LOUDER), 4) if records else 0.0)
        self.sequence += 1
        _write(mine.with_suffix(".json"), {
            "pid": os.getpid(), "capturing": records, "state": st.get("word") or "off", "levels": list(self.levels),
            "counters": st.get("counters") or {}, "sequence": self.sequence, "sample_interval_ms": 50, **({
                "error_reason": st.get("reason"), "error_hint": st.get("hint"), "retry_supported": True,
                "retry_token": self.token} if self.token else {})})

    def _meter_off(self, folder: Path) -> None:
        if self.meter:
            self.meter, self.marked, self.token = (), False, ""
            self.levels.clear()
            for at in folder.glob(f"{os.getpid()}.*"):
                at.unlink(missing_ok=True)

    def _bar_off(self) -> None:
        folder = talk.status_folder()
        if folder is not None:
            self._meter_off(folder)
        if self.count is not None:
            self.count.close()
            self.count = None


# Makes the empty file ``at``, or takes it away.
def _mark(at: Path, there: bool) -> None:
    with contextlib.suppress(OSError):
        if there:
            os.close(os.open(at, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
        else:
            at.unlink(missing_ok=True)


# Writes ``doc`` to ``at`` whole, or not at all.
def _write(at: Path, doc: dict) -> None:
    tmp = at.with_suffix(".new")
    with contextlib.suppress(OSError):
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc))
        os.replace(tmp, at)


_DRAWN: dict[tuple, list] = {}


# Returns: The icon's pictures, as the status area takes them (each pixel its alpha, red, green and blue):
#   Haskap's logo; with a red dot as big as the sound is loud while it records, two bars once paused, a mark
#   after an error, and pale while it waits.
def _pictures(look: str, loud: int) -> list[tuple[int, bytes]]:
    if (look, loud) not in _DRAWN:
        from PIL import Image, ImageDraw

        from harness.ui import brand

        out = []
        for side in ICON_SIDES:
            # (Drawn four times as big, then made smaller: its edges are smooth.)
            big = side * 4
            image = brand._image(big).copy()
            if look != "records":
                image.putalpha(image.getchannel("A").point(lambda a: a * 11 // 20))
            d = ImageDraw.Draw(image)
            if look == "records":
                r = big * (0.15 + 0.022 * loud)
                c = big * 0.72
                d.ellipse((c - r - big * .04, c - r - big * .04, c + r + big * .04, c + r + big * .04), fill=(255, 255, 255, 255))
                d.ellipse((c - r, c - r, c + r, c + r), fill=(220, 38, 38, 255))
            elif look != "waits":
                box = (big * .48, big * .48, big * .98, big * .98)
                d.ellipse(box, fill=(255, 255, 255, 255))
                dark = (60, 60, 67, 255) if look == "paused" else (200, 80, 0, 255)
                if look == "paused":
                    for x in (.62, .76):
                        d.rectangle((big * x, big * .60, big * (x + .08), big * .86), fill=dark)
                else:
                    d.rectangle((big * .69, big * .56, big * .77, big * .78), fill=dark)
                    d.rectangle((big * .69, big * .82, big * .77, big * .90), fill=dark)
            r, g, b, a = image.resize((side, side), Image.LANCZOS).split()
            out.append((side, Image.merge("RGBA", (a, r, g, b)).tobytes()))
        _DRAWN[look, loud] = out
    return _DRAWN[look, loud]
