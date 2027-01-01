# tests/entries/test_jcode_desktop.py
# Purpose: Tests jcode's desktop helpers (adapters/jcode_adapter/desktop.py, bus.py) against a desktop of the test's own:
#   the talk key by its shortcuts, the notification without which nothing is recorded, which screen a press goes to,
#   the icon and its click, and jcode's own scripts for Waybar reading what is written for them and pausing by a
#   click. Nothing of the real desktop is asked, and no shortcut is registered there.
# Used by: pytest.

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace

import pytest

from adapters.jcode_adapter import desktop, keys, talk, voice
from harness.entries import registry, upstream
from harness.ui import host_runs
from tests.entries.test_jcode_talk import Run, Sound, here  # noqa: F401 - a fixture
from tests.support.desktop_bus import NOTES, PORTAL, WATCHER, Desktop, until

pytest.importorskip("jeepney", reason="jeepney (requirements.lock) is not installed here")
OFF = desktop.choices(None)


# The desktop, and the runs there are: ``w.run(...)`` opens a jcode screen on project ``name``, ``w.on(...)`` switches
# helpers on.
@pytest.fixture
def w(here, tmp_path, monkeypatch):  # noqa: F811
    d = Desktop(tmp_path / "bus")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", d.address)
    monkeypatch.setattr(host_runs, "root_of", lambda state: tmp_path)
    monkeypatch.setattr(host_runs, "_describe", lambda folder: {"repo": f"/home/me/{folder.name}", "state": "running"})
    monkeypatch.delenv("NIRI_SOCKET", raising=False)
    here.d, here.runs, here.helpers = d, [], None

    def run(name, yes=True, **kw):
        r = Run(tmp_path, name=name, **kw)
        r.open()
        if yes:
            r.yes()
        here.runs.append(r)
        return r

    def on(**chosen):
        if here.helpers is None:
            here.helpers = desktop.Helpers(None, registry.get("jcode"), desktop.choices({**OFF, **chosen}))
        else:
            here.helpers.set(desktop.choices({**OFF, **chosen}))
        return here.helpers

    here.run, here.on = run, on
    yield here
    if here.helpers is not None:
        here.helpers.close()
    for r in here.runs:
        r.close()
    d.close()


# Returns: The titles of the notifications shown.
def titles(d) -> list[str]:
    return [n["title"] for n in d.notes]


def test_the_key_works_in_any_window(w):
    r = w.run("widgets")
    h = w.on(key="desktop")
    until(lambda: h.now().get("key") == "on")
    assert h.now()["trigger"] == "Ctrl+Alt+Space" and w.d.apps == ["Haskap"]
    (_session, name, more), = w.d.bound
    assert name == "jcode-talk" and more["description"][1] == "Talk to jcode (hold)"
    until(lambda: h.screens)
    w.d.key(True)
    until(w.recording)
    # It is said before anything is recorded, and by which project's screen.
    assert w.d.notes[0]["title"] == "jcode listens: widgets"
    w.d.key(False)
    until(lambda: r.jail.told("words"))
    until(lambda: titles(w.d)[-1] == "Sent to widgets")
    assert r.jail.told("words") == [{"do": "words", "text": "Add a test."}] and not w.recording()
    assert len({n["id"] for n in w.d.notes}) == 1, "one notification, changed in place"
    # A short press wakes the one that listens; this one does not.
    w.d.key(True)
    w.d.key(False)
    until(lambda: w.d.notes[-1]["text"] == "Hold the key while you speak.")
    # Another app's shortcut, or another session's, is none of it.
    n = len(w.d.notes)
    w.d.key(True, name="other")
    w.d.key(True, session="/org/freedesktop/portal/desktop/session/9")
    time.sleep(0.5)
    assert len(w.d.notes) == n and not w.recording()


