# tests/installation/test_stop_ownership.py
# Purpose: Checks that stopping Haskap (`./setup.sh stop`, install.stop) signals only the process
#   that itself holds the port's listening socket and works in this checkout: never a process with
#   the same command line, and nothing at all when the UI ended before the stop.
# Used by: pytest (scripts/run_tests.py collects it).
# The "UI" here is a stand-in the test starts: a Python process whose command line names
#   harness.cli, ui and the port, listening on a port of the test's own; its look-alikes run the
#   same command line without the socket, in the checkout and elsewhere. The state folders are the
#   test's own (tests/conftest.py).

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import install, setup_cli
from harness.runtime import run_control
from tests.support import testroot

ROOT = Path(__file__).resolve().parents[2]
# (SO_REUSEADDR as socket.create_server sets it on Linux and macOS, and as the UI's own server
# does: testroot.free_port keeps the port bound with it, and Windows lets only a socket that
# sets it too bind there.)
LISTEN = ("import socket, sys, time\n"
          "s = socket.socket()\n"
          "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
          "s.bind(('127.0.0.1', int(sys.argv[-1])))\n"
          "s.listen()\n"
          "print('ready', flush=True)\n"
          "time.sleep(300)\n")
# Windows: another process's working directory and environment cannot be read, so there the UI
# is told by its record alone (ui-<port>.json: pid and creation time, harness.install._windows_ui),
# never by a command line and a folder; the record-based checks below run there too.
BY_FOLDER = pytest.mark.skipif(
    sys.platform == "win32",
    reason="tells the UI by its command line and working folder, which Windows does not let "
           "another process read: there the UI's record decides (test_stop_keeps_the_record_of_a_"
           "ui_it_could_not_signal, test_stop_after_the_recorded_ui_ended_signals_nothing)")
IDLE = "import time; time.sleep(300)\n"


# Returns: a process running code with the command line of this checkout's UI on port, in cwd
#   (env: its environment, this one's when not given). (On Windows the interpreter itself: a
#   virtual environment's python.exe runs it as a child, which would hold the port, and the UI's
#   record names the process that runs the UI.)
def _like_ui(code: str, port: int, cwd: Path, env: dict | None = None) -> subprocess.Popen:
    python = sys._base_executable if sys.platform == "win32" else sys.executable
    return subprocess.Popen([python, "-c", code, "-m", "harness.cli", "ui", "--port", str(port)],
                            cwd=cwd, stdout=subprocess.PIPE, text=True, start_new_session=True,
                            env=env)


# Records every signal other than 0 sent through os.kill, os.killpg or signal.pidfd_send_signal
#   from now on (the calls still go through).
# Returns: the list the signals are appended to.
def _spy(monkeypatch) -> list:
    sent: list = []
    for mod, name in ((os, "kill"), (os, "killpg"), (signal, "pidfd_send_signal")):
        real = getattr(mod, name, None)
        if real is None:                    # Windows has no killpg or pidfd_send_signal
            continue

        # The real call, recorded when it sends a signal.
        def call(target, sig, *rest, _real=real, _name=name):
            if sig:
                sent.append((_name, target, sig))
            return _real(target, sig, *rest)

        monkeypatch.setattr(mod, name, call)
    return sent


# Checks that when the port check names a process that has the UI's command line and working
#   directory but does not hold the port (the UI's pid as an earlier check saw it, taken over),
#   stop signals nothing; and that the stop then ends the UI that holds the port and leaves its
#   look-alikes, in the checkout and elsewhere, running.
@BY_FOLDER
def test_stop_ends_only_the_process_that_holds_the_port(tmp_path, monkeypatch):
    port = testroot.free_port()
    ui = _like_ui(LISTEN, port, ROOT)
    lookalike = _like_ui(IDLE, port, ROOT)
    elsewhere = _like_ui(IDLE, port, tmp_path)
    try:
        assert ui.stdout.readline().strip() == "ready"
        assert install.is_haskap_ui(lookalike.pid, port), "the look-alike passes the command line check"
        with monkeypatch.context() as m:
            m.setattr(install, "listener", lambda p: lookalike.pid if p == port else None)
            assert install.running(port)["pid"] == lookalike.pid
            assert not install.stop(port, wait=0.3)
        time.sleep(0.3)
        assert lookalike.poll() is None and ui.poll() is None, "a process not holding the port was signalled"

        assert install.running(port)["pid"] == ui.pid
        assert setup_cli.cmd_stop(SimpleNamespace(port=port)) == 0
        assert ui.wait(timeout=20) == -signal.SIGTERM
        assert install.running(port) is None
        assert lookalike.poll() is None and elsewhere.poll() is None
    finally:
        for p in (ui, lookalike, elsewhere):
            p.kill()
            p.wait()
            p.stdout.close()


