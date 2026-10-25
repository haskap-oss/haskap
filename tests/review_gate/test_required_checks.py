# tests/review_gate/test_required_checks.py
# Purpose: Checks that a required check that cannot complete keeps a candidate from
#   approval wherever approval is decided (candidate standing and selection, the
#   deterministic gate), and that it is neither a block nor a pass.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.decide.gate import evaluate
from harness.models import ConsensusOutcome, Diff, SynthesisDecision
from harness.specialists.engine import Hooks
from harness.specialists.runners import SpecialistResult
from tests.execution.test_repair_rounds import _of, _run, _stages
from tests.support.reviews import GATE_PASSED


# Returns a browser acceptance SpecialistResult for candidate `cid` with `outcome`.
def _result(cid: str, outcome: str, *, blocking=False, classification="", authority="blocking"):
    return SpecialistResult(stage="acceptance", role="browser_acceptance", profile="p",
                            candidate_id=cid, revision="r" * 40, outcome=outcome,
                            authority=authority, summary=f"{outcome} summary", blocking=blocking,
                            classification=classification, label="Browser acceptance")


# Builds engine Hooks without running __init__, holding `results` and one browser
# acceptance specialist of the given authority kind.
def _hooks(results: dict[str, list[SpecialistResult]], authority="blocking") -> Hooks:
    h = Hooks.__new__(Hooks)
    profile = SimpleNamespace(role="browser_acceptance", authority=SimpleNamespace(kind=authority))
    h.team = SimpleNamespace(specialists=[SimpleNamespace(role="browser_acceptance", profile=profile)])
    h.results = results
    return h


# Checks Hooks.incomplete_for and required_results: only passed completes the check,
# environment and inconclusive results are incomplete, a failure blocks, a missing run
# is incomplete, and an advisory check is not required.
def test_only_a_pass_completes_a_required_check():
    h = _hooks({"c-pass": [_result("c-pass", "passed")],
                "c-env": [_result("c-env", "incomplete", classification="environment")],
                "c-flaky": [_result("c-flaky", "inconclusive")],
                "c-fail": [_result("c-fail", "failed", blocking=True)],
                "c-none": []})
    assert h.incomplete_for("c-pass") == []
    assert h.incomplete_for("c-env") == [("browser acceptance: incomplete (environment): "
                                          "incomplete summary")]
    assert h.incomplete_for("c-flaky")[0].startswith("browser acceptance: inconclusive")
    assert h.incomplete_for("c-fail") == [], "a failure blocks; it is not also incomplete"
    assert h.incomplete_for("c-none") == ["browser acceptance: did not run on this revision"]
    assert h.required_results("c-pass")["browser_acceptance"][0] is True
    assert h.required_results("c-env")["browser_acceptance"][0] is None
    assert h.required_results("c-fail")["browser_acceptance"][0] is False
    assert _hooks({"c": []}, authority="advisory").incomplete_for("c") == [], \
        "an advisory check is not required"


# Stand-in specialist engine for the pipeline: each candidate's browser acceptance
# outcome comes from outcome_of(approach id, round); results are kept in real Hooks.
class _Specialists:
    # Stores outcome_of and an empty Hooks.
    def __init__(self, outcome_of):
        self.outcome_of, self.hooks = outcome_of, _hooks({})

    # No work before the rounds.
    async def before_rounds(self, ticket):
        return None

    # No work between rounds.
    async def between_rounds(self, ticket, round_no):
        return None

    # Records and returns the browser acceptance result outcome_of gives this candidate.
    async def check_candidate(self, ticket, build, round_no):
        outcome, cls = self.outcome_of(build.candidate_id.removeprefix("candidate-"), round_no)
        r = _result(build.candidate_id, outcome, classification=cls)
        self.hooks.results[build.candidate_id] = [r]
        return [r]

    # Returns no extra candidate stages.
    def candidate_stages(self):
        return []

    # Delegates to Hooks.incomplete_for.
    def incomplete_for(self, cid):
        return self.hooks.incomplete_for(cid)

    # Delegates to Hooks.required_results.
    def required_results(self, cid):
        return self.hooks.required_results(cid)


# Returns `stages` with its specialists replaced.
def _with(stages, specialists):
    import dataclasses

    return dataclasses.replace(stages, specialists=specialists)


