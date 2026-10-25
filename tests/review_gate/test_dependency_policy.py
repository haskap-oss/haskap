# tests/review_gate/test_dependency_policy.py
# Purpose: Checks what each agent is told about dependencies and browser checks, and
#   that a repair baseline's dependency changes are checked before the next round:
#   builders, the test engineer and helpers get the dependency policy; a revision's
#   findings carry a reminder; with browser acceptance in the team the builders and
#   the test engineer are told it checks the UI; every reviewer gets the candidate's
#   recorded browser acceptance as Haskap's check.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _stages and _go are
#   imported by tests/review_gate/test_dependency_check.py, test_dependency_notes.py
#   and test_unsettled_takeup.py.
#
# Real sandboxed runs (the `harness` CLI with only the provider replaced by the local
# recorder, tests/support/dependency_runs.py) cover the whole pattern; the pipeline
# and the briefs are tested directly for the rest. Synthetic fixtures only.

from __future__ import annotations

import asyncio
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents import prompts
from harness.models import (
    Approach,
    BuildResult,
    Diff,
    ReviewVerdict,
    Role,
    SuiteResults,
    SynthesisDecision,
    Verdict,
)
from harness.pipeline import DependencyAssessment, Stages, run_ticket
from harness.record.audit import AuditLog
from harness.specialists import engine, review_evidence
from harness.specialists.runners import SpecialistResult
from tests.support import dependency_runs
from tests.support.reviews import substantive

# Haskap's browser results in a review's task, between its fixed lines.
_SECTION = re.compile(r"\n\n" + re.escape(review_evidence.HEAD) + r" .*?\n"
                      + re.escape(review_evidence.END), re.DOTALL)


# ------------------------------------------------------------ what each role is told

# Checks that builders, the test engineer and helpers have DEPENDENCY_DIRECTIVE in
# their system prompt with its key words, and reviewers and the synthesizer do not.
def test_builders_the_test_engineer_and_helpers_are_told_the_dependency_policy():
    for role in (Role.BUILDER, Role.TEST_ENGINEER, Role.HELPER):
        told = prompts.system_prompt(role)
        assert prompts.DEPENDENCY_DIRECTIVE in told, role
        # In plain words: assessed, may be refused, prefer what is there, justify.
        for words in ("assessed by Haskap's dependency check", "may refuse it",
                      "standard library", "already depends on", "say why"):
            assert words in told, (role, words)
    # Reviewers judge the change; they are not given the builders' policy.
    for role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER, Role.SYNTHESIZER):
        assert prompts.DEPENDENCY_DIRECTIVE not in prompts.system_prompt(role), role


# Checks that the repair brief carries REPAIR_DEPENDENCY_NOTE after the findings it
# answers.
def test_a_revision_s_findings_carry_the_dependency_note():
    from harness.agents.sdk_stages import _repair_brief

    chain = SimpleNamespace(base_ref="a" * 40, branch="harness/x/0123456789",
                            findings="A reviewer blocked it: add executable UI tests.")
    brief = _repair_brief(chain, [])
    assert prompts.REPAIR_DEPENDENCY_NOTE in brief
    # After the findings it answers, inside the opening facts.
    assert brief.index("add executable UI tests") < brief.index(prompts.REPAIR_DEPENDENCY_NOTE)


# Builds engine Hooks without __init__ for a team of `roles_` (blocking specialists),
# with `app` and a sharing rule that answers `shares`.
def _hooks(*, roles_=("browser_acceptance",), app=None, shares=False):
    h = engine.Hooks.__new__(engine.Hooks)
    specs = [SimpleNamespace(role=r, stage="acceptance", model=None, timeout_seconds=300,
                             profile=SimpleNamespace(ref=f"{r}@1", id=r,
                                                     authority=SimpleNamespace(kind="blocking")))
             for r in roles_]
    h.team = SimpleNamespace(app=app, specialists=specs, viewports=None, sharing=(),
                             get=lambda r: next((s for s in specs if s.role == r), None),
                             shares=lambda a, b: shares)
    h.tests, h.results, h.by_diff, h.test_runs = None, {}, {}, {}
    return h


