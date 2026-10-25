# harness/subscription/planning_requests.py
# Purpose: Counts and limits a Task Planner conversation's model requests in a request ledger of its own.
# Used by: harness.agents.spec, harness.cli, harness.runtime.record_scope, harness.ui.reader, harness.ui.server.
# The Task Planner's turns are taken before any run exists, so no run's request limit
# holds them. Each conversation therefore has a request ledger of its own, in a run's
# format and counted by the same code (``request_ledger``, ``request_limit``), at
# ``<tickets>/sessions/requests/<session id>/request_ledger.jsonl``. A process that
# takes the conversation's turns counts against it from ``begin`` (called from
# ``spec.metered_run``): plan turns, API requests through the egress proxy, helper
# searches, retries and moves to a backup model. The folder is
# written by the conversation's sandboxed turn (``record_scope``), so the count holds
# across turns, processes and restarts. The allowance is Settings, Execution's "Model
# requests per conversation" (``request_settings`` ``planning``); at it the turn
# pauses before sending (``request_limit.ScopePaused``), and "Approve the larger
# budget" (``approve_more``) doubles it. Default 100: recorded Task Planner calls used
# 3 to 13 requests each, a message may take up to 4 calls and a helper search up to
# 4, so three messages with one retry each plus searches come to
# about 86; 100 lets those finish and stops a runaway conversation well before one
# message's own bound. A run started from the conversation's task records what
# planning used once in its own ledger (``associate``: a ``planning`` line never
# counted against the run). Reading sends nothing to any provider.

from __future__ import annotations

import contextlib
import hashlib
from pathlib import Path

from harness.subscription import request_ledger

DIR = "requests"
KIND = "planning"
DEFAULT = 100        # request_settings.PLANNING_DEFAULT: the reasons are here
# The most "Approve the larger budget" raises a conversation to (a run's own
# most, harness.cli.MAX_REQUEST_LIMIT).
MOST = 10000
# The line a turn stopped at the allowance ends its stderr with: the page
# reads it (harness.ui.server.classify_turn_failure).
MARKER = "HASKAP_PLANNING_REQUESTS "
BASIS = ("Settings → Execution, model requests per conversation: every Task Planner turn, "
         "retry, search and picture reading of this conversation counts")
APPROVED_BY = "you (Approve the larger budget)"


# The conversation's ledger folder.
# Errors: Through ``spec_session.path_for`` (SessionError) for an invalid session id.
def folder(tickets_root: Path | str, session_id: str) -> Path:
    from harness.decide import spec_session

    spec_session.path_for(Path(tickets_root), session_id)
    return spec_session.sessions_root(Path(tickets_root)) / DIR / session_id


# Settings, Execution's "Model requests per conversation" (in a sandboxed turn,
# the value its supervisor handed in).
def default_allowance() -> int:
    from harness.runtime import request_settings

    return int(request_settings.current().planning)


# The ledger ``b`` (None: none yet) as ``usage`` reports it, with the limit "Approve
# the larger budget" would set (``new_limit``, twice the limit, at most ``MOST``).
def _usage(b: request_ledger.Book | None, default: int) -> dict:
    if b is None:
        return {"used": 0, "limit": default, "left": default, "unreported": 0, "open": 0,
                "default": default, "by": "default", "approved_larger": False,
                "new_limit": min(MOST, 2 * default)}
    lim = b.limit if b.limit is not None else default
    used = b.spent + b.reserved
    return {"used": used, "limit": lim, "left": max(0, lim - used),
            "unreported": b.unreported + b.reserved, "open": b.reserved, "default": default,
            "by": str(b.header.get("by") or "default"),
            "approved_larger": bool(b.header.get("approved_larger")),
            # What "Approve the larger budget" allows in all (``approve_more``).
            "new_limit": min(MOST, 2 * lim)}


# What the conversation used of its allowance.
# Returns: A dict with ``used`` (an unsettled reservation counts at what it was
#   given), ``limit``, ``left``, ``unreported``, ``open`` (held by a running turn or
#   one whose process died), ``default``, ``by``, ``approved_larger``, ``new_limit``.
def usage(tickets_root: Path | str, session_id: str) -> dict:
    return _usage(request_ledger.read(folder(tickets_root, session_id)), default_allowance())


