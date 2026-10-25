# tests/execution/test_work_preservation.py
# Purpose: Checks that a budget stop never loses a builder's work and never passes it off as
#   finished, approved or publishable.
# Used by: pytest (scripts/run_tests.py collects it).
# Through the real make_stages build stage over real git, with a scripted builder: work
# that finished just before the stage limit tripped is a complete snapshot; work stopped in
# the middle of a temporary edit is a checkpoint; a snapshot that could not be taken leaves
# a recovery copy. Scratch files never enter a candidate and are kept aside for diagnosis.

from __future__ import annotations

import asyncio
import subprocess
import tempfile
from pathlib import Path

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import BuilderOut
from harness.models import BuildResult, Diff, SuiteResults, SynthesisDecision, Verdict
from harness.pipeline import BuildStopped, Stages, candidate_status, run_ticket
from harness.record.audit import AuditLog
from harness.record.budget import BudgetExceeded
from tests.execution.test_repair_rounds import (
    GAME,
    TEST,
    TICKET,
    _approaches,
    _git,
    _stages_for,
)

BROKEN = GAME.replace("else None", "else 'head'")


# Provides a git repository `proj` with one commit holding README.md and a passing
# tests/test_ok.py; function scope.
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


# Minimal stand-in conversation that ended normally.
class _Conversation:
    agent = None


# Stand-in conversation the SDK ended on the builder's own limit: its state's events end
# with a MaxBudgetReached ConversationErrorEvent.
class _Stopped:
    agent = None

    # The conversation state, holding only that error event.
    class state:
        events = (type("ConversationErrorEvent", (), {
            "code": "MaxBudgetReached", "detail": "limit ($0.42); accumulated cost $0.44."})(),)


# Replaces sdk_stages.run_traced_role with a scripted builder that writes `writes` (path to
# text) into its workspace, then either raises a stage-budget BudgetExceeded carrying
# `answer` and the conversation (`stop`) or returns them.
def _builder(monkeypatch, writes, *, answer, stop: bool, conversation=None):
    # The scripted builder call.
    async def fake(*, span_ids=None, **kwargs):
        ws = Path(kwargs["workspace"])
        for rel, text in writes.items():
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text(text)
        conv = conversation or _Conversation()
        if stop:
            exc = BudgetExceeded("stage 'build'", 2.6, 2.5, "USD", stage="build")
            exc.output, exc.conversation = answer, conv
            raise exc
        return answer, conv

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


# Runs the real build stage for TICKET with the first approach, as the first round.
# Returns: the BuildResult.
def _build(config, repo, tmp_path):
    stages = _stages_for(config, repo, tmp_path)
    return asyncio.run(stages.build(TICKET, _approaches()[0], 1, ""))


# Returns: git's diff from the build's base ref to its commit.
def _patch(repo, b):
    return subprocess.run(["git", "-C", str(repo), "diff", b.base_ref, b.commit_sha],
                          capture_output=True, text=True, check=True).stdout


# Work that finished just before the stage limit tripped is saved as a complete snapshot
# on its branch and checked, but is never eligible.
def test_work_finished_just_before_the_stage_limit_trips_is_saved_complete(
        config, repo, tmp_path, monkeypatch):
    _builder(monkeypatch, {"game.py": GAME, "tests/test_game.py": TEST},
             answer=BuilderOut(implemented=True, what_changed="added spawn"), stop=True)
    with pytest.raises(BuildStopped) as got:
        _build(config, repo, tmp_path)
    b = got.value.build
    assert b.snapshot == "complete" and not b.incomplete
    assert "stage 'build' exceeded" in b.stopped_by
    assert {"game.py", "tests/test_game.py"} <= set(b.diff.files)
    assert b.test_results.passed, "saved work is checked like any other"
    assert _git(repo, "rev-parse", b.branch) == b.commit_sha, "recoverable from its branch"
    # Saved through a stop: not reviewed, so never eligible or approvable.
    assert candidate_status(b, None, config.gate).state != "eligible"


