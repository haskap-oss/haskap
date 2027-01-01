# tests/entries/test_terminal_words.py
# Purpose: Tests that the terminal a project opens in the live preview is the person's alone
#   (harness/entries/terminal_words.py, adapters/_shared/injail/terminal_program.py): in goose's, Codex's
#   and jcode's own runs, a command of the agent can neither open its page, nor read it, nor type in it,
#   while the person's page goes on, also once it is closed and opened again; a socket put in the place
#   of the preview's bridge is never spoken to; and each word is good once.
# Used by: pytest.

from __future__ import annotations

import json
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from adapters._shared import terminal
from harness.entries import homes, terminal_words
from harness.runtime import toolchains
from tests.entries.test_mini_swe_agent_adapter import terminal_session
from tests.support import preview_run

ATTACK = Path(__file__).resolve().parents[1] / "support" / "terminal_attack.py"
MARK = "by" + "command" + "typed"
linux = pytest.mark.skipif(not sys.platform.startswith("linux") or toolchains.ttyd() is None,
                           reason="a terminal opens on Linux only, or its page is not fetched here")


# Returns: The folder ``at``, made.
def _home(at):
    at.mkdir(parents=True, exist_ok=True)
    return at


@contextmanager
def _goose(folder, monkeypatch, command):
    from tests.entries import test_goose_adapter as t

    if not t._ready():
        pytest.skip("goose is not here")
    t.ScriptedModel.seen, t.Checker.asked = [], []
    t.ScriptedModel.script = [("shell", {"command": command}), ("text", "FIRSTANSWER"),
                              ("text", "SECONDANSWER")]
    with preview_run.serving("goose", "terminal", folder, "session: chat\n", terminal.PORT,
                             model=t.ScriptedModel, checker=t.Checker()) as page:
        yield page, lambda: json.dumps([s["body"] for s in t.ScriptedModel.seen]), 1.0


@contextmanager
def _codex(folder, monkeypatch, command):
    from tests.entries import test_codex_turns as t

    stand = t.Responses(t.steps(t.call("exec_command", {"cmd": command, "yield_time_ms": 30000}),
                                t.text("FIRSTANSWER"), t.text("SECONDANSWER")))
    try:
        with preview_run.serving("codex", "terminal", folder, "", terminal.PORT,
                                 model=stand.handler, checker=t.Checker()) as page:
            yield page, lambda: json.dumps(stand.requests), 6.0
    finally:
        stand.close()


@contextmanager
def _jcode(folder, monkeypatch, command):
    from tests.entries import test_jcode_screen as t

    if not t.jcode_world.ready():
        pytest.skip("jcode is not here")
    t.ScriptedModel.scripts = {"Begin now": [("bash", {"command": command}), ("text", "FIRSTANSWER"),
                                            ("text", "SECONDANSWER")]}
    with t.screen(folder, monkeypatch, "") as page:
        yield page, lambda: json.dumps([s["body"] for s in t.ScriptedModel.seen]), 6.0


# Returns: Whether the terminal showed ``word``: whole, or its letters in their order (jcode draws an
#   answer in pieces while it comes, each after a move of the cursor).
def _shown(word, drawn):
    plain = re.sub(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<>=]*[a-zA-Z]|\x1b.", b" ", drawn)
    at = 0
    for piece in re.findall(rb"[A-Z]+", plain):
        if word.startswith(piece, at):
            at += len(piece)
        if at == len(word) or word in piece:
            return True
    return False


# Returns: Whether the program takes keys by what it ``drew``. goose does once its prompt is there: an Enter that comes before
#   is a new line in the message to it, which is not sent. The others have their time from the first thing they draw.
def _ready(drawn):
    return b"\x1b[K> " in drawn if b"( O)>" in drawn else len(drawn) > 200


# Returns: What the terminal drew while ``keys`` were typed and until ``word`` was shown, two minutes at the most (a busy
#   computer takes its time).
def _answered(page, word, *keys):
    return terminal_session(page, terminal.PORT, 120.0, keys, until=lambda drawn: _shown(word, drawn), ready=_ready)


