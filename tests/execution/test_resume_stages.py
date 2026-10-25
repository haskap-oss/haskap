# tests/execution/test_resume_stages.py
# Purpose: Checks the call identities each stage hands the replay mechanism: two runs of the
#   same ticket agree on every call that asks the same thing and disagree once the work differs.
# Used by: pytest (scripts/run_tests.py collects it).
# tests/execution/test_resume.py covers the replay mechanism on real conversations; this module
# goes through the real `make_stages` against a real git repository. Identities must not depend
# on the builder's directory or the branch names. Only `run_traced_role` is replaced; worktrees,
# branches, commits and diffs are real.

from __future__ import annotations

import asyncio
import subprocess
from types import SimpleNamespace

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import BuilderOut, SynthesisOut, VerdictOut
from harness.models import (
    Approach,
    BuildResult,
    ConsensusOutcome,
    Diff,
    ReviewPacket,
    Role,
    SuiteResults,
    Ticket,
)
from harness.record import events
from harness.record.audit import AuditLog
from harness.runtime.git_ops import opaque_branch_name

TICKET = Ticket(id="T-1", problem="p", expected_files=("src/app.py",),
                definition_of_done="d")
APPROACH = Approach(id="A0", summary="s", tradeoffs="t")


# Runs git in `cwd`, failing on a non-zero exit.
# Returns: stripped stdout.
def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


# Provides a git repository tmp_path/proj with src/app.py committed as "base".
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "app.py").write_text("VALUE = 'base'\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# Provides the pipeline config pointed at `repo`, with worktrees, snapshots and runs under
# tmp_path and a test command that always passes.
@pytest.fixture
def cfg(config, repo, tmp_path):
    return config.model_copy(update={
        "repo_path": repo, "worktree_root": tmp_path / "wt",
        "snapshot_root": tmp_path / "snapshots", "runs_root": tmp_path / "runs",
        "test_command": "true",
    })


# Opens the run's audit log the way the CLI does, recording `run_start` first when the log is
# empty.
# Returns: the AuditLog.
def _audit(tmp_path, run_id, resumed_from=""):
    audit = AuditLog(tmp_path / "runs", run_id)
    if not audit.entries():
        audit.record(events.RunStart(objective="", ticket_path="", config="c.yaml",
                                     resumed_from=resumed_from))
    return audit


# Builds the real stages for `run_id` (resuming `resumed_from` when given) with one approach.
def _stages(cfg, tmp_path, run_id, resumed_from=""):
    return sdk_stages.make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id=run_id,
        resumed_from=resumed_from, audit=_audit(tmp_path, run_id, resumed_from),
        approaches=[APPROACH], ticket_id="T-1",
    )


# Records the `build` event the pipeline writes once a build returns; a resume reads the base
# the work was cut from there.
# Returns: `build`, unchanged.
def _recorded(tmp_path, run_id, build, round_no=1):
    _audit(tmp_path, run_id).record(events.Build(
        ticket_id="T-1", round=round_no, branch=build.branch,
        candidate_id=build.candidate_id, builder_id=build.builder_id,
        model=build.model, family=build.family, approach=build.approach_id,
        files=list(build.diff.files), lines_changed=build.diff.lines_changed,
        diff_sha256=build.diff.sha256, tests_passed=build.test_results.passed,
        failing_tests=[], flaky_suspected=False, base_ref=build.base_ref,
        base_is_root=build.base_is_root, secret_findings=[], dependency_changes=[],
        efficacy_outcome=build.efficacy_outcome, efficacy_detail="",
        efficacy_already_failing=[], unrelated_observations=[],
        injection_attempt_reported=False, changed_tests=[]))
    return build


# Stand-in agent with the condenser stats the stages read after a call.
class _Agent:
    condenser = SimpleNamespace(
        window=20, stats={"condense_calls": 0, "observations_masked": 0,
                          "chars_elided": 0})


# Stand-in conversation returned by the fake role loop.
class _Conversation:
    agent = _Agent()


# Replaces sdk_stages.run_traced_role with a fake that appends its keyword arguments to
# `seen`, applies `edit` to the workspace when given, reports a replay when `replay` is set,
# and returns (`answer`, a stand-in conversation).
def _loop(monkeypatch, seen, *, answer, edit=None, replay=False):
    # The fake role loop.
    async def fake(*, replayed_sink=None, span_ids=None, **kwargs):
        seen.append(kwargs)
        if edit is not None:
            edit(kwargs["workspace"])
        if replay and replayed_sink is not None:
            replayed_sink.append(True)
        return answer, _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


