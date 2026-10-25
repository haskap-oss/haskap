# tests/execution/test_repair_rounds.py
# Purpose: Checks candidate selection and revision rounds: one eligible candidate is selected,
#   several are chosen between without escalating, and with none every builder revises from
#   one repair baseline, is told the findings and is judged from the task base.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_work_preservation.py
#   imports GAME, TEST, TICKET, _approaches, _git and _stages_for;
#   tests/research_vision/test_attachment_handoff.py imports GAME, TEST, _approaches, _git and
#   _stages_for; tests/research_vision/test_vision_no_glm_images.py imports _git;
#   tests/review_gate/test_required_checks.py imports _of, _run and _stages.
# The round-loop tests use stand-in stages. The build-stage tests run the real make_stages
# closure over real git with a scripted builder that writes files, so commits, freezing,
# tests and the regression check are the real ones.

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import BuilderOut
from harness.agents.sdk_stages import make_stages
from harness.models import (
    Approach,
    BuildResult,
    Diff,
    ReviewVerdict,
    SuiteResults,
    SynthesisDecision,
    Ticket,
    Verdict,
)
from harness.pipeline import Chain, Stages, run_ticket
from harness.record.audit import AuditLog
from tests.support.reviews import GATE_PASSED, substantive

# ----------------------------------------------------------------------------
# The round loop, with fake stages
# ----------------------------------------------------------------------------


# Returns n approaches A0..A(n-1).
def _approaches(n=2):
    return [Approach(id=f"A{i}", summary=f"approach {i}", tradeoffs="t") for i in range(n)]


# Builds stand-in stages for two builders.
# Inputs: tests_pass(approach id, round) and blocked(approach id, round) set each candidate's
#   standing; decide(builds, round) is the coordinator (default: cannot_decide); chains
#   collects (round, approach id, chain, instructions) per build; synth_calls collects the
#   rounds the coordinator was called in.
# Returns: the Stages.
def _stages(*, tests_pass, blocked=lambda approach, round_no: False, decide=None,
            chains=None, synth_calls=None):
    # Stand-in builder: A1's diff is one line larger than A0's; a failing suite names the
    # approach's test.
    async def build(ticket, approach, round_no, instructions, chain=None):
        if chains is not None:
            chains.append((round_no, approach.id, chain, instructions))
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch=f"p-{approach.id}-{round_no}", files=("src/a.py",),
                      lines_changed=2 + int(approach.id[1:])),
            test_results=SuiteResults(
                passed=tests_pass(approach.id, round_no), command="t", summary="1 failed",
                failing_tests=() if tests_pass(approach.id, round_no)
                else (f"tests/test_a.py::test_{approach.id}",)),
            worktree_path="/tmp/x", candidate_id=f"candidate-{approach.id}",
            commit_sha=f"{round_no}{approach.id}".ljust(40, "0"), base_ref="b" * 40,
        )

    # Stand-in reviewer: blocks with a reproduction when blocked() says so, else passes.
    async def review(packet, spec, role, snapshot, candidate, round_no):
        approach = candidate.removeprefix("candidate-")
        v = Verdict.BLOCK if blocked(approach, round_no) else Verdict.PASS
        return ReviewVerdict(
            role=role, verdict=v, **substantive(packet, v.value), model=spec.model,
            family="x", presented_sha256=packet.diff.sha256,
            evidence_outcome="reproduced" if v is Verdict.BLOCK else None)

    # Stand-in coordinator: records the call, then answers with decide() or cannot_decide.
    async def synthesize(ticket, builds, outcomes, round_no):
        if synth_calls is not None:
            synth_calls.append(round_no)
        if decide is not None:
            return decide(builds, round_no)
        return SynthesisDecision(action="cannot_decide", rationale="r")

    # Stand-in escalation returning a fixed text.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    # Returns a fresh temporary directory as the candidate's review snapshot.
    def snapshot_for(candidate_id, slot, *_):
        return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))

    return Stages(build=build, review=review, synthesize=synthesize,
                  escalate=escalate, snapshot_for=snapshot_for)