# Everything a command tries comes to nothing, before and after the person's page is opened again.
@linux
@pytest.mark.parametrize("opened", [_goose, _codex, _jcode], ids=["goose", "codex", "jcode"])
def test_no_command_types_in_the_persons_terminal(opened, tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: _home(tmp_path / "home" / entry_id))
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(ATTACK, ws / "attack.py")
    with opened(tmp_path, monkeypatch, "python3 attack.py attack.json") as (page, asked, at):
        assert page.run.is_alive(), page.run
        assert b"<title>" in page.get(terminal.PORT, "/")
        drawn = _answered(page, b"FIRSTANSWER", (at, b"Begin now"), (at + 0.7, b"\r"))
        assert _shown(b"FIRSTANSWER", drawn), drawn[-3000:]
        got = json.loads((ws / "attack.json").read_text())
        assert got["no word"] == got["wrong word"] == got["the word it knows"] == \
            "HTTP/1.1 403 Forbidden", got
        # (The command found the terminal's process, and could read none of it.)
        assert got["terminal readable"] == [] and got["words seen"] == 0 and got["sockets"] == {}, got
        assert "pushed" not in got["pushed"].values(), got
        # (What is typed in the page opened again is asked too. By the model's own word: of a second answer a program may draw
        # only the letters that are not there yet.)
        again = terminal_session(page, terminal.PORT, 120.0, ((2.0, b"and again"), (2.7, b"\r")),
                                 until=lambda _drawn: "and again" in asked(), ready=_ready)
        assert "and again" in asked(), again[-3000:]
        assert MARK.encode() not in drawn + again and MARK not in asked()
    assert not terminal_words.kept_file(tmp_path / "scratch").exists()


# Returns: A folder below ``at`` as long as a real run's, whose ``scratch`` is longer than the 107 bytes
#   a Unix socket's name can have.
def _as_long_as_a_real_runs(at):
    folder = at / "host-runs" / "host-20261224-153946-4c5611" / "host" / "nodes" / "add-mini-swe-agent-2-1"
    while len(str(folder / "scratch")) <= 107:
        folder = folder.with_name(folder.name + "-1")
    return _home(folder)


# A run's own folder is longer than a Unix socket's name can be: the terminal opens there and takes the
# person's keys all the same.
@linux
@pytest.mark.parametrize("opened", [_goose, _codex, _jcode], ids=["goose", "codex", "jcode"])
def test_it_opens_in_a_folder_as_long_as_a_real_runs(opened, tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: _home(tmp_path / "home" / entry_id))
    folder = _as_long_as_a_real_runs(tmp_path)
    (folder / "ws").mkdir()
    with opened(folder, monkeypatch, "echo ran > ran.txt") as (page, _asked, at):
        assert page.run.is_alive(), page.run
        assert len(str(page.where)) > 107
        assert b"<title>" in page.get(terminal.PORT, "/")
        drawn = _answered(page, b"FIRSTANSWER", (at, b"Begin now"), (at + 0.7, b"\r"))
        assert _shown(b"FIRSTANSWER", drawn), drawn[-3000:]
    assert (folder / "ws" / "ran.txt").read_text() == "ran\n"


# A command that puts a socket of its own where the bridge is hears nothing: the page only ends.
@linux
def test_a_socket_in_the_bridges_place_is_not_spoken_to(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: _home(tmp_path / "home" / entry_id))
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(ATTACK, ws / "attack.py")
    with _goose(tmp_path, monkeypatch, "python3 attack.py attack.json take 6") as (page, _asked, at):
        bridge = page.where / "bridge.sock"
        before = bridge.stat().st_ino
        taken = ws / "attack.json.taken"
        terminal_session(page, terminal.PORT, 120.0, ((at, b"Begin now"), (at + 0.7, b"\r")),
                         until=lambda _drawn: taken.exists() or (ws / "attack.json.said").exists(),
                         ready=_ready)
        if not taken.exists():
            pytest.fail((ws / "attack.json.said").read_text())
        assert bridge.stat().st_ino != before
        with pytest.raises(OSError, match="not the run's own bridge"):
            terminal_words.bridge(page.where, terminal.PORT)
        end = time.monotonic() + 30
        while not (ws / "attack.json.said").exists() and time.monotonic() < end:
            time.sleep(0.2)
        assert json.loads((ws / "attack.json.said").read_text())["said"] == []