# Returns: a BuilderOut that reports the change as implemented.
def _built(**kw):
    return BuilderOut(implemented=True, what_changed="fixed", **kw)


# Edits src/app.py in the builder's workspace (the "fix").
def _edit(workspace):
    (workspace / "src" / "app.py").write_text("VALUE = 'fixed'\n")


# ------------------------------------------------------------------ builders

# A builder's prompt names its worktree, which names the run, but its identity does not: two
# runs' builders of the same ticket make the same call.
def test_a_builder_in_another_run_makes_the_same_call(cfg, tmp_path, monkeypatch):
    seen: list[dict] = []
    _loop(monkeypatch, seen, answer=_built())
    asyncio.run(_stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 1, ""))
    asyncio.run(_stages(cfg, tmp_path, "run-b", "run-a").build(TICKET, APPROACH, 1, ""))

    a, b = seen
    assert a["message"] != b["message"], "the prompts should still differ"
    assert "run-a" in a["message"] and "run-b" in b["message"]
    assert a["identity"] == b["identity"]
    assert "run-" not in a["identity"], a["identity"]


# A builder on a different base commit makes a different call: the base is in the identity
# because the prompt does not show it.
def test_a_builder_on_another_base_makes_another_call(cfg, repo, tmp_path, monkeypatch):
    seen: list[dict] = []
    _loop(monkeypatch, seen, answer=_built())
    asyncio.run(_stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 1, ""))
    (repo / "README").write_text("moved on\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "later")
    asyncio.run(_stages(cfg, tmp_path, "run-b", "run-a").build(TICKET, APPROACH, 1, ""))
    assert seen[0]["identity"] != seen[1]["identity"]


# A replayed builder adopts the origin's commit, so the resumed candidate is the same change
# on its own branch, not an empty diff under a claim to have fixed something.
def test_a_replayed_builder_carries_the_origin_s_work(cfg, tmp_path, monkeypatch):
    _loop(monkeypatch, [], answer=_built(), edit=_edit)
    origin = _recorded(tmp_path, "run-a", asyncio.run(
        _stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 1, "")))
    assert origin.diff.files == ("src/app.py",) and origin.commit_sha

    seen: list[dict] = []
    _loop(monkeypatch, seen, answer=_built(), replay=True)     # no edit this time
    resumed = asyncio.run(
        _stages(cfg, tmp_path, "run-b", "run-a").build(TICKET, APPROACH, 1, ""))

    assert seen[0]["replay_from"] is not None, "the builder was not offered replay"
    assert resumed.branch != origin.branch
    assert resumed.diff.patch == origin.diff.patch
    assert resumed.commit_sha == origin.commit_sha


# A replayed build records no masking event, since no loop ran; zeros would read as unmasked.
def test_a_replayed_build_records_no_masking(cfg, tmp_path, monkeypatch):
    _loop(monkeypatch, [], answer=_built(), edit=_edit)
    _recorded(tmp_path, "run-a", asyncio.run(
        _stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 1, "")))
    _loop(monkeypatch, [], answer=_built(), replay=True)
    asyncio.run(_stages(cfg, tmp_path, "run-b", "run-a").build(TICKET, APPROACH, 1, ""))

    # Returns: the run's masking audit events.
    def masking(run_id):
        return [e for e in AuditLog(tmp_path / "runs", run_id).entries()
                if e["event"] == "masking"]

    assert masking("run-a") and not masking("run-b")


# Commits a README change, moving the repository's HEAD forward.
def _later_commit(repo):
    (repo / "README").write_text("moved on\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "later")


# Runs run-a's build and records its build event only when `recorded`.
def _origin(cfg, tmp_path, *, recorded: bool):
    # Runs run-a's round-one build.
    def made():
        return asyncio.run(_stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 1, ""))

    if recorded:
        _recorded(tmp_path, "run-a", made())
    else:
        made()


