# tests/review_gate/test_the_record_is_the_result.py
# Purpose: Checks that the audit log's account of how a ticket ended matches what
#   run_ticket returned (status, rounds, escalation reason and detail), that one
#   constructor (`conclude` in harness/pipeline.py) writes the outcome, and that the
#   two ticket origins are recorded as an origin, not as skipped stages.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The structural tests read harness/pipeline.py and harness/cli.py as source text and
# as ASTs.

from __future__ import annotations

import ast
import asyncio
import re
from pathlib import Path

import pytest

from harness.models import Ticket, Verdict
from harness.pipeline import run_ticket
from harness.record.audit import AuditLog
from tests.execution.test_pipeline import _approaches, _stages

ROOT = Path(__file__).resolve().parents[2]


# Returns the last ticket_outcome entry in `audit`.
# Errors: AssertionError when there is none.
def _last_outcome_event(audit: AuditLog) -> dict:
    events = [e for e in audit.entries() if e.get("event") == "ticket_outcome"]
    assert events, "the run ended without recording a ticket_outcome"
    return events[-1]


# Terminal statuses the stand-in stages drive `run_ticket` to, with how.
PATHS = [
    pytest.param({"synth_action": "revise", "verdict": Verdict.BLOCK}, True,
                 "escalated_round_cap", id="round-cap"),
    pytest.param({"synth_action": "select"}, True, "ready_for_pr",
                 id="ready"),
    # Every check passed but approval was not given before the run: the run
    # ends waiting for a person, which is a recorded outcome like any other.
    pytest.param({"synth_action": "select"}, False, "awaiting_approval",
                 id="awaiting-approval"),
    # A `select` naming a branch the reviewers blocked is refused before the
    # gate and becomes a `revise`, so this runs to the cap by a different
    # route from the first case.
    pytest.param({"synth_action": "select", "verdict": Verdict.BLOCK}, True,
                 "escalated_round_cap", id="selection-refused"),
]


# Checks, on every terminal path the stand-in stages reach, that the recorded status, rounds and
# ticket id equal the returned outcome's, and that the escalated event (if any) records the same
# reason, detail and rounds.
@pytest.mark.parametrize("stage_kw,approved,expected", PATHS)
def test_the_recorded_outcome_is_the_returned_outcome(config, ticket, tmp_path,
                                                      stage_kw, approved, expected):
    stages, _ = _stages(**stage_kw)
    audit = AuditLog(tmp_path, "run-test")
    if expected == "ready_for_pr":
        # Ready needs every criterion shown by recorded evidence, not by the stub
        # reviewers' accounts: here the suite the harness ran.
        ticket = ticket.model_copy(update={"acceptance_criteria": ("The test suite passes.",)})
    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=approved))
    assert outcome.status == expected, "the fixture did not reach the path it names"

    recorded = _last_outcome_event(audit)
    assert recorded["status"] == outcome.status
    assert recorded["rounds_used"] == outcome.rounds_used
    assert recorded["ticket_id"] == outcome.ticket_id

    # An escalated outcome records an escalated event with the same reason, detail and rounds; a
    # non-escalated one records none (merged in from test_the_recorded_reason_is_the_outcomes_reason
    # so each terminal path runs run_ticket once rather than twice).
    escalated = [e for e in audit.entries() if e.get("event") == "escalated"]
    if outcome.status.startswith("escalated_"):
        assert outcome.escalated is not None
        assert escalated, "an escalated outcome recorded no escalated event"
        assert escalated[-1]["reason"] == outcome.escalated.reason
        assert escalated[-1]["detail"] == outcome.escalated.detail
        assert escalated[-1]["rounds"] == outcome.rounds_used
    else:
        assert outcome.escalated is None
        assert not escalated, "a non-escalated outcome recorded an escalation"


# Checks that an invalid ticket, which ends before any round, records ticket_invalid
# with 0 rounds as it returns.
def test_a_malformed_ticket_records_what_it_returns(config, tmp_path):
    stages, _ = _stages()
    bad = Ticket(id="T-bad", problem="x", expected_files=("nope.py",),
                 definition_of_done="")
    audit = AuditLog(tmp_path, "run-test")
    outcome = asyncio.run(run_ticket(
        ticket=bad, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=True))
    assert outcome.status == "ticket_invalid"
    recorded = _last_outcome_event(audit)
    assert (recorded["status"], recorded["rounds_used"]) == (outcome.status, 0)


# Checks that the escalated event is written just before the ticket_outcome, so a
# reader pairing the last of each does not pair it with the next ticket.
def test_the_cause_is_recorded_before_the_outcome(config, ticket, tmp_path):
    stages, _ = _stages(synth_action="revise", verdict=Verdict.BLOCK)
    audit = AuditLog(tmp_path, "run-test")
    asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                           stages=stages, audit=audit, human_approved=True))
    kinds = [e["event"] for e in audit.entries()
             if e["event"] in ("escalated", "budget_exceeded", "ticket_outcome")]
    assert kinds[-2:] == ["escalated", "ticket_outcome"], kinds


