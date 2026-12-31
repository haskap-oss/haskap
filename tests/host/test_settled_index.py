# tests/host/test_settled_index.py
# Purpose: Checks that git does not read every file of a run's new working copy again at each status (git_ops.settle_index),
#   and that it still sees every change made from the first step on, of the same length and with an old time too; the same
#   for a copy of that working copy (native/src/runtime/git_index.rs).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time

import pytest

from harness.host import cli
from harness.runtime import git_ops, plain_copy

TEXT = "one line of text\n" * 200


# Returns: What git says changed in ``ws``, in the words of a program that leaves the index alone.
def _status(ws) -> list[str]:
    return subprocess.run(["git", "-C", str(ws), "--no-optional-locks", "status", "--short"], check=True,
                          capture_output=True, text=True).stdout.splitlines()


# A repository of 2,500 files, and its working copy as a run makes it.
@pytest.fixture(scope="module")
def made(tmp_path_factory):
    top = tmp_path_factory.mktemp("settled")
    repo = top / "repo"
    repo.mkdir()
    for i in range(2500):
        (repo / f"t{i:04d}-a-name-as-long-as-many-in-a-project-are.txt").write_text(TEXT, encoding="utf-8")
    for args in (("init", "-q"), ("add", "-A"), ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def _copy(made, tmp_path):
    ws = tmp_path / "ws"
    cli.working_copy(made, ws)
    return ws


def test_git_trusts_the_index_of_a_new_copy(made, tmp_path):
    ws = _copy(made, tmp_path)
    index = ws / ".git" / "index"
    was, content = index.stat().st_mtime, index.read_bytes()
    git_ops.settle_index(ws)
    now = index.stat().st_mtime
    assert int(now) > int(was) and now <= time.time() and index.read_bytes() == content
    # (A file git reads again goes through its filter, which leaves a line for each.)
    (ws / ".git" / "info" / "attributes").write_text("*.txt filter=seen\n", encoding="utf-8")
    log = tmp_path / "seen"
    subprocess.run(["git", "-C", str(ws), "config", "filter.seen.clean", f"sh -c 'echo read >> {log}; cat'"], check=True)
    assert _status(ws) == [] and not log.exists()
    os.utime(min(ws.glob("t*.txt")))
    assert _status(ws) == [] and log.read_text(encoding="utf-8") == "read\n"


def test_every_change_after_that_is_seen(made, tmp_path):
    ws = _copy(made, tmp_path)
    files = sorted(ws.glob("t*.txt"))
    held = files[1].stat()
    git_ops.settle_index(ws)
    files[0].write_text(TEXT.replace("one", "two"), encoding="utf-8")                 # (As long as it was.)
    files[1].write_text(TEXT.replace("one", "two"), encoding="utf-8")
    os.utime(files[1], ns=(held.st_atime_ns, held.st_mtime_ns))                       # (With the time it had.)
    files[2].unlink()
    assert _status(ws) == [f" M {files[0].name}", f" M {files[1].name}", f" D {files[2].name}"]


def test_it_waits_only_for_many_files_and_only_for_a_part_of_a_second(tmp_path, monkeypatch):
    slept = []
    monkeypatch.setattr(git_ops.time, "sleep", slept.append)
    (tmp_path / ".git").mkdir()
    index = tmp_path / ".git" / "index"
    index.write_bytes(b"x" * 100)
    now = int(time.time()) + 0.3
    monkeypatch.setattr(git_ops.time, "time", lambda: now)
    for size, at, waits, moved in ((100, now, 0, False), (300_000, now, 1, True), (100, now - 5, 1, True),
                                   (300_000, now + 3600, 0, False)):
        slept.clear()
        index.write_bytes(b"x" * size)
        os.utime(index, (at, at))
        git_ops.settle_index(tmp_path)
        assert len(slept) == waits and all(0 <= s <= 1.05 for s in slept)
        assert (abs(index.stat().st_mtime - at) > 0.001) is moved or at == now
    git_ops.settle_index(tmp_path / "no-such-folder")


# A settled repository of many files (one in a folder, a link, a name longer than 128 bytes), its index of ``version``,
#   where git tells in the file returned which files it reads.
def _settled(tmp_path, version=2, many=1500):
    ws = tmp_path / "ws"
    (ws / "folder").mkdir(parents=True)
    for name in ("a.txt", "b.txt", "c.txt", "folder/d.txt", "folder/f.txt",
                 *(f"folder/{i:04d}{hashlib.sha512(b'%d' % i).hexdigest()}.txt" for i in range(many))):
        (ws / name).write_text(TEXT, encoding="utf-8")
    os.symlink("a.txt", ws / "link")
    log = tmp_path / "seen"
    for args in (("init", "-q"), ("add", "-A"), ("update-index", "--index-version", str(version)),
                 ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"),
                 ("config", "filter.seen.clean", f"sh -c 'echo read >> {log}; cat'")):
        subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True)
    at = time.time() - 60
    for f in ws.rglob("*.txt"):
        os.utime(f, (at, at))
    subprocess.run(["git", "-C", str(ws), "update-index", "--refresh"], check=True, capture_output=True)
    (ws / ".git" / "info").mkdir(exist_ok=True)
    (ws / ".git" / "info" / "attributes").write_text("*.txt filter=seen\n", encoding="utf-8")
    index = (ws / ".git" / "index").read_bytes()
    assert index[7] == version and (len(index) > 200_000) is (many > 1000)
    assert _status(ws) == [] and not log.exists()
    # (A file changed in the second its copying begins is left for git to read.)
    time.sleep(1.1 if many > 1000 else 0)
    return ws, log


