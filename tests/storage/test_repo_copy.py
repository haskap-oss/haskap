# tests/storage/test_repo_copy.py
# Purpose: Checks that a run works in a copy of the repository (harness.runtime.repo_copy)
#   that is verifiably the right tree: the original is never written, a reused copy is reset
#   and checked, one run holds a copy at a time, the result is presented in the copy, and
#   pruning never takes a copy or branch that may hold work.
# Used by: pytest (scripts/run_tests.py collects it).
# A fresh clone per run would cost a full checkout plus a virtualenv per builder, so copies
#   are kept and reset. That gives up a starting state that is correct by construction, so
#   the reset target is recorded and the result checked against it: a stale copy reviewed as
#   current would give a confident wrong answer.

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from harness.decide import retention
from harness.runtime import repo_copy

ROOT = Path(__file__).resolve().parents[2]


# Commits files (name to text) in a git repository at path, creating and configuring it when
#   needed.
# Returns: the new HEAD commit.
def _repo(path: Path, files: dict[str, str], message: str = "init") -> str:
    path.mkdir(parents=True, exist_ok=True)
    if not (path / ".git").exists():
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            subprocess.run(["git", "-C", str(path), "config", k, v], check=True)
    for name, body in files.items():
        (path / name).write_text(body)
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", message], check=True)
    return repo_copy.head_of(path)


# Per test: a git repository with one committed file, a.py.
@pytest.fixture
def origin(tmp_path):
    _repo(tmp_path / "origin", {"a.py": "x = 1\n"})
    return tmp_path / "origin"


# --------------------------------------------------------------------------
# The original is not touched
# --------------------------------------------------------------------------

# Checks that branching and committing in the copy add no branch or commit to the original.
def test_the_original_gets_no_branches_and_no_commits(origin, tmp_path):
    before_head = repo_copy.head_of(origin)
    before_branches = subprocess.run(
        ["git", "-C", str(origin), "branch", "--list"],
        capture_output=True, text=True, check=True).stdout

    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    subprocess.run(["git", "-C", str(copy.path), "checkout", "-qb", "work"],
                   check=True)
    (copy.path / "new.py").write_text("y = 2\n")
    subprocess.run(["git", "-C", str(copy.path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(copy.path), "commit", "-qm", "work"],
                   check=True)

    assert repo_copy.head_of(origin) == before_head
    after_branches = subprocess.run(
        ["git", "-C", str(origin), "branch", "--list"],
        capture_output=True, text=True, check=True).stdout
    assert after_branches == before_branches, "a branch appeared in the original"


# Checks that the copy is a directory under the copy root holding the original's files.
def test_the_copy_is_a_sibling_directory_you_can_open(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    assert copy.path.is_dir()
    assert (copy.path / "a.py").read_text() == "x = 1\n"
    assert copy.path.parent == (tmp_path / "copies")


# --------------------------------------------------------------------------
# Reuse, and the verification that makes it safe
# --------------------------------------------------------------------------

# Checks that a released copy is reused in the same directory and reset to the original's
#   new head.
def test_a_reused_copy_is_reset_to_the_origins_current_head(origin, tmp_path):
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                              run_id="run-1")
    repo_copy.release(first.path)

    moved_to = _repo(origin, {"b.py": "y = 2\n"}, "second")
    second = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                               run_id="run-2")

    assert second.reused is True
    assert second.path == first.path, "reuse made a new directory"
    assert second.base_sha == moved_to
    assert (second.path / "b.py").exists(), "the copy is stale"


# Checks that prepare raises CopyError ("not what it claims to be") when the copy's head
#   after the reset is not the requested commit.
def test_a_reset_that_does_not_land_where_asked_refuses_the_run(
        origin, tmp_path, monkeypatch):
    repo_copy.release(repo_copy.prepare(
        origin=origin, copy_root=tmp_path / "copies", run_id="run-1").path)

    # The origin reads correctly; the copy comes back at the wrong commit.
    monkeypatch.setattr(repo_copy, "copy_head", lambda _path: "0" * 40)
    with pytest.raises(repo_copy.CopyError, match="not what it claims to be"):
        repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                          run_id="run-2")


