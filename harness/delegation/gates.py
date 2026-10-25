# harness/delegation/gates.py
# Purpose: The concurrency gates a role call holds, lent to its helpers while it waits.
# Used by: harness.agents.roles, harness.agents.sdk_stages, harness.subscription.plan_role,
#   harness.delegation.
#
# A role call holds a place in its provider's gate (roles._provider_gate) or
# the plan's (plan_role._gate) for as long as its conversation runs. A helper
# is a role call on the same route and needs a place in the same gate, so the
# gates bound an account's concurrent sessions across the whole task tree.
#
# An agent waiting for its helpers makes no model request. If it kept its
# place, a gate full of waiting agents would leave none for their helpers. So
# while the delegate tool waits, the agent's places are lent (released) and
# taken back before its conversation goes on. holding() takes a place; lend()
# and take_back() run on the tool's worker thread. A call that ends while its
# place is lent does not release it a second time.

from __future__ import annotations

import asyncio
import contextlib
import threading
from contextvars import ContextVar

# The gates the current role call holds, when it may delegate: the list its
# delegation parent shares with the ``delegate`` tool. None otherwise.
HELD: ContextVar[list | None] = ContextVar("haskap_held_gates", default=None)
# How long one attempt to take a lent place back waits before it checks the
# event loop is still there to give it.
_TAKE_BACK_POLL = 1.0


# One place a role call holds in one gate: its semaphore and event loop,
# whether it is lent now, and whether the call has ended (closed). lock guards
# lent and closed across threads.
class Held:
    # Records the semaphore and loop; not lent, not closed.
    def __init__(self, sem: asyncio.Semaphore, loop: asyncio.AbstractEventLoop) -> None:
        self.sem, self.loop = sem, loop
        self.lent = False
        self.closed = False
        self.lock = threading.Lock()


# Acquires sem for the duration of the block and registers the place in HELD
# (when the call may delegate) so the delegate tool can lend it.
# Side effects: On exit, marks the place closed, unregisters it, and releases
#   the semaphore unless the place is lent at that moment.
@contextlib.asynccontextmanager
async def holding(sem: asyncio.Semaphore):
    await sem.acquire()
    held = Held(sem, asyncio.get_running_loop())
    places = HELD.get()
    if places is not None:
        places.append(held)
    try:
        yield
    finally:
        with held.lock:
            held.closed = True
            lent = held.lent
        if places is not None:
            with contextlib.suppress(ValueError):
                places.remove(held)
        if not lent:
            sem.release()


# Releases each open, unlent place in places on its loop (from a worker
# thread); a place whose loop is gone is skipped.
# Returns: The places lent, for take_back().
def lend(places: list | None) -> list[Held]:
    out: list[Held] = []
    for held in list(places or ()):
        with held.lock:
            if held.closed or held.lent:
                continue
            held.lent = True
        try:
            held.loop.call_soon_threadsafe(held.sem.release)
        except RuntimeError:          # the loop is gone: nothing to lend to
            with held.lock:
                held.lent = False
            continue
        out.append(held)
    return out


# Re-acquires each lent place on its loop before the caller goes on (from a
# worker thread), polling every _TAKE_BACK_POLL seconds; stops when the loop is
# closed or not running. A place whose call ended meanwhile is released again
# at once.
def take_back(lent: list[Held]) -> None:
    for held in lent:
        got = False
        while not got:
            if held.loop.is_closed() or not held.loop.is_running():
                break
            try:
                fut = asyncio.run_coroutine_threadsafe(held.sem.acquire(), held.loop)
            except RuntimeError:
                break
            try:
                got = bool(fut.result(timeout=_TAKE_BACK_POLL))
            except TimeoutError:
                fut.cancel()
                # A cancel that lost the race to the acquire still took it.
                with contextlib.suppress(Exception):
                    got = fut.done() and not fut.cancelled() and bool(fut.result(timeout=0))
            except Exception:  # noqa: BLE001 - the loop is closing: nothing to take back
                break
        with held.lock:
            held.lent = False
            give_back = got and held.closed
        if give_back:
            with contextlib.suppress(RuntimeError):
                held.loop.call_soon_threadsafe(held.sem.release)