# Makes this process count every request against ``session``'s conversation ledger
# (``request_limit.attach``), with the setting's allowance on the ledger's first
# line unless a larger one was approved since.
# Returns: ``usage`` after attaching.
# Side effects: Creates or opens the ledger; sets this process's request scope.
def begin(session, tickets_root: Path | str, *, audit=None, run_id: str = "") -> dict:
    from harness.subscription import request_limit

    d = folder(tickets_root, session.session_id)
    default = default_allowance()
    request_limit.attach(d, default=default, audit=audit, record={
        "by": "default", "kind": KIND, "default": default, "basis": BASIS,
        "session_id": session.session_id, **({"run_id": run_id} if run_id else {})})
    return usage(tickets_root, session.session_id)


# Stops this process counting against the conversation (``request_limit.reset``).
def end() -> None:
    from harness.subscription import request_limit

    request_limit.reset()


# Whether ``exc`` is a turn paused at the conversation's allowance.
def is_pause(exc) -> bool:
    from harness.subscription import request_limit

    return isinstance(exc, request_limit.ScopePaused) and exc.reason == "limit"


# The stderr line of a turn stopped at the allowance: ``MARKER`` plus used, limit and
# new_limit as JSON (read by the page).
def pause_marker(tickets_root: Path | str, session_id: str) -> str:
    import json

    u = usage(tickets_root, session_id)
    return MARKER + json.dumps({k: u[k] for k in ("used", "limit", "new_limit")}, sort_keys=True)


# The person's "Approve the larger budget": writes a ``limit`` line of twice the
# current limit (at most ``MOST``) to the ledger, recorded as theirs.
# Inputs: ``request_id`` makes a resent request approve once.
# Returns: ``usage``-shaped dict; ``duplicate`` True when the request was already applied.
# Side effects: Appends to the conversation's ledger under its transaction lock.
def approve_more(tickets_root: Path | str, session_id: str, *, request_id: str = "") -> dict:
    d = folder(tickets_root, session_id)
    default = default_allowance()
    book = request_ledger.Book(d)
    with book.tx() as tx:
        if request_id and book.header.get("request_id") == request_id:
            return {**_usage(book, default), "duplicate": True}
        cur = book.limit if book.limit is not None else default
        new = min(MOST, 2 * cur)
        if new > cur:
            tx.append({"op": "limit", "limit": new, "by": APPROVED_BY, "kind": KIND,
                       "approved_larger": True, "previous": cur, "default": default,
                       "session_id": session_id, "request_id": request_id})
    return _usage(book, default)


# Records in the run's own ledger, once, what the conversation that wrote the ticket
# used (a ``planning`` line with its count, limit, ledger path and sha256).
# Returns: The planning line as ``of`` shows it, or None when no conversation wrote
#   the ticket or its session id is invalid.
# Side effects: Appends to the run's ledger.
def associate(run_dir: Path | str, tickets_root: Path | str, ticket_path) -> dict | None:
    from harness.decide import spec_session

    if not ticket_path:
        return None
    sid = spec_session.session_id_for_ticket(Path(tickets_root), ticket_path)
    if not sid:
        return None
    try:
        d = folder(tickets_root, sid)
    except spec_session.SessionError:
        return None
    u = usage(tickets_root, sid)
    digest = ""
    with contextlib.suppress(OSError):
        digest = hashlib.sha256((d / request_ledger.FILE).read_bytes()).hexdigest()
    book = request_ledger.Book(run_dir)
    with book.tx() as tx:
        if book.planning:
            return of(book.planning)
        tx.append({"op": "planning", "session_id": sid, "requests": u["used"],
                   "unreported": u["unreported"], "limit": u["limit"],
                   "ledger": f"sessions/{DIR}/{sid}/{request_ledger.FILE}",
                   "ledger_sha256": digest})
    return of(book.planning)


# A run ledger's ``planning`` line as shown, or None.
def of(rec: dict | None) -> dict | None:
    if not rec:
        return None
    return {k: rec.get(k) for k in ("session_id", "requests", "unreported", "limit", "ledger",
                                    "ledger_sha256")}


# The planning a run (or the first run of its lineage that has one) was started from.
def of_run(run_dir: Path | str) -> dict | None:
    from harness.record import lineage

    dirs = [Path(run_dir)]
    with contextlib.suppress(Exception):
        dirs = list(lineage.dirs(Path(run_dir))) or dirs
    for d in dirs:
        b = request_ledger.read(d)
        if b is not None and b.planning:
            return of(b.planning)
    return None


__all__ = ("DEFAULT", "DIR", "KIND", "MARKER", "approve_more", "associate", "begin",
           "default_allowance", "end", "folder", "is_pause", "of_run", "pause_marker", "usage")
