# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_web.py
# Purpose: Ralph's web dashboard ("Mission Control", its frontend/ralph-web, built unchanged at
#   install) in the run's live preview. `ralph web` starts it with npm and its RPC server with
#   cargo, from Ralph's source; its published build has the same control plane as an MCP server
#   (`ralph mcp serve`: every RPC method as a tool of the same name, and the event stream), so
#   this serves the dashboard's files and answers its two addresses from that:
#   POST /rpc/v1 (one method) and the web socket /rpc/v1/stream (a subscription's events). What
#   the hats of a running loop publish is added to the stream as Ralph's own HTTP server adds
#   it (crates/ralph-api/src/event_watcher.rs), which its MCP server does not.
#   It listens on the jail's own loopback only; a page of another site is refused (Origin).
# Used by: adapters/ralph_orchestrator_adapter/shim/haskap_ralph_build.py;
#   tests/entries/test_ralph_web.py. Standard library only.

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import mimetypes
import re
import struct
import subprocess
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"      # RFC 6455
KEEPALIVE_S = 15
STATUS = {"NOT_FOUND": 404, "TASK_NOT_FOUND": 404, "LOOP_NOT_FOUND": 404, "INVALID_PARAMS": 400,
          "INVALID_REQUEST": 400, "CONFLICT": 409, "METHOD_NOT_FOUND": 404,
          "SERVICE_UNAVAILABLE": 503}
WATCHED = "loop.orchestration"


# Returns: The time now as Ralph writes it.
def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# Ralph's control plane, as the MCP server ``command`` (its arguments) started in ``folder``.
class Control:

    def __init__(self, command: list[str], folder: Path, log) -> None:
        self.proc = subprocess.Popen(command, cwd=folder, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=log)
        self._n, self._lock = 0, threading.Lock()
        self._waiting: dict[int, list] = {}
        threading.Thread(target=self._read, daemon=True).start()
        self._ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "haskap", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, doc: dict) -> None:
        with self._lock:
            self.proc.stdin.write(json.dumps(doc).encode() + b"\n")
            self.proc.stdin.flush()

    # Gives each answer to the call that waits for it, until the server ends.
    def _read(self) -> None:
        for line in self.proc.stdout:
            with contextlib.suppress(ValueError):
                doc = json.loads(line)
                slot = self._waiting.pop(doc.get("id"), None)
                if slot is not None:
                    slot[1] = doc
                    slot[0].set()
        for slot in list(self._waiting.values()):
            slot[0].set()

    def _ask(self, method: str, params: dict) -> dict:
        slot = [threading.Event(), {}]
        with self._lock:
            self._n += 1
            n = self._n
        self._waiting[n] = slot
        try:
            self._send({"jsonrpc": "2.0", "id": n, "method": method, "params": params})
        except OSError:
            return {}
        if self.proc.poll() is not None:
            slot[0].set()
        slot[0].wait()
        return slot[1]

    # Returns: (what RPC method ``method`` answers to ``params``, its error or None).
    def call(self, method: str, params: dict) -> tuple[dict, dict | None]:
        doc = self._ask("tools/call", {"name": method.replace(".", "_"), "arguments": params})
        if doc.get("error"):
            return {}, {"code": "METHOD_NOT_FOUND", "message": str(doc["error"].get("message")),
                        "retryable": False}
        got = doc.get("result")
        if not isinstance(got, dict):
            return {}, {"code": "SERVICE_UNAVAILABLE", "message": "Ralph's control plane ended",
                        "retryable": True}
        data = got.get("structuredContent")
        if data is None:
            with contextlib.suppress(ValueError, LookupError, TypeError):
                data = json.loads(got["content"][0]["text"])
        data = data if isinstance(data, dict) else {}
        return ({}, data) if got.get("isError") else (data, None)


# What the running loop's hats publish, from the events file its marker names, for every stream
# that asked for it.
class Watcher:

    def __init__(self, folder: Path) -> None:
        self.folder, self._to, self._n = folder, {}, 0
        self._lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    # Has ``send`` (given an event) told from now on. Returns: a call that ends it.
    def add(self, send):
        key = object()
        with self._lock:
            self._to[key] = send
        return lambda: self._to.pop(key, None)

    def _run(self) -> None:
        current, at = None, 0
        while True:
            time.sleep(0.5)
            try:
                name = (self.folder / ".ralph" / "current-events").read_text(encoding="utf-8")
                path = self.folder / name.strip()
                if path != current:
                    current, at = path, 0
                with open(path, "rb") as f:
                    f.seek(0, 2)
                    at = 0 if f.tell() < at else at
                    f.seek(at)
                    new = f.read()
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            whole = new[:new.rfind(b"\n") + 1]
            at += len(whole)
            for line in whole.splitlines():
                with contextlib.suppress(ValueError):
                    self._tell(json.loads(line))

    def _tell(self, record) -> None:
        if not isinstance(record, dict) or not record.get("topic"):
            return
        self._n += 1
        event = {"apiVersion": "v1", "stream": "events.v1", "topic": WATCHED,
                 "cursor": f"{int(time.time() * 1000)}-{self._n}", "sequence": self._n, "ts": now(),
                 "resource": {"type": "loop", "id": str(record.get("hat") or "")},
                 "replay": {"mode": "live"},
                 "payload": {k: record.get(k) for k in ("iteration", "hat", "topic", "triggered",
                                                        "ts")}}
        with self._lock:
            sends = list(self._to.values())
        for send in sends:
            with contextlib.suppress(OSError):
                send(event)


