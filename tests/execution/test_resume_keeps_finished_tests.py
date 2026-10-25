# tests/execution/test_resume_keeps_finished_tests.py
# Purpose: Checks that resuming a run whose test engineer had finished keeps the acceptance tests
#   it committed, and asks the engineer again when that work cannot be put back.
# Used by: pytest (scripts/run_tests.py collects it).
# A finished call is answered from the record without running its tools, so a replayed answer
# without its work would find no test file in the re-created worktree and the tests would be
# rejected. Real git and the real engine; the model call is a stand-in that behaves as a replay
# does (an answer, no tool run).

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import AcceptanceTestsOut
from harness.record.audit import AuditLog
from harness.runtime import confine, git_ops
from harness.specialists.engine import Hooks

# The whole module needs Landlock.
pytestmark = pytest.mark.skipif(confine.abi() < 1, reason="no Landlock here")
TEST = "def test_ac1():\n    assert 1 + 1 == 2\n"
TICKET = SimpleNamespace(id="T-1", problem="p", definition_of_done="d", acceptance_criteria=[])


# Runs git in cwd with a fixed identity.
# Returns: its stdout.
def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c",
                           "user.email=t@localhost", *a], check=True, capture_output=True,
                          text=True).stdout


# Builds an engine Hooks without running its constructor: a team with only a test engineer,
#   traced as the model call, real git worktree and commit functions, an AuditLog for run_id,
#   and origin as the run it resumes (None for a new run).
def _hooks(repo: Path, tmp_path: Path, run_id: str, traced, origin: Path | None) -> Hooks:
    h = Hooks.__new__(Hooks)
    h.team = SimpleNamespace(get=lambda r: SimpleNamespace(model=None)
                             if r == "test_engineer" else None)
    h.repo, h.traced, h.config, h.config_path = repo, traced, None, None
    h.worktree_root = tmp_path / "wt"
    h.create_worktree = git_ops.create_worktree
    h.commit_all = git_ops.commit_all
    h.audit = AuditLog(tmp_path / "runs", run_id)
    h.origin_dir = origin
    h.tests = None
    return h


# Provides a git repository with one base commit (README.md).
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / "README.md").write_text("x\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# Runs the acceptance-test step of a first run whose test engineer writes and commits TEST.
# Returns: that run's directory.
def _origin(repo, tmp_path) -> Path:
    # Stand-in model call that writes TEST into the workspace.
    async def first(**kw):
        (Path(kw["workspace"]) / "tests").mkdir(exist_ok=True)
        (Path(kw["workspace"]) / "tests" / "test_ac.py").write_text(TEST)
        return AcceptanceTestsOut(), None

    h = _hooks(repo, tmp_path, "run-origin", first, None)
    asyncio.run(h.before_rounds(TICKET))
    assert h.tests.files == {"tests/test_ac.py": TEST} and h.tests.commit
    return h.audit.dir


# Runs the acceptance-test step of a run resumed from origin with a stand-in that replays
#   unless replay is turned off, in which case it writes TEST again.
# Returns: (hooks, what each call was: "replayed" or "asked again").
def _resume(repo, tmp_path, origin):
    asked = []

    # Stand-in model call: answers from the record, or writes TEST when called with replay_from
    #   None.
    async def replaying(**kw):
        # A finished call is answered from its record unless replay is off.
        fresh = "replay_from" in kw and kw["replay_from"] is None
        asked.append("asked again" if fresh else "replayed")
        if fresh:
            (Path(kw["workspace"]) / "tests").mkdir(exist_ok=True)
            (Path(kw["workspace"]) / "tests" / "test_ac.py").write_text(TEST)
        return AcceptanceTestsOut(), None

    h = _hooks(repo, tmp_path, "run-resumed", replaying, origin)
    asyncio.run(h.before_rounds(TICKET))
    return h, asked


# On the same base, the engineer's call is replayed and its committed tests are put back and
#   accepted.
def test_a_replayed_test_engineer_keeps_the_tests_it_committed(repo, tmp_path):
    origin = _origin(repo, tmp_path)
    h, asked = _resume(repo, tmp_path, origin)
    # (A second turn, when the fixed rules ask the engineer to revise, is
    # replayed the same way.)
    assert set(asked) == {"replayed"}
    assert h.tests.rejected == "", h.tests.rejected
    assert h.tests.files == {"tests/test_ac.py": TEST}
    assert h.tests.base_results


# When the repository moved on since the tests were made, the engineer is asked again and its
#   new tests are accepted.
def test_tests_that_cannot_be_put_back_are_asked_for_again(repo, tmp_path):
    origin = _origin(repo, tmp_path)
    # The working copy moved on: the tests were made on another base.
    (repo / "NEW.md").write_text("y\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "moved")
    h, asked = _resume(repo, tmp_path, origin)
    assert set(asked) == {"asked again"}
    assert h.tests.rejected == "" and h.tests.files == {"tests/test_ac.py": TEST}
