# tests/subscriptions/test_account_slots.py
# Purpose: Checks plan session places per subscription account across processes on this
#   computer (harness.subscription.account_slots).
# Used by: pytest (scripts/run_tests.py collects it).
# A place held by a process that was killed is free at once (flock). Inside a sandbox the
# run's broker holds the place for it, and serves places only to its own run.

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

from harness.subscription import account_slots, broker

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
        os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=10)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    slot = account_slots.try_local("claude-code", 1)
    assert slot is not None, "the kernel released the killed holder's lock"
    slot.release()


# ------------------------------------------------------------------ inside a sandbox: the broker

# Function-scoped fixture: a run's Broker with its socket and key in the environment and
# one place per account; stopped and removed afterwards.
@pytest.fixture
def run_broker(monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="wfix11-", dir="/tmp"))
    b = broker.Broker(d / "p.sock", d, [], key="run-key", models=set())
    monkeypatch.setenv(broker.SOCKET_ENV, str(d / "p.sock"))
    monkeypatch.setenv(broker.KEY_ENV, "run-key")
    monkeypatch.setenv("HASKAP_PLAN_MAX_CONCURRENT", "1")
    try:
        yield b
    finally:
        b.stop()
        shutil.rmtree(d, ignore_errors=True)


# Polls cond every 20 ms until it is true or timeout seconds pass.
# Returns: The last result of cond.
def _until(cond, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# Checks that inside a sandbox the broker takes the place for the run, other runs see it
# taken, another account has its own, and the place is given back on release.
def test_the_runs_broker_holds_the_place_while_the_run_keeps_it(run_broker):
    held, _ = account_slots.try_take("glm-coding", 1, {"run_id": "run-inside"})
    assert held is not None and held.sock is not None, "taken by the broker, outside the sandbox"
    # The place is the account's on this computer: a run outside sees it taken.
    assert account_slots.try_local("glm-coding", 1) is None
    again, by = account_slots.try_take("glm-coding", 1, {"run_id": "run-other"})
    assert again is None and by == ["run-inside"]
    other, _ = account_slots.try_take("claude-code", 1)
    assert other is not None and other.sock is not None, "another account has its own"
    other.release()
    held.release()
    assert _until(lambda: (s := account_slots.try_local("glm-coding", 1)) is not None
                  and (s.release() or True)), "given back when the run lets go"


# Checks that the broker refuses a place request with the wrong run key.
def test_the_broker_serves_places_only_to_its_run(run_broker, monkeypatch):
    monkeypatch.setenv(broker.KEY_ENV, "not-the-run-key")
    import socket as so

    s = so.socket(so.AF_UNIX, so.SOCK_STREAM)
    s.connect(os.environ[broker.SOCKET_ENV])
    f = s.makefile("rw")
    f.write(json.dumps({"op": "slot", "key": "wrong", "provider": "glm-coding"}) + "\n")
    f.flush()
    assert json.loads(f.readline()) == {"held": False, "refused": True, "holders": []}
    s.close()
    assert account_slots.holders("glm-coding", 1) == []


# ------------------------------------------------------------------ waiting, on the record