# Copies ``ws`` to ``to`` as Haskap does for a step.
def _copied(ws, to, **how):
    began = time.time()
    plain_copy.copy_tree(ws, to, **how)
    plain_copy.settle_indexes([(ws, to, began)])


# Changes files in ``to``: as long as they were, one with the time it had.
def _changed(to, *names):
    was = (to / names[0]).stat()
    for name in names:
        (to / name).write_text(TEXT.replace("one", "two"), encoding="utf-8")
    os.utime(to / names[0], ns=(was.st_atime_ns, was.st_mtime_ns))


@pytest.mark.parametrize("version", (2, 4))
def test_git_trusts_the_index_of_a_copy_of_it_and_sees_every_change_there(tmp_path, version):
    ws, log = _settled(tmp_path, version)
    held = (ws / ".git" / "index").stat()
    to = tmp_path / "copy"
    _copied(ws, to)
    _changed(to, "a.txt", "folder/d.txt")                                             # (At once: in the same second.)
    (to / "b.txt").unlink()
    (to / "link").unlink()
    os.symlink("c.txt", to / "link")
    index = to / ".git" / "index"
    assert index.stat().st_mtime_ns == held.st_mtime_ns and index.stat().st_mode == held.st_mode
    assert not list((to / ".git").glob("index.*"))
    assert sorted(_status(to)) == [" D b.txt", " M a.txt", " M folder/d.txt", " M link"] and _status(ws) == []
    assert len(log.read_text(encoding="utf-8").splitlines()) <= 2
    subprocess.run(["git", "-C", str(to), "fsck", "--strict"], check=True, capture_output=True)


# (A small one is not worth the wait for the second to end: git reads its few files again.)
def test_the_copy_of_a_small_project_is_made_at_once_and_every_change_in_it_is_seen(tmp_path):
    ws, _ = _settled(tmp_path, many=5)
    to = tmp_path / "copy"
    _copied(ws, to)
    _changed(to, "a.txt")
    assert (to / ".git" / "index").read_bytes() == (ws / ".git" / "index").read_bytes()
    assert _status(to) == [" M a.txt"]


def test_what_changed_before_the_copy_is_seen_in_it(tmp_path):
    ws, _ = _settled(tmp_path)
    _changed(ws, "a.txt", "b.txt")
    to = tmp_path / "copy"
    _copied(ws, to, leave_out=["c.txt"])
    assert sorted(_status(to)) == [" D c.txt", " M a.txt", " M b.txt"]