# Two screens, one key: the one that listens all the time, else the one opened last, and it is said which.
def test_with_two_screens_it_says_which_hears(w):
    first = w.run("one")
    os.utime(first.talk.at, (time.time() - 60,) * 2)
    second = w.run("two")
    h = w.on(key="desktop")
    until(lambda: h.now().get("key") == "on" and len(h.screens) == 2)
    w.d.key(True)
    until(w.recording)
    w.d.key(False)
    until(lambda: titles(w.d)[-1] == "Sent to two")
    assert second.jail.told("words") and not first.jail.told("words")
    always = w.run("three", always=True)
    os.utime(always.talk.at, (time.time() - 90,) * 2)
    until(lambda: len(h.screens) == 3)
    w.d.key(True)
    until(w.recording)
    w.d.key(False)
    until(lambda: titles(w.d)[-1] == "Sent to three")
    # It closes: the key is the others' again.
    always.close()
    until(lambda: len(h.screens) == 2)


# Nothing would say so: notifications kept back, or none there, and no icon.
def test_unseen_it_records_nothing(w):
    w.run("widgets")
    w.d.inhibited = True
    h = w.on(key="desktop")
    until(lambda: h.now().get("key") == "on" and h.screens)
    w.d.key(True)
    until(lambda: w.d.notes and "shows no notifications now" in w.d.notes[-1]["text"])
    w.d.key(False)
    time.sleep(0.3)
    assert not w.recorded()
    # The icon says it too: with it there, the key works.
    h = w.on(key="desktop", icon=True)
    until(w.d.icon)
    w.d.key(True)
    until(w.recording)
    until(lambda: "Your microphone records" in w.d.icon()["text"])
    w.d.key(False)
    until(lambda: titles(w.d)[-1] == "Sent to widgets")


# The run's yes comes first, asked in Haskap.
def test_the_run_asks_first(w):
    r = w.run("widgets", yes=False, answer=None)
    h = w.on(key="desktop")
    until(lambda: h.now().get("key") == "on" and h.screens)
    w.d.key(True)
    until(lambda: r.asked and w.d.notes and "Haskap asks you first" in w.d.notes[-1]["text"])
    w.d.key(False)
    time.sleep(0.2)
    assert not w.recorded()


# No screen is open: it says so, or starts one that listens all the time, where that is switched on.
def test_with_none_open(w, monkeypatch):
    started = []
    monkeypatch.setattr(host_runs, "start", lambda state, entry, body: (
        started.append((entry, body)), (202, {"run_id": "r-new"}))[1])
    from harness.entries import schedules

    monkeypatch.setattr(schedules, "_model_for", lambda state, entry: "a/b")
    h = w.on(key="desktop")
    until(lambda: h.now().get("key") == "on")
    w.d.key(True)
    until(lambda: titles(w.d) == ["No jcode screen is open"])
    w.d.key(False)
    assert not started
    w.on(key="desktop", open=True)
    w.d.key(True)
    until(lambda: w.d.notes[-1]["title"] == "jcode is opening" and w.d.notes[-1]["text"])
    w.d.key(False)
    w.d.key(True)
    time.sleep(0.4)
    w.d.key(False)
    (entry, body), = started
    assert entry == "jcode" and body["entry_point"] == "terminal" and body["task"] == "jarvis: always"
    assert body["works_on"] == "project" and body["model"] == "a/b" and not w.recorded()


@pytest.mark.parametrize("names,given,want", [
    ((PORTAL, NOTES, WATCHER), "", "none"), ((PORTAL, NOTES, WATCHER), None, "none"), ((NOTES,), "x", "missing")])
def test_a_desktop_that_gives_no_key(w, tmp_path, monkeypatch, names, given, want):
    d = Desktop(tmp_path / "other", names, given)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", d.address)
    try:
        h = w.on(key="desktop")
        until(lambda: h.now().get("key") == want)
        row = desktop.view(h.chosen, h.now())[0]
        assert row["problem"] == {"none": "Your desktop gave it no keys.",
                                  "missing": "Your desktop gives apps no shortcuts of their own."}[want]
        assert bool(row.get("buttons")) is (want == "none")
    finally:
        w.on()
        d.close()


