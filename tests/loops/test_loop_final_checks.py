# tests/loops/test_loop_final_checks.py
# Purpose: Checks that a refinement loop whose confirmed version fails Haskap's
#   final checks ends honestly: the checks named, the best version kept, and never
#   reported as blocked outside the work.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/loops/test_loop_taken_up_candidate.py,
#   tests/loops/test_loop_wrong_tree_resume.py, tests/ui/test_final_checks_ui.py and
#   tests/ui/test_selector_fix_ui.py import its helpers.
#
# A rubric with no mechanical criterion must not raise a "names no evaluator"
# blocker, and when the final checks fail after the repairs run out the stall is
# diagnosed as final_checks, not as missing input. Uses stand-in agents
# (tests/support/loop_world.py) and a stand-in judge whose final checks fail; the
# engine, the ledger, the diagnosis and the outcome are Haskap's own.

from __future__ import annotations

import asyncio
import json

from harness.decide import ticket_doc
from harness.loop import engine as le
from harness.loop import state
from harness.loop.judge import Verdict
from tests.support import loop_world as lw

RUBRIC = """artifact: document
criteria:
  - id: clarity
    description: "A new user can tell what the tool does and how to run it."
    check: judged
    threshold: 7
    weight: 1
"""
TICKET = """# T-1: Write the README

<!-- haskap-ticket v2 -->

## Problem

Write a README a new user can follow.

## Expected files

- README.md

## Protected files

- rubric/rubric.yaml

## Definition of done

1. README.md meets every criterion of rubric/rubric.yaml at its threshold.

## Acceptance criteria

- AC1: README.md meets every criterion of rubric/rubric.yaml at its threshold

## Rubric

rubric/rubric.yaml

## Notes

(none)
"""
BROWSER = ("gate check required_check:browser_acceptance failed: browser_acceptance: failed "
           "— 2 of 26 assertions failed; replaying the recorded steps without the model "
           "failed the same way.")


# Returns an evaluator answer scoring the clarity criterion `score`, with evidence.
def _evaluation(score: int) -> dict:
    return {"criteria": [{"id": "clarity", "score": score,
                          "evidence": [{"ref": "README.md:1", "quote": "# greet"}],
                          "failing_examples": []}],
            "generic_flags": [], "completion": {"claims_done": [], "evidence": ["README.md:1"],
                                                "uncertainties": [], "unresolved": []}}


# Returns a completeness result with AC1 covered by haskap:measure and the work
# complete.
def _comp() -> dict:
    return {"criteria": [{"id": "AC1", "status": "covered", "verified_by": "haskap:measure",
                          "evidence": [{"kind": "measure", "ref": "rec:loop/measurements"}]}],
            "complete": True, "incomplete": [], "acceptance": {}}


# Returns the quality-refinement phase built by test_loop_workflows_run._phase.
def _phase() -> le.Phase:
    from tests.loops.test_loop_workflows_run import _phase as p

    return p("quality-refinement")