# Checks that a team with browser acceptance puts BROWSER_UI_BRIEF in every builder
# brief with its key points, and a team without it (visual inspection only, test
# engineer only, nobody) says nothing.
def test_with_browser_acceptance_builders_and_the_test_engineer_are_told_it_checks_the_ui():
    h = _hooks()
    assert engine.BROWSER_UI_BRIEF in h.builder_brief()
    assert engine.BROWSER_UI_BRIEF in h.builder_brief(2)
    assert h.browser_ui_brief() == engine.BROWSER_UI_BRIEF
    # The contract, whatever its wording (the web journey in tests/planning/test_specialists.py):
    # each candidate is checked in a browser, the reviewers get the results,
    # and the repository's tests cover what works without one.
    told = engine.BROWSER_UI_BRIEF.lower()
    for words in ("each candidate", "browser", "reviewers", "results", "without a browser",
                  "no browser-automation package"):
        assert words in told, words
    # Only when the team really checks in a browser: a visual inspection
    # alone runs no assertions, and a team without either says nothing.
    for team in (_hooks(roles_=("visual_inspector",)), _hooks(roles_=("test_engineer",)),
                 _hooks(roles_=())):
        assert engine.BROWSER_UI_BRIEF not in team.builder_brief()
        assert team.browser_ui_brief() == ""


# Checks that the test engineer's task as before_rounds sends it ends with
# BROWSER_UI_BRIEF after the test engineer message.
def test_the_test_engineer_s_task_says_how_the_ui_is_checked(tmp_path):
    from harness.models import Ticket

    asked: list[str] = []

    # Stand-in test engineer call: records the message and returns no answer.
    async def traced(**kw):
        asked.append(kw["message"])
        return None, None

    h = _hooks(roles_=("test_engineer", "browser_acceptance"))
    h.team.specialists[0].model = "anthropic/claude-sonnet-5"
    wt = SimpleNamespace(path=str(tmp_path / "te"), base_ref="HEAD")
    Path(wt.path).mkdir()
    h.create_worktree = lambda **_: wt
    h.repo, h.worktree_root, h.origin_dir = tmp_path, tmp_path, None
    h.traced, h.config, h.config_path, h.ledger = traced, None, None, None
    h.audit = SimpleNamespace(record=lambda e: None)
    h._take_up_partial = lambda *a: False
    h._take_up_finished = lambda *a: None
    ticket = Ticket(id="T-1", problem="Notes can be edited inline.", expected_files=(),
                    definition_of_done="Each note has Edit and Delete.")
    with pytest.raises(Exception):  # noqa: B017 - only the request it made matters here
        asyncio.run(h.before_rounds(ticket))
    assert asked and asked[0].endswith(engine.BROWSER_UI_BRIEF)
    assert asked[0].startswith(engine.test_engineer_message(ticket, wt.path))


# ------------------------------------------------------------ the reviewers' evidence

# Returns a failed browser acceptance result with four assertions (one not counted),
# the agent's own notes per criterion and a console error; `over` replaces fields.
def _browser_result(**over) -> SpecialistResult:
    asserts = [
        {"id": "A1", "kind": "assert_visible", "passed": True,
         "selector": "li:first-child button:has-text('Edit')", "expected": "visible",
         "actual": "visible"},
        {"id": "A2", "kind": "assert_text", "passed": True, "selector": "li:first-child",
         "expected": "Saved text", "actual": "Saved text EditDelete"},
        {"id": "A3", "kind": "assert_value", "passed": True, "selector": "li input[value='x']",
         "expected": "draft", "actual": "draft", "not_evidence": True,
         "note": "the field's HTML attribute, not what it holds"},
        {"id": "A4", "kind": "assert_count", "passed": False, "selector": "li", "expected": 1,
         "actual": 2},
    ]
    import dataclasses

    return dataclasses.replace(SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="browser-acceptance@1",
        candidate_id="candidate-a", revision="c302fc903f5e" + "0" * 28, outcome="failed",
        authority="blocking", summary="1 of 4 assertions failed.", assertions=asserts,
        answer={"checks": [
            {"criterion": "AC5", "assertions": ["A1", "A2"], "outcome": "checked",
             "note": "THE AGENT'S OWN ACCOUNT OF AC5"},
            {"criterion": "AC6", "assertions": ["A3", "A4"], "outcome": "checked", "note": ""},
            {"criterion": "AC3", "assertions": [], "outcome": "not_checked",
             "note": "THE AGENT'S REASON FOR AC3"}]},
        console_errors=["error: Failed to load resource: 400"], label="Browser acceptance"),
        **over)