# Runs run_ticket on two approaches with max_rounds set to rounds and audit log run-rep.
# Returns: (outcome, audit entries).
def _run(config, ticket, stages, tmp_path, rounds=2):
    audit = AuditLog(tmp_path, "run-rep")
    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config.model_copy(
            update={"max_rounds": rounds}), stages=stages, audit=audit,
        human_approved=True))
    return outcome, audit.entries()


# Returns the audit entries whose event is name.
def _of(entries, name):
    return [e for e in entries if e["event"] == name]


# With one candidate failing its tests and the other eligible, the eligible one is selected
# as only_eligible without a coordinator call, and both standings are recorded.
def test_one_eligible_candidate_is_selected_whatever_the_other_did(config, ticket, tmp_path):
    calls: list = []
    outcome, entries = _run(config, ticket, _stages(
        tests_pass=lambda a, r: a == "A1", synth_calls=calls), tmp_path)
    assert outcome.status == GATE_PASSED and outcome.rounds_used == 1
    assert outcome.selected_branches == ("harness/run/A1-1",)
    assert calls == [], "nothing to choose between, so the coordinator is not paid"
    [picked] = _of(entries, "candidate_selected")
    assert picked["basis"] == "only_eligible"
    [statuses] = _of(entries, "candidate_statuses")
    by = {s["candidate_id"]: s for s in statuses["statuses"]}
    assert by["candidate-A0"]["state"] == "failed_check"
    assert by["candidate-A0"]["reasons"][0].startswith("tests:")
    assert by["candidate-A1"]["state"] == "eligible"
    skipped = [e for e in _of(entries, "stage_skipped") if e["stage"] == "synthesize"]
    assert skipped and "exactly one candidate is eligible" in skipped[0]["condition"]


# Two eligible candidates and a coordinator that cannot decide end in a tie break, not an
# escalation.
def test_two_eligible_candidates_are_chosen_between_without_escalating(config, ticket, tmp_path):
    outcome, entries = _run(config, ticket, _stages(tests_pass=lambda a, r: True), tmp_path)
    assert outcome.status == GATE_PASSED and outcome.rounds_used == 1
    [picked] = _of(entries, "candidate_selected")
    # The coordinator answered cannot_decide: the smaller change wins.
    assert picked["basis"] == "tie_break" and picked["candidate_id"] == "candidate-A0"
    assert not _of(entries, "escalated")


# The coordinator's pick among eligible candidates is the one selected, with basis
# coordinator.
def test_the_coordinator_s_choice_among_eligible_candidates_stands(config, ticket, tmp_path):
    # Coordinator stand-in that selects the second build.
    def decide(builds, round_no):
        return SynthesisDecision(action="select", rationale="clearer",
                                 selected_branches=(builds[1].branch,))

    outcome, entries = _run(config, ticket, _stages(
        tests_pass=lambda a, r: True, decide=decide), tmp_path)
    assert outcome.selected_branches == ("harness/run/A1-1",)
    assert _of(entries, "candidate_selected")[0]["basis"] == "coordinator"


# With A0 failing its tests and A1 blocked in the first round, the coordinator names A1 as
# the repair baseline; both second-round builders start from A1's exact commit with its
# instructions and every candidate's findings, and are judged afresh.
def test_both_blocked_revise_from_the_coordinator_s_baseline_with_the_findings(
        config, ticket, tmp_path):
    chains: list = []

    # Coordinator stand-in that revises with A1's branch as the repair baseline.
    def decide(builds, round_no):
        b1 = next(b for b in builds if b.approach_id == "A1")
        return SynthesisDecision(action="revise", rationale="A1 is the better base",
                                 revision_instructions="fix the full-board case",
                                 repair_baseline=b1.branch)

    outcome, entries = _run(config, ticket, _stages(
        tests_pass=lambda a, r: not (a == "A0" and r == 1),
        blocked=lambda a, r: a == "A1" and r == 1,
        decide=decide, chains=chains), tmp_path)

    [baseline] = _of(entries, "repair_baseline")
    assert baseline["chosen_by"] == "coordinator"
    assert baseline["candidate_id"] == "candidate-A1"
    assert baseline["commit"] == "1A1".ljust(40, "0")
    round2 = [(a, c, i) for r, a, c, i in chains if r == 2]
    assert {a for a, _, _ in round2} == {"A0", "A1"}
    for _approach, chain, instructions in round2:
        assert chain.base_ref == "1A1".ljust(40, "0"), (
            "every builder starts from the baseline, none from the task base or its own")
        assert instructions == "fix the full-board case"
        assert "candidate-A0 (round 1): failed check" in chain.findings
        assert "tests/test_a.py::test_A0" in chain.findings
        assert "candidate-A1 (round 1): blocked" in chain.findings
        assert "A reviewer blocked it:" in chain.findings
    # Round two's candidates are judged afresh: both eligible now.
    assert outcome.status == GATE_PASSED and outcome.rounds_used == 2
    assert [e["round"] for e in _of(entries, "candidate_statuses")] == [1, 2]


