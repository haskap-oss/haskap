# tests/support/milestone_final_world.py
# Purpose: A synthetic long-horizon run for the milestone and final verification displays.
# Used by: tests/ui/test_milestone_due_displays.py, tests/ui/test_phone_layout.py.
# Ten acceptance tests, six of them not yet due at milestone M1; reviews only at the final
# verification; a final verification refused by a reviewer whose loop record says why (or, as a
# live run recorded it in the older format, an empty "blocking findings: "). Written by the harness's
# own writers (AuditLog.record with the declared events, harness.loop.state).
# SIMULATED: no agent ran; no prompt, ticket, answer or run id of a real run is here. The shapes
# follow what a long-horizon loop writes: completeness before the state version its loop decision
# names, the milestone verification's facts.focus and facts.not_yet_due, the final judge's reviews
# under the round of the build they judged.
# * r1 (M1): AC1's four tests pass; AC2's six fail, not yet due. No review: the loop reviews at its
#   final verification.
# * r2 (M2, then the final verification of the same build): every test passes; at the final
#   verification the security reviewer blocks, the gate's consensus fails, and the loop records the
#   build as not verified, with `why` (`legacy`: the empty "blocking findings: " of the older format).
# * `final=False`: the run pauses after M1, before any final verification.

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from harness.loop import due
from harness.loop import state as loop_state
from harness.record import events
from tests.support import audit_fixture as af
from tests.support import context_world as cw
from tests.support import graph_world as gw

T = "T-1"
FILE = "tests/test_notes_acceptance.py"
AC1_TESTS = [f"{FILE}::test_ac1_add_{n}" for n in ("stores", "keeps_order", "unicode", "spaces")]
AC2_TESTS = [f"{FILE}::test_ac2_list_{n}" for n in ("numbers", "empty", "order", "after_add",
                                                     "missing_file", "one_note")]
CRITERIA = {"AC1": "notes add stores a note", "AC2": "notes list shows every note"}
GATE_SAID = "gate check reviewer_consensus failed: 1/2 blocked (security_reviewer)"


# One acceptance test's evidence entry.
def _ev(test: str, result: str) -> dict:
    return {"kind": "test", "test": test, "link": "marker", "origin": "acceptance", "result": result}


# The completeness record's parts: AC1 covered; AC2 covered or failing by `ac2`.
def _completeness(ac2: str) -> dict:
    criteria = [
        {"id": "AC1", "text": CRITERIA["AC1"], "status": "covered", "basis": "test",
         "verified_by": "haskap:tests", "kind": "behaviour", "aspects": [],
         "evidence": [_ev(t, "passed") for t in AC1_TESTS]},
        {"id": "AC2", "text": CRITERIA["AC2"], "status": "covered" if ac2 == "passed" else "failing",
         "basis": "test", "kind": "behaviour", "aspects": [],
         "evidence": [_ev(t, ac2) for t in AC2_TESTS]}]
    failed = [] if ac2 == "passed" else list(AC2_TESTS)
    return {"criteria": criteria, "acceptance": {"total": 10, "passed": 10 - len(failed),
                                                 "failed": failed, "unknown": []},
            "incomplete": [] if ac2 == "passed" else ["AC2"],
            "blocking": [] if ac2 == "passed" else ["AC2"]}


# The loop ledger with the `verified` criteria verified and the others open.
def _ledger(verified: tuple[str, ...]) -> dict:
    items = [{"id": k, "text": v, "kind": "criterion", "required": True, "source": "ticket",
              "status": "verified" if k in verified else "open", "evidence": [],
              "attempts": 0, "repairs": 0, "last_finding": ""} for k, v in CRITERIA.items()]
    return {"accepted_sha256": "a" * 64, "items": items, "findings": [], "next_actions": []}


# The two milestones with their statuses.
def _milestones(m1: str, m2: str) -> list[dict]:
    return [{"id": "M1", "requirement_ids": ["AC1"], "status": m1, "title": "Add"},
            {"id": "M2", "requirement_ids": ["AC2"], "status": m2, "title": "List"}]


