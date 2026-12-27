# tests/entries/test_jcode_voice.py
# Purpose: Tests jcode's voice (adapters/jcode_adapter/voice.py): the pinned jcode, on its own screen in
#   its jail, hears the person through this computer's microphone and speaks through its speakers,
#   each a stand-in program here, on their yes alone; its services (Nari Labs, a speech service,
#   TypeSafe) are stand-ins, and their keys are never in the jail.
# Used by: pytest.

from __future__ import annotations

import base64
import io
import json
import os
import socket
import sys
import threading
import time
import types
import wave

import pytest

from adapters._shared import terminal
from adapters.jcode_adapter import runner, voice
from harness.entries import accounts, homes, install, registry
from tests.entries.test_jcode_screen import live, screen, words
from tests.entries.test_mini_swe_agent_adapter import terminal_session
from tests.support import grant_probe, jcode_world
from tests.support.jcode_world import ScriptedModel
from tests.support.nari_standin import Nari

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


# Only the one address is changed in the copy, and a program without it is left alone.
def test_its_copy_differs_in_naris_address_alone(tmp_path):
    p = tmp_path / "jcode"
    p.write_bytes(b"a" + voice.WSS + b"b" + voice.WSS)
    copy = voice.program(p, tmp_path / "kept", 7683)
    got = copy.read_bytes()
    assert len(got) == len(p.read_bytes()) and got.startswith(b"aws://127.0.0.1:7683/v1/realtime?")
    assert b"narilabs" not in got and copy.stat().st_mode & 0o111
    assert voice.program(p, tmp_path / "kept", 7683) == copy
    p.write_bytes(b"something else")
    assert voice.program(p, tmp_path / "kept", 7683) is None
    e = registry.get("jcode")
    if where := install.installed(e):
        assert install.program(e, where).read_bytes().count(voice.WSS) == 3


def test_what_it_plays_is_written_anew_from_its_sound():
    got = voice.clean_wav(wav() + b"LIST\x04\0\0\0junk")
    assert b"junk" not in got and got == wav()
    for bad in (b"", b"RIFF\x04\0\0\0WAVE", b"MZ" * 40):
        with pytest.raises(ValueError):
            voice.clean_wav(bad)


@live
def test_the_person_talks_to_it_and_it_answers_aloud(tmp_path, monkeypatch, sound, connected):
    connected("jcode-nari", "jcode-speech")
    nari = Nari(["Hear the tests"])
    monkeypatch.setattr(voice, "_nari", nari.connect)
    posts = []

    def post(ctx, what, body):
        posts.append((what, json.loads(body)))
        return {"status": 200, "type": "audio/wav", "body": base64.b64encode(wav()).decode()}

    monkeypatch.setattr(voice, "_post", post)
    probe = grant_probe.command()
    ScriptedModel.scripts = {"Hear the tests": [
        ("bash", {"command": f"{probe} > probe.txt; env > env.txt; pw-record > stolen 2> why.txt;"
                             " curl -s -o /dev/null -w '%{http_code}' -d '{}' "
                             "http://127.0.0.1:7683/speech > door.txt"}),
        ("speak", {"text": "They pass."}), ("text", "TALKED")]}
    asked: list = []
    with screen(tmp_path, monkeypatch, "jarvis: on\n", asked=asked) as page:
        drawn = words(terminal_session(page, terminal.PORT, 26.0, (
            (6.0, b"/voice"), (6.5, b"\r"), (10.0, b"\x00"),
            (22.0, b"/quit"), (22.5, b"\r"))))
        assert page.ports == [terminal.PORT]
        page.run.join(20)
    nari.close()
    assert "TALKED" in drawn, drawn[-4000:]
    said = json.dumps(ScriptedModel.seen[0]["body"]["messages"])
    assert "Hear the tests" in said
    assert ["microphone" in q["question"] for q in asked] == [True, False]
    assert "speakers" in asked[1]["question"]
    # What it heard is the microphone's, after silence while the person was asked.
    assert bytes(nari.heard[0]).strip(b"\0") and nari.keys == ["Bearer nari-real-key-1"]
    assert (tmp_path / "recorded").read_text() == "x"
    assert posts == [("speech", {"model": "m1", "voice": "v1", "input": "They pass.",
                                 "response_format": "wav"})]
    (played,) = tmp_path.glob("played-*")
    assert played.read_bytes() == wav()
    # A command of its model's has neither the run's word nor its services nor a key.
    ws = tmp_path / "ws"
    assert grant_probe.found((ws / "probe.txt").read_text("utf-8")) == "none"
    env = (ws / "env.txt").read_text("utf-8")
    assert "HASKAP_JCODE_VOICE=" not in env and "NARI_API_KEY=" not in env
    assert not (ws / "stolen").read_bytes() and "only jcode itself" in (ws / "why.txt").read_text()
    assert (ws / "door.txt").read_text() == "401"
    for f in (tmp_path / "scratch").rglob("*"):
        if f.is_file() and not f.is_symlink():
            assert not any(k.encode() in f.read_bytes() for k in (
                "nari-real-key-1", "speech-real-key-1")), f


