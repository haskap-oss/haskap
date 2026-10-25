# harness/subscription/request_limit.py
# Purpose: Holds the run's model-request limit and a resume's approved scope before anything is sent, on the run's ledger.
# Used by: harness.subscription (plan_role, planning_requests), harness.runtime.proxy, harness.agents (roles,
#   sdk_stages), harness.loop (calls, engine), harness.record.rounds, harness.research.helper_search,
#   harness.ui (pause_words, scope_view), harness.github.drafts, harness.cli.
# Two guards, each checked before a request is sent. The request limit
# (``parameters.request_limit``, ``harness run|resume --request-limit N``; every run has
# one, its default from ``request_budget`` when none is given) is a hard count of model
# requests for the whole run, every role together (helpers, retries, nudges, follow-ups,
# a backup connection's turns). On a plan runtime each turn is given at most what the
# run has left, reserved in the run's ledger before it is sent, under one lock, and
# settled with what it reported; calls admitted at once (``admit``; an API call too,
# while it runs) each get a fair share (``reserve``), and a call stopped at its share
# goes on in its own session while requests are left (``plan_role``). On API keys and
# proxied subscriptions the egress proxy takes one request from the ledger before
# forwarding it (``take_one``) and refuses one past the limit; a call's step bound is
# lowered to what is left when it starts (``steps``). The ledger (``request_ledger``) is
# on disk under a file lock every process of the run shares, so the count holds across
# processes, a crash and a resume. The approved scope of a resume is the calls its work
# plan said it would make (``harness.record.work_plan``); a call the plan does not hold
# pauses the run before it is sent, until the person approves the larger resume
# (``harness resume --approve-larger``). Both pauses raise ``ScopePaused`` (ticket
# status ``paused_scope``, checkpoint ``kind: "resume_scope"``, a
# ``request_limit_paused`` record). Requests are counted, never priced.

from __future__ import annotations

import contextlib
import contextvars
import re
import threading
from collections import Counter
from dataclasses import dataclass, field

from harness.record.budget import BudgetExceeded
from harness.subscription import request_ledger

# The call being made in this context (set by sdk_stages.run_traced_role):
# role, round, whether a run of the lineage finished it, its stage.
CALL: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "haskap_request_limit_call", default=None)
# The requests this call was granted when it started on API keys (its step
# bound, lowered to what the run has left): read by roles._steps_for.
GRANT: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "haskap_request_limit_grant", default=None)
# The place of the plan call running in this context among the calls that
# share the run's request limit (``admit``): read by ``reserve``.
_SLOT: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "haskap_request_limit_slot", default=None)
# What the requests made in this context are for, beyond the call:
# the loop and its operation (harness.loop.engine), on every ledger line they
# write (a helper's, a retry's, a backup's alike), so the loop's count is the
# ledger's, never one of its own.
OP: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "haskap_request_limit_op", default=None)

STATUS = "paused_scope"
KIND = "resume_scope"
# Calls that are part of the call that asked for them: a helper is in the
# approved scope when that call was admitted to it in this run, or when the plan
# lists the helper itself (its requests count against the limit all the same).
PART_OF_CALL = ("helper",)


# The run paused before sending: the request limit is used (``reason`` "limit") or a
# call is outside the resume's approved plan ("outside"). Not a fault and not a reason
# to move to another connection (it carries no ``failure``); resumable with the
# person's approval.
class ScopePaused(BudgetExceeded):
    # Inputs: ``call`` is the call's note; ``used`` and ``limit`` the counts at the pause.
    def __init__(self, reason: str, detail: str, *, call: dict | None = None,
                 used: int = 0, limit: int | None = None, stage: str | None = None):
        self.reason, self.call = reason, dict(call or {})
        self.used, self.limit = int(used), limit
        super().__init__("request_limit" if reason == "limit" else KIND, float(used),
                         float(limit or used), "requests", stage=stage, detail=detail)

    # What the run's checkpoint records of this pause (kind ``resume_scope``, reason,
    # detail, the call, counts at the pause, the approved plan's sha256). A page shows
    # the run's counts from its ledger instead (harness.ui.scope_view).
    def checkpoint_extra(self) -> dict:
        return {"kind": KIND, "reason": self.reason, "detail": self.detail,
                "call": {k: self.call.get(k) for k in ("role", "round", "candidate_id", "stage",
                                                        "finished_before", "send")
                         if self.call.get(k) is not None},
                "used": self.used, "limit": self.limit,
                "plan_sha256": (STATE.scope or Scope()).sha256}


