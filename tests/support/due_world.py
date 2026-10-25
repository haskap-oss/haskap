# tests/support/due_world.py
# Purpose: Synthetic loop run records for "Not yet due", the review-finding labels and the milestone displays.
# Used by: tests/ui/test_not_yet_due.py, tests/ui/test_evidence_labels.py, tests/ui/test_loop_verdicts.py,
#   tests/ui/test_milestone_due_displays.py, tests/ui/test_loop_handoff_ui.py, tests/ui/test_phone_layout.py,
#   tests/review_gate/test_criterion_evidence.py.
# Written by the harness's own writers (AuditLog.record with the declared events, harness.loop.state
# for the run-state versions, the run definition through graph_world).
# SIMULATED: no agent ran; no prompt, ticket, answer or run id of a real run is here. The shapes
# follow the records a long-horizon loop and a measured loop write: completeness before the state
# version its loop decision names, facts.focus and facts.not_yet_due in that version.
# * `milestone_run`: milestones M1 (AC1), M2 (AC2) and M3 (P-final-checks). Verified at M1: AC1's
#   test passes (or fails, `due_failure`), AC2's test and a test that names no criterion fail; they
#   belong to later verifications. `record`: "recorded" (the state holds not_yet_due, the current
#   format), "derived" (the older format: only the focus), "unknown" (the state version cannot be
#   read).
# * `review_run`: a measured loop's final verdict on candidate B (Builder A's change): the security
#   reviewer's witness reproduced (with `no_witness`, its block gave none), the architecture reviewer's
#   passed on re-run; the gate's consensus failed (a third finding). `legacy`: every finding filed as
#   unsupported_claim (the older filing).
# * `parallel_run`: a measured loop that built two proposals at once.

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from harness.loop import due
from harness.loop import state as loop_state
from harness.record import events
from tests.support import audit_fixture as af
from tests.support import context_world as cw
from tests.support import graph_world as gw

T = "T-1"
AC1_TEST = "tests/test_notes_acceptance.py::test_ac1_add_stores_a_note"
AC2_TEST = "tests/test_notes_acceptance.py::test_ac2_list_shows_every_note"
WHOLE_TEST = "tests/test_notes_acceptance.py::test_whole_command_line"
CRITERIA = {"AC1": "notes add stores a note", "AC2": "notes list shows every note"}


# One acceptance test's evidence entry.
def _test_ev(test: str, result: str) -> dict:
    return {"kind": "test", "test": test, "link": "marker", "origin": "acceptance", "result": result}


# The completeness record's parts at M1: AC1 covered (or failing with `due_failure`), AC2 failing.
def _completeness(*, due_failure: bool) -> dict:
    ac1 = "failed" if due_failure else "passed"
    criteria = [
        {"id": "AC1", "text": CRITERIA["AC1"], "status": "failing" if due_failure else "covered",
         "basis": "test", "verified_by": "haskap:tests", "kind": "behaviour", "aspects": [],
         "evidence": [_test_ev(AC1_TEST, ac1)]},
        {"id": "AC2", "text": CRITERIA["AC2"], "status": "failing", "basis": "test",
         "kind": "behaviour", "aspects": [], "evidence": [_test_ev(AC2_TEST, "failed")]}]
    failed = [*([AC1_TEST] if due_failure else []), AC2_TEST, WHOLE_TEST]
    return {"criteria": criteria, "acceptance": {"total": 3, "passed": 3 - len(failed),
                                                 "failed": failed, "unknown": []},
            "incomplete": ["AC1", "AC2"] if due_failure else ["AC2"],
            "blocking": ["AC1", "AC2"] if due_failure else ["AC2"]}


# The loop ledger with AC1 verified or open, AC2 open and the final-checks item.
def _ledger(verified_ac1: bool) -> dict:
    items = [{"id": k, "text": v, "kind": "criterion", "required": True, "source": "ticket",
              "status": "verified" if (k == "AC1" and verified_ac1) else "open", "evidence": [],
              "attempts": 0, "repairs": 0, "last_finding": ""} for k, v in CRITERIA.items()]
    items.append({"id": "P-final-checks", "text": "Haskap's final checks", "kind": "process",
                  "required": True, "source": "loop", "status": "open", "evidence": [],
                  "attempts": 0, "repairs": 0, "last_finding": ""})
    return {"accepted_sha256": "a" * 64, "items": items, "findings": [], "next_actions": []}