# A stop on the builder's own limit during a temporary edit is an ineligible checkpoint
# checked as left, and its backup files are set aside (kept for diagnosis, never in the diff).
# Setup: the builder backed up its file into a scratch folder, put the old bug back to test
# its test, and was stopped.
def test_a_stop_during_a_temporary_edit_is_a_checkpoint_and_its_backup_is_kept_aside(
        config, repo, tmp_path, monkeypatch):
    _builder(monkeypatch, {"game.py": BROKEN, "tests/test_game.py": TEST,
                           "workspace/game.py.bak2": GAME, "game.py.orig": GAME},
             answer=None, stop=False, conversation=_Stopped())
    b = _build(config, repo, tmp_path)
    assert b.snapshot == "checkpoint" and b.incomplete.startswith("MaxBudgetReached")
    aside = dict(b.set_aside)
    assert set(aside) == {"workspace/game.py.bak2", "game.py.orig"}
    assert aside["game.py.orig"] == "a backup of game.py, which the change contains"
    assert not any(f in b.diff.files for f in aside), "backups never enter a candidate"
    # The backup, the only intact copy of the edited file, is kept for diagnosis.
    assert (Path(b.set_aside_dir) / "workspace" / "game.py.bak2").read_text() == GAME
    assert not b.test_results.passed, "the mutated file is checked as it was left"
    s = candidate_status(b, None, config.gate)
    assert s.state != "eligible" and any(r.startswith("incomplete:") for r in s.reasons)
    assert "(checkpoint:" in _git(repo, "log", "-1", "--format=%s", b.branch)
    assert "game.py.bak2" not in _patch(repo, b)


# Files the ticket declares (tmp/seed.txt, workspace/layout.md, game.py.orig) are kept
# whatever their names look like; an undeclared file under workspace/ or a backup of a file
# that does not exist is kept and flagged; a real backup is set aside with its reason.
def test_a_declared_file_with_a_scratch_like_name_is_the_deliverable(
        config, repo, tmp_path, monkeypatch):
    from harness.models import Ticket

    ticket = Ticket(id="T-1", problem="p", definition_of_done="d",
                    new_files=("game.py", "tests/test_game.py", "tmp/seed.txt",
                               "workspace/layout.md", "game.py.orig"))
    _builder(monkeypatch, {"game.py": GAME, "tests/test_game.py": TEST,
                           "tmp/seed.txt": "42\n", "workspace/layout.md": "# layout\n",
                           "game.py.orig": "declared, oddly\n",
                           "workspace/notes.txt": "maybe mine\n",
                           "tests/test_game.py.bak": TEST,
                           "old.py.bak": "orphan\n"},
             answer=BuilderOut(implemented=True, what_changed="w"), stop=False)
    b = asyncio.run(_stages_for(config, repo, tmp_path).build(ticket, _approaches()[0], 1, ""))
    for declared in ("tmp/seed.txt", "workspace/layout.md", "game.py.orig"):
        assert declared in b.diff.files, declared
    assert dict(b.set_aside) == {
        "tests/test_game.py.bak": "a backup of tests/test_game.py, which the change contains"}
    flagged = dict(b.flagged_files)
    assert "workspace/notes.txt" in b.diff.files and "workspace/" in flagged["workspace/notes.txt"]
    # A "backup" of nothing may be the only copy: kept, flagged.
    assert "old.py.bak" in b.diff.files and "old.py" not in b.diff.files
    assert "old.py" in flagged["old.py.bak"], "names the original it would back up"


# classify_new_file sets aside only an unambiguous backup of a present file, flags other
# scratch-like names, keeps ordinary files, and keeps any declared file.
@pytest.mark.parametrize(("path", "verdict"), [
    ("snake_game.py.bak2", "set_aside"), ("workspace/snake_game.py.bak2", "set_aside"),
    ("src/.app.py.swp", "set_aside"), ("src/app.py~", "set_aside"),
    ("workspace/snake_game.py", "flag"), ("scratch/run.log", "flag"), ("cache.tmp", "flag"),
    ("missing.py.bak", "flag"), ("snake.py", "keep"), ("docs/backup.md", "keep"),
])
def test_what_is_set_aside_is_only_an_unambiguous_backup(path, verdict):
    from harness.runtime.git_ops import classify_new_file

    present = frozenset({"snake_game.py", "src/app.py"})
    assert classify_new_file(path, declared=frozenset(), present=present)[0] == verdict
    assert classify_new_file(path, declared=frozenset({path}), present=present) == ("keep", "")


