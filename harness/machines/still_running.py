# harness/machines/still_running.py
# Purpose: In this computer's Linux VM, or on a saved machine run from Windows (harness.machines.vm_guest): whether
#   anything of a run is still at work, asked by the process that keeps what the run left once it is over. Haskap's broker
#   there is another process: when the connection breaks, or Haskap is killed, both learn of it in the same moment, and
#   what the run left may not be looked at, nor its folder given to another run, while its programs go on.
#   * The broker holds a file's lock for as long as it is there (held); whoever keeps what the run left takes it then, so
#     no broker of the run's starts any more (over).
#   * A program of the run's is one that has the run's own folder mounted in a mount namespace other than this process's.
#     Once seen it is followed by its number and when it started: the first process of a sandbox has let go of its mounts
#     while the kernel still ends the others, and is gone only after them.
# Used by: harness.machines.vm_guest, tests/machines/test_kept_in_the_guest.py. Linux.

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import signal
import time
from collections.abc import Iterator
from pathlib import Path

# For how many seconds the run's broker and its programs may take to end, then they are ended.
WAIT, EVERY = 90.0, 0.05


# Holds the run's lock ``at`` while the block runs: its broker is there. Errors: BlockingIOError once the run is over.
@contextlib.contextmanager
def held(at: Path) -> Iterator[None]:
    fd = os.open(at, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


# Takes the lock ``at`` for as long as this process is there, once no broker has it, or after WAIT all the same (it
#   hangs: what it started is then ended by none_in). Errors: OSError.
def over(at: Path) -> None:
    at.parent.mkdir(0o700, parents=True, exist_ok=True)
    fd = os.open(at, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    until = time.monotonic() + WAIT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() > until:
                return
        time.sleep(EVERY)


# Returns: When process ``pid`` started and the number of its parent, (0, 0) when it is no more.
def _born(pid: int) -> tuple[int, int]:
    try:
        words = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    except OSError:
        return 0, 0
    return (0, 0) if words[0] in (b"Z", b"X") else (int(words[19]), int(words[1]))


# Returns: {process: when it started} of those that have one of ``folders`` mounted for themselves; not this process's own.
def _with(folders: set[bytes]) -> dict[int, int]:
    me, mine, out, known = os.getpid(), os.readlink("/proc/self/ns/mnt"), {}, {}
    for pid in (int(n) for n in os.listdir("/proc") if n.isdigit()):
        try:
            space = os.readlink(f"/proc/{pid}/ns/mnt")
            if space != mine and space not in known:
                with open(f"/proc/{pid}/mountinfo", "rb") as f:
                    known[space] = any(row.split(b" ", 5)[4] in folders for row in f)
        except (OSError, IndexError):
            continue
        if space == mine or not known[space]:
            continue
        above, (start, parent) = pid, _born(pid)
        while parent > 1 and above != me:
            above, parent = parent, _born(parent)[1]
        if start and above != me and parent != me:
            out[pid] = start
    return out


# Waits until no program has a folder of ``folders`` (a run's own) mounted for itself any more; what is there after
#   WAIT is ended.
# Errors: OSError when it cannot be ended.
def none_in(folders) -> None:
    # (The kernel writes each of these in them as its number.)
    names = {re.sub(rb"[\\ \t\n]", lambda m: b"\\%03o" % m[0][0], os.fsencode(x))
             for p in folders for x in (os.path.abspath(p), os.path.realpath(p))}
    seen: dict[int, int] = {}
    until = time.monotonic() + WAIT
    while True:
        seen |= _with(names)
        seen = {pid: start for pid, start in seen.items() if _born(pid)[0] == start}
        if not seen:
            return
        if (late := time.monotonic() - until) > 0:
            for pid, start in seen.items():
                with contextlib.suppress(ProcessLookupError):
                    fd = os.pidfd_open(pid)
                    try:
                        if _born(pid)[0] == start:
                            signal.pidfd_send_signal(fd, signal.SIGKILL)
                    finally:
                        os.close(fd)
            if late > WAIT:
                raise OSError("its program is still running")
        time.sleep(EVERY)
