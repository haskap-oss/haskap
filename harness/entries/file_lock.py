# harness/entries/file_lock.py
# Purpose: One exclusive lock on a lock file, held across processes (an flock) and
#   across threads of this process, and re-entrant for the thread that holds it: the
#   installation code takes the same lock again on its way down (a data file's store
#   lock, then the download's), and a plain flock on a second descriptor would wait
#   on itself for ever.
# Used by: harness.entries.install (an entry's, a download's and an optional set's
#   lock), harness.entries.upstream (a pinned source's restore lock).

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from pathlib import Path

# The cross-process lock itself: an flock, on Windows LockFileEx on one byte past any
# file's end, waiting as long as it takes (harness.runtime.file_lock.flock), the same
# lock every other Haskap lock file takes there.
from harness.runtime import file_lock as _runtime_lock


# One lock file's state in this process: the thread holding it, how deep, the
# descriptor the flock is on, and the lock other threads of this process wait on.
class _Held:
    def __init__(self) -> None:
        self.wait = threading.Lock()
        self.owner: int | None = None
        self.depth = 0
        self.fd: int | None = None


# Every lock file this process has taken, by its resolved path. Kept for the life of
# the process: a lock file is one per entry, download or set, and dropping the state
# while another thread waits on it would let a third thread build a second state for
# the same file and queue on the flock in the wrong order.
_HELD: dict[Path, _Held] = {}
_HELD_GUARD = threading.Lock()


# Holds the exclusive lock on ``path`` (created 0600, never through a link; its folder
# made first) until the block ends. Another process holding it, or another thread of
# this one, waits; the thread holding it may take it again, and it is released when
# its outermost block ends. A process that dies holding it releases it with its
# descriptor, so a killed install never leaves a lock behind.
# Errors: OSError when the lock file cannot be made or locked (a link where it goes).
@contextmanager
def held(path: Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = path.resolve()
    with _HELD_GUARD:
        state = _HELD.setdefault(key, _Held())
    me = threading.get_ident()
    if state.owner == me:
        state.depth += 1
        try:
            yield
        finally:
            state.depth -= 1
        return
    state.wait.acquire()
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | _runtime_lock.NOFOLLOW, 0o600)
        try:
            _runtime_lock.flock(fd, _runtime_lock.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        state.owner, state.depth, state.fd = me, 1, fd
        try:
            yield
        finally:
            state.owner, state.depth, state.fd = None, 0, None
            os.close(fd)
    finally:
        state.wait.release()
