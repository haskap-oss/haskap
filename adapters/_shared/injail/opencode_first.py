# adapters/_shared/injail/opencode_first.py
# Purpose: Has OpenCode make its database before the OpenCode of a run starts, where it is not made yet or another
#   OpenCode made it: one at a time. Two that start at the same moment on a new data folder both make its tables, and
#   the one that comes second ends before its first message ("Standalone server exited before reporting readiness":
#   in its log "table `account_state` already exists"); so would two after an update that changes the tables.
#   Usage: opencode_first.py PROGRAM (OpenCode's own), in the environment OpenCode starts in, in the run's jail. It
#   says nothing and ends with 0 whatever happens: what keeps OpenCode from starting, OpenCode itself says.
# Used by: adapters/opencode_adapter/runner.py, adapters/_shared/host_agents.py (before each OpenCode).
#   Standard library only.

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

# Which OpenCode made the database that is there (_made), in its data folder; locked while one makes it.
NOTE = "haskap-first"
# How long it takes at most (seconds): a program of another run could hold the lock as long as it likes.
LONGEST = 60


# Returns: What is noted of database ``db`` that ``program`` has made: both by what they are now; "" without one.
def _made(program: str, db: Path) -> str:
    try:
        is_, of = os.stat(program), os.stat(db)
    except OSError:
        return ""
    return f"{is_.st_size} {is_.st_mtime_ns} {of.st_dev} {of.st_ino}"


# Returns: Whether the file open as ``fd`` is locked for this process, before the time ``until``.
def _is_locked(fd: int, until: float) -> bool:
    while True:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                # (A byte no note reaches: Windows keeps others from reading one that is locked.)
                os.lseek(fd, 4096, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            if time.monotonic() > until:
                return False
            time.sleep(0.05)


def main(program: str) -> None:
    until = time.monotonic() + LONGEST
    data = Path(os.environ["XDG_DATA_HOME"], "opencode")
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = data / "opencode.db"
    fd = os.open(data / NOTE, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    try:
        if not _is_locked(fd, until):
            return
        os.lseek(fd, 0, os.SEEK_SET)
        if (made := _made(program, db)) and os.read(fd, 4096) == made.encode():
            return
        # (The cheapest command of it that opens the database; with no settings, plugins or project, and a server of its
        # own that ends with it.)
        with tempfile.TemporaryDirectory(prefix="haskap-first-", ignore_cleanup_errors=True) as none:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENCODE_CONFIG", "BUN_"))}
            env.update({k: none for k in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")})
            done = subprocess.run([program, "session", "list", "--standalone"], env=env, cwd=none, check=False,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=max(1.0, until - time.monotonic()))
        if done.returncode == 0 and (made := _made(program, db)):
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, made.encode())
    finally:
        os.close(fd)


if __name__ == "__main__":
    with contextlib.suppress(OSError, KeyError, IndexError, subprocess.SubprocessError):
        main(sys.argv[1])
