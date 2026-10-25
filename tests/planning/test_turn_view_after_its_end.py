# tests/planning/test_turn_view_after_its_end.py
# Purpose: Checks that a conversation read overlapping the end of its turn shows the ending the
#   turn recorded (a plan limit), not a judgement made from the turn's child record.
# Used by: pytest (scripts/run_tests.py collects it).
# A page's read loads the session (the turn still recorded as running) and then asks whether this
# process still runs the turn. The turn's thread records how the turn ended (a plan limit,
# classified from the child's stop) and then stops. Here a read is held between those two steps,
# with the turn thread joined first, on the real UI server with the stand-in plan providers
# (tests/support/planner_world.py) for Claude Code and Kimi Code.

from __future__ import annotations

import threading
import time

import pytest

from harness.runtime import confine, sandbox
from harness.ui import server
from tests.support.claude_standin import needs_claude_code
from tests.support.planner_world import open_conversation, plan_ui_factory, settle

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.toolchain,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Provides plan_ui_for(route): the real UI server on that plan's stand-in, stopped after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Patches UIState so that, once armed, the first read that loads the turn as running with its run
# already named waits until the turn's child has returned and the turn's thread has recorded the
# ending and stopped; the turn's thread records only after such a read has loaded.
# Returns: (armed, held): the event that arms the hold and the list of held session ids.
# Side effects: monkeypatches UIState.run_spec_turn and UIState.session_view.
def _turn_ends_during_a_read(monkeypatch):
    armed, returned, reading = threading.Event(), threading.Event(), threading.Event()
    held: list[str] = []
    real_run, real_view = server.UIState.run_spec_turn, server.UIState.session_view

    # Runs the real turn child, then keeps the turn's thread from recording until a read has loaded.
    def run_spec_turn(self, sid, **kw):
        out = real_run(self, sid, **kw)
        returned.set()
        reading.wait(60)
        return out

    # Holds the first armed read of a running, named turn until the turn has ended, then renders it.
    def session_view(self, session):
        sid = session.session_id
        op = session.operation or {}
        # A read that loaded the turn running, with its run already named
        # (the child names it in the session when it starts).
        if armed.is_set() and not held and op.get("state") == "running" \
                and len(session.run_ids) > int(op.get("run_index") or 0):
            held.append(sid)
            returned.wait(60)
            reading.set()
            with self._lock:
                t = self._turns.get(sid)
            if t is not None:
                t.join(60)
        return real_view(self, session)

    monkeypatch.setattr(server.UIState, "run_spec_turn", run_spec_turn)
    monkeypatch.setattr(server.UIState, "session_view", session_view)
    return armed, held


# A plan limit recorded while a page read is in progress shows as the turn's failure ("failed",
# "plan_limit") on the turn's route, for Claude Code (with a reset time) and Kimi Code (none).
@pytest.mark.parametrize("route", [pytest.param("claude-code", marks=needs_claude_code()),
                                   "kimi-code"])
def test_a_limit_recorded_while_the_page_reads_is_the_turns_failure(plan_ui_for, monkeypatch,
                                                                    route):
    ui, plan = plan_ui_for(route)
    plan.limit(time.time() + 7200 if route != "kimi-code" else None)
    armed, held = _turn_ends_during_a_read(monkeypatch)
    sid = open_conversation(ui)
    armed.set()
    t = settle(ui, sid)["turn"]
    assert held, "a read met the turn's end"
    assert (t["state"], t["failure"]) == ("failed", "plan_limit"), t
    assert t["route"] == route