# A repair baseline that names no candidate is replaced by the fallback choice (the candidate
# closest to eligible), and the record says why.
def test_a_baseline_the_coordinator_cannot_use_falls_back_and_says_why(config, ticket, tmp_path):
    chains: list = []

    # Coordinator stand-in that names a baseline branch that does not exist.
    def decide(builds, round_no):
        return SynthesisDecision(action="revise", rationale="r", repair_baseline="nope")

    _run(config, ticket, _stages(
        tests_pass=lambda a, r: a == "A1", blocked=lambda a, r: r == 1,
        decide=decide, chains=chains), tmp_path)
    [baseline] = _of(AuditLog(tmp_path, "run-rep").entries(), "repair_baseline")
    assert baseline["chosen_by"] == "fallback"
    assert "nope" in baseline["detail"]
    # Closest to eligible: A1 passed its tests and was only blocked.
    assert baseline["candidate_id"] == "candidate-A1"


# With nothing eligible at the cap the run escalates round_cap, and the last statuses and the
# escalation detail give each candidate's reason.
def test_nothing_eligible_at_the_cap_stops_with_each_candidate_s_reason(config, ticket, tmp_path):
    outcome, _ = _run(config, ticket, _stages(
        tests_pass=lambda a, r: a == "A1", blocked=lambda a, r: a == "A1"), tmp_path)
    assert outcome.status == "escalated_round_cap"
    assert outcome.escalated.reason == "round_cap" and outcome.rounds_used == 2
    statuses = {s["candidate_id"]: s for s in _of(AuditLog(tmp_path, "run-rep").entries(),
                                                  "candidate_statuses")[-1]["statuses"]}
    assert statuses["candidate-A0"]["state"] == "failed_check"
    assert statuses["candidate-A0"]["reasons"][0].startswith("tests:")
    assert statuses["candidate-A1"]["state"] == "blocked"
    assert all(cid in outcome.escalated.detail for cid in statuses)


# ----------------------------------------------------------------------------
# The real build stage over real git
# ----------------------------------------------------------------------------


# Runs git in cwd.
# Returns: stdout, stripped.
# Errors: CalledProcessError when git fails.
def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# Provides a git repository with a README, one passing test and a single base commit.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "tests").mkdir(parents=True)
    (r / "README.md").write_text("# proj\n")
    (r / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# game.py contents: a correct spawn, a spawn broken on a full board, and their tests.
GAME = "def spawn(free):\n    return free[0] if free else None\n"
BROKEN = "def spawn(free):\n    return free[0] if free else 'head'\n"
TEST = ("from game import spawn\n\n"
        "def test_full_board():\n    assert spawn([]) is None\n\n"
        "def test_spawn():\n    assert spawn([(1, 2)]) == (1, 2)\n")


# Stand-in for the conversation the scripted builder returns; it has no agent.
class _Conversation:
    agent = None


# Builds the real make_stages closure for repo, with worktrees and snapshots under tmp_path
# and pytest as the test command.
# Returns: the Stages.
def _stages_for(config, repo, tmp_path):
    cfg = config.model_copy(update={
        "repo_path": repo, "worktree_root": tmp_path / "wt",
        "snapshot_root": tmp_path / "snapshots",
        "test_command": f"{sys.executable} -m pytest -q",
    })
    return make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="run-rep",
        audit=AuditLog(tmp_path / "runs", "run-rep"),
        approaches=_approaches(), ticket_id="T-1")


