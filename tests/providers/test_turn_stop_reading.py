# tests/providers/test_turn_stop_reading.py
# Purpose: Checks how classify_turn_failure reads a Task Planner turn's end from
#   its process output.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The turn's process writes its stop (`HASKAP_TURN_STOP {...}`) as its last
# line, and only that line is read as a stop. A failure nothing recognises keeps
# the end of what the process said, redacted, with its exit status, so the
# record itself says what went wrong: a traceback's last line alone rarely does.

from __future__ import annotations

from types import SimpleNamespace

from harness.ui.server import classify_turn_failure

# A Kimi Code turn refused at its usage limit, as its process wrote it (recorded on the
# stand-ins, 2026-10-11).
REFUSED = (
    "None of the Task Planner's models could answer (kimi-code/kimi-for-coding: Plan usage "
    "limit reached). Change its models in Agent profiles, or try again later.\n"
    'HASKAP_TURN_STOP {"agent": "spec", "entries": [{"auth": false, "kind": "limit", "model": '
    '"kimi-code/kimi-for-coding", "outcome": "failed", "reason": "Plan usage limit reached", '
    '"reset_at": null, "route": "kimi-code", "route_kind": "subscription", "route_name": '
    '"Kimi Code"}], "plan": true, "reset_at": null, "stop": "plan_limit"}\n')
SESSION = SimpleNamespace(spec_model=None, mode="")


# A stop line read as the last line gives "plan_limit"; the same output followed
# by a traceback with exit 1 is read as "failed".
def test_a_stop_is_its_last_line_and_a_crash_after_one_is_still_a_crash():
    assert classify_turn_failure(4, REFUSED, SESSION, None)["failure"] == "plan_limit"
    # A crash (exit 1) whose output happens to hold a stop line is still a crash.
    crashed = REFUSED + "Traceback (most recent call last):\nRuntimeError: boom\n"
    assert classify_turn_failure(1, crashed, SESSION, None)["failure"] == "failed"


# An unrecognised failure keeps the output's end, prefixed "exit 1: ", with the
# traceback, the key redacted and at most 1900 characters.
def test_an_unrecognised_failure_keeps_the_end_of_what_was_said_redacted_with_its_exit():
    err = ("[10/11/26 22:39:54] INFO     Loaded 3 tools from spec\n"
           "Traceback (most recent call last):\n"
           '  File "x.py", line 1, in <module>\n'
           "    connect(key='sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789')\n"
           "BrokenThing: the record service went away\n")
    got = classify_turn_failure(1, err, SESSION, None)
    assert got["failure"] == "failed"
    assert got["detail"].startswith("exit 1: ")
    assert "BrokenThing: the record service went away" in got["detail"]
    assert "Traceback (most recent call last):" in got["detail"]
    assert "abcdefghijklmnopqrstuvwxyz0123456789" not in got["detail"]
    assert len(got["detail"]) <= 1900
