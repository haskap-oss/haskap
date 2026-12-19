# tests/security/test_kimi_kill_identity.py
# Purpose: Checks that ending the Kimi Code CLI (its server, kimi_server._kill, and a session's
#   ACP process, kimi_runtime.AcpRuntime.cut) signals only the recorded process, its process
#   group and what it started, and leaves no process of theirs behind.
# Used by: pytest (scripts/run_tests.py collects it).
# Every process signalled here is one this test started. A reused pid is shown by a record
# naming another live process of the test's with an earlier start time: the kernel gives
# out pids on its own, so a real reuse cannot be arranged. The last test runs the stand-in
# Kimi Code CLI (tests/support/kimi_cli_standin.py) through Haskap's own code.

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from harness.runtime import run_control
from harness.subscription import kimi_runtime
from harness.subscription import kimi_server as ks

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once
# The exit code of a process ended by SIGKILL: -SIGKILL; on Windows 128 + the signal, as
# harness.runtime.windows_process ends one (TerminateProcess) and a shell reports it.
KILLED = -SIGKILL if sys.platform != "win32" else 128 + SIGKILL
# The interpreter the stand-ins run on (they use the standard library alone): on Windows the base
# one, since a virtual environment's python.exe there is a launcher that starts the interpreter as
# a child of its own, a level of the tree the test does not mean.
PYTHON = getattr(sys, "_base_executable", sys.executable) if sys.platform == "win32" else sys.executable

# A process of the tree: ignores SIGTERM when argv[1] is "1"; when argv[2] is "1" it leaves
# its parent's process group and session (Windows has neither: it stays its parent's
# descendant) and starts a child of its own. Prints that child's pid (or an empty line).
KID = r'''
import os, signal, subprocess, sys, time
if sys.argv[1] == "1":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if sys.argv[2] == "1":
    if hasattr(os, "setsid"):
        os.setsid()
    g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    print(g.pid, flush=True)
else:
    print("", flush=True)
time.sleep(120)
'''

# A server stand-in: argv[1] is KID's code; argv[2] "1" ignores SIGTERM (it and its children);
# argv[3] children stay in its group, argv[4] leave it (each with a child); argv[5] "1" ends
# at once, leaving its children. Prints every pid below it on one line.
LEADER = r'''
import signal, subprocess, sys, time
ignore, group, away, leave = sys.argv[2:6]
if ignore == "1":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
pids = []
for n, a in [(int(group), "0"), (int(away), "1")]:
    for _ in range(n):
        p = subprocess.Popen([sys.executable, "-c", sys.argv[1], ignore, a],
                             stdout=subprocess.PIPE, text=True)
        pids.append(p.pid)
        g = p.stdout.readline().strip()
        if g:
            pids.append(int(g))
print(" ".join(map(str, pids)), flush=True)
if leave == "1":
    sys.exit(0)
time.sleep(120)
'''


# Starts LEADER in a session and process group of its own.
# Returns: (its Popen, the pids below it), once all of them run.
def _leader(*, ignore=False, group=1, away=0, leave=False) -> tuple[subprocess.Popen, list[int]]:
    p = subprocess.Popen([PYTHON, "-c", LEADER, KID, "1" if ignore else "0", str(group),
                          str(away), "1" if leave else "0"],
                         start_new_session=True, stdout=subprocess.PIPE, text=True)
    kids = [int(x) for x in p.stdout.readline().split()]
    return p, kids


# The server record of a process: pid, start time and this boot's id.
def _rec(pid: int, start: str | None = None) -> dict:
    return {"pid": pid, "start_time": start or ks._start_time(pid), "boot": run_control.boot_id()}


# Returns: True when pid runs (not ended, not a zombie).
def _runs(pid: int) -> bool:
    return ks._state_of(pid) not in ("", "Z", "X")


# Ends whatever of the test's own processes still runs, each checked by its start time.
class Cleanup:
    # Starts with nothing to end.
    def __init__(self) -> None:
        self.idents: list[run_control.Identity] = []
        self.procs: list[subprocess.Popen] = []

    # Keeps the identity of each running pid in pids.
    def add(self, *pids: int) -> None:
        for pid in pids:
            ident = run_control.identify(pid)
            if ident is not None:
                self.idents.append(ident)

    # Keeps proc (reaped at the end) and the identities of it and the pids below it.
    def own(self, proc: subprocess.Popen, kids: list[int]) -> None:
        self.procs.append(proc)
        self.add(proc.pid, *kids)

    # SIGKILL to each kept identity still running as itself; reaps the kept Popens.
    def close(self) -> None:
        for ident in self.idents:
            run_control.send(ident, SIGKILL)
        for p in self.procs:
            if p.stdout:
                p.stdout.close()
            p.wait(timeout=10)


