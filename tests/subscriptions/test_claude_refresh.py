# tests/subscriptions/test_claude_refresh.py
# Purpose: Checks that the Claude plan's sign-in is renewed once when several Claude Code
#   processes Haskap starts find it expired at the same time (harness.subscription.claude_code.
#   SignInHold): the pinned Claude Code, unmodified, against the local stand-in for Anthropic
#   (tests/support/claude_standin.py), whose refresh tokens rotate (a spent one is refused, as
#   Anthropic's are) and which refuses every token issued before the renewal; and that the hold
#   itself is one holder at a time across threads and processes, let go when its holder dies.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys
import threading
import time

import pytest

from harness.providers import quota_claude
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as cr
from tests.subscriptions.test_claude_runtime import (  # noqa: F401 - the fixture
    _turn,
    world,
)
from tests.support.claude_standin import needs_claude_code

# The dormant sign-in path the provider rules keep Haskap from using, exercised against the
# stand-in only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401


# Returns: The token requests the stand-in was sent (sign-in exchanges and renewals).
def _token_requests(w) -> list[dict]:
    return [r for r in w.requests if r["path"].split("?")[0] == "/v1/oauth/token"]


# Leaves the stand-in's sign-in expired as Claude Code reads it: its stored access token past
# its expiry (issued with a lifetime of a second), and refused by the stand-in, as every token
# issued before is. The short-lived token is stored by the renewals of the usage read (its
# request refused, then its token too short-lived), which ends only after them, so no Claude
# Code is left mid-renewal (a Claude Code ended mid-renewal leaves the next one waiting for it).
# Returns: how many token requests were sent so far.
def _expire_signin(w) -> int:
    w.queue({"text": "first"})
    _turn()
    w.lifetimes = [1] * 5
    w.expire()
    renewals = len(_token_requests(w))
    quota_claude.get_usage()
    assert len(_token_requests(w)) > renewals
    w.lifetimes = []
    time.sleep(2)
    w.expire()
    return len(_token_requests(w))


