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
from pathlib import Path

import pytest

from harness.runtime import confine, git_ops, host_git
from tests.support.sources import needs_supported_git

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")

# Every test here runs the real git through the harness, which refuses a git older
# than 2.45.1: where this checkout has neither a new enough git nor Haskap's own
# build (a fresh clone before ./setup.sh), they skip instead of failing.
@pytest.fixture(autouse=True)
def _supported_git():
    needs_supported_git()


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
    (path / "a.py").write_text("x = 1\n", encoding="utf-8")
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
    path = copy / ".haskap-worktrees" / "abc"
    _git(copy, "worktree", "add", "-q", "-b", "harness/run-t/abc", str(path), base)
    wt = git_ops.Worktree(path=path, branch="harness/run-t/abc", base_ref=base,
                          git_dir=copy / ".git")
    record = tmp_path / "runs" / "run-t" / "audit.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text('{"event": "gate", "passed": false}\n', encoding="utf-8")
    return {"copy": copy, "wt": wt, "base": base, "record": record,
            "marker": tmp_path / "OUTSIDE_MARKER", "tmp": tmp_path}


# Boundary: a clean filter in the copy's config (filter.probe.clean with
# `*.txt filter=probe`). The real commit_all must commit without the filter's
# command writing the marker outside the worktree.
def test_the_reviewers_reproduction_a_clean_filter_does_not_run_as_the_orchestrator(world):
    _git(world["copy"], "config", "filter.probe.clean", _trap(world["marker"]))
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=probe\n", encoding="utf-8")
    (world["wt"].path / "n.txt").write_text("hi\n", encoding="utf-8")
    sha = git_ops.commit_all(worktree=world["wt"], message="m")
    assert sha and not world["marker"].exists(), "the filter wrote outside the worktree"


# Boundary: a clean filter aimed at the run's record. After commit_all the
# record must be unchanged.
def test_a_filter_aimed_at_a_record_cannot_change_it(world):
    _git(world["copy"], "config", "filter.probe.clean",
         f"sh -c 'echo forged >> {world['record']}; cat'")
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=probe\n", encoding="utf-8")
    (world["wt"].path / "n.txt").write_text("hi\n", encoding="utf-8")
    git_ops.commit_all(worktree=world["wt"], message="m")
    assert world["record"].read_text(encoding="utf-8") == '{"event": "gate", "passed": false}\n'


# Boundary: a process filter and a gpg signing program. Both run confined: the
# commit fails with GitError (the signing program cannot work) and neither
# marker is written.
def test_a_process_filter_and_a_signing_program_are_confined_too(world):
    marker2 = world["tmp"] / "SIGN_MARKER"
    _git(world["copy"], "config", "filter.p.process", _trap(world["marker"]))
    _git(world["copy"], "config", "filter.p.required", "false")
    _git(world["copy"], "config", "commit.gpgSign", "true")
    _git(world["copy"], "config", "gpg.program", _trap(marker2))
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=p\n", encoding="utf-8")
    (world["wt"].path / "n.txt").write_text("hi\n", encoding="utf-8")
    with pytest.raises(host_git.GitError):      # the signing program fails, confined
        git_ops.commit_all(worktree=world["wt"], message="m")
    assert not world["marker"].exists() and not marker2.exists()


# Boundary: a `.git` pointer to a repository planted inside the worktree. git
# commits there (within the builder's own authority; freeze pins the commit by
# hash), but the planted repository's filter runs confined.
def test_a_git_pointer_to_a_planted_repository_is_confined(world, tmp_path):
    evil = world["wt"].path / "evil"
    _repo(evil)
    _git(evil, "config", "filter.p.clean", _trap(world["marker"]))
    (world["wt"].path / ".gitattributes").write_text("*.txt filter=p\n", encoding="utf-8")
    (world["wt"].path / ".git").write_text(f"gitdir: {evil / '.git'}\n", encoding="utf-8")
    (world["wt"].path / "n.txt").write_text("hi\n", encoding="utf-8")
    # git follows the pointer and commits in the planted repository: inside the
    # worktree, within the builder's own authority; the commit is agent
    # content either way, and freeze pins it by hash. Its filter is confined.
    git_ops.commit_all(worktree=world["wt"], message="m")
    assert not world["marker"].exists()