# Fixture: a Cleanup, closed after the test; kimi_server's owned processes reset.
@pytest.fixture
def mine(monkeypatch):
    monkeypatch.setattr(ks, "_owned", {})
    c = Cleanup()
    yield c
    c.close()


# Fixture: records each os.kill and os.killpg (pid, signal) without sending it.
@pytest.fixture
def bare(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: calls.append(("kill", pid, sig)))
    monkeypatch.setattr(os, "killpg", lambda pid, sig: calls.append(("killpg", pid, sig)),
                        raising=False)                  # (Windows has no killpg)
    return calls


# A record whose pid (and process group number) another process holds now, with the start
# time of the process that had it before: neither that process nor its group is signalled,
# nor is one of another boot.
def test_a_record_whose_pid_another_group_took_signals_nothing(mine):
    stranger, kids = _leader(group=2)
    mine.own(stranger, kids)
    real = ks._start_time(stranger.pid)
    ks._kill(_rec(stranger.pid, str(int(real) - 7)))
    ks._kill({**_rec(stranger.pid), "boot": "0" * 32})
    time.sleep(0.3)
    assert _runs(stranger.pid) and all(_runs(k) for k in kids), "another process was signalled"


# A server that ends after its pid was checked and before the signal (it is gone and reaped,
# its pid free): no pid is signalled bare, nothing raises, nothing else is touched.
def test_a_server_ending_between_the_check_and_the_signal(mine, bare, monkeypatch):
    leader, kids = _leader(group=0)
    bystander, _ = _leader(group=0)
    mine.own(leader, kids)
    mine.own(bystander, [])
    rec = _rec(leader.pid)
    real = run_control._pidfd
    ended: list = []

    # The real pin; then the pinned process ends and is reaped before anything is sent.
    def pin_then_end(pid, start, boot, token="", *, zombie=False):
        fd = real(pid, start, boot, token, zombie=zombie)
        if fd is not None and pid == leader.pid and not ended:
            ended.append(pid)
            if sys.platform == "win32":          # a pin there holds the process's handle
                from harness.runtime import windows_process

                windows_process.signal_pin(fd, SIGKILL)
            else:
                signal.pidfd_send_signal(fd, SIGKILL)
            leader.wait(timeout=10)
        return fd

    monkeypatch.setattr(run_control, "_pidfd", pin_then_end)
    t0 = time.monotonic()
    ks._kill(rec)
    assert ended and time.monotonic() - t0 < 4
    assert bare == [], f"a bare pid was signalled: {bare}"
    assert _runs(bystander.pid)


# The server ended on its own, leaving a child in its process group that ignores SIGTERM:
# the child is ended through the group of the pinned (not yet reaped) server, which is reaped.
def test_a_child_left_in_the_group_after_the_server_ended_is_ended(mine):
    leader, kids = _leader(ignore=True, group=1, leave=True)
    mine.own(leader, kids)
    rec = _rec(leader.pid)
    ks._owned[str(leader.pid)] = leader
    deadline = time.monotonic() + 10
    while _runs(leader.pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ks._state_of(leader.pid) == "Z" and _runs(kids[0])
    ks._kill(rec)
    assert leader.returncode is not None and str(leader.pid) not in ks._owned
    deadline = time.monotonic() + 5
    while _runs(kids[0]) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not _runs(kids[0]), "a child of the server outlived it"


# A server and its children that ignore SIGTERM: SIGKILL after the grace period, not before
# and not much later; one that ends at SIGTERM ends long before the grace period.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows has no SIGTERM a process can ignore: it ends a process at once "
                           "(harness.runtime.windows_process), so there is no grace to wait out")
def test_sigterm_then_sigkill_after_the_grace_period(mine, monkeypatch):
    monkeypatch.setattr(ks, "KILL_GRACE", 0.8)
    stubborn, kids = _leader(ignore=True, group=2)
    mine.own(stubborn, kids)
    ks._owned[str(stubborn.pid)] = stubborn
    t0 = time.monotonic()
    ks._kill(_rec(stubborn.pid))
    took = time.monotonic() - t0
    assert 0.8 <= took < 4, took
    assert stubborn.returncode == -SIGKILL
    assert not any(_runs(k) for k in kids)

    monkeypatch.setattr(ks, "KILL_GRACE", 30.0)
    polite, kids = _leader(group=1)
    mine.own(polite, kids)
    ks._owned[str(polite.pid)] = polite
    t0 = time.monotonic()
    ks._kill(_rec(polite.pid))
    assert time.monotonic() - t0 < 5
    assert polite.returncode == -signal.SIGTERM and not any(_runs(k) for k in kids)


