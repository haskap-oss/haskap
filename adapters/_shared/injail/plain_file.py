# adapters/_shared/injail/plain_file.py
# Purpose: Reads a file of a folder that an agent or a run can write (the project, a tool's home), where one may
#   have left a pipe or a device under that name (neither is waited for: opened as any file, a pipe nobody writes
#   to never opens), or a link to a file of the person's outside that folder, or be swapping it for one right now:
#   which file it is, is asked of the open file itself.
# Used by: the adapters, for what they read of a project (adapters/_shared/claude_project.py, gemini_family.py,
#   the own_runs.py of the agents, ...); injail/copilot_plugins.py and project_config.py. (A copy of files:
#   harness/runtime/plain_copy.py.) Standard library only (it runs on the jail's /usr/bin/python3, beside the
#   other in-jail helpers).

from __future__ import annotations

import errno
import os
import stat
import sys


# Returns: Where the file open as ``fd`` is, no link in the path; ``path`` is what it was opened by.
# Errors: OSError when the system does not tell.
def _place(fd: int, path) -> str:
    if sys.platform == "linux" and os.path.isdir("/proc/self/fd"):
        return os.readlink(f"/proc/self/fd/{fd}")
    if sys.platform == "darwin":
        import fcntl

        return os.fsdecode(fcntl.fcntl(fd, 50, bytes(1024)).split(b"\0")[0])  # F_GETPATH
    real = os.path.realpath(path)
    if not os.path.samestat(os.stat(real), os.fstat(fd)):
        raise OSError(errno.EAGAIN, "it changed as it was opened", str(path))
    return real


# Returns: Whether the file open as ``fd`` by ``path`` is truly in folder ``within`` (or one of several, a tuple).
def _is_in(fd: int, path, within) -> bool:
    at = os.path.normcase(_place(fd, path))
    return any(at.startswith(os.path.normcase(os.path.join(os.path.realpath(top), "")))
               for top in (within if isinstance(within, tuple) else (within,)))


# Returns: Whether ``path`` leads out of the folder ``within`` by a link, its own or one on the way to it. (What is
#   read is asked again as it is opened: read_bytes.)
def leads_out(path, within) -> bool:
    try:
        top, real = (os.path.normcase(os.path.realpath(p)) for p in (within, path))
    except OSError:
        return True      # (A folder on the way is being swapped for a link, or back, right now.)
    return real != top and not real.startswith(os.path.join(top, ""))


# Returns: The bytes of the plain file at ``path``: at most ``most`` of them (-1: all). ``within``: the folder it
#   must truly be in, or a tuple of folders; a link inside that folder is followed. Without it a link is refused.
# Errors: OSError when it cannot be read; one that says so when it is no plain file (ENXIO) or not in there (ELOOP).
def read_bytes(path, within=None, most: int = -1) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
                 | getattr(os, "O_BINARY", 0) | (getattr(os, "O_NOFOLLOW", 0) if within is None else 0))
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.ENXIO, "it is a pipe or a device, not a file", str(path))
        if within is not None and not _is_in(fd, path, within):
            raise OSError(errno.ELOOP, "it is a link that leads out of its folder", str(path))
        return f.read(most)


# Returns: The text of the plain file at ``path``, as Path.read_text gives it; ``within``: as read_bytes'.
# Errors: read_bytes'; UnicodeDecodeError.
def read_text(path, encoding: str = "utf-8", errors: str = "strict", within=None) -> str:
    return read_bytes(path, within).decode(encoding, errors).replace("\r\n", "\n").replace("\r", "\n")
