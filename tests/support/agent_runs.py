# tests/support/agent_runs.py
# Purpose: Runs a coding agent's entry in its real jail against a scripted stand-in of its model,
#   for tests of the agents' own runs (kept sessions, task options, their terminals):
#   * Stand: a model that does the steps it is given, one an answer: a text, or (tool, input).
#     It speaks the Messages API, Chat Completions and Gemini's API, streamed or whole, and keeps
#     what it was sent (``seen``). A request with no tools (a title, a summary) gets a short text; one for a
#     picture (``pictures``) gets PNG;
#   * Checker: Haskap's safety check, refusing what holds the word "blocked", what it was asked
#     kept (``asked``);
#   * run: one run to its end; terminal: a run with a terminal of its own, whose page a test
#     reads and types in (Screen).
# Used by: tests/entries/test_<agent>_own_runs.py.

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness.entries import broker, terminal_words
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support import preview_run

# A picture of one point.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9"
                       "awAAAABJRU5ErkJggg==")
ANTHROPIC = ("anthropic", "anthropic/claude-sonnet-5-5")
OPENAI = ("openai", "openai/gpt-4.1-mini")
GEMINI = ("gemini", "gemini/gemini-2.5-pro")
# The person's project every run here works on (harness.entries.project_names), but one told another:
# each run has a working copy of its own, as a real one has.
PROJECT = preview_run.PROJECT


class Checker:

    def __init__(self, word: str = "blocked") -> None:
        self.word, self.asked = word, []

    async def check(self, action, **kw):
        self.asked.append(action.command)
        ok = self.word not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "the test says no")


# Returns: How many tool results request ``body`` holds, in either API.
def _results(body: dict) -> int:
    n = sum(1 for m in body.get("contents") or [] for p in m.get("parts") or []
            if "functionResponse" in p)
    for m in body.get("messages") or []:
        n += m.get("role") == "tool"
        c = m.get("content")
        n += sum(1 for b in c if isinstance(b, dict) and b.get("type") == "tool_result") \
            if isinstance(c, list) else 0
    return n


class Stand:

    # ``steps``: what it does, by the number of tool results the conversation holds (a list), or a
    # function of the request that returns the step (None: done). ``done``: what it says last.
    def __init__(self, steps=(), done: str = "Done.") -> None:
        self.steps, self.done, self.seen = steps, done, []
        self.pictures: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._send(b'{"object": "list", "data": []}', "application/json")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw or b"{}")
                if self.path.endswith("/images/generations"):
                    outer.pictures.append(body)
                    self._send(json.dumps({"created": 1, "data": [
                        {"b64_json": base64.b64encode(PNG).decode()}]}).encode(),
                        "application/json")
                    return
                outer.seen.append(body)
                step = outer.step(body)
                if "enerateContent" in self.path:
                    self._send(*_gemini(step, "stream" in self.path))
                    return
                chat = "chat/completions" in self.path
                data, kind = (_chat if chat else _messages)(body, step)
                self._send(data, kind)

            def _send(self, data: bytes, kind: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.handler = Handler

    def step(self, body: dict):
        if not body.get("tools"):
            return "A short title"
        if callable(self.steps):
            return self.steps(body) or self.done
        n = _results(body)
        return self.steps[n] if n < len(self.steps) else self.done

    # Returns: Everything the last request with tools (or the one at ``i`` of them) says, as text.
    def said(self, i: int = -1) -> str:
        return json.dumps([b for b in self.seen if b.get("tools")][i], ensure_ascii=False)


# Returns: (one Messages API answer doing ``step``, its content type).
def _messages(body: dict, step) -> tuple[bytes, str]:
    from tests.support.claude_standin import _message, _sse

    blocks, stop = [{"type": "text", "text": step}], "end_turn"
    if not isinstance(step, str):
        blocks, stop = [{"type": "tool_use", "name": step[0], "input": step[1]}], "tool_use"
    model = str(body.get("model") or "claude")
    if body.get("stream"):
        return _sse(_message(model, blocks, stop)), "text/event-stream"
    for b in blocks:
        if b["type"] == "tool_use":
            b["id"] = "toolu_" + os.urandom(8).hex()
    return json.dumps({"id": "msg_" + os.urandom(8).hex(), "type": "message", "role": "assistant",
                       "model": model, "content": blocks, "stop_reason": stop,
                       "stop_sequence": None,
                       "usage": {"input_tokens": 90, "output_tokens": 9}}).encode(), \
        "application/json"


# Returns: (one Chat Completions answer doing ``step``, its content type).
def _chat(body: dict, step) -> tuple[bytes, str]:
    message: dict = {"role": "assistant", "content": step if isinstance(step, str) else None}
    if not isinstance(step, str):
        message["tool_calls"] = [{"index": 0, "id": "call_" + os.urandom(6).hex(),
                                  "type": "function", "function": {
                                      "name": step[0], "arguments": json.dumps(step[1])}}]
    finish = "stop" if isinstance(step, str) else "tool_calls"
    head = {"id": "chatcmpl-" + os.urandom(6).hex(), "created": 1,
            "model": str(body.get("model") or "m")}
    usage = {"prompt_tokens": 90, "completion_tokens": 9, "total_tokens": 99}
    if not body.get("stream"):
        return json.dumps({**head, "object": "chat.completion", "usage": usage, "choices": [
            {"index": 0, "message": message, "finish_reason": finish}]}).encode(), \
            "application/json"
    head["object"] = "chat.completion.chunk"
    chunks = [{**head, "choices": [{"index": 0, "delta": message, "finish_reason": None}]},
              {**head, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
              {**head, "choices": [], "usage": usage}]
    return b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) \
        + b"data: [DONE]\n\n", "text/event-stream"


# Returns: (one answer of Gemini's API doing ``step``, its content type).
def _gemini(step, streamed: bool) -> tuple[bytes, str]:
    part = {"text": step} if isinstance(step, str) else \
        {"functionCall": {"name": step[0], "args": step[1]}}
    out = json.dumps({"candidates": [{"content": {"role": "model", "parts": [part]},
                                      "finishReason": "STOP", "index": 0}],
                      "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 9,
                                        "totalTokenCount": 99}}).encode()
    return (b"data: " + out + b"\r\n\r\n", "text/event-stream") if streamed else \
        (out, "application/json")


