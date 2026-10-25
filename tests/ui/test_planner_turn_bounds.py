# tests/ui/test_planner_turn_bounds.py
# Purpose: Checks that the Task Planner's turn is bounded and can be stopped from the
#   page.
# Used by: pytest (scripts/run_tests.py collects it); listed in the pre-live test index
#   (tests/support/prelive.py).
#
# On the real UI server with its real sandboxed turn and the pinned Claude Code against
# the stand-in Anthropic (tests/support/planner_world.py).
# HASKAP_PLANNER_MAX_CALLS: one message makes at most that many Task Planner calls, even
# while the planner still has a next move (a drafted task the task check sent back), and
# the turn ends saying so.
# Stop on the running turn, pressed in headless Chrome (Enter on the composer's
# control): one stop request and the arrow back; the turn's process and Claude Code
# under it end, the stand-in receives nothing more, the turn is recorded as stopped, and
# what the turn saved before is kept.
# The control's look and keys are checked in tests/ui/test_composer_stop.py.

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import phone_layout, signin
from tests.support import planner_world as pw
from tests.support.browser import CHROME
from tests.support.claude_standin import needs_claude_code
from tests.support.planner_world import (
    api,
    audit_of,
    open_conversation,
    plan_ui_factory,
    settle,
)

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.toolchain, needs_claude_code(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# A task the check sends back: it names a file the repository does not have.
REJECTED = {**pw.TICKET, "expected_files": ["src/does_not_exist.py"]}


# Factory fixture from planner_world.plan_ui_factory: plan_ui_for(route) starts the real
# UI on that plan; each UI is stopped afterwards.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Makes the stand-in planner draft a task the check rejects (it names a missing file)
# every time it is asked.
def _always_rejected(monkeypatch) -> None:
    monkeypatch.setattr(pw, "spec_fields", lambda transcript: {
        "ready": True, "reply": "Ticket ready.", "ticket": REJECTED, "setup": pw.SETUP,
        "notes": "", "refusal": ""})


# Returns the plan_call audit events of every run the conversation view lists.
def _plan_calls(ui, view) -> list[dict]:
    return [e for run_id in view["run_ids"] for e in audit_of(ui, run_id)
            if e["event"] == "plan_call"]


# With HASKAP_PLANNER_MAX_CALLS set to 1 or 2, one message makes exactly that many
# planner calls, the turn fails with call_limit naming the setting, and nothing more
# reaches the provider.
@pytest.mark.parametrize("calls", [1, 2])
def test_one_message_makes_at_most_the_set_number_of_planner_calls_and_says_so(
        plan_ui_for, monkeypatch, calls):
    monkeypatch.setenv("HASKAP_PLANNER_MAX_CALLS", str(calls))
    _always_rejected(monkeypatch)
    ui, plan = plan_ui_for("claude-code")
    sid = open_conversation(ui)
    view = settle(ui, sid)
    made = _plan_calls(ui, view)
    assert len(made) == calls, "exactly the set number of Task Planner calls"
    asked = [r for r in plan.requests() if r["schema"]]
    assert len(asked) == calls, "and as many requests for its answer reached the provider"
    # The planner still had a next move; the turn ended on the bound, saying so.
    turn = view["turn"]
    assert view["needs_agent"] is True and view["problems"]
    assert (turn["state"], turn["failure"]) == ("failed", "call_limit"), turn
    assert f"HASKAP_PLANNER_MAX_CALLS={calls}" in turn["error"]
    # Nothing more is sent after the turn ended.
    sent = len(plan.requests())
    time.sleep(2)
    assert len(plan.requests()) == sent


# Returns the pids of this test's turn processes still running (spec-turn, claude or
# bwrap, not zombies), found by the test's tmp directory in their environment wherever
# they were re-parented.
def _left(ui) -> list[int]:
    me, tmp = os.getpid(), str(ui["tmp"])
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(
                errors="replace")
            env = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if state != "Z" and tmp in env and ("spec-turn" in argv or "claude" in argv
                                            or "bwrap" in argv):
            out.append(int(pid))
    return out


# Stop pressed with Enter on the focused control while the second call hangs at the
# provider: one stop request, Send back with focus kept, the turn interrupted and its
# processes gone, nothing more sent, and the first call's work kept.
# A second stop request through the API then answers 409 not_running.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_stop_ends_the_running_turn_and_its_runtime_and_keeps_what_was_saved(
        plan_ui_for, monkeypatch, tmp_path):
    from tests.support.browser import Page

    monkeypatch.setenv("HASKAP_PLANNER_MAX_CALLS", "2")
    _always_rejected(monkeypatch)
    ui, plan = plan_ui_for("claude-code")
    answer = plan.world.reply

    # Stand-in provider reply: hangs once two schema requests have arrived, otherwise
    # answers as usual.
    def first_then_hang(body, n):
        if len([r for r in plan.requests() if r["schema"]]) >= 2:
            return {"hang": True}
        return answer(body, n)

    plan.world.reply = first_then_hang
    state, stops = ui["state"], []
    real_stop = state.stop_turn
    monkeypatch.setattr(state, "stop_turn", lambda sid: stops.append(sid) or real_stop(sid))
    sid = open_conversation(ui)
    deadline = time.monotonic() + 180
    while plan.world.hanging == 0 and time.monotonic() < deadline:
        time.sleep(0.2)
    assert plan.world.hanging == 1, "the second call is waiting on the provider"
    assert _left(ui), "the turn is running"
    sent = len(plan.world.messages)

    page = Page(tmp_path / "chrome", 1440, 900)
    try:
        signin.open_signed_in(page, ui, f"/#session/{sid}")
        page.js("await until(() => document.getElementById('send') && document.getElementById('send').dataset.mode === 'stop', 30000);"
                " document.getElementById('send').focus(); return 1", timeout=60)
        phone_layout.at_phone(page, "a working turn", ("#send",), restore=(1440, 900))
        page.js("document.getElementById('send').focus(); return 1")
        page.press("Enter")
        page.js("await until(() => document.getElementById('send').dataset.mode !== 'stop', 5000); return 1")
        page.press("Enter")                       # pressed again while stopping: nothing more is sent
        page.js("await until(() => document.getElementById('send').dataset.mode === 'send', 60000); return 1",
                timeout=90)
        stopped = page.js("""const b = document.getElementById('send');
            return {mode: b.dataset.mode, name: b.getAttribute('aria-label'), focused: document.activeElement === b}""")
        phone_layout.at_phone(page, "a stopped turn", ("#send",), restore=(1440, 900))
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert stops == [sid], "one stop request"
    assert stopped == {"mode": "send", "name": "Send", "focused": True}, stopped
    view = settle(ui, sid, timeout=60)
    turn = view["turn"]
    assert (turn["state"], turn["failure"]) == ("interrupted", "stopped"), turn
    deadline = time.monotonic() + 30
    while _left(ui) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert _left(ui) == [], "the turn's process and Claude Code are gone"
    time.sleep(3)
    assert len(plan.world.messages) == sent, "nothing more reached the provider"
    # What the first call saved is kept: the task check's answer to its draft.
    assert [t["who"] for t in view["turns"]][:2] == ["human", "system"], view["turns"]
    assert view["problems"]
    # And the stop is answered once: nothing is running now.
    status, again = api(ui, "POST", f"/api/session/{sid}/stop", {})
    assert status == 409 and again["kind"] == "not_running"
