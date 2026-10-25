# tests/storage/test_worktree_hardening.py
# Purpose: Checks worktree isolation under concurrency (harness.runtime.git_ops): concurrent
#   builders get separate worktrees and branches, never nested or over the repository, and
#   leftovers are removable and recreated clean.
# Used by: pytest (scripts/run_tests.py collects it).
# The SDK provides no worktree isolation, so Haskap's own code does it. Builders overwriting
#   each other's files would be silent corruption, so it is tested directly.

from __future__ import annotations

import concurrent.futures
import subprocess

import pytest

from harness.runtime.git_ops import (
    GitError,
    create_worktree,
    opaque_branch_name,
    remove_worktree,
)
from tests.support.probes import capture_diff


# Runs git -C cwd with args.
# Errors: Raises subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Per test: a committed repository with src/shared.py.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "shared.py").write_text("VALUE = 0\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "init")
    return r


# Checks that three builders writing the same file concurrently in their own worktrees each
#   keep their own content, and that each diff holds only its own change.
def test_three_concurrent_builders_do_not_clobber_each_other(repo, tmp_path):
    root = tmp_path / "wt"
    builders = ["builder-a", "builder-b", "builder-c"]

    # Creates the builder's worktree on its opaque branch and writes its own content to the
    #   shared file.
    # Returns: (builder id, worktree).
    def build(builder_id: str):
        branch = opaque_branch_name("run-concurrent", builder_id)
        wt = create_worktree(repo=repo, root=root, branch=branch)
        # Every builder writes the same path with different content.
        (wt.path / "src" / "shared.py").write_text(f"VALUE = '{builder_id}'\n")
        return builder_id, wt

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(build, builders))

    # Each tree still holds its own writer's content.
    for builder_id, wt in results:
        body = (wt.path / "src" / "shared.py").read_text()
        assert body == f"VALUE = '{builder_id}'\n", (
            f"{builder_id}'s worktree was clobbered: {body!r}"
        )

    # And each diff mentions only its own change.
    for builder_id, wt in results:
        patch = capture_diff(worktree=wt).patch
        for other in builders:
            if other != builder_id:
                assert other not in patch

    for _, wt in results:
        remove_worktree(repo=repo, path=wt.path)


# Checks that worktree paths are distinct, never the repository itself, and never nested in
#   one another.
def test_worktrees_are_never_created_under_a_shared_path(repo, tmp_path):
    root = tmp_path / "wt"
    paths = []
    for builder_id in ("builder-a", "builder-b", "builder-c"):
        wt = create_worktree(
            repo=repo, root=root, branch=opaque_branch_name("run-1", builder_id)
        )
        paths.append(wt.path.resolve())

    assert len(set(paths)) == len(paths), "two builders share a worktree path"

    for a in paths:
        assert a != repo.resolve(), "a worktree was created over the repo itself"
        for b in paths:
            if a is b:
                continue
            assert b not in a.parents, f"{a} is nested inside {b}"

    for p in paths:
        remove_worktree(repo=repo, path=p)


# Checks that builders get distinct branch names and that git lists every worktree created
#   on them.
def test_concurrent_builders_get_distinct_branches(repo, tmp_path):
    root = tmp_path / "wt"
    branches = {
        opaque_branch_name("run-1", b) for b in ("builder-a", "builder-b", "builder-c")
    }
    assert len(branches) == 3

    made = [create_worktree(repo=repo, root=root, branch=b) for b in sorted(branches)]
    listed = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout
    for wt in made:
        assert str(wt.path) in listed
    for wt in made:
        remove_worktree(repo=repo, path=wt.path)


# Checks that removing one leftover worktree leaves the other's content and git's list
#   without it.
def test_cleanup_after_a_crash_mid_run(repo, tmp_path):
    root = tmp_path / "wt"
    a = create_worktree(repo=repo, root=root, branch=opaque_branch_name("r", "a"))
    b = create_worktree(repo=repo, root=root, branch=opaque_branch_name("r", "b"))
    (a.path / "src" / "shared.py").write_text("VALUE = 'a'\n")
    (b.path / "src" / "shared.py").write_text("VALUE = 'b'\n")

    remove_worktree(repo=repo, path=a.path)

    assert not a.path.exists()
    assert (b.path / "src" / "shared.py").read_text() == "VALUE = 'b'\n"
    listed = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert str(a.path) not in listed
    remove_worktree(repo=repo, path=b.path)


# Checks that creating a worktree again at an existing path removes the stale files of the
#   earlier one.
def test_recreating_an_existing_worktree_path_is_clean(repo, tmp_path):
    root = tmp_path / "wt"
    branch = opaque_branch_name("run-resume", "builder-a")
    first = create_worktree(repo=repo, root=root, branch=branch)
    (first.path / "stale.txt").write_text("from the crashed run\n")

    second = create_worktree(repo=repo, root=root, branch=branch)
    assert not (second.path / "stale.txt").exists(), "stale state survived"
    remove_worktree(repo=repo, path=second.path)


# Checks that creating a worktree from a ref that does not exist raises GitError.
def test_worktree_creation_on_a_missing_ref_fails_loudly(repo, tmp_path):
    with pytest.raises(GitError):
        create_worktree(
            repo=repo, root=tmp_path / "wt", branch="harness/x/y",
            base_ref="no-such-ref",
        )