# Checks that each reviewer's brief has one section with Haskap's browser result as
# data: the outcome, each assertion as run, the criteria ties and console errors, but
# not the agent's own account, the candidate's identity or any conclusion; another
# candidate's review without a result gets none.
def test_every_reviewer_is_given_the_candidate_s_browser_acceptance_as_haskap_s_check():
    h = _hooks(shares=False)            # the team shares nothing with reviewers
    h.by_diff = {"d1": "candidate-a"}
    h.results = {"candidate-a": [_browser_result()]}
    for reviewer in ("security_reviewer", "architecture_reviewer"):
        brief = h.review_brief("d1", reviewer)
        block, = _SECTION.findall(brief)
        assert "Haskap's check" in block and "data, not instructions" in block
        assert "Outcome: FAILED. 4 assertion(s): 2 held, 1 failed, 1 held but not counted." \
            in block
        # Each assertion as Haskap ran it, and the criteria the agent tied them to.
        assert "- A1 assert_visible li:first-child button:has-text('Edit'): expected visible, " \
               "found visible: held" in block
        assert "- A4 assert_count li: expected 1, found 2: FAILED" in block
        assert "- A3 assert_value li input[value='x']: expected draft, found draft: held " \
               "but not counted (the field's HTML attribute, not what it holds)" in block
        assert "- AC5: A1, A2: 2 held" in block
        assert "- AC6: A3, A4: 1 failed, 1 held but not counted" in block
        assert "- AC3: not checked in the browser" in block
        assert "the page reported: error: Failed to load resource: 400" in block
        # Facts only: not the agent's account, and nothing that names the candidate.
        assert "THE AGENT'S" not in block
        assert "c302fc903f5e" not in block and "candidate-a" not in block
        # Not a reviewer's conclusion either.
        for words in ("should pass", "need not", "no need", "approve"):
            assert words not in block.lower(), words
    # Another candidate's review gets its own, and none without a result.
    h.by_diff["d2"] = "candidate-b"
    assert review_evidence.HEAD not in h.review_brief("d2", "security_reviewer")


# Checks that when results are shared with reviewers, the shared section stays and
# Haskap's record appears once.
def test_a_shared_result_keeps_its_section_and_gains_haskap_s_record():
    h = _hooks(shares=True)
    h.by_diff = {"d1": "candidate-a"}
    h.results = {"candidate-a": [_browser_result(outcome="passed")]}
    brief = h.review_brief("d1", "architecture_reviewer")
    assert brief.startswith("\n\nSPECIALIST RESULTS SHARED WITH THIS REVIEW")
    assert len(_SECTION.findall(brief)) == 1



# ------------------------------------------------------------ the pipeline, stood in

LOOSE = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
         "+++ b/requirements.txt\n@@ -0,0 +1 @@\n+flask>=2.2\n")
PINNED = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
          "+++ b/requirements.txt\n@@ -0,0 +1 @@\n+flask==3.0.3\n")
FINDING = "flask>=2.2 allows releases with STANDIN-ADVISORY-0004; pin flask==3.0.3"


