# harness/subscription/account_slots.py
# Purpose: Limits plan sessions per subscription account across runs on this computer, with flock-held lock files.
# Used by: harness.subscription.plan_role, harness.subscription.broker, harness.subscription.continuation,
#   harness.research.helper_search.
# ``plan_role`` counts the plan sessions of one run process. This module counts them
# per subscription account (``account_of``: the ChatGPT plan, the Claude subscription,
# the GLM Coding Plan, Kimi Code; each on its own) across every run, conversation turn
# and helper on this computer. A place is one of ``cap()`` lock files under
# ``paths.state_dir()/plan-slots``, held with ``flock`` for as long as a session holds
# its place in the run's own gate. The kernel releases a lock when its holder exits,
# so a crashed or killed run frees its place at once. ``HASKAP_PLAN_MAX_CONCURRENT``
# sets the places per account (``plan_role`` passes its ``PLAN_CONCURRENCY``, 2, as
# the default; at most ``MAX``). A sandboxed run cannot see the state folder: its
# places are taken by the run's plan broker outside it (``op: slot``) and held while
# the run keeps that connection open. A session that finds every place taken polls
# every ``POLL_SECONDS`` and puts the wait on the run's record (``WAITING``). Not
# counted: other computers, and the providers' own apps used directly with the same
# account.

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import socket
import time
from contextvars import ContextVar
from pathlib import Path

DEFAULT = 2
MAX = 16
ENV = "PLAN_MAX_CONCURRENT"          # HASKAP_PLAN_MAX_CONCURRENT
POLL_SECONDS = 0.5
DIR = "plan-slots"
# The account a plan provider's sessions use (``broker.ROUTE_OF``, kept here
# so this module imports nothing of the broker's).
_ACCOUNT_OF = {"openai": "chatgpt", "chatgpt": "chatgpt", "kimi-code-signin": "kimi-code",
               "kimi-code": "kimi-code", "claude-code": "claude-code", "glm-coding": "glm-coding"}
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")
# The current call's ``{"run_id", "note"}``: who holds a place (shown to a run
# that waits for it) and how a wait is put on the run's record
# (``note(outcome, account=, cap=, held_by=, waited_seconds=)``).
WAITING: ContextVar[dict | None] = ContextVar("haskap_account_waiting", default=None)


# The account (subscription route) a plan provider id's sessions use; an unknown id
# is its own account.
def account_of(provider: str) -> str:
    return _ACCOUNT_OF.get(provider, provider)


# The places per account: ``HASKAP_PLAN_MAX_CONCURRENT`` when it is a whole number
# of at least 1 (capped at ``MAX``), else ``default``.
def cap(default: int = DEFAULT) -> int:
    from harness.paths import env

    raw = (env(ENV, "") or "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return min(int(raw), MAX)
    return default


# One place held: a locked file (in this process) or an open connection to the run's
# broker (which holds the file), or neither when no place was needed. ``release`` is
# idempotent and also runs when the object is collected.
class Slot:
    # Keeps the account and the held file descriptor or broker socket.
    def __init__(self, account: str, *, fd: int | None = None, sock: socket.socket | None = None):
        self.account, self.fd, self.sock = account, fd, sock

    # Gives the place back: empties and unlocks the file, or closes the broker
    # connection. OS errors are ignored.
    def release(self) -> None:
        fd, self.fd = self.fd, None
        if fd is not None:
            with contextlib.suppress(OSError):
                os.ftruncate(fd, 0)
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)
        sock, self.sock = self.sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()

    # Releases a place nobody holds any more.
    def __del__(self):  # a place is never kept by an object nobody holds
        with contextlib.suppress(Exception):
            self.release()


# ``<state>/plan-slots``, created with mode 0700 when missing.
def _folder() -> Path:
    from harness.paths import state_dir

    d = state_dir() / DIR
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


# The account's ``n`` lock file paths (account name made filename-safe).
def _files(account: str, n: int) -> list[Path]:
    d = _folder()
    return [d / f"{_SAFE.sub('_', account)}.{i}.lock" for i in range(n)]