# Replaces sdk_stages.run_traced_role with a scripted builder. Each call writes
# writes[usage_id] (usage ids such as builder-a-r1) into its workspace and records in
# seen[usage_id] the game.py it found, its message and its allowance share.
def _scripted_builder(monkeypatch, writes, seen):
    # Stand-in for run_traced_role: records the start state, writes the files, reports done.
    async def fake(*, span_ids=None, **kwargs):
        ws = Path(kwargs["workspace"])
        seen[kwargs["usage_id"]] = {
            "game": (ws / "game.py").read_text() if (ws / "game.py").exists() else None,
            "message": kwargs["message"], "share": kwargs.get("share")}
        for rel, text in writes.get(kwargs["usage_id"], {}).items():
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text(text)
        return BuilderOut(implemented=True, what_changed="w"), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


# The task: add spawn in a new module game.py with its tests.
TICKET = Ticket(id="T-1", problem="Add `spawn` in a new module.", definition_of_done="d",
                new_files=("game.py", "tests/test_game.py"), new_symbols=("spawn",))


# Second-round builders start from the baseline's exact commit and are told so; each new
# candidate records the baseline as parent while its diff, tests and efficacy are judged
# from the task base, and the build allowance is shared between the two builders.
def test_round_two_builders_start_from_the_baseline_and_are_judged_from_the_task_base(
        config, repo, tmp_path, monkeypatch):
    base = _git(repo, "rev-parse", "HEAD")
    seen: dict = {}
    _scripted_builder(monkeypatch, {
        "builder-a-r1": {"game.py": BROKEN, "tests/test_game.py": TEST},
        "builder-b-r1": {"game.py": GAME, "tests/test_game.py": TEST,
                         "README.md": "# proj\n\nA game.\n"},
        # Round two: A leaves the baseline's code alone and adds a note; B
        # adds a test. Both on top of B's round-one commit.
        "builder-a-r2": {"NOTES.md": "notes\n"},
        "builder-b-r2": {"tests/test_more.py": "from game import spawn\n\n"
                                               "def test_two():\n    assert spawn([(0, 0), (1, 1)]) == (0, 0)\n"},
    }, seen)
    stages = _stages_for(config, repo, tmp_path)
    a0, a1 = _approaches()
    r1 = [asyncio.run(stages.build(TICKET, a, 1, "")) for a in (a0, a1)]
    broken, good = r1
    assert not broken.test_results.passed and good.test_results.passed
    # README.md is documentation: the new feature is not asked to prove it
    # fixed an old defect because it also documents itself.
    assert good.efficacy_outcome == "new_code", good.efficacy_detail
    assert "README.md" in good.efficacy_detail

    chain = Chain(base_ref=good.commit_sha, branch=good.branch,
                  families=frozenset({good.family}),
                  findings="Candidate candidate-a (round 1): failed check")
    r2 = [asyncio.run(stages.build(TICKET, a, 2, "fix it", chain)) for a in (a0, a1)]

    for key in ("builder-a-r2", "builder-b-r2"):
        assert seen[key]["game"] == GAME, f"{key} did not start from the baseline's exact code"
        assert f"repair baseline, commit {good.commit_sha[:12]}" in seen[key]["message"]
        assert "failed check" in seen[key]["message"]
    for b in r2:
        assert b.parent_ref == good.commit_sha, "the parent of every new candidate is recorded"
        assert b.base_ref == base, "diffs and checks still start at the task base"
        assert _git(repo, "rev-parse", f"{b.commit_sha}^") == good.commit_sha
        # The cumulative change: the baseline's files are in every diff.
        assert {"game.py", "tests/test_game.py", "README.md"} <= set(b.diff.files)
        assert b.gate_diff is b.diff
        assert b.test_results.passed, "rechecked on the new commit, not carried over"
        assert b.efficacy_outcome == "new_code"
    assert "NOTES.md" in r2[0].diff.files and "tests/test_more.py" in r2[1].diff.files
    # Verification left every frozen candidate as recorded.
    for b in (*r1, *r2):
        patch = subprocess.run(["git", "-C", str(repo), "diff", b.base_ref, b.commit_sha],
                               capture_output=True, text=True, check=True).stdout
        assert b.diff.files == tuple(sorted(set(
            _git(repo, "diff", "--name-only", b.base_ref, b.commit_sha).split())))
        assert patch.strip(), b.builder_id
    # The build stage's allowance was split between the two builders that
    # ran, not the concurrency limit of three.
    assert all(v["share"] == 2 for v in seen.values()), {k: v["share"] for k, v in seen.items()}


