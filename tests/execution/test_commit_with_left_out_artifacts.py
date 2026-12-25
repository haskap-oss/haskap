# tests/execution/test_commit_with_left_out_artifacts.py
# Purpose: Checks that commit_all takes a commit already made in the copy when the only files left in
#   it are untracked artifacts the commit leaves out.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine, git_ops

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")


# Runs git in repo and returns its stripped stdout.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# The builder committed its work and left a __pycache__ behind: commit_all returns the
# builder's commit instead of raising.
def test_a_builders_commit_is_taken_despite_a_left_out_pycache(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    _git(copy, "init", "-q", "-b", "main")
    _git(copy, "config", "user.email", "t@t")
    _git(copy, "config", "user.name", "t")
    (copy / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(copy, "add", "-A")
    _git(copy, "commit", "-qm", "base")
    base = _git(copy, "rev-parse", "HEAD")
    wt = git_ops.Worktree(path=copy, branch="", base_ref=base, git_dir=git_ops.copy_git_dir(copy))
    (wt.path / "a.py").write_text("x = 2\n", encoding="utf-8")
    _git(wt.path, "commit", "-qam", "the builder's own commit")
    own = _git(wt.path, "rev-parse", "HEAD")
    (wt.path / "__pycache__").mkdir()
    (wt.path / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"\0")
    assert git_ops.something_to_commit(wt)
    assert git_ops.commit_all(worktree=wt, message="candidate") == own


# Nothing changed at all beyond the artifact: still "nothing to commit".
def test_only_a_left_out_artifact_is_still_nothing_to_commit(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    _git(copy, "init", "-q", "-b", "main")
    _git(copy, "config", "user.email", "t@t")
    _git(copy, "config", "user.name", "t")
    (copy / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(copy, "add", "-A")
    _git(copy, "commit", "-qm", "base")
    base = _git(copy, "rev-parse", "HEAD")
    wt = git_ops.Worktree(path=copy, branch="", base_ref=base, git_dir=git_ops.copy_git_dir(copy))
    (wt.path / "__pycache__").mkdir()
    (wt.path / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"\0")
    assert not git_ops.something_to_commit(wt)
    with pytest.raises(git_ops.GitError, match="nothing to commit"):
        git_ops.commit_all(worktree=wt, message="candidate")
    # Anything else in the copy, new or changed, is something to commit.
    (wt.path / "new.py").write_text("y = 1\n", encoding="utf-8")
    assert git_ops.something_to_commit(wt)
    (wt.path / "new.py").unlink()
    (wt.path / "a.py").write_text("x = 2\n", encoding="utf-8")
    assert git_ops.something_to_commit(wt)
