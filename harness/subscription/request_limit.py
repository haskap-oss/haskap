# harness/subscription/request_limit.py
# Purpose: The model requests and tokens of this process's calls, counted in a ledger before
#   anything is sent, and the input tokens held for a request against the task token limit.
# Used by: harness.runtime.proxy (take_one, untake, note_tokens, hold_tokens, release_tokens),
#   harness.runtime.realtime (take_one, untake), harness.providers.search.helper_search and
#   key_search (reserve, settle, take_one, untake).
# Every request the egress proxy forwards is counted before it is sent (take_one) and given
# back when it is refused after all (untake); a plan turn is written down at what it was given
# before it is sent (reserve) and settled with what it reported (settle). The input tokens a
# request carries are held under the task token limit (hold_tokens; token_enforcement) until
# its tokens line settles them. The ledger (``request_ledger``) holds the count under one lock.

from __future__ import annotations

import threading

from harness.subscription import request_ledger


# This process's ledger, guarded by ``lock``.
class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.book = request_ledger.Book()
        self.last_take = ""


STATE = _State()


# Writes down a plan turn given ``want`` requests before it is sent (``margin`` more that
# its runtime may send past its bound before the stop lands).
# Returns: (the grant: ``want`` as a request_ledger.Grant holding its reservation, or None
#   when ``want`` is None; False).
# Side effects: Appends a ``reserve`` line.
def reserve(want: int | None, margin: int = 0) -> tuple[int | None, bool]:
    margin = max(0, int(margin or 0))
    if want is None:
        return want, False
    with STATE.lock, STATE.book.tx() as tx:
        rid = request_ledger.new_id()
        tx.append({"op": "reserve", "id": rid, "n": int(want) + margin, "call": {},
                   **({"margin": margin} if margin else {})})
        g = request_ledger.Grant(int(want), rid)
        g.held = int(want) + margin
        return g, False


# Settles a reserved turn with the ``spent`` requests its runtime reported. ``spent``
# None (nothing reported) counts it at its whole reservation (grant plus margin; 1
# with no grant), marked ``unreported``;
# ``reported`` below ``spent`` marks the difference as conservative. A turn is counted
# once however often this is called; with no reservation id a ``spend`` line is
# written instead.
# Side effects: Appends to the ledger.
def settle(granted: int | None, spent: int | None, *, reported: int | None = None) -> None:
    rid = getattr(granted, "rid", "") or ""
    unreported = spent is None
    if unreported:
        spent = int(getattr(granted, "held", 0) or granted) if granted else 1
    with STATE.lock, STATE.book.tx() as tx:
        n = max(0, int(spent or 0))
        said = ({"unreported": True} if unreported else
                {"reported": max(0, int(reported))} if reported is not None
                and int(reported) < n else {})
        if rid:
            tx.append({"op": "settle", "id": rid, "spent": n, **said})
        elif n:
            tx.append({"op": "spend", "id": request_ledger.new_id(), "n": n,
                       "call": {}, **said})


# Counts one request the egress proxy forwards (``rid``: its request id) before it is sent.
# Inputs: ``note`` is the call it is for, as its client was given it.
# Returns: "" (counted).
def take_one(rid: str = "", note: dict | None = None) -> str:
    with STATE.lock, STATE.book.tx() as tx:
        rid = rid or request_ledger.new_id()
        tx.append({"op": "take", "id": rid, "n": 1, "call": dict(note or {})})
        STATE.last_take = rid
        return ""


# Releases a request ``take_one`` counted (``rid``, else the last taken) that was
# refused before it was sent.
def untake(rid: str = "") -> None:
    with STATE.lock, STATE.book.tx() as tx:
        rid = rid or STATE.last_take
        if rid:
            tx.append({"op": "release", "id": rid})


# Records the tokens one turn (``rid``: its reservation) or one proxied request
# carried, for the task token limit (``token_enforcement``); counted once per id.
# Nothing is written when both input and output are 0.
def note_tokens(rid: str, *, input: int, output: int = 0, cached: int = 0,
                basis: str = "reported") -> None:
    if not (input or output):
        return
    with STATE.lock, STATE.book.tx() as tx:
        tx.append({"op": "tokens", "id": rid or request_ledger.new_id(),
                   "input": max(0, int(input or 0)), "output": max(0, int(output or 0)),
                   "cached": max(0, int(cached or 0)), "basis": basis, "call": {}})


# tokens_used()'s answer from the book's own and earlier runs' tokens and the held input.
def _token_figures(own: dict, before: dict, held: int) -> dict:
    b_in, b_out = int(before.get("input") or 0), int(before.get("output") or 0)
    return {**own, "run_input": own["input"], "run_output": own["output"], "before": b_in,
            "input": own["input"] + b_in, "output": own["output"] + b_out,
            "unknown": int(own.get("unknown") or 0) + int(before.get("unknown") or 0),
            "held": int(held)}


# Holds ``n`` input tokens for one proxied request (``rid``: its request id) about to be
# sent, when what the task's requests carried (tokens_used's ``input``) and what the
# requests in flight hold leave room for it under ``allowed``. The check and the hold are
# one change of the ledger, under its lock (every thread and process of the run), so
# requests sent at once cannot pass the limit together. The request's ``tokens`` line
# (note_tokens, the same ``rid``) settles the hold; release_tokens gives it back.
# Returns: None when held; else tokens_used()'s figures as they stood (the refusal's).
def hold_tokens(rid: str, n: int, allowed: int) -> dict | None:
    with STATE.lock, STATE.book.tx() as tx:
        got = _token_figures(dict(STATE.book.tokens), dict(STATE.book.tokens_before),
                             STATE.book.held_tokens)
        if got["input"] + got["held"] + max(0, int(n)) > allowed:
            return got
        tx.append({"op": "token_hold", "id": rid, "input": max(0, int(n)),
                   "call": {}})
        return None


# Gives back the hold of request ``rid`` (hold_tokens) when it is still open: a request
# refused or answered with nothing on record. Writes nothing otherwise.
def release_tokens(rid: str) -> None:
    with STATE.lock, STATE.book.tx() as tx:
        if rid and rid in STATE.book.token_holds:
            tx.append({"op": "token_release", "id": rid})
