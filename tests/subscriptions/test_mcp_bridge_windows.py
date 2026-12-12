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


def test_a_path_that_is_not_a_socket_is_refused(tmp_path):
    plain = tmp_path / "not.sock"
    plain.write_text("x", encoding="utf-8")
    out = subprocess.run([sys.executable, "-I", str(BRIDGE), str(plain)], input=b"",
                         capture_output=True, timeout=60, check=False)
    assert out.returncode == 1 and b"not a tool server" in out.stderr
