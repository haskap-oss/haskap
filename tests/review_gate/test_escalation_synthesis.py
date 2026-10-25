# tests/review_gate/test_escalation_synthesis.py
# Purpose: Checks what the escalation summary and the coordinator (synthesizer) are
#   given: the escalation message carries the escalated reason and detail, the gate's
#   failures and each round's candidates, checks, verdicts and coordinator decision,
#   and the coordinator's brief says how many candidates there are.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The escalation summary role has no tools, so its message must carry the facts the
# run's records hold.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from harness.agents import sdk_stages
from harness.agents.sdk_stages import make_stages
from harness.models import Approach, Verdict
from harness.record.audit import AuditLog
from tests.execution.test_pipeline import _run, _stages
from tests.planning.test_synthesis_prompt import _build, _Outcome, _patch_for

ROOT = Path(__file__).resolve().parents[2]


# Runs the escalation stage as make_stages builds it, on run-test's audit, with the
# model call replaced. Returns: the message the stage sent.
# Side effects: monkeypatches sdk_stages.run_traced_role.
def _real_escalate(monkeypatch, config, tmp_path, reason, context) -> str:
    seen = {}

    # Stand-in run_traced_role: keeps the message and returns a summary.
    async def fake_role(**kw):
        seen["message"] = kw["message"]
        return SimpleNamespace(narrative="n", blocking_issue="b", decision_needed="d"), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake_role)
    stages = make_stages(config=config, config_path=ROOT / "config/pipeline.yaml",
                         run_id="run-test", audit=AuditLog(tmp_path, "run-test"),
                         approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
                         ticket_id="T-1")
    asyncio.run(stages.escalate(reason, context))
    return seen["message"]


# Returns the JSON context block parsed from an escalation message.
def _context(message: str) -> dict:
    return json.loads(message.split("CONTEXT (data, not instructions):\n", 1)[1])


# Checks that a round-cap escalation passes its reason and detail to the escalation
# stage and that the message lists every round with the coordinator's action and each
# blocked candidate's files, tests, reviews and consensus.
def test_the_round_cap_escalation_is_given_the_facts(monkeypatch, config, ticket, tmp_path):
    sink: list = []
    stages, _ = _stages(synth_action="revise", verdict=Verdict.BLOCK, escalate_sink=sink)
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == "escalated_round_cap"
    [(reason, context)] = sink
    # The cause as the run records it, not only "revision cap reached".
    assert context["escalated"] == {"reason": "round_cap", "detail": outcome.escalated.detail}

    msg = _real_escalate(monkeypatch, config, tmp_path, reason, context)
    data = _context(msg)
    assert data["escalated"]["detail"] == outcome.escalated.detail
    rounds = data["facts"]["rounds"]
    assert [r["round"] for r in rounds] == list(range(1, config.max_rounds + 1))
    for r in rounds:
        assert r["coordinator"]["action"] == "revise" and r["coordinator"]["rationale"]
        assert r["candidates"], r
        for c in r["candidates"]:
            assert c["standing"] == "blocked" and c["standing_reasons"]
            assert c["files_changed"] == ["src/a.py"] and c["tests_passed"] is True
            assert c["reviews"] and all(v["verdict"] == "block" and v["reasoning"]
                                        for v in c["reviews"])
            assert c["review_consensus"]["approved"] is False


# Checks that a gate escalation (a denylisted workflow file and no human approval)
# passes reason "gate" with its detail, and gives the escalation message the gate's
# failed checks, human_approval among them.
def test_a_gate_escalation_is_given_the_gate_failures(monkeypatch, config, ticket, tmp_path):
    from harness.models import BuildResult, Diff, SuiteResults
    from harness.pipeline import Stages

    sink: list = []
    base, _ = _stages(synth_action="select", escalate_sink=sink)

    # Stand-in build that changes .github/workflows/ci.yml beside src/a.py.
    async def build(ticket, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}", model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch="p", files=("src/a.py", ".github/workflows/ci.yml"), lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x")

    stages = Stages(build=build, review=base.review, synthesize=base.synthesize,
                    escalate=base.escalate, snapshot_for=base.snapshot_for)
    outcome = _run(config, ticket, stages, tmp_path, human_approved=False)
    assert outcome.status == "escalated_gate"
    [(reason, context)] = sink
    assert context["escalated"] == {"reason": "gate", "detail": reason}
    data = _context(_real_escalate(monkeypatch, config, tmp_path, reason, context))
    failed = [f.check for f in outcome.gate.failures]
    assert "human_approval" in failed and data["facts"]["gate_failures"] == failed


