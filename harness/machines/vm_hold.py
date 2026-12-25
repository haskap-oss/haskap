# harness/machines/vm_hold.py
# Purpose: Who uses a VM of this computer, across every program of Haskap's: the app and each run are
#   programs of their own, and any of them may start the VM, use it and stop it once idle. A use holds
#   the VM's lock file shared (flock, on Windows LockFileEx: let go by the system when its program
#   ends, however it ends); whoever would stop the VM because nobody needs it (idle, the app quitting,
#   new settings to apply, its removal) must have the lock alone, and keeps it until the VM has
#   stopped, so a use that begins meanwhile waits and then starts it again. Starting it, and writing
#   what is recorded of it, is one program at a time. The lock file's own time says when the VM was
#   last used, by whichever program, so it is stopped that long after its last use wherever that was.
# Used by: harness.machines.{kvm_vm,local_vm,windows_vm}, tests/machines/test_vm_hold.py,
#   tests/machines/test_vm_sharing.py.

from __future__ import annotations

import contextlib
import os
import threading
import time
from pathlib import Path

from harness.runtime import file_lock

# How often a program looks whether the VM is idle (seconds).
LOOK_S = 15.0


# The holds on VM ``name``: its lock files, in Haskap's state folder (never the VM's own, which its
# removal takes away).
class Holds:
    def __init__(self, name: str) -> None:
        self.name = name
        self._settled: float | None = None
        self._watch: threading.Thread | None = None

    # Returns: The path of the lock file for ``what``.
    def _path(self, what: str) -> Path:
        from harness import paths

        return Path(paths.state_dir()) / "vm-holds" / f"{self.name}.{what}"

    # Opens the lock file for ``what`` until the block ends. The lock is let go before the file is
    #   closed: a program another thread is starting just then has a copy of the file for a moment
    #   (until it closes it), and the lock would last as long as that copy.
    @contextlib.contextmanager
    def _file(self, what: str):
        path = self._path(what)
        file_lock.mkdir_private(path.parent, parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | file_lock.CLOEXEC | file_lock.NOFOLLOW, 0o600)
        try:
            yield fd
        finally:
            with contextlib.suppress(OSError):
                file_lock.flock(fd, file_lock.LOCK_UN)
            os.close(fd)

    # Holds ``what`` for one program (and thread) at a time; waits its turn.
    @contextlib.contextmanager
    def _only(self, what: str):
        with self._file(what) as fd:
            file_lock.flock(fd, file_lock.LOCK_EX)
            yield

    # Holds the VM for one use, in as many programs and threads at once as there are; waits while one
    #   is stopping it.
    @contextlib.contextmanager
    def using(self):
        with self._file("use") as fd:
            file_lock.flock(fd, file_lock.LOCK_SH)
            self.used()
            try:
                yield
            finally:
                self.used()

    # Yields: Whether nothing uses the VM, which nothing then can until this ends. With ``wait``,
    #   another that has it alone (stopping it, bringing it up to date) is waited for; its uses never
    #   are.
    @contextlib.contextmanager
    def alone(self, wait: bool = False):
        with contextlib.ExitStack() as held:
            if wait:
                # One at a time looks who has it, so none takes another's look for a use.
                held.enter_context(self._only("alone"))
            fd = held.enter_context(self._file("use"))
            free = _tried(fd, file_lock.LOCK_EX)
            while wait and not free:
                if _tried(fd, file_lock.LOCK_SH):
                    file_lock.flock(fd, file_lock.LOCK_UN)
                    # (Its uses hold it, unless the one that had it alone just let go.)
                    free = _tried(fd, file_lock.LOCK_EX)
                    break
                file_lock.flock(fd, file_lock.LOCK_SH)
                file_lock.flock(fd, file_lock.LOCK_UN)
                free = _tried(fd, file_lock.LOCK_EX)
            yield free

    # Holds the VM's start: one program at a time looks whether it runs and starts it.
    def starting(self):
        return self._only("start")

    # Holds what is recorded of the VM while it is read, changed and written again.
    def saving(self):
        return self._only("state")

    # Marks the VM as used now.
    def used(self) -> None:
        with contextlib.suppress(OSError):
            os.utime(self._path("use"))

    # Returns: When the VM was last used, by any program (time.time()), or None when it never was.
    def last_used(self) -> float | None:
        try:
            return self._path("use").stat().st_mtime
        except OSError:
            return None

    # Stops the VM (``stop``) when it runs (``running``) and no program used it for ``idle_s`` seconds.
    #   One found stopped is not asked about again until it is used again: asking may start a program.
    # Returns: Whether it was stopped.
    # Errors: What ``running`` and ``stop`` raise.
    def stop_if_idle(self, idle_s: float, running, stop) -> bool:
        at = self.last_used()
        if at is None or at == self._settled:
            return False
        idle = time.time() - at
        if idle < -idle_s:          # the clock was set back: counted from now
            self.used()
        if idle < idle_s:
            return False
        if not running():
            self._settled = at
            return False
        with self.alone() as free:
            if not free:
                self.used()         # a long use: idle only from its end
                return False
            if self.last_used() != at:
                return False
            stop()
        self._settled = at
        return True

    # Looks every LOOK_S seconds, on one daemon thread of this program, whether the VM is idle
    #   (stop_if_idle). The app does from its start, for the runs that ended without it.
    def watch(self, idle_s: float, running, stop) -> None:
        if self._watch is not None and self._watch.is_alive():
            return

        def loop() -> None:
            while True:
                time.sleep(LOOK_S)
                with contextlib.suppress(Exception):    # the next look tries again
                    self.stop_if_idle(idle_s, running, stop)

        self._watch = threading.Thread(target=loop, daemon=True, name=f"{self.name}-idle")
        self._watch.start()


# Returns: Whether open file ``fd`` was locked as ``op`` says without waiting.
def _tried(fd: int, op: int) -> bool:
    try:
        file_lock.flock(fd, op | file_lock.LOCK_NB)
        return True
    except BlockingIOError:
        return False
