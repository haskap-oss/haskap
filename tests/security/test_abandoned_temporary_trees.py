# tests/security/test_abandoned_temporary_trees.py
# Purpose: Checks that tmp_sweep removes the private /tmp a killed supervisor's
#   sandbox left behind, and only directories whose recorded owner is gone.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A supervisor killed mid-run leaves its sandbox's private /tmp (the candidate
# copies its checks ran in); the next sandbox's start sweeps it
# (harness.runtime.tmp_sweep.sweep). A directory with a live owner, or with no
# owner file, is kept. Real bubblewrap and a real SIGKILL.

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from harness.runtime import tmp_sweep

ROOT = Path(__file__).resolve().parents[2]

SUPERVISOR = """
import sys
from pathlib import Path
from harness.runtime import sandbox
sandbox.run_supervised(["/bin/sh", "-c", "mkdir -p /tmp/haskap-acceptance-x/tree && "
                        "echo copy > /tmp/haskap-acceptance-x/tree/f && echo ready > /tmp/ready && "
                        "exec sleep 600"], sandbox.Binds(), cwd=Path(sys.argv[1]))
"""


# Lists the sandbox private /tmp directories (haskap-sandbox-*) under base.
def _private_tmps(base: Path) -> list[Path]:
    return [p for p in base.iterdir() if p.name.startswith("haskap-sandbox-") and p.is_dir()]


# Runs the kill-and-sweep scenario in a short temporary base directory under
# /tmp, removed afterwards.
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="no bubblewrap here")
def test_a_killed_supervisors_private_tmp_is_removed_by_the_next_sandbox(tmp_path):
    # Short: the sandbox's socket lives in its private /tmp (AF_UNIX limit).
    base = Path(tempfile.mkdtemp(prefix="hsw-", dir="/tmp"))
    try:
        _killed_and_swept(base, tmp_path)
    finally:
        shutil.rmtree(base, ignore_errors=True)


# Starts a supervised sandbox with TMPDIR=base, waits until it wrote into its
# private /tmp, kills its process group with SIGKILL and asserts that sweep
# removes that directory, its owner file and its companion files, while a
# directory claimed by this live process and one with no owner file stay.
def _killed_and_swept(base: Path, tmp_path: Path) -> None:
    env = {**os.environ, "TMPDIR": str(base)}
    # Its working directory outside /tmp, which is the private one inside.
    log = tmp_path / "supervisor.log"
    with log.open("w") as out:
        sup = subprocess.Popen([sys.executable, "-c", SUPERVISOR, str(ROOT)], cwd=ROOT, env=env,
                               stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not any(
                (p / "ready").exists() for p in _private_tmps(base)):
            time.sleep(0.1)
        left = _private_tmps(base)
        assert len(left) == 1 and (left[0] / "haskap-acceptance-x" / "tree" / "f").exists(), (
            log.read_text()[-2000:])
        # Killed: no `finally` runs, as with the OOM killer or a power cut.
        os.killpg(sup.pid, signal.SIGKILL)
        sup.wait(timeout=10)
    finally:
        if sup.poll() is None:
            os.killpg(sup.pid, signal.SIGKILL)
    time.sleep(0.5)
    assert left[0].exists(), "the killed supervisor's copy is still there before the sweep"
    # Another live process's directory, and one with no owner file: kept.
    live = base / "haskap-app-live"
    live.mkdir()
    tmp_sweep.claim(live)
    unknown = base / "haskap-sandbox-unknown"
    unknown.mkdir()

    gone = tmp_sweep.sweep(base)

    assert gone == [str(left[0])]
    assert not left[0].exists() and not Path(str(left[0]) + tmp_sweep.SUFFIX).exists()
    # And what its sandbox made beside it: the empty file, its passwd and group.
    assert not [p.name for p in base.iterdir() if p.name.startswith(left[0].name)]
    assert live.exists() and unknown.exists()


# An owner file naming this process's pid with another start time means the pid
# was reused: the owner is gone and sweep removes the directory.
def test_a_reused_pid_does_not_keep_an_abandoned_tree(tmp_path):
    d = tmp_path / "haskap-app-old"
    d.mkdir()
    (Path(str(d) + tmp_sweep.SUFFIX)).write_text(json.dumps({"pid": os.getpid(), "start": "1"}))
    assert tmp_sweep.sweep(tmp_path) == [str(d)]
