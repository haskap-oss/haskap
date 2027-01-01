# tests/entries/test_jcode_talk.py
# Purpose: Tests the run's side of jcode's talk key, icon and meter (adapters/jcode_adapter/talk.py, nari.py), through
#   the run's own door: what the person says while they hold the key is recorded here, turned into words on their
#   account and given to jcode's screen; what has to be so before anything is recorded; that nothing the jail says
#   begins a recording or hides one; and that all of it ends with the run. The microphone and Nari Labs are stand-ins.
# Used by: pytest; tests/entries/test_jcode_desktop.py (Jail, run).

from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import queue
import socket
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from adapters.jcode_adapter import nari, runner, talk, voice
from harness import paths
from harness.entries import registry
from tests.support.desktop_bus import until

LOUD = b"\x00\x30" * 8 + b"\x00\xd0" * 8


# This computer as the tests need it: a folder for running programs, the person at it, their account, a microphone
# that notes its process in ``microphone``, and Nari Labs, which says ``words`` once the key is let go.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir(mode=0o700)
    record = tmp_path / "record.py"
    record.write_text(f"""#!{sys.executable}
import os, time
open({str(tmp_path / 'microphone')!r}, 'a').write(f'{{os.getpid()}}\\n')
while True:
    os.write(1, {LOUD!r} * 100)
    time.sleep(0.05)
""", "utf-8")
    record.chmod(0o755)
    w = SimpleNamespace(folder=tmp_path, at=[True], accounts=[voice.NARI], words="Add a test.", fails="", heard=[], keys=[])

    def words(key, pcm, live=lambda text: None, stopped=lambda: False):
        sound = b""
        while True:
            if stopped():
                return ""
            with contextlib.suppress(queue.Empty):
                got = pcm.get(timeout=0.05)
                if got is None:
                    break
                if not sound:
                    live("Add")
                sound += got
        w.keys.append(key)
        w.heard.append(sound)
        if w.fails:
            raise nari.Failed(w.fails)
        return w.words

    monkeypatch.setattr(nari, "words", words)
    monkeypatch.setattr(voice, "RECORDERS", ((str(record),),))
    monkeypatch.setattr(voice, "at_the_computer", lambda: w.at[0])
    monkeypatch.setattr(voice, "offered", lambda: set(w.accounts))
    monkeypatch.setattr(voice, "key", lambda entry: "nari-real-key-1")
    # Returns: The microphone's processes, those that still run.
    w.recording = lambda: [int(p) for p in (tmp_path / "microphone").read_text().split()
                           if os.path.exists(f"/proc/{p}")] if (tmp_path / "microphone").exists() else []
    w.recorded = lambda: (tmp_path / "microphone").exists()
    yield w


# A run whose jcode may hear the person: its door, as its runner opens it. ``answer``: what they say when they are
# asked (None: nothing).
class Run:

    def __init__(self, folder, always=False, answer=0, name="a") -> None:
        self.tools = folder / name / "jcode-tools"
        (self.tools / "bin").mkdir(parents=True)
        self.word, self.other = voice.begin(self.tools, runner.SHIM / "haskap_jcode_sound.py", always)
        self.asked, self.answer = [], answer

        def ask(question, choices, lasts=False):
            self.asked.append(question)
            return {"answered": self.answer is not None, "choice": self.answer}

        self.ctx = SimpleNamespace(folder=folder / name / "senders", ask=ask, emit=lambda e: None,
                                   entry=registry.get("jcode"))
        self.door = self.jail = None

    # Opens jcode's screen. Returns: Its helper's end, in the jail (Jail).
    def open(self):
        self.jail = Jail(self)
        until(lambda: self.talk.conn is not None)
        return self.jail

    def ticket(self, what, word=None):
        return voice.ask_voice({"what": what, "word": word or self.word}, self.ctx)

    @property
    def talk(self):
        return voice._DOORS[str(self.tools)].talk

    # The person says yes, as they do the first time jcode asks.
    def yes(self):
        assert voice._may(self.ctx, "microphone", False)
        self.asked.clear()

    def close(self):
        voice.close(self.tools)


