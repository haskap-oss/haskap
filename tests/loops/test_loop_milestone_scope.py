# tests/loops/test_loop_milestone_scope.py
# Purpose: Checks milestone scope in a long-horizon loop: Haskap's own items in a
#   plan, and which tests are due at each milestone.
# Used by: pytest (scripts/run_tests.py collects it).
#
# * Haskap's own final-gate item (P-final-checks) may not be a plan milestone: the
#   plan check refuses it with the reason, coverage counts requirements only, and
#   once every requirement's milestone is verified the loop goes to `final`, where
#   P-final-checks is judged.
# * At milestone k only the criteria of milestones <= k are due: a later
#   milestone's tests are run and recorded "not yet due"; a test naming no
#   criterion is required at final; at final everything is.

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

from harness.loop import engine as le
from harness.loop import state
from harness.loop.judge import judge
from tests.loops.test_loop_workflows_run import FIX, _apply, _phase, _repo, _ticket
from tests.support import loop_world as lw

F = FIX / "notes-cli"
INC = F / "increments"
# A test of the test engineer's kind that names no criterion and drives the
# whole command line: it fails until the last milestone is built.
WHOLE = '''

def test_whole_session_round_trip(tmp_path):
    for t in ("buy milk", "call Ann"):
        run(tmp_path, "add", t)
    assert run(tmp_path, "list").stdout.splitlines()[-1:] == ["2. call Ann"]
    assert run(tmp_path, "search", "ann").stdout.splitlines() == ["2. call Ann"]
'''