# Switched off, or Haskap's end: its session with the desktop is closed, and nothing of it is left there.
# Another program of the desktop can send a signal to Haskap itself, which the bus brings whoever it is from: only the
#   desktop's own is a press of the key, also once another program has the desktop's name.
def test_a_signal_of_another_program_is_no_press_of_the_key(w, monkeypatch):
    from jeepney import DBusAddress, HeaderFields, new_method_call, new_signal
    from jeepney.io.blocking import open_dbus_connection

    from adapters.jcode_adapter import bus

    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", w.d.address)
    dbus = "org.freedesktop.DBus"
    there, heard = bus.Bus(), []
    there.on(PORTAL, bus.SHORTCUTS, "Activated", lambda _p, body, _s: heard.append(body[0]))
    there.on(dbus, dbus, "NameOwnerChanged", lambda _p, body, _s: heard.append(body[0]))
    other = open_dbus_connection(w.d.address)

    def say(words: str, interface=bus.SHORTCUTS, member="Activated", to: str | None = there.name) -> None:
        msg = new_signal(DBusAddress(bus.PORTAL_AT, None, interface), member, "s", (words,))
        if to:
            msg.header.fields[HeaderFields.destination] = to
        other.send(msg)

    try:
        say("forged")
        say("forged", dbus, "NameOwnerChanged")
        w.d.signal(bus.PORTAL_AT, bus.SHORTCUTS, "Activated", "s", ("pressed",))
        until(lambda: "pressed" in heard)
        # (The name goes to another, as when the desktop's part starts anew.)
        address = DBusAddress("/org/freedesktop/DBus", dbus, dbus)
        w.d._say(new_method_call(address, "ReleaseName", "s", (PORTAL,)))
        until(lambda: PORTAL in heard)
        other.send_and_get_reply(new_method_call(address, "RequestName", "su", (PORTAL, 4)))
        say("anew", to=None)
        until(lambda: "anew" in heard)
        assert "forged" not in heard, heard
    finally:
        other.close()
        there.close()


# Nor can it answer in the place of the bus or of the desktop: what it says under a number that it guessed is no answer.
def test_an_answer_of_another_program_is_none(w, monkeypatch):
    from jeepney import (
        DBusAddress,
        HeaderFields,
        MessageType,
        new_method_call,
        new_signal,
    )
    from jeepney.io.blocking import open_dbus_connection

    from adapters.jcode_adapter import bus

    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", w.d.address)
    there, heard = bus.Bus(), []
    there.on(PORTAL, bus.SHORTCUTS, "Activated", lambda _p, body, _s: heard.append(body[0]))
    other, stop = open_dbus_connection(w.d.address), threading.Event()

    def forge():
        # (To every number there can be by now, over and over, and each followed by a press.)
        while not stop.is_set():
            for n in range(1000, 1040):
                msg = new_method_call(DBusAddress("/", there.name, "x.y"), "x", "s", (other.unique_name,))
                msg.header.message_type = MessageType.method_return
                for field in (HeaderFields.path, HeaderFields.member, HeaderFields.interface):
                    msg.header.fields.pop(field, None)
                msg.header.fields[HeaderFields.reply_serial] = n
                other.send(msg)
            press = new_signal(DBusAddress(bus.PORTAL_AT, there.name, bus.SHORTCUTS), "Activated", "s", ("forged",))
            other.send(press)

    forging = threading.Thread(target=forge, daemon=True)
    forging.start()
    try:
        for _ in range(20):
            owner = there.call(bus.DBUS, bus.DBUS_AT, bus.DBUS, "GetNameOwner", "s", (PORTAL,))[0]
            assert owner == w.d.conn.unique_name
            assert there.call(PORTAL, bus.PORTAL_AT, bus.PROPERTIES, "Get", "ss", (bus.SHORTCUTS, "version")) == (("u", 2),)
        w.d.signal(bus.PORTAL_AT, bus.SHORTCUTS, "Activated", "s", ("pressed",))
        until(lambda: "pressed" in heard, 30)
        assert "forged" not in heard
        with pytest.raises(bus.Refused):
            there.call("org.example.Nobody", "/", "org.example.Nobody", "Ping")
    finally:
        stop.set()
        forging.join(5)
        other.close()
        there.close()


