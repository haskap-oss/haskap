# tests/entries/test_injail_unix_client.py
# Purpose: Checks that the in-jail clients reach Haskap's sockets on every platform, Windows
#   included (whose Python names no socket.AF_UNIX: adapters/_shared/injail/unix_client.py goes
#   through Winsock there): the pre-tool hook, run as a host runs it, gets the command check's
#   answer and lets the command run or refuses it; with no socket it refuses.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading

from adapters._shared.injail import unix_client
from harness.entries import registry, risk_service
from harness.runtime import risk_checker, winsock_unix

SHARED = registry.root() / "adapters" / "_shared" / "injail"
BASH_LS = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls -la"}, "cwd": "/w"})


class _Checker:
    def __init__(self, allow: bool):
        self.allow, self.seen = allow, []

    async def check(self, action, **kw):
        self.seen.append(action.command)
        return risk_checker.Decision(self.allow, "fine" if self.allow else "too risky")


# Returns: the hook's CompletedProcess for ``event``, run by this Python as a host runs it, with
#   the risk socket at ``sock`` ("" for none).
def _hook(event: str, sock: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HASKAP_")}
    if sock:
        env["HASKAP_RISK_SOCKET"] = sock
    return subprocess.run([sys.executable, "-I", str(SHARED / "pretooluse_hook.py"), str(SHARED)],
                          input=event.encode(), capture_output=True, timeout=60, env=env,
                          check=False)


# The hook asks the command check over its socket: an allowed command runs (exit 0), a refused
# one is stopped with the check's reason (exit 2), and the check saw the command each time.
def test_the_hook_asks_the_command_check_over_its_socket():
    for allow in (True, False):
        checker = _Checker(allow)
        with risk_service.serve(checker, agent="claude-code") as path:
            got = _hook(BASH_LS, str(path))
        assert checker.seen == ["ls -la"], got
        if allow:
            assert got.returncode == 0, got
        else:
            assert got.returncode == 2 and b"too risky" in got.stderr, got


# With no socket to ask, the hook refuses: nothing runs unchecked.
def test_the_hook_refuses_without_a_socket(tmp_path):
    got = _hook(BASH_LS, str(tmp_path / "none.sock"))
    assert got.returncode == 2 and b"not allow" in got.stderr, got


# unix_client.connect reaches a listener, carries bytes both ways, and keeps the timeout given.
def test_unix_client_connects_to_a_listener(tmp_path):
    path = str(tmp_path / "s.sock")
    srv = winsock_unix.unix_listen(path, 4)

    def serve() -> None:
        conn, _ = srv.accept()
        with conn:
            conn.sendall(conn.recv(64).upper())

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        with unix_client.connect(path, 5) as s:
            assert s.gettimeout() == 5
            s.sendall(b"ping")
            assert s.recv(64) == b"PING"
    finally:
        t.join(5)
        srv.close()
