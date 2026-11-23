# harness/runtime/file_lock.py
# Purpose: One advisory lock on an open file descriptor, the same call on Linux/macOS (flock)
#   and Windows (msvcrt.locking on the first byte), so the claim and copy-lock code does not
#   import fcntl, which Windows does not have.
# Used by: harness.runtime.claims, harness.runtime.repo_copy.

from __future__ import annotations

import os
import sys

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

EX, SH, UN = "ex", "sh", "un"

# open() flags that Windows lacks are 0 there; O_BINARY (0 on POSIX) keeps os.open from
# translating line ends in the files these flags are used on.
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
NONBLOCK = getattr(os, "O_NONBLOCK", 0)
CLOEXEC = getattr(os, "O_CLOEXEC", 0)


# Takes (or, for "un", releases) the lock on fd without waiting. Windows has no shared lock on
# a byte range through msvcrt, so "sh" there is taken as exclusive (a stricter answer).
# Errors: BlockingIOError when another holder has it; other OSError as flock / locking.
def flock(fd: int, mode: str) -> None:
    if sys.platform != "win32":
        op = {EX: fcntl.LOCK_EX, SH: fcntl.LOCK_SH, UN: fcntl.LOCK_UN}[mode]
        fcntl.flock(fd, op | (0 if mode == UN else fcntl.LOCK_NB))
        return
    pos = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        if mode == UN:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError as e:
        if mode != UN and e.errno in (13, 36):     # EACCES / EDEADLK: held by someone else
            raise BlockingIOError(e.errno, "locked by another process") from None
        raise
    finally:
        os.lseek(fd, pos, os.SEEK_SET)