def test_switched_off_the_desktop_keeps_nothing_of_it(w):
    w.run("widgets")
    h = w.on(key="desktop", icon=True, bar=True)
    until(lambda: h.now().get("key") == "on")
    until(w.d.icon)
    folder = talk.status_folder()
    until(lambda: (folder / f"{os.getpid()}.json").exists())
    assert list(w.d.sessions.values()) == [True]
    h.press("choose")
    until(lambda: w.d.configured)
    w.on(icon=True)
    until(lambda: list(w.d.sessions.values()) == [False])
    until(lambda: not list(folder.glob(f"{os.getpid()}.*")))
    assert w.d.icon()
    h.close()
    until(lambda: w.d.icon() is None)
    assert not h.thread.is_alive()
    assert not list(folder.parent.glob("jcode-haskap-*"))
    w.helpers = None


# One that was switched off while the desktop still asked the person: what they answer then is nothing.
def test_an_answer_that_comes_late_is_nobodys(w):
    w.d.asks.clear()
    h = w.on(key="desktop")
    until(lambda: w.d.bound)
    assert h.now()["key"] == "waits" and desktop.view(h.chosen, h.now())[0]["busy"]
    w.on(icon=True)
    until(lambda: list(w.d.sessions.values()) == [False])
    w.d.asks.set()
    time.sleep(0.3)
    assert "key" not in h.now()


# The desktop's bus ends and comes back: a hold ends with it, and the key is asked for again.
def test_the_desktop_starts_anew(w, tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "AGAIN_S", 0.2)
    w.run("widgets")
    h = w.on(key="desktop")
    until(lambda: h.now().get("key") == "on" and h.screens)
    w.d.key(True)
    until(w.recording)
    w.d.close()
    until(lambda: not w.recording())
    until(lambda: h.now()["key"] == "ended")
    w.d = d = Desktop(tmp_path / "again")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", d.address)
    until(lambda: h.now()["key"] == "on")


def test_the_icon_shows_the_microphone_and_a_click_pauses_it(w):
    h = w.on(icon=True)
    until(lambda: h.bus is not None)
    time.sleep(0.2)
    assert w.d.icon() is None, "no screen is open"
    r = w.run("widgets", always=True)
    until(w.d.icon)
    got = w.d.icon()
    assert got["title"] == "jcode · widgets" and got["text"] == "Your microphone is off. Click to pause."
    assert sorted(p[0] for p in got["pictures"]) == [22, 32, 48]
    assert all(len(p[2]) == p[0] * p[1] * 4 for p in got["pictures"])
    sound = Sound(r)
    until(lambda: w.d.icon()["text"] == "Your microphone records. Click to pause.")
    assert w.d.icon()["pictures"] != got["pictures"]
    w.d.click()
    until(lambda: not w.recording())
    until(lambda: w.d.icon()["text"] == "Paused: your microphone is off. Click to go on.")
    # Nothing in the jail takes the pause away, nor says that it records.
    r.jail.say({"jarvis": {"state": "listening"}})
    time.sleep(0.3)
    assert "Paused" in w.d.icon()["text"] and not w.recording()
    w.d.click()
    until(w.recording)
    r.jail.say({"jarvis": {"state": "error", "error_reason": "No key", "retry_token": "0123456789abcdef"}})
    sound.conn.close()
    until(lambda: w.d.icon()["text"] == "Its listening stopped. Click to try again.\nNo key")
    w.d.click()
    until(lambda: r.jail.told("retry"))
    r.close()
    until(lambda: w.d.icon() is None)


def test_a_desktop_without_a_status_area(w):
    w.d.shows = False
    w.run("widgets")
    h = w.on(icon=True)
    until(lambda: h.now().get("icon") == "missing")
    assert "no status area" in next(r for r in desktop.view(h.chosen, h.now()) if r["id"] == "icon")["problem"]


# Returns: The path of ``name``, one of jcode's own scripts for Waybar.
def script(name) -> str:
    if desktop._scripts() is None:
        pytest.skip("jcode's source is not fetched here")
    return str(next(s for s in desktop._scripts() if s.name == name))


