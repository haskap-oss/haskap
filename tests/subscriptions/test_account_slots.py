# tests/subscriptions/test_account_slots.py
# Purpose: Checks how many steps may work on one subscription account at once on this computer
#   (harness.subscription.account_slots): the places are held across processes, 4 unless the
#   person or HASKAP_PLAN_MAX_CONCURRENT says otherwise; a run waits for its turn, goes on as
#   soon as one is free or the number is raised, and leaves when it is stopped; a web search
#   never waits for a run's place; a team's member works on its leader's place when no other is
#   free; Settings shows and saves the number.
# Used by: pytest (scripts/run_tests.py collects it).
# A place held by a process that was killed is free at once (flock), and a place taken is
# the account's until it is given back.

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.runtime import private_json
from harness.subscription import account_slots

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

ROOT = Path(__file__).resolve().parents[2]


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
            from harness.platform.windows import windows_process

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


# ------------------------------------------------------------------ the number

@pytest.fixture
def config(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    folder.mkdir()
    monkeypatch.setattr(private_json, "config_dir", lambda: folder)
    monkeypatch.delenv("HASKAP_PLAN_MAX_CONCURRENT", raising=False)
    return folder


def test_four_steps_unless_the_person_or_the_environment_says_otherwise(config, monkeypatch):
    assert account_slots.cap() == 4
    (config / "run-requests.json").write_text('{"version": 1, "planning": 80}')
    assert account_slots.save(7)["settings"] == {"value": 7, "min": 1, "max": 16, "default": 4,
                                                 "fixed": False}
    assert json.loads((config / "run-requests.json").read_text())["planning"] == 80
    for bad in (0, 17, 2.5, "3", True, None):
        assert not account_slots.save(bad)["ok"]
    assert account_slots.cap() == 7
    monkeypatch.setenv("HASKAP_PLAN_MAX_CONCURRENT", "2")
    assert account_slots.cap() == 2 and account_slots.view()["fixed"]
    monkeypatch.delenv("HASKAP_PLAN_MAX_CONCURRENT")
    (config / "run-requests.json").write_text('{"plan_steps": "many"}')
    assert account_slots.cap() == 4


# How many places are in use, read without taking one; a holder that crashed left its name in a file
# whose place is free again, so it is not counted.
def test_the_places_in_use_are_counted(config, tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    assert account_slots.in_use("claude-code") == 0
    one = account_slots.try_take("claude-code", 4)[0]
    two = account_slots.try_take("claude-code", 4)[0]
    assert account_slots.in_use("claude-code") == 2 and account_slots.in_use("chatgpt") == 0
    account_slots._files("claude-code", 4)[3].write_text(json.dumps({"pid": 2 ** 22 + 1}))
    account_slots._files("claude-code", 4)[2].write_text("not json")
    assert account_slots.in_use("claude-code") == 2
    one.release()
    assert account_slots.in_use("claude-code") == 1
    two.release()


# ------------------------------------------------------------------ a run's turn

# Starts wait_for in a thread. Returns: (what it got, in a list once it has it; what it waits for).
def _asks(providers, **more):
    got, waits = [], []
    t = threading.Thread(target=lambda: got.append(account_slots.wait_for(
        providers, {}, waiting=waits.append, **more)), daemon=True)
    t.start()
    return t, got, waits


def _until(what) -> None:
    end = time.monotonic() + 10
    while not what():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


@pytest.fixture
def quick(config, monkeypatch):
    monkeypatch.setattr(account_slots, "POLL_SECONDS", 0.02)


def test_a_run_waits_for_its_turn_and_goes_on_when_one_ends(quick):
    account_slots.save(1)
    first = account_slots.wait_for(["claude-code"], {})
    t, got, waits = _asks(["claude-code"])
    _until(lambda: waits == ["claude-code"])
    other = account_slots.wait_for(["chatgpt"], {})     # another plan has places of its own
    search, _ = account_slots.try_take("claude-code", 1, kind=account_slots.SEARCH)
    assert other and search is not None and not got
    account_slots.release(first)
    t.join(10)
    assert list(got[0]) == ["claude-code"] and waits == ["claude-code"]
    for places in (got[0], other):
        account_slots.release(places)
    search.release()


def test_raising_the_number_lets_a_waiting_run_go_on(quick):
    account_slots.save(1)
    first = account_slots.wait_for(["claude-code"], {})
    t, got, waits = _asks(["claude-code"])
    _until(lambda: waits)
    account_slots.save(2)
    t.join(10)
    assert got[0]
    account_slots.release(first)
    account_slots.release(got[0])


def test_a_stopped_run_leaves_and_a_held_one_takes_no_place(quick):
    account_slots.save(1)
    first = account_slots.wait_for(["claude-code"], {})
    stopped, held = threading.Event(), threading.Event()
    t, got, waits = _asks(["claude-code", "chatgpt"], stop=stopped.is_set)
    _until(lambda: waits)
    stopped.set()
    t.join(10)
    assert got == [None]
    both = account_slots.wait_for(["chatgpt"], {})      # what it had taken is given back
    account_slots.release(both)
    account_slots.release(first)
    held.set()
    t, got, waits = _asks(["claude-code"], paused=held.is_set)
    time.sleep(0.2)
    assert not got and not waits
    held.clear()
    t.join(10)
    account_slots.release(got[0])


def test_a_member_works_on_its_leaders_place_when_no_other_is_free(quick):
    account_slots.save(1)
    loan = account_slots.Loan()
    leader = account_slots.wait_for(["claude-code"], {})
    loan.offer(leader)
    one = account_slots.wait_for(["claude-code"], {}, loan=loan)
    t, got, waits = _asks(["claude-code"], loan=loan)   # one member at a time
    _until(lambda: waits)
    account_slots.release(one)
    t.join(10)
    assert got[0]
    stranger, _ = account_slots.try_take("claude-code", 1)
    assert stranger is None                              # the leader's place is still its own
    account_slots.release(got[0])
    account_slots.release(leader)


def test_settings_shows_and_saves_it(config):
    from harness.ui import entries_routes

    class Handler:
        sandboxed = False

        def _caller(self):
            return self

        def _json(self, status, body):
            self.answer = (status, body)

    h = Handler()
    assert entries_routes._save_plan_steps(h, {"value": 6}) == (200, {
        "ok": True, "settings": account_slots.view()})
    assert account_slots.cap() == 6
    status, out = entries_routes._save_plan_steps(h, {"value": 99})
    assert status == 422 and "1 to 16" in out["error"]
    assert entries_routes._save_plan_steps(h, {})[0] == 400
    h.sandboxed = True
    assert entries_routes._save_plan_steps(h, {"value": 1})[0] == 403