# Returns: The scratch folder of a run in ``tmp``, as long as a real run's: longer than the 107 bytes a
#   Unix socket's name can have.
def scratch_in(tmp: Path) -> Path:
    node = Path(tmp) / "host-runs" / "host-20261224-153946-4c5611" / "host" / "nodes" / "add-mini-swe-agent-2-1"
    while len(str(node / "scratch")) <= 107:
        node = node.with_name(node.name + "-1")
    return node / "scratch"


# Runs ``entry_id``'s ``point`` on ``task`` in the project ``tmp``/ws with model ``stand`` to its
# end.
# ``answers``: what the person answers its questions (words, or a choice's number), in order, each kept in the checker's
# ``questions`` (without it the run cannot ask).
# Returns: (its outcome, what its commands were checked by).
def run(entry_id: str, point: str, tmp: Path, task: str, stand: Stand, via=ANTHROPIC,
        checker: Checker | None = None, inputs: dict | None = None, answers=None, **kw):
    ws = tmp / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    asked = tmp / "task.md"
    asked.write_text(task, encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), stand.handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp]).start()
    checker = checker or Checker()
    stop = threading.Event()
    if answers is not None:
        checker.run_dir = tmp / "record"
        checker.run_dir.mkdir(exist_ok=True)
        threading.Thread(target=_person, daemon=True, args=(checker, list(answers), stop)).start()
    shutil.rmtree(scratch_in(tmp), ignore_errors=True)
    try:
        out = entry_run.run_entry(
            entry_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider=via[0], workspace=ws,
            outputs_dir=tmp / "out", scratch=scratch_in(tmp),
            inputs={"task": asked, **(inputs or {})}, connection=kw.pop("connection", "api_key"), model=via[1],
            checker=checker, broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            **{"project": PROJECT, **kw})
    finally:
        stop.set()
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return out, checker


# Returns: The other models that a run whose events are ``told`` is recorded to have been set to work with.
def other_models(told: list[dict]) -> list[str]:
    (started,) = [e for e in told if e["event"] == "adapter_started"]
    return started["other_models"]


# Answers what the run of ``checker`` asks the person with ``answers``, until ``stop`` is set.
def _person(checker: Checker, answers: list, stop: threading.Event) -> None:
    from harness.entries import ask_person

    checker.questions = []
    while not stop.wait(0.05):
        for q in ask_person.pending(checker.run_dir):
            if q["id"] not in [x["id"] for x in checker.questions] and answers:
                checker.questions.append(q)
                said = answers.pop(0)
                ask_person.answer(checker.run_dir, q["id"],
                                  **({"choice": said} if isinstance(said, int) else {"text": said}))


# Keeps every entry's kept home in ``folder`` (a test's own) by ``monkeypatch``.
def homes_in(folder: Path, monkeypatch) -> None:
    from harness.entries import homes

    def home(entry_id: str) -> Path:
        p = folder / entry_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    monkeypatch.setattr(homes, "home", home)


# Returns: The long options ``program --help`` lists.
def options(*program: str, env: dict | None = None) -> set[str]:
    text = subprocess.run([*program, "--help"], capture_output=True, text=True, timeout=60,
                          check=False, env={"HOME": "/nonexistent", "PATH": "/usr/bin:/bin",
                                            "NO_COLOR": "1", **(env or {})})
    return set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*[a-z0-9](?![\w-])", text.stdout + text.stderr))


# Returns: ``data`` as the letters a terminal shows: its escape sequences and spaces left out (a
#   program often moves the cursor in the place of a space).
def letters(data) -> str:
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    text = re.sub(r"\x1b(?:\[[0-9;:?<>=!]*[ -/]*[@-~]|[\]PX^_].*?(?:\x07|\x1b\\)|[()][0-9A-B]|.)",
                  "", text, flags=re.DOTALL)
    return re.sub(r"[\s\x00-\x1f]+", "", text)


