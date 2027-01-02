# tests/entries/test_git_here.py
# Purpose: A project under Git that changed here while a run worked on a copy of it on another machine, or in this computer's
#   Linux VM, and made commits there: what Git says of it here is what both did, and nobody's commit or staged file is lost
#   (harness/platform/shared/native/src/entries/git_sides.rs).
# Used by: pytest

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from harness.entries import remote
from tests.entries.test_changed_here import _now, _put, place  # noqa: F401

GIT = ("git", "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "core.fsmonitor=false")
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="no git here")


def git(at: Path, *words: str) -> str:
    return subprocess.run([*GIT, *words], cwd=at, check=True, capture_output=True, text=True).stdout.rstrip()


# A project with one commit, and the two links and the folder of test_links_turned's place left out of it.
@pytest.fixture
def project(place):  # noqa: F811
    git(place.here, "init", "-q", "-b", "main")
    _put(place.here, {"m": "one\n", "keep": "one\n", "more/n": "one\n", ".gitignore": "data\nd\n"})
    git(place.here, "add", ".")
    git(place.here, "commit", "-qm", "start")
    time.sleep(0.02)
    return place


def commits(at: Path, files: dict[str, str | None], name: str = "the run's") -> None:
    _put(at, files)
    git(at, "add", "-A", *files)
    git(at, "commit", "-qm", name)


# What is ``said``, but that the run had not what the project's own link leads to.
def more(said: str) -> str:
    return said if "data" not in said else said[:said.index("What these links of the project")].strip()


# Git here: the names of the commits the project is at, and what is staged or changed.
def says(here: Path) -> tuple[list[str], list[str]]:
    subprocess.run([*GIT, "fsck", "--strict"], cwd=here, check=True, capture_output=True)
    return git(here, "log", "--format=%s").splitlines(), git(here, "status", "--porcelain").splitlines()


def looks(here: Path) -> None:
    os.utime(here / "keep", (1, 1))
    git(here, "status")


# An editor's "git status" writes the index anew: the run's commit is there as if it had been made here.
def test_a_status_here_undoes_no_commit_of_the_run(project):
    said = project.run(lambda there: commits(there, {"m": "two\n", "new": "new\n", "more/n": None}), looks)
    assert says(project.here) == (["the run's", "start"], []) and more(said) == ""
    assert _now(project)[1] == {}


# The same when it is done at the moment the copy is put back.
def test_a_status_as_it_comes_back(project, monkeypatch):
    put_back, done = remote._PLACES.put_back, []

    class Places:
        def __getattr__(self, name):
            return getattr(remote._PLACES_WAS, name)

        def put_back(self, *args):
            looks(project.here)
            done.append(1)
            return put_back(*args)

    monkeypatch.setattr(remote, "_PLACES_WAS", remote._PLACES, raising=False)
    monkeypatch.setattr(remote, "_PLACES", Places())
    said = project.run(lambda there: commits(there, {"m": "two\n"}), looks)
    assert says(project.here) == (["the run's", "start"], []) and more(said) == "" and done


# What was staged here stays staged, on the run's commit; of a file that the run changed too it is said.
def test_what_was_staged_here_stays_staged(project):
    def here(at: Path) -> None:
        _put(at, {"tool": "tool\n", "keep": "staged\n", "m": "mine\n"})
        git(at, "add", "tool", "keep", "m")
        git(at, "rm", "-q", "--cached", "more/n")
        _put(at, {"keep": "and more\n"})

    said = project.run(lambda there: commits(there, {"m": "two\n", "new": "new\n"}), here)
    assert says(project.here) == (["the run's", "start"], ["MM keep", " M m", "D  more/n", "A  tool", "?? more/"])
    assert git(project.here, "show", ":keep") == "staged"
    assert "staged with Git" in said and ": m." in said
    here_now, kept = _now(project)
    assert here_now["m"] == "mine\n" and kept == {"m": "two\n"}


# Only staged there, or nothing but that on both sides.
def test_staged_on_both_sides(project):
    def stages(name: str):
        def go(at: Path) -> None:
            _put(at, {name: name})
            git(at, "add", name)
        return go

    project.run(stages("theirs"), looks)
    assert says(project.here)[1] == ["A  theirs"]
    project.run(stages("more-theirs"), stages("mine"))
    assert says(project.here) == (["start"], ["A  mine", "A  theirs", "?? more-theirs"])