# Each case: what happens before the resumed run-b builds, and whether its
# builder is offered run-a's answer to replay.
REPLAY_CASES = {
    # The commit the origin left, on the base it recorded, which the target still is.
    "same-base": (lambda cfg, repo, tmp, mp: (_loop(mp, [], answer=_built(), edit=_edit),
                                              _origin(cfg, tmp, recorded=True)), True),
    # No branch for it in the origin (it died first, or the builder abstained):
    # its answer has no work behind it.
    "no-commit": (lambda cfg, repo, tmp, mp: None, False),
    # The target moved forward: the base the origin recorded is not the new one.
    "moved-past": (lambda cfg, repo, tmp, mp: (_loop(mp, [], answer=_built(), edit=_edit),
                                               _origin(cfg, tmp, recorded=True),
                                               _later_commit(repo)), False),
    # The target moved back to an ancestor. The origin's commit still descends
    # from the new base, so a descent check would offer it, and adopting it
    # would put the commit in between into this candidate's diff. The base the
    # origin recorded is what refuses it.
    "moved-back": (lambda cfg, repo, tmp, mp: (_later_commit(repo),
                                               _loop(mp, [], answer=_built(), edit=_edit),
                                               _origin(cfg, tmp, recorded=True),
                                               _git(repo, "reset", "--hard", "-q", "HEAD~1")),
                   False),
    # The branch holds work on this base, but the origin died before it
    # recorded the build: nothing says what the work was cut from.
    "no-recorded-base": (lambda cfg, repo, tmp, mp: (_loop(mp, [], answer=_built(), edit=_edit),
                                                     _origin(cfg, tmp, recorded=False)),
                         False),
    # A fresh run: nothing to resume from.
    "fresh": (None, False),
}


# A resumed builder is offered the origin's answer to replay only when the origin left a
# commit on the recorded base the target still is (each REPLAY_CASES entry).
@pytest.mark.parametrize("case", list(REPLAY_CASES))
def test_replay_is_offered_iff_the_origin_left_a_commit_on_the_same_base(
        cfg, repo, tmp_path, monkeypatch, case):
    before, offered = REPLAY_CASES[case]
    if before is not None:
        before(cfg, repo, tmp_path, monkeypatch)
    seen: list[dict] = []
    _loop(monkeypatch, seen, answer=_built(), replay=offered)
    origin = "" if before is None else "run-a"
    asyncio.run(_stages(cfg, tmp_path, "run-b", origin).build(TICKET, APPROACH, 1, ""))
    assert (seen[0]["replay_from"] is not None) is offered, case


# ----------------------------------------------------------------- reviewers

# Returns: a review packet for a one-line diff whose passing suite reports `summary`.
def _packet(summary):
    return ReviewPacket(ticket=TICKET,
                        diff=Diff(patch="+x\n", files=("src/app.py",), lines_changed=1),
                        test_results=SuiteResults(passed=True, command="pytest -q",
                                                  summary=summary))


# Runs one security review of _packet(summary) in `run_id` with a fake loop that passes it.
# Returns: the keyword arguments the review's role call was made with.
def _reviewed(cfg, tmp_path, monkeypatch, summary, run_id, round_no=1):
    seen: list[dict] = []
    _loop(monkeypatch, seen, answer=VerdictOut(verdict="pass", reasoning="ok"))
    snap = tmp_path / "snap"
    snap.mkdir(exist_ok=True)
    asyncio.run(_stages(cfg, tmp_path, run_id).review(
        _packet(summary), cfg.security_reviewers[0], Role.SECURITY_REVIEWER, snap,
        "candidate-a", round_no))
    return seen[0]


# A round-two review of the same packet in the same run is a different call from round one,
# with the same prompt: one call would hand the reviewer its round-one verdict, the anchoring
# blind re-review rules out, and the reviewer is still not told the round.
def test_a_re_review_of_an_identical_diff_is_not_the_first_review(
        cfg, tmp_path, monkeypatch):
    first = _reviewed(cfg, tmp_path, monkeypatch, "4 passed in 0.03s", "run-a", 1)
    second = _reviewed(cfg, tmp_path, monkeypatch, "4 passed in 0.03s", "run-a", 2)
    assert first["message"] == second["message"]
    assert first["identity"] != second["identity"]


# Two reviews of the same test result are the same call even though the suite timings, and
# so the prompts, differ.
def test_a_review_of_the_same_result_is_the_same_call_however_long_it_took(
        cfg, tmp_path, monkeypatch):
    fast = _reviewed(cfg, tmp_path, monkeypatch, "....\n4 passed in 0.03s", "run-a")
    slow = _reviewed(cfg, tmp_path, monkeypatch,
                     "....\n4 passed in 75.12s (0:01:15)", "run-b")
    assert fast["message"] != slow["message"]
    assert fast["identity"] == slow["identity"]


# A review of a different test result (a failure) is a different call.
def test_a_review_of_a_different_result_is_a_different_call(cfg, tmp_path, monkeypatch):
    passed = _reviewed(cfg, tmp_path, monkeypatch, "4 passed in 0.03s", "run-a")
    failed = _reviewed(cfg, tmp_path, monkeypatch, "1 failed, 3 passed in 0.03s", "run-b")
    assert passed["identity"] != failed["identity"]