# Runs each of jobs at once on threads. Returns: what each returned.
def _together(*jobs) -> list:
    outs: list = [None] * len(jobs)

    def one(i):
        outs[i] = jobs[i]()

    threads = [threading.Thread(target=one, args=(i,)) for i in range(len(jobs))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(240)
    return outs


# Two turns that start together on an expired sign-in: exactly one renewal, and both turns are
# answered (the stand-in answers only the renewed token, so both used it).
@pytest.mark.toolchain
@needs_claude_code()
def test_two_turns_on_an_expired_sign_in_renew_it_once(world):  # noqa: F811
    before = _expire_signin(world)
    outs = _together(lambda: _turn()[2], lambda: _turn()[2])
    assert [(o.status, cr.failure_of(o)) for o in outs] == [("completed", None)] * 2, [
        (o.error or {}).get("message") for o in outs]
    assert len(_token_requests(world)) - before == 1


# A turn, the plan's usage read and a sign-in status read at once on an expired sign-in: one
# renewal, and each answered.
@pytest.mark.toolchain
@needs_claude_code()
def test_a_turn_and_the_usage_and_status_reads_renew_it_once(world):  # noqa: F811
    before = _expire_signin(world)
    turn, usage, status = _together(lambda: _turn()[2], quota_claude.get_usage, cc.auth_status)
    assert (turn.status, cr.failure_of(turn)) == ("completed", None), turn.error
    assert "rate_limits" in usage and status["loggedIn"] is True
    assert len(_token_requests(world)) - before == 1


# One holder at a time, across threads of one process: the second waits for the first's release.
def test_the_hold_is_one_at_a_time_across_threads(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    order: list[str] = []
    first = cc.SignInHold()
    assert first.held and (tmp_path / "claude-code" / cc.SIGNIN_LOCK).exists()

    def second():
        with cc.SignInHold() as h:
            order.append(f"second held={h.held}")

    t = threading.Thread(target=second)
    t.start()
    time.sleep(0.3)
    order.append("first released")
    first.release()
    first.release()
    t.join(5)
    assert order == ["first released", "second held=True"]
    # A profile whose sign-in is never renewed (a key) takes nothing.
    assert not cc.SignInHold(cc.GLM_CODING).held


# One holder at a time across processes, and a holder that dies lets it go at once; a hold
# kept past its longest is due for release.
def test_the_hold_is_one_at_a_time_across_processes(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    holder = subprocess.Popen(
        [sys.executable, "-c", ("import time\n"
                                "from harness.subscription import claude_code as cc\n"
                                "h = cc.SignInHold()\nprint(h.held, flush=True)\n"
                                "time.sleep(60)\n")],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "True"
        waiting = cc.SignInHold(wait=0.3)
        assert not waiting.held and waiting.waited >= 0.3
    finally:
        holder.kill()
        holder.wait(10)
    after = cc.SignInHold(wait=5)
    assert after.held and after.waited < 5 and not after.due()
    after.release()
    short = cc.SignInHold(hold=0.0)
    time.sleep(0.01)
    assert short.due()
    short.release()


# `claude auth status` (Haskap's check before each turn) on an expired sign-in starts renewing
# it and exits, leaving Claude Code's renewal mark: the turn started right after still runs, and
# the sign-in is renewed.
@pytest.mark.toolchain
@needs_claude_code()
def test_a_turn_right_after_a_status_read_on_an_expired_sign_in_runs(world):  # noqa: F811
    before = _expire_signin(world)
    assert cc.auth_status()["loggedIn"] is True
    out = _turn()[2]
    assert (out.status, cr.failure_of(out)) == ("completed", None), out.error
    assert len(_token_requests(world)) > before


# Reading the models or the usage on an expired sign-in never signs the person out, however late the answer
# to the renewal comes: the old sign-in is spent by then, so the Claude Code that reads is left to store the
# new one.
@pytest.mark.toolchain
@needs_claude_code()
@pytest.mark.parametrize("read", [cc.supported_models, quota_claude.get_usage], ids=["models", "usage"])
def test_a_read_whose_renewal_is_answered_late_keeps_the_sign_in(world, read):  # noqa: F811
    before = _expire_signin(world)
    world.renewal_held = 6
    read()
    assert len(_token_requests(world)) == before + 1
    world.renewal_held = 0
    world.queue({"text": "still signed in"})
    out = _turn()[2]
    assert (out.status, cr.failure_of(out)) == ("completed", None), out.error
    assert len(_token_requests(world)) == before + 1


# A Claude Code that has answered and is in a renewal is waited for, but not for ever, and not once it has gone.
def test_a_renewal_is_waited_for_while_its_claude_code_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    mark = cc.signin_dir() / cc.CLAUDE_MARK
    mark.mkdir(parents=True)
    monkeypatch.setattr(cc, "RENEWAL_WAIT", 1.0)
    monkeypatch.setattr(cc, "_mark_left", lambda _mark: False)

    def waited(proc) -> float:
        began = time.monotonic()
        cc.renewal_ended(proc)
        return time.monotonic() - began

    going = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert waited(going) >= 1.0
        threading.Timer(0.3, mark.rmdir).start()
        assert 0.2 < waited(going) < 0.9
        assert waited(going) < 0.2
        mark.mkdir()
    finally:
        going.kill()
        going.wait(10)
    assert waited(going) < 0.2


# A renewal mark whose owner has ended is let go of; one whose owner runs is waited for; one
# with no owner record is let go of once it has had none for a while.
def test_a_renewal_mark_left_by_an_ended_process_is_let_go(tmp_path, monkeypatch):
    import json
    import os

    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setattr(cc, "CLAUDE_MARK_WAIT", 1.0)
    cc.prepare()
    config = cc.signin_dir()
    mark, owner = config / cc.CLAUDE_MARK, config / cc.CLAUDE_MARK_OWNER
    # Claude Code's name for where its pid is: a pid namespace on Linux, the computer on
    # Windows (one set of pids for every sandbox).
    if sys.platform == "win32":
        import socket

        mine, prefix, elsewhere = "win32:" + socket.gethostname().lower(), "", "win32:another-pc"
    else:
        mine, prefix, elsewhere = os.readlink("/proc/self/ns/pid"), "linux::", "pid:[1]"

    def left(pid: int, domain: str) -> None:
        mark.mkdir(exist_ok=True)
        owner.write_text(json.dumps({"pid": pid, "pidDomain": prefix + domain}), encoding="utf-8")

    # Its owner's process is this one: it runs, so the mark is waited for, and kept.
    left(os.getpid(), mine)
    with cc.SignInHold(wait=5) as h:
        assert h.held and h.waited >= 1.0 and mark.exists()
    # Its owner's process has ended (in this namespace, or in a sandbox no process is in; on
    # Windows only this computer's: another's is waited for).
    gone = subprocess.Popen([sys.executable, "-c", "0"])
    gone.wait()
    if sys.platform == "win32":
        left(gone.pid, elsewhere)
        with cc.SignInHold(wait=5) as h:
            assert h.held and h.waited >= 1.0 and mark.exists()
    for pid, domain in ((gone.pid, mine),) + (() if sys.platform == "win32" else ((2, elsewhere),)):
        left(pid, domain)
        with cc.SignInHold(wait=5) as h:
            assert h.held and h.waited < 1.0 and not mark.exists() and not owner.exists()
    # No owner record: let go of once it has had none for CLAUDE_MARK_UNOWNED seconds.
    monkeypatch.setattr(cc, "CLAUDE_MARK_UNOWNED", 0.3)
    mark.mkdir()
    with cc.SignInHold(wait=5) as h:
        assert h.held and not mark.exists()
