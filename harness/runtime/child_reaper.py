# harness/runtime/child_reaper.py
# Purpose: Reaps child processes that a long-lived process starts and does not wait for.
# Used by: harness.ui.server.
# The UI starts runs, resumes and publishers and goes on serving; a child nobody
# polls after it exits would stay a zombie until the server stops. watch hands a
# subprocess.Popen to a daemon thread of its own that blocks in Popen.wait() until it has
# exited (no timer: nothing wakes while the child runs). Only those children are reaped:
# Popen.wait waits for its own pid alone (never os.waitpid(-1), SIGCHLD is not ignored), so other
# code keeps the children it waits for itself, and the exit code stays on the Popen
# for whoever asks next. Nothing is signalled here. The thread ends when its child has.

from __future__ import annotations

import threading
import time

INTERVAL = 0.5

_lock = threading.Lock()
_watched: list = []
_thread: threading.Thread | None = None


# Adds proc to the watched children: one daemon thread per child blocks in proc.wait()
# (no timer, no wake-ups while the child runs) and returns when it has exited, which
# reaps it. proc.wait waits for its own pid alone, as poll does.
# Inputs: proc is a subprocess.Popen; anything without a callable wait or poll (a test's
#   stand-in for a child) is ignored. A stand-in with only poll is polled every INTERVAL.
# Side effects: Appends to the module's watched list; starts a "child-reaper" daemon thread.
def watch(proc) -> None:
    if not callable(getattr(proc, "poll", None)):
        return
    with _lock:
        _watched.append(proc)
    threading.Thread(target=_reap_one, args=(proc,), name="child-reaper", daemon=True).start()


# Thread body: waits for proc to exit (blocking), then drops it from the watched list.
# A child whose wait raises is treated as ended.
def _reap_one(proc) -> None:
    try:
        if callable(getattr(proc, "wait", None)) and type(proc).__module__ == "subprocess":
            proc.wait()
        else:
            while proc.poll() is None:
                time.sleep(INTERVAL)
    except Exception:  # noqa: BLE001, S110 - one odd child never stops the others' reaping
        pass
    with _lock:
        if proc in _watched:
            _watched.remove(proc)
