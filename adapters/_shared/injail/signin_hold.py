# adapters/_shared/injail/signin_hold.py
# Purpose: Inside an orchestrator's jail on the Claude plan: asks Haskap for the plan's sign-in
#   before Claude Code starts, then starts it, so one Claude Code of the account at a time is
#   where it may renew the sign-in (harness.entries.signin_hold, outside the jail).
# Used by: the claude wrapper Haskap writes for an orchestrator (adapters/_shared/host_agents.py).
#
# Usage: python3 -I signin_hold.py SOCKET -- PROGRAM [ARG...]
# With SOCKET there, it sends {"op": "hold", "config": <PROGRAM's configuration folder>}, where Haskap
# sees from outside that it was answered, and waits for {"event": "held"}, then replaces
# itself with PROGRAM, which keeps the connection open: Haskap lets the sign-in go once that
# Claude Code is answered or has stored a renewal, or when it ends (the connection closes).
# Without the socket, or if Haskap cannot be asked, PROGRAM starts as it would without this.
# On Windows (no exec that keeps the process, and no socket.AF_UNIX: unix_client reaches the
# socket through Winsock) PROGRAM runs as its child, the connection held until it ends, its
# status this one's. Standard library only; never reads or writes the sign-in.

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import unix_client

# Where the socket is in a Linux jail (harness.entries.signin_hold.SOCKET_INSIDE).
DEFAULT_SOCKET = "/run/haskap-signin.sock"
# Longer than Haskap waits for the sign-in (claude_code.SIGNIN_WAIT_SECONDS).
WAIT_SECONDS = 180


def main(argv: list[str]) -> None:
    if len(argv) < 4 or argv[2] != "--":
        sys.stderr.write("usage: signin_hold.py SOCKET -- PROGRAM [ARG...]\n")
        sys.exit(64)
    path, program = argv[1], argv[3:]
    conn = None
    if os.path.exists(path):
        try:
            conn = unix_client.connect(path, WAIT_SECONDS)
            conn.sendall(json.dumps({"op": "hold", "config": os.environ.get(
                "CLAUDE_CONFIG_DIR", "")}).encode() + b"\n")
            got = b""
            while not got.endswith(b"\n"):
                chunk = conn.recv(256)
                if not chunk:
                    break
                got += chunk
            if json.loads(got or b"{}").get("event") == "held":
                conn.settimeout(None)
                if sys.platform != "win32":
                    # Kept open in the program: its end lets the sign-in go.
                    os.set_inheritable(conn.fileno(), True)
                if path != DEFAULT_SOCKET:
                    # Elsewhere than /run (a Mac or Windows jail has none): named to the
                    # program, whose command check (injail/pretooluse_hook.py) tells Haskap it
                    # was answered.
                    os.environ["HASKAP_SIGNIN_SOCKET"] = path
            else:
                conn.close()
                conn = None
        except (OSError, ValueError):
            if conn is not None:
                conn.close()
            conn = None
    if sys.platform == "win32":
        # Held here while it runs: this process ends with it, and the connection with that.
        sys.exit(subprocess.call(program))
    os.execv(program[0], program)


if __name__ == "__main__":
    main(sys.argv)