# Whether ``stop`` has ScopePaused's shape (scope, ``checkpoint_extra``, a string
# ``reason``).
def is_pause(stop) -> bool:
    return getattr(stop, "scope", "") in ("request_limit", KIND) and hasattr(
        stop, "checkpoint_extra") and isinstance(getattr(stop, "reason", None), str)


# What an approved resume plan allows: calls per (role, round), whether the rest of
# the workflow may still run (``rest_open``), and who approved it.
@dataclass
class Scope:
    sha256: str = ""
    # (role, round) -> calls the plan says may be sent there (asked again,
    # continued, or new at that place).
    allowed: Counter = field(default_factory=Counter)
    # The rest of the workflow runs (the run stopped before its end): new work
    # from the last round the lineage reached on (work_plan.passed) is in the plan.
    rest_open: bool = True
    approved_by: str = "the resume preview"
    # The last round a run of the lineage reached (work_plan.last_round); None
    # before the rounds.
    last_round: int | None = None

    # The scope of an approved work plan: one call per item it sends (or may ask again),
    # by (role, round), plus ``extra`` calls approved beyond it.
    @classmethod
    def of_plan(cls, plan: dict, *, extra: list[dict] | tuple = (),
                approved_by: str = "the resume preview") -> Scope:
        from harness.record import work_plan

        allowed: Counter = Counter()
        for it in plan.get("items") or []:
            if it.get("decision") in work_plan.SENDS or it.get("may_ask_again"):
                allowed[(str(it.get("role") or ""), it.get("round"))] += 1
        for it in extra:
            allowed[(str(it.get("role") or ""), it.get("round"))] += int(it.get("calls") or 1)
        return cls(sha256=str(plan.get("sha256") or ""), allowed=allowed,
                   rest_open=bool(plan.get("rest_open")), approved_by=approved_by,
                   last_round=work_plan.last_round(plan.get("items") or []))


# This process's view of the run's limit, scope and ledger (``STATE``), guarded by
# ``lock``. The ledger book is shared by every thread and, on disk, every process of
# the run. ``running`` tracks this process's admitted calls and their open
# reservations (other processes' calls are not known here, but their reservations are
# in the ledger).
class _State:
    # No limit, no scope, an in-memory ledger.
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.limit: int | None = None
        # The run's count (harness.subscription.request_ledger): on disk in
        # the run's folder once ``configure`` names it, shared by every
        # thread and process of the run under one file lock.
        self.book = request_ledger.Book()
        self.scope: Scope | None = None
        self.sent: Counter = Counter()
        # The places (role, round) whose calls this process admitted to the
        # approved scope: a helper is in it when the call that asked for it is.
        self.admitted: set[tuple] = set()
        self.audit = None
        self.tripped = False
        self.last_take = ""
        # The calls of this process admitted to run now (``admit``; plan and API):
        # place -> the turn reservations it holds open. Calls of other
        # processes of the run are not known here; their reservations are
        # in the ledger all the same.
        self.running: dict[int, int] = {}
        self.places = 0

    # Requests the book has counted (settled and taken).
    @property
    def used(self) -> int:
        return self.book.spent

    # Requests held by open reservations.
    @property
    def reserved(self) -> int:
        return self.book.reserved

    # Back to no limit, no scope and an in-memory ledger, under the lock.
    def reset(self) -> None:
        with self.lock:
            self.limit, self.book = None, request_ledger.Book()
            self.scope, self.sent, self.audit, self.tripped = None, Counter(), None, False
            self.admitted = set()
            self.last_take = ""
            self.running = {}


STATE = _State()


# Sets this run's limit and approved scope (``harness.cli`` once per run;
# ``harness.github.drafts`` for a drafting call's own record). With ``run_dir`` the
# count is kept in the run's ledger.
# Side effects: Resets ``STATE``; appends a ``limit`` line (with ``record``: who set it,
#   the default it came from) to the ledger.
def configure(*, limit: int | None, scope: Scope | None = None, audit=None,
              run_dir=None, record: dict | None = None) -> None:
    STATE.reset()
    with STATE.lock:
        STATE.limit = int(limit) if limit else None
        STATE.scope, STATE.audit = scope, audit
        STATE.book = request_ledger.Book(run_dir)
        with STATE.book.tx() as tx:
            tx.append({"op": "limit", "limit": STATE.limit, **(record or {})})


