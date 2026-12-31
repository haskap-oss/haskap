# tests/host/test_settled_index.py
# Purpose: Checks that git does not read every file of a run's new working copy again at each status (git_ops.settle_index),
#   and that it still sees every change made from the first step on, of the same length and with an old time too.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import subprocess
import time

import pytest

from harness.host import cli
from harness.runtime import git_ops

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