# A run's terminal page, read and typed in as a browser does.
class Screen:

    def __init__(self, served, port: int, columns: int = 120, rows: int = 40) -> None:
        self.run = served.run
        self.drawn = b""
        self._buf = b""
        # (Only the person's own page may: the word of the preview goes with it.)
        self._sock = terminal_words.bridge(served.where, port) \
            or preview_run.bridge_socket(served.where)
        self._sock.settimeout(0.5)
        key = base64.b64encode(os.urandom(16)).decode()
        self._sock.sendall(f"{port}\n".encode() + terminal_words.head_for(served.where, port, (
            f"GET /ws HTTP/1.1\r\nHost: localhost:{port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
            "Sec-WebSocket-Protocol: tty\r\n\r\n").encode()))
        end = time.monotonic() + 20
        while b"\r\n\r\n" not in self._buf and time.monotonic() < end:
            self._read()
        head, _, self._buf = self._buf.partition(b"\r\n\r\n")
        assert b" 101 " in head.split(b"\r\n", 1)[0], head
        self._frame(json.dumps({"AuthToken": "", "columns": columns, "rows": rows}).encode())

    def _frame(self, payload: bytes, opcode: int = 2) -> None:
        mask, n = os.urandom(4), len(payload)
        head = bytes([0x80 | opcode]) + (bytes([0x80 | n]) if n < 126 else
                                         bytes([0x80 | 126]) + struct.pack(">H", n))
        self._sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    # Returns: Whether the page still answers.
    def _read(self) -> bool:
        try:
            got = self._sock.recv(65536)
        except TimeoutError:
            return True
        except OSError:
            return False
        self._buf += got
        return bool(got)

    def _frames(self) -> None:
        while len(self._buf) >= 2:
            n, at = self._buf[1] & 0x7F, 2
            if n == 126:
                if len(self._buf) < 4:
                    return
                n, at = struct.unpack(">H", self._buf[2:4])[0], 4
            elif n == 127:
                if len(self._buf) < 10:
                    return
                n, at = struct.unpack(">Q", self._buf[2:10])[0], 10
            if len(self._buf) < at + n:
                return
            opcode, payload = self._buf[0] & 0x0F, self._buf[at:at + n]
            self._buf = self._buf[at + n:]
            if opcode == 9:
                self._frame(payload, 10)
            elif payload[:1] == b"0":
                self.drawn += payload[1:]
                # (What a terminal answers a program that asks where its cursor is, or what it is.)
                if b"\x1b[6n" in payload:
                    self.type(b"\x1b[1;1R")
                if b"\x1b[c" in payload or b"\x1b[0c" in payload:
                    self.type(b"\x1b[?1;2c")

    # Reads for ``seconds``.
    def rest(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and self._read():
            self._frames()
        self._frames()

    # Waits until the terminal has drawn ``text`` since ``mark`` (its place in ``drawn``; from now
    # on by default).
    # Errors: AssertionError, with what it shows, when it has not in ``seconds``.
    def expect(self, text: str, seconds: float = 30.0, mark: int = 0) -> None:
        want = letters(text)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._frames()
            if want in letters(self.drawn[mark:]):
                return
            if not self._read():
                break
        self._frames()
        assert want in letters(self.drawn[mark:]), \
            f"no {text!r} in the terminal: {letters(self.drawn[mark:])[-1500:]}"

    def type(self, keys: bytes | str) -> None:
        self._frame(b"0" + (keys.encode() if isinstance(keys, str) else keys))

    # Types ``line``, waits until it is drawn, and presses Enter.
    def enter(self, line: str, pause: float = 0.6) -> None:
        self.type(line)
        self.rest(pause)
        self.type(b"\r")

    # Waits until the run is over.
    def ended(self, seconds: float = 30.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end and self.run.is_alive():
            self.rest(0.5)
        return not self.run.is_alive()


# Returns: A folder in ``tmp`` of one file from the person's Library, budget.csv.
def library(tmp: Path) -> Path:
    folder = Path(tmp).resolve() / "library"
    folder.mkdir()
    (folder / "budget.csv").write_text("month,spent\nMay,12\n", encoding="utf-8")
    return folder


# Opens ``entry_id``'s own terminal (its entry point ``point``) on ``task`` and its other
#   ``inputs``.
# Yields: (the terminal's Screen, the served run (its ``outcome`` once the block ends), what its
#   commands were checked by).
@contextmanager
def terminal(entry_id: str, tmp: Path, task: str | None, stand: Stand, via=ANTHROPIC,
             checker: Checker | None = None, point: str = "terminal", inputs: dict | None = None):
    from adapters._shared import terminal as own_terminal

    checker = checker or Checker()
    shutil.rmtree(scratch_in(tmp), ignore_errors=True)
    with preview_run.serving(entry_id, point, tmp, task, own_terminal.PORT,
                             model=stand.handler, checker=checker, via=via, inputs=inputs,
                             scratch=scratch_in(tmp)) as page:
        opened = own_terminal.PORT in page.ports
        if opened:
            yield Screen(page, own_terminal.PORT), page, checker
    assert opened, f"the terminal's page did not open: {page.outcome}"
