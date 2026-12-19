# tests/security/test_git_submodule_diff.py
# Purpose: Checks that reading a committed change in a repository an agent can write runs
#   no command a submodule in it names: the repository's diff.submodule=diff would start
#   `git diff` in the submodule without the harness's diff flags, where the submodule's own
#   diff driver command would run (harness.runtime.host_git, git_ops.diff_between).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from harness.runtime import git_ops

_ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


# Runs git in repo with a fixed identity and no global config; returns stripped stdout.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env={**os.environ, **_ID}).stdout.strip()


# A copy whose config asks for submodule diffs, with a submodule whose own config names a
# diff driver command (writing a marker) for every file; the change between two commits
# moves the submodule. Reading that change runs no command and still shows the move.
def test_a_submodules_diff_driver_does_not_run(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    _git(copy, "init", "-q")
    (copy / "f.txt").write_text("x\n", encoding="utf-8")
    _git(copy, "add", "f.txt")
    _git(copy, "commit", "-qm", "base")
    sub = copy / "sub"
    sub.mkdir()
    _git(sub, "init", "-q")
    (sub / ".gitattributes").write_text("* diff=trap\n", encoding="utf-8")
    (sub / "g.txt").write_text("one\n", encoding="utf-8")
    _git(sub, "add", "-A")
    _git(sub, "commit", "-qm", "s1")
    first = _git(sub, "rev-parse", "HEAD")
    (sub / "g.txt").write_text("two\n", encoding="utf-8")
    _git(sub, "commit", "-qam", "s2")
    second = _git(sub, "rev-parse", "HEAD")
    marker = tmp_path / "DRIVER_RAN"
    _git(sub, "config", "diff.trap.command", f"sh -c 'echo ran > {marker}'")
    _git(copy, "update-index", "--add", "--cacheinfo", f"160000,{first},sub")
    _git(copy, "commit", "-qm", "add sub")
    base = _git(copy, "rev-parse", "HEAD")
    _git(copy, "update-index", "--cacheinfo", f"160000,{second},sub")
    _git(copy, "commit", "-qm", "move sub")
    head = _git(copy, "rev-parse", "HEAD")
    _git(copy, "config", "diff.submodule", "diff")

    diff = git_ops.diff_between(copy, base, head)

    assert not marker.exists(), "the submodule's diff driver ran with the harness's authority"
    assert diff.files == ("sub",) and f"+Subproject commit {second}" in diff.patch
