# tests/subscriptions/test_claude_signin_reading_order.py
# Purpose: Checks that overlapping readings of Claude Code's sign-in state keep the
#   newest reading.
# Used by: pytest (scripts/run_tests.py collects it).
# Each drawing of the provider card asks signin/status, and a sign-out asks too. A
# reading begun before a change (an API key helper removed from Claude Code's settings)
# can end after a reading begun after it; the record must not take the older answer.
# Claude Code's auth status is a stand-in function here; no binary runs.

from __future__ import annotations

import threading

from harness.subscription import claude_code as cc
from harness.subscription import claude_signin as si

HELPER = {"loggedIn": True, "authMethod": "api_key_helper", "apiKeySource": "apiKeyHelper"}
OUT = {"loggedIn": False}


# Runs two si.status readings that overlap: the one that gets first begins, the one that
# gets second begins and ends, then the first ends.
# Errors: AssertionError when a thread does not start or finish within 10 seconds.
def _overlapping(monkeypatch, first: dict, second: dict) -> None:
    gate, started = threading.Event(), threading.Event()
    answers = iter([first, second])

    # Stand-in for cc.auth_status: returns the next answer; the first one blocks until
    # released.
    def auth_status():
        mine = next(answers)
        if mine is first:
            started.set()
            assert gate.wait(10)
        return dict(mine)

    monkeypatch.setattr(cc, "auth_status", auth_status)
    slow = threading.Thread(target=si.status)
    slow.start()
    assert started.wait(10)
    si.status()
    gate.set()
    slow.join(10)
    assert not slow.is_alive()


# Checks that an older "helper present" reading ending last does not restore the account
# record.
def test_a_reading_begun_before_the_helper_was_removed_does_not_bring_it_back(monkeypatch):
    si._save_account({"version": 1, "state": "other_method", "auth_method": "api_key_helper"})
    _overlapping(monkeypatch, HELPER, OUT)
    assert si.account() is None


# Checks that an older "signed out" reading ending last does not clear the helper
# record.
def test_a_reading_begun_before_a_helper_was_added_does_not_hide_it(monkeypatch):
    si._save_account(None)
    _overlapping(monkeypatch, OUT, HELPER)
    rec = si.account()
    assert rec is not None and rec["state"] == "other_method", rec


# Checks that sequential readings each update the account record.
def test_readings_one_after_another_each_take_effect(monkeypatch):
    answers = iter([HELPER, OUT, HELPER])
    monkeypatch.setattr(cc, "auth_status", lambda: dict(next(answers)))
    si.status()
    assert si.account()["state"] == "other_method"
    si.status()
    assert si.account() is None
    si.status()
    assert si.account()["state"] == "other_method"
