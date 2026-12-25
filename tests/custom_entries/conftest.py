# tests/custom_entries/conftest.py
# Purpose: The fixtures of the custom entries' tests: homes of their own for the person's folder
#   and Haskap's data, and a run's entry broker with a stand-in model server, so an entry is
#   really run in its sandbox.
# Used by: pytest, for tests/custom_entries.

from __future__ import annotations

import shutil
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import broker, install
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries.test_run_entry import _Checker, _Model


# The person's folder and Haskap's data, in the test's own temporary folder.
@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_ROOTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(install.toolchains, "install_root", lambda: tmp_path / "toolchains")
    (tmp_path / "home").mkdir()
    return tmp_path


# A run's folder, entry broker and stand-in model server. ``run(entry_id, point, **more)`` runs
# an entry point in it as harness.entries.run does.
@pytest.fixture
def jail(home, monkeypatch):
    run_dir = home / "run"
    (run_dir / "ws").mkdir(parents=True)
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Model.seen = []
    state = proxy.ProxyState({}, generations={})

    def run(entry_id: str, point: str, **more):
        args = {"proxy_state": state, "proxy_port": srv.server_address[1], "provider": "openai",
                "workspace": run_dir / "ws", "outputs_dir": run_dir / "out",
                "scratch": run_dir / "scratch", "inputs": {}, "connection": "api_key",
                "model": "gpt-x", "checker": _Checker(),
                "broker_path": str(ptmp / broker.SOCKET_NAME), "tmp": ptmp, **more}
        return entry_run.run_entry(entry_id, point, **args)

    yield type("Jail", (), {"run": staticmethod(run), "dir": run_dir, "broker": b, "tmp": ptmp,
                            "seen": _Model.seen, "state": state})
    b.stop()
    srv.shutdown()
    shutil.rmtree(ptmp, ignore_errors=True)
