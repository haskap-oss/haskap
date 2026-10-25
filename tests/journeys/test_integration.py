# tests/journeys/test_integration.py
# Purpose: Runs the pipeline over real git worktrees with the models faked out.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Covers the parts unit tests stub: worktree creation, real diff capture, the
# blind review packet built from a real diff, consensus and the gate.

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from harness.models import (
    Approach,
    BuildResult,
    ReviewVerdict,
    SuiteResults,
    SynthesisDecision,
    Verdict,
)
from harness.pipeline import Stages, run_ticket
from harness.record.audit import AuditLog
from harness.review.blind import to_review_packet
from harness.runtime.git_ops import create_worktree, opaque_branch_name, remove_worktree
from tests.support.probes import capture_diff
from tests.support.reviews import GATE_PASSED, substantive


# Runs git -C cwd with args.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Function-scoped fixture: a git repository with one commit holding src/paginate.py.
# Returns: Its path.
@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "project"
    (r / "src").mkdir(parents=True)
    (r / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return (n // per) - 1\n"
    )
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "init")
    return r


# Two worktrees on opaque branches capture separate real diffs, and neither sees the
# other's edit.
def test_worktrees_are_isolated_and_diffs_are_real(repo, tmp_path):
    root = tmp_path / "wt"
    branches = [opaque_branch_name("run-1", b) for b in ("builder-a", "builder-b")]
    wts = [create_worktree(repo=repo, root=root, branch=b) for b in branches]

    (wts[0].path / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return -(-n // per) - 1\n"
    )
    (wts[1].path / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return (n + per - 1) // per - 1\n"
    )
    (wts[1].path / "tests_new.py").write_text("def test_x():\n    assert True\n")

    d0 = capture_diff(worktree=wts[0])
    d1 = capture_diff(worktree=wts[1])

    assert d0.files == ("src/paginate.py",)
    assert set(d1.files) == {"src/paginate.py", "tests_new.py"}
    assert d0.sha256 != d1.sha256
    # Neither worktree sees the other's edit.
    assert "tests_new.py" not in d0.patch
    assert "-(-n // per)" not in d1.patch

    for wt in wts:
        remove_worktree(repo=repo, path=wt.path)


# Opaque branch names do not contain the builder id, differ per builder, and are stable
# within a run.
def test_branch_names_do_not_encode_the_builder(repo):
    a = opaque_branch_name("run-1", "builder-a")
    b = opaque_branch_name("run-1", "builder-b")
    assert "builder" not in a and "builder" not in b
    assert a != b
    # Stable within a run, so a resumed run addresses the same branch.
    assert a == opaque_branch_name("run-1", "builder-a")


# A blind review packet built from a real diff leaks neither builder id, model nor
# branch name, and keeps the change itself.
def test_real_diff_survives_into_a_blind_packet(repo, tmp_path, config, ticket):
    wt = create_worktree(
        repo=repo, root=tmp_path / "wt", branch=opaque_branch_name("run-2", "builder-a")
    )
    (wt.path / "src" / "paginate.py").write_text(
        "# fixed by builder-a running gpt-5.6-terra\n"
        "def last_page(n, per):\n    return -(-n // per) - 1\n"
    )
    diff = capture_diff(worktree=wt)

    build = BuildResult(
        builder_id="builder-a", approach_id="A0", branch=wt.branch,
        model="openai/gpt-5.6-terra", family="openai",
        diff=diff,
        test_results=SuiteResults(passed=True, command="pytest", summary="ok"),
        worktree_path=str(wt.path),
    )
    packet = to_review_packet(ticket=ticket, build=build, config=config)

    blob = packet.model_dump_json().lower()
    for token in ("builder-a", "gpt-5.6-terra", wt.branch.lower()):
        assert token not in blob, f"{token!r} leaked into the packet"
    # The substance of the change is still there for the reviewer to judge.
    assert "last_page" in packet.diff.patch

    remove_worktree(repo=repo, path=wt.path)


# run_ticket with real worktrees and diffs and faked model stages reaches a passed gate.
def test_full_ticket_run_over_real_worktrees(repo, tmp_path, config, ticket):
    cfg = config.model_copy(
        update={"repo_path": repo, "worktree_root": tmp_path / "wt"}
    )
    made: list[str] = []

    # Fake build stage: creates a worktree, writes the fix and returns a BuildResult
    #   with the real diff.
    async def build(t, approach, round_no, instructions, chain=None):
        branch = opaque_branch_name(f"run-3-r{round_no}", approach.id)
        wt = create_worktree(repo=repo, root=tmp_path / "wt", branch=branch)
        made.append(branch)
        (wt.path / "src" / "paginate.py").write_text(
            f"def last_page(n, per):  # {approach.id}\n    return -(-n // per) - 1\n"
        )
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=branch, model=cfg.builders[0].llm.model, family="openai",
            diff=capture_diff(worktree=wt),
            test_results=SuiteResults(passed=True, command="pytest", summary="ok"),
            worktree_path=str(wt.path),
        )

    # Fake review stage: returns a substantive PASS verdict for the packet.
    async def review(packet, spec, role, snapshot, *_):
        return ReviewVerdict(
            role=role, verdict=Verdict.PASS, **substantive(packet),
            model=spec.model, family="x", presented_sha256=packet.diff.sha256,
        )

    # Fake synthesis stage: selects the first build's branch.
    async def synthesize(t, builds, outcomes, round_no):
        return SynthesisDecision(
            action="select", selected_branches=(builds[0].branch,), rationale="best"
        )

    # Fake escalation stage: returns the reason as text.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    outcome = asyncio.run(
        run_ticket(
            ticket=ticket,
            approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
            config=cfg,
            stages=Stages(build=build, review=review, synthesize=synthesize,
                          escalate=escalate,
                          snapshot_for=lambda c, slot, *_: tmp_path / f"snap-{c}-{slot}"),
            audit=AuditLog(tmp_path / "runs", "run-3"),
            human_approved=True,
        )
    )

    assert outcome.status == GATE_PASSED, outcome.gate
    assert outcome.gate is not None and outcome.gate.passed
    assert made, "no worktree was created"

    for branch in made:
        remove_worktree(repo=repo, path=(tmp_path / "wt") / branch.replace("/", "_"))
