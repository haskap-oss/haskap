# tests/ui/test_run_starting_state.py
# Purpose: Checks that a run in its first seconds (its folder made, no host/live.json or
#   host/status.json yet) reads as "starting" while the process started for it lives, not as
#   "interrupted" (a red mark in the sidebar), and as "interrupted" once that process is gone.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys

from harness.ui import host_runs


def _young_run(tmp_path, run_id="host-20261123-111106-ed783e"):
    folder = tmp_path / run_id
    (folder / "host").mkdir(parents=True)
    (folder / "host" / "run.json").write_text(json.dumps({"goal": "g", "started": "2026-11-23"}), encoding="utf-8")
    return folder


def test_a_run_whose_process_lives_is_starting_then_interrupted_when_it_is_gone(tmp_path, monkeypatch):
    folder = _young_run(tmp_path)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        monkeypatch.setitem(host_runs._PROCS, folder.name, (proc, "start"))
        assert host_runs._describe(folder)["state"] == "starting"
    finally:
        proc.kill()
        proc.wait()
    assert host_runs._describe(folder)["state"] == "interrupted"


def test_a_run_with_a_status_is_never_called_starting(tmp_path, monkeypatch):
    folder = _young_run(tmp_path)
    (folder / "host" / "status.json").write_text(json.dumps({"status": "ended", "outcome": "x"}), encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        monkeypatch.setitem(host_runs._PROCS, folder.name, (proc, "start"))
        assert host_runs._describe(folder)["state"] == "ended"
    finally:
        proc.kill()
        proc.wait()
