# tests/support/ui_leaks.py
# Purpose: Makes sure a test's UI does not outlive the test with work still going.
# Used by: tests/conftest.py (the autouse check), tests/support/standin.py (register),
#   tests/infra/test_ui_leaks.py.
# standin.start_ui registers each UI it starts (register). Closing that UI (httpd.server_close)
# stops the Task Planner turns it started and keeps it from starting more (stop_turns). A turn
# thread that had not spawned its child yet would otherwise spawn it after the test, with the next
# test's environment and stand-ins: in a real UI those threads die with the process, in a test
# they live on in the worker.
# Every process a UI starts carries the UI's own mark in its environment (the mark leaves this
# process's environment when the UI closes). After each test's own teardown, `check` (an autouse
# fixture in tests/conftest.py) looks at every UI that has been closed: turn threads still alive,
# turn, publish and run processes still running, and any process still carrying the mark. It
# stops what it finds and reports it, and the fixture fails the test. Only this worker's UIs and
# the processes carrying their marks are looked at; other workers' processes are never touched.
# A UI's own children are ended through pidfds taken while they are still its (switchgate.kill_tree);
# a marked process only through a pidfd that shows it still carries the mark
# (testroot.signal_verified).

from __future__ import annotations

import contextlib
import os
import signal
import threading
import time
import uuid

from tests.support import testroot

MARK = "HASKAP_TEST_UI_MARK"
_uis: list[dict] = []


# Marks what this UI starts and wraps its server_close so closing it stops its turns.
# Returns: the UI's mark (also set as HASKAP_TEST_UI_MARK in os.environ).
# Side effects: sets the environment variable; replaces httpd.server_close; records the UI.
def register(httpd, state) -> str:
    mark = uuid.uuid4().hex
    os.environ[MARK] = mark
    entry = {"state": state, "mark": mark, "closed": False}
    real_close = httpd.server_close

    # Closes the server, then marks the UI closed, drops its mark from the environment (when it is
    # still this UI's), stops its turns and waits for the requests it was answering.
    def server_close():
        try:
            real_close()
        finally:
            entry["closed"] = True
            if os.environ.get(MARK) == mark:
                os.environ.pop(MARK, None)
            stop_turns(state)
            _finish_requests(httpd)

    httpd.server_close = server_close
    _uis.append(entry)
    return mark


# Waits up to `timeout` seconds in total for the request threads of this UI that are still
# running (daemon threads, which closing the server does not wait for): one may be running a
# child, such as a target check, that must end with the UI.
def _finish_requests(httpd, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    for t in threading.enumerate():
        if getattr(getattr(t, "_target", None), "__self__", None) is httpd:
            t.join(max(0.0, deadline - time.monotonic()))


# Ends the turns `state` started and starts no more: no new turn thread or turn process; each
# running turn process tree is killed and each turn thread is waited for up to `timeout`.
# Returns: the sorted session ids whose turn process was killed.
# Side effects: replaces state._start_turn and state.run_spec_turn with refusing stand-ins.
def stop_turns(state, timeout: float = 20.0) -> list[str]:
    from harness.runtime import switchgate

    state._start_turn = lambda sid: None
    state.run_spec_turn = lambda *a, **kw: (1, "the UI was stopped with its test")
    stopped, deadline = set(), time.monotonic() + timeout
    while True:
        with state._lock:
            procs = dict(state._turn_procs)
            threads = [t for t in state._turns.values() if t.is_alive()]
        for sid, proc in procs.items():
            if proc.poll() is None:
                stopped.add(sid)
                switchgate.kill_tree(proc)
        if not threads or time.monotonic() > deadline:
            return sorted(stopped)
        for t in threads:
            t.join(0.2)


# The bytes of a /proc file, or b"" when it cannot be read.
def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


# Whether `pid` exists and is not a zombie or dead (state Z or X).
def _running(pid: int) -> bool:
    stat = _read(f"/proc/{pid}/stat")
    return bool(stat) and stat.rsplit(b")", 1)[-1].split()[0] not in (b"Z", b"X")


# Lists running processes whose environment carries `mark`, except this process and browsers
# (a test's pages are its own to close).
# Returns: their pids.
def marked(mark: str) -> list[int]:
    want, out = f"{MARK}={mark}".encode(), []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        if want not in _read(f"/proc/{name}/environ").split(b"\0"):
            continue
        with contextlib.suppress(OSError):
            if "chrom" in os.path.basename(os.readlink(f"/proc/{name}/exe")):
                continue
        if _running(int(name)):
            out.append(int(name))
    return out


# A pid and its command line (at most 400 characters), for the failure message.
def _cmd(pid: int) -> str:
    return f"{pid} " + _read(f"/proc/{pid}/cmdline").replace(b"\0", b" ").decode(errors="replace")[:400]


# Sends SIGKILL to the marked process `pid` (to its group when it leads one) through a pidfd that
# shows the mark still in its environment and the start time read just before: a pid another
# process took meanwhile is left alone.
def _kill_marked(pid: int, mark: str) -> None:
    st = testroot._stat(pid)
    if st is not None:
        testroot.signal_verified(pid, st["start"], signal.SIGKILL, group=pid != os.getpgrp(),
                                 marks=[f"{MARK}={mark}".encode()])


# Finds what the UIs closed so far left running and stops it (turn threads and processes, runs,
# publishers and marked processes). Each closed UI is then forgotten; one still open (a wider
# fixture's) is looked at later.
# Returns: one description per UI that left something running; empty when none did.
# Side effects: kills processes; removes the checked UIs from the registry.
def check() -> list[str]:
    found = []
    for entry in list(_uis):
        if not entry["closed"]:
            continue
        st = entry["state"]
        with st._lock:
            threads = [t.name for t in st._turns.values() if t.is_alive()]
            turns = [sid for sid, p in st._turn_procs.items() if p.poll() is None]
        runs = [p for p in (getattr(r, "process", None) for r in getattr(st, "started", {}).values())
                if p is not None and p.poll() is None]
        pubs = [p for p in getattr(st, "publishing", {}).values() if p.poll() is None]
        procs = marked(entry["mark"])
        if threads or turns or runs or pubs or procs:
            found.append(f"turn threads {threads}, turn processes {turns}, runs "
                         f"{[p.pid for p in runs]}, publishers {[p.pid for p in pubs]}, "
                         f"marked processes {[_cmd(p) for p in procs]}")
            stop_turns(st, 5.0)
            from harness.runtime import switchgate

            for p in runs + pubs:
                switchgate.kill_tree(p)
            for pid in marked(entry["mark"]):
                _kill_marked(pid, entry["mark"])
        _uis.remove(entry)
    return found