# The three milestones, M1 with status `m1`.
def _milestones(m1: str) -> list[dict]:
    return [{"id": "M1", "requirement_ids": ["AC1"], "status": m1, "title": "Add"},
            {"id": "M2", "requirement_ids": ["AC2"], "status": "open", "title": "List"},
            {"id": "M3", "requirement_ids": ["P-final-checks"], "status": "open", "title": "Final checks"}]


RUN_ONLY_TEST = "tests/test_notes_acceptance.py::test_ac1_add_keeps_unicode"


# Writes the milestone run described in the module comment under `root`.
# Inputs: split makes the acceptance test run and the completeness record differ: the run has no
#   result for the test that names no criterion (only the completeness record has it) and one
#   failing test only the run has; status is the outcome it ends with (paused_by_owner: it can
#   still reach its later milestones).
# Returns: the run directory.
def milestone_run(root: Path, run_id: str, *, record: str = "recorded", due_failure: bool = False,
                  split: bool = False, status: str = "paused_by_owner") -> Path:
    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    d = cw._definition()
    log, run_dir = gw._start(root, run_id, d, c)

    # Records event `e` at `t` seconds on the run's clock.
    def at(t, e):
        log.record(e.model_copy(update={"ts": c(t)}))
    at(0.3, gw._resolved(d))
    at(1, events.TicketValidated(ticket_id=T))
    doc = loop_state.initial(
        run_id=run_id, root_run_id=run_id,
        goal={"ticket_id": T, "title": "A notes command line (simulated)", "ticket_sha256": "b" * 64,
              "summary": "Add and list notes."},
        scope={"accepted_sha256": "a" * 64, "requirements": [*CRITERIA, "P-final-checks"],
               "approved_plan_sha256": "c" * 64},
        constraints=[{"id": "C1", "text": "No third-party dependencies.", "source": "ticket",
                      "check": "mechanical", "since_version": 1}],
        protected={"manifest_sha256": "d" * 64, "paths": []},
        permissions={"network": "none", "spending": {"api_limit_usd": None}, "delegation": False},
        workflow={"phases": ["long-horizon"], "phase": "long-horizon", "state": "plan",
                  "iteration": 0, "milestone": ""},
        ledger=_ledger(False), bounds={"limits": {"iterations": 6}, "used": {"iterations": 0}})
    doc.update(milestones=_milestones("open"))
    loop_state.write(run_dir, doc, "start")
    at(2, events.LoopStarted(ticket_id=T, blueprint="long-horizon", phase_index=0, spec_sha256="e" * 64,
                             bounds={"iterations": 6}, success=["all_required_verified"],
                             scope_sha256="a" * 64, state_version=1))
    at(3, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1, from_state="plan",
                              to_state="increment", guard="else", reason="milestones accepted",
                              state_version=1))
    at(5, events.AcceptanceTests(
        ticket_id=T, commit="0" * 40, files=["tests/test_notes_acceptance.py"], untestable=[],
        tests=[{"test_id": AC1_TEST, "covers": "AC1"}, {"test_id": AC2_TEST, "covers": "AC2"},
               {"test_id": WHOLE_TEST, "covers": ""}],
        base_results={AC1_TEST: "failed", AC2_TEST: "failed", WHOLE_TEST: "failed"}))
    at(10, af.role_started(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=1))
    at(60, events.CheckStarted(check="tests", ticket_id=T, round=1, candidate_id="candidate-a",
                               builder_id=gw.BUILDER_ID))
    at(62, events.CheckEnded(check="tests", outcome="failed", duration_ms=2000, ticket_id=T, round=1,
                             candidate_id="candidate-a", builder_id=gw.BUILDER_ID,
                             detail=f"FAILED {AC2_TEST}"))
    at(63, af.build(round=1, builder_id=gw.BUILDER_ID, candidate_id="candidate-a", tests_passed=False,
                    failing_tests=[AC2_TEST] + ([AC1_TEST] if due_failure else [])))
    at(64, af.role_ended(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=1))
    at(65, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1, from_state="increment",
                               to_state="verify", guard="else", reason="M1 built", state_version=1))
    comp = _completeness(due_failure=due_failure)
    results = {AC1_TEST: "failed" if due_failure else "passed", AC2_TEST: "failed", WHOLE_TEST: "failed"}
    if split:
        del results[WHOLE_TEST]
        results[RUN_ONLY_TEST] = "failed"
    at(70, events.CheckStarted(check="acceptance_tests", ticket_id=T, round=1, candidate_id="candidate-a"))
    at(72, events.CheckEnded(check="acceptance_tests", outcome="failed", duration_ms=2000, ticket_id=T,
                             round=1, candidate_id="candidate-a",
                             detail=", ".join(f"{k}: {v}" for k, v in results.items())))
    at(72.5, events.AcceptanceTestsRun(ticket_id=T, round=1, candidate_id="candidate-a",
                                       revision="1" * 40, results=results))
    at(73, events.Completeness(ticket_id=T, round=1, branch="harness/run-r1/a", candidate_id="candidate-a",
                               criteria_source="listed", criteria=comp["criteria"], covered=0 if due_failure else 1,
                               total=2, incomplete=comp["incomplete"], complete=False, tests_ran=True,
                               note="", unknown=[], blocking=comp["blocking"], acceptance=comp["acceptance"]))
    # The state the verification wrote: its focus, and (in the current format) what was not yet due.
    later = due.not_yet_due(comp, focus=["AC1"], final=False, constraints=doc["constraints"])
    facts = {"focus": ["AC1"], **({"not_yet_due": later} if record != "derived" else {})}
    doc = loop_state.advance(loop_state.latest(run_dir), facts=facts,
                             workflow={**doc["workflow"], "state": "verify", "iteration": 1,
                                       "milestone": "M1"})
    ver, _sha, path = loop_state.write(run_dir, doc, "transition:verify")
    if record == "unknown":
        # The verification's state cannot be read (changed after it was written).
        path.write_text(path.read_text()[:-2] + " }\n")
    if due_failure:
        at(74, events.LedgerVerified(ticket_id=T, requirement_id="AC1", status="failed", by="haskap:tests",
                                     evidence=[f"rec:completeness/candidate-a-r1#{AC1_TEST}"],
                                     commit="1" * 40, iteration=1, state_version=ver))
        at(75, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1, from_state="verify",
                                   to_state="repair", guard="repairs_left", reason="AC1 is not met",
                                   state_version=ver))
    else:
        at(74, events.LedgerVerified(ticket_id=T, requirement_id="AC1", status="verified", by="haskap:tests",
                                     evidence=[f"rec:completeness/candidate-a-r1#{AC1_TEST}"],
                                     commit="1" * 40, iteration=1, state_version=ver))
        at(75, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1, from_state="verify",
                                   to_state="checkpoint", guard="verified", reason="M1 verified",
                                   state_version=ver))
        if record != "unknown":
            doc = loop_state.advance(loop_state.latest(run_dir), milestones=_milestones("verified"),
                                     ledger=_ledger(True),
                                     workflow={**doc["workflow"], "state": "checkpoint", "milestone": "M2"})
            v2, _s, _p = loop_state.write(run_dir, doc, "milestone")
            at(76, events.LedgerVerified(ticket_id=T, requirement_id="M1", status="verified",
                                         by="haskap:tests", evidence=["rec:completeness/candidate-a-r1"],
                                         commit="1" * 40, iteration=1, state_version=v2))
    at(80, events.StateCheckpoint(ticket_id=T, version=ver, sha256="0" * 64,
                                  path=f"state/v{ver:06d}.json", reason="pause"))
    at(81, af.outcome(status))
    at(82, af.run_end())
    return run_dir