# A budget stop with no answer from the builder saves its edit as a checkpoint.
def test_a_budget_stop_mid_work_is_a_checkpoint_not_a_loss(config, repo, tmp_path, monkeypatch):
    _builder(monkeypatch, {"game.py": GAME}, answer=None, stop=True)
    with pytest.raises(BuildStopped) as got:
        _build(config, repo, tmp_path)
    b = got.value.build
    assert b.snapshot == "checkpoint" and "spending limit was reached" in b.incomplete
    assert b.diff.files == ("game.py",) and b.stopped_by


# When the snapshot commit fails during a budget stop, the stop still raises (with no build)
# and the commit_failed record points at a recovery copy of the work.
def test_a_snapshot_that_fails_leaves_a_recovery_copy_and_the_stop_still_stops(
        config, repo, tmp_path, monkeypatch):
    from harness.runtime import git_ops

    _builder(monkeypatch, {"game.py": GAME}, answer=None, stop=True)

    # Stand-in for git_ops.commit_all that always fails.
    def refuse(**_kw):
        raise RuntimeError("index.lock exists")

    monkeypatch.setattr(git_ops, "commit_all", refuse)
    stages = _stages_for(config, repo, tmp_path)
    with pytest.raises(BuildStopped) as got:
        asyncio.run(stages.build(TICKET, _approaches()[0], 1, ""))
    assert got.value.build is None
    [failed] = [e for e in AuditLog(tmp_path / "runs", "run-rep").entries()
                if e["event"] == "commit_failed"]
    assert failed["stopped_by"] and (Path(failed["recovery"]) / "game.py").read_text() == GAME


# When one builder finishes and the other is stopped by the budget, run_ticket records both
# builds, reviews and selects nothing, and ends with budget_exceeded.
def test_a_round_stopped_by_budget_records_every_saved_build_before_it_ends(
        config, ticket, tmp_path):
    reviewed: list = []

    # Stand-in build stage: A1's build raises BuildStopped with a checkpoint, others finish.
    async def build(ticket, approach, round_no, instructions, chain=None):
        b = BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch="p", files=("src/a.py",), lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", candidate_id=f"candidate-{approach.id}",
            commit_sha="c" * 40)
        if approach.id == "A1":
            stop = BudgetExceeded("stage 'build'", 2.6, 2.5, "USD", stage="build")
            raise BuildStopped(stop, b.model_copy(update={
                "snapshot": "checkpoint", "incomplete": "stopped", "stopped_by": str(stop)}))
        return b

    # Stand-in review stage that fails the test if called.
    async def review(*a, **k):
        reviewed.append(a)
        raise AssertionError("nothing is reviewed after a stop")

    # Stand-in coordinator call that fails the test if called.
    async def synthesize(*a):
        raise AssertionError("no coordinator call after a stop")

    # Stand-in escalation.
    # Returns: the reason unchanged.
    async def escalate(reason, context):
        return reason

    stages = Stages(build=build, review=review, synthesize=synthesize, escalate=escalate,
                    snapshot_for=lambda *a: Path(tempfile.mkdtemp()))
    audit = AuditLog(tmp_path, "run-stop")
    with pytest.raises(BudgetExceeded):
        asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                               stages=stages, audit=audit, human_approved=True))
    entries = audit.entries()
    builds = {e["candidate_id"]: e for e in entries if e["event"] == "build"}
    assert set(builds) == {"candidate-A0", "candidate-A1"}
    assert builds["candidate-A1"]["snapshot"] == "checkpoint" and builds["candidate-A1"]["stopped_by"]
    assert [e["status"] for e in entries if e["event"] == "ticket_outcome"] == ["budget_exceeded"]
    assert not reviewed and not any(e["event"] in ("verdict", "gate", "candidate_selected")
                                    for e in entries)


