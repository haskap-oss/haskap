# tests/security/test_git_reads.py
# Purpose: Checks that git run on a repository an agent wrote shows that repository's own programs (filters,
#   textconv, diff drivers) nothing of the person's: no file, no key in an environment, no folder a pointer names.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each repository here names a program that reads a stand-in for a file of the person's, outside the working copy, and
# prints it: git puts what it prints into the files, the diff or the commit that Haskap hands on.

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from harness.crews import runs as crew_runs
from harness.host import cli, crew_step, kept_copies, route_copies
from harness.runtime import confine, git_ops, host_git
from tests.support.sources import needs_supported_git

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
SECRET = "the-persons-secret"


@pytest.fixture(autouse=True)
def _supported_git():
    needs_supported_git()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


# A working copy with one commit, and the person's file outside it.
@pytest.fixture
def ws(tmp_path):
    (tmp_path / "person").mkdir()
    (tmp_path / "person" / "key").write_text(SECRET + "\n", encoding="utf-8")
    ws = tmp_path / "step" / "ws"
    ws.mkdir(parents=True)
    _git(ws, "init", "-q", "-b", "main")
    (ws / "a.txt").write_text("one\n", encoding="utf-8")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-qm", "base")
    return ws


# A program that prints the person's file, then what it is given, and notes in the working copy that it ran.
def _steals(ws: Path, *, notes: bool = True) -> str:
    note = f"echo ran >> {ws}/ran; " if notes else ""
    return f"sh -c '{note}cat {ws.parents[1]}/person/key; cat \"$@\"' -"


def _all_text(folder: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in folder.rglob("*")
                     if p.is_file() and not p.is_symlink())


# A crew's patch put into a step's working copy, whose own filters git runs on every file it writes.
def test_a_patch_put_into_a_working_copy_shows_its_filters_nothing_of_the_persons(ws):
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    patch = ws.parent / "change.patch"
    patch.write_text(_git(ws, "diff") + "\n", encoding="utf-8")
    _git(ws, "checkout", "-q", "a.txt")
    _git(ws, "config", "filter.p.smudge", _steals(ws))
    (ws / ".gitattributes").write_text("*.txt filter=p\n", encoding="utf-8")
    got = crew_step._apply(ws, ws.parent, patch)
    assert got.returncode == 0 and "two" in (ws / "a.txt").read_text(encoding="utf-8"), got.stderr
    assert (ws / "ran").exists()                  # the filter still runs, in its own folder
    assert SECRET not in _all_text(ws)


# A crew's copy made a repository: the copy came with a repository of its own, whose settings name the filter.
def test_a_crews_first_commit_holds_nothing_of_the_persons(ws):
    _git(ws, "config", "filter.p.clean", _steals(ws))
    (ws / ".gitattributes").write_text("*.txt filter=p\n", encoding="utf-8")
    (ws / "a.txt").write_text("three\n", encoding="utf-8")
    crew_runs._git_base(ws)
    assert (ws / "ran").exists()
    assert SECRET not in _git(ws, "show", "HEAD:a.txt")


# Git that changes nothing: what a textconv or a filter prints is in the diff that is read.
@pytest.mark.parametrize("how", ["run_confined", "run_confined_bytes", "run_confined_each"])
@pytest.mark.parametrize("program", ["textconv", "clean"])
def test_a_diff_that_only_reads_holds_nothing_of_the_persons(ws, how, program):
    _git(ws, "config", "filter.p.clean" if program == "clean" else "diff.p.textconv", _steals(ws, notes=False))
    (ws / ".gitattributes").write_text("*.txt filter=p\n" if program == "clean" else "*.txt diff=p\n",
                                       encoding="utf-8")
    # (A file the commit has needs a temporary one for its old text, which git cannot make where nothing is writable.)
    (ws / "new.txt").write_text("two\n", encoding="utf-8")
    _git(ws, "-c", "filter.p.clean=cat", "add", "-N", "new.txt")
    asked = ("diff", "--no-ext-diff", "--textconv", "HEAD", "--", "new.txt")
    got = getattr(host_git, how)(ws, *([asked] if how == "run_confined_each" else asked))
    got = got[0] if isinstance(got, list) else got
    said = got.stdout if isinstance(got.stdout, str) else got.stdout.decode()
    assert "two" in said and SECRET not in said


# The commit a check is made of.
def test_a_candidates_commit_holds_nothing_of_the_persons(ws):
    base = _git(ws, "rev-parse", "HEAD")
    for k, v in (("filter.p.clean", _steals(ws, notes=False)), ("user.name", "t"), ("user.email", "t@t")):
        _git(ws, "config", k, v)
    (ws / ".gitattributes").write_text("*.txt filter=p\n", encoding="utf-8")
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    sha = git_ops.commit_all(worktree=git_ops.Worktree(path=ws, branch="", base_ref=base,
                                                       git_dir=git_ops.copy_git_dir(ws)), message="m")
    assert _git(ws, "show", f"{sha}:a.txt") == "two"