# Checks that the candidate whose browser acceptance was incomplete is marked
# check_incomplete and not selected, with no reviewer block, and that the gate's
# finding for the selected candidate names the revision it passed on.
def test_the_candidate_whose_required_check_could_not_complete_is_not_selected(config, ticket,
                                                                                tmp_path):
    spec = _Specialists(lambda a, r: ("incomplete", "environment") if a == "A0" else ("passed", ""))
    outcome, entries = _run(config, ticket, _with(_stages(tests_pass=lambda a, r: True), spec),
                            tmp_path)
    assert outcome.status == GATE_PASSED and outcome.selected_branches == ("harness/run/A1-1",)
    [statuses] = _of(entries, "candidate_statuses")
    by = {s["candidate_id"]: s for s in statuses["statuses"]}
    assert by["candidate-A0"]["state"] == "check_incomplete"
    assert by["candidate-A0"]["reasons"] == [
        "check incomplete: browser acceptance: incomplete (environment): incomplete summary"]
    assert not any(v["verdict"] == "block" for v in _of(entries, "verdict")), "not a reviewer block"
    [gate] = _of(entries, "gate")
    [browser] = [f for f in gate["findings"] if f["check"] == "required_check:browser_acceptance"]
    assert browser["passed"] and ("r" * 12) in browser["detail"], "names the revision it passed on"


# Checks that a synthesizer selecting a check_incomplete candidate is refused as
# not_eligible every round, the ticket escalates at the round cap, and no gate runs.
def test_a_coordinator_cannot_select_a_candidate_whose_required_check_is_incomplete(
        config, ticket, tmp_path):
    spec = _Specialists(lambda a, r: ("incomplete", "change_dependency"))
    # Stand-in decision: selects the first build's branch.
    def pick(builds, r):
        return SynthesisDecision(action="select", selected_branches=(builds[0].branch,),
                                 rationale="it looks fine")
    outcome, entries = _run(config, ticket, _with(_stages(tests_pass=lambda a, r: True,
                                                          decide=pick), spec), tmp_path)
    assert outcome.status == "escalated_round_cap"
    assert outcome.escalated.reason == "round_cap"
    last = _of(entries, "candidate_statuses")[-1]["statuses"]
    assert last and {s["state"] for s in last} == {"check_incomplete"}
    refused = _of(entries, "selection_refused")
    assert refused and all(e["reason"] == "not_eligible" for e in refused)
    assert "browser acceptance" in refused[0]["detail"]
    assert not _of(entries, "gate"), "nothing reached the gate"


# Checks that the gate fails a required browser_acceptance result of None and reports
# its incomplete detail.
def test_the_gate_fails_a_required_check_that_could_not_complete(config):
    out = evaluate(diff=Diff(patch="p", files=("a.py",), lines_changed=1),
                   outcome=ConsensusOutcome(branch="b", verdicts=(), approved=True, blocking_roles=()),
                   check_results={"tests": True, "efficacy": True, "secrets_scan": True,
                                  "dependency_scan": True, "browser_acceptance": None},
                   check_details={"browser_acceptance": "incomplete: the build needs the network"},
                   human_approved=True, config=config.gate,
                   also_required=("browser_acceptance",))
    [f] = [f for f in out.findings if f.check == "required_check:browser_acceptance"]
    assert not f.passed and f.detail.startswith("browser_acceptance: incomplete")
    assert not out.passed


# Checks that a required check missing from the results fails the gate and a true
# result passes it.
@pytest.mark.parametrize("missing", [True, False])
def test_a_required_check_with_no_result_fails_the_gate(config, missing):
    results = {"tests": True} if missing else {"tests": True, "browser_acceptance": True}
    out = evaluate(diff=Diff(patch="p", files=("a.py",), lines_changed=1),
                   outcome=ConsensusOutcome(branch="b", verdicts=(), approved=True, blocking_roles=()),
                   check_results=results, human_approved=True,
                   config=config.gate.model_copy(update={"required_checks": ("tests",)}),
                   also_required=("browser_acceptance",))
    [f] = [f for f in out.findings if f.check == "required_check:browser_acceptance"]
    assert f.passed is (not missing)