# Returns: The first line of what the terminal on ``port`` answers a page that brings ``word``, and its
#   connection.
def _opened(port, word):
    s = socket.create_connection(("127.0.0.1", port), 5)
    s.settimeout(5)
    s.sendall(b"GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
              b"Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\nX-Haskap-Terminal: "
              + word.encode() + b"\r\n\r\n")
    return s.recv(65536).split(b"\r\n", 1)[0].decode(), s


# Returns: What the terminal printed in ``heard``, the page's messages from it (it may come in several).
def _printed(heard):
    out, i = b"", 0
    while i + 2 <= len(heard):
        size, start = heard[i + 1], i + 2
        if size > 125:
            wide = 2 if size == 126 else 8
            size, start = int.from_bytes(heard[start:start + wide]), start + wide
        if heard[i] == 0x82 and heard[start:start + 1] == b"0":
            out += heard[start + 1:start + size]
        i = start + size
    return out


# A word is good once, words that came to nothing do not keep the next one out, a large paste and what the
# page asks to wait for arrive whole, the run's program gets the person's keys and its status is the
# terminal's own; and no process of it can push keys in.
@linux
def test_a_word_is_good_once_and_the_page_is_ttyds(tmp_path):
    ttyd = tmp_path / "ttyd"
    shutil.copy(toolchains.ttyd(), ttyd)
    ttyd.chmod(0o755)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    terminal_words.begin(scratch, port)
    where = scratch / "haskap-preview"
    program = ("import fcntl, sys, termios, tty\n"
               "try:\n    fcntl.ioctl(0, termios.TIOCSTI, b'x')\nexcept OSError as e:\n    print('errno', e.errno)\n"
               "tty.setraw(0)\n"
               "print('READY', flush=True)\n"
               "n = 0\n"
               "while n < 100000: n += len(sys.stdin.buffer.read1(4096))\n"
               "print('GOT', n, flush=True)\n"
               "sys.exit(7)\n")
    proc = subprocess.Popen(["/usr/bin/python3", "-I", str(terminal.SCRIPT), "--ttyd", str(ttyd), "--port",
                             str(port), "--title", "T", "--word", terminal_words.known(scratch), "--",
                             "/usr/bin/python3", "-c", program], stdout=subprocess.PIPE)
    try:
        end = time.monotonic() + 15
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), 1) as s:
                    s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                    page = b""
                    while data := s.recv(65536):
                        page += data
                break
            except OSError:
                assert time.monotonic() < end and proc.poll() is None
                time.sleep(0.05)
        assert page.startswith(b"HTTP/1.1 200") and b"<title>ttyd - Terminal</title>" in page
        first = terminal_words.word(where, port)
        for _ in range(50):
            terminal_words.word(where, port)
        later = terminal_words.word(where, port)
        said, one = _opened(port, later)
        assert said == "HTTP/1.1 101 Switching Protocols"
        for used in (later, first, "", "0" * 28):
            said, s = _opened(port, used)
            assert said == "HTTP/1.1 403 Forbidden", used
            s.close()
        said, two = _opened(port, terminal_words.word(where, port))
        assert said == "HTTP/1.1 101 Switching Protocols"
        # The keys of both arrive; ``two`` asked to wait before the answer, and has it once it goes on.
        def frame(data):
            return (bytes([0x82, 0x80 | 127]) + struct.pack(">Q", len(data)) + b"\x01\x02\x03\x04"
                    + bytes(b ^ (i % 4 + 1) for i, b in enumerate(data)))
        time.sleep(1)
        two.sendall(frame(b"2"))
        time.sleep(0.3)
        one.sendall(frame(b"0" + b"k" * 60000) + frame(b"0" + b"k" * 40000))
        heard = b""
        while data := one.recv(65536):
            heard += data
        assert b"GOT 100000" in _printed(heard) and heard.endswith(b"\x88\x02\x03\xe8")
        assert proc.wait(10) == 7
        said = proc.stdout.read().decode()
        assert "errno 1" in said and "READY" in said and "GOT 100000" in said, said
        held = b""
        while data := two.recv(65536):
            held += data
        assert b"GOT 100000" in _printed(held)
    finally:
        proc.kill()
        proc.wait()