# Runs the README quality-refinement loop with a stand-in judge whose Verdict takes
# the fields in `verdict`.
# Returns: (outcome, audit log, agents, list of judged (candidate id, commit)).
def _run(tmp_path, verdict: dict, *, specialists=None, monkeypatch=None, run_id="run-t1"):
    repo = lw.make_repo(tmp_path, {"README.md": "A tool.\n", "rubric/rubric.yaml": RUBRIC})
    judged: list[tuple[str, str]] = []

    # Stand-in judge: records the candidate and returns a reviewed Verdict with
    # `verdict`'s fields.
    async def judge_fn(**kw):
        judged.append((kw["outcome"].candidate_id, kw["outcome"].commit))
        return Verdict(completeness=_comp(), reviewed=True, **verdict)

    agents = lw.Standin(repo, builds={"produce": [lw.write({"README.md": "# greet\nRun it.\n"})],
                                      "revise": [lw.write({"README.md": "# greet\nRun it now.\n"})]},
                        calls={"score": [_evaluation(9)], "confirm": [_evaluation(9)]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, run_id)
    agents.run_dir = runs / run_id
    ticket, _ = ticket_doc.parse(TICKET)
    out = asyncio.run(le.run(ticket=ticket, config=lw.Config(repo), config_path=tmp_path / "c.yaml",
                             stages=None, audit=log, run_id=run_id, agents=agents,
                             phases=[_phase()], judge_fn=judge_fn))
    return out, log, agents, judged


# Checks that a judged-only rubric raises no "names no evaluator" blocker and the
# loop completes awaiting approval.
def test_a_rubric_with_no_mechanical_criterion_asks_for_no_evaluator(tmp_path):
    out, log, _agents, _judged = _run(tmp_path, {"gate_passed": True, "gate_failures": []})
    doc = state.latest(log.dir)
    said = [b["detail"] for b in doc.get("blockers") or ()]
    assert not [d for d in said if "names no evaluator" in d], said
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    assert out.status == "awaiting_approval"


# Checks that a failing browser acceptance check is sent for repair while repairs
# are left, then diagnosed as final_checks; the outcome is escalated_gate, names
# the failed check, never says "outside" or "Blocked", keeps the last candidate as
# best (not accepted) and the UI words are "Final checks failed".
def test_final_checks_failing_on_the_confirmed_version_end_honestly_with_the_best_kept(tmp_path):
    out, log, agents, judged = _run(tmp_path, {
        "gate_passed": False, "gate_failures": ["required_check:browser_acceptance", "human_approval"],
        "blocking": [BROWSER]})
    # Sent to the builder while repairs were left (the element was there and wrong).
    assert lw.lines(log, "repair_requested") and ("build", "revise") in agents.made
    [stall] = lw.lines(log, "stall_diagnosed")
    assert stall["cause"] == "final_checks", stall
    assert stall["signals"] == ["final check failed: browser acceptance (2 of 26 assertions failed)"]
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["status"] == "escalated_gate" and out.status == "escalated_gate", end
    assert end["detail"].startswith("Final checks failed: The thresholds were met and confirmed, "
                                    "but Haskap's final checks failed on "), end["detail"]
    assert "browser acceptance (2 of 26 assertions failed)" in end["detail"]
    assert "outside" not in end["detail"] and "Blocked" not in end["detail"]
    # The best version is kept on the record, said as not accepted.
    last_cid, last_commit = judged[-1]
    assert end["best"]["candidate_id"] == last_cid and end["best"]["commit"] == last_commit
    assert end["best"]["accepted"] is False and end["best"]["score"] == {"clarity": 9.0}
    assert f"Best version kept: {last_cid}" in end["detail"]
    # The pages say it in the same words.
    from harness.ui import context_view

    assert context_view.outcome_words(end["kind"], end["blueprint"], end["status"]) \
        == "Final checks failed"


# Checks that a required check failing only on the checker's own selectors sends
# nothing to a builder, ends escalated_gate with the checker's words, and keeps
# the judged candidate as best without an accepted flag.
def test_a_checker_only_failure_is_never_a_builder_repair(tmp_path):
    # The gate's words for a required check that could not complete (decide.gate).
    said = ("gate check required_check:browser_acceptance failed: browser_acceptance: incomplete "
            "\u2014 incomplete: 2 of 26 assertions failed only because their selectors matched "
            "nothing on the page (A6, A26); they are tied to no criterion")
    out, log, agents, judged = _run(tmp_path, {
        "gate_passed": False, "gate_failures": ["required_check:browser_acceptance", "human_approval"],
        "checker_side": [said]})
    assert not lw.lines(log, "repair_requested"), "nothing sent to a builder"
    assert ("build", "revise") not in agents.made and len(judged) == 1
    [stall] = lw.lines(log, "stall_diagnosed")
    assert stall["cause"] == "final_checks"
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["status"] == "escalated_gate" and out.status == "escalated_gate"
    assert "browser acceptance (incomplete: 2 of 26 assertions failed only because" in end["detail"]
    # Not blocked by the checker's selectors: still the best, as it is.
    best = state.latest(log.dir)["artifacts"]["best"]
    assert best["candidate_id"] == judged[0][0] and end["best"]["candidate_id"] == judged[0][0]
    assert "accepted" not in end["best"]
    json.dumps(end)


# Checks with the real judge at final that browser acceptance failing only on its
# own unmatched selectors is a gate failure listed as checker-side, not blocking,
# so no revision is asked for.
def test_the_real_judge_routes_the_checker_s_unfound_selectors_away_from_the_producer(tmp_path):
    from types import SimpleNamespace

    from harness.config import GateConfig
    from harness.loop.judge import judge
    from harness.specialists import selector_fix
    from harness.specialists.engine import Hooks
    from harness.specialists.runners import SpecialistResult
    from tests.loops import test_loop_live_faults as lf
    from tests.loops.test_loop_report_builds import WithBuild

    verdicts = []

    # Stand-in specialist hooks: one required browser_acceptance check whose result is
    # always "incomplete" with the selector-fix classification.
    class Checks:
        # Starts with no results.
        def __init__(self):
            self.results: dict = {}

        # Returns the one candidate stage: acceptance by browser_acceptance.
        def candidate_stages(self):
            return [("acceptance", "browser_acceptance")]

        # Returns the required roles: browser_acceptance.
        def required_roles(self):
            return ["browser_acceptance"]

        # Records and returns an incomplete browser acceptance result for the build.
        async def check_candidate(self, ticket, build, round_no, **_kw):
            self.results[build.candidate_id] = [SpecialistResult(
                stage="acceptance", role="browser_acceptance", profile="p", revision=build.commit_sha,
                candidate_id=build.candidate_id, outcome="incomplete", authority="blocking",
                classification=selector_fix.CLASSIFICATION, label="Browser acceptance",
                summary="2 of 26 assertions failed only because their selectors matched nothing on "
                        "the page (A6, A26); they are tied to no criterion")]
            return self.results[build.candidate_id]

        # Returns the required results for a candidate through the real Hooks method.
        def required_results(self, cid):
            return Hooks.required_results(self, cid)

    # Runs the real judge as the final verdict with efficacy shown by the rubric and
    # records the verdict.
    async def final_judge(**kw):
        v = await judge(**{**kw, "final": True, "efficacy": (True, "shown by the rubric")})
        verdicts.append(v)
        return v

    f = lf.FIX / "readme-rubric"
    repo = lf._repo(tmp_path, f / "repo")
    agents = WithBuild(repo, suite=lf._suite(passed=False, collected_nothing=True), efficacy="unverified",
                       builds={"produce": [lf._readme("README-v2.md")], "revise": [lf._readme("README-v1.md")]},
                       calls={"score": [lf._evaluation("v2")], "confirm": [lf._evaluation("v2-confirm")]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    cfg = lw.Config(repo)
    cfg.gate = GateConfig(required_checks=("tests", "efficacy"))
    asyncio.run(le.run(ticket=lf._ticket(f / "ticket.md"), config=cfg, config_path=tmp_path / "c.yaml",
                       stages=SimpleNamespace(specialists=Checks()), audit=log, run_id="run-t1",
                       agents=agents, phases=[_phase()], judge_fn=final_judge))
    [v] = verdicts
    assert v.gate_failures and "required_check:browser_acceptance" in v.gate_failures
    assert any("required_check:browser_acceptance" in x for x in v.checker_side), v
    assert not any("browser_acceptance" in x for x in v.blocking)
    assert ("build", "revise") not in agents.made and not lw.lines(log, "repair_requested")
    # (This stand-in team has no reviewers, so the gate's reviewer checks fail
    # too: Haskap's own, diagnosed first. The outcome's words for the checker's
    # failure alone are test_a_checker_only_failure_is_never_a_builder_repair's.)
