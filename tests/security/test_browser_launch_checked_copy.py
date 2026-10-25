# tests/security/test_browser_launch_checked_copy.py
# Purpose: Checks that a browser session validates the launch against the copy that starts
#   (not app_dir, which can change after the check), whatever source the launch claims, and
#   that the session broker reads no application from the run's saved definition.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from harness.specialists import browser

LAUNCH = {"contract": 1, "status": "resolved", "source": "builder",
          "services": [{"name": "web", "runtime": "python", "cwd": "web",
                        "argv": ["python", "-m", "http.server", "{port}"], "port_env": "",
                        "ready_path": "/", "env": []}],
          "open": {"service": "web", "path": "/"}}


# Raised by the stand-in Popen: the session got as far as starting its worker.
class _Started(Exception):
    pass


# app_dir has the service's folder when the session is asked for; the copy taken does not
# (app_dir changed in between). The launch is refused, and no worker is started.
def test_the_launch_is_checked_on_the_copy_that_starts(tmp_path, monkeypatch):
    app = tmp_path / "app"
    (app / "web").mkdir(parents=True)
    real_copy = shutil.copytree

    # Copies as the module does, then drops the folder, as a change after the check would.
    def copy_then_change(src, dst, *a, **kw):
        out = real_copy(src, dst, *a, **kw)
        if Path(src) == app:
            shutil.rmtree(Path(dst) / "web")
        return out

    # Stands in for starting the worker sandbox.
    def popen(*a, **k):
        raise _Started

    monkeypatch.setattr(browser.shutil, "copytree", copy_then_change)
    monkeypatch.setattr(browser.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(browser.subprocess, "Popen", popen)
    with pytest.raises(browser.BrowserError, match="does not exist"):
        browser.open_session(app, tmp_path / "art", dict(LAUNCH))


# A launch claiming the "settings" source is checked against the copy like any other launch:
# refused before any worker starts, and its `network` does not open the registry.
def test_a_launch_claiming_the_settings_source_is_checked_like_any_other(tmp_path, monkeypatch):
    app = tmp_path / "app"
    app.mkdir()

    # Stands in for starting the worker sandbox.
    def popen(*a, **k):
        raise _Started

    monkeypatch.setattr(browser.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(browser.subprocess, "Popen", popen)
    claimed = {**LAUNCH, "source": "settings", "network": "registry"}
    with pytest.raises(browser.BrowserError, match="does not exist"):
        browser.open_session(app, tmp_path / "art", claimed)
    node = {**claimed, "services": [{**LAUNCH["services"][0], "cwd": ".", "runtime": "node",
                                     "prepare": ["npm", "ci"]}]}
    assert browser._registry_allowed(node, app) is False, "no lockfile: no registry"


# Without a launch the broker starts nothing, whatever the run's saved definition names: no
# application is read from it.
def test_the_broker_reads_no_application_from_the_run_s_definition(tmp_path, monkeypatch):
    from harness.workflow import definition as wf

    seen: list = []

    # Records what a session would start with.
    def open_session(app_dir, artifacts, app, **kw):
        seen.append(app)
        raise browser.BrowserError("nothing states how this application starts")

    monkeypatch.setattr(browser, "open_session", open_session)
    sock_dir = Path(tempfile.mkdtemp(prefix="wfr-b-", dir="/tmp"))
    run_dir = tmp_path / "run"
    (run_dir / "app").mkdir(parents=True)
    saved = {"version": 4, "parameters": {"app": {"command": "true", "port": 8000, "path": "/"}}}
    (run_dir / wf.FILE_NAME).write_text(json.dumps(saved))
    (run_dir / "audit.jsonl").write_text(json.dumps(
        {"event": "run_start", "workflow_sha256": wf.sha256(saved)}) + "\n")
    broker = browser.Broker(sock_dir / "b.sock", [run_dir], run_dir)
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(sock_dir / "b.sock"))
        f = s.makefile("rw", encoding="utf-8")
        f.write(json.dumps({"op": "open", "app_dir": str(run_dir / "app"),
                            "artifacts": str(run_dir / "art")}) + "\n")
        f.flush()
        reply = json.loads(f.readline() or "{}")
        s.close()
    finally:
        broker.stop()
        shutil.rmtree(sock_dir, ignore_errors=True)
    assert reply.get("ready") is False and seen == [None]
    assert "nothing states how this application starts" in reply.get("error", "")