# jcode's own script for Waybar. Returns: What it shows now, or a click's end.
def bar(name, *args):
    env = {k: v for k, v in os.environ.items() if k != "DBUS_SESSION_BUS_ADDRESS"}
    got = subprocess.run([sys.executable, script(name), *args], env=env, capture_output=True, text=True,
                         timeout=20, check=True)
    return json.loads(got.stdout) if got.stdout.strip() else got.stderr


def test_jcodes_own_meter_reads_it_and_its_click_pauses(w):
    h = w.on(bar=True)
    until(lambda: h.bus is None and h.count is not None)
    assert bar("jarvis-voice-status.py", "--once")["class"] == "off"
    r = w.run("widgets", always=True)
    r.jail.say({"jarvis": {"state": "listening", "counters": {"heard": 3}}})
    sound = Sound(r)
    until(w.recording)
    until(lambda: bar("jarvis-voice-status.py", "--once")["class"] == "capturing")
    got = until(lambda: (now := bar("jarvis-voice-status.py", "--once", "--native")) and max(now["levels"]) == 1.0 and now)
    assert got["capturing"] and got["pid"] == os.getpid() and got["sample_interval_ms"] == 50
    assert "heard: 3" in got["tooltip"]
    bar("jarvis-voice-status.py", "--toggle")
    until(lambda: not w.recording())
    until(lambda: bar("jarvis-voice-status.py", "--once")["class"] == "paused")
    assert r.talk.held
    bar("jarvis-voice-status.py", "--toggle")
    until(w.recording)
    sound.conn.close()
    r.jail.say({"jarvis": {"state": "error", "error_reason": "No <key>", "error_hint": "Look", "retry_token": "0123456789abcdef"}})
    until(lambda: bar("jarvis-voice-status.py", "--once")["class"] == "error")
    assert "No &lt;key&gt;" in bar("jarvis-voice-status.py", "--once")["tooltip"]
    bar("jarvis-voice-status.py", "--toggle")
    until(lambda: r.jail.told("retry") == [{"do": "retry", "token": "0123456789abcdef"}])
    # (Haskap's own word for the retry is another than the jail's.)
    assert not list(talk.status_folder().glob("*0123456789abcdef"))
    r.close()
    until(lambda: bar("jarvis-voice-status.py", "--once")["class"] == "off")


def test_jcodes_own_count_of_sessions(w, tmp_path, monkeypatch):
    w.on(bar=True)
    r = w.run("widgets")
    r.jail.say({"sessions": [True, False], "agents": 3})
    monkeypatch.setenv("HOME", str(tmp_path))
    p = subprocess.Popen([sys.executable, script("jcode-sessions-status")], stdout=subprocess.PIPE, text=True)
    try:
        said = []
        import threading

        threading.Thread(target=lambda: said.extend(json.loads(x) for x in iter(p.stdout.readline, "")), daemon=True).start()
        until(lambda: any("Local: 1 streaming, 2 root sessions, 3 live" in s["tooltip"] for s in said))
        r.jail.say({"sessions": [False], "agents": 0})
        until(lambda: any("Local: 0 streaming, 1 root sessions, 0 live" in s["tooltip"] for s in said))
    finally:
        p.terminate()
        p.wait(5)
        p.stdout.close()


# The folder the meter's file is in is this person's alone, and no link in it is followed.
def test_nothing_is_written_through_a_link(w, tmp_path):
    victim = tmp_path / "mine.txt"
    victim.write_text("keep")
    folder = talk.status_folder(make=True)
    for name in (f"{os.getpid()}.new", f"{os.getpid()}.paused"):
        (folder / name).symlink_to(victim)
    r = w.run("widgets")
    w.on(bar=True)
    until(lambda: r.talk.held)
    time.sleep(0.5)
    assert victim.read_text() == "keep"
    for bad in ("link", "open"):
        w.on()
        folder = tmp_path / bad
        folder.mkdir(mode=0o700)
        at = folder / "jcode-jarvis"
        if bad == "link":
            at.symlink_to(tmp_path)
        else:
            at.mkdir()
            at.chmod(0o777)
        os.environ["XDG_RUNTIME_DIR"] = str(folder)
        assert talk.status_folder(make=True) is None
        assert "no folder of its own" in desktop.view({**OFF, "bar": True}, {})[-1]["problem"]