# Makes this process count against a run's own ledger and limit as its
# ``configure`` wrote them. With ``default``: a ledger with no limit yet (a Task
# Planner conversation's) is given that one, with ``record``, in the same held
# transaction, so a limit written meanwhile wins.
# Side effects: Resets ``STATE``; may append a ``limit`` line.
def attach(run_dir, *, default: int | None = None, record: dict | None = None,
           audit=None) -> None:
    STATE.reset()
    with STATE.lock:
        STATE.book, STATE.audit = request_ledger.Book(run_dir), audit
        with STATE.book.tx() as tx:
            if STATE.book.limit is None and default:
                tx.append({"op": "limit", "limit": int(default), **(record or {})})
            STATE.limit = STATE.book.limit


# Stops counting against any run in this process.
def reset() -> None:
    STATE.reset()


# Requests the run has left, open reservations deducted, after reading the ledger;
# None when there is no limit.
def left() -> int | None:
    with STATE.lock, STATE.book.tx():
        return None if STATE.limit is None else max(0, STATE.limit - STATE.used - STATE.reserved)


# Requests the run has counted (settled and taken), after reading the ledger.
def used() -> int:
    with STATE.lock, STATE.book.tx():
        return STATE.used


# The call in words ("Builder of round 2").
def _words(call: dict) -> str:
    from harness.record.work_plan import role_words

    role = role_words(str(call.get("role") or "")) if call.get("role") else "A call"
    rnd = call.get("round")
    return role + (f" of round {rnd}" if rnd is not None else "")


# The limit reached, in words that stay true after the pause: no count, since calls
# running at the pause may still settle requests after it (the page reads the counts
# from the ledger when it is shown; the RequestLimitPaused record keeps those at the
# pause). ``what`` is what found no room ("turn", "request").
def _limit_reached(what: str = "turn") -> str:
    if STATE.limit - STATE.used - STATE.reserved <= 0 and not STATE.reserved:
        return f"this run used its request limit of {STATE.limit} model requests"
    return (f"this run's request limit of {STATE.limit} model requests had no room for "
            f"another {what}" + (", with part of it reserved by calls running then"
                                 if STATE.reserved else ""))


# The pause sentences of earlier records, which said the counts at the pause, each with
# its timeless form (``_limit_reached``).
_COUNTED = (
    (re.compile(r"nothing is left of this run's request limit of (\d+) model requests "
                r"\(\d+ used, \d+ reserved by calls running now\)"),
     (r"this run's request limit of \1 model requests had no room for another turn, with "
      r"part of it reserved by calls running then")),
    (re.compile(r"this run used its request limit \(\d+ of (\d+) model requests\)"),
     r"this run used its request limit of \1 model requests"),
    (re.compile(r"this run has \d+ of its (\d+) model requests left, and they are held back"),
     r"what was left of this run's request limit of \1 model requests was held back"),
)


# Returns ``text`` with an earlier record's pause counts taken out, in the words a pause
# writes now; any other text unchanged.
def timeless(text: str) -> str:
    if "model requests" not in text:
        return text
    for pat, now in _COUNTED:
        text = pat.sub(now, text)
    return text


# Builds the ScopePaused to raise (not raised here) and records a
# ``RequestLimitPaused`` audit event (a record failure is ignored).
# Side effects: Marks the process ``tripped``.
def _pause(reason: str, detail: str, call: dict | None) -> ScopePaused:
    from harness.record import events

    stop = ScopePaused(reason, detail, call=call, used=STATE.used, limit=STATE.limit,
                       stage=(call or {}).get("stage"))
    STATE.tripped = True
    if STATE.audit is not None:
        try:
            STATE.audit.record(events.RequestLimitPaused(
                reason=reason, detail=detail, agent=str((call or {}).get("role") or ""),
                round=(call or {}).get("round"), used=STATE.used, reserved=STATE.reserved,
                limit=STATE.limit, plan_sha256=(STATE.scope or Scope()).sha256))
        except Exception:  # noqa: BLE001,S110 - the record never replaces the pause
            pass
    return stop


# The place (role, round) of the call that asked for the helper running in this context
# (harness.delegation.HELPER_NODE), or None outside a helper.
def _asked_by() -> tuple | None:
    from harness import delegation

    here = delegation.HELPER_NODE.get()
    return (str(here[1].role or ""), here[1].round) if here else None


