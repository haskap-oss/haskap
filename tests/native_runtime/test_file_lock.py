# tests/native_runtime/test_file_lock.py
# Purpose: harness.runtime.file_lock behaves as flock on every platform: an exclusive lock
#   keeps another process out (blocking waits, LOCK_NB raises BlockingIOError), shared locks
#   coexist, LOCK_UN and closing release it, a second lock converts the first, and the lock is
#   advisory: another process still reads and writes the locked file (on Windows the lock is
#   on a byte past any file's end, never on the data).
# Used by: pytest (scripts/run_tests.py collects it). Runs on Linux, macOS and Windows.

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import file_lock

ROOT = Path(__file__).resolve().parents[2]

# A second process: tries the lock ``op`` on the file, reads and appends to it, and reports.
OTHER = r"""
import sys
sys.path.insert(0, sys.argv[1])
from harness.runtime import file_lock
path, op = sys.argv[2], int(sys.argv[3])
with open(path, "a+b") as f:
    f.seek(0)
    data = f.read()
    f.write(b"+")
    f.flush()
    try:
        file_lock.flock(f, op)
        print("locked", data.decode())
    except BlockingIOError:
        print("busy", data.decode())
"""


def other(path: Path, op: int, timeout: float = 30) -> str:
    got = subprocess.run([sys.executable, "-c", OTHER, str(ROOT), str(path), str(op)],
                         capture_output=True, text=True, timeout=timeout, check=True)
    return got.stdout.strip()


def test_exclusive_keeps_another_process_out_but_not_its_reads(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"data")
    with open(path, "rb") as f:
        file_lock.flock(f.fileno(), file_lock.LOCK_EX)
        # The other process reads and appends while the lock is held: advisory, as flock.
        assert other(path, file_lock.LOCK_EX | file_lock.LOCK_NB) == "busy data"
        assert other(path, file_lock.LOCK_SH | file_lock.LOCK_NB) == "busy data+"
        file_lock.flock(f.fileno(), file_lock.LOCK_UN)
        assert other(path, file_lock.LOCK_EX | file_lock.LOCK_NB) == "locked data++"
    assert path.read_bytes() == b"data+++"


def test_shared_locks_coexist_and_a_lock_converts(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"")
    with open(path, "rb") as f:
        file_lock.flock(f, file_lock.LOCK_SH)
        assert other(path, file_lock.LOCK_SH | file_lock.LOCK_NB).startswith("locked")
        assert other(path, file_lock.LOCK_EX | file_lock.LOCK_NB).startswith("busy")
        file_lock.flock(f, file_lock.LOCK_EX)          # converted, never deadlocked
        file_lock.flock(f, file_lock.LOCK_EX)          # again: still one lock
        assert other(path, file_lock.LOCK_SH | file_lock.LOCK_NB).startswith("busy")
    # Closing the file released it.
    assert other(path, file_lock.LOCK_EX | file_lock.LOCK_NB).startswith("locked")


def test_a_blocking_lock_waits_for_the_holder(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"")
    hold = ("import sys, time; sys.path.insert(0, sys.argv[1]); from harness.runtime import "
            "file_lock; f = open(sys.argv[2], 'rb'); file_lock.flock(f, file_lock.LOCK_EX); "
            "print('held', flush=True); time.sleep(1.5)")
    holder = subprocess.Popen([sys.executable, "-c", hold, str(ROOT), str(path)],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        start = time.monotonic()
        with open(path, "rb") as f:
            file_lock.flock(f, file_lock.LOCK_EX)
            assert time.monotonic() - start > 0.5
    finally:
        holder.wait(30)


def test_unlocking_what_is_not_locked_and_bad_operations(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"")
    fd = os.open(path, os.O_RDWR)
    try:
        file_lock.flock(fd, file_lock.LOCK_UN)
        if sys.platform == "win32":
            with pytest.raises(ValueError):
                file_lock.flock(fd, file_lock.LOCK_NB)
    finally:
        os.close(fd)


# pread reads at an offset without moving the descriptor's position, as os.pread does; past
# the end it gives what is there, at the end nothing.
def test_pread_reads_at_an_offset_and_leaves_the_position(tmp_path):
    import os

    path = tmp_path / "data.bin"
    path.write_bytes(b"0123456789")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        os.lseek(fd, 2, os.SEEK_SET)
        assert file_lock.pread(fd, 3, 5) == b"567"
        assert os.lseek(fd, 0, os.SEEK_CUR) == 2
        assert file_lock.pread(fd, 8, 7) == b"789"
        assert file_lock.pread(fd, 4, 10) == b""
    finally:
        os.close(fd)


# disk_bytes is the allocated blocks where a stat reports them, else (Windows) the size.
def test_disk_bytes_is_blocks_or_size():
    from types import SimpleNamespace

    assert file_lock.disk_bytes(SimpleNamespace(st_size=10, st_blocks=8)) == 4096
    assert file_lock.disk_bytes(SimpleNamespace(st_size=10)) == 10


def test_a_file_replaced_over_and_over_is_always_read_whole(tmp_path):
    import json
    import threading

    # One thread writes a JSON file atomically (a temporary file renamed over it) again and
    # again while another reads it: on Windows a read at the instant of a rename, or a rename
    # while it is being read, is refused for that moment (both are tried again), and neither
    # side ever sees an error or half a file.
    path = tmp_path / "doc.json"
    path.write_text(json.dumps({"n": 0, "pad": "x" * 4096}), encoding="utf-8")
    errors: list[BaseException] = []
    done = threading.Event()

    def write():
        try:
            for n in range(1, 301):
                tmp = tmp_path / f".tmp-{n}"
                tmp.write_text(json.dumps({"n": n, "pad": "x" * 4096}), encoding="utf-8")
                file_lock.replace(tmp, path)
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)
        finally:
            done.set()

    seen = []
    writer = threading.Thread(target=write)
    writer.start()
    try:
        while not done.is_set():
            seen.append(json.loads(file_lock.read_text(path, encoding="utf-8"))["n"])
            assert file_lock.read_bytes(path).startswith(b'{"n": ')
    finally:
        writer.join()
    assert not errors and seen == sorted(seen)
    assert json.loads(file_lock.read_text(path))["n"] == 300


# Checks that a private folder is made as asked: owner-only by mode off Windows; on Windows
# without a mode, so it inherits its folder's access list (a sandbox's grant on its home too).
def test_a_private_folder_is_owner_only_or_inherits_on_windows(tmp_path):
    here = tmp_path / "a" / "b"
    with pytest.raises(FileNotFoundError):
        file_lock.mkdir_private(here)
    file_lock.mkdir_private(here, parents=True)
    file_lock.mkdir_private(here, parents=True, exist_ok=True)
    with pytest.raises(FileExistsError):
        file_lock.mkdir_private(here)
    if sys.platform == "win32":
        plain = tmp_path / "a" / "plain"
        plain.mkdir()

        # The folder's access list as icacls prints it, its own name left out.
        def entries(path):
            out = subprocess.run(["icacls", str(path)], check=False, capture_output=True,
                                 text=True).stdout
            return [line.strip() for line in out.replace(str(path), "", 1).splitlines()]

        assert entries(here) == entries(plain), "the same list as a folder made without a mode"
    else:
        assert here.stat().st_mode & 0o777 == 0o700