# A file written in the second its index was, or after it: only its content tells git, in the copy as well.
def test_a_file_as_new_as_the_index_is_read_in_the_copy(tmp_path):
    ws, log = _settled(tmp_path)
    index = ws / ".git" / "index"
    at = time.time() - 30
    os.utime(ws / "a.txt", (at, at))
    subprocess.run(["git", "-C", str(ws), "update-index", "--refresh"], check=True, capture_output=True)
    log.unlink(missing_ok=True)
    os.utime(index, (at, at))
    to = tmp_path / "copy"
    _copied(ws, to)
    assert _status(to) == [] and log.read_text(encoding="utf-8") == "read\n"


# (What an agent could leave there: nothing is written through a link, and nothing it holds fails the copy.)
@pytest.mark.parametrize("how", ("link", "hard link", "cut off", "no index", "folder a link"))
def test_an_index_that_is_none_of_gits_own_is_left_as_it_is(tmp_path, how):
    ws, _ = _settled(tmp_path)
    index, other = ws / ".git" / "index", tmp_path / "other"
    data = index.read_bytes()
    if how == "folder a link":
        (ws / ".git").rename(other)
        os.symlink(other, ws / ".git")
        index = other / "index"
    elif how == "hard link":
        os.link(index, ws / ".git" / "second")
    elif how == "link":
        index.rename(other)
        os.symlink(other, index)
        index = other
    else:
        data = data[:210_000] if how == "cut off" else b"no index at all" * 20_000
        index.write_bytes(data)
    held = index.stat()
    to = tmp_path / "copy"
    _copied(ws, to)
    assert index.read_bytes() == data and index.stat().st_mtime_ns == held.st_mtime_ns
    assert (to / ".git").is_symlink() or (to / ".git" / "index").read_bytes() == data


# Files that an agent changes while they are copied, their old times put back and the change known to the index: whichever
# of the two the copy got, git tells what is in it.
def test_a_file_changed_while_it_is_copied_is_read_in_the_copy(tmp_path):
    ws, log = _settled(tmp_path)
    began, to = time.time(), tmp_path / "copy"
    _changed(ws, "a.txt")
    plain_copy.copy_tree(ws, to)
    (to / "a.txt").write_text(TEXT, encoding="utf-8")                                 # (As one copied before the change.)
    held = (ws / "a.txt").stat()
    os.utime(to / "a.txt", ns=(held.st_atime_ns, held.st_mtime_ns))
    subprocess.run(["git", "-C", str(ws), "add", "a.txt"], check=True, capture_output=True)
    (to / ".git" / "index").write_bytes((ws / ".git" / "index").read_bytes())
    os.utime(to / ".git" / "index", (time.time() + 5,) * 2)
    log.unlink(missing_ok=True)
    plain_copy.settle_indexes([(ws, to, began)])
    assert _status(to) == ["MM a.txt"] and log.read_text(encoding="utf-8") == "read\n"


def test_many_copies_wait_once(tmp_path):
    ws, log = _settled(tmp_path)
    made = []
    for i in range(4):
        made.append((ws, tmp_path / f"copy{i}", time.time()))
        plain_copy.copy_tree(ws, made[-1][1])
    began = time.monotonic()
    plain_copy.settle_indexes(made)
    assert time.monotonic() - began < 2.5
    assert all(_status(to) == [] for _, to, _ in made) and not log.exists()


def test_windows_is_left_alone(tmp_path, monkeypatch):
    index = tmp_path / ".git" / "index"
    index.parent.mkdir()
    index.write_bytes(b"x")
    os.utime(index, (1e9, 1e9))
    monkeypatch.setattr(sys, "platform", "win32")
    git_ops.settle_index(tmp_path)
    plain_copy.settle_indexes([(tmp_path, tmp_path, 0.0)])
    assert index.stat().st_mtime == 1e9