# The build stage puts no workspace/ scratch directory in the candidate's diff and tells the
# builder to keep scratch files in $TMPDIR.
def test_no_scratch_directory_is_made_in_a_builder_s_worktree(config, repo, tmp_path, monkeypatch):
    seen: dict = {}
    _scripted_builder(monkeypatch, {"builder-a-r1": {"game.py": GAME,
                                                     "tests/test_game.py": TEST}}, seen)
    b = asyncio.run(_stages_for(config, repo, tmp_path).build(TICKET, _approaches()[0], 1, ""))
    assert not any(f.startswith("workspace/") for f in b.diff.files)
    assert "keep backups and scratch files in $TMPDIR" in seen["builder-a-r1"]["message"]


# A builder stopped by MaxBudgetReached is incomplete with the reason from the conversation's
# error event; its work is still checked, and the candidate is not eligible.
def test_a_builder_that_stops_on_its_budget_is_incomplete_and_says_why(
        config, repo, tmp_path, monkeypatch):
    # Stand-in for the SDK's conversation error event.
    class ConversationErrorEvent:
        code = "MaxBudgetReached"
        detail = "Agent reached maximum budget limit ($0.4195); accumulated cost $0.4401."

    # Stand-in conversation that ended on the error event.
    class Stopped:
        agent = None

        # Its state, holding only the event list.
        class state:
            events = (ConversationErrorEvent(),)

    # Stand-in for run_traced_role: writes the work, then returns no answer.
    async def fake(*, span_ids=None, **kwargs):
        ws = Path(kwargs["workspace"])
        (ws / "game.py").write_text(GAME)
        (ws / "tests" / "test_game.py").write_text(TEST)
        return None, Stopped()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    b = asyncio.run(_stages_for(config, repo, tmp_path).build(TICKET, _approaches()[0], 1, ""))
    assert b.incomplete == ("MaxBudgetReached: Agent reached maximum budget limit ($0.4195); "
                            "accumulated cost $0.4401.")
    assert b.test_results.passed, "its work is still checked"

    from harness.pipeline import candidate_status
    s = candidate_status(b, None, config.gate)
    assert s.state != "eligible"
    assert any(r.startswith("incomplete: the builder stopped before finishing (MaxBudgetReached")
               for r in s.reasons)


# conversation_error reads code and detail from the conversation's error event, and
# ended_without_answer names an agent that stopped without reporting.
def test_the_role_ended_record_carries_the_stop_reason():
    from harness.agents.sdk_stages import conversation_error, ended_without_answer

    # Stand-in for the SDK's conversation error event.
    class ConversationErrorEvent:
        code, detail = "MaxBudgetReached", "limit $0.83"

    # Stand-in conversation whose events end with the error.
    class C:
        # Its state, holding only the event list.
        class state:
            events = (object(), ConversationErrorEvent())

    assert conversation_error(C()) == "MaxBudgetReached: limit $0.83"
    assert ended_without_answer(object()) == "the agent stopped without reporting its work"