# review_attempt names the same conversation key the review call actually uses, since a
# substitution records it and a resume looks it up.
def test_a_review_attempt_is_named_as_the_call_the_stage_makes(
        cfg, tmp_path, monkeypatch):
    from harness.agents.roles import conversation_key, role_instructions

    spec = cfg.security_reviewers[0]
    made = _reviewed(cfg, tmp_path, monkeypatch, "4 passed in 0.03s", "run-a")
    named = _stages(cfg, tmp_path, "run-b", "run-a").review_attempt(
        _packet("4 passed in 9.99s"), Role.SECURITY_REVIEWER, spec, 1)
    assert named.conversation_id == conversation_key(
        Role.SECURITY_REVIEWER, spec.model, VerdictOut, made["identity"],
        instructions=role_instructions(Role.SECURITY_REVIEWER, cfg)).hex


# Records a reviewer_substituted event in `run_id`'s audit for `conversation_id`.
def _substituted_in(tmp_path, run_id, conversation_id, error="ServiceUnavailableError 503"):
    _audit(tmp_path, run_id).record(events.ReviewerSubstituted(
        ticket_id="T-1", round=1, branch="b", role=Role.SECURITY_REVIEWER,
        failed_model="m", failed_family="f", error=error,
        conversation_id=conversation_id, replayed=False))


# A resumed run reads the origin's recorded reviewer failure for that call only; another call
# and a fresh run see none.
def test_a_resume_reads_the_substitution_the_origin_recorded_for_that_call(cfg, tmp_path):
    spec = cfg.security_reviewers[0]
    packet = _packet("4 passed in 0.03s")
    call = _stages(cfg, tmp_path, "run-a").review_attempt(
        packet, Role.SECURITY_REVIEWER, spec, 1)
    assert call.recorded_failure is None
    _substituted_in(tmp_path, "run-a", call.conversation_id)

    resumed = _stages(cfg, tmp_path, "run-b", "run-a")
    assert resumed.review_attempt(packet, Role.SECURITY_REVIEWER, spec, 1
                                  ).recorded_failure == "ServiceUnavailableError 503"
    # Another call (a different result under review) was not substituted.
    assert resumed.review_attempt(_packet("1 failed in 0.03s"), Role.SECURITY_REVIEWER,
                                  spec, 1).recorded_failure is None
    # A fresh run replays nothing, whatever some earlier run recorded.
    assert _stages(cfg, tmp_path, "run-c").review_attempt(
        packet, Role.SECURITY_REVIEWER, spec, 1).recorded_failure is None


# ---------------------------------------------------------------- synthesis

# Returns: one verified BuildResult on the opaque round-one branch of `run_id` and `builder_id`.
def _builds_for(run_id, builder_id):
    return [BuildResult(
        builder_id=builder_id, approach_id="A0",
        branch=opaque_branch_name(f"{run_id}-r1", builder_id), model="m",
        family="f", diff=Diff(patch="+x\n", files=("src/app.py",), lines_changed=1),
        test_results=SuiteResults(passed=True, command="t", summary="ok"),
        worktree_path="", candidate_id="candidate-a", efficacy_outcome="verified")]


# Returns: an approved consensus outcome with no verdicts for `build`'s branch.
def _outcome(build):
    return ConsensusOutcome(branch=build.branch, verdicts=(), approved=True,
                            blocking_roles=())


# Runs synthesis in `run_id` over _builds_for with a fake loop selecting `picks`, replayed
# when `replay` is set.
# Returns: (the decision, the role call's keyword arguments, the builds).
def _synthesize(cfg, tmp_path, monkeypatch, run_id, resumed_from, *, picks, replay):
    seen: list[dict] = []
    _loop(monkeypatch, seen, replay=replay,
          answer=SynthesisOut(action="select", selected_branches=picks, rationale="r"))
    builds = _builds_for(run_id, cfg.builders[0].id)
    decision = asyncio.run(_stages(cfg, tmp_path, run_id, resumed_from).synthesize(
        TICKET, builds, [_outcome(b) for b in builds], 1))
    return decision, seen[0], builds


# Synthesis over the same candidates is the same call in two runs although its prompt lists
# branch names, which carry the run.
def test_a_synthesis_over_the_same_candidates_is_the_same_call(
        cfg, tmp_path, monkeypatch):
    origin_branch = opaque_branch_name("run-a-r1", cfg.builders[0].id)
    _, a, _ = _synthesize(cfg, tmp_path, monkeypatch, "run-a", "",
                          picks=[origin_branch], replay=False)
    _, b, _ = _synthesize(cfg, tmp_path, monkeypatch, "run-b", "run-a",
                          picks=[origin_branch], replay=False)
    assert a["message"] != b["message"]
    assert a["identity"] == b["identity"]


