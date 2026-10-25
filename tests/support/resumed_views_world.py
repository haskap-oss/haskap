# tests/support/resumed_views_world.py
# Purpose: A synthetic resumed run shaped like a live pattern the run views once described wrongly.
# Used by: tests/ui/test_truthful_views.py, tests/ui/test_baseline_view.py,
#   tests/ui/test_baseline_activity_graph.py, tests/review_gate/test_structured_claims.py.
# Every name, text and value here is made up. Round 1 of one candidate: its browser acceptance is
# kept from the run this one resumes (no call here); the dependency check's call is taken up from
# that run and could not complete. Round 2: the browser session withdrew three assertions tied to
# no criterion (the other 14 all held, nothing corrected); both reviewers passed; the final checks
# used round 1's dependency answer again (same_as_round) and failed only on it, as could not
# complete; the run ended escalated_gate. The completeness record is written in the older format
# ("1 of 1 review(s)").

from __future__ import annotations

from pathlib import Path

from harness.record import events
from tests.support import audit_fixture as af
from tests.support import depcheck_world as dw

ORIGIN = "run-0a1b2c3d4e5f"
WHY = {"A7": "It repeats A8's check with an unescaped value; it checks no criterion.",
       "A15": "It checks a /health page no criterion names.",
       "A16": "It checks an /api/health page no criterion names."}
UNKNOWN = dw.UNKNOWN


# An audit event parsed from `row` with a fixed time and run id.
def _ev(row: dict) -> events.AuditEvent:
    return events.parse({"ts": "2026-01-01T00:00:00Z", "run_id": "run-1", **row})


# Round 2's 17 browser assertions; A7, A15 and A16 failed and were withdrawn (tied to no criterion).
def _assertions() -> list[dict]:
    out = []
    for i in range(1, 18):
        aid = f"A{i}"
        a = {"id": aid, "kind": "assert_text", "selector": "body",
             "expected": "ok" if aid in WHY else f"item {i}",
             "actual": "Not Found" if aid in WHY else f"item {i}", "passed": aid not in WHY}
        if aid in WHY:
            a.update(unlinked=True, route="checker",
                     withdrawn={"reason": WHY[aid], "round": 2, "by": "browser_acceptance"})
        out.append(a)
    return out


# Round 2's browser evidence lines: the failures, the replay and the withdrawals.
def _evidence() -> list[str]:
    fails = [f"assertion {a} (assert_text body): expected 'ok', found 'Not Found'" for a in WHY]
    took = [f"assertion {a}: withdrawn by its author, tied to no criterion ({w})"
            for a, w in WHY.items()]
    return ["the application started and became ready", *fails,
            "replaying the recorded steps without the model failed the same way",
            ("the session's assertions tied to no criterion (A7, A15, A16) were given to their "
             "author in this run (one call); A7, A15, A16 withdrawn"), *took]


# A dependency_check event for round `rnd` that could not complete (`kw` overrides fields).
def _dep(rnd: int, **kw) -> events.DependencyCheck:
    return events.DependencyCheck(**{
        "ticket_id": "T-1", "round": rnd, "branch": f"b{rnd}", "changes": ["acme-slugs"],
        "approved": False, "candidate_id": "candidate-a",
        "specs": ["added acme-slugs ==4.2.0 (requirements.txt)"], "risk": "low",
        "findings": [dw.FINDING], "unknown_packages": [UNKNOWN], "outcome": "incomplete", **kw})


# A resume_take_up event from the origin run.
def _take_up(**kw) -> events.AuditEvent:
    return _ev({"event": "resume_take_up", "origin_run_id": ORIGIN, "ticket_id": "T-1",
                "detail": "kept from the run being resumed", **kw})


# Both reviewers' role start and end events for round `rnd`.
def _reviews(rnd: int) -> list:
    return [x for role in ("security_reviewer", "architecture_reviewer") for x in (
        af.role_started(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                        round=rnd),
        af.role_ended(stage="review", role=role, builder_id=None, candidate_id="candidate-a",
                      round=rnd))]


