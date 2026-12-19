# tests/subscriptions/test_mcp_bridge_windows.py
# Purpose: The MCP bridge (harness/subscription/mcp_bridge.py) on Windows: it carries bytes both
#   ways between its stdio and the tool server's Unix socket (through Winsock, as Python names no
#   AF_UNIX there), untranslated, and refuses a path that is not a Unix socket file.
# Used by: pytest (scripts/run_tests.py collects it). Windows only.

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Winsock's AF_UNIX")

BRIDGE = Path(__file__).resolve().parents[2] / "harness" / "subscription" / "mcp_bridge.py"


def test_bytes_cross_the_bridge_both_ways_untranslated(tmp_path):
    from harness.runtime import winsock_unix

    path = str(tmp_path / "tools.sock")
    srv = winsock_unix.unix_listen(path, 1)
    got: list[bytes] = []

    def serve():
        conn, _ = srv.accept()
        with conn:
            data = b""
            while chunk := conn.recv(65536):
                data += chunk
            got.append(data)
            conn.sendall(b"reply\r\n\x00\x1a\n")       # CR, NUL and Ctrl-Z pass untouched

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        out = subprocess.run([sys.executable, "-I", str(BRIDGE), path], input=b'{"a":1}\n\x1a',
                             capture_output=True, timeout=60, check=False)
    finally:
        t.join(10)
        srv.close()
    assert out.returncode == 0, out.stderr
    assert got == [b'{"a":1}\n\x1a']
    assert out.stdout == b"reply\r\n\x00\x1a\n"


# A request is answered while the bridge's input stays open, as Claude Code keeps it: the bridge
# sends while it waits to receive (a socket that is not overlapped ran one call at a time, so
# the request waited behind the receive and nothing came back).
def test_a_request_is_answered_while_the_input_stays_open(tmp_path):
    from harness.runtime import winsock_unix

    path = str(tmp_path / "tools.sock")
    srv = winsock_unix.unix_listen(path, 1)

    def serve():
        conn, _ = srv.accept()
        with conn:
            f = conn.makefile("rb")
            line = f.readline()
            conn.sendall(b"answer to " + line)

    threading.Thread(target=serve, daemon=True).start()
    proc = subprocess.Popen([sys.executable, "-I", str(BRIDGE), path], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE)
    try:
        proc.stdin.write(b'{"id":1}\n')
        proc.stdin.flush()
        got: list[bytes] = []
        reader = threading.Thread(target=lambda: got.append(proc.stdout.readline()), daemon=True)
        reader.start()
        reader.join(20)
        assert got == [b'answer to {"id":1}\n']
    finally:
        proc.kill()
        proc.wait()
        srv.close()


def test_a_path_that_is_not_a_socket_is_refused(tmp_path):
    plain = tmp_path / "not.sock"
    plain.write_text("x", encoding="utf-8")
    out = subprocess.run([sys.executable, "-I", str(BRIDGE), str(plain)], input=b"",
                         capture_output=True, timeout=60, check=False)
    assert out.returncode == 1 and b"not a tool server" in out.stderr


# Started with --forget-environment (Windows' env -i), the bridge's environment block holds
# nothing of what it was started with but where Windows is: a key given to it is gone.
def test_the_bridge_forgets_the_environment_it_was_given():
    import os

    probe = ("import ctypes, os, runpy, sys\n"
             f"bridge = runpy.run_path({str(BRIDGE)!r})\n"
             "bridge['_forget_environment']()\n"
             "k32 = ctypes.WinDLL('kernel32')\n"
             "k32.GetEnvironmentStringsW.restype = ctypes.c_void_p\n"
             "p = k32.GetEnvironmentStringsW()\n"
             "names, at = [], p\n"
             "while True:\n"
             "    s = ctypes.wstring_at(at)\n"
             "    if not s: break\n"
             "    names.append(s.split('=', 1)[0].upper()); at += (len(s) + 1) * 2\n"
             "print(sorted(set(names) - {''}), sorted(os.environ))\n")
    env = {**os.environ, "ANTHROPIC_AUTH_TOKEN": "zai-secret"}
    out = subprocess.run([sys.executable, "-I", "-c", probe], env=env, capture_output=True,
                         text=True, timeout=60, check=True).stdout
    assert "ANTHROPIC_AUTH_TOKEN" not in out and "zai-secret" not in out, out
    assert "SYSTEMROOT" in out, out