# Writes the run described in the module comment under `root`.
# Returns: the run directory.
def milestone_review_run(root: Path, run_id: str, *, final: bool = True,
                         legacy: bool = True) -> Path:
    c = gw.Clock(datetime(2026, 10, 14, 9, 0, 0, tzinfo=UTC))
    d = cw._definition()
    log, run_dir = gw._start(root, run_id, d, c)

    # Records event `e` at `t` seconds on the run's clock.
    def at(t, e):
        log.record(e.model_copy(update={"ts": c(t)}))

    # Records one verification (its acceptance run and completeness, at `t`), then writes the state
    # version its decision names (focus, not yet due, milestones, ledger and `more`).
    # Returns: that version.
    def verify(t: float, rnd: int, comp: dict, results: dict, *, focus: list, final_: bool,
               milestones: list, ledger: dict, state: str, **more) -> int:
        cand = "candidate-a"
        at(t, events.AcceptanceTestsRun(ticket_id=T, round=rnd, candidate_id=cand,
                                        revision=str(rnd) * 40, results=results))
        at(t + 0.5, events.Completeness(
            ticket_id=T, round=rnd, branch=f"harness/run-r{rnd}/a", candidate_id=cand,
            criteria_source="listed", criteria=comp["criteria"],
            covered=sum(x["status"] == "covered" for x in comp["criteria"]), total=2,
            incomplete=comp["incomplete"], complete=not comp["incomplete"], tests_ran=True,
            note="", unknown=[], blocking=comp["blocking"], acceptance=comp["acceptance"]))
        later = due.not_yet_due(comp, focus=focus, final=final_, constraints=[])
        doc = loop_state.advance(loop_state.latest(run_dir),
                                 facts={"focus": focus, "not_yet_due": later},
                                 milestones=milestones, ledger=ledger,
                                 workflow={"phases": ["long-horizon"], "phase": "long-horizon",
                                           "state": state, "iteration": rnd,
                                           "milestone": "" if final_ else
                                           ("M1" if rnd == 1 else "M2")}, **more)
        ver, _sha, _path = loop_state.write(run_dir, doc, f"transition:{state}")
        return ver

    at(0.3, gw._resolved(d))
    at(1, events.TicketValidated(ticket_id=T))
    doc = loop_state.initial(
        run_id=run_id, root_run_id=run_id,
        goal={"ticket_id": T, "title": "A notes command line (simulated)", "ticket_sha256": "b" * 64,
              "summary": "Add and list notes."},
        scope={"accepted_sha256": "a" * 64, "requirements": list(CRITERIA),
               "approved_plan_sha256": "c" * 64},
        constraints=[], protected={"manifest_sha256": "d" * 64, "paths": []},
        permissions={"network": "none", "spending": {"api_limit_usd": None}, "delegation": False},
        workflow={"phases": ["long-horizon"], "phase": "long-horizon", "state": "plan",
                  "iteration": 0, "milestone": ""},
        ledger=_ledger(()), bounds={"limits": {"iterations": 6}, "used": {"iterations": 0}})
    doc.update(milestones=_milestones("open", "open"))
    loop_state.write(run_dir, doc, "start")
    at(2, events.LoopStarted(ticket_id=T, blueprint="long-horizon", phase_index=0,
                             spec_sha256="e" * 64, bounds={"iterations": 6},
                             success=["all_required_verified"], scope_sha256="a" * 64,
                             state_version=1))
    at(3, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1,
                              from_state="plan", to_state="increment", guard="else",
                              reason="milestones accepted", state_version=1))
    at(5, events.AcceptanceTests(
        ticket_id=T, commit="0" * 40, files=[FILE], untestable=[],
        tests=[*({"test_id": t, "covers": "AC1"} for t in AC1_TESTS),
               *({"test_id": t, "covers": "AC2"} for t in AC2_TESTS)],
        base_results={t: "failed" for t in (*AC1_TESTS, *AC2_TESTS)}))
    # r1: milestone M1.
    at(10, af.role_started(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=1))
    at(58, events.CheckStarted(check="tests", ticket_id=T, round=1, candidate_id="candidate-a",
                               builder_id=gw.BUILDER_ID))
    at(59, events.CheckEnded(check="tests", outcome="failed", duration_ms=2000, ticket_id=T,
                             round=1, candidate_id="candidate-a", builder_id=gw.BUILDER_ID,
                             detail="\n".join(f"FAILED {t}" for t in AC2_TESTS)))
    at(60, af.build(round=1, builder_id=gw.BUILDER_ID, candidate_id="candidate-a",
                    tests_passed=False, failing_tests=list(AC2_TESTS)))
    at(61, af.role_ended(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=1))
    at(62, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1,
                               from_state="increment", to_state="verify", guard="else",
                               reason="M1 built", state_version=1))
    r1 = {**{t: "passed" for t in AC1_TESTS}, **{t: "failed" for t in AC2_TESTS}}
    ver = verify(70, 1, _completeness("failed"), r1, focus=["AC1"], final_=False,
                 milestones=_milestones("open", "open"), ledger=_ledger(("AC1",)), state="verify",
                 candidates=[{"candidate_id": "candidate-a-b1", "round": 1, "outcome": "verified",
                              "agent": "builder"}],
                 attempts=[{"candidate_id": "candidate-a-b1", "outcome": "verified", "why": ""}])
    at(75, events.LedgerVerified(ticket_id=T, requirement_id="AC1", status="verified",
                                 by="haskap:tests", evidence=[f"rec:completeness/candidate-a-r1#{AC1_TESTS[0]}"],
                                 commit="1" * 40, iteration=1, state_version=ver))
    at(76, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=1,
                               from_state="verify", to_state="checkpoint", guard="verified",
                               reason="M1 verified", state_version=ver))
    doc = loop_state.advance(loop_state.latest(run_dir), milestones=_milestones("verified", "open"))
    v2, _s, _p = loop_state.write(run_dir, doc, "milestone")
    at(77, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=2,
                               from_state="checkpoint", to_state="increment",
                               guard="milestones_left & bounds_left", reason="M2 next",
                               state_version=v2))
    if not final:
        at(80, af.outcome("paused_by_owner"))
        at(81, af.run_end())
        return run_dir
    # r2: milestone M2, then the final verification of the same build.
    at(100, af.role_started(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=2))
    at(150, af.build(round=2, builder_id=gw.BUILDER_ID, candidate_id="candidate-a"))
    at(151, af.role_ended(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=2))
    at(152, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=2,
                                from_state="increment", to_state="verify", guard="else",
                                reason="M2 built", state_version=v2))
    every = {t: "passed" for t in (*AC1_TESTS, *AC2_TESTS)}
    rows = [{"candidate_id": "candidate-a-b1", "round": 1, "outcome": "verified", "agent": "builder"},
            {"candidate_id": "candidate-a-b2", "round": 2, "outcome": "verified", "agent": "builder"}]
    ver = verify(160, 2, _completeness("passed"), every, focus=["AC1", "AC2"], final_=False,
                 milestones=_milestones("verified", "open"), ledger=_ledger(("AC1", "AC2")),
                 state="verify", candidates=rows)
    at(166, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=2,
                                from_state="verify", to_state="checkpoint", guard="verified",
                                reason="M2 verified", state_version=ver))
    doc = loop_state.advance(loop_state.latest(run_dir), milestones=_milestones("verified", "verified"))
    v4, _s, _p = loop_state.write(run_dir, doc, "milestone")
    at(167, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=2,
                                from_state="checkpoint", to_state="final", guard="else",
                                reason="no milestone left", state_version=v4))
    # The final verification: the reviews, under the round of the build they judged.
    at(170, af.verdict(round=2, role="security_reviewer", verdict="block", candidate_id="candidate-a"))
    at(171, af.verdict(round=2, role="architecture_reviewer", verdict="pass",
                       candidate_id="candidate-a"))
    at(172, events.Gate(ticket_id=T, round=2, branch="harness/run-r2/a", passed=False,
                        failures=["reviewer_consensus", "human_approval"],
                        findings=[{"check": "reviewer_consensus", "passed": False,
                                   "detail": "1/2 blocked (security_reviewer)"}]))
    why = "blocking findings: " if legacy else GATE_SAID
    ver = verify(175, 2, _completeness("passed"), every, focus=["AC1", "AC2"], final_=True,
                 milestones=_milestones("verified", "verified"), ledger=_ledger(("AC1", "AC2")),
                 state="final",
                 candidates=[rows[0], {**rows[1], "outcome": "failed"}],
                 attempts=[{"candidate_id": "candidate-a-b1", "outcome": "verified", "why": ""},
                           {"candidate_id": "candidate-a-b2", "outcome": "failed", "why": why}])
    at(181, events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=2,
                                from_state="final", to_state="final_repair",
                                guard="repairable & repairs_left",
                                reason="final -> final_repair: repairable; repairs left",
                                state_version=ver))
    at(190, af.outcome("paused_by_owner"))
    at(191, af.run_end())
    return run_dir
