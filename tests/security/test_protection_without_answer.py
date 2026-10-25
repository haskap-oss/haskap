# tests/security/test_protection_without_answer.py
# Purpose: Checks that a workspace is refused, never started with its protected inputs
#   writable, when the sandbox supervisor's protection service gives no usable answer
#   (harness.runtime.protected_fs.ensure).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

from harness.runtime import protected_fs, sandbox


# Provides a workspace holding the protected input data.csv, with this process marked as
# inside the sandbox and the service's key set; function scope.
@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "data.csv").write_text("a,b\n")
    monkeypatch.setenv(sandbox.MARKER, "1")
    monkeypatch.setenv(protected_fs.KEY_ENV, "k" * 32)
    monkeypatch.setattr(protected_fs, "_DONE", set())
    monkeypatch.setattr(protected_fs, "_ROOTS", set())
    return ws


# Returns a short socket path in a new folder in the test's temporary directory (AF_UNIX
# paths are limited in length).
def _socket_path() -> Path:
    return Path(tempfile.mkdtemp(prefix="pfs")) / "s"


# A service that reads the request and closes the connection without answering makes
# ensure refuse the workspace.
def test_a_service_that_closes_without_answering_refuses_the_workspace(workspace, monkeypatch):
    path = _socket_path()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(1)

    # Accepts one connection, reads its request line and closes it unanswered.
    def close_unanswered():
        conn, _ = srv.accept()
        with conn:
            conn.makefile("r").readline()

    t = threading.Thread(target=close_unanswered, daemon=True)
    t.start()
    monkeypatch.setenv(protected_fs.SOCKET_ENV, str(path))
    try:
        with pytest.raises(protected_fs.ProtectionUnavailable):
            protected_fs.ensure([workspace], ["data.csv"])
    finally:
        t.join(5)
        srv.close()
    assert not protected_fs._DONE, "the input was recorded as protected"


# The real service, whose mount helper does not finish in time, answers with an error, and
# ensure refuses the workspace.
def test_a_mount_helper_that_times_out_refuses_the_workspace(workspace, monkeypatch):
    # Stands in for the helper process that ran past its 60 seconds.
    def too_slow(self, request):
        raise subprocess.TimeoutExpired(["protect_mounts.py"], 60)

    monkeypatch.setattr(protected_fs.Service, "_helper", too_slow)
    path = _socket_path()
    service = protected_fs.Service(path, "k" * 32, lambda: 1, [workspace.parent])
    monkeypatch.setenv(protected_fs.SOCKET_ENV, str(path))
    try:
        with pytest.raises(protected_fs.ProtectionUnavailable, match="did not finish"):
            protected_fs.ensure([workspace], ["data.csv"])
    finally:
        service.stop()
    assert not protected_fs._DONE, "the input was recorded as protected"
