# tests/security/test_git_boundary.py
# Purpose: Checks that git on repositories an agent can write never runs their
#   commands with the orchestrator's authority (harness.runtime.host_git).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every trap here is repository content a builder can plant (config,
# attributes, hooks, a `.git` pointer) whose command tries to write a marker, or
# a protected dummy record, outside what a builder may write. The operation
# under test is the real harness function.

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness.runtime import confine, git_ops, host_git, repo_copy, sandbox

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")


# Runs git in `repo` and returns its stripped stdout; raises CalledProcessError
# on failure.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# Creates a git repository at `path` with one commit and returns its sha.
def _repo(path: Path) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@t")
    _git(path, "config", "user.name", "t")
    (path / "a.py").write_text("x = 1\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "base")
    return _git(path, "rev-parse", "HEAD")


# Returns a shell command that writes "ran" to `marker` and otherwise behaves
# like `cat` (a working filter).
def _trap(marker: Path) -> str:
    return f"sh -c 'echo ran > {marker}; cat'"


# Provides a working copy, a harness worktree of it, a protected dummy audit
# record and a marker path outside both; function scope.
@pytest.fixture
def world(tmp_path):
    copy = tmp_path / "copy"
    base = _repo(copy)
    wt = git_ops.create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                                 branch="harness/run-t/abc", base_ref=base)
    record = tmp_path / "runs" / "run-t" / "audit.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text('{"event": "gate", "passed": false}\n')
    return {"copy": copy, "wt": wt, "base": base, "record": record,
            "marker": tmp_path / "OUTSIDE_MARKER", "tmp": tmp_path}


# Boundary: a clean filter in the copy's config (filter.probe.clean with
# `*.txt filter=probe`). The real commit_all must commit without the filter's
# command writing the marker outside the worktree.
def test_the_reviewers_reproduction_a_clean_filter_does_not_run_as_the_orchestrator(world):
    _git(world["copy"], "config", "filter.probe.clean", _trap(world["marker"]))
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=probe\n")
    (world["wt"].path / "n.txt").write_text("hi\n")
    sha = git_ops.commit_all(worktree=world["wt"], message="m")
    assert sha and not world["marker"].exists(), "the filter wrote outside the worktree"


# Boundary: a clean filter aimed at the run's record. After commit_all the
# record must be unchanged.
def test_a_filter_aimed_at_a_record_cannot_change_it(world):
    _git(world["copy"], "config", "filter.probe.clean",
         f"sh -c 'echo forged >> {world['record']}; cat'")
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=probe\n")
    (world["wt"].path / "n.txt").write_text("hi\n")
    git_ops.commit_all(worktree=world["wt"], message="m")
    assert world["record"].read_text() == '{"event": "gate", "passed": false}\n'


# Boundary: a process filter and a gpg signing program. Both run confined: the
# commit fails with GitError (the signing program cannot work) and neither
# marker is written.
def test_a_process_filter_and_a_signing_program_are_confined_too(world):
    marker2 = world["tmp"] / "SIGN_MARKER"
    _git(world["copy"], "config", "filter.p.process", _trap(world["marker"]))
    _git(world["copy"], "config", "filter.p.required", "false")
    _git(world["copy"], "config", "commit.gpgSign", "true")
    _git(world["copy"], "config", "gpg.program", _trap(marker2))
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=p\n")
    (world["wt"].path / "n.txt").write_text("hi\n")
    with pytest.raises(host_git.GitError):      # the signing program fails, confined
        git_ops.commit_all(worktree=world["wt"], message="m")
    assert not world["marker"].exists() and not marker2.exists()


# Boundary: a smudge filter on checkout. Creating a later run's worktree from a
# copy an earlier run's builders configured must not run it unconfined.
def test_a_smudge_filter_on_checkout_is_confined(world, tmp_path):
    _git(world["copy"], "config", "filter.s.smudge", _trap(world["marker"]))
    (world["copy"] / ".gitattributes").write_text("*.py filter=s\n")
    _git(world["copy"], "add", "-A")
    _git(world["copy"], "commit", "-qm", "attrs")
    head = _git(world["copy"], "rev-parse", "HEAD")
    git_ops.create_worktree(repo=world["copy"], root=world["copy"] / ".haskap-worktrees",
                            branch="harness/run-u/def", base_ref=head)
    assert not world["marker"].exists()


# Boundary: a rewritten worktree `.git` pointer. The next builder's writable set
# comes from where the harness made the copy (the worktree and the copy's .git),
# never from the pointer.
def test_a_rewritten_git_pointer_cannot_choose_what_becomes_writable(world, tmp_path):
    from harness.agents.roles import writable_for
    from harness.models import Role

    (world["wt"].path / ".git").write_text(f"gitdir: {world['record'].parent}\n")
    granted = writable_for(Role.BUILDER, world["wt"].path, world["copy"])
    assert world["record"].parent not in granted
    assert granted == [world["wt"].path, (world["copy"] / ".git").resolve()]


