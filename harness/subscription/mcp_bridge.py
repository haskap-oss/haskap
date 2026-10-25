# harness/subscription/mcp_bridge.py
# Purpose: Standalone stdio-to-unix-socket bridge that joins a plan runtime to the run's Haskap tool server.
# Used by: copied into the runtime's home and started as an MCP server with ``python3 -I`` by the runtime
#   that harness.subscription.codex_runtime, claude_runtime and kimi_runtime configure.
# Each plan runtime (Codex, Claude Code, the Kimi Code CLI) starts MCP servers as
# child processes and talks to them on stdio. The role's tools are served by the
# run itself, inside its sandbox, on a unix socket (``tool_server``). This
# program, started by the runtime outside the run's sandbox, copies bytes both
# ways and does nothing else: it reads no file, opens no other connection and
# passes nothing of its environment on. Usage: ``python3 -I mcp_bridge.py SOCKET``.
# Standard library only, so it runs without the harness being importable.

from __future__ import annotations

import os
import socket
import stat
import sys
import threading


# Copies stdin to the unix socket at ``argv[1]`` and the socket to stdout until
# the socket side closes.
# Returns: 2 on a usage error; 1 when the path is missing or is not a socket owned
#   by this user; else 0.
# Errors: ``connect`` errors propagate (OSError).
# Side effects: Reads stdin, writes stdout and stderr, starts a daemon thread.
def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: mcp_bridge.py SOCKET", file=sys.stderr)
        return 2
    path = argv[1]
    try:
        st = os.stat(path)
    except OSError as exc:
        print(f"no tool server at {path}: {exc}", file=sys.stderr)
        return 1
    # Only a socket this user made: not a file, not someone else's server.
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
        print(f"{path} is not this user's tool server", file=sys.stderr)
        return 1
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(path)

    # Copies stdin to the socket, then half-closes the socket's write side.
    def up() -> None:
        try:
            while chunk := os.read(0, 65536):
                s.sendall(chunk)
        except OSError:
            pass
        finally:
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threading.Thread(target=up, daemon=True).start()
    try:
        while chunk := s.recv(65536):
            # All of it: a write to a pipe may take only part (a signal).
            view = memoryview(chunk)
            while view:
                view = view[os.write(1, view):]
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
