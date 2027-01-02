# harness/runtime/container_mount.py
# Purpose: Mounts a container's files, its image with its own layer over it, once for as long as the container is
#   there, so that any number of its commands work on them at once. The kernel takes one overlay for a layer: a second
#   one on the same layer and work folder empties the work folder at its start, and the commands on the first can then
#   change or remove no file of the image any more, or the second does not start at all.
#   No process is kept for it. A short one, bubblewrap with a program of the system's that only waits, mounts the
#   overlay in a user and mount namespace of its own, where the rest of the computer is as it is outside; this process
#   then holds those two open, and it ends. Each command's jail is made by bubblewrap as any other, but started in
#   there (nsenter, of util-linux), where the files are, and binds them: a jail's own namespaces, rights and places are
#   what they are without this. So the mount is gone when this process closes it, or ends in any way, and the last
#   command started on it has ended.
# Used by: harness.runtime.container_engine; tests/runtime/test_container_mount.py. Linux only, standard library only:
#   it goes to a machine with the engine (harness.entries.remote's kit).

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

_FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}


class MountError(RuntimeError):
    pass


# Returns: Why this cannot be done here, beside what harness.runtime.container.problem says, or "".
def problem() -> str:
    return "" if shutil.which("nsenter") else "nsenter (of util-linux) is not installed"


# Where a command starts for the files to be there; its own until ``close``, which is for when it has ended: it is led
# there by this process's numbers, which another file could have by then.
class Inside:

    def __init__(self, fds: Sequence[int]) -> None:
        self._fds: list[int] = []
        try:
            for fd in fds:
                self._fds.append(os.dup(fd))
        except OSError:
            self.close()
            raise

    # Returns: What starts a command (bubblewrap's, given after it) there, with the rights it has here. (By their
    #   paths, never handed on: a container's command would find them open.)
    def argv(self) -> list[str]:
        user, mount = (f"/proc/{os.getpid()}/fd/{fd}" for fd in self._fds)
        return [shutil.which("nsenter") or "nsenter", "--preserve-credentials", f"--user={user}", f"--mount={mount}"]

    def close(self) -> None:
        while self._fds:
            with contextlib.suppress(OSError):
                os.close(self._fds.pop())


# A container's files mounted: at ``at`` for a command started ``inside``, and open as ``root`` for this process.
class Mount:

    def __init__(self, at: Path, root: int, fds: Sequence[int]) -> None:
        self.at, self.root, self._fds = at, root, tuple(fds)

    def inside(self) -> Inside:
        return Inside(self._fds)

    # Lets go of it. (Beside what this thread does next: the last one to let go of an overlay waits until the kernel
    #   has written the whole disk's unwritten data, which was seconds to a minute on a busy one.)
    def close(self) -> None:
        fds, self.root, self._fds = [fd for fd in (self.root, *self._fds) if fd >= 0], -1, ()

        def let_go() -> None:
            for fd in fds:
                with contextlib.suppress(OSError):
                    os.close(fd)

        if fds:
            threading.Thread(target=let_go, daemon=True, name="container-unmount").start()


# Mounts ``image`` with the layer ``upper`` (``work``, an empty folder beside it, is the kernel's) at the folder ``at``,
#   which shows them only to a command started inside; ``more``, bubblewrap's arguments, is mounted after it.
#   ``started`` is given the process that does it, so that a stop can end it.
# Errors: MountError with what bubblewrap says; OSError.
def make(image: Path, upper: Path, work: Path, at: Path, more: Sequence[str] = (),
         started: Callable[[subprocess.Popen], object] = lambda _p: None) -> Mount:
    cmd = [shutil.which("bwrap") or "bwrap", "--unshare-user", "--die-with-parent", "--dev-bind", "/", "/",
           "--overlay-src", str(image), "--overlay", str(upper), str(work), str(at), *more]
    with subprocess.Popen([*cmd, "--", "/bin/sh", "-c", "echo $$; read -r _"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_ENV) as p:
        started(p)
        # (Its own number: it has no process namespace of its own.)
        pid = p.stdout.readline().strip().decode()
        if not pid:
            said = p.stderr.read().decode("utf-8", "replace").strip().splitlines()[-1:]
            raise MountError(said[0] if said else "bubblewrap was ended")
        fds: list[int] = []
        try:
            for name in ("ns/user", "ns/mnt"):
                fds.append(os.open(f"/proc/{pid}/{name}", os.O_RDONLY | os.O_CLOEXEC))
            return Mount(at, os.open(f"/proc/{pid}/root{os.path.realpath(at)}", _FOLDER), fds)
        except BaseException:
            for fd in fds:
                os.close(fd)
            raise
