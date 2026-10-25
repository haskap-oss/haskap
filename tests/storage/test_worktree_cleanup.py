# tests/storage/test_worktree_cleanup.py
# Purpose: Checks that builder worktrees are removed with their run while their branches
#   survive, and that what a killed run leaves is found and reclaimable without touching a
#   run still going.
# Used by: pytest (scripts/run_tests.py collects it).
# Each builder gets a full checkout in which its tooling builds a virtualenv, so leftover
#   worktrees take a lot of disk space and are easy to miss because the worktree root is
#   gitignored.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.decide import retention
from harness.runtime.git_ops import (
    create_worktree,
    remove_run_worktrees,
    worktrees_by_run,
)

ROOT = Path(__file__).resolve().parents[2]


# Per test: a git repository on main with one committed file.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=r, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=r, check=True)
    (r / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=r, check=True)
    return r


# Checks that remove_run_worktrees removes a run's three worktree directories and keeps
#   their branches (the work is on the branch).
def test_a_runs_worktrees_are_removed_and_its_branches_survive(repo, tmp_path):
    root = tmp_path / "wt"
    for i in range(3):
        create_worktree(repo=repo, root=root,
                        branch=f"harness/run-abc123-r1/{i:010x}")
    assert len(list(root.iterdir())) == 3

    gone = remove_run_worktrees(repo=repo, root=root, run_id="run-abc123")
    assert len(gone) == 3
    assert not any(p.exists() for p in gone)

    branches = subprocess.run(["git", "branch", "--list", "harness/*"],
                              cwd=repo, capture_output=True, text=True,
                              check=True).stdout
    assert branches.count("harness/run-abc123") == 3, (
        f"removing the worktrees discarded the work: {branches!r}")


# Checks that removing one run's worktrees leaves another run's.
def test_only_the_named_runs_worktrees_go(repo, tmp_path):
    root = tmp_path / "wt"
    create_worktree(repo=repo, root=root, branch="harness/run-aaa-r1/0000000001")
    create_worktree(repo=repo, root=root, branch="harness/run-bbb-r1/0000000002")

    remove_run_worktrees(repo=repo, root=root, run_id="run-aaa")
    left = worktrees_by_run(root)
    assert list(left) == ["run-bbb"], left


# Checks that worktrees_by_run reads run ids with several hyphens from worktree directory
#   names.
def test_run_ids_containing_hyphens_are_recognised(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    for name in ("harness_run-agg-4-r2_99c8d181b1",
                 "harness_run-agg-signature-2-r1_0a1b2c3d4e",
                 "harness_run-18c75b8e2592-r1_3db2d08e85"):
        (root / name).mkdir()
    assert sorted(worktrees_by_run(root)) == [
        "run-18c75b8e2592", "run-agg-4", "run-agg-signature-2"]


# Checks that a directory whose name is not a worktree name is not attributed to any run.
def test_a_directory_that_is_not_a_worktree_is_left_alone(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    (root / "notes").mkdir()
    (root / "harness_run-x-r1_deadbeef01").mkdir()
    assert list(worktrees_by_run(root)) == ["run-x"]


# Checks that the retention plan proposes a dead run's worktree for removal and protects a
#   live run's; SIGKILL runs no cleanup, so the run id in the directory name is what
#   identifies leftovers.
def test_orphans_from_a_killed_run_are_proposed_for_removal(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    (root / "harness_run-dead-r1_00000000ab").mkdir()
    (root / "harness_run-live-r1_00000000cd").mkdir()

    plan = retention.worktree_plan(worktree_root=root, live_run_ids=["run-live"])
    assert [c.run_id for c in plan.candidates] == ["harness_run-dead-r1_00000000ab"]
    assert plan.protected == [("run-live", "this run is still going")]




# Checks that harness prune --worktrees --delete keeps the worktree of a run whose heartbeat
#   is fresh and removes those of an ended run and a killed one.
def test_prune_worktrees_delete_keeps_the_worktrees_of_a_run_still_going(tmp_path, monkeypatch,
                                                                         capsys):
    import argparse
    import json
    import time
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from harness import cli
    from harness.record import heartbeat

    wt, runs, copies = tmp_path / "wt", tmp_path / "runs", tmp_path / "copies"
    for d in (wt, copies):
        d.mkdir()
    for rid, beat in (("run-live", {"ended": False, "age": 0}),
                      ("run-ended", {"ended": True, "age": 0}),
                      ("run-killed", {"ended": False, "age": 3600})):
        (wt / f"harness_{rid}-r1_00000000ab").mkdir()
        (runs / rid).mkdir(parents=True)
        ts = datetime.fromtimestamp(time.time() - beat["age"], UTC).isoformat()
        (runs / rid / heartbeat.FILE_NAME).write_text(
            json.dumps({"ts": ts, "run_id": rid, "ended": beat["ended"]}))
    config = SimpleNamespace(worktree_root=wt, resolved_copy_root=copies, runs_root=runs)
    monkeypatch.setattr(cli, "_config_for", lambda args: config)
    args = argparse.Namespace(copies=False, worktrees=True, delete=True)
    assert cli.cmd_prune(args) == 0
    assert sorted(p.name for p in wt.iterdir()) == ["harness_run-live-r1_00000000ab"]
    assert "run-live" in capsys.readouterr().out
