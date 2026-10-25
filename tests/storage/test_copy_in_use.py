# tests/storage/test_copy_in_use.py
# Purpose: Checks that a paused run can continue when a later run reused or still holds its
#   working copy, and that a new run never waits for another run's copy.
# Used by: pytest (scripts/run_tests.py collects it).
# Real repositories and the real git paths a run takes (repo_copy.prepare, a candidate committed
#   in a worktree, frozen and kept by workcopy_state). A live run's hold on a copy is its flock,
#   taken here as repo_copy.prepare takes it. Nothing is sandboxed; no model is called.

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import cli
from harness.runtime import git_ops, repo_copy, workcopy_state


# Returns: the stripped stdout of git -C cwd with args.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# Returns: an origin repository with one commit, at tmp/origin.
def _origin(tmp: Path) -> Path:
    origin = tmp / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git(origin, "config", k, v)
    (origin / "pages.py").write_text("def pages(n, per):\n    return n // per\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "seed")
    return origin


# Pauses run run_id in a copy of origin as a run pauses: its copy recorded, one candidate
#   committed on its branch (with a change unless empty: the builder stopped before it
#   changed a file, so the candidate is the base), frozen and kept, the worktree removed and
#   the copy released.
# Returns: {"run_dir", "copy", "branch", "sha", "base"}.
def _paused(tmp: Path, origin: Path, run_id: str, *, empty: bool) -> dict:
    copy = repo_copy.prepare(origin=origin, copy_root=tmp / "copies", run_id=run_id)
    run_dir = tmp / "runs" / run_id
    run_dir.mkdir(parents=True)
    workcopy_state.record_copy(run_dir, path=copy.path, origin=origin, base_sha=copy.base_sha,
                               empty_base=False)
    branch = f"harness/{run_id}-r1/0123456789"
    wt = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root, branch=branch)
    if empty:
        sha = copy.base_sha
    else:
        (wt.path / "pages.py").write_text("def pages(n, per):\n    return -(-n // per)\n")
        sha, _aside, _flag = git_ops.commit_candidate(
            worktree=wt, message="checkpoint", set_aside=copy.worktree_root / "aside")
    frozen = git_ops.freeze(repo=copy.path, branch=branch, expect=sha,
                            dest=copy.worktree_root / f"{run_id}.frozen")
    workcopy_state.save_candidate(
        run_dir, frozen=frozen, sha=sha, run_base=copy.base_sha, branch=branch,
        copy_path=copy.path, candidate_id="cand-a", builder_id="b1", round_no=1,
        snapshot="checkpoint", aside_dir=None)
    git_ops.remove_worktree(repo=copy.path, path=wt.path)
    repo_copy.release(copy.path)
    return {"run_dir": run_dir, "copy": copy.path, "branch": branch, "sha": sha,
            "base": copy.base_sha}


# The configuration and resume arguments cli._resume_copy_outside reads.
# Returns: (args, config).
def _resume_args(tmp: Path, origin: Path, run_id: str):
    cfg = SimpleNamespace(runs_root=tmp / "runs", repo_path=origin,
                          resolved_copy_root=tmp / "copies")
    return argparse.Namespace(run_id=run_id, locate_copy="", restore_copy=False), cfg


# A run that paused before its builder changed anything keeps a candidate that is its base.
# A later run reuses the copy and deletes the branches its target already contains, that
# one too. The paused run still resumes: nothing was built, so there is nothing to find,
# never "working copy not found".
def test_a_run_that_built_nothing_resumes_after_a_later_run_reused_its_copy(tmp_path):
    origin = _origin(tmp_path)
    p = _paused(tmp_path, origin, "run-empty", empty=True)
    later = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-later")
    repo_copy.release(later.path)
    assert later.path == p["copy"]
    gone = subprocess.run(["git", "-C", str(p["copy"]), "rev-parse", "--verify", "-q",
                           f"refs/heads/{p['branch']}"], capture_output=True, check=False)
    assert gone.returncode != 0          # the later run removed the contained branch
    st = workcopy_state.status(p["run_dir"], default_path=p["copy"])
    assert st["state"] == "not_needed" and st["nothing_built"] is True, st
    why, where = cli._resume_copy_outside(*_resume_args(tmp_path, origin, "run-empty"))
    assert why == "" and where is None
    # The resume prepares the copy on the run's own base, as every resume does.
    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-resumed",
                              base=p["base"])
    repo_copy.release(again.path)
    assert again.base_sha == p["base"]