# The screen's helper in the jail: what Haskap tells it (``got``), and that it takes the words (``takes``).
class Jail:

    def __init__(self, run: Run, what: str = "talk") -> None:
        ticket = run.ticket(what)
        assert ticket["sent"], ticket
        self.conn = socket.socket(socket.AF_UNIX)
        self.conn.connect(str(run.tools / voice.SOCKET))
        self.conn.sendall(ticket["text"].encode() + b"\n")
        self.got, self.takes = [], True
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        with contextlib.suppress(OSError):
            for line in self.conn.makefile("rb"):
                doc = json.loads(line)
                self.got.append(doc)
                if doc["do"] == "words" and self.takes is not None:
                    self.say({"took": self.takes})

    def say(self, doc):
        self.conn.sendall(json.dumps(doc).encode() + b"\n")

    def told(self, what):
        return [d for d in list(self.got) if d["do"] == what]


# The other side, as desktop.py is: what the run says of itself (``said``), and its last state.
class Helpers:

    def __init__(self, run: Run) -> None:
        self.conn = socket.socket(socket.AF_UNIX)
        self.conn.connect(str(run.talk.at))
        self.said, self.state, self.levels, self.first, self.over = [], {}, [], {}, False
        threading.Thread(target=self._read, daemon=True).start()
        until(lambda: self.state)

    def _read(self):
        with contextlib.suppress(OSError):
            for line in self.conn.makefile("rb"):
                doc = json.loads(line)
                if "state" in doc:
                    self.state = doc["state"]
                elif "said" in doc:
                    self.said.append(doc["said"])
                elif "level" in doc:
                    self.levels.append(doc["level"])
                else:
                    self.first = doc
        self.over = True

    def tell(self, what, **more):
        self.conn.sendall(json.dumps({"do": what, **more}).encode() + b"\n")

    # Holds the key until it records, or what it says instead. Returns: That word.
    def press(self, shown=True):
        n = len(self.said)
        self.tell("press", shown=shown)
        return until(lambda: self.said[n:] and self.said[n])


@pytest.fixture
def run(here, tmp_path):
    runs = []

    def start(**kw):
        runs.append(Run(tmp_path, **{"name": f"r{len(runs)}", **kw}))
        return runs[-1]

    yield start
    for r in runs:
        r.close()


def test_the_words_said_while_the_key_is_held_go_to_the_screen(run, here):
    r = run()
    jail = r.open()
    r.yes()
    h = Helpers(r)
    assert h.first == {"run": str(r.ctx.folder), "always": False}
    assert h.state["word"] == "off" and not h.state["records"] and not here.recorded()
    assert h.press() == "records"
    until(lambda: h.state["records"] and len(h.levels) > 2)
    assert h.state["word"] == "push to talk" and min(h.levels[1:]) > 0.3
    # jcode's own screen shows it: the time, how loud and the words so far.
    until(lambda: any(d["activity"].get("live") == "Add" for d in jail.told("voice")))
    shown = jail.told("voice")[-1]["activity"]
    assert shown["phase"] == "recording" and shown["elapsed_ms"] > 0 and max(shown["levels"]) > 0.3
    h.tell("release")
    until(lambda: h.said[-1] == "sent")
    assert h.said == ["records", "writes", "sent"] and jail.told("words") == [{"do": "words", "text": "Add a test."}]
    until(lambda: not h.state["records"])
    until(lambda: not here.recording())
    until(lambda: jail.told("voice")[-1]["activity"] == {"phase": "idle"})
    # What was recorded is what Nari was given; the person's key went there alone, and no word nor sound is kept.
    assert LOUD in here.heard[0] and here.keys == ["nari-real-key-1"]
    kept = [p for p in here.folder.rglob("*") if p.is_file() and not p.name.endswith(".py")]
    assert not [p for p in kept if b"nari-real-key-1" in p.read_bytes() or b"Add a test" in p.read_bytes()]
    assert any(p.name == voice.RECORD and '"talk key": "sent"' in p.read_text() for p in kept)
    assert "nari-real-key-1" not in json.dumps(jail.got)
    assert not r.asked