# Stand-in build: applies the recorded diff of the milestone named in the brief
# (M1 when none is named).
def _by_milestone(wt, req):
    m = re.search(r"Milestone: M(\d)", req.brief)
    k = int(m.group(1)) if m else 1
    _apply(INC / {1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-search.diff"}[k])(wt, req)


# Runs the notes-cli long-horizon loop with the given plan answers, optionally
# appending `extra_test` to the acceptance tests and using another ticket. The
# final judge stands in for the reviews (approve) and the gate.
# Returns: (audit log, agents, list of judged {"final", "acceptance"} entries).
def _run(tmp_path, plans, *, extra_test="", ticket=None):
    src = tmp_path / "src"
    for p in (F / "repo").rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts:
            (src / p.relative_to(F / "repo")).parent.mkdir(parents=True, exist_ok=True)
            (src / p.relative_to(F / "repo")).write_text(p.read_text())
    if extra_test:
        acc = src / "tests" / "test_acceptance.py"
        acc.write_text(acc.read_text() + extra_test)
    repo = _repo(tmp_path, src)
    seen = []

    # Stand-in judge: runs the real judge without final, records acceptance, and at
    # final marks the work reviewed with a gate that passes only when complete.
    async def judging(**kw):
        final = kw.pop("final")
        v = await judge(**kw, final=False)
        seen.append({"final": final, "acceptance": v.completeness.get("acceptance") or {}})
        if final:
            # The independent reviews (stand-ins: approve) and the gate, which
            # holds the completeness check: only approval left when complete.
            v.reviewed = True
            acc = v.completeness.get("acceptance") or {}
            v.gate_passed = bool(v.completeness.get("complete")) and not (
                acc.get("failed") or acc.get("unknown"))
            v.gate_failures = ["human_approval"] + ([] if v.gate_passed else ["completeness"])
        return v

    agents = lw.Standin(repo, calls={"plan": list(plans)},
                        builds={"increment": [_by_milestone], "repair": [_by_milestone],
                                "final_repair": [lambda wt, req: None]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-m1")
    agents.run_dir = runs / "run-m1"
    asyncio.run(le.run(ticket=ticket or _ticket(F / "ticket.md"), config=lw.Config(repo),
                       config_path=tmp_path / "c.yaml",
                       stages=SimpleNamespace(review=object(), specialists=None), audit=log,
                       run_id="run-m1", agents=agents, phases=[_phase("long-horizon")],
                       judge_fn=judging))
    return log, agents, seen


# Returns the notes-cli plan with an extra milestone M4 holding only
# P-final-checks.
def _plan_with_final_checks():
    plan = json.loads((F / "milestones.json").read_text())
    plan["milestones"].append({"id": "M4", "title": "Final checks", "requirement_ids": ["P-final-checks"],
                               "done_when": "Haskap's final checks pass", "depends_on": ["M3"]})
    return plan


# Checks that a plan with an M4 for P-final-checks is refused as scope_change with
# the reason sent back, and that the corrected plan reaches final, where
# P-final-checks verifies and no M4 item exists.
def test_a_plan_giving_a_milestone_haskap_s_own_checks_is_refused_and_final_judges_them(tmp_path):
    good = json.loads((F / "milestones.json").read_text())
    log, agents, seen = _run(tmp_path, [_plan_with_final_checks(), good])
    refused = [x for x in lw.lines(log, "ledger_finding") if "P-final-checks" in x["detail"]]
    assert refused and refused[0]["detector"] == "scope_change", refused
    assert "M4 lists P-final-checks: Haskap's own checks" in refused[0]["detail"]
    # The reason went back to the builder with the plan request.
    plans = [r for r in agents.seen if getattr(r, "state", "") == "plan"]
    assert len(plans) == 2
    assert "P-final-checks" in plans[1].message and "Haskap's own checks" in plans[1].message
    path = [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]
    assert ("check_plan", "plan") in path and ("checkpoint", "final") in path, path
    assert [s["final"] for s in seen][-1] is True          # the reviews ran, at final
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    doc = state.latest(log.dir)
    items = {i["id"]: i for i in doc["ledger"]["items"]}
    assert items["P-final-checks"]["status"] == "verified"
    assert "M4" not in items
    assert not [f for f in doc["ledger"]["findings"] if f["open"] and "P-final-checks" in f["detail"]]


# Checks that resubmitting the refused plan exhausts the plan repairs, and that an
# engine state already holding a Haskap-only milestone has no milestones left and
# moves it to the final verification instead of building it.
def test_an_accepted_plan_with_a_haskap_only_milestone_still_goes_to_final(tmp_path):
    log, _, _ = _run(tmp_path, [_plan_with_final_checks()])
    # The refusal sends it back; the same plan again exhausts the plan repairs.
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "resources_exhausted"
    e = le.Engine.__new__(le.Engine)
    e.doc = {"ledger": {"items": [{"id": "AC1", "kind": "criterion", "required": True,
                                   "status": "verified"},
                                  {"id": "P-final-checks", "kind": "process", "required": True,
                                   "status": "open"},
                                  {"id": "M1", "kind": "milestone", "required": True, "status": "verified"},
                                  {"id": "M2", "kind": "milestone", "required": True, "status": "open"}],
                        "findings": [], "next_actions": []},
             "milestones": [{"id": "M1", "requirement_ids": ["AC1"], "status": "verified"},
                            {"id": "M2", "requirement_ids": ["P-final-checks"], "status": "open"}],
             "facts": {}, "workflow": {}, "artifacts": {}}
    assert not le._milestones_left(e.doc)
    assert e._current_milestone() is None
    e._write = lambda *a, **k: None
    e._current_commit = lambda: ""
    e._c_milestone_checkpoint("checkpoint", None)
    assert e.doc["milestones"][1]["status"] == "judged_at_final"
    m2 = next(i for i in e.doc["ledger"]["items"] if i["id"] == "M2")
    assert m2["required"] is False and "final verification" in m2["moved_to_final"]


# Checks that at M1 a later criterion's test and a test naming no criterion fail
# but are recorded "not yet due" with no finding or repair, and that at final
# every test is required and passes.
def test_a_later_milestone_s_tests_are_not_yet_due_and_never_a_repair(tmp_path):
    good = json.loads((F / "milestones.json").read_text())
    log, agents, seen = _run(tmp_path, [good], extra_test=WHOLE)
    whole = "tests/test_acceptance.py::test_whole_session_round_trip"
    ac2 = "tests/test_acceptance.py::test_ac2_list_prints_every_note_numbered"
    first = seen[0]["acceptance"]
    assert {ac2, whole} <= set(first["failed"]), first          # run, and failing, at M1
    assert not [s for s in agents.seen if getattr(s, "state", "") == "repair"]
    assert not [x for x in lw.lines(log, "ledger_finding") if "Required test" in x["detail"]]
    doc = state.latest(log.dir)
    m1 = doc["milestones"][0]
    due = {x["test"]: x for x in m1["not_yet_due"]}
    assert due[ac2]["criteria"] == ["AC2"] and due[ac2]["why"].startswith("not yet due")
    assert due[whole]["criteria"] == [] and "required at the final verification" in due[whole]["why"]
    assert whole not in {x["test"] for x in doc["milestones"][-1].get("not_yet_due") or ()}
    assert seen[-1]["final"] and not seen[-1]["acceptance"]["failed"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# Checks that a test naming no criterion that still fails at final is a "Required
# test failed" finding, with no repair, and the loop does not complete.
def test_at_final_a_test_naming_no_criterion_is_required(tmp_path):
    good = json.loads((F / "milestones.json").read_text())
    log, agents, seen = _run(tmp_path, [good], extra_test=WHOLE.replace('"ann"', '"zzz"'))
    whole = "tests/test_acceptance.py::test_whole_session_round_trip"
    assert [s["final"] for s in seen if whole in s["acceptance"].get("failed", [])][:1] == [False]
    finals = [x for x in lw.lines(log, "ledger_finding") if x["detail"].endswith(whole)]
    assert finals and finals[0]["detail"].startswith("Required test failed"), finals
    assert not [s for s in agents.seen if getattr(s, "state", "") == "repair"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] != "completed"



# Checks that a test marked "covers: AC4", where AC4 is a records:dependencies
# criterion that tests cannot show, is not due at M1, causes no repair, and is
# required at final.
def test_a_test_marked_for_a_records_criterion_is_not_due_at_its_milestone(tmp_path):
    from harness.models import CriterionCheck

    t = _ticket(F / "ticket.md")
    t = t.model_copy(update={
        "acceptance_criteria": (*t.acceptance_criteria, "No third-party dependencies are added"),
        "criteria_checks": (*t.criteria_checks, CriterionCheck(id="AC4", verify_by="records:dependencies"))})
    plan = json.loads((F / "milestones.json").read_text())
    plan["milestones"][0]["requirement_ids"].append("AC4")
    marked = WHOLE.replace("tmp_path):\n", "tmp_path):\n    # covers: AC4\n", 1)
    log, agents, seen = _run(tmp_path, [plan], extra_test=marked, ticket=t)
    whole = "tests/test_acceptance.py::test_whole_session_round_trip"
    assert whole in seen[0]["acceptance"]["failed"]
    assert not [s for s in agents.seen if getattr(s, "state", "") == "repair"]
    due = {x["test"]: x for x in state.latest(log.dir)["milestones"][0]["not_yet_due"]}
    assert "required at the final verification" in due[whole]["why"], due
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