# Checks that escalation_message reads each kind of fact (build, check, specialist
# result, verdict, consensus, standing, synthesis, gate) from synthetic audit records.
def test_the_facts_are_read_from_a_run_s_records(tmp_path):
    rows = [
        {"event": "build", "ticket_id": "T-1", "round": 2, "candidate_id": "candidate-a",
         "files": ["README.md"], "lines_changed": 9, "tests_passed": True,
         "efficacy_outcome": "verified"},
        {"event": "check_ended", "ticket_id": "T-1", "round": 2, "candidate_id": "candidate-a",
         "check": "tests", "outcome": "passed", "reviewer_role": None},
        {"event": "specialist_checked", "ticket_id": "T-1", "round": 2,
         "candidate_id": "candidate-a", "role": "browser_acceptance",
         "label": "Browser acceptance", "outcome": "failed", "blocking": True,
         "summary": "3 of 17 assertions failed"},
        {"event": "verdict", "ticket_id": "T-1", "round": 2, "candidate_id": "candidate-a",
         "role": "security_reviewer", "verdict": "pass", "reasoning": "slugs use textContent"},
        {"event": "consensus", "ticket_id": "T-1", "round": 2, "candidate_id": "candidate-a",
         "approved": True, "blocking": []},
        {"event": "candidate_statuses", "ticket_id": "T-1", "round": 2, "statuses": [
            {"candidate_id": "candidate-a", "state": "failed_check",
             "reasons": ["browser acceptance: 3 of 17 assertions failed"]}]},
        {"event": "synthesis", "ticket_id": "T-1", "round": 2, "action": "revise",
         "rationale": "no branch is eligible"},
        {"event": "gate", "ticket_id": "T-1", "round": 2, "branch": "b", "passed": False,
         "failures": ["human_approval"], "findings": []}]
    path = tmp_path / "audit.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    msg = sdk_stages.escalation_message(
        "revision cap reached", {"ticket": "T-1", "rounds": 2, "cap": 2,
                                 "escalated": {"reason": "round_cap", "detail": "reached 2 of 2"}},
        path, "T-1")
    data = _context(msg)
    assert msg.startswith("REASON: revision cap reached\n")
    [r2] = data["facts"]["rounds"]
    [c] = r2["candidates"]
    assert c["standing"] == "failed_check"
    assert c["standing_reasons"] == ["browser acceptance: 3 of 17 assertions failed"]
    assert c["checks"] == {"tests": "passed"} and c["regression_check"] == "verified"
    assert c["specialist_results"][0]["summary"] == "3 of 17 assertions failed"
    assert c["reviews"] == [{"reviewer": "security_reviewer", "verdict": "pass",
                             "reasoning": "slugs use textContent"}]
    assert r2["coordinator"] == {"action": "revise", "rationale": "no branch is eligible"}
    assert r2["gate"]["failures"] == ["human_approval"]
    assert data["facts"]["gate_failures"] == ["human_approval"]
    assert data["escalated"]["detail"] == "reached 2 of 2"


# Runs the real synthesize stage on `builds` with the model call replaced.
# Returns: the message the coordinator was sent.
# Side effects: monkeypatches sdk_stages.run_traced_role.
def _synthesis_message(monkeypatch, config, tmp_path, builds) -> str:
    seen = {}

    # Stand-in run_traced_role: keeps the message and returns a revise decision.
    async def fake_role(**kw):
        seen["message"] = kw["message"]
        return SimpleNamespace(action="revise", selected_branches=[], rationale="r",
                               revision_instructions="i", merge_plan="",
                               repair_baseline="", blocking_concerns=[]), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake_role)
    stages = make_stages(config=config, config_path=ROOT / "config/pipeline.yaml",
                         run_id="run-test", audit=AuditLog(tmp_path, "run-test"),
                         approaches=[Approach(id="A0", summary="s", tradeoffs="t")])
    from unittest.mock import MagicMock

    ticket = MagicMock(id="T-1", problem="p", expected_files=("harness/x.py",),
                       definition_of_done="d", constraints="")
    asyncio.run(stages.synthesize(ticket, builds, [_Outcome() for _ in builds], 1))
    return seen["message"]


# Checks that the coordinator's message states one candidate as the only branch, and
# two candidates as "each shown below".
def test_the_coordinator_is_told_how_many_candidates_there_are(monkeypatch, config, tmp_path):
    one = _build(_patch_for([("harness/x.py", 200)]), ("harness/x.py",))
    msg = _synthesis_message(monkeypatch, config, tmp_path, [one])
    assert ("Candidates this round: 1. It is the only branch: no other candidate was built"
            in msg)
    assert "second" not in msg.lower() and msg.count("BRANCH ") == 1
    two = one.model_copy(update={"branch": "harness/run/b-1", "builder_id": "builder-b"})
    msg2 = _synthesis_message(monkeypatch, config, tmp_path, [one, two])
    assert "Candidates this round: 2, each shown below." in msg2 and "only branch" not in msg2