# Checks that a UI still running but whose identity, port hold or command line does not check
#   out is not signalled and keeps its service record: deleting the record would orphan the live
#   process, so a later stop could no longer find it. Here the port-hold check is made to fail
#   while the UI still listens.
def test_stop_keeps_the_record_of_a_ui_it_could_not_signal(monkeypatch):
    port = testroot.free_port()
    ui = _like_ui(LISTEN, port, ROOT)
    try:
        assert ui.stdout.readline().strip() == "ready"
        ident = run_control.identify(ui.pid)
        install.state_dir().mkdir(parents=True, exist_ok=True)
        install.service_path(port).write_text(json.dumps(
            {"version": 1, "pid": ui.pid, "port": port, "checkout": str(ROOT), "start": ident.start,
             "boot": ident.boot, "started_at": time.time()}), encoding="utf-8")
        assert install.running(port)["pid"] == ui.pid
        sent = _spy(monkeypatch)
        # The port-hold check fails even though the UI still listens and holds the port.
        monkeypatch.setattr(install, "_holds_port", lambda pid, p: False)
        assert install.stop(port, wait=0.3) is False
        assert sent == [], f"a process that failed its checks was signalled: {sent}"
        assert ui.poll() is None, "the UI was left running"
        assert install.service_path(port).exists(), "its record was deleted, orphaning the UI"
    finally:
        install.service_path(port).unlink(missing_ok=True)
        ui.kill()
        ui.wait()
        ui.stdout.close()


# Checks the stop after an interrupted setup: the UI it started and recorded (pid, start time,
#   boot id) ended before the stop, and a look-alike with its command line runs in the checkout.
#   The stop finds nothing running and sends no signal at all.
def test_stop_after_the_recorded_ui_ended_signals_nothing(monkeypatch):
    port = testroot.free_port()
    ui = _like_ui(LISTEN, port, ROOT)
    lookalike = _like_ui(IDLE, port, ROOT)
    try:
        assert ui.stdout.readline().strip() == "ready"
        ident = run_control.identify(ui.pid)
        install.state_dir().mkdir(parents=True, exist_ok=True)
        install.service_path(port).write_text(json.dumps(
            {"version": 1, "pid": ui.pid, "port": port, "checkout": str(ROOT), "start": ident.start,
             "boot": ident.boot, "started_at": time.time()}), encoding="utf-8")
        ui.kill()
        ui.wait()
        sent = _spy(monkeypatch)
        assert install.running(port) is None
        assert not install.stop(port, wait=0.3)
        assert setup_cli.cmd_stop(SimpleNamespace(port=port)) == 0
        assert sent == [], f"a signal was sent: {sent}"
        assert lookalike.poll() is None
    finally:
        install.service_path(port).unlink(missing_ok=True)
        for p in (ui, lookalike):
            p.kill()
            p.wait()
            p.stdout.close()


# Checks that the desktop app's earlier version of Haskap (its own folder, this same Haskap home)
#   is this Haskap's UI, so an upgrade finds and stops it rather than starting a second Haskap on
#   the next port; one serving another Haskap home from another folder is not.
@BY_FOLDER
def test_an_earlier_version_serving_this_haskap_home_is_this_haskaps(tmp_path, monkeypatch):
    home = tmp_path / "backend-data"
    home.mkdir()
    old_folder, other_folder = tmp_path / "native-0ld", tmp_path / "elsewhere"
    old_folder.mkdir()
    other_folder.mkdir()
    monkeypatch.setenv("HASKAP_HOME", str(home))
    port = testroot.free_port()
    earlier = _like_ui(LISTEN, port, old_folder, env={**os.environ, "HASKAP_HOME": str(home)})
    other = _like_ui(IDLE, port, other_folder, env={**os.environ, "HASKAP_HOME": str(tmp_path / "x")})
    try:
        assert earlier.stdout.readline().strip() == "ready"
        assert install.from_elsewhere(earlier.pid) and install.is_haskap_ui(earlier.pid, port)
        assert not install.from_elsewhere(other.pid) and not install.is_haskap_ui(other.pid, port)
        assert install.running(port)["pid"] == earlier.pid
        assert install.stop(port)
        assert earlier.wait(timeout=20) == -signal.SIGTERM
        assert other.poll() is None
    finally:
        for p in (earlier, other):
            p.kill()
            p.wait()
            p.stdout.close()