# ------------------------------------------------------------------ reviews

REPRODUCED_SAID = ("the security_reviewer review blocked: core.py keeps two equal values when the "
                   "first is unhashable, violating AC2. (its witness reproduced) [witness: {'claim': "
                   "'equal values kept twice', 'test_path': 'tests/test_witness.py'}]")
PASSED_SAID = ("the architecture_reviewer review blocked: the fast path splits equality between "
               "two places. (its witness witness_passed) [witness: {'claim': 'order lost'}]")
NONE_SAID = "the security_reviewer review blocked: the helper reads environment variables it need not."
GATE_SAID = "gate check reviewer_consensus failed: 2/2 blocked (architecture_reviewer, security_reviewer)"


# Writes the review run described in the module comment under `root`.
# Inputs: contradict makes the consensus record say the security reviewer's witness passed
#   although the finding's words say reproduced (the record wins); no_witness gives the security
#   reviewer's block no witness.
# Returns: the run directory.
def review_run(root: Path, run_id: str, *, legacy: bool = True, contradict: bool = False,
               no_witness: bool = False) -> Path:
    from harness.loop import blocks

    c = gw.Clock(datetime(2026, 10, 12, 10, 0, 0, tzinfo=UTC))
    d = cw._definition()
    log, run_dir = gw._start(root, run_id, d, c)

    # Records event `e` at `t` seconds on the run's clock.
    def at(t, e):
        log.record(e.model_copy(update={"ts": c(t)}))
    at(0.3, gw._resolved(d))
    at(1, events.TicketValidated(ticket_id=T))
    at(2, events.LoopStarted(ticket_id=T, blueprint="measured-optimization", phase_index=0,
                             spec_sha256="e" * 64, bounds={"iterations": 4}, success=["verified"],
                             scope_sha256="a" * 64, state_version=1))
    cand = "candidate-b"
    sec_said = NONE_SAID if no_witness else REPRODUCED_SAID
    for i, (role, outcome) in enumerate((("security_reviewer", "witness_passed" if contradict else "reproduced"),
                                          ("architecture_reviewer", "witness_passed"))):
        if role == "security_reviewer" and no_witness:
            at(10 + i, af.verdict(role=role, verdict="block", candidate_id=cand, evidence=None))
            continue
        at(10 + i, af.verdict(role=role, verdict="block", candidate_id=cand))
        at(20 + i, af.rerun(role=role, candidate_id=cand, outcome=outcome,
                            witness_failed=1 if outcome == "reproduced" else 0,
                            witness_passed=0 if outcome == "reproduced" else 1))
    blocks_ = ([] if no_witness else [{"role": "security_reviewer",
                                       "outcome": "witness_passed" if contradict else "reproduced"}])
    blocks_.append({"role": "architecture_reviewer", "outcome": "witness_passed"})
    at(30, events.Consensus(ticket_id=T, round=1, branch="b-r1", candidate_id=cand,
                            policy="every-cast-block-blocks/1", approved=False,
                            blocking=["security_reviewer", "architecture_reviewer"], incomplete_passes=[],
                            inconsistent_passes=[], blocks=blocks_, expected=2, missing=[]))
    at(31, events.Gate(ticket_id=T, round=1, branch="b-r1", passed=False, failures=["reviewer_consensus"],
                       findings=[{"check": "reviewer_consensus", "passed": False,
                                  "detail": "2/2 blocked (architecture_reviewer, security_reviewer)"}]))
    for n, said in enumerate((sec_said, PASSED_SAID, GATE_SAID), start=1):
        det = "unsupported_claim" if legacy else blocks.detector_for(said)
        at(32 + n, events.LedgerFinding(ticket_id=T, finding_id=f"F{n}", detector=det, detail=said,
                                        blocking=True, agent="builder-a", iteration=1))
    at(40, events.RepairRequested(ticket_id=T, iteration=2, attempt=1, requirement_ids=["AC2"],
                                  finding_ids=["F1", "F2", "F3"], agent="builder-a"))
    at(41, af.outcome("paused_by_owner"))
    at(42, af.run_end())
    return run_dir