# One gate finding.
def _finding(check: str, passed: bool, detail: str) -> dict:
    return {"check": check, "passed": passed, "detail": detail}


# Writes the run described in the module comment to `run_dir`, with its definition (graph_world's
# team with browser acceptance) and its integrity validation.
# Inputs: dependency_detail="failed" makes the gate's dependency finding a refusal instead (the
#   same run otherwise).
# Returns: the run directory.
def resumed(run_dir: Path, *, dependency_detail: str = "incomplete") -> Path:
    gate_dep = (f"dependency_scan: {dependency_detail} — the dependency check could not "
                "complete: " + UNKNOWN)
    recs = [
        _ev({"event": "run_resumed", "resumed_from": ORIGIN, "conversations": "",
             "detail": "calls finished there are replayed"}),
        af.round_start(1),
        af.role_started(builder_id=dw.BUILDER), af.role_ended(builder_id=dw.BUILDER),
        af.build(builder_id=dw.BUILDER),
        # Round 1's browser result: kept from the run resumed, no call here.
        events.SpecialistChecked(
            ticket_id="T-1", round=1, stage="acceptance", role="browser_acceptance",
            profile="browser-acceptance@1", revision="a" * 40, outcome="passed",
            authority="blocking", blocking=False, label="Browser acceptance",
            candidate_id="candidate-a", summary="All 15 assertions held.",
            assertions=[{"id": f"A{i}", "kind": "assert_text", "selector": "body",
                         "expected": "x", "actual": "x", "passed": True} for i in range(1, 16)]),
        _take_up(kind="check", stage="acceptance", agent_role="browser_acceptance", round=1,
                 candidate_id="candidate-a", check="browser_acceptance", outcome="passed"),
        *_reviews(1), af.verdict(), af.verdict(role="architecture_reviewer", verdict="block"),
        events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=["b1"],
                         rationale="another round",
                         repair_baseline="b1"),
        # The dependency check's call, taken up from the run resumed.
        af.role_started(stage="dependency_check", role="dependency_check", builder_id=None,
                        round=None),
        af.role_ended(stage="dependency_check", role="dependency_check", builder_id=None,
                      round=None, outcome="replayed"),
        _take_up(kind="answer", stage="dependency_check", agent_role="dependency_check"),
        _dep(1, when="baseline"),
        af.round_start(2),
        af.role_started(round=2, builder_id=dw.BUILDER),
        af.role_ended(round=2, builder_id=dw.BUILDER),
        af.build(round=2, branch="b2", builder_id=dw.BUILDER),
        af.role_started(stage="acceptance", role="browser_acceptance", builder_id=None,
                        candidate_id="candidate-a", round=2),
        af.role_ended(stage="acceptance", role="browser_acceptance", builder_id=None,
                      candidate_id="candidate-a", round=2),
        events.SpecialistChecked(
            ticket_id="T-1", round=2, stage="acceptance", role="browser_acceptance",
            profile="browser-acceptance@1", revision="b" * 40, outcome="passed",
            authority="blocking", blocking=False, label="Browser acceptance",
            candidate_id="candidate-a", reproduced=True,
            summary=("14 of 17 assertions held, and the other 3 were withdrawn. 3 assertion(s) "
                     "tied to no criterion were withdrawn by their author and are not counted."),
            assertions=_assertions(), evidence=_evidence(),
            # Its answer tied the others to criteria, and A7, A15, A16 to none:
            # only such an assertion may be withdrawn (harness.record.reassess).
            answer={"checks": [{"criterion": "AC3", "outcome": "checked",
                                "assertions": [f"A{i}" for i in range(1, 18)
                                               if f"A{i}" not in WHY]}]},
            corrections=[{"assertion": a, "kind": "assert_text", "result": "withdrawn",
                          "reason": w, "round": 2, "by": "browser_acceptance",
                          "selector": "body", "expected": "ok"} for a, w in WHY.items()]),
        *_reviews(2), af.verdict(round=2, branch="b2"),
        af.verdict(round=2, branch="b2", role="architecture_reviewer"),
        _ev({"event": "consensus", "ticket_id": "T-1", "round": 2, "branch": "b2",
             "candidate_id": "candidate-a", "policy": "every-cast-block-blocks/1",
             "approved": True, "blocking": [], "incomplete_passes": [],
             "inconsistent_passes": [], "blocks": [], "expected": 2, "missing": [],
             "foreign": []}),
        events.StageSkipped(ticket_id="T-1", round=2, stage="synthesize", role="synthesizer",
                            condition="exactly one candidate is eligible"),
        # The final checks used round 1's answer, not asking again.
        _dep(2, when="gate", same_as_round=1, branch="b2"),
        _ev({"event": "completeness", "ticket_id": "T-1", "round": 2, "branch": "b2",
             "candidate_id": "candidate-a", "criteria_source": "listed", "criteria": [{
                 "id": "AC6", "text": "The change is reviewed for security and design.",
                 "status": "covered", "basis": "execution", "verified_by": "haskap:records",
                 "kind": "process", "aspects": ["review"], "evidence": [{
                     "kind": "execution", "name": "The reviews recorded for the candidate",
                     "aspect": "review", "result": "passed",
                     "detail": "1 of 1 review(s) recorded and approved",
                     "facts": [("the selected candidate (candidate-a, round 2): 2 reviewer(s), "
                                "approved")]}], "notes": []}],
             "covered": 1, "total": 1, "incomplete": [], "complete": True, "tests_ran": True}),
        _ev({"event": "gate", "ticket_id": "T-1", "round": 2, "branch": "b2", "passed": False,
             "failures": ["required_check:dependency_scan", "human_approval"],
             "findings": [
                 _finding("required_check:tests", True, "tests: passed"),
                 _finding("required_check:secrets_scan", True, "secrets_scan: passed"),
                 _finding("required_check:dependency_scan", False, gate_dep),
                 _finding("required_check:browser_acceptance", True,
                          "browser_acceptance: passed"),
                 _finding("denylist_paths", True, "no denylisted paths touched"),
                 _finding("max_diff_files", True, "2 files changed (limit 20)"),
                 _finding("reviewer_coverage", True, "all 2 reviewers returned"),
                 _finding("reviewer_consensus", True, "unanimous pass across 2 reviewers"),
                 _finding("human_approval", False, "human approval required and not recorded")]}),
        af.escalated("gate", detail="the dependency check could not complete; it did not "
                                    "refuse the change on evidence"),
    ]
    run_dir = Path(run_dir)
    # Saved as a version 4 team definition (graph_world's), so the graph draws its rounds.
    from harness.workflow import definition as wf
    from tests.support import graph_world as gw

    d = gw.team(helpers={}, max_rounds=2)
    d["parameters"]["agents"]["browser-acceptance"] = {
        "profile": "browser-acceptance", "parent": None, "edited": False, "chain": [gw.SOL]}
    d["slots"].append({"id": "browser-acceptance", "role": "browser_acceptance", "class": "Test",
                       "part": "required", "authority": "blocking",
                       "profile": "browser-acceptance@1"})
    at = next(i for i, x in enumerate(d["steps"]) if x["id"] == "review")
    d["steps"].insert(at, {"id": "acceptance", "kind": "parallel", "after": ["checks"],
                           "slot": "browser-acceptance", "within": "rounds"})
    d["steps"][at + 1]["after"] = ["checks", "acceptance"]
    run_dir.mkdir(parents=True, exist_ok=True)
    wf.save(run_dir, d)
    af.write(run_dir, af.run_start(resumed_from=ORIGIN))
    af.write(run_dir, *recs, af.outcome("escalated_gate", rounds_used=2), af.run_end())
    return af.validated(run_dir)
