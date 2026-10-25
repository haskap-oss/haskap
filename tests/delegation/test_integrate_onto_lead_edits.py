# tests/delegation/test_integrate_onto_lead_edits.py
# Purpose: Checks that a Lead Builder that edited a file before it delegated, or between
#   two integrations, still takes its helper's change to that file.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The helper's working copy is cut from the lead's current files, its
# uncommitted edits included (workspaces.builder_child), so the helper's diff
# applies to them. git apply --3way refuses a file whose working copy does not
# match the index, so the integration applies to the working tree instead; a
# hunk that does not apply is reported as a conflict.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.delegation import workspaces
from harness.runtime import confine, git_ops, sandbox

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Runs git in cwd.
# Returns: Its stdout.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


# Function-scoped fixture: a repository with pages.py and a lead's worktree of it.
# Returns: (the repository, the worktree, tmp_path).
@pytest.fixture
def lead(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "pages.py").write_text("def total(items, per):\n    return len(items) // per\n\n\n"
                                   "def other():\n    return 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=tmp_path / "wts", branch="harness/t/lead")
    return repo, wt, tmp_path


# A helper's change to another part of a file the lead had edited uncommitted is
# integrated, keeping both edits.
def test_a_helpers_change_lands_on_a_file_the_lead_already_edited(lead):
    repo, wt, tmp = lead
    # The lead's own uncommitted edit, before it delegates.
    (wt.path / "pages.py").write_text("def total(items, per):\n    return -(-len(items) // per)\n"
                                      "\n\ndef other():\n    return 1\n")
    child, base = workspaces.builder_child(parent=wt.path, repo=repo, root=tmp / "wts",
                                           branch="harness/t/d1", node_id="d1",
                                           parent_label="builder-a")
    # The helper changes another part of the same file.
    text = (child.path / "pages.py").read_text()
    (child.path / "pages.py").write_text(text.replace("return 1", "return 2"))
    tip, changed = workspaces.finish_child(child, base=base, node_id="d1",
                                           parent_label="builder-a")
    assert changed == ["pages.py"]
    ok, conflicts, message = workspaces.integrate(parent=wt.path, parent_git_dir=wt.git_dir,
                                                  base=base, tip=tip)
    assert ok and conflicts == [], message
    merged = (wt.path / "pages.py").read_text()
    # Both: the lead's own edit, and the helper's.
    assert "-(-len(items) // per)" in merged and "return 2" in merged


# When the lead rewrote the same line meanwhile, the helper's hunk is reported as a
# conflict by path and the lead's line stays.
def test_a_hunk_that_does_not_apply_is_still_said_as_a_conflict(lead):
    repo, wt, tmp = lead
    (wt.path / "pages.py").write_text("def total(items, per):\n    return -(-len(items) // per)\n"
                                      "\n\ndef other():\n    return 1\n")
    child, base = workspaces.builder_child(parent=wt.path, repo=repo, root=tmp / "wts",
                                           branch="harness/t/d2", node_id="d2",
                                           parent_label="builder-a")
    (child.path / "pages.py").write_text((child.path / "pages.py").read_text()
                                         .replace("return 1", "return 3"))
    tip, _ = workspaces.finish_child(child, base=base, node_id="d2", parent_label="builder-a")
    # Meanwhile the lead rewrote that very line its own way.
    (wt.path / "pages.py").write_text("def total(items, per):\n    return -(-len(items) // per)\n"
                                      "\n\ndef other():\n    return 99\n")
    ok, conflicts, message = workspaces.integrate(parent=wt.path, parent_git_dir=wt.git_dir,
                                                  base=base, tip=tip)
    # Named by its path (never by git's words "patch failed").
    assert conflicts == ["pages.py"], (ok, conflicts, message)
    assert "return 99" in (wt.path / "pages.py").read_text()