# Commits on both sides: the project stays at the one made here, and the run's has a name, which a clean-up of Git's keeps.
def test_commits_on_both_sides(project):
    said = project.run(lambda there: commits(there, {"m": "two\n", "new": "new\n"}),
                       lambda here: commits(here, {"tool": "tool\n"}, "here"))
    at = project.here
    log, status = says(at)
    assert log == ["here", "start"] and status == [" M m", "?? new"]
    [name] = git(at, "for-each-ref", "--format=%(refname)", "refs/haskap").splitlines()
    assert name.startswith("refs/haskap/main-") and name in said and "can be merged" in said
    git(at, "-c", "gc.reflogExpire=now", "-c", "gc.reflogExpireUnreachable=now", "gc", "-q", "--prune=now")
    git(at, "stash", "-u")
    git(at, "merge", "-q", "--no-edit", name)
    assert set(says(at)[0]) >= {"here", "the run's"} and (at / "new").read_text() == "new\n"


# A commit here, while the run goes to a branch of its own, or to no branch: the project stays on its branch, whole.
@pytest.mark.parametrize("how", [("-b", "its"), ("--detach",)])
def test_a_commit_here_and_another_branch_there(project, how):
    def there(at: Path) -> None:
        git(at, "checkout", "-q", *how)
        commits(at, {"new": "new\n"})

    said = project.run(there, lambda here: commits(here, {"tool": "tool\n"}, "here"))
    at = project.here
    assert git(at, "branch", "--show-current") == "main" and says(at) == (["here", "start"], ["?? new"])
    name = "its" if how[0] == "-b" else git(at, "for-each-ref", "--format=%(refname)", "refs/haskap")
    assert git(at, "log", "--format=%s", name).splitlines() == ["the run's", "start"]
    assert ("refs/haskap/" in said) == (how[0] != "-b")


# The other way round: another branch here, a commit on the first one there.
def test_another_branch_here_and_a_commit_there(project):
    def here(at: Path) -> None:
        git(at, "checkout", "-q", "-b", "its")
        commits(at, {"tool": "tool\n"}, "here")

    project.run(lambda there: commits(there, {"new": "new\n"}), here)
    at = project.here
    assert git(at, "branch", "--show-current") == "its" and says(at) == (["here", "start"], ["?? new"])
    assert git(at, "log", "--format=%s", "main").splitlines() == ["the run's", "start"]


# Git's clean-up puts all branches in one file, here or there, while the other side makes commits.
@pytest.mark.parametrize("side", ["here", "there", "there, and a branch here"])
def test_a_clean_up_on_one_side(project, side):
    def there(at: Path) -> None:
        commits(at, {"m": "two\n"})
        git(at, "branch", "its")
        if side != "here":
            git(at, "gc", "-q")

    def here(at: Path) -> None:
        if side == "here":
            git(at, "gc", "-q")
        elif side == "there":
            commits(at, {"tool": "tool\n"}, "here")
        else:
            git(at, "branch", "mine")
            git(at, "pack-refs", "--all")

    said, at = project.run(there, here), project.here
    log, status = says(at)
    if side == "there":
        assert log == ["here", "start"] and status == [" M m"] and "refs/haskap/main-" in said
    else:
        assert (log, status) == (["the run's", "start"], [])
    assert git(at, "log", "--format=%s", "its").splitlines() == ["the run's", "start"]
    if side == "there, and a branch here":
        assert git(at, "log", "--format=%s", "mine") == "start"


# A second working copy of the project in it, and a submodule's folder of Git's, each with an index of its own.
def test_a_worktree_and_a_submodule_in_it(project, tmp_path):
    at, other = project.here, tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    commits(other, {"s": "one\n"}, "sub")
    git(at, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(other), "sub")
    git(at, "commit", "-qm", "with it")
    _put(at, {".git/info/exclude": "wt\n"})
    git(at, "worktree", "add", "-q", "--relative-paths", "-b", "its", "wt")
    time.sleep(0.02)

    def there(run: Path) -> None:
        commits(run / "wt", {"w": "w\n"})
        commits(run / "sub", {"s": "two\n"})

    def here(run: Path) -> None:
        for folder, name in (("wt", "keep"), ("sub", "s")):
            os.utime(run / folder / name, (1, 1))
            git(run / folder, "status")

    assert more(project.run(there, here)) == ""
    assert says(at / "wt") == (["the run's", "with it", "start"], []) and says(at / "sub") == (["the run's", "sub"], [])
    assert says(at) == (["with it", "start"], [" M sub"])


