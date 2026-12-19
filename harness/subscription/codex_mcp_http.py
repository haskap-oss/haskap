# harness/subscription/codex_mcp_http.py
# Purpose: On Windows, the way Codex reaches Haskap's tools from its sandbox. Codex starts a stdio
#   MCP server on named pipes it names "\\.\pipe\codex-mcp-<uuid>", and a program in an
#   AppContainer may make a named pipe only under its own "\\.\pipe\LOCAL\": every other name is
#   refused, so no stdio MCP server of Codex's starts there. Codex also reaches an MCP server
#   over HTTP (MCP's streamable HTTP transport), and a program of the same sandbox may reach a
#   port another of its programs listens on, which nothing outside it may. This program runs in
#   Codex's sandbox: it listens on 127.0.0.1:PORT, passes each MCP message Codex posts to the
#   tool server's Unix socket (one connection, as mcp_bridge does for a stdio server) and answers
#   with the tool server's reply, then starts Codex (the command after ``--``) as its own child,
#   with this program's standard input, output and error, and ends with it, with its exit status.
#   A post must carry the bearer token in TOKEN_ENV, which Codex is given too.
# Used by: harness.subscription.codex_runtime (copied with mcp_bridge.py into Codex's home and
#   started as ``python -I codex_mcp_http.py FOLDER SOCKET PORT -- ARGV...``). Standard library
#   only, and mcp_bridge beside it.

from __future__ import annotations

import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The variable that holds the token a post must carry ("Authorization: Bearer <token>").
TOKEN_ENV = "HASKAP_MCP_TOKEN"
# The longest message Codex may post.
MAX_BODY = 16 * 1024 * 1024


# One connection to the tool server: requests sent with their ids, each answer handed to the
# post that waits for it. A notification or a request from the server has no post to answer,
# and Haskap's tools send none: it is dropped.
class Upstream:
    def __init__(self, sock) -> None:
        self.sock = sock
        self.lock = threading.Lock()
        self.waiting: dict[str, tuple[threading.Event, list]] = {}
        self.closed = False
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        try:
            for line in self.sock.makefile("rb"):
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and "id" in msg and ("result" in msg or "error" in msg):
                    wait = self.waiting.pop(json.dumps(msg["id"]), None)
                    if wait is not None:
                        wait[1].append(msg)
                        wait[0].set()
        except OSError:
            pass
        self.closed = True
        for event, _out in list(self.waiting.values()):
            event.set()

    def send(self, msg) -> None:
        data = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")
        with self.lock:
            self.sock.sendall(data)

    # Returns: The tool server's answer to request ``msg``; None when the connection ended first.
    def call(self, msg):
        event, out = threading.Event(), []
        self.waiting[json.dumps(msg["id"])] = (event, out)
        try:
            self.send(msg)
        except OSError:
            self.waiting.pop(json.dumps(msg["id"]), None)
            return None
        event.wait()
        return out[0] if out else None

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def serve(socket_path: str, port: int, token: str) -> ThreadingHTTPServer:
    import mcp_bridge

    state: dict = {"up": None, "session": ""}
    lock = threading.Lock()

    # The tool server's connection: a new one at each initialize (a server takes one per
    # session), else the one there is. None when it cannot be reached.
    def upstream(fresh: bool):
        with lock:
            if fresh or state["up"] is None or state["up"].closed:
                if state["up"] is not None:
                    state["up"].close()
                sock = mcp_bridge._windows_connect(socket_path)
                state["up"] = Upstream(sock) if sock is not None else None
                state["session"] = secrets.token_hex(16)
            return state["up"]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args) -> None:
            pass

        def _answer(self, code: int, body: bytes = b"", kind: str = "", extra=()) -> None:
            self.send_response(code)
            if kind:
                self.send_header("Content-Type", kind)
            for k, v in extra:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _allowed(self) -> bool:
            given = self.headers.get("Authorization", "")
            return hmac.compare_digest(given.encode(), f"Bearer {token}".encode())

        def do_POST(self) -> None:
            if not self._allowed():
                return self._answer(401)
            try:
                size = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return self._answer(400)
            if size <= 0 or size > MAX_BODY:
                return self._answer(400)
            try:
                body = json.loads(self.rfile.read(size))
            except ValueError:
                return self._answer(400)
            batch = body if isinstance(body, list) else [body]
            if not batch or not all(isinstance(m, dict) for m in batch):
                return self._answer(400)
            fresh = any(m.get("method") == "initialize" for m in batch)
            up = upstream(fresh)
            if up is None:
                return self._answer(502)
            answers = []
            try:
                for m in batch:
                    if "method" in m and "id" in m:
                        got = up.call(m)
                        if got is None:
                            return self._answer(502)
                        answers.append(got)
                    else:
                        up.send(m)
            except OSError:
                return self._answer(502)
            extra = [("Mcp-Session-Id", state["session"])]
            if not answers:
                return self._answer(202, extra=extra)
            out = answers if isinstance(body, list) else answers[0]
            return self._answer(200, json.dumps(out).encode("utf-8"), "application/json", extra)

        def do_GET(self) -> None:
            # No stream of the server's own messages: Haskap's tools send none.
            self._answer(405 if self._allowed() else 401, extra=[("Allow", "POST, DELETE")])

        def do_DELETE(self) -> None:
            self._answer(200 if self._allowed() else 401)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv: list[str]) -> int:
    if len(argv) < 6 or argv[4] != "--":
        sys.stderr.write("usage: codex_mcp_http.py FOLDER SOCKET PORT -- ARGV...\n")
        return 64
    folder, path, port, command = argv[1], argv[2], int(argv[3]), argv[5:]
    token = os.environ.get(TOKEN_ENV, "")
    if len(token) < 32:
        sys.stderr.write(f"codex_mcp_http.py: no token in {TOKEN_ENV}\n")
        return 64
    sys.path.insert(0, folder)
    server = serve(path, port, token)
    # Codex is given this program's environment, its token among it (Codex reads it by name).
    child = subprocess.Popen(command)
    code = child.wait()
    server.shutdown()
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
