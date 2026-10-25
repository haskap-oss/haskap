# tests/delegation/test_integrate_untracked_lead_files.py
# Purpose: Checks that a Lead Builder that created a file and has not committed it still
#   takes its helper's change to that file.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The helper's working copy holds the lead's untracked files
# (workspaces.builder_child), so its base commit has the file and its diff is a
# modification. git apply --3way would refuse that on the lead's working copy
# ("does not exist in index"), so each file is merged from the helper's base
# onto the lead's working tree instead.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.delegation import workspaces
from harness.runtime import confine, git_ops, sandbox

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

LEAD_FILE = ("def add(a, b):\n    return a + b\n\n\n"
             "def test_one():\n    assert add(1, 1) == 2\n\n\n"
             "def test_two():\n    assert add(2, 2) == 4\n")


# Runs git in cwd.
# Returns: Its stdout.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


# Function-scoped fixture: a repository with app.py and a lead's worktree in which the
# lead wrote tests/test_extra.py without committing it.
# Returns: (the repository, the worktree, tmp_path).
@pytest.fixture
def lead(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "app.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=tmp_path / "wts", branch="harness/t/lead")
    # The lead writes a new file itself and does not commit it.
    (wt.path / "tests").mkdir()
    (wt.path / "tests" / "test_extra.py").write_text(LEAD_FILE)
    return repo, wt, tmp_path


# Returns: The helper's child worktree and base, cut from the lead's current files.
def _delegate(repo, wt, tmp, node_id):
    return workspaces.builder_child(parent=wt.path, repo=repo, root=tmp / "wts",
                                    branch=f"harness/t/{node_id}", node_id=node_id,
                                    parent_label="lead-builder")


# Returns: The helper's tip commit and changed files.
def _finish(child, base, node_id):
    return workspaces.finish_child(child, base=base, node_id=node_id,
                                   parent_label="lead-builder")


# Returns: (ok, conflicts, message) of integrating the helper's work onto the lead's
#   working tree.
def _integrate(wt, base, tip):
    return workspaces.integrate(parent=wt.path, parent_git_dir=wt.git_dir, base=base, tip=tip)


# A test the helper added to the lead's untracked file is integrated exactly, and the
# file stays untracked for the lead to commit.
def test_a_helpers_test_added_to_the_leads_untracked_file_is_integrated(lead):
    repo, wt, tmp = lead
    child, base = _delegate(repo, wt, tmp, "d3")
    # The helper sees the lead's file and adds one test to it.
    target = child.path / "tests" / "test_extra.py"
    assert target.read_text() == LEAD_FILE
    target.write_text(LEAD_FILE.replace(
        "\n\ndef test_two", "\n\ndef test_apostrophe():\n    assert add(0, 3) == 3\n\n\n"
        "def test_two"))
    tip, changed = _finish(child, base, "d3")
    assert changed == ["tests/test_extra.py"]
    ok, conflicts, message = _integrate(wt, base, tip)
    assert ok and conflicts == [], message
    merged = (wt.path / "tests" / "test_extra.py").read_text()
    assert "def test_apostrophe" in merged and "def test_one" in merged \
        and "def test_two" in merged
    # Exactly the helper's file, and the lead's index untouched: still the
    # lead's own new file, for the lead to commit with the rest of its work.
    assert merged == target.read_text()
    assert _git(wt.path, "status", "--porcelain", "--", "tests").strip() == "?? tests/"


# A change to the lead's untracked file and the helper's new files, binary and CRLF
# bytes kept exactly, land together.
def test_a_new_file_and_a_change_to_the_leads_untracked_file_land_together(lead):
    repo, wt, tmp = lead
    child, base = _delegate(repo, wt, tmp, "d4")
    (child.path / "tests" / "test_extra.py").write_text(LEAD_FILE + "\n\ndef test_three():\n"
                                                        "    assert add(1, 2) == 3\n")
    # A new file of the helper's own, CRLF and bytes kept exactly.
    (child.path / "tests" / "data.bin").write_bytes(b"\x00\x01line\r\nend\r\n\xff")
    (child.path / "notes.txt").write_bytes(b"one\r\ntwo\r\n")
    tip, changed = _finish(child, base, "d4")
    assert changed == ["notes.txt", "tests/data.bin", "tests/test_extra.py"]
    ok, conflicts, message = _integrate(wt, base, tip)
    assert ok and conflicts == [], message
    assert "def test_three" in (wt.path / "tests" / "test_extra.py").read_text()
    assert (wt.path / "tests" / "data.bin").read_bytes() == b"\x00\x01line\r\nend\r\n\xff"
    assert (wt.path / "notes.txt").read_bytes() == b"one\r\ntwo\r\n"


# A helper's new file alone integrates, and the lead's untracked file is unchanged.
def test_a_helpers_new_file_alone_still_integrates(lead):
    repo, wt, tmp = lead
    child, base = _delegate(repo, wt, tmp, "d5")
    (child.path / "helper_only.py").write_text("Y = 2\n")
    tip, changed = _finish(child, base, "d5")
    assert changed == ["helper_only.py"]
    ok, conflicts, message = _integrate(wt, base, tip)
    assert ok and conflicts == [], message
    assert (wt.path / "helper_only.py").read_text() == "Y = 2\n"
    assert (wt.path / "tests" / "test_extra.py").read_text() == LEAD_FILE


# Changes by the helper and the lead in different places of the untracked file merge
# without conflict.
def test_both_changed_the_leads_untracked_file_in_different_places(lead):
    repo, wt, tmp = lead
    child, base = _delegate(repo, wt, tmp, "d6")
    (child.path / "tests" / "test_extra.py").write_text(
        LEAD_FILE.replace("assert add(2, 2) == 4", "assert add(2, 2) == 4\n    assert add(0, 0) == 0"))
    tip, _ = _finish(child, base, "d6")
    # Meanwhile the lead edited the top of the same file.
    (wt.path / "tests" / "test_extra.py").write_text(
        LEAD_FILE.replace("def add(a, b):\n", "def add(a, b):\n    \"\"\"Sum.\"\"\"\n"))
    ok, conflicts, message = _integrate(wt, base, tip)
    assert ok and conflicts == [], message
    merged = (wt.path / "tests" / "test_extra.py").read_text()
    assert '"""Sum."""' in merged and "assert add(0, 0) == 0" in merged


# Changes by both to the same lines are taken as a conflict named by path and marked in
# the file with both sides.
def test_both_changed_the_same_lines_is_a_marked_conflict(lead):
    repo, wt, tmp = lead
    child, base = _delegate(repo, wt, tmp, "d7")
    (child.path / "tests" / "test_extra.py").write_text(LEAD_FILE.replace("== 4", "== 5"))
    tip, _ = _finish(child, base, "d7")
    (wt.path / "tests" / "test_extra.py").write_text(LEAD_FILE.replace("== 4", "== 6"))
    ok, conflicts, message = _integrate(wt, base, tip)
    # Taken, with the conflict named by its path and marked in the file for
    # the lead to resolve: both sides' lines are there.
    assert ok and conflicts == ["tests/test_extra.py"], message
    merged = (wt.path / "tests" / "test_extra.py").read_text()
    assert "<<<<<<<" in merged and "== 5" in merged and "== 6" in merged
