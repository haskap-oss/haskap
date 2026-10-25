# tests/storage/test_workcopy_state.py
# Purpose: Checks that a run's working state survives its working copy
#   (harness.runtime.workcopy_state): a committed candidate is frozen and kept beside the
#   record, and a moved, deleted or replaced copy is located, restored or refused.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_newer_base.py and
#   tests/execution/test_newer_base_requirements.py import from it.
# The tests use real repositories and the real git paths a run takes: a candidate committed
#   in a worktree (an edit, a new file, a deletion, a backup set aside). The whole journey
#   with a real paused run is in tests/storage/test_moved_working_copy_run.py.

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from harness.runtime import git_ops, repo_copy, workcopy_state


# Returns: the stripped stdout of git -C cwd with args.
# Errors: Raises subprocess.CalledProcessError when git fails.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# Returns: every file under path outside .git, by relative path, with its bytes.
def _tree(path: Path) -> dict[str, bytes]:
    out = {}
    for p in sorted(path.rglob("*")):
        if p.is_file() and ".git" not in p.relative_to(path).parts:
            out[str(p.relative_to(path))] = p.read_bytes()
    return out


# Per test: an origin repository, a prepared copy of it with one candidate committed as a
#   run commits it (an edit, a new file, a deletion and a set-aside backup), frozen and
#   saved in the run's directory, with the worktree removed and the copy released.
@pytest.fixture
def paused(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git(origin, "config", k, v)
    (origin / "pages.py").write_text("def pages(n, per):\n    return n // per\n")
    (origin / "legacy.py").write_text("LEGACY = True\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "seed")
    copy = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-p")
    run_dir = tmp_path / "runs" / "run-p"
    run_dir.mkdir(parents=True)
    workcopy_state.record_copy(run_dir, path=copy.path, origin=origin, base_sha=copy.base_sha,
                               empty_base=False)
    branch = "harness/run-p-r1/0123456789"
    wt = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root, branch=branch)
    (wt.path / "pages.py.orig").write_bytes((wt.path / "pages.py").read_bytes())
    (wt.path / "pages.py").write_text("def pages(n, per):\n    return -(-n // per)\n")
    (wt.path / "NOTES.md").write_text("Pages round up.\n")
    (wt.path / "legacy.py").unlink()
    aside_dir = copy.worktree_root / f"{wt.path.name}.set-aside"
    sha, aside, _flag = git_ops.commit_candidate(worktree=wt, message="checkpoint",
                                                 set_aside=aside_dir)
    frozen = git_ops.freeze(repo=copy.path, branch=branch, expect=sha,
                            dest=copy.worktree_root / f"{wt.path.name}.frozen")
    rec = workcopy_state.save_candidate(
        run_dir, frozen=frozen, sha=sha, run_base=copy.base_sha, branch=branch,
        copy_path=copy.path, candidate_id="cand-a", builder_id="b1", round_no=1,
        snapshot="checkpoint", aside_dir=aside_dir, aside=tuple(aside))
    git_ops.remove_worktree(repo=copy.path, path=wt.path)
    repo_copy.release(copy.path)
    return {"origin": origin, "copy": copy.path, "run_dir": run_dir, "branch": branch,
            "sha": sha, "rec": rec, "aside": aside, "tmp": tmp_path}


# Checks that the kept record names the commit with bundle and set-aside digests, the commit
#   holds the edit, new file and deletion, and the copy is present.
def test_the_kept_state_is_the_whole_change_with_digests(paused):
    rec = paused["rec"]
    assert rec["commit"] == paused["sha"] and rec["bundle_sha256"] and rec["set_aside_sha256"]
    assert [p for p, _ in paused["aside"]] == ["pages.py.orig"]
    # The commit holds the edit, the new file and the deletion.
    show = _git(paused["copy"], "show", "--name-status", "--format=", paused["sha"])
    assert sorted(show.splitlines()) == ["A\tNOTES.md", "D\tlegacy.py", "M\tpages.py"]
    st = workcopy_state.status(paused["run_dir"])
    assert st["state"] == "present" and st["path"] == str(paused["copy"])


# Checks that a deleted copy is missing and restorable, is restored into a new folder beside
#   an existing one it does not touch, with the branch, files and set-aside backup exact,
#   and that a resume prepares it in place (fresh=True raises CopyError).
def test_a_deleted_copy_is_missing_and_restores_exactly_into_a_new_folder(paused):
    import shutil

    shutil.rmtree(paused["copy"])
    st = workcopy_state.status(paused["run_dir"])
    assert st["state"] == "missing" and st["can_restore"], st
    # Something already where a restore would go is not touched.
    root = paused["copy"].parent
    name = f"{repo_copy.key_for(paused['origin'])}-restored-run-p"
    (root / name).mkdir(parents=True)
    (root / name / "keep.txt").write_text("not the run's")
    rec = workcopy_state.restore(paused["run_dir"], copy_root=root)
    new = Path(rec["path"])
    assert new != root / name and new.parent == root
    assert (root / name / "keep.txt").read_text() == "not the run's"
    assert _git(new, "rev-parse", f"refs/heads/{paused['branch']}") == paused["sha"]
    files = _git(new, "ls-tree", "-r", "--name-only", paused["branch"]).splitlines()
    assert "legacy.py" not in files and "NOTES.md" in files
    assert _git(new, "show", f"{paused['branch']}:pages.py").endswith("return -(-n // per)")
    assert rec["restored"][0]["set_aside"] == ["pages.py.orig"]
    [restored_aside] = list(new.glob(".haskap-worktrees/*.set-aside/pages.py.orig"))
    assert restored_aside.read_text() == "def pages(n, per):\n    return n // per\n"
    st = workcopy_state.status(paused["run_dir"])
    assert st["state"] == "present" and st["path"] == str(new)
    # A resume prepares it in place (never fresh), and it still holds the work.
    again = repo_copy.prepare(origin=paused["origin"], copy_root=root, run_id="run-q",
                              path=new)
    repo_copy.release(again.path)
    assert _git(new, "rev-parse", f"refs/heads/{paused['branch']}") == paused["sha"]
    with pytest.raises(repo_copy.CopyError):
        repo_copy.prepare(origin=paused["origin"], copy_root=root, run_id="run-q", path=new,
                          fresh=True)


# Checks that a bundle whose digest no longer matches makes the copy not restorable and
#   restore raises StateError without creating anything.
def test_a_tampered_snapshot_is_not_restored(paused):
    import shutil

    shutil.rmtree(paused["copy"])
    bundle = paused["run_dir"] / workcopy_state.DIR / paused["rec"]["bundle"]
    bundle.write_bytes(bundle.read_bytes() + b"x")
    st = workcopy_state.status(paused["run_dir"])
    assert st["state"] == "missing" and not st["can_restore"] and "digest" in st["restore_reason"]
    before = set(paused["copy"].parent.iterdir())
    with pytest.raises(workcopy_state.StateError):
        workcopy_state.restore(paused["run_dir"], copy_root=paused["copy"].parent)
    assert set(paused["copy"].parent.iterdir()) == before


# Checks that locate refuses the origin, another clone, an empty folder, a symbolic link, a
#   missing path and a relative path without changing them or recording a relocation, and
#   accepts the moved copy.
def test_a_moved_copy_is_located_and_a_wrong_folder_refused(paused):
    tmp = paused["tmp"]
    moved = tmp / "elsewhere" / "my-copy"
    moved.parent.mkdir()
    paused["copy"].rename(moved)
    assert workcopy_state.status(paused["run_dir"])["state"] == "missing"
    # Wrong folders: the origin, another clone of it, an empty folder, a link.
    other = tmp / "other-clone"
    _git(tmp, "clone", "-q", str(paused["origin"]), str(other))
    empty = tmp / "empty"
    empty.mkdir()
    link = tmp / "link"
    os.symlink(moved, link)
    for wrong in (paused["origin"], other, empty, link, tmp / "nowhere", "relative/path"):
        before = _tree(wrong) if isinstance(wrong, Path) and wrong.is_dir() else None
        with pytest.raises(workcopy_state.StateError):
            workcopy_state.locate(paused["run_dir"], wrong)
        if before is not None:
            assert _tree(wrong) == before
    assert not (paused["run_dir"] / workcopy_state.DIR / workcopy_state.RELOCATIONS).exists()
    # The copy at its new place is accepted and becomes the run's copy.
    rec = workcopy_state.locate(paused["run_dir"], moved)
    assert rec["path"] == str(moved.resolve())
    st = workcopy_state.status(paused["run_dir"])
    assert st["state"] == "present" and st["path"] == str(moved.resolve())


# Checks that a copy whose candidate branch was moved is missing with "different work" and
#   cannot be located as the run's.
def test_a_copy_whose_branch_moved_is_not_the_runs(paused):
    copy = paused["copy"]
    _git(copy, "branch", "-f", paused["branch"], "HEAD")     # the work, discarded
    st = workcopy_state.status(paused["run_dir"])
    assert st["state"] == "missing" and "different work" in st["reason"]
    with pytest.raises(workcopy_state.StateError):
        workcopy_state.locate(paused["run_dir"], copy)


# Checks that cli._resume_copy_outside refuses a missing copy naming --locate-copy and
#   --restore-copy, refuses a wrong folder, accepts the moved copy, and restores a deleted
#   one beside the copy root with the candidate branch.
def test_the_resume_command_locates_or_restores_before_it_starts(paused):
    import argparse
    import shutil
    from types import SimpleNamespace

    from harness import cli

    tmp = paused["tmp"]
    cfg = SimpleNamespace(runs_root=paused["run_dir"].parent, repo_path=paused["origin"],
                          resolved_copy_root=paused["copy"].parent)
    args = argparse.Namespace(run_id="run-p", locate_copy="", restore_copy=False)
    moved = tmp / "moved"
    paused["copy"].rename(moved)
    why, where = cli._resume_copy_outside(args, cfg)
    assert where is None and "--locate-copy" in why and "--restore-copy" in why
    args.locate_copy = str(tmp / "origin")
    why, where = cli._resume_copy_outside(args, cfg)
    assert where is None and why
    args.locate_copy = str(moved)
    why, where = cli._resume_copy_outside(args, cfg)
    assert not why and where == moved.resolve()
    shutil.rmtree(moved)
    args.locate_copy, args.restore_copy = "", True
    why, where = cli._resume_copy_outside(args, cfg)
    assert not why and where is not None and where.parent == paused["copy"].parent
    assert _git(where, "rev-parse", f"refs/heads/{paused['branch']}") == paused["sha"]


# Checks that a run with no recorded copy reports not_needed.
def test_a_run_with_no_work_in_its_copy_needs_none(tmp_path):
    run_dir = tmp_path / "run-x"
    run_dir.mkdir()
    assert workcopy_state.status(run_dir)["state"] == "not_needed"


# Checks that a copy identity an unsupported development version wrote under the earlier
#   name is not read (the copy reads as having none) and is not deleted; a new identity is
#   written under the current name.
def test_a_copy_id_under_the_earlier_name_is_not_read_nor_deleted(tmp_path):
    from harness.runtime import legacy_names

    repo = tmp_path / "copy"
    repo.mkdir()
    _git(repo, "init", "-q")
    old = repo / ".git" / f"{legacy_names.LEGACY}-copy-id"
    old.write_text("a" * 32 + "\n")
    assert workcopy_state.copy_id(repo) == ""
    made = workcopy_state.ensure_copy_id(repo)
    assert len(made) == 32 and made != "a" * 32
    assert (repo / ".git" / workcopy_state.COPY_ID).read_text().strip() == made
    assert old.read_text() == "a" * 32 + "\n"
