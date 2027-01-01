# tests/installation/test_hashed_programs.py
# Purpose: A large program Haskap checks against its pinned digest is hashed once for all the runs that start
#   it, and again as soon as its file is another one, a day has passed, or what was kept cannot be trusted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import os
import threading
import time

import pytest

from harness.runtime import toolchains

pytestmark = pytest.mark.skipif(os.name != "posix", reason="nothing is kept on Windows")


# A program large enough to be kept, written a while ago, and a state folder of its own; ``hashes`` counts how
# often it is read whole.
@pytest.fixture
def program(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(toolchains, "_KEPT_FROM_BYTES", 10)
    monkeypatch.setattr(toolchains, "_DIGESTS", {})
    path = tmp_path / "program"
    path.write_bytes(b"the published build")
    # (A file changed in the last two seconds is not kept: the clock is put ahead instead.)
    real, ahead, counted = time.time, [0.0], [0]
    monkeypatch.setattr(time, "time", lambda: real() + 100 + ahead[0])
    sha = hashlib.sha256

    def count(*a):
        counted[0] += 1
        return sha(*a)

    monkeypatch.setattr(hashlib, "sha256", count)
    return path, {"ahead": ahead, "hashes": counted}, tmp_path / "state" / toolchains.DIGESTS


# Returns: The digest as another process finds it.
def _afresh(path):
    toolchains._DIGESTS.clear()
    return toolchains.file_sha256(path)


def test_the_next_process_does_not_hash_it_again(program):
    path, seen, kept = program
    first = toolchains.file_sha256(path)
    assert first == hashlib.new("sha256", b"the published build").hexdigest()
    assert [_afresh(path), _afresh(path)] == [first, first] and seen["hashes"] == [1]
    assert kept.stat().st_mode & 0o777 == 0o600


# The change keeps the file's inode, size and time of writing: only the time of change tells.
def test_a_changed_program_is_hashed_again(program):
    path, seen, _ = program
    first, st = toolchains.file_sha256(path), path.stat()
    time.sleep(0.02)
    with open(path, "r+b") as f:
        f.write(b"THE")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    now = path.stat()
    assert (now.st_ino, now.st_size, now.st_mtime_ns) == (st.st_ino, st.st_size, st.st_mtime_ns)
    # In the process that hashed it, and in another.
    assert toolchains.file_sha256(path) != first and seen["hashes"] == [2]
    assert _afresh(path) == hashlib.new("sha256", b"THE published build").hexdigest()


def test_a_day_later_it_is_hashed_again(program):
    path, seen, _ = program
    toolchains.file_sha256(path)
    seen["ahead"][0] = 23 * 3600
    _afresh(path)
    assert seen["hashes"] == [1]
    seen["ahead"][0] = 25 * 3600
    _afresh(path)
    assert seen["hashes"] == [2]


# One written this moment could change again within the same tick of the clock.
def test_a_program_written_just_now_is_not_kept(program):
    path, seen, kept = program
    seen["ahead"][0] = -100
    toolchains.file_sha256(path)
    assert not kept.exists()


@pytest.mark.parametrize("spoil", ["text", "shape", "open", "link"])
def test_what_was_kept_and_cannot_be_trusted_is_not_used(program, tmp_path, spoil):
    path, seen, kept = program
    right = toolchains.file_sha256(path)
    doc = json.loads(kept.read_text())
    doc[str(path)][1] = "f" * 64
    kept.write_text(json.dumps(doc))
    if spoil == "text":
        kept.write_bytes(b"\0" * 40)
    elif spoil == "shape":
        kept.write_text('{"a": 1}')
    elif spoil == "open":
        kept.chmod(0o666)
    else:
        kept.rename(tmp_path / "elsewhere")
        kept.symlink_to(tmp_path / "elsewhere")
    assert _afresh(path) == right and seen["hashes"] == [2]


def test_a_state_folder_that_cannot_be_written_only_means_hashing_again(program, tmp_path):
    path, seen, _ = program
    (tmp_path / "state").write_text("a file where the folder should be")
    assert _afresh(path) == _afresh(path) and seen["hashes"] == [2]


# Hashed ahead of a run when it is due, for programs runs use: one that no run asked for since is left alone.
def test_a_program_runs_use_is_due_once_a_day(program):
    path, seen, kept = program
    first = toolchains.file_sha256(path)
    assert toolchains.due() == {}
    seen["ahead"][0] = 25 * 3600
    assert toolchains.due() == {path: path.stat().st_size}
    toolchains._DIGESTS.clear()
    assert toolchains.file_sha256(path, ahead=True) == first and seen["hashes"] == [2] and toolchains.due() == {}
    # No run wanted it that day: the next day it is not due, and a run hashes it itself.
    seen["ahead"][0] = 50 * 3600
    assert toolchains.due() == {}
    assert _afresh(path) == first and seen["hashes"] == [3]
    # One wanted it: due again a day after it was hashed.
    seen["ahead"][0] = 75 * 3600
    assert list(toolchains.due()) == [path]
    toolchains.file_sha256(path, ahead=True)
    assert [_afresh(path), _afresh(path)] == [first, first] and seen["hashes"] == [4]
    seen["ahead"][0] = 100 * 3600
    assert list(toolchains.due()) == [path]
    # Another file, and none: the run that starts it sees to it.
    path.write_bytes(b"another build")
    assert toolchains.due() == {}
    path.unlink()
    assert toolchains.due() == {} and kept.exists()


# What was kept before Haskap noted when a run asked is still good.
def test_what_an_older_haskap_kept_is_used(program):
    path, seen, kept = program
    toolchains.file_sha256(path)
    kept.write_text(json.dumps({name: row[:3] for name, row in json.loads(kept.read_text()).items()}))
    _afresh(path)
    assert seen["hashes"] == [1]
    seen["ahead"][0] = 25 * 3600
    assert list(toolchains.due()) == [path]


# A run that starts while the program is being hashed waits for that, and does not read it again.
def test_two_at_once_hash_it_once(program, monkeypatch):
    path, seen, kept = program
    with toolchains._alone(path):
        late = threading.Thread(target=toolchains.file_sha256, args=(path,))
        late.start()
        time.sleep(0.3)
        assert late.is_alive() and seen["hashes"] == [0]
        row = toolchains._hashed(path, True, True)
        toolchains._DIGESTS.clear()
    late.join(10)
    assert seen["hashes"] == [1] and toolchains._DIGESTS[str(path)][:3] == row[:3]
    assert json.loads(kept.read_text())[str(path)][3] >= row[2]
    # One that hangs is not waited for for ever.
    monkeypatch.setattr(toolchains, "_WAIT_SECONDS", 0.2)
    seen["ahead"][0] = 25 * 3600
    with toolchains._alone(path):
        assert _afresh(path) == row[1] and seen["hashes"] == [2]


# A program that was changed is found out also when it was hashed ahead.
def test_a_change_found_ahead_is_what_the_run_is_told(program):
    path, seen, _ = program
    first = toolchains.file_sha256(path)
    path.write_bytes(b"THE published build")
    changed = toolchains.file_sha256(path, ahead=True)
    assert _afresh(path) == changed != first and seen["hashes"] == [2]


# The computer was switched on since it was hashed: nothing of it is in memory, so it is hashed ahead then too. A run does
# not wait for that: what is known is still good.
def test_a_program_is_due_once_the_computer_was_switched_on_again(program, monkeypatch):
    path, seen, kept = program
    first = toolchains.file_sha256(path)
    monkeypatch.setattr(toolchains, "_boot", lambda: "the next start")
    assert list(toolchains.due()) == [path]
    assert _afresh(path) == first and seen["hashes"] == [1]
    assert toolchains.file_sha256(path, ahead=True) == first and seen["hashes"] == [2] and toolchains.due() == {}
    assert _afresh(path) == first and seen["hashes"] == [2]
    assert json.loads(kept.read_text())[str(path)][4] == "the next start" and toolchains.due() == {}
    # Where the system does not say when it was switched on, only the day counts.
    monkeypatch.setattr(toolchains, "_boot", lambda: "")
    assert toolchains.due() == {}
