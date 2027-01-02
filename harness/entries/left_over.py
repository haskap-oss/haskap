# harness/entries/left_over.py
# Purpose: Notes of what must be cleared away when a run is over (its folder on a machine, the files it holds a key in),
#   each kept while the run goes on and locked by its process: one whose lock is free is of a run that could not clear
#   up any more, as Haskap was killed or the machine did not answer, and the next one does it.
# Used by: harness.entries.remote, harness.entries.key_files, tests/entries/test_left_over.py.

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

from harness.runtime import file_lock

# How long an empty note is left alone (s): its run may be about to write it.
NEW = 60


def folder(kind: str) -> Path:
    from harness import paths

    return paths.state_dir() / "left-over" / kind


# One note, locked by this process until it is ``done`` or ``kept``.
class Note:

    def __init__(self, path: Path, fd: int, what: dict) -> None:
        self.path, self.what, self._fd = path, what, fd

    # What it says is cleared away.
    def done(self) -> None:
        if self._fd >= 0:
            if os.name == "nt":
                self.kept()
            with contextlib.suppress(OSError):
                self.path.unlink(missing_ok=True)
            self.kept()

    # It is not: the next one tries again.
    def kept(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    # Returns: The same note, its lock kept beyond the search (``gone``) that found it.
    def held(self) -> Note:
        fd, self._fd = self._fd, -1
        return Note(self.path, fd, self.what)


# Returns: The new note of ``what`` (plain data, never a key) among those of ``kind``. Errors: OSError.
def note(kind: str, what: dict) -> Note:
    top = folder(kind)
    file_lock.mkdir_private(top, parents=True, exist_ok=True)
    path = top / f"{uuid.uuid4().hex}.json"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        os.write(fd, json.dumps(what).encode())
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        raise
    return Note(path, fd, what)


# Yields: Each note of ``kind`` whose run is gone, locked by this process: ``done`` once it is cleared away; one left as it
#   is stays for the next time.
def gone(kind: str) -> Iterator[Note]:
    try:
        paths = sorted(folder(kind).glob("*.json"))
    except OSError:
        return
    for path in paths:
        try:
            fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | file_lock.NOFOLLOW)
        except OSError:
            continue
        one = Note(path, fd, {})
        try:
            file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
            is_ = os.fstat(fd)
            if is_.st_nlink == 0:
                continue
            try:
                one.what = json.loads(os.read(fd, 1 << 20))
            except ValueError:
                one.what = None
            if not isinstance(one.what, dict):
                if time.time() - is_.st_mtime > NEW:
                    one.done()
                continue
            yield one
        except OSError:
            continue
        finally:
            one.kept()