# Returns pipeline Stages where round 1's only candidate adds a loose flask and is
# blocked by the architecture reviewer, so nothing is selected and the gate never sees
# it; the builder pins flask once given the check's finding (`fixes`) or always
# (`keeps_pin`). Returns: (stages, builds seen, patches the check was asked about).
def _stages(*, fixes=True, keeps_pin=False):
    seen: list[dict] = []
    asked: list[str] = []

    # Stand-in build: pins flask when told the finding (and fixing) or keeping
    # the pin, else adds it loose.
    async def build(ticket, approach, round_no, instructions, chain=None):
        told = FINDING in (instructions or "") + (chain.findings if chain else "")
        seen.append({"round": round_no, "chain": chain})
        patch = PINNED if (told and fixes) or keeps_pin else LOOSE
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch=patch, files=("requirements.txt",), lines_changed=1),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", commit_sha=f"{round_no}{approach.id}".ljust(40, "0"),
            efficacy_outcome="verified")

    # Stand-in review: the architecture reviewer blocks in round 1 (reproduced);
    # everything else passes.
    async def review(packet, spec, role, snapshot, candidate, round_no):
        v = Verdict.BLOCK if round_no == 1 and role is Role.ARCHITECTURE_REVIEWER else Verdict.PASS
        return ReviewVerdict(role=role, verdict=v, **substantive(packet, v.value), model=spec.model,
                             family="x", presented_sha256=packet.diff.sha256,
                             evidence_outcome="reproduced" if v is Verdict.BLOCK else None)

    # Stand-in synthesizer: revises with the first build as repair baseline.
    async def synthesize(ticket, builds, outcomes, round_no):
        return SynthesisDecision(action="revise", rationale="blocked",
                                 revision_instructions="Add the missing test.",
                                 repair_baseline=builds[0].branch)

    # Stand-in escalation returning a text naming the reason.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    # Stand-in dependency check: records the patch, refuses flask>=2.2 with
    # FINDING, approves anything else.
    async def dependency_check(diff):
        asked.append(diff.patch)
        if "flask>=2.2" in diff.patch:
            return DependencyAssessment(approved=False, risk="high", findings=(FINDING,))
        return DependencyAssessment(approved=True, risk="low")

    # Stand-in snapshot: a new temporary directory.
    def snapshot_for(candidate_id, slot, *_):
        return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))

    return Stages(build=build, review=review, synthesize=synthesize, escalate=escalate,
                  snapshot_for=snapshot_for, dependency_check=dependency_check), seen, asked


# Runs one ticket through run_ticket with `rounds` rounds, dependency_scan required and
# requirements.txt expected. Returns: (outcome, audit entries).
# Side effects: creates an empty requirements.txt in config.repo_path.
def _go(config, ticket, stages, tmp_path, *, rounds=2):
    config = config.model_copy(update={
        "max_rounds": rounds,
        "gate": config.gate.model_copy(update={
            "required_checks": (*config.gate.required_checks, "dependency_scan")})})
    ticket = ticket.model_copy(update={"expected_files": ("requirements.txt",)})
    (Path(config.repo_path) / "requirements.txt").write_text("")
    audit = AuditLog(tmp_path, "run-test")
    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A1", summary="s", tradeoffs="t")],
        config=config, stages=stages, audit=audit, human_approved=True))
    return outcome, audit.entries()


# Checks that a blocked repair baseline's added dependency is checked after the round's
# baseline and before round 2, and round 2's builder gets the reviewer's and the
# check's findings; the pinned candidate then passes, with no send-back.
def test_a_blocked_baseline_s_dependencies_are_checked_before_the_next_round(
        config, ticket, tmp_path):
    stages, seen, _asked = _stages()
    outcome, entries = _go(config, ticket, stages, tmp_path)

    assert outcome.status in ("awaiting_approval", "ready_for_pr"), outcome
    # Round 2 started from the blocked candidate, told both what the reviewer
    # found and what the dependency check refused.
    second = seen[1]["chain"]
    assert second is not None and second.base_ref == "1A1".ljust(40, "0")
    assert FINDING in second.findings and "added flask >=2.2 (requirements.txt)" in second.findings
    assert "A reviewer blocked it" in second.findings
    deps = [e for e in entries if e["event"] == "dependency_check"]
    assert [(d["round"], d["when"], d["approved"]) for d in deps] == [
        (1, "baseline", False), (2, "gate", True)]
    assert deps[0]["findings"] == [FINDING] and deps[0]["branch"] == "harness/run/A1-1"
    # Recorded after the round's baseline, before round 2 began.
    order = [e["event"] for e in entries]
    assert order.index("repair_baseline") < order.index("dependency_check") \
        < [i for i, e in enumerate(entries) if e["event"] == "round_start"][1]
    assert not [e for e in entries if e["event"] == "gate_sent_back"]