# Checks that TicketOutcome validates its cause against its status when it is built:
# which escalation reasons each status allows, and that only budget_exceeded, paused_budget and paused_limit carry a
# BudgetStop and nothing else does.
def test_an_outcome_refuses_a_cause_that_does_not_fit_its_status():
    from pydantic import ValidationError

    from harness.pipeline import BudgetStop, Escalation, TicketOutcome

    ok = TicketOutcome(ticket_id="T", status="escalated_round_cap", rounds_used=3,
                       escalated=Escalation(reason="round_cap", detail="d"))
    assert ok.escalated.reason == "round_cap"
    # `escalated_gate` legitimately carries either of two reasons.
    for reason in ("gate", "efficacy_could_not_run"):
        TicketOutcome(ticket_id="T", status="escalated_gate", rounds_used=1,
                      escalated=Escalation(reason=reason, detail="d"))

    with pytest.raises(ValidationError, match="cannot carry reason"):
        TicketOutcome(ticket_id="T", status="escalated_round_cap", rounds_used=3,
                      escalated=Escalation(reason="gate", detail="d"))
    with pytest.raises(ValidationError, match="needs an Escalation"):
        TicketOutcome(ticket_id="T", status="escalated_round_cap", rounds_used=3)
    with pytest.raises(ValidationError, match="not an escalation"):
        TicketOutcome(ticket_id="T", status="ready_for_pr", rounds_used=1,
                      escalated=Escalation(reason="gate", detail="d"))
    with pytest.raises(ValidationError, match="budget_exceeded, paused_budget and paused_limit carry"):
        TicketOutcome(ticket_id="T", status="budget_exceeded", rounds_used=0)
    with pytest.raises(ValidationError, match="budget_exceeded, paused_budget and paused_limit carry"):
        TicketOutcome(ticket_id="T", status="ready_for_pr", rounds_used=1,
                      budget=BudgetStop(stage="build", detail="d"))


# Checks, over the AST of every harness module, that events.TicketOutcome,
# events.Escalated and events.BudgetExceeded are each constructed only in
# pipeline.conclude.
def test_exactly_one_thing_writes_a_ticket_outcome_to_the_log():
    for event in ("events.TicketOutcome", "events.Escalated", "events.BudgetExceeded"):
        sites = []
        for path in (ROOT / "harness").rglob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and ast.unparse(node.func) == event:
                    sites.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        assert sites == ["harness/pipeline.py:" + _line_of("conclude", event)], (
            f"{event} is constructed at {sites}")


# Checks in the source text that no line of harness/pipeline.py begins with
# `return TicketOutcome(` and that harness/cli.py does not contain
# `events.TicketOutcome(`.
def test_every_terminal_path_goes_through_conclude():
    src = (ROOT / "harness/pipeline.py").read_text()
    bare = re.findall(r"^\s*return TicketOutcome\(", src, flags=re.MULTILINE)
    assert not bare, f"{len(bare)} terminal path(s) return an outcome unrecorded"
    cli = (ROOT / "harness/cli.py").read_text()
    assert "events.TicketOutcome(" not in cli, (
        "the CLI is spelling the record by hand again")


# Returns the line number (as text) where function `func` in harness/pipeline.py
# constructs `event`. Errors: AssertionError when it does not.
def _line_of(func: str, event: str = "events.TicketOutcome") -> str:
    tree = ast.parse((ROOT / "harness/pipeline.py").read_text())
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == func)
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == event:
            return str(node.lineno)
    raise AssertionError(f"{func} does not construct {event}")


# ------------------------------------------------- where the ticket came from

# Checks in harness/cli.py's source text that neither ticket path declares spec or
# plan as a skipped stage and that the origin is recorded with events.TicketSource.
def test_the_two_ticket_paths_are_an_origin_not_a_skipped_stage():
    import re

    src = (ROOT / "harness/cli.py").read_text()
    skips = re.findall(r'stage="(\w+)", role=Role\.\w+', src)
    assert "spec" not in skips and "plan" not in skips, (
        f"a ticket path is still declaring itself a skipped stage: {skips}")
    assert "events.TicketSource(" in src, "the origin is not recorded"


# Checks that postrun.ticket_origin derives the unused path's stages from the recorded
# origin (spec, planner or file) and derives nothing without a ticket_source.
def test_postrun_derives_the_unused_path_from_the_one_that_ran():
    from harness.decide import postrun

    spec = postrun.ticket_origin([
        {"event": "ticket_source", "origin": "spec", "detail": "a session wrote it"}])
    assert set(spec) == {"plan", "planner"}, spec

    planner = postrun.ticket_origin([
        {"event": "ticket_source", "origin": "planner", "detail": "decomposed"}])
    assert set(planner) == {"spec", "spec_agent"}, planner

    handed = postrun.ticket_origin([
        {"event": "ticket_source", "origin": "file", "detail": "handed in"}])
    assert set(handed) == {"spec", "spec_agent", "plan", "planner"}, handed

    # And nothing is derived when nothing says where the ticket came from,
    # so silence is still a violation rather than an excuse.
    assert postrun.ticket_origin([]) == {}


