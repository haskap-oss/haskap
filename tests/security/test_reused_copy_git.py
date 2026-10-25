# tests/security/test_reused_copy_git.py
# Purpose: Checks that reusing a working copy runs nothing the copy's own git config names
#   with the harness's authority, and that a copy whose branches cannot be read is never
#   offered for deletion (harness.runtime.repo_copy, harness.decide.retention).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A working copy's .git/config is written by an earlier run's builders. The traps here are
# config a builder can plant whose command writes a marker outside the copy.

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from harness.decide import retention
from harness.runtime import confine, repo_copy

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")


# Runs git in repo and returns its stripped stdout; raises CalledProcessError on failure.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# A reused copy of a repository with no commits gets the empty base made outside it: with
# the copy's object store pointed elsewhere by a builder (a link), nothing is written
# there with the harness's authority; the reuse is refused instead.
def test_the_empty_base_is_not_written_where_a_reused_copy_points(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q")
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1")
    repo_copy.release(first.path)
    outside = tmp_path / "outside-objects"
    objects = first.path / ".git" / "objects"
    shutil.copytree(objects, outside)
    shutil.rmtree(objects)
    objects.symlink_to(outside)
    before = sorted(p.relative_to(outside) for p in outside.rglob("*"))
    shutil.rmtree(outside / first.base_sha[:2])

    with pytest.raises(repo_copy.CopyError):
        repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-2")

    after = sorted(p.relative_to(outside) for p in outside.rglob("*"))
    assert len(after) == len(before) - 2, "the harness wrote the empty base where the copy pointed"


# A reused copy of a repository with no commits gets the same empty base again, and a
# signing program the copy's config names (commit.gpgSign with gpg.program) does not run.
def test_a_signing_program_planted_in_a_reused_copy_does_not_run(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q")
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1")
    repo_copy.release(first.path)
    marker = tmp_path / "SIGNER_RAN"
    signer = tmp_path / "signer.sh"
    signer.write_text(f"#!/bin/sh\necho ran > {marker}\nexit 1\n")
    signer.chmod(0o755)
    _git(first.path, "config", "commit.gpgSign", "true")
    _git(first.path, "config", "gpg.program", str(signer))
    shutil.rmtree(first.path / ".git" / "objects" / first.base_sha[:2])

    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-2")

    assert not marker.exists(), "the copy's signing program ran"
    assert again.reused and again.empty_base and again.base_sha == first.base_sha
    assert repo_copy.copy_head(again.path) == first.base_sha


# A copy holding a branch with unmerged work, whose repository git can no longer read, is
# protected from pruning (not taken for a copy with no branches), and naming it in release
# makes it a candidate that says what it destroys is unknown.
def test_a_copy_whose_branches_cannot_be_read_is_protected(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q")
    _git(origin, "config", "user.email", "t@t")
    _git(origin, "config", "user.name", "t")
    (origin / "a.py").write_text("x = 1\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "init")
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1")
    _git(copy.path, "-c", "user.email=t@t", "-c", "user.name=t", "checkout", "-q", "-b",
         "harness/run-1-r1/eeeeeeeeee")
    (copy.path / "work.py").write_text("y = 2\n")
    _git(copy.path, "add", "work.py")
    _git(copy.path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "w")
    _git(copy.path, "checkout", "-q", "--detach", copy.base_sha)
    repo_copy.release(copy.path)
    # Unreadable for git: the copy's HEAD no longer names anything.
    (copy.path / ".git" / "HEAD").write_text("garbage\n")

    plan = retention.copy_plan(copy_root=tmp_path / "copies")
    assert plan.candidates == [], "a copy git cannot read was offered for deletion"
    assert any("could not be read" in why for _, why in plan.protected)

    released = retention.copy_plan(copy_root=tmp_path / "copies", release=[copy.path.name])
    assert [c.run_id for c in released.candidates] == [copy.path.name]
    assert "unknown" in released.candidates[0].reason
