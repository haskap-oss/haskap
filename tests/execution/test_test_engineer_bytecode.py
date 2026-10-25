# tests/execution/test_test_engineer_bytecode.py
# Purpose: Checks that the Python bytecode cache a test engineer's own test run leaves in its
#   worktree is not committed with the acceptance tests, not counted as a test, and not
#   recorded as one of the tests handed to the builders.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

from harness.agents.schemas import AcceptanceTestsOut
from harness.specialists.engine import Hooks


# Runs git in `cwd`, raising on failure.
# Returns: its stdout.
def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True,
                          text=True).stdout


# Hooks.before_rounds, with a stand-in test engineer that writes a test and a .pyc under
# tests/__pycache__, commits, keeps and records only tests/test_ac.py.
def test_the_bytecode_a_test_run_leaves_is_not_committed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "base")
    recorded = []

    # Stand-in test engineer call: writes tests/test_ac.py and a bytecode file beside it.
    async def traced(**kw):
        tests = Path(kw["workspace"]) / "tests"
        (tests / "__pycache__").mkdir(parents=True, exist_ok=True)
        (tests / "test_ac.py").write_text("def test_ac():\n    assert True\n")
        (tests / "__pycache__" / "test_ac.cpython-312-pytest-9.1.1.pyc").write_bytes(b"\x00\xff\x00")
        return AcceptanceTestsOut(), None

    # Stand-in for git_ops.commit_all: stages everything and commits.
    # Returns: the new HEAD sha.
    def commit_all(*, worktree, message):
        _git(worktree.path, "add", "-A")
        _git(worktree.path, "-c", "user.name=t", "-c", "user.email=t@localhost",
             "commit", "-qm", message)
        return _git(worktree.path, "rev-parse", "HEAD").strip()

    h = Hooks.__new__(Hooks)
    h.team = SimpleNamespace(get=lambda r: SimpleNamespace(model=None) if r == "test_engineer" else None)
    h.repo, h.traced, h.config, h.config_path = repo, traced, None, None
    h.worktree_root = tmp_path / "wt"
    h.create_worktree = lambda **kw: SimpleNamespace(path=str(repo), base_ref="HEAD", branch="main")
    h.commit_all, h.audit = commit_all, SimpleNamespace(record=recorded.append)
    h._take_up_partial = lambda wt, role: False
    asyncio.run(h.before_rounds(SimpleNamespace(id="T-1", problem="p", definition_of_done="d", acceptance_criteria=[])))
    assert h.tests.rejected == ""
    assert sorted(h.tests.files) == ["tests/test_ac.py"]
    assert _git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["tests/test_ac.py"]
    assert recorded[-1].files == ["tests/test_ac.py"]