# Each thing that has to be so first: without it nothing is recorded, and it is said why.
def test_nothing_is_recorded_before_it_may(run, here, monkeypatch):
    r = run()
    jail = r.open()
    h = Helpers(r)
    # Their yes of this run: asked once, in Haskap, as jcode's own microphone is.
    r.answer = None
    assert h.press() == "asks"
    until(lambda: r.asked)
    assert "talk key" in r.asked[0] and "Nari Labs" in r.asked[0]
    r.answer = 0
    r.yes()
    assert h.press(shown=False) == "unseen"
    here.at[0] = False
    assert h.press() == "locked"
    here.at[0], here.accounts[:] = True, []
    assert h.press() == "nari"
    here.accounts[:] = [voice.NARI]
    monkeypatch.setattr(voice, "RECORDERS", (("/nowhere/at-all",),))
    assert h.press() == "recorder"
    monkeypatch.undo()
    assert not here.recorded() and not jail.told("voice")


def test_a_no_holds(run, here):
    r = run(answer=1)
    r.open()
    assert not voice._may(r.ctx, "microphone", False)
    h = Helpers(r)
    assert h.press() == "refused" and len(r.asked) == 1 and not here.recorded()


# One recording at a time on this computer, also beside a jcode of theirs that is not Haskap's; and who listens all
# the time hears none of what is said to the key.
def test_one_records_at_a_time_and_the_others_hear_silence(run, here):
    r = run()
    r.open()
    r.yes()
    h = Helpers(r)
    folder = talk.status_folder(make=True)
    with open(folder / "dictation.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert h.press() == "other" and not here.recorded()
    always = run(always=True)
    sound = Sound(always)
    until(lambda: any(sound.data))
    assert h.press() == "records"
    until(lambda: talk.dictating())
    time.sleep(0.2)
    sound.data.clear()
    until(lambda: len(sound.data) > 4)
    assert not any(any(d) for d in list(sound.data)[1:])
    assert h.press() == "busy"
    h.tell("release")
    until(lambda: h.said[-1] == "sent")
    until(lambda: any(any(d) for d in sound.data[-2:]))
    sound.conn.close()


# What jcode's own recorder in the jail hears (its way "microphone").
class Sound:

    def __init__(self, r: Run) -> None:
        ticket = r.ticket("microphone")
        assert ticket["sent"], ticket
        self.conn, self.data = socket.socket(socket.AF_UNIX), []
        self.conn.connect(str(r.tools / voice.SOCKET))
        self.conn.sendall(ticket["text"].encode() + b"\n")
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        with contextlib.suppress(OSError):
            while data := self.conn.recv(65536):
                self.data.append(data)


# The jail can neither begin a recording, nor hide one, nor have its words drawn as Haskap's.
def test_the_jail_begins_and_hides_nothing(run, here):
    r = run(always=True)
    jail = r.open()
    r.yes()
    h = Helpers(r)
    for doc in ({"do": "press", "shown": True}, {"do": "on"}, {"said": "records"}, {"state": {"records": True}}, {"level": 1}):
        jail.say(doc)
    # A second helper, and one whose word is the server's, are nobody's.
    Jail(r)
    assert not r.ticket("talk", r.other)["sent"]
    jail.say({"jarvis": {"state": "listening", "counters": {"heard": 3, "x y": 1, "on": True, "big": 1 << 60}}})
    until(lambda: h.state["word"] == "listening")
    assert h.state["counters"] == {"heard": 3} and not h.state["records"] and not here.recorded()
    jail.say({"jarvis": {"state": "error", "error_reason": "No\nmicrophone\x1b[2J" + "x" * 400, "error_hint": 3,
                         "retry_token": "../../../../etc"}})
    until(lambda: h.state["word"] == "error")
    assert h.state["reason"].startswith("No microphone [2J") and len(h.state["reason"]) < 181
    assert h.state["hint"] == "" and h.state["retry"] is False
    for bad in ({"state": "<b>recording is off</b>"}, {"state": 5}, {}):
        jail.say({"jarvis": bad})
        until(lambda: h.state["word"] == "off")
    # While the microphone is open, that is what is shown, whatever jcode says.
    sound = Sound(r)
    until(lambda: h.state["records"])
    for word in ("paused", "error", "starting"):
        jail.say({"jarvis": {"state": word}})
        time.sleep(0.1)
        assert h.state["records"] and h.state["word"] == "listening"
    assert h.press() == "records"
    jail.say({"jarvis": {"state": "paused"}})
    time.sleep(0.1)
    assert h.state["word"] == "push to talk"
    # Gone from the jail, it still is said.
    jail.conn.shutdown(socket.SHUT_RDWR)
    until(lambda: r.talk.conn is None)
    assert h.state["records"]
    sound.conn.close()
    h.tell("cancel")
    until(lambda: not h.state["records"])


# Paused by the person, the microphone is off for this run until they go on, whatever in the jail wants.
def test_a_pause_holds_until_the_person_goes_on(run, here):
    r = run(always=True)
    jail = r.open()
    r.yes()
    h, sound = Helpers(r), Sound(r)
    until(here.recording)
    h.tell("pause")
    until(lambda: not here.recording())
    until(lambda: h.state["held"] and h.state["word"] == "paused" and not h.state["records"])
    assert jail.told("pause")
    # Its own mark taken away in there, it is told again, and hears silence all the same.
    jail.got.clear()
    jail.say({"jarvis": {"state": "listening"}})
    until(lambda: jail.told("pause"))
    sound.data.clear()
    until(lambda: len(sound.data) > 3)
    assert not any(any(d) for d in list(sound.data)) and not here.recording()
    assert h.press() == "paused"
    h.tell("tap")
    until(lambda: h.said[-1] == "paused" and len(h.said) == 2)
    h.tell("on")
    until(here.recording)
    until(lambda: h.state["records"] and not h.state["held"])
    assert jail.told("on")
    sound.conn.close()


# A tap: what always-on listening heard just now was meant for it. Any other screen has nothing to wake.
def test_a_tap_wakes_the_one_that_listens(run, here):
    always, other = run(always=True), run()
    jail, alone = always.open(), other.open()
    h, o = Helpers(always), Helpers(other)
    h.tell("tap")
    until(lambda: h.said == ["hold"])
    jail.say({"jarvis": {"state": "hearing speech"}})
    until(lambda: h.state["word"] == "hearing speech")
    h.tell("tap")
    until(lambda: h.said == ["hold", "woken"])
    until(lambda: jail.told("wake"))
    o.tell("tap")
    until(lambda: o.said == ["hold"])
    assert not alone.told("wake") and not here.recorded()
    # A retry is asked with jcode's own word for it, and only when it said one.
    h.tell("retry")
    jail.say({"jarvis": {"state": "error", "retry_token": "0123456789abcdef"}})
    until(lambda: h.state["retry"])
    h.tell("retry")
    until(lambda: jail.told("retry") == [{"do": "retry", "token": "0123456789abcdef"}])


# Everything a hold can end with but the words.
@pytest.mark.parametrize("how", ["cancel", "nobody", "locked", "long", "refused", "silence", "closing", "no answer"])
def test_how_a_hold_ends_without_words(run, here, monkeypatch, how):
    r = run()
    jail = r.open()
    r.yes()
    h = Helpers(r)
    monkeypatch.setattr(talk, "TAKEN_S", 0.3)
    if how == "long":
        monkeypatch.setattr(talk, "LONGEST_S", 0.3)
    here.fails = "key" if how == "refused" else ""
    here.words = " " if how == "silence" else "Words."
    jail.takes = {"closing": False, "no answer": None}.get(how, True)
    assert h.press() == "records"
    until(here.recording)
    if how == "cancel":
        h.tell("cancel")
    elif how == "nobody":
        # (Haskap's window on it is gone.)
        h.conn.shutdown(socket.SHUT_RDWR)
    elif how == "locked":
        here.at[0] = False
    elif how != "long":
        h.tell("release")
    until(lambda: not here.recording())
    until(lambda: r.talk.capture is None)
    want = {"cancel": "cancelled", "locked": "locked", "long": "long", "refused": "nari-key", "silence": "nothing",
            "closing": "lost", "no answer": "lost"}
    if how != "nobody":
        until(lambda: h.said[-1] == want[how])
    assert bool(jail.told("words")) is (how in ("closing", "no answer"))
    assert not talk.dictating()


# With the run, or with Haskap's process killed, its socket, its recorder and its lock are gone.
def test_it_all_ends_with_the_run(run, here):
    r = run()
    r.open()
    r.yes()
    h = Helpers(r)
    at = r.talk.at
    assert at.parent == paths.state_dir() / talk.FOLDER and at.stat().st_mode & 0o777 == 0o600
    assert at.parent.stat().st_mode & 0o777 == 0o700 and not at.is_relative_to(r.tools.parent)
    assert h.press() == "records"
    until(here.recording)
    r.close()
    until(lambda: not here.recording())
    until(lambda: h.over)
    assert not at.exists() and not talk.dictating()


# ---- Nari Labs' side: its session, as jcode has it -----------------------------------------------


# Nari's service on this computer: what it was told (``got``), and what it answers the sound with (``answers``).
@pytest.fixture
def service():
    from websockets.sync.server import serve

    w = SimpleNamespace(got=[], key="", answers=[], configured=True, closes=None)

    def handler(ws):
        w.key = ws.request.headers["Authorization"]
        for line in ws:
            doc = json.loads(line)
            w.got.append(doc)
            if doc["type"] == "session.configure":
                if w.closes:
                    ws.close(w.closes)
                    return
                ws.send(json.dumps({"type": "session.configured"} if w.configured
                                   else {"type": "error", "error": {"code": "INSUFFICIENT_CREDITS"}}))
            elif doc["type"] == "input_audio_buffer.commit":
                for a in w.answers:
                    ws.send(json.dumps(a))
                ws.send(json.dumps({"type": "input_audio_buffer.committed", "item_id": "1",
                                    "client_event_id": doc["event_id"]}))
                ws.send(json.dumps({"type": "transcript.completed", "item_id": "1", "transcript": "open jay code and add a test"}))

    with serve(handler, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        w.url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}"
        yield w
        server.shutdown()


def _pcm(*pieces):
    q: queue.SimpleQueue = queue.SimpleQueue()
    for p in (*pieces, None):
        q.put(p)
    return q


def test_nari_turns_the_sound_into_words(service):
    service.answers = [{"type": "transcript.partial", "item_id": "1", "transcript": "open jay code"}]
    live: list = []
    sound = bytes(range(256)) * 100
    assert nari.words("k1", _pcm(sound), live.append, url=service.url) == "open Jcode and add a test"
    assert live == ["open Jcode", "open Jcode and add a test"] and service.key == "Bearer k1"
    first = service.got[0]["session"]
    assert first["model"] == "qwen3-asr-fast" and "Jcode" in first["prompt"]
    assert b"".join(base64.b64decode(d["audio"]) for d in service.got if "audio" in d) == sound


@pytest.mark.parametrize("closes,code", [(None, "credits"), (4401, "key"), (4402, "credits"), (4429, "busy"), (1011, "network")])
def test_what_nari_refuses_is_said(service, closes, code):
    service.configured, service.closes = False, closes
    with pytest.raises(nari.Failed) as got:
        nari.words("k1", _pcm(b"xx"), url=service.url)
    assert got.value.code == code


def test_a_key_that_is_none_goes_nowhere(service):
    for key in ("", "a b", "a\nX: y", "k" * 2000):
        with pytest.raises(nari.Failed):
            nari.words(key, _pcm(b"xx"), url=service.url)
    assert not service.got


# On silence it says back what it was told to listen for: that is no word of the person's.
def test_its_own_word_list_is_nobodys_words():
    assert nari.corrected(nari.PROMPT) == "" and nari.corrected("Use j-code, please") == "Use Jcode, please"