# Boundary: a `.git` pointer to a repository planted inside the worktree. git
# commits there (within the builder's own authority; freeze pins the commit by
# hash), but the planted repository's filter runs confined.
def test_a_git_pointer_to_a_planted_repository_is_confined(world, tmp_path):
    evil = world["wt"].path / "evil"
    _repo(evil)
    _git(evil, "config", "filter.p.clean", _trap(world["marker"]))
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=p\n")
    (world["wt"].path / ".git").write_text(f"gitdir: {evil / '.git'}\n")
    (world["wt"].path / "n.txt").write_text("hi\n")
    # git follows the pointer and commits in the planted repository: inside the
    # worktree, within the builder's own authority; the commit is agent
    # content either way, and freeze pins it by hash. Its filter is confined.
    git_ops.commit_all(worktree=world["wt"], message="m")
    assert not world["marker"].exists()


# Boundary: presenting the result. present_result after the worktree is removed
# runs the copy's smudge filter confined.
def test_presenting_the_result_runs_the_copys_smudge_confined(world):
    _git(world["copy"], "config", "filter.s.smudge", _trap(world["marker"]))
    (world["wt"].path / ".gitattributes").write_text("*.py filter=s\n")
    (world["wt"].path / "b.py").write_text("y = 2\n")
    git_ops.commit_all(worktree=world["wt"], message="m")
    git_ops.remove_worktree(repo=world["copy"], path=world["wt"].path)
    done, _ = repo_copy.present_result(world["copy"], world["wt"].branch)
    assert done and not world["marker"].exists()


# --- Getting a commit out: a fetch takes no command from the served repo -------

_KEYS = ("filter.p.clean", "filter.p.smudge", "filter.p.process", "core.fsmonitor",
         "core.alternateRefsCommand", "uploadpack.packObjectsHook", "core.pager",
         "core.editor", "core.askPass", "gpg.program", "gpg.ssh.program", "diff.p.command",
         "diff.p.textconv", "merge.p.driver", "core.sshCommand", "credential.helper",
         "core.gitProxy")


# Poisons `repo` with a trap command for every command-running config key, a
# gpg signing setting, attributes using the filters, an alternates file and
# hooks; returns the folder where any trap that runs leaves its marker.
def _poison(repo: Path, tmp: Path) -> Path:
    marks = tmp / "marks"
    marks.mkdir()
    for key in _KEYS:
        _git(repo, "config", key, _trap(marks / key))
    _git(repo, "config", "commit.gpgSign", "true")
    (repo / ".gitattributes").write_text("* filter=p diff=p merge=p\n")
    alt = tmp / "alt"
    _git(tmp, "init", "-q", "--bare", str(alt))
    (repo / ".git" / "objects" / "info" / "alternates").write_text(f"{alt}/objects\n")
    hooks = repo / "hooks"
    hooks.mkdir()
    for h in ("pre-upload", "post-checkout", "reference-transaction", "post-index-change"):
        (hooks / h).write_text(f"#!/bin/sh\ntouch {marks / h}\n")
        (hooks / h).chmod(0o755)
    _git(repo, "config", "core.hooksPath", str(hooks))
    return marks


# Boundary: getting a commit out. freeze and the clean room, on a poisoned copy,
# return the candidate commit and run none of its commands or hooks.
def test_freezing_and_the_clean_room_take_nothing_from_a_poisoned_copy(world, tmp_path):
    (world["wt"].path / "b.py").write_text("y = 2\n")
    sha = git_ops.commit_all(worktree=world["wt"], message="m")
    marks = _poison(world["copy"], tmp_path)
    frozen = git_ops.freeze(repo=world["wt"].path, branch=world["wt"].branch, expect=sha,
                            dest=world["copy"] / ".haskap-worktrees" / "x.frozen")
    assert host_git.out(frozen, "rev-parse", "refs/frozen/candidate").strip() == sha
    from harness.github.cleanroom import cleanroom

    with cleanroom(world["copy"], world["wt"].branch) as (_room, tip):
        assert tip == sha
    assert repo_copy.candidate_branches(world["copy"]) == [world["wt"].branch]
    assert not list(marks.iterdir()), sorted(p.name for p in marks.iterdir())


# --- In the real sandbox -----------------------------------------------------

