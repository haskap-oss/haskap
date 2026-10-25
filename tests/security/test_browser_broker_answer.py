# tests/security/test_browser_broker_answer.py
# Purpose: Checks that inside a run, where a browser session goes through the run's broker,
#   a broker answer that is not a JSON object makes check_launch answer {"ready": False}
#   with a BrowserError's words and phase "sandbox", instead of raising.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The broker is a stand-in on a Unix socket under a short /tmp folder (a socket path has a
# length limit); it reads the open request and answers one fixed line. Nothing starts.

from __future__ import annotations

import shutil
import socket
import tempfile
import threading
from pathlib import Path

import pytest

from harness.specialists import browser

APP = {"services": [{"name": "web", "runtime": "python", "cwd": ".", "argv": ["python3", "app.py"],
                     "port_env": "PORT", "ready_path": "/"}], "open": {"service": "web", "path": "/"}}


# A stand-in broker answering every connection with `answer` (one line), and the env pointing
# the browser module at it.
@pytest.fixture
def broker(monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="hbb", dir="/tmp"))
    path = d / "browser.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(4)
    state = {"answer": b""}

    # Accepts connections until the socket is closed; reads each request line and answers
    # state["answer"].
    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.makefile("rb").readline()
                conn.sendall(state["answer"])

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv(browser.SOCKET_ENV, str(path))
    yield state
    srv.close()
    shutil.rmtree(d, ignore_errors=True)


# Checks each malformed answer, and that an answer of the known shape is still read.
@pytest.mark.parametrize("answer", [b"not json\n", b"[1, 2]\n", b'"ready"\n', b"null\n", b"\xff\n"])
def test_a_malformed_broker_answer_is_a_launch_that_did_not_start(broker, tmp_path, answer):
    broker["answer"] = answer
    got = browser.check_launch(tmp_path, tmp_path / "art", APP)
    assert got["ready"] is False
    assert got["error"] == "the run's browser broker answered in a shape Haskap does not know"
    assert got["failure"]["phase"] == "sandbox"


# Checks that a refusal of the known shape keeps the broker's words and failure.
def test_a_broker_refusal_keeps_its_words(broker, tmp_path):
    broker["answer"] = b'{"ready": false, "error": "no sandbox", "failure": {"phase": "launch"}}\n'
    got = browser.check_launch(tmp_path, tmp_path / "art", APP)
    assert got == {"ready": False, "error": "no sandbox", "failure": {"phase": "launch"}}