# With "jarvis: always" it listens without a key pressed: what is said goes to Nari, TypeSafe says it
# was meant for jcode, and jcode goes on with it; not while the computer is locked.
@live
def test_it_listens_all_the_time_but_not_to_a_locked_computer(tmp_path, monkeypatch, sound, connected):
    connected("jcode-nari", "jcode-typesafe")
    # (It says something for a second and a half, then nothing.)
    (tmp_path / "record.py").write_text(f"""#!{sys.executable}
import os, time
open({str(tmp_path / 'pids')!r}, 'a').write(f'{{os.getpid()}}\\n')
for n in range(6000):
    loud = 15 < n < 30
    os.write(1, ((b'\\x00\\x30' * 8 + b'\\x00\\xd0' * 8) if loud else bytes(32)) * 100)
    time.sleep(0.1)
""", "utf-8")
    nari, here, posts = Nari(["Jarvis, run the tests"] * 9), [True], []
    monkeypatch.setattr(voice, "_nari", nari.connect)
    monkeypatch.setattr(voice, "at_the_computer", lambda: here[0])

    def post(ctx, what, body):
        doc = json.loads(body)
        posts.append((what, doc))
        return {"status": 200, "type": "application/json", "body": base64.b64encode(json.dumps({
            "answers": {k: {"type": "noul", "noul": 0.99} for k in doc["questions"]},
            "usage": {"input_tokens": 1, "output_tokens": 1}}).encode()).decode()}

    monkeypatch.setattr(voice, "_post", post)
    running: list = []

    # Returns: Whether the recorder that was started last still runs.
    def records() -> bool:
        pid = (tmp_path / "pids").read_text().split()[-1]
        return os.path.exists(f"/proc/{pid}")

    def lock():
        time.sleep(17)
        running.append(records())
        here[0] = False
        time.sleep(5)
        running.append(records())

    threading.Thread(target=lock, daemon=True).start()
    ScriptedModel.scripts = {"run the tests": [("text", "HEARDYOU")]}
    asked: list = []
    with screen(tmp_path, monkeypatch, "jarvis: always\n", asked=asked) as page:
        drawn = words(terminal_session(page, terminal.PORT, 30.0, (
            (27.0, b"/quit"), (27.5, b"\r"))))
        page.run.join(20)
    nari.close()
    assert "HEARDYOU" in drawn, drawn[-4000:]
    assert "all the time" in asked[0]["question"] and "TypeSafe" in asked[0]["question"]
    assert [p for p in posts if p[0] == "jev" and p[1]["model"] == "jev-latest"], posts
    assert running == [True, False]


# What a sender is given, for a run of its own in ``folder`` whose voice proves itself with "w".
def _ctx(folder, answer, asked):
    tools = folder / "jcode-tools"
    tools.mkdir(parents=True)
    (tools / "bin").mkdir()
    word = voice.begin(tools, runner.SHIM / "haskap_jcode_sound.py", False)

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
    nari = Nari(["never"])
    monkeypatch.setattr(voice, "_nari", nari.connect)
    ScriptedModel.scripts = {"never": [("text", "no")]}
    asked: list = []
    with screen(tmp_path, monkeypatch, "", lambda q: 1, asked) as page:
        drawn = words(terminal_session(page, terminal.PORT, 12.0, (
            (5.0, b"\x00"), (9.0, b"/quit"), (9.5, b"\r"))))
        page.run.join(20)
    nari.close()
    assert len(asked) == 1 and not (tmp_path / "recorded").exists()
    assert "never" not in drawn and not ScriptedModel.seen, drawn[-3000:]
    assert not any(bytes(h).strip(b"\0") for h in nari.heard)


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
