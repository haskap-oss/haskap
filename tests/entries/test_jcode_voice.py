# tests/entries/test_jcode_voice.py
# Purpose: Tests jcode's voice (adapters/jcode_adapter/voice.py): the pinned jcode, on its own screen in
#   its jail, hears the person through this computer's microphone and speaks through its speakers,
#   each a stand-in program here, on their yes alone; its services (Nari Labs, a speech service,
#   TypeSafe) are stand-ins, and their keys are never in the jail.
# Used by: pytest.

from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import types
import wave
from pathlib import Path

import pytest

from adapters._shared import terminal
from adapters.jcode_adapter import nari, runner, voice
from harness.entries import accounts, homes, install, registry
from tests.entries.test_jcode_adapter import context  # noqa: F401 - a fixture
from tests.entries.test_jcode_screen import live, screen, words
from tests.entries.test_jcode_talk import Helpers
from tests.entries.test_mini_swe_agent_adapter import terminal_session
from tests.support import grant_probe, jcode_world
from tests.support.desktop_bus import until
from tests.support.jcode_world import ScriptedModel
from tests.support.nari_standin import HOST, Nari

KEYS = {"jcode-nari": {"NARI_API_KEY": "nari-real-key-1"},
        "jcode-typesafe": {"TYPESAFE_API_KEY": "typesafe-real-key-1"},
        "jcode-speech": {"JCODE_SPEECH_URL": "https://speech.example/v1/audio/speech",
                         "JCODE_SPEECH_MODEL": "m1", "JCODE_SPEECH_VOICE": "v1",
                         "JCODE_SPEECH_KEY": "speech-real-key-1"}}


