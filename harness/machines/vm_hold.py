# harness/machines/vm_hold.py
# Purpose: Who uses a VM of this computer, across every program of Haskap's: the app and each run are
#   programs of their own, and any of them may start the VM, use it and stop it once idle. A use holds
#   the VM's lock file shared (flock: let go by the kernel when its program ends, however it ends);
#   whoever would stop the VM because nobody needs it (idle, the app quitting, new settings to apply, its
#   removal) must have the lock alone, and keeps it until the VM has stopped, so a use that begins
#   meanwhile waits and then starts it again. Starting it is one program at a time.
# Used by: harness.machines.{kvm_vm,local_vm,windows_vm}, tests/machines/test_vm_hold.py.

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from harness.runtime import file_lock


# The holds on VM ``name``: its lock files, in Haskap's state folder (never the VM's own, which its
# removal takes away).
class Holds:
    def __init__(self, name: str) -> None:
        self.name = name

    # Returns: The lock file for ``what``, open.
    def _open(self, what: str) -> int:
        from harness import paths

        folder = Path(paths.state_dir()) / "vm-holds"
        file_lock.mkdir_private(folder, parents=True, exist_ok=True)
        return os.open(folder / f"{self.name}.{what}",
                       os.O_RDWR | os.O_CREAT | file_lock.CLOEXEC | file_lock.NOFOLLOW, 0o600)

    # Holds the VM for one use, in as many programs and threads at once as there are; waits while one
    #   is stopping it.
    @contextlib.contextmanager
    def using(self):
        fd = self._open("use")
        try:
            file_lock.flock(fd, file_lock.LOCK_SH)
            yield
        finally:
            os.close(fd)

    # Yields: Whether nothing uses the VM, which nothing then can until this ends.
    @contextlib.contextmanager
    def alone(self):
        fd = self._open("use")
        try:
            try:
                file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
                free = True
            except BlockingIOError:
                free = False
            yield free
        finally:
            os.close(fd)

    # Holds the VM's start: one program at a time looks whether it runs and starts it.
    @contextlib.contextmanager
    def starting(self):
        fd = self._open("start")
        try:
            file_lock.flock(fd, file_lock.LOCK_EX)
            yield
        finally:
            os.close(fd)