# Returns: ``text`` as one text frame of a web socket (a server's: not masked).
def frame(text: str, op: int = 1) -> bytes:
    data = text.encode()
    n = len(data)
    head = bytes([0x80 | op]) + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n)
                                 if n < 1 << 16 else b"\x7f" + struct.pack(">Q", n))
    return head + data


# Returns: The request handler that serves the dashboard's files in ``dist`` and its two
#   addresses from ``control`` and ``watcher``.
def handler(dist: Path, control: Control, watcher: Watcher):
    topics: dict[str, list] = {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a) -> None:
            pass

        def _answer(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, doc: dict) -> None:
            self._answer(code, json.dumps(doc).encode(), "application/json")

        # Returns: Whether the page that asks is this one (a page of another site is not).
        def _own(self) -> bool:
            origin = self.headers.get("Origin")
            return not origin or urlsplit(origin).netloc == self.headers.get("Host")

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/rpc/v1/stream":
                self._stream()
            elif path == "/health":
                self._json(200, {"status": "ok", "timestamp": now()})
            elif path == "/rpc/v1/capabilities":
                got, error = control.call("system.capabilities", {})
                self._json(503 if error else 200, error or got)
            else:
                self._file(path)

        do_HEAD = do_GET

        # A file of the dashboard, or its page for an address of its own (/builder).
        def _file(self, path: str) -> None:
            at = (dist / unquote(path).lstrip("/")).resolve()
            if not at.is_relative_to(dist.resolve()) or not at.is_file():
                if re.search(r"\.\w+$", path):
                    self._answer(404, b"not found", "text/plain")
                    return
                at = dist / "index.html"
            self._answer(200, at.read_bytes(),
                         mimetypes.guess_type(at.name)[0] or "application/octet-stream")

        def do_POST(self) -> None:
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if urlsplit(self.path).path != "/rpc/v1" or not self._own():
                self._json(404, {"error": {"code": "NOT_FOUND", "message": "not found",
                                           "retryable": False}})
                return
            try:
                asked = json.loads(data)
                method, params = str(asked["method"]), asked.get("params") or {}
            except (ValueError, LookupError, TypeError):
                self._json(400, {"apiVersion": "v1", "id": "unknown", "error": {
                    "code": "INVALID_REQUEST", "message": "not a request", "retryable": False}})
                return
            got, error = control.call(method, params)
            doc = {"apiVersion": "v1", "id": asked.get("id"), "method": method,
                   "meta": {"servedBy": "ralph-mcp", "servedAt": now()}}
            if error:
                self._json(STATUS.get(str(error.get("code")), 500), {**doc, "error": error})
                return
            if method == "stream.subscribe":
                topics[str(got.get("subscriptionId"))] = list(got.get("acceptedTopics") or [])
            self._json(200, {**doc, "result": got})

        # A subscription's events, each sent once and then acknowledged, until the page closes.
        def _stream(self) -> None:
            key = self.headers.get("Sec-WebSocket-Key") or ""
            sub = (parse_qs(urlsplit(self.path).query).get("subscriptionId") or [""])[0]
            if not key or not self._own() or sub not in topics:
                self._answer(400, b"not a stream of this page", "text/plain")
                return
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(
                hashlib.sha1(key.encode() + GUID, usedforsecurity=False).digest()).decode())
            self.end_headers()
            self.close_connection = True
            lock, closed = threading.Lock(), threading.Event()

            def send(event: dict) -> None:
                with lock:
                    self.connection.sendall(frame(json.dumps(event)))

            # (A page only listens: whatever it sends, or its close, is read to see it leave.)
            def watch() -> None:
                with contextlib.suppress(OSError):
                    while True:
                        got = self.connection.recv(4096)
                        if not got or got[0] & 0x0F == 8:
                            break
                closed.set()

            threading.Thread(target=watch, daemon=True).start()
            stop = watcher.add(send) if WATCHED in topics[sub] else (lambda: None)
            try:
                while not closed.is_set():
                    got, error = control.call("stream.next", {
                        "subscriptionId": sub, "waitMs": KEEPALIVE_S * 1000})
                    if error:
                        break
                    events = got.get("events") or []
                    for event in events:
                        send(event)
                    if events:
                        control.call("stream.ack", {"subscriptionId": sub,
                                                    "cursor": events[-1]["cursor"]})
                    else:
                        with lock:
                            self.connection.sendall(frame("", 9))
            except OSError:
                pass
            finally:
                stop()

    return Handler


# Serves the dashboard on the jail's loopback until the control plane ends.
# ``command``: how Ralph's MCP server is started; ``ready`` is called once the page answers.
def serve(dist: Path, port: int, command: list[str], folder: Path, log, ready=None) -> int:
    control = Control(command, folder, log)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler(dist, control, Watcher(folder)))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if ready is not None:
        ready()
    try:
        return control.proc.wait()
    finally:
        server.shutdown()