# A candidate with work is still guarded: its branch moved is refused, as before.
def test_a_candidate_with_work_still_needs_its_branch(tmp_path):
    origin = _origin(tmp_path)
    p = _paused(tmp_path, origin, "run-work", empty=False)
    _git(p["copy"], "branch", "-f", p["branch"], p["base"])
    st = workcopy_state.status(p["run_dir"], default_path=p["copy"])
    assert st["state"] == "missing" and "different work" in st["reason"]


# A new run while another run holds the repository's copy works in a copy of its own beside
# it (repo_copy.place_for), at the origin's HEAD, and leaves the held copy alone; a run never
# waits for another run's copy.
def test_a_new_run_gets_its_own_copy_while_another_run_holds_the_shared_one(tmp_path):
    origin = _origin(tmp_path)
    held = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-holder")
    try:
        place = repo_copy.place_for(origin, tmp_path / "copies")
        assert place != held.path and place.parent == held.path.parent
        mine = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-new",
                                 place=place)
        repo_copy.release(mine.path)
        assert mine.path == place and mine.base_sha == _git(origin, "rev-parse", "HEAD")
        # Without a place given, prepare chooses the same way.
        other = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-3")
        repo_copy.release(other.path)
        assert other.path != held.path
        assert repo_copy.lock_holder(held.path)["run_id"] == "run-holder"
    finally:
        repo_copy.release(held.path)
    # Free again: the repository's own copy is the place.
    assert repo_copy.place_for(origin, tmp_path / "copies") == held.path


# A paused run whose copy a later run holds now continues in a folder of its own: its verified
# snapshot restored there (the holder's copy untouched), never refused with a process id or a
# command-line flag.
def test_a_resume_whose_copy_another_run_holds_continues_in_a_restored_copy(tmp_path):
    origin = _origin(tmp_path)
    p = _paused(tmp_path, origin, "run-paused", empty=False)
    holder = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-holder")
    try:
        assert holder.path == p["copy"]
        why, where = cli._resume_copy_outside(*_resume_args(tmp_path, origin, "run-paused"))
        assert why == "", why
        assert where is not None and where != p["copy"] and where.parent == p["copy"].parent
        assert _git(where, "rev-parse", f"refs/heads/{p['branch']}") == p["sha"]
        assert repo_copy.lock_holder(p["copy"])["run_id"] == "run-holder"
    finally:
        repo_copy.release(holder.path)


# When the held copy cannot be made again (no snapshot kept), the resume is refused naming
# the run that holds it ("run <id>", which the page names by its conversation and number),
# with no process id and no command-line flag; the page's preflight says the same.
def test_a_held_copy_without_a_snapshot_is_refused_by_name(tmp_path):
    from harness.ui import working_copy

    origin = _origin(tmp_path)
    p = _paused(tmp_path, origin, "run-paused", empty=False)
    for f in (p["run_dir"] / workcopy_state.DIR).glob("*.bundle"):
        f.unlink()
    holder = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-holder")
    try:
        why, where = cli._resume_copy_outside(*_resume_args(tmp_path, origin, "run-paused"))
        assert where is None and "run run-holder is working in this run's working copy" in why
        for word in ("pid", "--", "fresh"):
            assert word not in why, why
        cfg = SimpleNamespace(resolved_copy_root=tmp_path / "copies")
        answer = working_copy.blocks_resume(cfg, p["run_dir"])
        assert answer["kind"] == "working_copy_busy" and "run run-holder" in answer["error"]
        assert "pid" not in answer["error"] and "--" not in answer["error"] + answer["recovery"]
        # The run's own prepare, if it got that far, says the same without a pid.
        with pytest.raises(repo_copy.CopyError) as got:
            repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-x",
                              path=p["copy"])
        assert "run run-holder is working in" in str(got.value) and "pid" not in str(got.value)
    finally:
        repo_copy.release(holder.path)