# Takes one of the account's ``n`` places now, without waiting.
# Returns: A Slot holding the locked file, which records ``holder``, this pid and the
#   time; None when all are held.
# Errors: OSError through ``os.open`` when a lock file cannot be created.
def try_local(account: str, n: int, holder: dict | None = None) -> Slot | None:
    for p in _files(account, n):
        fd = os.open(p, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            continue
        with contextlib.suppress(OSError):
            os.ftruncate(fd, 0)
            os.pwrite(fd, json.dumps({**(holder or {}), "pid": os.getpid(),
                                      "since": time.time()}).encode(), 0)
        return Slot(account, fd=fd)
    return None


# Who holds the account's places now, as each lock file records it: the run id, or
# "process <pid>" for a holder that is not a run.
def holders(account: str, n: int) -> list[str]:
    out = []
    for p in _files(account, n):
        try:
            raw = p.read_text()
            who = json.loads(raw) if raw.strip() else {}
        except (OSError, ValueError):
            who = {}
        if who:
            out.append(str(who.get("run_id") or f"process {who.get('pid')}"))
    return out


# Asks the run's broker over its socket to take a place on ``provider``'s account.
# Returns: (Slot holding the open connection, []) when held; (None, holders) when the
#   broker answers ``held: false``; (empty Slot, []) when the broker cannot be reached,
#   answers without ``held``, or refuses the request (``refused``: a wrong key or an
#   unknown provider): it cannot open a session then either, and polling would never end.
# Side effects: Sends the broker key (``KEY_ENV``) on the socket.
def _try_remote(path: str, provider: str, holder: dict) -> tuple[Slot | None, list[str]]:
    from harness.runtime.credentials import secret_for
    from harness.subscription.broker import KEY_ENV

    key = os.environ.get(KEY_ENV) or secret_for(KEY_ENV) or ""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(10)
        sock.connect(path)
        f = sock.makefile("rw", encoding="utf-8")
        f.write(json.dumps({"op": "slot", "key": key, "provider": provider,
                            "run_id": str(holder.get("run_id") or "")}) + "\n")
        f.flush()
        reply = json.loads(f.readline() or "{}")
    except (OSError, ValueError):
        sock.close()
        return Slot(account_of(provider)), []
    if reply.get("held"):
        sock.settimeout(None)
        return Slot(account_of(provider), sock=sock), []
    sock.close()
    if "held" not in reply or reply.get("refused"):
        return Slot(account_of(provider)), []
    return None, [str(h) for h in reply.get("holders") or []]


# A place on ``provider``'s account now: through the run's broker when
# ``SOCKET_ENV`` is set (inside a sandbox), from the lock files otherwise.
# Returns: (Slot, []) or (None, who holds the places).
def try_take(provider: str, n: int, holder: dict | None = None) -> tuple[Slot | None, list[str]]:
    from harness.subscription.broker import SOCKET_ENV

    holder = holder or {}
    path = os.environ.get(SOCKET_ENV)
    if path:
        return _try_remote(path, provider, holder)
    account = account_of(provider)
    slot = try_local(account, n, holder)
    return slot, ([] if slot is not None else holders(account, n))


# A place on ``provider``'s account, waiting for one when all are held.
# Returns: The Slot.
# Side effects: Polls every ``POLL_SECONDS``; calls the ``WAITING`` context's ``note``
#   with "waiting" and "admitted" (its errors are ignored).
async def take(provider: str, n: int) -> Slot:
    ctx = WAITING.get() or {}
    holder = {"run_id": ctx.get("run_id") or os.environ.get("HASKAP_SANDBOX_RUN_ID") or ""}
    slot, held_by = try_take(provider, n, holder)
    if slot is not None:
        return slot
    note = ctx.get("note")
    started = time.monotonic()
    if note is not None:
        with contextlib.suppress(Exception):    # the record must not end the call
            note("waiting", account=account_of(provider), cap=n, held_by=held_by)
    while slot is None:
        await asyncio.sleep(POLL_SECONDS)
        slot, _ = try_take(provider, n, holder)
    if note is not None:
        with contextlib.suppress(Exception):
            note("admitted", account=account_of(provider), cap=n, held_by=[],
                 waited_seconds=round(time.monotonic() - started, 3))
    return slot


# A plan subscription's places in one run process (the semaphore), each also a place
# on the account across runs (``take``): ``acquire`` waits for both and ``release``
# gives both back. ``reserve`` takes a process place only, for a rate refusal that
# lowered the count (``plan_role.throttle``); it is never given back and holds no file.
class AccountGate(asyncio.Semaphore):
    # A gate of ``value`` places for ``provider``.
    def __init__(self, provider: str, value: int):
        super().__init__(value)
        self.provider, self.places = provider, value
        self._slots: list[Slot] = []

    # Takes a place of this process alone (no account place).
    async def reserve(self) -> bool:
        return await super().acquire()

    # Takes a place of this process, then one of the account's (waiting for it); the
    # first is given back if the second fails or is cancelled.
    # Returns: True.
    async def acquire(self) -> bool:
        await super().acquire()
        try:
            slot = await take(self.provider, self.places)
        except BaseException:
            super().release()
            raise
        self._slots.append(slot)
        return True

    # Gives back one account place (the last taken) and one place of this process.
    def release(self) -> None:
        if self._slots:
            self._slots.pop().release()
        super().release()
