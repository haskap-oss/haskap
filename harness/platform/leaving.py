# harness/platform/leaving.py
# Purpose: How Haskap's threads end when its process does. A Python program does not wait for its
#   daemon threads: Python 3.12 and 3.13 end each one at the moment it next wants to run Python, by
#   pthread_exit, which on Linux walks back through all that thread was in. Where that is Haskap's
#   Rust (a proxy's request, a page's request: Rust that has called Python), the walk cannot pass and
#   the whole process dies with SIGSEGV or SIGABRT in place of its own exit code. So as the last thing
#   that is done at exit, before Python begins to end, every other thread that runs Python is stopped
#   where it is, for good, which is what Python itself does from 3.14 on: none of them wants Python
#   again, so none is ended inside Rust. Whatever they were in the middle of stays as it was, as it
#   always did.
#   Threads wait in one of two ways:
#   * one that runs Python waits at its next line, for a lock nobody lets go of;
#   * one that is inside a system call (a silent provider, a name being looked up, a sleep) is sent a
#     signal whose handler is the system's own pause(). Only one that has been asleep for a while is:
#     it holds nothing of the system's then (memory's lock, Python's own).
#   macOS and Windows end a thread without walking back through it, and need none of this.
# Used by: harness.platform.native (from the moment the Rust library is loaded), harness.ui.server
#   (whose request threads are Rust's own), tests/platform/test_leaving.py.

from __future__ import annotations

import atexit
import contextlib
import os
import signal
import sys
import threading
import time

NEEDED = sys.platform == "linux" and sys.version_info < (3, 14)
# How long the threads are given, all together, to come to a stop. One that is still working out
# something in C or Rust by then is left alone: only if it wants Python in the few milliseconds the
# process still has is it ended as before.
SECONDS = 0.5
# Longer than a thread that waits for its turn to run Python sleeps in one go (sys.getswitchinterval).
_APART = 0.008
_SIGNAL = getattr(signal, "SIGRTMAX", 0)

_never = threading.Lock()
_never.acquire()
_leaving = False
_stopped: set[int] = set()
# The system's own number of each thread that Rust started and that runs Python now, by Python's.
_from_rust: dict[int, int] = {}


# Waits for good, in a thread that is not to run Python again.
def _stop() -> None:
    _stopped.add(threading.get_ident())
    _never.acquire()


# sys.settrace's: stops whichever thread begins a line or a function, but the main one.
def _at_a_line(_frame, _event, _arg) -> None:
    if threading.get_ident() != threading.main_thread().ident:
        _stop()


# Around what a thread that Rust started does in Python.
@contextlib.contextmanager
def thread_of_rust():
    me = threading.get_ident()
    _from_rust[me] = threading.get_native_id()
    if _leaving:
        _stop()
    try:
        yield
    finally:
        _from_rust.pop(me, None)


# Returns: Where each other thread that runs Python is, by its number: (the system's number for it,
#   its place in the Python it runs).
def _others() -> dict[int, tuple[int, object, int]]:
    # (Not threading.enumerate(): a stopped thread may have its lock.)
    known = {i: t.native_id for i, t in dict(threading._active).items()} | _from_rust
    here = threading.get_ident()
    return {i: (known.get(i) or 0, f, f.f_lasti) for i, f in sys._current_frames().items() if i != here}


# Returns: How often thread ``tid`` of this process has gone to sleep so far, when it is asleep, or None.
def _asleep(tid: int) -> bytes | None:
    try:
        fd = os.open(f"/proc/self/task/{tid}/status", os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        said = dict(line.split(b":", 1) for line in os.read(fd, 65536).splitlines() if b":" in line)
    except OSError:
        return None
    finally:
        os.close(fd)
    asleep = said.get(b"State", b"").split()[:1] == [b"S"]
    return said.get(b"voluntary_ctxt_switches") if asleep else None


# Stops every other thread that runs Python, within SECONDS.
def _stop_all() -> None:
    global _leaving
    _leaving = True
    if not _others():
        return
    # (Busy threads would else have each step here wait 5 ms for its turn.)
    sys.setswitchinterval(0.0001)
    # (Before any thread stops: one might be importing it, and keep it to itself.)
    import ctypes

    libc = ctypes.CDLL(None)
    libc.signal.argtypes, libc.signal.restype = (ctypes.c_int, ctypes.c_void_p), ctypes.c_void_p
    libc.signal(_SIGNAL, ctypes.cast(libc.pause, ctypes.c_void_p))
    threading.settrace_all_threads(_at_a_line)
    sys.settrace(None)
    # (A function that has begun is watched line by line only where it is itself told to be.)
    for _, frame, _ in _others().values():
        while frame is not None:
            frame.f_trace = _at_a_line
            frame = frame.f_back
    until, before = time.monotonic() + SECONDS, {}
    while True:
        now = {i: (at, _asleep(at[0])) for i, at in _others().items() if i not in _stopped}
        for i, was in now.items():
            if was[1] is not None and before.get(i) == was:
                _stopped.add(i)
                signal.pthread_kill(i, _SIGNAL)
        before = now
        if not now.keys() - _stopped or time.monotonic() > until:
            return
        time.sleep(_APART)


# Has this process end so. What is asked for at exit is done in the opposite order, so what was asked
# for before now is done after; the log's last lines are asked for anew, as a stopped thread may be
# in the middle of one.
def at_exit() -> None:
    if not NEEDED:
        return
    logging = sys.modules.get("logging")
    if logging is not None:
        atexit.unregister(logging.shutdown)
    atexit.register(_stop_all)
    if logging is not None:
        atexit.register(logging.shutdown)
    # (A process made by fork has none of these threads.)
    os.register_at_fork(after_in_child=_stopped.clear)