# Boundary: the whole path as a run has it. In the real bubblewrap sandbox with
# the run's own mounts, the orchestrator's commit_all in a worktree whose copy
# config names a clean filter that tries to rewrite the run's audit record must
# commit and leave the record unchanged.
def test_in_the_real_sandbox_a_planted_git_command_cannot_touch_a_record(tmp_path):
    from harness.config import load_config

    can, why = sandbox.available()
    if not can:
        pytest.skip(f"no sandbox here: {why}")
    cfg = load_config(ROOT / "config/pipeline.yaml").model_copy(update={
        "runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive",
        "copy_root": tmp_path / "copies"})
    run_dir = tmp_path / "runs" / "run-s"
    run_dir.mkdir(parents=True)
    record = run_dir / "audit.jsonl"
    record.write_text('{"event": "gate", "passed": false}\n')
    copy = tmp_path / "copies" / "c"
    base = _repo(copy)
    wt = git_ops.create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                                 branch="harness/run-s/abc", base_ref=base)
    _git(copy, "config", "filter.probe.clean", f"sh -c 'echo forged >> {record}; cat'")
    (wt.path / ".gitattributes").write_text("*.txt filter=probe\n")
    (wt.path / "n.txt").write_text("hi\n")
    script = run_dir / "commit.py"
    script.write_text(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        from pathlib import Path
        from harness.runtime import git_ops
        wt = git_ops.Worktree(path=Path({str(wt.path)!r}), branch={wt.branch!r},
                              base_ref={base!r}, git_dir=Path({str(copy / ".git")!r}))
        print(git_ops.commit_all(worktree=wt, message="m"))
    """))
    b = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, run_id="run-s")
    b.add_rw(copy)
    out = run_dir / "out.txt"
    code = sandbox.run_supervised(
        ["sh", "-c", f"{sys.executable} {script} > {out} 2>&1"], b, cwd=run_dir)
    assert code == 0, out.read_text()
    assert len(out.read_text().strip().splitlines()[-1]) == 40, out.read_text()
    assert record.read_text() == '{"event": "gate", "passed": false}\n'


# --- Files the harness itself writes inside agent-written trees ---------------

# The copy lock replaced by a symlink is not written through: _write_lock
# raises OSError and the link's target is unchanged.
def test_the_copy_lock_is_never_written_through_a_link(world, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep me\n")
    lock = world["copy"] / repo_copy.LOCK_NAME
    lock.unlink(missing_ok=True)
    lock.symlink_to(victim)
    with pytest.raises(OSError):
        repo_copy._write_lock(world["copy"], "run-z")
    assert victim.read_text() == "keep me\n"


# The copy's .git/info replaced by a symlink: _exclude_locally writes nothing
# into the link's target.
def test_the_copys_exclude_file_is_never_written_through_a_link(world, tmp_path):
    outside = tmp_path / "outside-info"
    outside.mkdir()
    info = world["copy"] / ".git" / "info"
    for p in info.iterdir():
        p.unlink()
    info.rmdir()
    info.symlink_to(outside)
    repo_copy._exclude_locally(world["copy"])
    assert not list(outside.iterdir()), "the exclude file was written through the link"


# Boundary: the efficacy check. A candidate suite that replaces `src` with a
# link to the run's records cannot make the harness write or delete there: the
# outcome is "unverified" and the records are unchanged.
def test_efficacy_never_writes_or_deletes_through_a_link_the_suite_planted(world, tmp_path):
    from harness.decide import efficacy

    (world["wt"].path / "src").mkdir()
    (world["wt"].path / "src" / "lib.py").write_text("def f():\n    return 2\n")
    (world["wt"].path / "src" / "audit.jsonl").write_text("candidate file\n")
    (world["wt"].path / "test_lib.py").write_text(
        "from src.lib import f\n\ndef test_f():\n    assert f() == 2\n")
    # An existing file modified too, so the check reverts and writes base
    # content rather than finding only new code (efficacy's `new_code`).
    (world["wt"].path / "a.py").write_text("x = 2\n")
    sha = git_ops.commit_all(worktree=world["wt"], message="m")
    frozen = git_ops.freeze(repo=world["wt"].path, branch=world["wt"].branch, expect=sha,
                            dest=world["copy"] / ".haskap-worktrees" / "y.frozen")
    check = git_ops.export_tree(frozen, sha, world["copy"] / ".haskap-worktrees" / "y.check")
    records = world["record"].parent
    plant = f"rm -rf src && ln -s {records} src; exit 1"
    result = efficacy.check(worktree=check, base_ref=world["base"],
                            files=("a.py", "src/lib.py", "src/audit.jsonl", "test_lib.py"),
                            test_command=plant, git_dir=frozen)
    assert result.outcome == "unverified"
    assert world["record"].read_text() == '{"event": "gate", "passed": false}\n'
    assert sorted(p.name for p in records.iterdir()) == ["audit.jsonl"]


