# harness/entries/rehost_tools.py
# Purpose: The MCP server through which a re-hosted entry's own tools are offered to the plan
#   session answering it (harness.entries.rehost): the entry's tools, by their own names,
#   descriptions and schemas. A call the plan's model makes is handed to the conversation
#   (``events``) and waits there; the conversation gives it to the entry's client as its
#   protocol's tool call, and when the entry's next request carries the result, ``deliver``
#   answers the waiting call and the plan's turn goes on. The tools run only in the entry's
#   own jail, by the entry; nothing here runs anything.
# Used by: harness.entries.rehost (Conversation).
#
# The framing is MCP's stdio framing, one JSON-RPC message per line, on a Unix socket the
# plan runtime reaches through Haskap's MCP bridge (harness.subscription.mcp_bridge).

from __future__ import annotations

import contextlib
import json
import os
import queue
import secrets
import socket
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import sock_compat, socket_path

PROTOCOL = "2025-06-18"
MAX_LINE = 64 * 1024 * 1024
# How long a call waits for the entry's result before it is answered as not carried out.
CALL_SECONDS = 3600.0


@dataclass
class Pending:
    id: str
    name: str
    arguments: dict
    done: threading.Event = field(default_factory=threading.Event)
    result: str = ""
    error: bool = False


class Tools:

    # Binds a socket (0600, in a new 0700 folder under ``parent``) and serves ``tools``
    # (harness.entries.rehost.Tool) until ``close``. Each call is put on ``events`` as
    # ("call", Pending).
    def __init__(self, tools, events: queue.Queue, parent: str = socket_path.SHORT_DIR):
        self.tools = {t.name: t for t in tools}
        self.events = events
        # Bound in a private 0700 folder and made 0600 there, then moved to ``parent`` under
        # the name the Mac's native plan runtimes accept for a session's tool server
        # (haskap-tools-*.sock: harness.subscription.native_claude, native_codex).
        self._dir = Path(tempfile.mkdtemp(prefix="hxr-", dir=parent))
        os.chmod(self._dir, 0o700)
        self.path = Path(parent) / f"haskap-tools-{secrets.token_hex(8)}.sock"
        if sys.platform == "win32":
            # Bound where it is named (Winsock's AF_UNIX, harness.runtime.winsock_unix): its
            # folder is the person's own, which Windows keeps to them.
            from harness.runtime import winsock_unix

            self.sock = winsock_unix.unix_listen(str(self.path), 4)
        else:
            staged = self._dir / "tools.sock"
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.bind(str(staged))
            os.chmod(staged, 0o600)
            os.rename(staged, self.path)
            sock_compat.no_files(self.sock)
            self.sock.listen(4)
        self.pending: dict[str, Pending] = {}
        self._lock = threading.Lock()
        self._closed = False
        threading.Thread(target=self._serve, daemon=True).start()

    # Returns: The tools as MCP lists them. A freeform tool takes its raw text as ``input``.
    def listing(self) -> list[dict]:
        out = []
        for t in self.tools.values():
            if t.freeform:
                schema = {"type": "object", "required": ["input"], "properties": {"input": {
                    "type": "string", "description": "The raw input text"
                    + (f", matching this grammar:\n{t.grammar}" if t.grammar else "")}}}
            else:
                schema = t.schema if isinstance(t.schema, dict) and t.schema else {
                    "type": "object"}
            out.append({"name": t.name, "description": t.description, "inputSchema": schema})
        return out

    def _serve(self) -> None:
        while not self._closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        f = conn.makefile("rwb")
        lock = threading.Lock()

        def send(msg: dict) -> None:
            with lock, contextlib.suppress(OSError):
                f.write(json.dumps(msg).encode() + b"\n")
                f.flush()

        with conn:
            while True:
                try:
                    line = f.readline(MAX_LINE)
                except OSError:
                    return
                if not line:
                    return
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict) or "id" not in msg or "method" not in msg:
                    continue
                if msg["method"] == "tools/call":
                    # (Its turn is taken here, as calls arrive: the threads start in any order.)
                    turn = self.turn_of(str((msg.get("params") or {}).get("name") or ""))
                    threading.Thread(target=self._in_turn, args=(turn, send, msg),
                                     daemon=True).start()
                else:
                    send(self._handle(msg))

    # Returns: What holds a call of tool ``name`` until its turn (a context manager), taken as the call
    #   arrives; none here: an entry's calls wait side by side for its own client.
    def turn_of(self, name: str):
        return contextlib.nullcontext()

    def _in_turn(self, turn, send, msg: dict) -> None:
        with turn:
            answer = self._handle(msg)
        send(answer)

    def _handle(self, msg: dict) -> dict:
        method, params, rid = msg["method"], msg.get("params") or {}, msg["id"]
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "haskap", "title": "The entry's tools",
                                     "version": "1"}}
        elif method == "tools/list":
            result = {"tools": self.listing()}
        elif method == "ping":
            result = {}
        elif method == "tools/call":
            result = self.call(str(params.get("name") or ""), params.get("arguments") or {})
        else:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": "not supported"}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    # Hands one call to the conversation and waits for the entry's result.
    # Returns: The MCP result: the entry's result text, or an error when the tool is not
    #   the entry's, the conversation ended, or no result came in time.
    def call(self, name: str, arguments) -> dict:
        if name not in self.tools:
            return _result(f"There is no tool named {name!r}.", True)
        p = Pending(id=secrets.token_hex(12), name=name,
                    arguments=arguments if isinstance(arguments, dict) else {})
        with self._lock:
            if self._closed:
                return _result("The run ended; the call was not carried out.", True)
            self.pending[p.id] = p
        self.events.put(("call", p))
        if not p.done.wait(CALL_SECONDS):
            p.result, p.error = "No result came back in time; the call was not carried out.", True
        with self._lock:
            self.pending.pop(p.id, None)
        return _result(p.result, p.error)

    # Answers the waiting call ``pid`` with the entry's ``text``.
    # Returns: Whether such a call was waiting.
    def deliver(self, pid: str, text: str, error: bool = False) -> bool:
        with self._lock:
            p = self.pending.get(pid)
        if p is None or p.done.is_set():
            return False
        p.result, p.error = text, error
        p.done.set()
        return True

    # Answers every waiting call as not carried out and stops serving.
    def close(self) -> None:
        with self._lock:
            self._closed = True
            waiting = list(self.pending.values())
        for p in waiting:
            p.result, p.error = "The run ended; the call was not carried out.", True
            p.done.set()
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self.sock.close()
        with contextlib.suppress(OSError):
            self.path.unlink()
            self._dir.rmdir()


def _result(text: str, error: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": bool(error)}
