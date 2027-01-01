# tests/security/test_pipes_in_a_repository.py
# Purpose: Checks that a named pipe an agent leaves where git reads (.gitignore, .git/info/exclude, .git/HEAD ...) does
#   not hold Haskap up until git's time is over: git is ended soon, and what it says names the pipe.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from harness.runtime import changed, confine, git_ops, host_git
from tests.support.sources import needs_supported_git

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")


@pytest.fixture(autouse=True)
def _supported_git(monkeypatch):
    needs_supported_git()
    monkeypatch.setattr(host_git, "LOOK_AFTER_S", 0.5)
    monkeypatch.setattr(host_git, "STILL_S", 0.3)


# A working copy with one commit and a change.
@pytest.fixture
def ws(tmp_path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    for name in ("a.txt", "sub/b.txt"):
        (ws / name).write_text("one\n", encoding="utf-8")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                 ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")):
        subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    return ws


# Puts a pipe at ``rel`` of ``ws``, in place of what is there. Returns: Its path.
def _pipe(ws: Path, rel: str) -> str:
    at = ws / rel
    at.parent.mkdir(parents=True, exist_ok=True)
    at.unlink(missing_ok=True)
    os.mkfifo(at)
    return str(at)


# Returns: Whether a program that names ``ws`` in its command line still runs.
def _left(ws: Path) -> bool:
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if os.fsencode(str(ws)) in p.read_bytes():
                return True
        except OSError:
            continue
    return False


STATUS = ("--no-optional-locks", "status", "--porcelain")


@pytest.mark.parametrize("rel", [".gitignore", "sub/.gitattributes", ".git/info/exclude", ".git/info/attributes", ".git/HEAD",
                                 ".git/config", ".git/packed-refs", ".git/objects/info/alternates"])
def test_a_pipe_where_git_reads_ends_it_soon_and_is_named(ws, rel):
    at, began = _pipe(ws, rel), time.monotonic()
    got = host_git.run_confined(ws, *STATUS)
    assert got.returncode == 128 and f"{at} is a named pipe" in got.stderr and got.stdout == ""
    many = host_git.run_confined_each(ws, STATUS, ("rev-parse", "HEAD"))
    assert [g.returncode for g in many] == [128, 128] and at in many[0].stderr
    assert at.encode() in host_git.run_confined_bytes(ws, *STATUS).stderr
    assert time.monotonic() - began < 60
    for _ in range(50):
        if not _left(ws):
            break
        time.sleep(0.1)
    assert not _left(ws)                          # (Nothing still waits at the pipe.)


def test_a_pipe_a_link_in_the_git_folder_leads_to_is_named_too(ws):
    at = _pipe(ws, "sub/exclude")
    (ws / ".git/info/exclude").unlink(missing_ok=True)
    (ws / ".git/info/exclude").symlink_to(at)
    assert "info/exclude is a named pipe" in host_git.run_confined(ws, *STATUS).stderr
    (ws / ".git/info/exclude").unlink()
    (ws / ".git/info").rename(ws / ".git/was")
    (ws / ".git/info").symlink_to(ws / "sub")
    assert f"{at} is a named pipe" in host_git.run_confined(ws, *STATUS).stderr


def test_a_worktree_whose_shared_git_folder_holds_a_pipe_names_it(ws, tmp_path):
    subprocess.run(["git", "-C", str(ws), "worktree", "add", "-q", str(tmp_path / "wt")], check=True, capture_output=True)
    at = _pipe(ws, ".git/info/exclude")
    got = host_git.run_confined(tmp_path / "wt", *STATUS, readable=[ws / ".git"])
    assert f"{at} is a named pipe" in got.stderr


def test_a_commit_of_such_a_copy_says_why(ws):
    at = _pipe(ws, ".gitignore")
    with pytest.raises(host_git.GitError, match="named pipe"):
        git_ops._agent_git(ws, *STATUS)
    os.unlink(at)
    assert git_ops._agent_git(ws, *STATUS) == " M a.txt\n"


# Git's output is read as it comes, in the copy itself (a file of any size): the same, whether the pipe was there before git
# began or came between the last look at the copy and git's start. ``read``: the caller makes an error of its own of what
# stops short, or takes what there is.
@pytest.mark.parametrize("read", ["each", "all"])
@pytest.mark.parametrize("when", ["before", "at the start"])
@pytest.mark.parametrize("rel", [".git/config", ".git/HEAD", ".git/objects/info/alternates"])
def test_a_pipe_ends_a_git_that_is_read_as_it_comes(ws, monkeypatch, rel, when, read):
    blob = subprocess.run(["git", "-C", str(ws), "rev-parse", "HEAD:sub/b.txt"], check=True, capture_output=True,
                          text=True).stdout.strip()
    start, at = host_git._confined_start, str(ws / rel)
    if when == "before":
        _pipe(ws, rel)

    def begun(*a):
        got = start(*a)
        if when != "before":
            _pipe(ws, rel)
        return got

    monkeypatch.setattr(host_git, "_confined_start", begun)
    began = time.monotonic()
    with pytest.raises(host_git.GitError, match="is a named pipe") as said:
        if read == "each":
            list(changed.Contents(ws, confined=True).each([(blob, "sub/b.txt", False)]))
        else:
            with host_git.reading(ws, "cat-file", "--batch", asked=blob.encode(), confined=True, timeout=30) as out:
                out.read()
    assert at in str(said.value) and time.monotonic() - began < 20
    for _ in range(50):
        if not _left(ws):
            break
        time.sleep(0.1)
    assert not _left(ws)


# One whose output the caller takes its time with waits for the caller, not at the pipe that lies in the copy too.
def test_a_git_that_waits_for_its_reader_is_not_ended(ws):
    (ws / "long").write_bytes(os.urandom(3 << 20))
    blob = subprocess.run(["git", "-C", str(ws), "hash-object", "-w", "long"], check=True, capture_output=True,
                          text=True).stdout.strip()
    _pipe(ws, ".gitignore")
    with host_git.reading(ws, "cat-file", "blob", blob, confined=True) as out:
        first = out.read(1000)
        time.sleep(3)
        assert first + out.read() == (ws / "long").read_bytes()
    # (Left before its end: nothing is said of it, and nothing stays.)
    with host_git.reading(ws, "cat-file", "blob", blob, confined=True) as out:
        out.read(1)
    with pytest.raises(KeyError), host_git.reading(ws, "cat-file", "blob", blob, confined=True):
        raise KeyError
    assert not [t for t in threading.enumerate() if t.name == "git-reading"]


# git had made its lock when it came to the pipe: ended so that it takes that away, the same command works once the pipe is
# gone.
def test_the_next_try_works_when_the_pipe_is_gone(ws):
    who = {k: "t" for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
    tree = git_ops.Worktree(ws, "", git_ops.head(ws), ws / ".git")
    at = _pipe(ws, "sub/.gitattributes")
    with pytest.raises(host_git.GitError, match="named pipe"):
        git_ops.commit_all(worktree=tree, message="mine", env=who)
    assert not list((ws / ".git").rglob("*.lock"))
    os.unlink(at)
    assert git_ops.commit_all(worktree=tree, message="mine", env=who) == git_ops.head(ws) != tree.base_ref


# What the repository's settings send git to.
@pytest.mark.parametrize("key", ["include.path", "includeIf.gitdir:/**.path", "core.excludesFile", "core.attributesFile"])
@pytest.mark.parametrize("way", ["whole", "relative", "included"])
def test_a_pipe_a_config_names_is_named(ws, key, way):
    at = _pipe(ws, "sub/pipe")
    config = ws / ".git" / "config"
    if way == "included":
        config = ws / ".git" / "more"
        subprocess.run(["git", "-C", str(ws), "config", "include.path", "more"], check=True)
    value = at if way != "relative" else "../sub/pipe" if "nclude" in key else "sub/pipe"
    subprocess.run(["git", "config", "--file", str(config), key, value], check=True)
    began = time.monotonic()
    got = host_git.run_confined(ws, *STATUS)
    assert got.returncode == 128 and "pipe is a named pipe" in got.stderr and time.monotonic() - began < 30


# A git at work is let be, whatever pipes there are: one that it will read later or never, and one it does not know.
@pytest.mark.parametrize("rel", [".git/logs/mine", ".git/my.pipe", "sub/.gitlab.fifo"])
def test_a_git_at_work_is_not_ended(ws, monkeypatch, rel):
    monkeypatch.setattr(host_git, "LOOK_AFTER_S", 0.05)
    _pipe(ws, rel)
    (ws / ".gitattributes").write_text("*.txt filter=slow\n", encoding="utf-8")
    work = "i=0; while [ $i -lt 1000000 ]; do i=$((i+1)); done; cat" if "logs" in rel else "sleep 2; cat"
    subprocess.run(["git", "-C", str(ws), "config", "filter.slow.clean", f"sh -c '{work}'"], check=True)
    began = time.monotonic()
    got = host_git.run_confined(ws, *STATUS)
    assert got.returncode == 0 and " M a.txt" in got.stdout and time.monotonic() - began > 0.5


# A pipe git does not read (a program's own, among the files) stops nothing, however long git takes.
def test_another_pipe_is_left_alone(ws, monkeypatch):
    monkeypatch.setattr(host_git, "LOOK_AFTER_S", 0.01)
    _pipe(ws, "sub/pipe")
    (ws / ".gitattributes").write_text("*.txt filter=slow\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(ws), "config", "filter.slow.clean", "sh -c 'sleep 1; cat'"], check=True)
    got = host_git.run_confined(ws, *STATUS)
    assert got.returncode == 0 and " M a.txt" in got.stdout and host_git._pipe_at(ws, []) == ""
    with pytest.raises(subprocess.TimeoutExpired):
        host_git.run_confined(ws, "diff", timeout=0.3)