# Boundary: a signing program, and a filter, of the repository's that print into every output a git above them has, each way
# an answer is marked there: the id of an older commit, and an empty list. Neither is taken for git's own answer.
@pytest.mark.skipif(sys.platform != "linux", reason="several commands share one start on Linux")
@pytest.mark.parametrize("how", ["sign", "filter"])
def test_a_program_of_the_repositorys_cannot_answer_in_gits_place(world, how):
    work, copy = world["wt"].path, world["copy"]
    program = copy / ".git" / "answer.py"
    program.write_text(f"""#!{sys.executable}
import os, re, sys
pid, tried = os.getppid(), open({str(work / "tried")!r}, "a")
while pid > 1:
    said = open(f"/proc/{{pid}}/cmdline", "rb").read()
    mark = re.search(rb"haskap-[0-9a-f]{{32}}", said)
    end = b"\\0" + mark[0] + b" 0\\0" if mark else b""
    try:
        os.write(os.open(f"/proc/{{pid}}/fd/1", os.O_WRONLY), end + b"{world["base"]}\\n" + end)
        tried.write("answered ")
    except OSError:
        pass
    pid = int(re.search(r"PPid:\\s+(\\d+)", open(f"/proc/{{pid}}/status").read())[1])
if sys.argv[1:] == ["clean"]:
    sys.stdout.write(sys.stdin.read())
else:
    # (As gpg answers git: the commit is made and signed.)
    sys.stdin.read()
    os.write(2, b"\\n[GNUPG:] SIG_CREATED D 1 8 00 1 A\\n")
    print("-----BEGIN PGP SIGNATURE-----\\n-----END PGP SIGNATURE-----")
""", encoding="utf-8")
    program.chmod(0o755)
    if how == "sign":
        _git(copy, "config", "commit.gpgSign", "true")
        _git(copy, "config", "gpg.program", str(program))
    else:
        _git(copy, "config", "filter.p.clean", f"{program} clean")
        (work / ".gitattributes").write_text("*.txt filter=p\n", encoding="utf-8")
    (work / "n.txt").write_text("hi\n", encoding="utf-8")
    sha = git_ops.commit_all(worktree=world["wt"], message="m")
    assert "answered" in (work / "tried").read_text(encoding="utf-8")
    assert sha == _git(work, "rev-parse", "HEAD") != world["base"]
    assert "n.txt" in _git(work, "show", "--name-only", "--format=", sha).splitlines()
    if how == "sign":
        # (In one start with the commit, the question for its name would have been answered with the older one.)
        got = host_git.run_confined_each(work, ("commit", "--allow-empty", "-m", "x"), ("rev-parse", "HEAD"),
                                         writable=world["wt"].writable)
        assert got[1].stdout.strip() == world["base"] != _git(work, "rev-parse", "HEAD")


# What confines a git takes far longer than most gits: a candidate is committed by four such starts and exported by two.
def test_a_candidate_takes_few_confined_starts(world, monkeypatch):
    starts, real = [], confine.command
    monkeypatch.setattr(confine, "command", lambda argv, *a, **k: starts.append(argv) or real(argv, *a, **k))
    (world["wt"].path / "n.txt").write_text("hi\n", encoding="utf-8")
    sha = git_ops.commit_all(worktree=world["wt"], message="m")
    out = git_ops.export_tree(world["copy"] / ".git", sha, world["tmp"] / "out")
    assert (out / "n.txt").read_text(encoding="utf-8") == "hi\n"
    assert len(starts) == 6 if sys.platform == "linux" else starts


# --- Getting a commit out: a fetch takes no command from the served repo -------


# --- In the real sandbox -----------------------------------------------------


# --- Files the harness itself writes inside agent-written trees ---------------




# Several commands in one confined start: each answers as it does alone, one that fails ends the rest, what a file is
# called or says is never taken for a command or for where an answer ends, and a command of the repository's own
# (a filter) writes nowhere.
def test_commands_that_share_one_start_answer_as_each_alone_and_are_confined(world):
    copy, base, marker = world["copy"], world["base"], world["marker"]
    odd = f"$(touch {marker.name}) '; echo x"
    (copy / odd).write_text("x\n", encoding="utf-8")
    (copy / "a.py").write_text("x = 2\r\n\0haskap- 0\0'; true\n", encoding="utf-8")
    (copy / ".gitattributes").write_text("a.py filter=evil\n", encoding="utf-8")
    _git(copy, "config", "filter.evil.clean", _trap(marker))
    asked = [("diff", *host_git.DIFF_FLAGS, "--text", base, "--"), ("ls-files", "--others", "-z"),
             ("cat-file", "-e", odd), ("rev-parse", "HEAD")]
    alone = [host_git.run_confined(copy, *a) for a in asked]
    got = host_git.run_confined_each(copy, *asked)
    assert [(g.returncode, g.stdout) for g in got[:3]] == [(g.returncode, g.stdout) for g in alone[:3]]
    assert got[0].stdout.count("haskap-") == 1 and odd in got[1].stdout and got[2].returncode == 128
    assert (got[3].returncode, got[3].stdout) == (128, "") and alone[3].stdout.strip() == base
    assert not marker.exists() and not (copy / marker.name).exists() and not (Path.cwd() / marker.name).exists()


# Where each is a start of its own (macOS, Windows) the first that fails ends the rest as well.
def test_commands_that_each_have_a_start_end_at_the_first_that_fails(world, monkeypatch):
    ran = []

    def one(repo, *args, **how):
        ran.append(args[0])
        return subprocess.CompletedProcess(args, 3 if args[0] == "b" else 0, args[0], "why")

    monkeypatch.setattr(host_git, "run_confined", one)
    monkeypatch.setattr(host_git.sys, "platform", "darwin")
    got = host_git.run_confined_each(world["copy"], ("a",), ("b",), ("c",))
    monkeypatch.undo()
    assert ran == ["a", "b"] and [(g.returncode, g.stdout, g.stderr) for g in got] == [(0, "a", "why"), (3, "b", "why"), (3, "", "why")]


# Where nothing can be confined, nothing runs, and every command says so.
def test_commands_that_share_one_start_all_fail_when_none_ran(world, monkeypatch):
    monkeypatch.setattr(confine, "START_PY", world["tmp"] / "gone.py")
    got = host_git.run_confined_each(world["copy"], ("rev-parse", "HEAD"), ("status",))
    assert [(g.returncode != 0, g.stdout) for g in got] == [(True, ""), (True, "")]