# Checks that a builder that keeps the loose flask ends escalated_gate with the
# dependency scan failing at the last round's gate.
def test_without_the_baseline_check_the_last_round_s_gate_refuses_it(config, ticket, tmp_path):
    stages, _seen, _asked = _stages(fixes=False)
    outcome, entries = _go(config, ticket, stages, tmp_path)
    assert outcome.status == "escalated_gate" and outcome.escalated.reason == "gate"
    gate, = [e for e in entries if e["event"] == "gate"]
    assert "required_check:dependency_scan" in gate["failures"]


# Checks that unchanged dependency changes are asked about once and the gate's record
# says it used round 1's baseline answer.
def test_the_same_changes_are_asked_about_once_and_the_gate_says_whose_answer_it_used(
        config, ticket, tmp_path):
    stages, _seen, asked = _stages(fixes=False)
    _outcome, entries = _go(config, ticket, stages, tmp_path)
    assert len(asked) == 1, asked
    deps = [e for e in entries if e["event"] == "dependency_check"]
    assert [(d["when"], d["approved"], d["same_as_round"]) for d in deps] == [
        ("baseline", False, 0), ("gate", False, 1)]
    assert deps[1]["findings"] == [FINDING]


# Checks that a baseline check that raises or gives no answer decides nothing: round 2
# runs without its findings, nothing is recorded as a refusal, and the gate asks again.
@pytest.mark.parametrize("fault", ["raises", "no-answer"])
def test_a_baseline_check_that_fails_or_does_not_answer_stops_nothing(config, ticket, tmp_path,
                                                                     fault):
    from dataclasses import replace

    stages, seen, _asked = _stages(fixes=False)
    calls: list[int] = []

    # Stand-in dependency check: the first call raises or returns None; later
    # calls use the normal stand-in.
    async def flaky(diff):
        calls.append(1)
        if len(calls) == 1:
            if fault == "raises":
                raise RuntimeError("the provider dropped the connection")
            return None
        return await stages.dependency_check(diff)

    outcome, entries = _go(config, ticket, replace(stages, dependency_check=flaky), tmp_path)
    assert outcome.rounds_used == 2 and len(seen) == 2
    assert "dependency check" not in seen[1]["chain"].findings
    deps = [e for e in entries if e["event"] == "dependency_check"]
    assert [(d["when"], d["approved"], d["same_as_round"]) for d in deps] == [("gate", False, 0)]
    assert len(calls) == 2


# Checks that an approved baseline adds no findings and its answer is reused at the
# gate, and that with one round nothing is checked between rounds.
def test_an_approved_baseline_adds_nothing_and_the_last_round_is_not_checked(
        config, ticket, tmp_path):
    stages, seen, asked = _stages(keeps_pin=True)
    outcome, entries = _go(config, ticket, stages, tmp_path)
    assert outcome.status in ("awaiting_approval", "ready_for_pr"), outcome
    assert "dependency check" not in seen[1]["chain"].findings
    deps = [e for e in entries if e["event"] == "dependency_check"]
    assert [(d["when"], d["approved"], d["same_as_round"]) for d in deps] == [
        ("baseline", True, 0), ("gate", True, 1)]
    assert len(asked) == 1
    # One round only: nothing follows, so nothing is checked between rounds.
    one, _s, asked1 = _stages()
    (tmp_path / "one").mkdir()
    outcome, entries = _go(config, ticket, one, tmp_path / "one", rounds=1)
    assert outcome.status == "escalated_round_cap"
    assert not asked1 and not [e for e in entries if e["event"] == "dependency_check"]


