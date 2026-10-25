# tests/ui/test_activity_endings.py
# Purpose: Checks that Activity says a run's ending in the run's own state.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Only a success has the success mark; a stop, a failure, a block or a pause never does,
# and a stop is said in one row, not twice. The records are written by the real writers;
# no agent ran.

from __future__ import annotations

import pytest

from harness.record import events
from harness.ui import reader
from tests.support import audit_fixture as F


# Returns the (event, state) pairs of the live view's outcome and stopped rows.
def _endings(run) -> list[tuple[str, str]]:
    return [(x["event"], x["state"]) for x in reader.live_view(run)["timeline"]
            if x.get("event") in ("outcome", "stopped")]


# A run interrupted while its builder worked has one ending row, the outcome, in the
# stopped state.
def test_a_stopped_run_is_said_once_and_never_as_a_success(tmp_path):
    run = F.write(tmp_path / "runs" / "run-stop", F.run_start(), F.round_start(),
                  F.role_started(builder_id="builder-a"), F.outcome("interrupted"),
                  events.RunInterrupted(), F.run_end())
    assert _endings(run) == [("outcome", "stopped")]


# A run interrupted before any outcome keeps its own stopped row in the stopped state.
def test_a_stop_before_any_outcome_keeps_its_own_row_in_the_stopped_tone(tmp_path):
    run = F.write(tmp_path / "runs" / "run-early", F.run_start(), events.RunInterrupted(),
                  F.run_end())
    assert _endings(run) == [("stopped", "stopped")]


# Each outcome status gives its ending row its own state: done, blocked, failed, paused
# or warning.
@pytest.mark.parametrize(("status", "state"), [
    ("awaiting_approval", "done"), ("no_change_needed", "done"),
    ("escalated_gate", "blocked"), ("escalated_round_cap", "blocked"),
    ("budget_exceeded", "blocked"), ("run_failed", "failed"), ("agent_failed", "failed"),
    ("paused_budget", "paused"), ("escalated_deadline", "paused"), ("target_unmet", "warning"),
])
def test_each_ending_has_its_own_state(tmp_path, status, state):
    run = F.write(tmp_path / "runs" / f"run-{status.replace('_', '-')}", F.run_start(),
                  F.outcome(status), F.run_end())
    assert _endings(run) == [("outcome", state)]


# A round not begun on its expected cost (round_admission not admitted, then the budget
# stop pipeline._admit_round raises): nothing was sent, so Activity says a pause before
# sending with both amounts, in the paused state, never a failed spending limit; in stop
# mode (budget_exceeded) it is a stop, still not a failure.
@pytest.mark.parametrize(("status", "state", "word"), [
    ("paused_budget", "paused", "Paused"), ("budget_exceeded", "stopped", "Stopped")])
def test_a_round_not_begun_on_its_cost_is_a_pause_before_sending(tmp_path, status, state, word):
    run = _admission_run(tmp_path / "runs", f"run-adm-{state}", status)
    [row] = [x for x in reader.live_view(run)["timeline"] if x.get("event") == "budget"]
    assert row["state"] == state, row
    assert row["said"] == (f"{word} before sending: the next round's expected cost ($0.42) "
                           "is more than what is left ($0.30)")


# Writes a run whose round 1 was not admitted ($0.42 expected, $0.30 left) and which then
# ended with `status`, as pipeline._admit_round records it. Returns: the run directory.
def _admission_run(root, run_id: str, status: str):
    return F.write(root / run_id, F.run_start(), F.round_start(),
                   events.RoundAdmission(ticket_id="T-1", round=1, estimate_usd=0.42,
                                         basis="the most expensive completed round", left_usd=0.3,
                                         admitted=False),
                   events.BudgetExceeded(ticket_id="T-1", round=1, stage="build",
                                         detail="round 1 is expected to cost $0.42"),
                   F.outcome(status), F.run_end())


# In Chrome (desktop and phone), that Activity row says the pause before sending with both
# amounts, with the paused mark and no Failed or Problem tag.
@pytest.mark.browser
@pytest.mark.parametrize("size", [(1280, 900), (390, 844)], ids=["desktop", "phone"])
def test_activity_says_the_pause_before_sending_in_chrome(ui, tmp_path, size):
    from pathlib import Path

    from tests.support import signin
    from tests.support.browser import CHROME, Page
    from tests.support.shots import shots_folder

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    run = _admission_run(Path(ui["state"].runs_root), "run-adm-chrome", "paused_budget")
    page = Page(tmp_path / "chrome", *size)
    try:
        signin.open_signed_in(page, ui, f"/#run/{run.name}/activity")
        page.js("await until(() => [...document.querySelectorAll('li.tl')].some(li => /before sending/.test(li.textContent)), 30000);"
                " return 1")
        row = page.js("""const li = [...document.querySelectorAll('li.tl')].find(x => /before sending/.test(x.textContent));
            li.scrollIntoView({block: 'center'});
            return {text: li.textContent, st: li.dataset.st, problem: li.dataset.problem,
                    tags: [...li.querySelectorAll('.tl-tag')].map(t => t.textContent)}""")
        shots = shots_folder("activity-endings")
        if shots.name:
            shots.mkdir(parents=True, exist_ok=True)
            page.shot(shots / f"paused-before-sending-{size[0]}-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert ("Paused before sending: the next round's expected cost ($0.42) is more than what is "
            "left ($0.30)") in row["text"], row
    assert row["st"] == "paused" and row["problem"] == "false", row
    assert not [t for t in row["tags"] if t in ("Failed", "Problem")], row