# Why a call outside the approved scope pauses, in words, or "" when the scope holds it:
#   a place the plan lists with calls left; for a helper, the call that asked for it
#   admitted in this run; for new work (not a redo) with the rest of the workflow open,
#   a place from the last round the lineage reached on (work_plan.passed).
# Side effects: Counts the call against its place in ``STATE.sent`` and notes the place
#   as admitted.
def _outside(scope: Scope, call: dict, role: str, send: str) -> str:
    from harness.record import work_plan

    key = (role, call.get("round"))
    if role in PART_OF_CALL:
        asked = _asked_by()
        if asked is not None and asked in STATE.admitted:
            STATE.admitted.add(key)
            return ""
        if STATE.sent[key] < scope.allowed.get(key, 0):
            STATE.sent[key] += 1
            STATE.admitted.add(key)
            return ""
        return ("a helper " + (f"asked for by {_words({'role': asked[0], 'round': asked[1]})} "
                               if asked and asked[0] else "")
                + "is part of a call the approved plan does not include")
    redo = bool(call.get("finished_before")) or send == "continue"
    if STATE.sent[key] < scope.allowed.get(key, 0):
        STATE.sent[key] += 1
    elif redo:
        return (f"{_words(call)} was finished in an earlier run of this lineage and the "
                "approved plan takes it up, but this run would "
                + ("go on with it in its thread" if send == "continue" else "ask it again"))
    elif not scope.rest_open:
        return (f"{_words(call)} is new work the approved plan does not include (the run "
                "had reached its end)")
    elif work_plan.passed(role, call.get("round"), scope.last_round):
        return (f"{_words(call)} is new work the approved plan does not include (the earlier "
                f"runs had passed it: the rest of the workflow runs from round "
                f"{scope.last_round})")
    STATE.admitted.add(key)
    return ""


# Checks a call about to send its first request (``send``: "new", or "continue" for a
# finished call taken up and gone on with) against the approved scope and the limit.
# Errors: ScopePaused ("outside") when the scope does not hold the call (``_outside``:
#   no more calls at this (role, round) and a redo, new work once the run had ended or in
#   a part of the workflow the lineage had passed, or a helper of a call outside it);
#   ScopePaused ("limit") when nothing is left after reservations.
# Side effects: Counts the call against its (role, round) in ``STATE.sent``.
def before_send(send: str = "new") -> None:
    call = dict(CALL.get() or {})
    call["send"] = send
    role = str(call.get("role") or "")
    with STATE.lock, STATE.book.tx():
        scope = STATE.scope
        if scope is not None and role:
            why = _outside(scope, call, role, send)
            if why:
                raise _pause("outside", f"Paused before sending: {why}. Nothing was sent; "
                             "approve the larger resume to let it run.", call)
        if STATE.limit is not None and STATE.limit - STATE.used - STATE.reserved <= 0:
            raise _pause("limit", f"Paused before sending: {_limit_reached()}; "
                         f"{_words(call)} would need more.", call)


# This context's call (role, round, stage) and ``OP`` tags, as written on ledger lines.
def _call_note() -> dict:
    c = CALL.get() or {}
    return {**{k: c.get(k) for k in ("role", "round", "stage") if c.get(k) is not None},
            **(OP.get() or {})}


# The note this context's requests are written with, for a client whose requests
# another thread sends (the egress proxy's ``take_one(note=)``).
def call_note() -> dict:
    return _call_note()


# Context manager: requests made inside are tagged ``tag`` as well (``OP``), on top of
# any tag already set.
@contextlib.contextmanager
def tagged(**tag):
    tok = OP.set({**(OP.get() or {}), **tag})
    try:
        yield
    finally:
        OP.reset(tok)


# The run's requests whose note matches ``match``, by loop operation
# (``Book.usage``), as every process of the run wrote them.
def usage(**match) -> dict[str, int]:
    with STATE.lock, STATE.book.tx():
        return STATE.book.usage(**match)


# Admits a call to run now (a plan call, or an API call while it may send): until
# ``leave`` it is one of the calls that share what the run has left (``reserve``).
# Returns: (place, context token), for ``leave``.
def admit() -> tuple[int, contextvars.Token]:
    with STATE.lock:
        STATE.places += 1
        STATE.running[STATE.places] = 0
        return STATE.places, _SLOT.set(STATE.places)


# Ends an admitted call (``admitted`` from ``admit``; None: never admitted). The
# context variable is reset only in the context that set it.
def leave(admitted: tuple[int, contextvars.Token] | None) -> None:
    if admitted is None:
        return
    place, token = admitted
    with STATE.lock:
        STATE.running.pop(place, None)
    with contextlib.suppress(ValueError):
        # Reset only in the context that set it.
        _SLOT.reset(token)


