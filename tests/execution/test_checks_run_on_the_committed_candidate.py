# tests/execution/test_checks_run_on_the_committed_candidate.py
# Purpose: Checks that a candidate's acceptance tests run on the exported tree of its
#   recorded commit, not on the builder's worktree.
# Used by: pytest (scripts/run_tests.py collects it).
# The builder's worktree can hold set-aside files, ignored build output and files a
# process it left running writes after the commit, while the result is recorded as passed
# on that commit. The commit is exported beside the worktree (git_ops.check_export) and
# the later checks read that export. Uses real git, the real engine and real pytest under
# the confined runner.

from __future__ import annotations

import asyncio
import subprocess
from types import SimpleNamespace

import pytest

from harness.models import Diff
from harness.record.audit import AuditLog
from harness.runtime import confine, git_ops
from harness.specialists import runners
from harness.specialists.engine import Hooks

pytestmark = pytest.mark.skipif(confine.abi() < 1, reason="no Landlock here")


# Runs git in cwd with a fixed test identity.
# Returns: git's stdout.
# Errors: CalledProcessError when git fails.
def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c",
                           "user.email=t@localhost", *a], check=True, capture_output=True,
                          text=True).stdout


# The acceptance tests pass against the committed file even though the worktree's copy
# was rewritten after the commit.
def test_acceptance_tests_check_the_commit_not_what_the_worktree_holds_later(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=tmp_path / "wt", branch="harness/r-r1/abc")
    (wt.path / "app.py").write_text("VALUE = 'committed'\n")
    sha = git_ops.commit_all(worktree=wt, message="candidate")
    git_ops.export_tree(repo, sha, git_ops.check_export(wt.path))
    # After the commit: a process the builder left running rewrites its file.
    (wt.path / "app.py").write_text("VALUE = 'written after the commit'\n")

    h = Hooks.__new__(Hooks)
    h.team = SimpleNamespace(get=lambda r: None, app=None)
    h.config = SimpleNamespace(gate=SimpleNamespace(denylist_paths=()))
    h.audit = AuditLog(tmp_path / "runs", "r")
    h.run_dir = tmp_path / "runs" / "r"
    h.by_diff, h.results, h.test_runs = {}, {}, {}
    h.tests = runners.AcceptanceTests(
        files={"tests/test_value.py": "from app import VALUE\n\ndef test_value():\n"
                                      "    assert VALUE == 'committed'\n"},
        tests=[], untestable=[], base_results={}, commit="c")
    build = SimpleNamespace(candidate_id="candidate-a", worktree_path=str(wt.path),
                            commit_sha=sha, builder_id="b",
                            diff=Diff(patch="+x\n", files=("app.py",), lines_changed=1))
    asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), build, 1))
    assert h.test_runs["candidate-a"] == {"tests/test_value.py::test_value": "passed"}


# candidate_tree returns the worktree itself until a check export exists beside it, then
# the export.
def test_a_candidate_without_an_export_is_read_where_it_is(tmp_path):
    assert git_ops.candidate_tree(tmp_path) == tmp_path
    (tmp_path.parent / f"{tmp_path.name}.check").mkdir()
    assert git_ops.candidate_tree(tmp_path) == git_ops.check_export(tmp_path)