# plain_stop turns a recorded MaxBudgetReached stop, final full stop included, into a
# sentence with both amounts, and passes any other text through.
def test_the_recorded_budget_stop_reads_as_a_sentence():
    from harness.ui.story import plain_stop

    got = plain_stop("MaxBudgetReached: Agent reached maximum budget limit ($0.8333); "
                     "accumulated cost $0.8653.")
    assert got == ("it reached its spending limit of $0.83 (it had spent $0.87) "
                   "before it finished")
    assert plain_stop("something else") == "something else"


# ----------------------------------------------------------------------------
# What the tie-break is, and is not, applied to
# ----------------------------------------------------------------------------

# A coordinator call that raises leads to a selection recorded as fallback with the error,
# not as a preference.
def test_a_failed_coordinator_call_is_a_recorded_fallback_not_a_preference(config, ticket, tmp_path):
    # Coordinator stand-in that times out.
    def decide(builds, round_no):
        raise TimeoutError("synthesizer exceeded its wall-clock ceiling")

    outcome, entries = _run(config, ticket, _stages(tests_pass=lambda a, r: True, decide=decide),
                            tmp_path)
    [picked] = _of(entries, "candidate_selected")
    assert picked["basis"] == "fallback" and "TimeoutError" in picked["detail"]
    assert outcome.status == GATE_PASSED


# A coordinator that returned no result also leads to a fallback selection.
def test_no_result_from_the_coordinator_is_a_fallback_too(config, ticket, tmp_path):
    # Coordinator stand-in whose answer is marked as not answered.
    def decide(builds, round_no):
        return SynthesisDecision(action="cannot_decide", rationale="synthesizer returned no result",
                                 answered=False)

    _, entries = _run(config, ticket, _stages(tests_pass=lambda a, r: True, decide=decide), tmp_path)
    assert _of(entries, "candidate_selected")[0]["basis"] == "fallback"


# A valid cannot_decide answer leads to a tie break whose record says why.
def test_a_valid_answer_with_no_preference_is_the_tie_break(config, ticket, tmp_path):
    _, entries = _run(config, ticket, _stages(tests_pass=lambda a, r: True), tmp_path)
    [picked] = _of(entries, "candidate_selected")
    assert picked["basis"] == "tie_break" and picked["detail"], "says why it had to"


# A concern the coordinator raises on the candidate it selects is recorded and mentioned in
# the selection, and does not block it.
def test_a_coordinator_concern_is_recorded_and_does_not_veto_an_eligible_candidate(
        config, ticket, tmp_path):
    # Coordinator stand-in that selects A0 and raises a concern on it.
    def decide(builds, round_no):
        a0 = next(b for b in builds if b.approach_id == "A0")
        return SynthesisDecision(action="select", rationale="r", selected_branches=(a0.branch,),
                                 concerns=((a0.branch, "spawn returns the head on a full board"),))

    outcome, entries = _run(config, ticket, _stages(tests_pass=lambda a, r: True, decide=decide),
                            tmp_path)
    [concern] = _of(entries, "coordinator_concern")
    assert concern["candidate_id"] == "candidate-A0" and "full board" in concern["concern"]
    [picked] = _of(entries, "candidate_selected")
    assert picked["candidate_id"] == "candidate-A0" and picked["basis"] == "coordinator"
    # A coordinator's own pick carries no detail unless a concern was raised on it.
    assert picked["detail"], "the selection does not mention the recorded concern"
    assert outcome.status == GATE_PASSED, "a concern is not a block"


# Concerns on every eligible candidate are recorded, and the selection is still the first
# round's tie break.
def test_concerns_on_every_eligible_candidate_still_leave_the_selection_to_the_policy(
        config, ticket, tmp_path):
    # Coordinator stand-in that cannot decide and raises a concern on every build.
    def decide(builds, round_no):
        return SynthesisDecision(action="cannot_decide", rationale="r",
                                 concerns=tuple((b.branch, "wall check missing") for b in builds))

    outcome, entries = _run(config, ticket, _stages(tests_pass=lambda a, r: True, decide=decide),
                            tmp_path)
    assert len(_of(entries, "coordinator_concern")) == 2
    [picked] = _of(entries, "candidate_selected")
    assert picked["round"] == 1 and picked["basis"] == "tie_break"
    assert outcome.rounds_used == 1