def test_what_the_person_chooses(monkeypatch):
    board = {"id": "/dev/input/by-id/usb-A-event-kbd", "name": "A keyboard"}
    monkeypatch.setattr(keys, "keyboards", lambda: [board])
    monkeypatch.setattr(voice, "offered", lambda: {voice.NARI})
    assert desktop.choices({"key": "x", "keyboards": ["/etc/passwd", 3], "icon": 1}) == OFF
    now = desktop.take(OFF, {"row": "key", "on": True})
    assert now["key"] == "desktop" and desktop.any_on(now)
    now = desktop.take(now, {"row": "key", "choice": "copilot"})
    assert now["keyboards"] == [board["id"]], "the one there is"
    row = desktop.view(now, {})[0]
    assert "passwords too" in next(c for c in row["choices"] if c["id"] == "copilot")["about"]
    assert row["problem"] == "Your account does not have the right to read this keyboard."
    assert desktop.take(now, {"row": "key", "many": []})["keyboards"] == []
    for bad in ({}, {"row": "key", "many": ["/dev/input/by-id/other-event-kbd"]}, {"row": "x", "on": True},
                {"row": "key", "choice": "f12"}, {"row": "icon", "on": "yes"}):
        with pytest.raises(ValueError):
            desktop.take(now, bad)
    assert not desktop.any_on(desktop.take(now, {"row": "key", "on": False}))
    monkeypatch.setattr(voice, "offered", lambda: set())
    assert "Nari Labs" in desktop.view({**OFF, "key": "desktop"}, {"key": "on"})[0]["problem"]
    assert [r["id"] for r in desktop.view(OFF, {})] == ["key", "icon", "bar"]


# What the person is to add to Waybar's files is what jcode's guide says, with the script where it is.
def test_the_lines_for_waybar():
    meter, count, native = (json.loads("{" + x["text"] + "}") for x in desktop._bar_lines())
    assert meter["custom/jarvis-voice"]["on-click"].endswith("jarvis-voice-status.py --toggle")
    assert count["custom/jcode-sessions"]["return-type"] == "json"
    assert native["waveform/jarvis"]["exec"].endswith("--native") and native["waveform/jarvis"]["width"] == 86


# A Haskap whose copy of jcode's source is not here, or from before its scripts were kept of it, fetches it as pinned
# when the meter is on, and says so when it cannot.
def test_its_scripts_are_fetched_when_they_are_not_here(w, tmp_path, monkeypatch):
    jcode = registry.get("jcode")
    asked, fails = [], [True]

    def fetch(root):
        asked.append(root)
        if fails[0]:
            raise OSError("no network")
        for s in desktop.SCRIPTS:
            (tmp_path / "src" / s).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / "src" / s).write_text("")

    monkeypatch.setattr(upstream, "restore_from", fetch)
    monkeypatch.setattr(desktop, "FETCH_S", 2.0)
    monkeypatch.setattr(registry, "get", lambda _id: replace(jcode, source_dir=tmp_path / "src"))
    row = lambda: desktop.view(w.helpers.chosen, w.helpers.now())[-1]
    w.on(bar=True)
    assert row().get("busy") or row().get("problem")
    until(lambda: "could not fetch" in row().get("problem", ""))
    fails[0] = False
    until(lambda: row().get("code"))
    assert not row().get("problem") and set(asked) == {tmp_path / "src"} and str(tmp_path) in row()["code"][0]["text"]


# Off, none of it is loaded: not the desktop's library, nor what draws the icon.
def test_switched_off_nothing_of_it_is_loaded(tmp_path):
    code = ("import sys; from types import SimpleNamespace as N; from harness.entries import desktop_helpers as d;"
            "d.tick(N()); print([m for m in ('jeepney', 'PIL', 'websockets', 'adapters.jcode_adapter.desktop') if m in sys.modules])")
    got = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True,
                         env={**os.environ, "HASKAP_HOME": str(tmp_path)})
    assert got.stdout.strip() == "[]"