# A replayed synthesis that picked the origin's branch is translated to this run's branch for
# the same candidate; otherwise it would name a branch no builder here produced.
def test_a_replayed_synthesis_picks_this_run_s_branch_for_the_same_candidate(
        cfg, tmp_path, monkeypatch):
    origin_branch = opaque_branch_name("run-a-r1", cfg.builders[0].id)
    decision, _, builds = _synthesize(cfg, tmp_path, monkeypatch, "run-b", "run-a",
                                      picks=[origin_branch], replay=True)
    assert decision.selected_branches == (builds[0].branch,)


# A synthesis answer that was not replayed keeps its branch choice: translation applies to
# replayed answers only.
def test_a_fresh_synthesis_choice_is_left_alone(cfg, tmp_path, monkeypatch):
    current = opaque_branch_name("run-b-r1", cfg.builders[0].id)
    decision, _, _ = _synthesize(cfg, tmp_path, monkeypatch, "run-b", "run-a",
                                 picks=[current], replay=False)
    assert decision.selected_branches == (current,)


# --------------------------------------------------------------- escalation

# An escalation about the same candidate is the same call in two runs whose prompts name
# different branches.
def test_an_escalation_about_the_same_candidate_is_the_same_call(
        cfg, tmp_path, monkeypatch):
    from harness.agents.schemas import EscalationOut

    seen: list[dict] = []
    _loop(monkeypatch, seen, answer=EscalationOut(
        narrative="n", blocking_issue="b", decision_needed="d"))
    for run_id, origin in (("run-a", ""), ("run-b", "run-a")):
        asyncio.run(_stages(cfg, tmp_path, run_id, origin).escalate(
            "deterministic gate refused the change",
            {"ticket": "T-1",
             "branch": opaque_branch_name(f"{run_id}-r1", cfg.builders[0].id)}))
    assert seen[0]["message"] != seen[1]["message"]
    assert seen[0]["identity"] == seen[1]["identity"]


# A round-two build whose revision instructions name the origin's branch is the same call in
# the origin and in a resumed run (whose replayed synthesis also names the origin's branch),
# and the branch name is not in the identity.
def test_revision_instructions_quoting_the_origin_s_branches_stay_the_same_call(
        cfg, tmp_path, monkeypatch):
    origin_branch = opaque_branch_name("run-a-r1", cfg.builders[0].id)
    instructions = f"Build on {origin_branch}; it handled the empty list correctly."
    seen: list[dict] = []
    _loop(monkeypatch, seen, answer=_built())
    asyncio.run(_stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 2, instructions))
    asyncio.run(_stages(cfg, tmp_path, "run-b", "run-a").build(
        TICKET, APPROACH, 2, instructions))
    assert seen[0]["identity"] == seen[1]["identity"]
    assert origin_branch not in seen[1]["identity"]


# A fresh run stores conversations in its own folder with nothing to replay; a resumed run
# stores in its own folder and replays from the origin's.
def test_a_resumed_run_writes_its_own_store_and_reads_the_origin_s(cfg):
    from pathlib import Path

    fresh = sdk_stages._persistence(cfg, "run-a", "")
    resumed = sdk_stages._persistence(cfg, "run-b", "run-a")
    assert fresh == {"resume_dir": Path(cfg.runs_root) / "run-a" / "conversations",
                     "replay_from": None}
    assert resumed == {"resume_dir": Path(cfg.runs_root) / "run-b" / "conversations",
                       "replay_from": Path(cfg.runs_root) / "run-a" / "conversations"}


# When the escalation summary call fails (a provider error, or the escalate ceiling spent),
# escalate still returns text that starts with the gate's reason and says there is no summary.
@pytest.mark.parametrize("failure", ["provider", "budget"])
def test_a_failed_escalation_summary_still_leaves_the_reason(cfg, tmp_path, monkeypatch,
                                                            failure):
    from harness.record.budget import BudgetExceeded

    # Stand-in role loop that raises the parametrized failure.
    async def fails(**_kw):
        if failure == "budget":
            raise BudgetExceeded("stage 'escalate'", 1.1, 1.0, "USD", stage="escalate")
        raise RuntimeError("503 from the provider")

    monkeypatch.setattr(sdk_stages, "run_traced_role", fails)
    text = asyncio.run(_stages(cfg, tmp_path, "run-e").escalate(
        "deterministic gate refused the change", {"ticket": "T-1"}))
    assert text.startswith("deterministic gate refused the change")
    assert "no escalation summary" in text
