# tests/support/claude_mcp.py
# Purpose: A minimal MCP server on a Unix socket, in place of Haskap's tool server, for runtime tests.
# Used by: tests/subscriptions/test_claude_runtime.py, tests/subscriptions/test_claude_turn_tokens.py,
#   tests/journeys/test_prelive_stream_faults.py, tests/support/glm_coding_fixture.py.
# For tests that need a tool call and nothing of a role: one tool, `terminal`, that records its
# calls and answers with the command.

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
from pathlib import Path


# The MCP server: newline-delimited JSON-RPC over a Unix socket (mode 0600), one thread per
# connection. State: `calls`, the parameters of every tools/call. Serves from construction until
# close().
class Mcp:
    # Binds and listens on `path` (replacing a stale socket file) and starts accepting.
    def __init__(self, path: Path):
        self.path = Path(path)
        self.calls: list[dict] = []
        self.path.unlink(missing_ok=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.sock.listen(4)
        threading.Thread(target=self._serve, daemon=True).start()

    # Accepts connections until the socket is closed.
    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    # Answers initialize, tools/list and tools/call on one connection (other requests get an empty
    # result; notifications are ignored) until it closes.
    def _one(self, conn: socket.socket) -> None:
        f = conn.makefile("rw")
        with conn, f, contextlib.suppress(OSError, ValueError):
            for line in f:
                m = json.loads(line)
                if "id" not in m:
                    continue
                method, result = m.get("method"), {}
                if method == "initialize":
                    result = {"protocolVersion": m["params"].get("protocolVersion"),
                              "capabilities": {"tools": {}},
                              "serverInfo": {"name": "haskap", "version": "0"}}
                elif method == "tools/list":
                    result = {"tools": [{"name": "terminal", "description": "Run a command",
                                         "inputSchema": {"type": "object", "properties": {
                                             "command": {"type": "string"}},
                                             "required": ["command"]}}]}
                elif method == "tools/call":
                    self.calls.append(m["params"])
                    result = {"content": [{"type": "text", "text": "ran: " + str(
                        (m["params"].get("arguments") or {}).get("command", ""))}]}
                f.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}) + "\n")
                f.flush()

    # Closes the socket (woken first: closing alone leaves the accept thread blocked, holding
    # the last connection) and removes its file.
    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self.sock.close()
        self.path.unlink(missing_ok=True)
