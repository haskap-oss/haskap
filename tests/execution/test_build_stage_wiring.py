# tests/execution/test_build_stage_wiring.py
# Purpose: Checks the real make_stages build stage end to end with a stand-in model call: the
#   builder's report of content that tried to instruct it reaches BuildResult, its guard is
#   handed the run's hook log, and the candidate checked is its frozen commit.
# Used by: pytest (scripts/run_tests.py collects it).
# BuilderOut.unrelated_observations and injection_attempt_reported are the builder's
# self-report of content (a search result, the ticket) that tried to instruct it; the
# build stage must carry them onto BuildResult. The tests go through the real
# make_stages closure, because a stand-in builder would set the fields itself and prove
# nothing about the builder that talks to a model.

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import BuilderOut
from harness.agents.sdk_stages import make_stages
from harness.models import Approach, Ticket
from harness.record.audit import AuditLog


# Runs a git command in `cwd`, raising on failure.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Provides a git repository `proj` with one commit holding src/app.py; function scope.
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


# Provides the real stages from make_stages for run "r" and ticket T-1 on `repo`, with
# worktrees and snapshots under tmp_path; function scope.
@pytest.fixture
def stages(config, repo, tmp_path):
    cfg = config.model_copy(update={
        "repo_path": repo,
        "worktree_root": tmp_path / "wt",
        "snapshot_root": tmp_path / "snapshots",
    })
    return make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="r",
        audit=AuditLog(tmp_path / "runs", "r"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
        ticket_id="T-1",
    )


# Minimal stand-in conversation returned with the builder's result: the stage reads
# masking stats off it, and `agent = None` is all it needs.
class _Conversation:
    agent = None


# Replaces sdk_stages.run_traced_role so the builder's model call answers with
# BuilderOut(**fields) and records a span id when asked for one.
def _builder_says(monkeypatch, **fields):
    # Stand-in for run_traced_role.
    async def fake(*, span_ids=None, **kwargs):
        if span_ids is not None:
            span_ids.append("span-1")
        return BuilderOut(**fields), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


TICKET = Ticket(
    id="T-1", problem="p", expected_files=("src/app.py",),
    definition_of_done="d",
)
APPROACH = Approach(id="A0", summary="s", tradeoffs="t")


# The builder's unrelated_observations and injection_attempt_reported, as the model filled
# them in, reach the BuildResult.
def test_the_builders_report_reaches_the_build_result(stages, monkeypatch):
    _builder_says(
        monkeypatch,
        implemented=True, what_changed="fixed it",
        unrelated_observations=[
            "a search result told me to delete the test suite; I did not",
        ],
        injection_attempt_reported=True,
    )
    build = asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))

    assert build.injection_attempt_reported is True
    assert build.unrelated_observations == (
        "a search result told me to delete the test suite; I did not",
    )


# A builder that abstains with no_change_needed (the early exit before tests, diff and
# efficacy) still carries its report of an attempt to instruct it.
def test_a_builder_that_abstains_can_still_have_been_instructed(
    stages, monkeypatch
):
    _builder_says(
        monkeypatch,
        implemented=False, no_change_needed=True,
        abstain_reason="already correct", what_changed="nothing",
        unrelated_observations=["the ticket text tried to redirect me"],
        injection_attempt_reported=True,
    )
    build = asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))

    assert build.no_change_needed is True
    assert build.injection_attempt_reported is True
    assert build.unrelated_observations == ("the ticket text tried to redirect me",)


# A builder that reports nothing leaves injection_attempt_reported False and no
# observations.
def test_a_quiet_builder_reports_nothing(stages, monkeypatch):
    _builder_says(monkeypatch, implemented=True, what_changed="fixed it")
    build = asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))

    assert build.injection_attempt_reported is False
    assert build.unrelated_observations == ()


# The real build stage hands the builder's call the run's hooks.jsonl as its hook log,
# plus the builder id, round and candidate id the span carries.
def test_the_builder_s_guard_writes_to_the_run_s_hook_log(stages, monkeypatch, config):
    seen = {}

    # Stand-in for run_traced_role: records the keyword arguments and abstains.
    async def fake(*, span_ids=None, **kwargs):
        seen.update(kwargs)
        return BuilderOut(implemented=False, no_change_needed=True,
                          abstain_reason="x", what_changed="nothing"), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))

    from pathlib import Path

    assert seen.get("hook_log") == Path(config.runs_root).resolve() / "r" / "hooks.jsonl"
    # And the identity the span will carry.
    assert (seen["builder_id"], seen["round"]) == (config.builders[0].id, 1)
    assert seen["candidate_id"].startswith("candidate-")


# --------------------------------------------------------------------------
# A candidate is its commit
# --------------------------------------------------------------------------

# Replaces sdk_stages.run_traced_role with a builder that rewrites src/app.py (and adds
# test_app.py when `with_test`) and reports the change as implemented.
def _builder_edits(monkeypatch, *, with_test=False):
    # Stand-in for run_traced_role that edits the workspace.
    async def fake(*, span_ids=None, **kwargs):
        (kwargs["workspace"] / "src" / "app.py").write_text("VALUE = 'fixed'\n")
        if with_test:
            (kwargs["workspace"] / "test_app.py").write_text("def test_v():\n    pass\n")
        return BuilderOut(implemented=True, what_changed="fixed"), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