# The most one turn may be given of ``free`` requests: an equal share between it and
# this process's other admitted calls that hold no reservation now (each may need
# ``margin`` too), at least 1 and at most ``free - margin``.
def _share(free: int, margin: int) -> int:
    me = _SLOT.get()
    n = 1 + sum(1 for place, held in STATE.running.items() if place != me and held <= 0)
    return max(1, min(free - margin, (free - n * margin) // n))


# Reserves a plan turn's requests in the run's ledger before it is sent.
# Inputs: ``want`` is the most the turn asks for (None: as much as allowed);
#   ``margin`` the requests its runtime may send past its grant before Haskap's stop
#   lands (``request_enforcement``), reserved with it so the limit holds even then.
# Returns: (Grant or None, whether the run's limit lowered it). Without a limit the
#   grant is ``want`` (still reserved; None when ``want`` is None). With one it is at
#   most ``_share`` of what is free, so reservations and use together never pass the
#   limit.
# Errors: ScopePaused ("limit") when nothing is free, or only the margin is.
# Side effects: Appends a ``reserve`` line; counts the reservation on the call's place.
def reserve(want: int | None, margin: int = 0) -> tuple[int | None, bool]:
    margin = max(0, int(margin or 0))
    with STATE.lock, STATE.book.tx() as tx:
        if STATE.limit is None:
            if want is None:
                return want, False
            # No limit to hold it to, and still written down before it is
            # sent: a turn never settled counts at what it was given.
            rid = request_ledger.new_id()
            tx.append({"op": "reserve", "id": rid, "n": int(want) + margin,
                       "call": _call_note(), **({"margin": margin} if margin else {})})
            g = request_ledger.Grant(int(want), rid)
            g.held = int(want) + margin
            return g, False
        free = STATE.limit - STATE.used - STATE.reserved
        if free <= 0:
            raise _pause("limit", f"Paused before sending: {_limit_reached()}.", CALL.get())
        if free - margin <= 0:
            raise _pause("limit", f"Paused before sending: what was left of this run's request "
                         f"limit of {STATE.limit} model requests was held back: on this "
                         f"connection a turn can send up to {margin} past its bound before "
                         "Haskap's stop lands.", CALL.get())
        share = _share(free, margin)
        got = share if want is None else min(int(want), share)
        rid = request_ledger.new_id()
        tx.append({"op": "reserve", "id": rid, "n": got + margin, "call": _call_note(),
                   **({"margin": margin} if margin else {})})
        g = request_ledger.Grant(got, rid)
        g.held = got + margin
        me = _SLOT.get()
        if me in STATE.running:
            STATE.running[me] += 1
            g.slot = me
        return g, (want is None or got < int(want))


# Settles a reserved turn with the ``spent`` requests its runtime reported. ``spent``
# None (nothing reported) counts it at its whole reservation (grant plus margin; 1
# with no grant), marked ``unreported``;
# ``reported`` below ``spent`` marks the difference as conservative. A turn is counted
# once however often this is called; with no reservation id a ``spend`` line is
# written instead.
# Side effects: Appends to the ledger; frees the call place's reservation count.
def settle(granted: int | None, spent: int | None, *, reported: int | None = None) -> None:
    rid = getattr(granted, "rid", "") or ""
    unreported = spent is None
    if unreported:
        spent = int(getattr(granted, "held", 0) or granted) if granted else 1
    with STATE.lock, STATE.book.tx() as tx:
        slot = getattr(granted, "slot", None)
        if slot in STATE.running and getattr(granted, "rid", "") in STATE.book.open:
            STATE.running[slot] = max(0, STATE.running[slot] - 1)
        n = max(0, int(spent or 0))
        said = ({"unreported": True} if unreported else
                {"reported": max(0, int(reported))} if reported is not None
                and int(reported) < n else {})
        if rid:
            tx.append({"op": "settle", "id": rid, "spent": n, **said})
        elif n:
            tx.append({"op": "spend", "id": request_ledger.new_id(), "n": n,
                       "call": _call_note(), **said})


# The pause a turn stopped at the run's limit (not its own bound) ends with.
# Returns: A ScopePaused ("limit"), not raised here; marks the process ``tripped``.
def limited_stop(spent: int) -> ScopePaused:
    with STATE.lock, STATE.book.tx():
        return _pause("limit", f"Paused: {_limit_reached()}; the agent's work so far is saved.",
                      CALL.get())


# An API call's step bound: its own, lowered to its ``GRANT`` when one is set (at
# least 1).
def steps(bound: int) -> int:
    g = GRANT.get()
    return bound if g is None else max(1, min(int(bound), int(g)))


# What an API call starting now may use, for ``GRANT``: ``bound`` or what is left,
# the smaller; None with no limit.
def grant_steps(bound: int) -> int | None:
    lf = left()
    return None if lf is None else min(int(bound), lf)


# Counts one request the egress proxy forwards (``rid``: its request id) in the run's
# ledger before it is sent.
# Inputs: ``note`` is the call it is for, as its client was given it (``call_note``);
#   else this context's.
# Returns: "" when counted; the refusal reason when the limit (with reservations) is
#   used, which also marks the process ``tripped``.
def take_one(rid: str = "", note: dict | None = None) -> str:
    with STATE.lock, STATE.book.tx() as tx:
        if STATE.limit is not None and STATE.used + STATE.reserved >= STATE.limit:
            STATE.tripped = True
            return f"{_limit_reached('request')}; not sent"
        rid = rid or request_ledger.new_id()
        tx.append({"op": "take", "id": rid, "n": 1,
                   "call": _call_note() if note is None else dict(note)})
        STATE.last_take = rid
        return ""


# Releases a request ``take_one`` counted (``rid``, else the last taken) that was
# refused before it was sent.
def untake(rid: str = "") -> None:
    with STATE.lock, STATE.book.tx() as tx:
        rid = rid or STATE.last_take
        if rid:
            tx.append({"op": "release", "id": rid})


# Whether the run has more than ``margin`` requests left for another turn (always
# True with no limit).
def room(margin: int = 0) -> bool:
    lf = left()
    return lf is None or lf > max(0, int(margin or 0))


# Whether this process stopped or refused something at the limit or scope.
def tripped() -> bool:
    with STATE.lock:
        return STATE.tripped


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
                   "cached": max(0, int(cached or 0)), "basis": basis, "call": _call_note()})