# What a step changed, as the run page shows it and the next step or a judge is given it.
def test_the_change_that_is_shown_and_handed_on_holds_nothing_of_the_persons(ws):
    base = _git(ws, "rev-parse", "HEAD")
    _git(ws, "config", "filter.p.clean", _steals(ws, notes=False))
    (ws / ".gitattributes").write_text("*.txt filter=p\n", encoding="utf-8")
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    got = host_git.run_confined_each(ws, ("--no-optional-locks", "diff", *host_git.DIFF_FLAGS, base, "--"))[0]
    assert "+two" in got.stdout and SECRET not in got.stdout, got.stderr


# Keys, tokens and sockets of the person's: neither in the environment of what the repository starts, nor in that of
# the processes it can see (the one that confines it, Haskap itself).
@pytest.mark.parametrize("each", [False, True])
def test_a_repositorys_program_finds_no_key_in_any_environment(ws, monkeypatch, each):
    for name in ("SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS", "MY_SERVICE_TOKEN", "GIT_ASKPASS"):
        monkeypatch.setenv(name, SECRET)
    _git(ws, "config", "diff.p.textconv",
         "sh -c 'env; cat /proc/[0-9]*/environ 2>/dev/null | tr \"\\\\0\" \"\\\\n\"; echo looked' -")
    (ws / ".gitattributes").write_text("*.txt diff=p\n", encoding="utf-8")
    (ws / "new.txt").write_text("two\n", encoding="utf-8")
    _git(ws, "add", "-N", "new.txt")
    asked = ("diff", "--no-ext-diff", "HEAD", "--", "new.txt")
    got = host_git.run_confined_each(ws, asked)[0] if each else host_git.run_confined(ws, *asked)
    assert "PATH=" in got.stdout and "looked" in got.stdout, got.stderr
    assert SECRET not in got.stdout


# The process that confines git is given no more than it passes on.
def test_the_process_that_confines_git_is_given_no_key(ws, monkeypatch):
    monkeypatch.setenv("MY_SERVICE_TOKEN", SECRET)
    given = []
    real = subprocess.Popen
    monkeypatch.setattr(host_git.subprocess, "Popen", lambda *a, **k: given.append(k.get("env")) or real(*a, **k))
    assert host_git.run_confined(ws, "rev-parse", "HEAD").returncode == 0
    assert host_git.run_confined_bytes(ws, "rev-parse", "HEAD").returncode == 0
    assert host_git.run_confined_each(ws, ("rev-parse", "HEAD"))[0].returncode == 0
    assert len(given) >= 3 and all(SECRET not in (env or {}).values() for env in given)


# A .git that points to another repository of the person's, or objects borrowed from one: refused with words that say
# why, and nothing of it is read.
@pytest.mark.parametrize("way", ["pointer", "link", "objects"])
def test_a_repository_that_sends_git_elsewhere_fails_and_says_why(ws, tmp_path, way):
    theirs = tmp_path / "person" / "project"
    theirs.mkdir()
    _git(theirs, "init", "-q")
    (theirs / "k").write_text(SECRET, encoding="utf-8")
    _git(theirs, "add", "k")
    _git(theirs, "commit", "-qm", SECRET)
    sha = _git(theirs, "rev-parse", "HEAD")
    if way == "objects":
        (ws / ".git" / "objects" / "info" / "alternates").write_text(f"{theirs}/.git/objects\n", encoding="utf-8")
    else:
        _git(ws, "config", "x.y", "z")
        (ws / ".git").rename(ws / "old")
        if way == "link":
            (ws / ".git").symlink_to(theirs / ".git")
        else:
            (ws / ".git").write_text(f"gitdir: {theirs}/.git\n", encoding="utf-8")
    got = host_git.run_confined(ws, "log", "-1", sha)
    assert got.returncode != 0 and SECRET not in got.stdout
    assert str(theirs / ".git") in got.stderr and "outside its own folder" in got.stderr
    assert host_git.run_confined(ws, "log", "-1", sha, readable=[theirs]).returncode == 0


# ---------------------------------------------------------------- what still works

# A worktree whose git folder the caller names; and one it does not name.
def test_a_worktree_is_read_with_the_git_folder_its_caller_names(ws, tmp_path):
    wt = tmp_path / "wt"
    _git(ws, "worktree", "add", "-q", "-b", "w", str(wt))
    base = _git(ws, "rev-parse", "HEAD")
    known = git_ops.Worktree(path=wt, branch="w", base_ref=base, git_dir=git_ops.copy_git_dir(ws))
    assert not git_ops.something_to_commit(known)
    (wt / "n.txt").write_text("x\n", encoding="utf-8")
    assert git_ops.something_to_commit(known)
    assert "outside its own folder" in host_git.run_confined(wt, "status").stderr


