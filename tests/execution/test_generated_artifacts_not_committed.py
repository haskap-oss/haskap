# tests/execution/test_generated_artifacts_not_committed.py
# Purpose: Checks that git_ops.commit_all leaves caches and build output out of a candidate's
#   commit wherever they sit, while files the project already tracks stay in.
# Used by: pytest (scripts/run_tests.py collects it).
# Covers top-level names such as `node_modules/`, `<name>.egg-info/` and `x.pyc`, and files
# the builder staged or committed with its own git.

from __future__ import annotations

import subprocess

import pytest

from harness.runtime import confine, git_ops

pytestmark = pytest.mark.skipif(confine.abi() < 1, reason="no Landlock here")


# Runs git in `cwd` with a fixed test identity.
# Returns: git's stdout.
# Errors: CalledProcessError when git fails.
def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c",
                           "user.email=t@localhost", *a], check=True, capture_output=True,
                          text=True).stdout


# Returns: the set of file paths in the tree of `ref`.
def _tree(repo, ref="HEAD") -> set[str]:
    return set(_git(repo, "ls-tree", "-r", "--name-only", ref).split())


# Generated files are left out of the candidate commit and stay on disk, tracked .pyc and
# node_modules files stay in; also when the builder committed everything itself first.
@pytest.mark.parametrize("builder_commits_itself", [False, True])
def test_generated_files_stay_out_and_tracked_ones_stay_in(tmp_path, builder_commits_itself):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    # The project tracks a compiled file and a vendored package on purpose.
    (repo / "legacy").mkdir()
    (repo / "legacy" / "compiled.pyc").write_bytes(b"\x00tracked")
    (repo / "node_modules" / "pinned").mkdir(parents=True)
    (repo / "node_modules" / "pinned" / "index.js").write_text("module.exports = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=tmp_path / "wt", branch="harness/x-r1/abc")
    w = wt.path
    (w / "app.py").write_text("print('the work')\n")
    (w / "node_modules" / "left").mkdir(parents=True)
    (w / "node_modules" / "left" / "index.js").write_text("x\n")
    (w / "app.egg-info").mkdir()
    (w / "app.egg-info" / "PKG-INFO").write_text("Name: app\n")
    (w / ".ruff_cache").mkdir()
    (w / ".ruff_cache" / "data").write_text("x\n")
    (w / "top.pyc").write_bytes(b"\x00")
    (w / "pkg" / "__pycache__").mkdir(parents=True)
    (w / "pkg" / "__pycache__" / "m.cpython-312.pyc").write_bytes(b"\x00")
    if builder_commits_itself:
        _git(w, "add", "-A")
        _git(w, "commit", "-qm", "the builder's own commit")

    sha = git_ops.commit_all(worktree=wt, message="candidate")

    files = _tree(w, sha)
    assert "app.py" in files
    assert {"legacy/compiled.pyc", "node_modules/pinned/index.js"} <= files
    assert not {"node_modules/left/index.js", "app.egg-info/PKG-INFO", ".ruff_cache/data",
                "top.pyc", "pkg/__pycache__/m.cpython-312.pyc"} & files, files
    # Left on disk: only the commit leaves them out.
    assert (w / "node_modules" / "left" / "index.js").exists() and (w / "top.pyc").exists()


# Paths on both sides of each exclude: debris at the top and nested, and source files with
# look-alike names.
_PATHS = ("node_modules/a/b.js", "web/node_modules/x/i.js", "src/x.egg-info/PKG-INFO",
          "top.pyc", "a/b.pyo", "c.pyd", "a/__pycache__/m.pyc", ".pytest_cache/v/x",
          "a/.ruff_cache/d", "a/.mypy_cache/d", ".coverage", ".DS_Store", "a/.DS_Store",
          "src/app.py", "docs/node_modules.md", "node_modules.js", "sub/.coverage",
          "egg-info.txt", "pycache.py", "a/pyc/x.txt")


# git_ops.is_generated matches node_modules, egg-info, .pyc and __pycache__ paths and not
# source files or look-alike names, and on every path in _PATHS it agrees with the
# excludes commit_all gives git: a path is generated exactly when `git add -A` with
# git_ops._ARTIFACT_EXCLUDES leaves it unstaged.
def test_the_predicate_matches_the_excludes(tmp_path):
    assert git_ops.is_generated("node_modules/a/b.js")
    assert git_ops.is_generated("src/x.egg-info/PKG-INFO")
    assert git_ops.is_generated("top.pyc") and git_ops.is_generated("a/__pycache__/m.pyc")
    assert not git_ops.is_generated("src/app.py")
    assert not git_ops.is_generated("docs/node_modules.md")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for rel in _PATHS:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n")
    _git(repo, "add", "-A", "--", ".", *git_ops._ARTIFACT_EXCLUDES)
    staged = set(_git(repo, "diff", "--cached", "--name-only").split())
    disagree = {rel: git_ops.is_generated(rel) for rel in _PATHS
                if git_ops.is_generated(rel) == (rel in staged)}
    assert disagree == {}, f"is_generated and the excludes disagree on {disagree}"
    assert "src/app.py" in staged and "top.pyc" not in staged
