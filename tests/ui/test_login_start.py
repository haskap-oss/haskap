# tests/ui/test_login_start.py
# Purpose: Checks Start Haskap when I log in for a Haskap run from its source
#   (harness.runtime.login_start, POST /api/notifications/login), in a config folder of the test's own:
#   off until it is turned on; its one autostart file starts this checkout's Haskap, whatever its path,
#   and off removes exactly that; a file the person changed, disabled or removed is respected and the
#   state is what is there; a checkout that moved mends its own file only; a desktop app sets its own;
#   and what the file starts begins one Haskap and opens nothing.
# Used by: pytest (scripts/run_tests.py collects it). The desktop app's is
#   desktop/electron/test/login_start.test.cjs.

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

import pytest

from harness import install, paths
from harness.runtime import desktop_host, login_start
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture

ON, OFF = {"can": True, "on": True}, {"can": True, "on": False}
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the autostart folder is Linux's")


# The one file in the test's autostart folder.
def _file() -> Path:
    (found,) = login_start.folder().iterdir()
    return found


# Returns: a program and a checkout of the test's own at ``root``, which this process then seems to be.
@pytest.fixture
def at(monkeypatch, tmp_path):
    def move(name: str) -> Path:
        root = tmp_path / name
        (root / "bin").mkdir(parents=True)
        python = root / "bin" / "python"
        python.write_text("#!/bin/sh\n")
        python.chmod(0o755)
        monkeypatch.setattr(sys, "executable", str(python))
        monkeypatch.setattr(paths, "harness_root", lambda: root)
        return root

    return move


def test_off_until_it_is_turned_on_and_off_removes_exactly_its_file(at):
    root = at('my "own" $folder 100%')
    assert login_start.state() == OFF and not login_start.folder().exists()
    assert login_start.folder() == Path(os.environ["XDG_CONFIG_HOME"]) / "autostart"
    assert login_start.turn(True) == ON
    text = _file().read_text()
    line = login_start._field(text, "Exec").replace("\\\\", "\\").replace("\\$", "$").replace("%%", "%")
    assert shlex.split(line)[-3:] == [str(root / "bin" / "python"), "-m", "harness.runtime.login_start"]
    assert login_start._field(text, "Path") == str(root)
    other = login_start.folder() / "other.desktop"
    other.write_text("x")
    assert login_start.turn(False) == OFF and _file() == other
    assert login_start.turn(False) == OFF


def test_where_its_data_is_goes_along(at, monkeypatch):
    at("here")
    monkeypatch.setenv("HASKAP_UPSTREAM_ROOT", "/some where")
    argv = shlex.split(login_start._field(login_start.entry(), "Exec"))
    assert argv[0] == "/usr/bin/env" and "HASKAP_UPSTREAM_ROOT=/some where" in argv
    assert argv[-2:] == ["-m", "harness.runtime.login_start"]


def test_what_the_person_changed_or_removed_is_theirs(at):
    at("here")
    login_start.turn(True)
    path = _file()
    changed = path.read_text() + "X-GNOME-Autostart-Delay=60\n"
    path.write_text(changed)
    assert login_start.state() == ON and login_start.turn(False) == OFF
    assert "Hidden=true" in path.read_text() and "Delay=60" in path.read_text()
    assert login_start.turn(True) == ON and path.read_text() == changed
    # Turned off in the desktop's own settings; then deleted.
    path.write_text(changed + "X-GNOME-Autostart-enabled=false\n")
    assert login_start.state() == OFF
    path.unlink()
    login_start.repair()
    assert login_start.state() == OFF and not path.exists()


def test_a_checkout_that_moved_mends_its_own_file_only(at, tmp_path):
    old = at("old")
    login_start.turn(True)
    path = _file()
    new = at("new")
    login_start.repair()
    assert str(old) in path.read_text(), "the other copy is still where it was"
    old.rename(tmp_path / "gone")
    assert login_start.state() == OFF, "it would start nothing"
    login_start.repair()
    assert login_start._field(path.read_text(), "Path") == str(new) and login_start.state() == ON
    assert login_start.turn(False) == OFF and list(login_start.folder().iterdir()) == []
    # Changed by the person and then broken: only their turning it on mends it.
    login_start.turn(True)
    path = _file()
    path.write_text(path.read_text() + "Comment=mine\n")
    new.rename(tmp_path / "gone too")
    last = at("last")
    login_start.repair()
    assert login_start.state() == OFF and login_start.turn(True) == ON
    text = path.read_text()
    assert "Comment=mine" in text and str(last) in text and str(new) not in text


def test_a_desktop_app_sets_its_own(monkeypatch):
    monkeypatch.setenv(desktop_host.LINUX_ENV, "1")
    assert login_start.turn(True) == {"can": False, "on": False} == login_start.state()
    assert not login_start.folder().exists()


# What the file runs: Haskap in the background, once.
def test_what_it_starts(monkeypatch, capsys):
    started = []
    monkeypatch.setattr(install, "default_port", lambda: 18765)
    monkeypatch.setattr(install, "running", lambda port: {"pid": 1} if started else None)
    monkeypatch.setattr(install, "start", lambda port: started.append(port))
    assert login_start.main() == 0 == login_start.main() and started == [18765]

    def fails(port):
        raise RuntimeError("no answer")

    monkeypatch.setattr(install, "running", lambda port: None)
    monkeypatch.setattr(install, "start", fails)
    assert login_start.main() == 1 and "no answer" in capsys.readouterr().err


def test_its_route(ui, monkeypatch):  # noqa: F811
    assert call(ui, "GET", "/api/notifications")[1]["login"] == OFF
    assert call(ui, "POST", "/api/notifications/login", {"on": True}, session=False)[0] == 401
    assert call(ui, "POST", "/api/notifications/login", {"on": "yes"})[0] == 400
    status, got = call(ui, "POST", "/api/notifications/login", {"on": True})
    assert status == 200 and got["login"] == ON and login_start.state() == ON
    _file().unlink()
    assert call(ui, "GET", "/api/notifications")[1]["login"] == OFF, "what is there, not what was pressed"

    def refused(on):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(login_start, "turn", refused)
    status, got = call(ui, "POST", "/api/notifications/login", {"on": True})
    assert status == 409 and "Permission denied" in got["error"] and got["login"] == OFF
