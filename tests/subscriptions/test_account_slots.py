# tests/subscriptions/test_account_slots.py
# Purpose: Checks plan session places per subscription account across processes on this
#   computer (harness.subscription.account_slots).
# Used by: pytest (scripts/run_tests.py collects it).
# A place held by a process that was killed is free at once (flock), and a place taken is
# the account's until it is given back.

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

from harness.subscription import account_slots

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
GLM = "glm-coding/glm-5.3"
DELAY = 0.8


# ------------------------------------------------------------------ the scheduler


# ------------------------------------------------------------------ across processes


# Checks that a place held by a process killed with SIGKILL is free at once.
def test_a_place_held_by_a_killed_process_is_free_at_once():
    code = ("from harness.subscription import account_slots as a\n"
            "s = a.try_local('claude-code', 1, {'run_id': 'run-crashed'})\n"
            "print('held' if s else 'busy', flush=True)\n"
            "import time; time.sleep(120)\n")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PYTHONPATH": str(ROOT)})
    try:
        assert p.stdout.readline().strip() == "held"
        assert account_slots.try_local("claude-code", 1) is None
        assert account_slots.holders("claude-code", 1) == ["run-crashed"]
        if sys.platform == "win32":
            # (A virtual environment's python.exe there is a launcher that runs the interpreter
            # as its child, which holds the lock: the holder's whole tree is ended at once.)
            from harness.runtime import windows_process

            windows_process.end_tree(int(p._handle))
        else:
            os.kill(p.pid, SIGKILL)
        p.wait(timeout=10)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    slot = account_slots.try_local("claude-code", 1)
    assert slot is not None, "the kernel released the killed holder's lock"
    slot.release()


# Checks that try_take holds the account's place for a run, other runs see it taken with
# who holds it, another account has its own, and the place is given back on release.
def test_a_place_taken_is_the_accounts_until_released():
    held, _ = account_slots.try_take("glm-coding", 1, {"run_id": "run-one"})
    assert held is not None
    assert account_slots.try_local("glm-coding", 1) is None
    again, by = account_slots.try_take("glm-coding", 1, {"run_id": "run-other"})
    assert again is None and by == ["run-one"]
    other, _ = account_slots.try_take("claude-code", 1)
    assert other is not None, "another account has its own"
    other.release()
    held.release()
    slot = account_slots.try_local("glm-coding", 1)
    assert slot is not None, "given back when the run lets go"
    slot.release()


# ------------------------------------------------------------------ waiting, on the record