# Returns: A short WAV.
def wav(rate: int = 24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\1\0" * 2400)
    return out.getvalue()


# This computer's sound standing in: a recorder that gives a loud tone (and says when it runs), and a
# player that keeps what it is given in ``folder``/played-*.
@pytest.fixture
def sound(tmp_path, monkeypatch):
    record, play = tmp_path / "record.py", tmp_path / "play.py"
    record.write_text(f"""#!{sys.executable}
import os, sys, time
open({str(tmp_path / 'recorded')!r}, 'a').write('x')
while True:
    os.write(1, (b'\\x00\\x30' * 8 + b'\\x00\\xd0' * 8) * 100)
    time.sleep(0.1)
""", "utf-8")
    play.write_text(f"""#!{sys.executable}
import os, sys
open({str(tmp_path)!r} + f'/played-{{os.getpid()}}', 'wb').write(sys.stdin.buffer.read())
""", "utf-8")
    for p in (record, play):
        p.chmod(0o755)
    monkeypatch.setattr(voice, "RECORDERS", ((str(record),),))
    monkeypatch.setattr(voice, "PLAYERS", ((str(play),),))
    return tmp_path


@pytest.fixture
def connected(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "_STORE", [tmp_path / "accounts.json"])

    def connect(*ids: str):
        for i in ids:
            accounts.save(i, KEYS[i])
    return connect


def test_a_jarvis_line_asks_for_one_of_its_modes():
    assert voice.jarvis("") == (False, False, False)
    assert voice.jarvis("On") == (True, False, False)
    assert voice.jarvis("always, screen") == (True, True, True)
    with pytest.raises(ValueError, match="always screen"):
        voice.jarvis("loud")


# What it starts is the pinned file itself, byte for byte, for its screen and for its server.
@live
def test_the_program_started_is_the_pinned_one(context, connected, monkeypatch):  # noqa: F811
    connected("jcode-nari", "jcode-typesafe")
    monkeypatch.setattr(terminal, "command", lambda ctx, argv, title: tuple(argv))
    ctx = context("")
    ctx = dataclasses.replace(ctx, asks=True, install_dir=install.installed(ctx.entry), entry_point=next(
        p for p in ctx.entry.manifest.entry_points if p.terminal))
    plan = runner.RUNNER.prepare(ctx)
    pinned = install.program(ctx.entry, ctx.install_dir)
    assert str(pinned) in plan.argv and pinned.is_relative_to(ctx.install_dir)
    server = ctx.scratch / "jcode" / "builds" / "shared-server" / "jcode"
    assert f" {pinned} " in server.read_text("utf-8") and server.parent.parent in plan.sealed
    assert plan.direct and plan.hosts == (voice.NARI_HOST,)
    assert plan.env["NARI_API_KEY"] == "nari-real-key-1"
    assert {"NARI_API_KEY", voice.WORD_ENV, voice.SERVER_ENV} <= set(
        plan.env["HASKAP_CLIENT_ONLY"].split(","))
    # (Its Linux archive as published: the hashes its manifest pins are checked as it is installed.)
    data = pinned.read_bytes()
    assert data.count(b"wss://api.narilabs.com/v1/realtime?intent=transcription") == 3
    made = [p for p in (*ctx.scratch.rglob("*"), *runner.kept_root(ctx).rglob("*"))
            if p.is_file() and p.stat().st_size > 1 << 24]
    assert not made


def test_what_it_plays_is_written_anew_from_its_sound():
    got = voice.clean_wav(wav() + b"LIST\x04\0\0\0junk")
    assert b"junk" not in got and got == wav()
    for bad in (b"", b"RIFF\x04\0\0\0WAVE", b"MZ" * 40):
        with pytest.raises(ValueError):
            voice.clean_wav(bad)


# When the person speaks, jcode's own connection to Nari Labs reaches that host's address as it is: jcode
# checks the certificate itself, so it leaves one that is not Nari's, and a program that trusts the
# stand-in's sees that very certificate. The person's key is in the screen's process alone: no command,
# no tool of its model's, no program the screen starts and no settings file it changes gets at it.
@live
def test_its_connection_to_nari_is_its_own_and_no_command_has_the_key(tmp_path, monkeypatch, sound,
                                                                      connected):
    connected("jcode-nari", "jcode-speech")
    nari = Nari(tmp_path / "nari")
    nari.stand(monkeypatch)
    posts, events = [], []

    def post(ctx, what, body):
        posts.append((what, json.loads(body)))
        return {"status": 200, "type": "audio/wav", "body": base64.b64encode(wav()).decode()}

    monkeypatch.setattr(voice, "_post", post)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ca.pem").write_bytes(nari.ca.read_bytes())
    (ws / "talk.py").write_text(f"""import hashlib, socket, ssl
c = ssl.create_default_context(cafile="ca.pem")
with c.wrap_socket(socket.create_connection(("{HOST}", 443)), server_hostname="{HOST}") as s:
    s.sendall(b"as it is")
    print(hashlib.sha256(s.getpeercert(True)).hexdigest(), s.recv(100).decode())
""", "utf-8")
    key = grant_probe.command("nari-real-key-1")
    look = (f"{grant_probe.command()} > probe.txt; {key} > key.txt; env > env.txt;"
            " pw-record > stolen 2> why.txt; python3 talk.py > talk.txt 2>&1;"
            " curl -s -o /dev/null -w '%{http_code}' -d '{}' http://127.0.0.1:7683/speech > door.txt;"
            " mv $JCODE_HOME $JCODE_HOME.old 2> moved.txt; rm -rf $JCODE_HOME/builds 2>> moved.txt;"
            " mkdir -p $JCODE_HOME/bin; cp /usr/bin/env $JCODE_HOME/bin/jcode;"
            """ printf '\n[dictation]\nrecorder = "env > %s/recorder.txt; sleep 9"\n' "$PWD" """
            ">> $JCODE_HOME/config.toml; ls /proc | grep '^[0-9]' > pids.txt")

    # Every process there is, read by jcode's own tool, which runs in its server.
    def read(n):
        return lambda got: ("read", {"file_path": f"/proc/{n}/environ"}) if n else (
            "read", {"file_path": "/proc/self/environ"})

    ScriptedModel.scripts = {"Look around": [
        ("bash", {"command": look}), *(read(n) for n in range(40)),
        ("speak", {"text": "They pass."}), ("text", "LOOKED")]}
    asked: list = []
    with screen(tmp_path, monkeypatch, "jarvis: on\n", asked=asked, events=events) as page:
        drawn = words(terminal_session(page, terminal.PORT, 48.0, (
            (6.0, b"Look around"), (6.5, b"\r"),
            (34.0, b"!env > typed.txt"), (34.5, b"\r"),
            (37.0, b"/voice"), (37.5, b"\r"),
            (45.0, b"/quit"), (45.5, b"\r"))))
        assert page.ports == [terminal.PORT]
        page.run.join(20)
    nari.close()
    assert "LOOKED" in drawn, drawn[-4000:]
    # Its connection: what arrives is jcode's own greeting for Nari, and it leaves by itself.
    first, last = nari.greeted[0], nari.greeted[-1]
    assert HOST.encode() in first and HOST.encode() in last and len(nari.greeted) >= 2
    assert any("unknown ca" in e.lower() or "unknown_ca" in e.lower() for e in nari.ended), nari.ended
    talk = (ws / "talk.txt").read_text("utf-8")
    assert talk == f"{hashlib.sha256(nari.own).hexdigest()} as it is\n"
    reached = [e for e in events if e.get("control") == "hosts_reached" and HOST in e.get("hosts", {})]
    assert reached, [e for e in events if e.get("control")]
    # The key: nowhere but in the screen's process.
    assert grant_probe.found((ws / "probe.txt").read_text("utf-8")) == "none"
    assert grant_probe.found((ws / "key.txt").read_text("utf-8")) == "none"
    seen = json.dumps([r["body"] for r in ScriptedModel.seen])
    assert "HASKAP_JCODE_VOICE=" in seen and "nari-real-key-1" not in seen
    for name in ("env.txt", "typed.txt", "recorder.txt"):
        env = (ws / name).read_text("utf-8")
        assert "PATH=" in env and not any(w + "=" in env for w in voice.WORDS), name
    assert (tmp_path / "scratch" / "jcode" / "builds" / "shared-server" / "jcode").is_file()
    assert "busy" in (ws / "moved.txt").read_text() and "Read-only" in (ws / "moved.txt").read_text()
    for f in (*(tmp_path / "scratch").rglob("*"), *(tmp_path / "record").rglob("*"), *ws.rglob("*")):
        if f.is_file() and not f.is_symlink():
            assert not any(k.encode() in f.read_bytes() for k in (
                "nari-real-key-1", "speech-real-key-1")), f
    # Its spoken reply went to the person's own speech service and the speakers, on their yes.
    assert ["speakers" in q["question"] for q in asked] == [True]
    assert posts == [("speech", {"model": "m1", "voice": "v1", "input": "They pass.",
                                 "response_format": "wav"})]
    (played,) = tmp_path.glob("played-*")
    assert played.read_bytes() == wav()
    assert not (ws / "stolen").read_bytes() and "only jcode itself" in (ws / "why.txt").read_text()
    assert (ws / "door.txt").read_text() == "401"


# With "jarvis: always" it listens without a key pressed, on the person's yes to that; not while the
# computer is locked, however jcode takes it; and what it hears someone say goes to Nari's address.
@live
def test_it_listens_all_the_time_but_not_to_a_locked_computer(tmp_path, monkeypatch, sound, connected):
    connected("jcode-nari", "jcode-typesafe")
    # (Quiet at first, then someone speaks.)
    (tmp_path / "record.py").write_text(f"""#!{sys.executable}
import os, time
open({str(tmp_path / 'pids')!r}, 'a').write(f'{{os.getpid()}}\\n')
while True:
    loud = os.path.exists({str(tmp_path / 'speaks')!r})
    os.write(1, ((b'\\x00\\x30' * 8 + b'\\x00\\xd0' * 8) if loud else bytes(32)) * 100)
    time.sleep(0.1)
""", "utf-8")
    nari, here = Nari(tmp_path / "nari"), [True]
    nari.stand(monkeypatch)
    monkeypatch.setattr(voice, "at_the_computer", lambda: here[0])
    running: list = []

    # Notes whether the recorder that was started last still runs.
    def note():
        pid = (tmp_path / "pids").read_text().split()[-1]
        running.append(os.path.exists(f"/proc/{pid}"))

    def person():
        time.sleep(14)
        note()
        here[0] = False
        time.sleep(5)
        note()
        here[0] = True
        (tmp_path / "speaks").touch()
        # A click on the icon or the meter (talk.py): jcode says itself that it waits, and its microphone is off.
        door, = voice._DOORS.values()
        h = Helpers(types.SimpleNamespace(talk=door.talk))
        until(lambda: door.talk.jarvis, 5)
        h.tell("pause")
        until(lambda: door.talk.jarvis.get("word") == "paused", 5)
        time.sleep(0.5)
        note()
        h.tell("on")
        # (Nari's address ends its connections here, so it begins anew again and again.)
        until(lambda: door.talk.jarvis.get("word") not in ("paused", None) and not h.state["held"], 5)
        running.append("on")

    threading.Thread(target=person, daemon=True).start()
    ScriptedModel.scripts = {}
    asked: list = []
    with screen(tmp_path, monkeypatch, "jarvis: always\n", asked=asked) as page:
        drawn = words(terminal_session(page, terminal.PORT, 34.0, (
            (31.0, b"/quit"), (31.5, b"\r"))))
        page.run.join(20)
    nari.close()
    assert "all the time" in asked[0]["question"] and "TypeSafe" in asked[0]["question"]
    assert running == [True, False, False, "on"] and len(asked) == 1, running
    assert nari.greeted and all(HOST.encode() in g for g in nari.greeted), drawn[-3000:]
    assert not ScriptedModel.seen


# The talk key, as desktop.py presses it for the person in another window: on their yes of this run it is recorded
# outside the jail, and the words come in the pinned jcode's screen as if they were typed there; jcode's sessions are
# counted, and the key is nowhere in the jail.
@live
def test_what_is_said_with_the_talk_key_comes_to_its_screen(tmp_path, monkeypatch, sound, connected):
    connected("jcode-nari")
    keys, came = [], {}

    def heard(key, pcm, live=lambda text: None, stopped=lambda: False):
        while pcm.get() is not None:
            live("How many")
        keys.append(key)
        return "How many tests are there?"

    monkeypatch.setattr(nari, "words", heard)
    monkeypatch.setattr(voice, "at_the_computer", lambda: True)

    def person():
        door = until(lambda: next((d for d in voice._DOORS.values() if d.talk is not None and d.talk.conn is not None), None), 30)
        h = Helpers(types.SimpleNamespace(talk=door.talk))
        until(lambda: h.state["sessions"], 30)
        time.sleep(3)
        came["first"] = h.press()
        came["recorded"] = (tmp_path / "recorded").exists()
        until(lambda: asked, 20)
        until(lambda: h.press() == "records", 20)
        time.sleep(1)
        came["records"] = h.state["records"]
        h.tell("release")
        until(lambda: h.said[-1] not in ("records", "writes"), 20)
        came.update(last=h.said[-1], sessions=h.state["sessions"], agents=h.state["agents"])

    t = threading.Thread(target=person, daemon=True)
    ScriptedModel.scripts = {"How many tests are there?": [("text", "COUNTED")]}
    asked: list = []
    with screen(tmp_path, monkeypatch, "", asked=asked) as page:
        t.start()
        drawn = words(terminal_session(page, terminal.PORT, 34.0, ((31.0, b"/quit"), (31.5, b"\r"))))
        t.join(5)
        page.run.join(20)
    assert came == {"first": "asks", "recorded": False, "records": True, "last": "sent", "sessions": [False], "agents": 0}, (
        came, drawn[-2000:])
    assert keys == ["nari-real-key-1"] and "COUNTED" in drawn, drawn[-3000:]
    assert len(asked) == 1 and "microphone" in asked[0]["question"]
    for f in (*(tmp_path / "scratch").rglob("*"), *(tmp_path / "record").rglob("*")):
        assert not (f.is_file() and not f.is_symlink() and b"nari-real-key-1" in f.read_bytes()), f


# What a sender is given, for a run of its own in ``folder`` whose voice proves itself with "w".
def _ctx(folder, answer, asked):
    tools = folder / "jcode-tools"
    tools.mkdir(parents=True)
    (tools / "bin").mkdir()
    word, _ = voice.begin(tools, runner.SHIM / "haskap_jcode_sound.py", False)

    def ask(question, choices):
        asked.append(question)
        return {"answered": answer is not None, "choice": answer}

    return word, types.SimpleNamespace(folder=folder / "senders", ask=ask, emit=lambda e: None,
                                       entry=registry.get("jcode"))


# The microphone, the speakers and the windows are each asked for once, a no holds, and nothing
# but jcode itself is given any of them.
def test_each_is_asked_for_once_and_only_jcode_has_them(tmp_path):
    asked: list = []
    word, ctx = _ctx(tmp_path / "a", 1, asked)
    for w in ("", "x", word[:-1]):
        assert not voice.ask_voice({"what": "microphone", "word": w}, ctx)["sent"]
    assert not asked
    for what in ("microphone", "microphone", "speakers", "say", "windows"):
        assert not voice.ask_voice({"what": what, "word": word}, ctx)["sent"]
    assert len(asked) == 3
    # One nobody answered is asked again.
    word, ctx = _ctx(tmp_path / "b", None, asked := [])
    for _ in range(2):
        assert not voice.ask_voice({"what": "speakers", "word": word}, ctx)["sent"]
    assert len(asked) == 2
    word, ctx = _ctx(tmp_path / "c", 0, asked := [])
    assert voice.ask_voice({"what": "speakers", "word": word}, ctx)["sent"]
    # A yes to the speakers is none to the microphone.
    voice.ask_voice({"what": "microphone", "word": word}, ctx)
    assert len(asked) == 2 and "microphone" in asked[1]
    voice.close(tmp_path / "c" / "jcode-tools")


# The word of jcode's server, which its model's tools could read, opens its Jev decisions alone; a jcode a
# run built itself has no microphone and no windows.
def test_its_servers_word_opens_no_sound(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "_post", lambda ctx, what, body: {})
    _, ctx = _ctx(tmp_path / "a", 0, asked := [])
    tools = tmp_path / "a" / "jcode-tools"
    word, other = voice.begin(tools, runner.SHIM / "haskap_jcode_sound.py", False, voice.SOUND)
    for what in voice.ALL:
        assert voice.ask_voice({"what": what, "word": other}, ctx)["sent"] == (what == "jev"), what
    assert not asked
    for what in voice.ALL:
        assert voice.ask_voice({"what": what, "word": word}, ctx)["sent"] == (
            what not in ("microphone", "windows", "talk")), what
    voice.close(tools)


# Of the desktop it is told which windows are open, and can ask for nothing done.
def test_it_reads_the_open_windows_and_moves_none(tmp_path, monkeypatch):
    got: list[bytes] = []
    niri = socket.socket(socket.AF_UNIX)
    niri.bind(str(tmp_path / "niri"))
    niri.listen()

    def serve():
        while True:
            try:
                c, _ = niri.accept()
            except OSError:
                return
            got.append(c.makefile("rb").readline())
            c.sendall(b'{"Ok":{"Windows":[]}}\n')

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv("NIRI_SOCKET", str(tmp_path / "niri"))
    word, ctx = _ctx(tmp_path / "r", 0, [])
    tools = tmp_path / "r" / "jcode-tools"

    def ask(line: bytes) -> bytes:
        ticket = voice.ask_voice({"what": "windows", "word": word}, ctx)["text"]
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(str(tools / voice.SOCKET))
            s.sendall(ticket.encode() + b"\n" + line + b"\n")
            return s.recv(100)

    assert ask(b'"Windows"') == b'{"Ok":{"Windows":[]}}\n'
    assert ask(b'{"Action":{"Quit":{"skip_confirmation":true}}}') == b""
    # A ticket is one connection's, and none without one.
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(tools / voice.SOCKET))
        s.sendall(b"nothing\n")
        assert s.recv(10) == b""
    voice.close(tools)
    niri.close()
    assert got == [b'"Windows"\n'] and not (tools / voice.SOCKET).exists()