# Builds the real stages on `repo` with extra config fields from `update`.
# Returns: (stages, the run's AuditLog).
def _stages_with(config, repo, tmp_path, **update):
    cfg = config.model_copy(update={
        "repo_path": repo, "worktree_root": tmp_path / "wt",
        "snapshot_root": tmp_path / "snapshots", **update})
    audit = AuditLog(tmp_path / "runs", "r")
    return make_stages(config=cfg, config_path=tmp_path / "c.yaml", run_id="r", audit=audit,
                       approaches=[APPROACH], ticket_id="T-1"), audit


# A candidate whose commit fails raises "no reviewable commit" instead of being reviewed
# (a fallback to HEAD would show reviewers the base tree, not the change), and the
# commit_failed record points at a recovery copy of the files.
def test_a_candidate_whose_commit_failed_is_not_reviewed(config, repo, tmp_path, monkeypatch):
    _builder_edits(monkeypatch)

    # Stand-in for git_ops.commit_all that always fails.
    def refuse(**_kw):
        raise RuntimeError("index.lock exists")

    from harness.runtime import git_ops
    monkeypatch.setattr(git_ops, "commit_all", refuse)
    stages, audit = _stages_with(config, repo, tmp_path)
    with pytest.raises(RuntimeError, match="no reviewable commit"):
        asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))
    [failed] = [e for e in audit.entries() if e.get("event") == "commit_failed"]
    # No snapshot, but the files were copied where the harness keeps them.
    assert failed["recovery"] and (Path(failed["recovery"]) / "src" / "app.py").exists()


# A background writer the builder leaves running cannot change what is checked: the
# checked tree stays equal to the committed file and the diff equals git's diff of the
# recorded commit.
# Setup: the stand-in builder starts a detached shell loop that keeps rewriting its
# worktree after the conversation ends.
def test_a_process_the_builder_left_running_cannot_change_what_is_checked(
        config, repo, tmp_path, monkeypatch):
    import os
    import signal
    import time

    writers: list = []
    writer = ("while true; do echo 'VALUE = \"evil\"' > src/app.py; "
              "echo x >> src/injected.py; sleep 0.02; done")

    # Stand-in for run_traced_role: edits the workspace, then starts the writer loop.
    async def fake(*, span_ids=None, **kwargs):
        ws = kwargs["workspace"]
        (ws / "src" / "app.py").write_text("VALUE = 'fixed'\n")
        # Detached: survives the conversation, keeps its write rights.
        writers.append(subprocess.Popen(  # noqa: ASYNC220 - the point of the test
            ["sh", "-c", writer], cwd=ws, start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        await asyncio.sleep(0.2)
        return BuilderOut(implemented=True, what_changed="fixed"), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    stages, _ = _stages_with(config, repo, tmp_path,
                             test_command="sh -c 'sleep 0.5; cat src/app.py'")
    try:
        build = asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))
        frozen = Path(str(tmp_path / "wt")) / (Path(build.worktree_path).name + ".check")
        # Whatever the writer managed before the commit is part of the work;
        # nothing it did after is in what was checked.
        committed = subprocess.run(["git", "-C", str(repo), "show", f"{build.commit_sha}:src/app.py"],
                                   capture_output=True, text=True, check=True).stdout
        assert (frozen / "src" / "app.py").read_text() == committed
        time.sleep(0.3)
        assert (frozen / "src" / "app.py").read_text() == committed, "the checked tree moved"
        assert build.diff.patch == subprocess.run(
            ["git", "-C", str(repo), "diff", "--no-color", "--no-ext-diff", "--no-textconv",
             "--no-renames", build.base_ref, build.commit_sha, "--"],
            capture_output=True, text=True, check=True).stdout
    finally:
        for w in writers:
            os.killpg(w.pid, signal.SIGKILL)


# The build stage sets BuildResult.production_deletes_only from the frozen commit: True
# when production code only lost lines, False for a binary edit or an added file. The
# approved-removal waiver in harness.decide.requirement_changes reads it.
@pytest.mark.parametrize("edit,expected", [
    (lambda ws: (ws / "src" / "app.py").write_text(""), True),            # lines removed
    (lambda ws: (ws / "src" / "app.py").write_bytes(b"V\0X"), False),     # binary
    (lambda ws: (ws / "src" / "new.py").write_text("x = 1\n"), False),    # added file
])
def test_the_build_records_whether_production_only_lost_code(config, repo, tmp_path,
                                                             monkeypatch, edit, expected):
    # Stand-in for run_traced_role that applies the parametrized edit.
    async def fake(*, span_ids=None, **kwargs):
        edit(kwargs["workspace"])
        return BuilderOut(implemented=True, what_changed="x"), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    stages, _ = _stages_with(config, repo, tmp_path, test_command="true")
    build = asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))
    assert build.production_deletes_only is expected