# Children that left the server's process group and session, and their children: none is
# left running once the server is ended.
def test_no_process_the_server_started_is_left(mine, monkeypatch):
    monkeypatch.setattr(ks, "KILL_GRACE", 0.5)
    leader, kids = _leader(ignore=True, group=1, away=2)
    mine.own(leader, kids)
    assert len(kids) == 5
    ks._kill(_rec(leader.pid))
    deadline = time.monotonic() + 5
    while any(_runs(k) for k in kids) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not [k for k in kids if _runs(k)], "orphaned processes"


# Several threads end the same server at once: each returns, all of it ends, the Popen is
# reaped, and a process that is not the server's is untouched.
def test_concurrent_kills_end_it_once_and_nothing_else(mine, monkeypatch):
    monkeypatch.setattr(ks, "KILL_GRACE", 0.5)
    leader, kids = _leader(ignore=True, group=2, away=1)
    bystander, bkids = _leader(group=1)
    mine.own(leader, kids)
    mine.own(bystander, bkids)
    ks._owned[str(leader.pid)] = leader
    rec = _rec(leader.pid)
    errors: list = []

    # One cancellation; any exception is kept.
    def one():
        try:
            ks._kill(dict(rec))
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=one) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors and not any(t.is_alive() for t in threads)
    assert leader.returncode is not None and not ks._owned
    deadline = time.monotonic() + 5
    while any(_runs(k) for k in kids) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not any(_runs(k) for k in kids)
    assert _runs(bystander.pid) and all(_runs(k) for k in bkids)


# A Kimi Code session turned off (cut) ends its own process tree; one whose process was
# reaped and whose pid another process holds signals nothing, bare or otherwise.
def test_a_turned_off_kimi_session_ends_its_own_process_only(mine, bare):
    rt = kimi_runtime.AcpRuntime(instructions="x")
    leader, kids = _leader(ignore=True, group=1, away=1)
    mine.own(leader, kids)
    rt.proc, rt._ident = leader, run_control.identify(leader.pid)
    rt.cut()
    assert leader.returncode == KILLED
    deadline = time.monotonic() + 5
    while any(_runs(k) for k in kids) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not any(_runs(k) for k in kids)

    rt = kimi_runtime.AcpRuntime(instructions="x")
    gone = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    start = ks._start_time(gone.pid)
    gone.wait(timeout=30)
    stranger, skids = _leader(group=1)
    mine.own(stranger, skids)
    # As if the stranger had taken the ended process's pid.
    rt.proc = gone
    rt._ident = run_control.Identity(stranger.pid, start, run_control.boot_id())
    rt.cut()
    assert bare == [], f"a bare pid was signalled: {bare}"
    assert _runs(stranger.pid) and all(_runs(k) for k in skids)


# Through Haskap's own code with the stand-in CLI: the server records its boot id; a Kimi
# Code turn stopped by Stop ends interrupted; one turned off mid-turn ends with no ACP process
# left; the server ended by its record leaves nothing; a process of the test's that is no
# part of them is never signalled.
def test_stopping_kimi_code_with_the_stand_in_leaves_nothing_and_signals_nothing_else(kimi, mine):
    from harness.subscription import broker
    from tests.support.kimi_fixture import descendants
    from tests.support.kimi_world import reply_call

    bystander, bkids = _leader(group=1)
    mine.own(bystander, bkids)
    kimi.world.script = lambda body, n: (time.sleep(0.3), reply_call("mcp__haskap__check", {}))[1]
    kimi.sign_in()
    rec = ks.running()
    assert rec is not None and rec["boot"] == run_control.boot_id()
    server = ks.tree(rec["pid"])
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}

    # Stop: the turn is cancelled (session/cancel) and ends interrupted.
    s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                       instructions="Use the check tool.", tools_socket=None)
    stop = threading.Event()
    threading.Timer(1.0, stop.set).start()
    try:
        s.open()
        out = s.turn(text="Go.", images=[], output_schema=schema, cancelled=stop.is_set)
    finally:
        s.close()
    assert out["status"] == "interrupted", out
    assert descendants() <= server, "a Kimi Code session outlived its Stop"

    # Turned off mid-turn: its ACP process tree ends before cut returns.
    s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                       instructions="Use the check tool.", tools_socket=None)
    acp: set = set()
    try:
        s.open()
        acp = set(ks.tree(s.server.proc.pid))
        threading.Timer(1.0, s.cut).start()
        s.turn(text="Go.", images=[], output_schema=schema)
        deadline = time.monotonic() + 10
        while any(_runs(p) for p in acp) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert acp and not any(_runs(p) for p in acp), "an ACP process outlived the cut"
    finally:
        s.close()

    # The server, ended by its record.
    ks._kill(ks.running())
    deadline = time.monotonic() + 10
    while descendants() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not descendants() and ks.running() is None
    assert _runs(bystander.pid) and all(_runs(k) for k in bkids), "another process was signalled"