# Checks that fresh=True makes a new copy without the files a previous run left.
def test_fresh_copy_discards_what_reuse_would_have_kept(origin, tmp_path):
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                              run_id="run-1")
    (first.path / "leftover.txt").write_text("from a previous run")
    repo_copy.release(first.path)

    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                              run_id="run-2", fresh=True)
    assert again.reused is False
    assert not (again.path / "leftover.txt").exists()


# Checks that a repository without commits gets the same empty base commit in its copy every
#   time, while the original stays without commits.
def test_a_repository_with_no_commits_gets_an_empty_base_in_the_copy_only(tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    subprocess.run(["git", "init", "-q", str(fresh)], check=True)
    first = repo_copy.prepare(origin=fresh, copy_root=tmp_path / "copies", run_id="run-1")
    assert first.empty_base and repo_copy.copy_head(first.path) == first.base_sha
    tree = subprocess.run(["git", "-C", str(first.path), "rev-parse", f"{first.base_sha}^{{tree}}"],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert tree == repo_copy.EMPTY_TREE, "the base has no files"
    repo_copy.release(first.path)
    again = repo_copy.prepare(origin=fresh, copy_root=tmp_path / "copies", run_id="run-2")
    assert again.base_sha == first.base_sha
    assert subprocess.run(["git", "-C", str(fresh), "rev-parse", "--verify", "HEAD"],
                          capture_output=True, check=False).returncode != 0, "the origin still has no commits"


# Checks that a plain directory is refused with CopyError ("not a git repository").
def test_something_that_is_not_a_repository_is_still_refused(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(repo_copy.CopyError, match="not a git repository"):
        repo_copy.prepare(origin=plain, copy_root=tmp_path / "copies", run_id="run-1")


# --------------------------------------------------------------------------
# Worktrees live inside the copy without appearing in its diffs
# --------------------------------------------------------------------------

# Checks that the worktree root is a directory directly inside the copy.
def test_the_worktree_root_is_inside_the_copy(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    assert copy.worktree_root.parent == copy.path
    assert copy.worktree_root.is_dir()


# Checks that the worktree directory and the lock file do not appear in git status and that
#   no .gitignore is added (they are excluded through .git/info/exclude).
def test_the_harnesss_own_directories_never_enter_a_diff(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    (copy.worktree_root / "some-builder").mkdir()
    (copy.worktree_root / "some-builder" / "big.bin").write_text("x" * 1000)

    status = subprocess.run(["git", "-C", str(copy.path), "status", "--porcelain"],
                            capture_output=True, text=True, check=True).stdout
    assert repo_copy.WORKTREE_DIR not in status, status
    assert repo_copy.LOCK_NAME not in status, status
    assert not (copy.path / ".gitignore").exists(), (
        "a tracked .gitignore would appear in every candidate diff")


# --------------------------------------------------------------------------
# One run at a time, and pruning that cannot take a live copy
# --------------------------------------------------------------------------

# Checks that a second run never shares a copy held by another run: it works in a copy of its
#   own beside it, and the held copy itself, named, is refused (CopyError "run run-1 is working
#   in").
def test_a_second_run_never_shares_a_copy(origin, tmp_path):
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                              run_id="run-1")
    second = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                               run_id="run-2")
    assert second.path != first.path and second.path.parent == first.path.parent
    with pytest.raises(repo_copy.CopyError, match="run run-1 is working in"):
        repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-3",
                          place=first.path)


# Checks that a copy whose holder process died without releasing it is not in use and can be
#   taken by the next run.
def test_a_copy_whose_holder_is_gone_can_be_taken(origin, tmp_path):
    import subprocess
    import sys

    code = (f"import sys; from pathlib import Path; sys.path.insert(0, {str(ROOT)!r}); "
            "from harness.runtime import repo_copy; "
            f"c = repo_copy.prepare(origin=Path({str(origin)!r}), "
            f"copy_root=Path({str(tmp_path / 'copies')!r}), run_id='run-1'); "
            "print(c.path)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    copy_path = Path(out.stdout.strip().splitlines()[-1])
    assert (copy_path / repo_copy.LOCK_NAME).exists(), "the dead holder left its lock file"
    assert repo_copy.is_in_use(copy_path) is False

    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                              run_id="run-2")
    assert again.path == copy_path


# Checks that a held copy is in use through its kernel lock whatever pid the lock file
#   records (inside the sandbox every run is pid 2), and not after release.
def test_a_run_holding_a_copy_is_in_use_whatever_pid_its_lock_records(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1")
    lock = json.loads((copy.path / repo_copy.LOCK_NAME).read_text())
    assert lock["flock"] is True
    lock["pid"] = 2 ** 22
    (copy.path / repo_copy.LOCK_NAME).write_text(json.dumps(lock))
    assert repo_copy.is_in_use(copy.path) is True
    repo_copy.release(copy.path)
    assert repo_copy.is_in_use(copy.path) is False


# Checks that is_in_use is False only for no lock or a dead local holder, True for a live
#   local holder, and None (unknown) for another host or a malformed pid.
@pytest.mark.parametrize("lock,expected", [
    (None, False),                                        # no lock at all
    ({"run_id": "r", "pid": os.getpid(), "host": os.uname().nodename}, True),
    ({"run_id": "r", "pid": 2 ** 22, "host": os.uname().nodename}, False),
    ({"run_id": "r", "pid": 1, "host": "some-other-machine"}, None),
    ({"run_id": "r", "pid": "not-a-pid", "host": os.uname().nodename}, None),
])
def test_liveness_is_three_valued(tmp_path, lock, expected):
    d = tmp_path / "c"
    d.mkdir()
    if lock is not None:
        (d / repo_copy.LOCK_NAME).write_text(json.dumps(lock))
    assert repo_copy.is_in_use(d) is expected


# Checks that the lock and worktree folder an unsupported development version left in a copy
#   under the earlier name are not read (a lock naming this live process does not hold the
#   copy, and the next run takes it) and are not deleted by the copy's clean.
def test_a_leftover_lock_and_worktrees_under_the_earlier_name_are_not_read_nor_deleted(
        origin, tmp_path):
    from harness.runtime import legacy_names

    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1")
    repo_copy.release(copy.path)
    old_lock = copy.path / legacy_names.LEGACY_COPY_LOCK
    old_lock.write_text(json.dumps({"run_id": "old", "pid": os.getpid(),
                                    "host": os.uname().nodename}))
    old_tree = copy.path / legacy_names.LEGACY_WORKTREE_DIR / "builder-a" / "work.txt"
    old_tree.parent.mkdir(parents=True)
    old_tree.write_text("kept\n")
    (copy.path / repo_copy.LOCK_NAME).unlink(missing_ok=True)
    assert repo_copy.is_in_use(copy.path) is False
    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-2")
    assert again.path == copy.path
    assert json.loads(old_lock.read_text())["run_id"] == "old"
    assert old_tree.read_text() == "kept\n"


# Checks that the copy plan proposes only an idle copy and protects live, other-host and
#   unreadable ones.
def test_pruning_never_proposes_a_copy_it_cannot_prove_is_idle(tmp_path):
    root = tmp_path / "copies"
    root.mkdir()
    for name, lock in (
        ("idle", None),
        ("live", {"run_id": "r1", "pid": os.getpid(), "host": os.uname().nodename}),
        ("elsewhere", {"run_id": "r2", "pid": 1, "host": "other-machine"}),
        ("unreadable", "{{{ not json"),
    ):
        d = root / name
        d.mkdir()
        if lock is not None:
            (d / repo_copy.LOCK_NAME).write_text(
                lock if isinstance(lock, str) else json.dumps(lock))

    plan = retention.copy_plan(copy_root=root)
    assert [c.run_id for c in plan.candidates] == ["idle"], plan.candidates
    protected = {name for name, _ in plan.protected}
    assert protected == {"live", "elsewhere", "unreadable"}, protected


# Checks that key_for is stable, distinct for same-named repositories in different places,
#   and starts with the repository's name.
def test_a_key_is_stable_and_distinguishes_same_named_repositories(tmp_path):
    a, b = tmp_path / "one" / "api", tmp_path / "two" / "api"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    assert repo_copy.key_for(a) == repo_copy.key_for(a), "the key is not stable"
    assert repo_copy.key_for(a) != repo_copy.key_for(b)
    assert repo_copy.key_for(a).startswith("api-")


# --------------------------------------------------------------------------
# Finding the work afterwards
# --------------------------------------------------------------------------

# Checks that present_result checks out the accepted branch in the copy, so the work shows
#   when the copy is opened, without changing the original.
def test_the_accepted_branch_is_checked_out_in_the_copy(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    subprocess.run(["git", "-C", str(copy.path), "checkout", "-qb", "cand"],
                   check=True)
    (copy.path / "fix.py").write_text("y = 2\n")
    subprocess.run(["git", "-C", str(copy.path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(copy.path), "commit", "-qm", "fix"], check=True)
    subprocess.run(["git", "-C", str(copy.path), "checkout", "--quiet", "--detach",
                    copy.base_sha], check=True)
    assert not (copy.path / "fix.py").exists()

    done, detail = repo_copy.present_result(copy.path, "cand")
    assert done, detail
    assert (copy.path / "fix.py").exists(), "opening the copy still shows nothing"

    # Not a merge: the original is untouched and `main` in the copy has not moved.
    assert repo_copy.head_of(origin) == copy.base_sha


# Checks that presenting a branch that does not exist returns failure with a detail rather
#   than raising.
def test_checking_out_a_branch_that_is_not_there_is_reported_not_raised(
        origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    done, detail = repo_copy.present_result(copy.path, "no/such/branch")
    assert done is False
    assert detail


# --------------------------------------------------------------------------
# Checking out happens after the worktrees are gone
# --------------------------------------------------------------------------

# Checks that git refuses to check out a branch a worktree holds, and that it succeeds after
#   the run's worktrees are removed (why the result is presented after worktree cleanup).
def test_a_branch_held_by_a_worktree_cannot_be_checked_out(origin, tmp_path):
    from harness.runtime import git_ops

    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    branch = "harness/run-1-r1/abcdef0123"
    wt = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                                 branch=branch)
    (Path(wt.path) / "fix.py").write_text("y = 2\n")
    subprocess.run(["git", "-C", str(wt.path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(wt.path), "commit", "-qm", "fix"], check=True)

    held, why = repo_copy.present_result(copy.path, branch)
    assert held is False, "git allowed a branch held by a worktree"
    assert "worktree" in why

    git_ops.remove_run_worktrees(repo=copy.path, root=copy.worktree_root,
                                 run_id="run-1")
    freed, _ = repo_copy.present_result(copy.path, branch)
    assert freed is True
    assert (copy.path / "fix.py").exists()


# --------------------------------------------------------------------------
# Branches: pruned when redundant, protected when not
# --------------------------------------------------------------------------

# Creates branch name at the copy's base; with unique, commits a new file on it and detaches
#   back at the base.
def _branch(copy, name, *, unique):
    subprocess.run(["git", "-C", str(copy.path), "branch", name, copy.base_sha],
                   check=True)
    if unique:
        subprocess.run(["git", "-C", str(copy.path), "checkout", "-q", name],
                       check=True)
        (copy.path / f"{name.replace('/', '_')}.py").write_text("y = 2\n")
        subprocess.run(["git", "-C", str(copy.path), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(copy.path), "commit", "-qm", "w"],
                       check=True)
        subprocess.run(["git", "-C", str(copy.path), "checkout", "-q",
                        "--detach", copy.base_sha], check=True)


# Checks that reusing a copy drops candidate branches the original already contains and
#   keeps one carrying work it does not have.
def test_reuse_drops_redundant_branches_and_keeps_the_rest(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    _branch(copy, "harness/run-1-r1/aaaaaaaaaa", unique=True)
    _branch(copy, "harness/run-1-r1/bbbbbbbbbb", unique=False)
    repo_copy.release(copy.path)

    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                              run_id="run-2")
    left = repo_copy.candidate_branches(again.path)
    assert left == ["harness/run-1-r1/aaaaaaaaaa"], left


# Checks that a branch checked out in the copy is unmerged against the original's head but
#   looks merged against the copy's own head.
def test_unmerged_is_measured_against_the_origin_not_the_copy(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    _branch(copy, "harness/run-1-r1/cccccccccc", unique=True)
    repo_copy.present_result(copy.path, "harness/run-1-r1/cccccccccc")

    assert repo_copy.origin_of(copy.path) == origin
    against_origin = repo_copy.unmerged_branches(
        copy.path, repo_copy.head_of(origin))
    assert "harness/run-1-r1/cccccccccc" in against_origin

    against_itself = repo_copy.unmerged_branches(
        copy.path, repo_copy.head_of(copy.path))
    assert "harness/run-1-r1/cccccccccc" not in against_itself, (
        "the fixture does not demonstrate the difference")


# Checks that the copy plan protects a copy whose branch holds work the original does not
#   have.
def test_a_copy_holding_unmerged_work_is_protected(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    _branch(copy, "harness/run-1-r1/dddddddddd", unique=True)
    repo_copy.release(copy.path)

    plan = retention.copy_plan(copy_root=tmp_path / "copies")
    assert plan.candidates == []
    assert any("origin does not have" in why for _, why in plan.protected)


# Checks that naming a copy in release makes it a candidate whose reason names the branch it
#   destroys.
def test_naming_a_copy_releases_it_and_names_what_it_destroys(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    _branch(copy, "harness/run-1-r1/eeeeeeeeee", unique=True)
    repo_copy.release(copy.path)

    plan = retention.copy_plan(copy_root=tmp_path / "copies",
                               release=[copy.path.name])
    assert [c.run_id for c in plan.candidates] == [copy.path.name]
    assert "harness/run-1-r1/eeeeeeeeee" in plan.candidates[0].reason


# Checks that a copy held by a run stays protected even when named in release.
def test_a_live_copy_cannot_be_released(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    plan = retention.copy_plan(copy_root=tmp_path / "copies",
                               release=[copy.path.name])
    assert plan.candidates == []
    assert any("held by run run-1" in why for _, why in plan.protected)


# Checks that a copy left on its accepted branch is still protected, because copy_plan
#   measures against the original.
def test_a_copy_checked_out_on_its_own_result_is_still_protected(origin, tmp_path):
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies",
                             run_id="run-1")
    _branch(copy, "harness/run-1-r1/ffffffffff", unique=True)
    repo_copy.present_result(copy.path, "harness/run-1-r1/ffffffffff")
    repo_copy.release(copy.path)

    plan = retention.copy_plan(copy_root=tmp_path / "copies")
    assert plan.candidates == [], (
        "the copy holding the accepted work was offered for deletion")
    assert any("ffffffffff" in why or "origin does not have" in why
               for _, why in plan.protected)


# Checks that worktree_roots includes worktree directories inside copies and the configured
#   root, and that the worktree plan finds orphans in both.
def test_worktrees_inside_copies_are_scanned(tmp_path):
    configured = tmp_path / "old-worktrees"
    configured.mkdir()
    (configured / "harness_run-legacy-r1_00000000aa").mkdir()

    copies = tmp_path / "copies"
    inside = copies / "proj-abc123" / repo_copy.WORKTREE_DIR
    inside.mkdir(parents=True)
    (inside / "harness_run-current-r1_00000000bb").mkdir()

    roots = retention.worktree_roots(configured=configured, copy_root=copies)
    assert inside in roots, roots
    assert configured in roots, "worktrees from before copies existed are real too"

    plan = retention.worktree_plan(worktree_root=roots)
    found = {c.run_id for c in plan.candidates}
    assert "harness_run-current-r1_00000000bb" in found, found
    assert "harness_run-legacy-r1_00000000aa" in found


# --------------------------------------------------------------------------
# The target's own environment
# --------------------------------------------------------------------------


# Checks that subprocess_env puts the target's own .venv/bin first on PATH, and that a
#   target without one still resolves.
def test_the_target_environment_wins_over_the_harnesss(tmp_path):
    from harness.runtime.run_env import subprocess_env

    target = tmp_path / "proj"
    (target / ".venv" / "bin").mkdir(parents=True)
    first = subprocess_env(cwd=target)["PATH"].split(":")[0]
    assert first == str(target / ".venv" / "bin"), first

    # And a tree without one still resolves, which is what makes a fresh copy
    # or a non-Python target work at all.
    bare = tmp_path / "bare"
    bare.mkdir()
    assert subprocess_env(cwd=bare)["PATH"].split(":")[0] != str(bare / ".venv" / "bin")




# Checks that on Windows a lock's pid is asked about through the Windows process check and
#   never through os.kill(pid, 0), which there sends CTRL_C_EVENT to the console's processes
#   (the lock is the copy's, which confined work in it can write).
def test_on_windows_liveness_never_signals_the_locks_pid(tmp_path, monkeypatch):
    import sys

    from harness.runtime import windows_sandbox

    signalled = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "kill", lambda *a: signalled.append(a))
    monkeypatch.setattr(windows_sandbox, "process_alive", lambda pid: pid == 4242)
    d = tmp_path / "c"
    d.mkdir()
    for pid, expected in ((4242, True), (77, False)):
        (d / repo_copy.LOCK_NAME).write_text(json.dumps(
            {"run_id": "r", "pid": pid, "host": repo_copy.socket.gethostname()}))
        assert repo_copy.is_in_use(d) is expected
    assert signalled == []


# Checks that on Windows, where an open file cannot be deleted, release lets the lock go and
#   closes it before it deletes the lock file, and raises nothing.
def test_on_windows_release_closes_the_lock_before_deleting_it(tmp_path, monkeypatch):
    import fcntl
    import sys

    from harness.runtime import file_lock

    d = tmp_path / "c"
    d.mkdir()
    repo_copy._write_lock(d, "run-1")
    fd = repo_copy._HELD[str(d)]
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        try:
            os.fstat(fd)
        except OSError:
            return real_unlink(self, missing_ok=missing_ok)
        raise PermissionError(32, "The process cannot access the file", str(self))

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(file_lock, "flock", lambda f, mode: fcntl.flock(f, fcntl.LOCK_UN))
    repo_copy.release(d)
    assert str(d) not in repo_copy._HELD
    assert not (d / repo_copy.LOCK_NAME).exists()


# Checks that where open cannot refuse a link (Windows: no O_NOFOLLOW), a link at the lock's
#   place (one the repository checked out) is still refused and what it leads to is untouched.
def test_a_link_at_the_locks_place_is_refused_without_o_nofollow(tmp_path, monkeypatch):
    from harness.runtime import file_lock

    monkeypatch.setattr(file_lock, "NOFOLLOW", 0)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me\n")
    d = tmp_path / "c"
    d.mkdir()
    (d / repo_copy.LOCK_NAME).symlink_to(victim)
    with pytest.raises(repo_copy.CopyError, match="not a regular file"):
        repo_copy._write_lock(d, "run-1")
    assert victim.read_text() == "keep me\n"
    assert str(d) not in repo_copy._HELD
