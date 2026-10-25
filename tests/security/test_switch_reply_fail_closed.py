# tests/security/test_switch_reply_fail_closed.py
# Purpose: Checks that a sandboxed process never reads a connection as on from a supervisor
#   reply that does not say so: a reply omitting the route, no reply at all, or one that is
#   not an object is unknown, not on (harness.runtime.switchgate.is_on and state_of).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
import tempfile
import threading
from pathlib import Path

import pytest

from harness.runtime import switchgate


# A stand-in supervisor socket at .path that answers every connection with the line
# `reply` (nothing for None) after reading the request line; close() stops it.
class _Supervisor:

    # Binds a socket in a new short temporary folder and serves in a daemon thread.
    def __init__(self, reply: str | None):
        self.path = Path(tempfile.mkdtemp(prefix="sw")) / "s"
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        self.sock.listen(4)
        self.reply = reply
        threading.Thread(target=self._serve, daemon=True).start()

    # Answers connections until the socket is closed.
    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                f = conn.makefile("rw", encoding="utf-8")
                f.readline()
                if self.reply is not None:
                    f.write(self.reply + "\n")
                    f.flush()
                f.close()

    # Closes the listening socket.
    def close(self) -> None:
        self.sock.close()


# Each malformed reply makes is_on and state_of raise Unknown, never answer on.
@pytest.mark.parametrize("reply", [
    '{"switches": {}, "states": {}}',
    '{"switches": {"other": true}}',
    None,
    '["on"]',
])
def test_a_reply_that_does_not_name_the_route_is_unknown(reply, monkeypatch):
    sup = _Supervisor(reply)
    monkeypatch.setenv(switchgate.SOCKET_ENV, str(sup.path))
    monkeypatch.setenv(switchgate.KEY_ENV, "k" * 32)
    try:
        with pytest.raises(switchgate.Unknown):
            switchgate.is_on("anthropic")
        with pytest.raises(switchgate.Unknown):
            switchgate.state_of("anthropic")
    finally:
        sup.close()


# A reply naming the route is still read as it says.
def test_a_reply_naming_the_route_is_read(monkeypatch):
    sup = _Supervisor('{"switches": {"anthropic": false}}')
    monkeypatch.setenv(switchgate.SOCKET_ENV, str(sup.path))
    monkeypatch.setenv(switchgate.KEY_ENV, "k" * 32)
    try:
        assert switchgate.is_on("anthropic") is False
        assert switchgate.state_of("anthropic") == switchgate.OFF
    finally:
        sup.close()