# An index that is cut off, is none, or shares with another file is no reason to fail: what is here stays.
@pytest.mark.parametrize("what", [b"", b"DIRC", b"DIRC\0\0\0\2\xff\xff\xff\xff" + bytes(20), b"DIRC\0\0\0\4\0\0\0\1" + b"\xff" * 90 + bytes(20)])
def test_an_index_that_is_none(project, what):
    index = (project.here / ".git" / "index").read_bytes()
    said = project.run(lambda there: (there / ".git" / "index").write_bytes(what), looks)
    assert (project.here / ".git" / "index").read_bytes()[12:] and says(project.here) == (["start"], []) and "index" in said
    (project.here / ".git" / "index").write_bytes(index)


# The names of branches are the run's to write: one that Git gives to none makes no file, in the project or beside it.
@pytest.mark.parametrize("name", ["../../escaped", "../../../../escaped", "refs/heads/../../../../escaped", "hooks/escaped", "config",
                                  "refs/heads/escaped.lock", "refs//escaped", "refs/heads/.escaped", "refs/heads/a\\escaped",
                                  "/escaped", "refs/heads/escaped\x01"])
def test_a_branch_with_a_name_that_is_a_way_out(project, name):
    def there(at: Path) -> None:
        commits(at, {"m": "two\n"})
        git(at, "branch", "its")
        git(at, "pack-refs", "--all")
        with open(at / ".git" / "packed-refs", "a", encoding="utf-8") as f:
            f.write(f"{git(at, 'rev-parse', 'HEAD')} {name}\n")

    def here(at: Path) -> None:
        git(at, "branch", "mine")
        git(at, "pack-refs", "--all")

    at, top = project.here, project.here.parent
    config, hooks = (at / ".git" / "config").read_bytes(), sorted((at / ".git" / "hooks").iterdir())
    project.run(there, here)
    assert not [p for p in top.rglob("*escaped*") if "there" not in p.parts] and not [p for p in top.parent.glob("*escaped*")]
    assert (at / ".git" / "config").read_bytes() == config and sorted((at / ".git" / "hooks").iterdir()) == hooks
    assert says(at) == (["the run's", "start"], []) and git(at, "log", "--format=%s", "its").splitlines() == ["the run's", "start"]


# Empty folders of branches that are gone are in the way of no branch; a file there stops what came back, which is kept.
def test_what_is_in_the_way_of_a_branch(project):
    def there(at: Path) -> None:
        git(at, "branch", "a")
        commits(at, {"m": "two\n"})
        git(at, "branch", "b")
        git(at, "pack-refs", "--all")
        (at / ".git/refs/heads/b/c/d").mkdir(parents=True)

    project.run(there, lambda at: (git(at, "branch", "mine"), git(at, "pack-refs", "--all")))
    assert git(project.here, "log", "--format=%s", "b").splitlines() == ["the run's", "start"]


# Git can keep a part of what is staged in another file, which is not read here: the person is told, with what to do.
@pytest.mark.parametrize("side", ["here", "there"])
def test_an_index_in_two_files_is_said(project, side):
    def splits(at: Path) -> None:
        git(at, "update-index", "--split-index")

    def there(at: Path) -> None:
        commits(at, {"m": "two\n"})
        if side == "there":
            splits(at)

    said, at = project.run(there, splits if side == "here" else looks), project.here
    assert 'Run "git reset" first' in said and ": .git." in said
    git(at, "reset", "-q")
    assert says(at) == (["the run's", "start"], [])


# What is staged here is for no other's eyes where it was not before.
def test_an_index_keeps_who_may_read_it(project):
    def here(at: Path) -> None:
        _put(at, {"tool": "tool\n"})
        git(at, "add", "tool")
        (at / ".git" / "index").chmod(0o600)

    project.run(lambda at: commits(at, {"m": "two\n"}), here)
    assert (project.here / ".git" / "index").stat().st_mode & 0o777 == 0o600        # (Git's own status makes it anew.)
    assert says(project.here)[1] == ["A  tool"]


# Changed on one side and taken away on the other: it is there, and said.
def test_gone_on_one_side_is_said(place):  # noqa: F811
    _put(place.here, {"a": "a", "b": "b", "c": "c"})
    said = place.run(lambda there: _put(there, {"a": None, "z": "a", "b": "theirs"}),
                     lambda here: _put(here, {"a": "mine", "b": None}))
    here, kept = _now(place)
    assert {k: here.get(k) for k in "abcz"} == {"a": "mine", "b": "theirs", "c": "c", "z": "a"} and kept == {}
    assert "They stay as they are here: a." in said and "They are here again, as the run left them: b." in said
