# harness/runtime/child_reaper.py
# Purpose: Reaps child processes that a long-lived process starts and does not wait for.
# Used by: harness.ui.server.
# The UI starts runs, resumes and publishers and goes on serving; a child nobody
# polls after it exits would stay a zombie until the server stops. watch hands a
# subprocess.Popen to one daemon thread that calls poll() on each watched child every
# INTERVAL seconds until it has exited. Only those children are reaped: Popen.poll
# waits for its own pid alone (never os.waitpid(-1), SIGCHLD is not ignored), so other
# code keeps the children it waits for itself, and the exit code stays on the Popen
# for whoever asks next. Nothing is signalled here. The thread ends when nothing is
# left to watch.

from __future__ import annotations

import threading
import time

INTERVAL = 0.5

_lock = threading.Lock()
_watched: list = []
_thread: threading.Thread | None = None


# Adds proc to the watched children and starts the reaper thread if none is running.
# Inputs: proc is a subprocess.Popen; anything without a callable poll (a test's
#   stand-in for a child) is ignored.
# Side effects: Appends to the module's watched list; may start the "child-reaper"
#   daemon thread.
def watch(proc) -> None:
    global _thread
    if not callable(getattr(proc, "poll", None)):
        return
    with _lock:
        _watched.append(proc)
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, name="child-reaper", daemon=True)
            _thread.start()


# Reaper thread body: polls every watched child each INTERVAL and drops the ones
# that exited; returns, clearing _thread, when none is left.
# A child whose poll() raises is treated as ended and dropped.
# Side effects: Reaps exited children (through Popen.poll); updates _watched and _thread.
def _loop() -> None:
    global _thread
    while True:
        time.sleep(INTERVAL)
        with _lock:
            running = []
            for proc in _watched:
                try:
                    ended = proc.poll() is not None
                except Exception:  # noqa: BLE001 - one odd child never stops the others' reaping
                    ended = True
                if not ended:
                    running.append(proc)
            _watched[:] = running
            if not running:
                _thread = None
                return