# The run page reader shows a checkpoint saved through a stop as incomplete and a complete
# build saved through a stop as unreviewed.
def test_the_page_never_shows_saved_work_as_complete_or_approved(tmp_path):
    from harness.ui import reader
    from tests.support import audit_fixture as af

    run = tmp_path / "run-saved"
    b1 = af.build(candidate_id="candidate-a", builder_id="builder-a", branch="harness/r-1/a",
                  set_aside=[{"path": "x.py.bak", "reason": "a backup of x.py"}],
                  snapshot="checkpoint", incomplete="stopped", stopped_by="stage 'build' exceeded")
    b2 = af.build(candidate_id="candidate-b", builder_id="builder-b", branch="harness/r-1/b",
                  stopped_by="stage 'build' exceeded")
    af.write(run, af.run_start(), b1, b2, af.outcome("budget_exceeded"), af.run_end())
    states = {c["candidate_id"]: c["state"] for c in reader.live_view(run)["candidates"]}
    assert states == {"candidate-a": "incomplete", "candidate-b": "unreviewed"}, states


# Reviewer selection picks a model family that wrote none of the candidate's lineage when one
# is configured; with only two families, it excludes just the current author's.
def test_reviewers_avoid_every_family_in_the_candidate_s_ancestry_when_they_can(config):
    from harness.config import ModelSpec
    from harness.review.blind import select_reviewer_models

    fam = {"anthropic": "anthropic/claude-sonnet-5", "openai": "openai/gpt-5.6-terra",
           "google": "kimi/kimi-k3"}   # a third family
    b = BuildResult(builder_id="b", approach_id="A", branch="br", model=fam["openai"],
                    family="openai", diff=Diff(patch="p", files=("a.py",), lines_changed=1),
                    test_results=SuiteResults(passed=True, command="t", summary="s"),
                    worktree_path="/x", parent_family="openai",
                    lineage=("anthropic", "openai", "openai"))
    three = config.model_copy(update={
        "security_reviewers": tuple(ModelSpec(model=m) for m in (fam["openai"], fam["anthropic"], fam["google"])),
        "architecture_reviewers": tuple(ModelSpec(model=m) for m in (fam["anthropic"], fam["google"]))})
    picked = {m.model for m in select_reviewer_models(build=b, config=three).values()}
    assert picked == {fam["google"]}, "a family that wrote none of it, when one is configured"
    two = three.model_copy(update={
        "security_reviewers": (ModelSpec(model=fam["anthropic"]),),
        "architecture_reviewers": (ModelSpec(model=fam["anthropic"]),)})
    picked = {m.model for m in select_reviewer_models(build=b, config=two).values()}
    # With two families only the current author's is excluded; its reviewers
    # wrote earlier code in it, which the lineage on the record says.
    assert picked == {fam["anthropic"]}
    _ = Verdict, SynthesisDecision


# A checkpoint saved through a budget stop is a record to read, not a candidate to approve:
# publish.candidate_of refuses it as not_approvable.
def test_saved_work_from_a_budget_stop_cannot_be_published(config, tmp_path):
    from harness.github import publish
    from tests.support import audit_fixture as af

    run = tmp_path / "runs" / "run-5aved0000002"
    af.write(run, af.run_start(), af.build(snapshot="checkpoint", incomplete="stopped",
                                           stopped_by="stage 'build' exceeded"),
             af.outcome("budget_exceeded"), af.run_end())
    loc = publish.Locations.of(config.model_copy(update={"runs_root": tmp_path / "runs"}),
                               tickets_root=tmp_path / "tickets")
    with pytest.raises(publish.PublishRefused) as refused:
        publish.candidate_of(run, loc)
    assert refused.value.kind == "not_approvable"