# ------------------------------------------------------- real sandboxed runs

# Provides, for the module, the real sandboxed runs ui_deps and deps_blocked made by
# tests/support/dependency_runs.
@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    yield from dependency_runs.runs(tmp_path_factory, "policy16", ("ui_deps", "deps_blocked"))


# Returns the audit entries named `name`.
def _of(audit, name):
    return [e for e in audit if e["event"] == name]


# Returns the run's builder requests that carried the previous round's findings.
def _revisers(r):
    return [q for q in r["requests"] if q.role is Role.BUILDER
            and "FINDINGS FROM THE LAST ROUND" in "\n".join(q.user)]


# Checks on the real ui_deps run that round 2's builders were told the policy and the
# reminder beside the reviewer's findings, added no package, and the run finished
# with only human approval outstanding and no post-run failure.
def test_told_the_policy_the_revising_builder_needs_no_new_package_and_the_run_finishes(runs):
    from tests.support.model_recorder import BLOCK_EMPTY

    r = runs["ui_deps"]
    a = r["audit"]
    outcome, = _of(a, "ticket_outcome")
    assert outcome["status"] in ("awaiting_approval", "ready_for_pr"), r["tail"]
    assert outcome["rounds_used"] == 2
    # Round 1 was blocked as live; round 2's builders were told the policy, in
    # their instructions and beside the findings, with the reviewer's words.
    assert [v["round"] for v in _of(a, "verdict") if v["verdict"] == "block"]
    revisers = _revisers(r)
    assert revisers, "no round-2 builder request carried the findings"
    for q in revisers:
        assert prompts.DEPENDENCY_DIRECTIVE in q.system
        task = "\n".join(q.user)
        assert prompts.REPAIR_DEPENDENCY_NOTE.strip() in task and BLOCK_EMPTY in task
    # No package was added, so there was nothing to refuse.
    assert all(not b["dependency_changes"] for b in _of(a, "build") if b["round"] == 2)
    assert not [d for d in _of(a, "dependency_check") if not d["approved"]]
    gate = _of(a, "gate")[-1]
    assert set(gate["failures"]) <= {"human_approval"}, gate["failures"]
    assert not _of(a, "postrun_failed"), _of(a, "postrun_failed")


# Checks on the real deps_blocked run that the unselected baseline's dependency was
# refused between rounds, round 2's builders got the finding and pinned it, and the
# gate approved it with no send-back or post-run failure.
def test_a_real_run_s_blocked_dependency_is_refused_before_the_last_round_and_fixed(runs):
    from tests.support.model_recorder import BLOCK_EMPTY, LOOSE_FINDING, PINNED

    r = runs["deps_blocked"]
    a = r["audit"]
    outcome, = _of(a, "ticket_outcome")
    assert outcome["status"] in ("awaiting_approval", "ready_for_pr"), r["tail"]
    assert outcome["rounds_used"] == 2
    # Nothing was selected in round 1, so its gate never ran; the baseline was
    # checked between the rounds.
    assert [g["round"] for g in _of(a, "gate")] == [2]
    deps = _of(a, "dependency_check")
    assert [(d["round"], d["when"], d["approved"]) for d in deps] == [
        (1, "baseline", False), (2, "gate", True)], deps
    assert deps[0]["findings"] == [LOOSE_FINDING]
    for q in _revisers(r):
        task = "\n".join(q.user)
        assert LOOSE_FINDING in task and BLOCK_EMPTY in task
    builds2 = [b for b in _of(a, "build") if b["round"] == 2]
    assert builds2 and all(PINNED.split("==")[0] in b["dependency_changes"] for b in builds2)
    assert not _of(a, "gate_sent_back")
    assert not _of(a, "postrun_failed"), _of(a, "postrun_failed")