# The run's audit events named `event`.
def lines(run_dir: Path, event: str) -> list[dict]:
    return [r for r in (json.loads(x) for x in (Path(run_dir) / "audit.jsonl").read_text().splitlines()
                        if x.strip()) if r.get("event") == event]


# A measured loop that built two proposals at once (rounds 1 and 2): the loop measured both, kept
# candidate B, and recorded candidate A as not better (its own record, state.candidates); B was
# then verified.
# Returns: the run directory.
def parallel_run(root: Path, run_id: str) -> Path:
    c = gw.Clock(datetime(2026, 10, 12, 11, 0, 0, tzinfo=UTC))
    d = cw._definition()
    log, run_dir = gw._start(root, run_id, d, c)

    # Records event `e` at `t` seconds on the run's clock.
    def at(t, e):
        log.record(e.model_copy(update={"ts": c(t)}))
    doc = loop_state.initial(
        run_id=run_id, root_run_id=run_id,
        goal={"ticket_id": T, "title": "Make unique() faster (simulated)", "ticket_sha256": "b" * 64,
              "summary": "Faster, same results."},
        scope={"accepted_sha256": "a" * 64, "requirements": ["AC1"], "approved_plan_sha256": "c" * 64},
        constraints=[], protected={"manifest_sha256": "d" * 64, "paths": []},
        permissions={"network": "none", "spending": {"api_limit_usd": None}, "delegation": False},
        workflow={"phases": ["measured-optimization"], "phase": "measured-optimization", "state": "propose",
                  "iteration": 1, "milestone": ""},
        ledger=_ledger(False), bounds={"limits": {"iterations": 4}, "used": {"iterations": 1}})
    loop_state.write(run_dir, doc, "start")
    at(0.3, gw._resolved(d))
    at(1, events.TicketValidated(ticket_id=T))
    at(2, events.LoopStarted(ticket_id=T, blueprint="measured-optimization", phase_index=0, spec_sha256="e" * 64,
                             bounds={"iterations": 4}, success=["verified"], scope_sha256="a" * 64,
                             state_version=1))
    for n, (cid, bid) in enumerate((("candidate-a", "builder-x"), ("candidate-b", "builder-y")), start=1):
        at(5 + n, af.role_started(builder_id=bid, candidate_id=cid, round=n))
    for n, (cid, bid) in enumerate((("candidate-a", "builder-x"), ("candidate-b", "builder-y")), start=1):
        at(30 + n, af.build(round=n, builder_id=bid, candidate_id=cid, branch=f"b{n}"))
        at(31 + n, af.role_ended(builder_id=bid, candidate_id=cid, round=n))
    for k, (a_, b_) in enumerate((("propose", "score"), ("score", "select"), ("select", "verify"),
                                  ("verify", "judge"), ("judge", "done"))):
        at(40 + k, events.LoopDecision(ticket_id=T, blueprint="measured-optimization", iteration=1,
                                       from_state=a_, to_state=b_,
                                       guard="verified & target_met" if a_ == "judge" else "else",
                                       reason=f"{a_} -> {b_}: " + ("verified; target met" if a_ == "judge"
                                                                     else "no earlier condition held"),
                                       state_version=1))
    doc = loop_state.advance(loop_state.latest(run_dir), candidates=[
        {"candidate_id": "candidate-a-b1", "outcome": "not better", "commit": "1" * 40},
        {"candidate_id": "candidate-b-b2", "outcome": "verified", "commit": "2" * 40}],
        attempts=[{"candidate_id": "candidate-a-b1", "outcome": "failed",
                   "why": "not better than 0.0004 by the margin 0.001"}],
        artifacts={"best": {"candidate_id": "candidate-b-b2"}})
    loop_state.write(run_dir, doc, "transition:judge")
    at(50, events.LoopOutcome(ticket_id=T, blueprint="measured-optimization", kind="completed",
                              status="awaiting_approval", detail="Completed: every required item is verified.",
                              iterations=1, best={"candidate_id": "candidate-b-b2", "commit": "2" * 40},
                              state_version=2))
    at(51, af.outcome("awaiting_approval"))
    at(52, af.run_end())
    return run_dir