# Records a turn that sent requests but whose runtime reported no usage: tokens
# unknown, never 0.
def note_unknown_tokens(rid: str) -> None:
    with STATE.lock, STATE.book.tx() as tx:
        tx.append({"op": "tokens", "id": rid or request_ledger.new_id(), "input": 0,
                   "output": 0, "cached": 0, "basis": "unknown", "call": _call_note()})


# At a resume's start, records once what the runs it continues carried
# (``request_ledger.lineage_tokens``), so the task's token limit is the lineage's.
def note_lineage_tokens(info: dict) -> None:
    with STATE.lock, STATE.book.tx() as tx:
        if not STATE.book.tokens_before:
            tx.append({"op": "tokens_before", "input": int(info.get("input") or 0),
                       "output": int(info.get("output") or 0),
                       "unknown": int(info.get("unknown") or 0),
                       "runs": list(info.get("runs") or [])})


# The tokens the task's requests carried so far: this run's (every process's) and,
# in ``input`` and ``output``, the runs it continues too; ``run_input`` is this run's
# alone, ``before`` the earlier runs', ``unknown`` the runs and turns with no usage on
# record (``input`` is then a lower bound), ``held`` the input proxied requests in
# flight are measured to carry (``hold_tokens``; not in ``input``).
def tokens_used() -> dict:
    with STATE.lock, STATE.book.tx():
        own, before = dict(STATE.book.tokens), dict(STATE.book.tokens_before)
        held = STATE.book.held_tokens
    return _token_figures(own, before, held)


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
                   "call": _call_note()})
        return None


# Gives back the hold of request ``rid`` (hold_tokens) when it is still open: a request
# refused or answered with nothing on record. Writes nothing otherwise.
def release_tokens(rid: str) -> None:
    with STATE.lock, STATE.book.tx() as tx:
        if rid and rid in STATE.book.token_holds:
            tx.append({"op": "token_release", "id": rid})


__all__ = ("CALL", "GRANT", "KIND", "STATUS", "Scope", "ScopePaused", "admit", "attach",
           "before_send", "call_note", "configure", "hold_tokens", "is_pause", "leave", "left",
           "note_lineage_tokens", "note_tokens", "note_unknown_tokens", "release_tokens",
           "reserve", "reset", "room", "settle", "tagged", "take_one", "timeless", "tokens_used",
           "usage", "used")