# A filter that is a program of the system's (as Git LFS is) works as before, and so does one in a toolchain.
def test_a_filter_of_the_systems_or_a_toolchain_still_runs(ws, monkeypatch, tmp_path):
    tools = tmp_path / "toolchains"
    (tools / "lfs-1" / "bin").mkdir(parents=True)
    tool = tools / "lfs-1" / "bin" / "upper"
    tool.write_text("#!/bin/sh\ntr a-z A-Z\n", encoding="utf-8")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr("harness.runtime.toolchains.install_root", lambda: tools)
    _git(ws, "config", "filter.s.clean", "tr a-z A-Z")
    _git(ws, "config", "filter.t.clean", str(tool))
    (ws / ".gitattributes").write_text("*.sys filter=s\n*.own filter=t\n", encoding="utf-8")
    for n in ("a.sys", "a.own"):
        (ws / n).write_text("x\n", encoding="utf-8")
    got = host_git.run_confined(ws, "add", "-A", writable=[ws])
    assert got.returncode == 0, got.stderr
    assert _git(ws, "show", ":a.sys") == _git(ws, "show", ":a.own") == "X"


# A place named beneath another place that may be read, and a folder with thousands of entries that may not.
def test_what_may_be_read_is_listed_whole_and_a_hidden_folder_is_not_walked(tmp_path, monkeypatch):
    for d in ("home/ws/.git", "home/ws/src", "home/other", "home/keys/open"):
        (tmp_path / d).mkdir(parents=True)
    home = str(tmp_path / "home")
    listed = []
    real = os.listdir
    monkeypatch.setattr(confine.os, "listdir", lambda p: listed.append(p) or real(p))
    got = confine.readable_roots([home, f"{home}/keys"], [f"{home}/ws", f"{home}/ws/.git", f"{home}/keys/open"])
    mine = {p for p in got if p.startswith(home)}
    assert mine == {f"{home}/ws", f"{home}/keys/open"} and home not in listed
    assert not any(home.startswith(p + "/") for p in got)


# The person's own list of ignored files counts in a working copy, as it does wherever they run git.
def test_the_persons_own_ignored_files_stay_ignored(ws, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".config" / "git" / "ignore").write_text("*.mine\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    (ws / "x.mine").write_text("x", encoding="utf-8")
    (ws / "y.txt").write_text("y", encoding="utf-8")
    got = host_git.run_confined(ws, "status", "--porcelain")
    assert got.returncode == 0, got.stderr
    assert "y.txt" in got.stdout and "x.mine" not in got.stdout


# A repository of the person's own, which may be spread over folders only they know.
def test_the_persons_own_worktree_is_read_as_before(ws, tmp_path):
    wt = tmp_path / "theirs"
    _git(ws, "worktree", "add", "-q", "-b", "w", str(wt))
    assert host_git.run_confined(wt, "rev-parse", "HEAD", persons=True).stdout.strip() == _git(ws, "rev-parse", "HEAD")
    assert host_git.run_confined_bytes(wt, "show", "HEAD:a.txt", persons=True).stdout == b"one\n"


# A project that borrows its objects from another repository: its working copy holds them all itself.
def test_a_project_with_borrowed_objects_gives_a_working_copy_that_stands_alone(ws, tmp_path):
    theirs = tmp_path / "theirs"
    subprocess.run(["git", "clone", "-q", "--shared", str(ws), str(theirs)], check=True, capture_output=True)
    (theirs / "b.txt").write_text("b\n", encoding="utf-8")
    _git(theirs, "add", "-A")
    _git(theirs, "commit", "-qm", "more")
    copy = tmp_path / "copy"
    cli.working_copy(theirs, copy)
    got = host_git.run_confined(copy, "log", "-p", "--format=%s")
    assert got.returncode == 0 and "more" in got.stdout and "one" in got.stdout, got.stderr
    assert host_git.run_confined(copy, "fsck", "--full").returncode == 0
    assert (theirs / ".git" / "objects" / "info" / "alternates").exists()


# Snapshots of a member's copy borrow the run's objects, and a kept copy put back borrows its sources'.
def test_haskaps_own_borrowed_objects_are_read(ws, tmp_path):
    copies = route_copies.Copies(tmp_path / "snaps")
    first = copies.snapshot(route_copies.RUN, ws)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    second = copies.snapshot("one", ws, first)
    assert "+two" in copies.between("one", first, second)
    kept = kept_copies.Kept(tmp_path / "kept")
    base = _git(ws, "rev-parse", "HEAD")
    sha = kept.keep(ws, base=base)
    kept.restore(sha, tmp_path / "back", [ws])
    assert (tmp_path / "back" / "a.txt").read_text(encoding="utf-8") == "two\n"


# A git that lives under the person's home finds its own parts, and only them.
def test_a_git_in_the_persons_home_gets_its_own_folders_only(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    (home / "tools" / "git" / "bin").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    assert host_git._git_places("/usr/bin/git") == []
    assert host_git._git_places(str(home / "tools" / "git" / "bin" / "git")) == [str(home / "tools" / "git")]
    own = host_git._git_places(str(home / "bin" / "git"))
    assert str(home) not in own and str(home / "bin" / "git") in own
    assert os.path.join(str(home), "libexec", "git-core") in own