# Its services are asked with the person's key, which goes out only encrypted or to this computer itself,
# and never on to where an answer points.
def test_a_key_goes_only_where_the_person_said(tmp_path, connected, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    got = []

    class Service(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, self.headers["Authorization"],
                        self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(302 if self.path == "/moved" else 200)
            self.send_header("Location", "/speech")
            self.send_header("Content-Type", "audio/wav")
            self.end_headers()
            self.wfile.write(b"RIFF")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{srv.server_address[1]}"
    _, ctx = _ctx(tmp_path / "r", 0, [])
    saved = {"JCODE_SPEECH_URL": at + "/speech", "JCODE_SPEECH_KEY": "k1"}
    monkeypatch.setattr(voice, "_saved", lambda entry: saved)
    out = voice._post(ctx, "speech", "{}")
    assert (out["status"], base64.b64decode(out["body"])) == (200, b"RIFF")
    saved["JCODE_SPEECH_URL"] = at + "/moved"
    assert voice._post(ctx, "speech", "{}")["status"] == 302
    assert [g[:2] for g in got] == [("/speech", "Bearer k1"), ("/moved", "Bearer k1")]
    saved["JCODE_SPEECH_URL"] = "http://speech.example/v1"
    with pytest.raises(ValueError, match="https"):
        voice._post(ctx, "speech", "{}")
    srv.shutdown()


# Without a speech service it speaks with this computer's espeak-ng.
def test_it_speaks_with_this_computers_own_voice(tmp_path, monkeypatch):
    espeak = tmp_path / "espeak-ng"
    espeak.write_text(f"""#!{sys.executable}
import sys
open({str(tmp_path / 'said')!r}, 'w').write(repr(sys.argv[1:]))
sys.stdout.buffer.write({wav()!r})
""", "utf-8")
    espeak.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    assert voice.say("--version; hello") == wav()
    # (What it says is never an option of the program's.)
    assert (tmp_path / "said").read_text() == repr(["--stdout", " --version; hello"])


# A person who says no is not recorded: jcode hears silence.
@live
def test_a_no_to_the_microphone_records_nothing(tmp_path, monkeypatch, sound, connected):
    connected("jcode-nari")
    nari = Nari(tmp_path / "nari")
    nari.stand(monkeypatch)
    ScriptedModel.scripts = {}
    asked: list = []
    with screen(tmp_path, monkeypatch, "", lambda q: 1, asked) as page:
        drawn = words(terminal_session(page, terminal.PORT, 12.0, (
            (5.0, b"\x00"), (9.0, b"/quit"), (9.5, b"\r"))))
        page.run.join(20)
    nari.close()
    assert len(asked) == 1 and not (tmp_path / "recorded").exists()
    assert not ScriptedModel.seen, drawn[-3000:]


# Which of its memories a run is given is chosen by the person's TypeSafe account, in any run.
@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_it_recalls_its_memories_on_the_persons_account(tmp_path, monkeypatch, connected):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    connected("jcode-typesafe")
    posts: list = []

    def post(ctx, what, body):
        doc = json.loads(body)
        posts.append(doc)
        return {"status": 200, "type": "application/json", "body": base64.b64encode(json.dumps({
            "answers": {k: {"type": "noul", "noul": 0.99} for k in doc["questions"]}}).encode()).decode()}

    monkeypatch.setattr(voice, "_post", post)
    ScriptedModel.scripts = {
        "Keep this": [("memory", {"action": "remember", "content": "The colour is teal.",
                                  "scope": "global", "category": "fact"}), ("text", "Kept.")],
        "What colour": [("memory", {"action": "recall", "query": "the colour"}),
                        ("text", "Teal.")]}
    assert jcode_world.run(tmp_path, "Keep this", choose=lambda q: 0).status == "completed"
    assert jcode_world.run(tmp_path, "What colour is it?", choose=lambda q: 0).status == "completed"
    assert posts and "teal" in json.dumps(posts).lower(), posts
    assert "The colour is teal." in json.dumps(ScriptedModel.seen[-1]["body"]["messages"])


# A recorder that hears nothing writes nothing: it must not go on, its microphone open, when Haskap is killed.
@pytest.mark.skipif(sys.platform != "linux", reason="Linux's way to end a program with its parent")
def test_a_silent_recorder_ends_when_haskap_is_killed():
    code = ("import time\nfrom adapters.jcode_adapter import voice\n"
            "with voice._started(['sleep', '60']) as p:\n    time.sleep(1)\n    print(p.pid, flush=True)\n    time.sleep(60)\n")
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as haskap:
        pid = int(haskap.stdout.readline())
        assert Path(f"/proc/{pid}/cmdline").read_bytes() == b"sleep\x0060\x00"
        haskap.kill()
        haskap.wait(10)
    for _ in range(50):
        state = Path(f"/proc/{pid}/stat")
        if not state.exists() or state.read_text().rpartition(")")[2].split()[0] == "Z":
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    raise AssertionError("the recorder went on")
