# harness/record/budget.py
# Purpose: The budget ledger: what a run has spent and reserved, and what it may still start or send.
# Used by: harness.entries.step, harness.haskap_agents.gateway, harness.haskap_agents.paid_search,
#   harness.host.cli, harness.host.graph, harness.host.needs_you and 3 other modules.
# Two layers with different jobs:
# 1. Call admission (`admit`, `admit_child`, `open_batch`) is planning. A call (one
#    role's conversation) starts only when the run's working allowance (and its stage's
#    ceiling, when set) can give it a useful ceiling; the ceiling goes to the SDK, which
#    checks it between iterations. The hold (that ceiling plus one request's estimate)
#    allocates money between parallel calls from estimates; it does not bound what the
#    call can cost.
# 2. Request dispatch (`reserve_request`) is the limit. harness.runtime.proxy calls it
#    before forwarding every upstream attempt (a call's requests, SDK retries, a
#    substituted reviewer's, a nudge) and reserves that request's worst case under the
#    run's pinned price table: an upper bound on its input at the highest input rate that
#    can apply, plus its output limit at the output rate. The proxy sends the request
#    with the output limit returned here, which may be lowered to what the envelope has
#    left. A request that does not fit waits for requests in flight to finish and is
#    refused when nothing is left to wait for. A ledger without an envelope is bounded
#    by its run ceiling; with neither, only a request priced at nothing is forwarded.
#    When the answer arrives (`request_done`), its calculated cost replaces the reservation.
# So the calculated cost of a run cannot pass its envelope (the allowance with its
# reserve, plus approved additions) unless a provider counts more input tokens than the
# bound allows (one token per byte of the request's text, the image rules in
# harness.record.prices, and a fixed framing allowance). Every answer is compared with
# its reservation and an excess is recorded in `exceeded`, not absorbed. The calculated
# cost can still differ from a provider's invoice by such excesses, by the accuracy of
# the price table, and by anything a provider bills that the table does not model.
# Between the routes of a run that work at the same time, what is free is shared out (`Share`):
# each may count on an equal part, so none can use up another's; what one leaves when it ends is
# the others'. Calls that bill nobody (a subscription plan) are never held to a share.
# Quantities kept apart: recorded (`usd`: calculated cost of calls that ended),
# outstanding (calculated cost of answered requests of calls still running, plus the
# reservations of requests that got no answer), reserved (`inflight`: requests in
# flight at their worst case), held (`holds` and pending batch shares: call
# allocations) and unresolved (calls a run left without a charge).
# All state changes happen under one re-entrant lock; a Condition on it wakes waiting
# reservations. Deterministic: no model, network or SDK imports.

from __future__ import annotations

import math
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


# Raised when a ceiling is passed or a call cannot be admitted. `scope` names the limit
# ("run", "stage 'x'", "batch", "delegation", "price"); `stage` is the stage whose check
# tripped, which can differ from `scope` (a run-wide ceiling trips inside whichever stage
# was checking); `detail` replaces the default message when set.
class BudgetExceeded(RuntimeError):
    # Stores the fields and builds the message from `detail`, or from spent and ceiling.
    def __init__(self, scope: str, spent: float, ceiling: float, unit: str,
                 *, stage: str | None = None, detail: str = "", unknown_usd: float = 0.0) -> None:
        self.scope = scope
        # How much of what is counted against the limit is a worst case for usage that was
        # not reported (Ledger.held_unknown): said apart in the refusal, never as spending.
        self.unknown_usd = round(unknown_usd, 6)
        self.spent = spent
        self.ceiling = ceiling
        self.unit = unit
        # The stage whose check tripped, which is not `scope`: a run-wide
        # ceiling trips inside whichever stage happened to be checking. The
        # audit event records this, so a stop is attributable to a stage
        # whichever layer ends up recording it.
        self.stage = stage
        self.detail = detail
        super().__init__(detail or (
            f"{scope} exceeded its {unit} ceiling: {spent:,.4f} of {ceiling:,.4f}"))


# How many paid calls the enclosing stage is running at once, for a call made
# outside an admitted batch. Set by the pipeline around the review gather.
concurrent_calls: ContextVar[int] = ContextVar("concurrent_calls", default=1)
# The call a model client is minted for: the proxy's grant carries it, so each
# request the proxy forwards is counted against the call that sent it.
current_call: ContextVar[str] = ContextVar("haskap_current_call", default="")


# One route's equal part of what was free when it and the others of `group` started. The calls
# made in it (`calls`: those running; `spent`: those that ended) are its own and those of every
# share within it (`upper`: the share this one's group divides). `open` until its route ends.
@dataclass(eq=False)
class Share:
    amount: float
    upper: Share | None = None
    group: list[Share] = field(default_factory=list)
    calls: set[str] = field(default_factory=set)
    spent: float = 0.0
    open: bool = True

    # Returns: This share, the one it is within, and so on.
    def chain(self) -> list[Share]:
        return [self, *(self.upper.chain() if self.upper is not None else ())]


# How long a request waits (seconds) for a route beside its own to end and leave some of its share:
# less than the agents' clients wait for an answer to begin.
SHARE_WAIT = 240.0
# The share the calls made in this context count against.
current_share: ContextVar[Share | None] = ContextVar("haskap_share", default=None)


# What one admitted call holds: its SDK ceiling plus one request beyond it (`overshoot`).
# `parent` names the call a delegated helper's hold was carved from.
@dataclass
class Hold:
    call_id: str
    stage: str
    role: str
    model: str
    ceiling: float
    overshoot: float
    basis: str
    builder_id: str | None = None
    # The call a delegated helper's hold was carved from.
    parent: str = ""
    # Whether its requests are billed. One that bills nobody (a plan, a local model) keeps nothing
    # from the calls beside it, whatever its ceiling: only what it is seen to cost counts.
    billed: bool = True

    # The held total: ceiling plus overshoot.
    @property
    def amount(self) -> float:
        return self.ceiling + self.overshoot


# Calls admitted together (a round's builders, its reviewers). From the moment the batch
# opens, each of its `pending` members not yet admitted holds `share`; `close_batch`
# releases what members that never started were holding. `members`, when set, is how many
# places each role has: a call of a role whose places are taken is not a member, so it never
# takes another role's place.
@dataclass(eq=False)
class Batch:
    stage: str
    roles: tuple[str, ...]
    size: int
    wanted: int
    share: float
    overshoot: float
    basis: str
    pending: int
    minimum: float
    minimum_basis: str
    members: dict[str, int] = field(default_factory=dict)


# What admitting one call would be (Ledger._admission): from an open batch, or from what
# is `free` in the limiting `scope`, divided between `slots` calls, each needing a ceiling
# of at least `minimum` plus `own` for one request beyond it.
@dataclass(frozen=True)
class Admission:
    batch: Batch | None
    own: float
    own_basis: str
    minimum: float
    why: str
    slots: int
    free: float
    scope: str

    # What `free` must be at least to admit: each slot's minimum ceiling plus one request
    # (strictly above it when the minimum is 0, so a ceiling is never 0); 0.0 for a member
    # of an open batch, whose batch holds its share already.
    @property
    def need(self) -> float:
        if self.batch is not None:
            return 0.0
        need = self.slots * (self.own + self.minimum)
        return need if self.minimum > 0 else math.nextafter(need, math.inf)


# A batch the pipeline opened around a fan-out; calls inside it are admitted
# from it rather than one at a time.
current_batch: ContextVar[Batch | None] = ContextVar("haskap_batch", default=None)


# Running spend for one run, by stage, role and builder, with its holds, batches,
# in-flight request reservations, outstanding request costs, unresolved calls, refusals
# and the history admission estimates from. One ledger is shared by the run's calls and the
# egress proxy (harness.runtime.proxy); every method that reads or changes state takes `_lock`.
# `envelope_usd` 0 means no envelope is set (reservations then use the run ceiling).
@dataclass
class Ledger:
    run_usd_ceiling: float
    stage_usd_ceilings: dict[str, float] = field(default_factory=dict)

    usd: float = 0.0
    # The tokens the priced (API) calls were charged for: a report, never a
    # limit. The run's token count and its limit are the request ledger's
    # (harness.subscription.request_ledger ``tokens`` lines, every route).
    tokens: int = 0
    usd_by_stage: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    # By role, and separately by builder: `usd_by_role` keys every call by
    # its role (the builders' share under "builder"), and `usd_by_builder`
    # breaks that share out by builder id, so one map never holds two
    # vocabularies.
    usd_by_role: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    usd_by_builder: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    tokens_by_stage: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    # The envelope: the allowance with its reserve and approved additions.
    # 0 means none is set and the proxy asks nothing of this ledger.
    envelope_usd: float = 0.0
    # The run's pinned price table (price(model), version, sha256); None: today's
    # (harness.record.prices.price_of).
    prices: Any = None
    holds: dict[str, Hold] = field(default_factory=dict)
    batches: list[Batch] = field(default_factory=list)
    # call id -> amount: dispatched, never charged. Carried from the run this
    # one resumes, and left by calls still running when a run ends.
    unresolved: dict[str, float] = field(default_factory=dict)
    # call id -> calculated cost of its answered requests, plus the
    # reservations of requests that got no answer (the proxy's view);
    # request id -> (call id, reservation) for requests in flight.
    outstanding: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    inflight: dict[str, tuple[str, float]] = field(default_factory=dict)
    # Requests whose calculated cost was above what was reserved for them.
    exceeded: list[dict] = field(default_factory=list)
    # call id -> the reservations of its requests that got no usage report (counted in full
    # in `outstanding`): said when they leave a call nothing to give a helper.
    unknown: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    # The part of `usd` that is such a worst case and not a calculated cost (requests with no
    # usage report, or still in flight when their call ended): counted against the limits in
    # full, and shown apart from the confirmed spend (`usd` minus it), never as money
    # charged. By call id also a call with no known price (`unresolve`), counted in full.
    unreported_usd: float = 0.0
    unreported: dict[str, float] = field(default_factory=dict)
    # History this run and its origins recorded, for admission.
    request_max: dict[str, float] = field(default_factory=dict)       # "role|model"
    model_request_max: dict[str, float] = field(default_factory=dict)  # model
    call_min: dict[str, float] = field(default_factory=dict)          # role
    censored: dict[str, float] = field(default_factory=dict)          # role: largest ceiling hit
    round_usd: dict[str, float] = field(default_factory=dict)         # "ticket/round"
    refusals: list[str] = field(default_factory=list)
    # Which call each refusal was for, by its place in `refusals`: steps of routes that run at
    # the same time share this ledger, and each must read only its own (refused_for).
    refusal_calls: dict[int, str] = field(default_factory=dict)
    # call id -> why the proxy refused one of its requests (the envelope).
    refused_calls: dict[str, str] = field(default_factory=dict)
    # call id -> how many of its requests went through the proxy: such a
    # call is charged from the proxy's count, every upstream attempt in it.
    proxied: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    carried_rounds: set[str] = field(default_factory=set)
    _shares: dict[str, Share] = field(default_factory=dict, repr=False)   # running call -> its
    _settled: set[str] = field(default_factory=set, repr=False)
    _round_open: tuple[str, float] | None = field(default=None, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    # Creates the Condition on the ledger's lock that wakes waiting reservations.
    def __post_init__(self) -> None:
        self._cond = threading.Condition(self._lock)

    # ------------------------------------------------------------ recording

    # Records spend against the run, stage, role and builder. Never raises: callers call
    #   `check` at a stage boundary, where stopping is safe.
    def charge(
        self, *, stage: str, role: str, builder_id: str | None = None,
        cost_usd: float = 0.0, tokens: int = 0,
    ) -> None:
        with self._lock:
            self.usd += cost_usd
            self.tokens += tokens
            self.usd_by_stage[stage] += cost_usd
            self.usd_by_role[role] += cost_usd
            if builder_id:
                self.usd_by_builder[builder_id] += cost_usd
            self.tokens_by_stage[stage] += tokens

    # Errors: BudgetExceeded when recorded spend has reached the run ceiling, or the given
    #   stage's ceiling (when one is set).
    def check(self, *, stage: str | None = None) -> None:
        with self._lock:
            if self.usd >= self.run_usd_ceiling:
                raise BudgetExceeded("run", self.usd, self.run_usd_ceiling, "USD",
                                     stage=stage, unknown_usd=self.held_unknown())
            if stage is not None:
                ceiling = self.stage_usd_ceilings.get(stage)
                # `.get`, never `[stage]`: these are defaultdicts, and a read
                # by subscript inserts the key. Every stage that asked for an
                # allowance would then appear in `usd_by_stage` at 0.0, and
                # a check of whether a stage was charged would pass for any
                # stage merely metered.
                spent = self.usd_by_stage.get(stage, 0.0)
                if ceiling is not None and spent >= ceiling:
                    raise BudgetExceeded(
                        f"stage {stage!r}", spent, ceiling, "USD", stage=stage,
                        unknown_usd=self.held_unknown(),
                    )

    # ------------------------------------------------------------ what is committed

    # Returns: A running call's claim: its hold, or what the proxy has seen it cost
    #   (outstanding plus its in-flight reservations) when that is more. Caller holds the lock.
    def _running(self, call_id: str) -> float:
        hold = self.holds.get(call_id)
        return max(hold.amount if hold is not None and hold.billed else 0.0, self._seen(call_id))

    # Opens a share for each of ``n`` routes that start now, dividing what is free (to the share
    #   this context counts against, when there is one).
    def open_shares(self, n: int) -> list[Share]:
        with self._lock:
            upper = current_share.get()
            each = max(self._open_to(upper, self.left()), 0.0) / max(n, 1)
            group: list[Share] = []
            group += [Share(each, upper, group) for _ in range(n)]
            return group

    # Ends ``share``: what it left is the others'.
    def close_share(self, share: Share) -> None:
        with self._cond:
            share.open = False
            self._cond.notify_all()

    # Returns: What a call made in ``share`` could still use.
    def open_to(self, share: Share) -> float:
        with self._lock:
            return self._open_to(share, self.left())

    # Returns: ``free``, less what the shares beside ``share`` (and beside each it is within) may
    #   still count on; with ``held`` their running calls' holds are their use, else only what the
    #   proxy has seen. Caller holds the lock.
    def _open_to(self, share: Share | None, free: float, *, held: bool = True) -> float:
        def used(s: Share) -> float:
            return s.spent + sum(self._running(c) if held else self._seen(c) for c in s.calls)

        kept = sum(max(0.0, b.amount - used(b)) for s in (share.chain() if share else ())
                   for b in s.group if b is not s and b.open)
        return min(free, max(0.0, free - kept))

    # Returns: What the proxy has seen call ``call_id`` cost: outstanding and in flight.
    def _seen(self, call_id: str) -> float:
        return self.outstanding.get(call_id, 0.0) + sum(
            e for c, e in self.inflight.values() if c == call_id)

    # Returns: For the run: recorded + unresolved + each running call's claim + pending batch
    #   shares. For one stage: that stage's recorded spend + the claims of calls held in it +
    #   its pending batch shares. Without ``held`` a running call counts at what the proxy has
    #   seen it cost, and a batch not at all.
    def committed(self, stage: str | None = None, *, held: bool = True) -> float:
        with self._lock:
            running = self._running if held else self._seen
            batches = self.batches if held else ()
            if stage is None:
                calls = (set(self.holds) | {c for c, v in self.outstanding.items() if v}
                         | {c for c, _ in self.inflight.values()})
                return (self.usd + sum(self.unresolved.values())
                        + sum(running(c) for c in calls)
                        + sum(b.pending * b.share for b in batches))
            return (self.usd_by_stage.get(stage, 0.0)
                    + sum(running(c) for c, h in self.holds.items() if h.stage == stage)
                    + sum(b.pending * b.share for b in batches if b.stage == stage))

    # Returns: (free, scope): the run ceiling minus what is committed, or the stage's ceiling
    #   minus the stage's commitments when that is less, and which limit it was. Caller holds the lock.
    def _free(self, stage: str, *, held: bool = True) -> tuple[float, str]:
        run_left = self.run_usd_ceiling - self.committed(held=held)
        ceiling = self.stage_usd_ceilings.get(stage)
        if ceiling is None:
            return run_left, "run"
        stage_left = ceiling - self.committed(stage, held=held)
        return (run_left, "run") if run_left <= stage_left else (stage_left, f"stage {stage!r}")

    # What a running call may still spend outside its model requests (a billed web search).
    # Returns: (amount, limit name): the smallest of the run's working allowance, its
    #   stage's allowance and, when set, the envelope minus spent and reserved. Other calls'
    #   holds count in full; this call's own claim counts only at what it has spent so far,
    #   since its hold is for its model requests, which reserve_request bounds one by one.
    def room(self, *, stage: str, call_id: str = "") -> tuple[float, str]:
        with self._lock:
            own_claim = self._running(call_id) if call_id else 0.0
            own_seen = self._seen(call_id) if call_id else 0.0
            free = self.run_usd_ceiling - (self.committed() - own_claim + own_seen)
            out = [(self._open_to(self._shares.get(call_id), free), "run's working allowance")]
            ceiling = self.stage_usd_ceilings.get(stage)
            if ceiling is not None:
                mine = call_id in self.holds and self.holds[call_id].stage == stage
                out.append((ceiling - (self.committed(stage)
                                       - (own_claim - own_seen if mine else 0.0)),
                            f"{stage} stage's allowance"))
            if self.envelope_usd > 0:
                out.append((self.envelope_usd - self.spent() - self.reserved(),
                            "allowance including its reserve"))
            return min(out, key=lambda x: x[0])

    # Returns: The run ceiling minus everything committed.
    def left(self) -> float:
        with self._lock:
            return self.run_usd_ceiling - self.committed()

    # ------------------------------------------------------------ admission

    # Estimates one request beyond a call's ceiling.
    # Returns: (amount, basis): the largest request recorded in this run (and its origins)
    #   for this role and model, else for the model, else a first-request estimate
    #   (prices.FIRST_REQUEST_INPUT / FIRST_REQUEST_OUTPUT) from the pinned table (today's
    #   table when no snapshot is pinned); (0.0, ...) when this call is never billed (the
    #   role's backend for this model is a subscription plan, not the API, so no per-token
    #   price is ever needed).
    # Errors: BudgetExceeded (scope "price") when an API-reachable model has no known price.
    def overshoot_for(self, role: str, model: str) -> tuple[float, str]:
        from harness.record import prices

        with self._lock:
            if f"{role}|{model}" in self.request_max:
                return (self.request_max[f"{role}|{model}"],
                        f"the largest {role} request on {model} in this run")
            if model in self.model_request_max:
                return self.model_request_max[model], f"the largest request on {model} in this run"
        p = self.prices.price(model) if self.prices is not None else prices.price_of(model)
        if p is None and str(model).startswith("local/"):
            # A model on the person's own server (the Local model connection) bills nobody.
            return 0.0, f"{model} runs on your own server; nothing is billed"
        if p is None:
            from harness import providers

            a = providers.adapter_of(model)
            if a is not None and a.route == providers.SUBSCRIPTION:
                # Nothing is billed per token on a subscription plan: a price
                # is never needed, and the run's price table (built from the
                # definition's own models) may never have pinned one for a
                # model only ever reached this way.
                return 0.0, f"{model} runs on a subscription plan ({role}); nothing is billed per token"
            raise BudgetExceeded("price", 0.0, 0.0, "USD", detail=(
                f"no price is known for {model} in this run's price table; "
                "add it to config/prices.yaml"))
        est = p.estimate(prices.FIRST_REQUEST_INPUT, prices.FIRST_REQUEST_OUTPUT)
        return est, (f"estimated, no request on {model} recorded in this run yet: "
                     f"{prices.FIRST_REQUEST_INPUT:,} input and "
                     f"{prices.FIRST_REQUEST_OUTPUT:,} output tokens")

    # Returns: (amount, basis): the smallest ceiling worth starting a call with: the largest
    #   ceiling a call of this role stopped at in this run when that is above its cheapest
    #   finished call, else that cheapest call's cost, else `overshoot`.
    def useful_minimum(self, role: str, overshoot: float) -> tuple[float, str]:
        with self._lock:
            done, cut = self.call_min.get(role), self.censored.get(role)
        if cut is not None and (done is None or cut > done):
            return cut, f"a {role} call in this run stopped at a ${cut:.2f} ceiling"
        if done is not None:
            return done, f"the cheapest {role} call in this run cost ${done:.2f}"
        return overshoot, "no call of this role has finished in this run"

    # Computes how one call of `role` on `model` in `stage` would be admitted now: the single
    #   rule `admit` applies and `admission_need` reports. A member of the open batch
    #   (current_batch, same stage, role in it, members pending, a place of its role left when
    #   the batch has places by role) is admitted from the batch;
    #   otherwise from `_free`, at most what its route's share leaves it (a call that bills
    #   nobody is held to no share), divided by the larger of `share` and `concurrent_calls`.
    # Returns: An Admission.
    # Errors: BudgetExceeded through overshoot_for when no price is known for the model.
    def _admission(self, *, stage: str, role: str, model: str, share: int = 1) -> Admission:
        own, own_basis = self.overshoot_for(role, model)
        with self._lock:
            batch = current_batch.get()
            if batch is not None and batch in self.batches and batch.stage == stage \
                    and role in batch.roles and batch.pending > 0 \
                    and (not batch.members or batch.members.get(role, 0) > 0):
                return Admission(batch=batch, own=min(own, batch.overshoot), own_basis=own_basis,
                                 minimum=0.0, why="", slots=1, free=batch.share, scope="batch")
            if not own:
                # (It bills nobody: held to what was spent, not to what others may yet spend.)
                free, scope = self._free(stage, held=False)
                return Admission(batch=None, own=0.0, own_basis=own_basis, minimum=0.0, why=own_basis,
                                 slots=1, free=free, scope=scope)
            minimum, why = self.useful_minimum(role, own)
            free, scope = self._free(stage)
            mine = self._open_to(current_share.get(), self.left())
            if mine < free:
                free, scope = mine, "route's"
            return Admission(batch=None, own=own, own_basis=own_basis, minimum=minimum, why=why,
                             slots=max(share, concurrent_calls.get(), 1), free=free, scope=scope)

    # Notes a refusal of call ``call_id`` (the lock is held).
    def _refused(self, call_id: str, why: str) -> None:
        self.refusal_calls[len(self.refusals)] = call_id
        self.refusals.append(why)

    # Returns: The refusals from place ``since`` on that were call ``call_id``'s, with those that
    #   name no call; never one of a step running beside it.
    def refused_for(self, call_id: str, since: int = 0) -> list[str]:
        with self._lock:
            return [w for i, w in enumerate(self.refusals) if i >= since
                    and self.refusal_calls.get(i, "") in ("", call_id)]

    # Admits one call, from the open batch for its stage and role or on its own, and records its hold.
    # Returns: The Hold (its ceiling is the share or free / slots, minus one request).
    # Errors: BudgetExceeded when what is free is below the admission's need (the refusal
    #   is appended to `refusals`), or when no price is known for the model.
    def admit(self, *, call_id: str, stage: str, role: str, model: str,
              builder_id: str | None = None, share: int = 1) -> Hold:
        with self._lock:
            a = self._admission(stage=stage, role=role, model=model, share=share)
            if a.batch is not None:
                a.batch.pending -= 1
                if a.batch.members:
                    a.batch.members[role] -= 1
                hold = Hold(call_id, stage, role, model, ceiling=a.batch.share - a.own,
                            overshoot=a.own, basis=a.own_basis, builder_id=builder_id)
                self._hold(hold)
                return hold
            each = a.free / a.slots
            if a.free < a.need:
                detail = (f"a {role} call cannot start: ${max(each, 0):.2f} is left for it in "
                          f"the {a.scope} allowance, and it needs a ceiling of at least "
                          f"${a.minimum:.2f} ({a.why}) plus ${a.own:.2f} for one request beyond "
                          f"it ({a.own_basis})")
                self._refused(call_id, detail)
                raise BudgetExceeded(a.scope, self.committed(), self.run_usd_ceiling, "USD",
                                     stage=stage, detail=detail,
                                     unknown_usd=self.held_unknown())
            hold = Hold(call_id, stage, role, model, ceiling=each - a.own, overshoot=a.own,
                        basis=a.own_basis, builder_id=builder_id, billed=a.own > 0)
            self._hold(hold)
            return hold

    # Records admitted call ``hold``, against the share this context counts against. Caller holds
    #   the lock.
    def _hold(self, hold: Hold) -> None:
        self.holds[hold.call_id] = hold
        share = current_share.get()
        if share is not None:
            self._shares[hold.call_id] = share
            for s in share.chain():
                s.calls.add(hold.call_id)

    # Reports the ceiling one call could be handed now, without holding it: what the stage
    #   and run have left divided between `share` calls. `admit` is how a call is started.
    # Returns: The amount (always above 0).
    # Errors: BudgetExceeded through `check` when a ceiling is already reached, or when the
    #   amount is 0 or less.
    def allowance(self, *, stage: str, share: int = 1) -> float | None:
        self.check(stage=stage)
        with self._lock:
            free, scope = self._free(stage)
        allowance = free / max(share, 1)
        if allowance <= 0:
            raise BudgetExceeded(scope, self.usd, self.run_usd_ceiling, "USD", stage=stage,
                                 unknown_usd=self.held_unknown())
        return allowance

    # Ends a call: releases its hold and records its calculated cost.
    # Inputs: cost and tokens are the call's own count; request_costs feed the admission
    #   history; stopped_at_ceiling marks a call the SDK stopped at its ceiling.
    # Returns: What was charged; 0.0 when the call held nothing. For a call whose requests
    #   went through the proxy, the charge is the larger of `cost` and the proxy's count
    #   (outstanding plus the reservations of requests still in flight, which are counted
    #   at their reservation). Nothing is charged when both cost and tokens are 0.
    # Side effects: Removes the call's in-flight reservations, marks it settled (later
    #   request_done calls for it add nothing), updates the history, wakes waiting reservations.
    def settle(self, call_id: str, *, cost: float, tokens: int, outcome: str,
               request_costs=(), stopped_at_ceiling: bool = False) -> float:
        with self._cond:
            hold = self.holds.pop(call_id, None)
            seen = self.outstanding.pop(call_id, 0.0)
            # Requests still in flight have no answer anyone will see in this
            # call: they are counted at their reservation, as requests that
            # got none already are in `seen`.
            pending = [r for r, (c, _) in self.inflight.items() if c == call_id]
            in_flight = sum(self.inflight.pop(r)[1] for r in pending)
            seen += in_flight
            # Every upstream attempt the proxy forwarded for this call, SDK
            # retries included, is in its count; the SDK's own count covers
            # only the answers it received. The larger is charged.
            reported = cost
            if self.proxied.get(call_id):
                cost = max(cost, seen)
            # What of the charge is a worst case: the reservations of requests
            # with no usage report, less what the SDK's own count reported.
            worst = min(self.unknown.get(call_id, 0.0) + in_flight, max(cost - reported, 0.0))
            self._settled.add(call_id)
            share = self._shares.pop(call_id, None)
            for s in share.chain() if share is not None else ():
                s.calls.discard(call_id)
                s.spent += cost
            self._cond.notify_all()
            if hold is None:
                return 0.0
            # Nothing spent is not a charge: a stage that was only admitted
            # must not read as charged.
            if cost or tokens:
                self.charge(stage=hold.stage, role=hold.role, builder_id=hold.builder_id,
                            cost_usd=cost, tokens=tokens)
                if worst > 0:
                    self.unreported_usd += worst
                    self.unreported[call_id] = round(worst, 6)
            for c in request_costs:
                self._note_request(hold.role, hold.model, c)
            if stopped_at_ceiling:
                self.censored[hold.role] = max(self.censored.get(hold.role, 0.0), hold.ceiling)
            elif outcome == "ok" and cost > 0:
                self.call_min[hold.role] = min(self.call_min.get(hold.role, cost), cost)
            return cost

    # Records why the proxy refused a request of this call (first reason kept); the caller
    #   reads the call's end as a budget stop.
    def refuse(self, call_id: str, why: str) -> None:
        with self._lock:
            self.refused_calls.setdefault(call_id, why)

    # Records a request's cost as the largest for its role and model and for its model.
    def _note_request(self, role: str, model: str, cost: float) -> None:
        key = f"{role}|{model}"
        self.request_max[key] = max(self.request_max.get(key, 0.0), cost)
        self.model_request_max[model] = max(self.model_request_max.get(model, 0.0), cost)

    # ------------------------------------------------------------ requests (the proxy)

    # Returns: Calculated cost so far: recorded + unresolved + outstanding (answered requests
    #   of running calls, and unanswered ones at their reservation).
    def spent(self) -> float:
        with self._lock:
            return self.usd + sum(self.unresolved.values()) + sum(self.outstanding.values())

    # Returns: What is counted against the limits at a worst case because usage was not
    #   reported: the part of `usd` (unreported_usd), the unreported requests of calls still
    #   running (`unknown`) and calls with no recorded charge (`unresolved`).
    def held_unknown(self) -> float:
        with self._lock:
            return round(self.unreported_usd + sum(self.unresolved.values())
                         + sum(v for c, v in self.unknown.items() if c not in self._settled), 6)

    # Returns: (what the ledger counts as spent for its ended calls: `usd` and the calls with no
    #   recorded charge, `unresolved`, a model with no known price among them; the part of it
    #   held at a worst case for usage that was not reported: `unreported_usd` and
    #   `unresolved`).
    def counted(self) -> tuple[float, float]:
        with self._lock:
            unresolved = sum(self.unresolved.values())
            return self.usd + unresolved, self.unreported_usd + unresolved

    # Returns: The sum of in-flight reservations (requests and held extra actions).
    def reserved(self) -> float:
        with self._lock:
            return sum(a for _, a in self.inflight.values())

    # Reserves one request's worst case before the proxy sends it; the dispatch limit.
    # Inputs: input_usd is the cost of the request's input bound; output_rate is USD per
    #   output token; requested is the output limit the request asks for; minimum is the
    #   smallest useful output limit (the smaller of minimum and requested applies); wait is
    #   how long to wait for in-flight requests to free money, and stop (asked under the
    #   ledger's lock: it takes no other) says why it is to wait no more, or "".
    # Returns: (output limit, reserved USD, refusal reason or "", seconds waited). The limit is
    #   `requested` lowered to what fits in the envelope (envelope_usd, or the run ceiling
    #   when no envelope is set) minus spent and reserved. A request with both prices at 0
    #   is admitted at `requested` while its (zero) input fits; with no envelope and no run
    #   ceiling, any request that costs something is refused. A limit of 0 is a refusal.
    # Side effects: On success, records the reservation under request_id and counts the
    #   request for its call (`proxied`). When it does not fit and requests are in flight, it
    #   waits on the condition (releasing the lock, at most 5 s per wait) until `wait`
    #   seconds have passed; a refusal is appended to `refusals`, but for stop's. The check and the
    #   reservation happen under the ledger's lock, so parallel calls cannot reserve the
    #   same money.
    def reserve_request(self, *, call_id: str, request_id: str, input_usd: float,
                        output_rate: float, requested: int, minimum: int,
                        wait: float = 60.0, clock=time.monotonic,
                        stop: Callable[[], str] | None = None) -> tuple[int, float, str, float]:
        t0 = clock()
        with self._cond:
            # A ledger opened without an envelope is bounded by its run ceiling;
            # one with neither (a reserve as large as the allowance) has nothing
            # to spend, so a request that costs anything is refused, never sent
            # unbounded.
            envelope = self.envelope_usd if self.envelope_usd > 0 else self.run_usd_ceiling
            free_of_charge = input_usd <= 0 and output_rate <= 0
            share = None if free_of_charge else self._shares.get(call_id)

            while True:
                # (What is left, less what the routes beside this call's may still count on.)
                whole = envelope - self.spent() - self.reserved()
                free = self._open_to(share, whole, held=False)
                kept = whole - free
                # Output that costs nothing still needs its input to fit.
                fits = (int((free - input_usd) / output_rate + 1e-6)  # float noise
                        if output_rate > 0 else requested if free >= input_usd else 0)
                limit = min(requested, fits) if envelope > 0 or free_of_charge else 0
                if limit >= min(minimum, requested) and limit > 0:
                    amount = input_usd + limit * output_rate
                    self.inflight[request_id] = (call_id, amount)
                    self.proxied[call_id] += 1
                    return limit, amount, "", clock() - t0
                # (Where only the other routes' shares are in the way, it waits longer: stopping
                # its agent would have the whole step done again once one of them ends.)
                left = (max(wait, SHARE_WAIT) if kept > 0 else wait) - (clock() - t0)
                if (self.inflight or kept > 0) and left > 0:
                    why = stop() if stop is not None else ""
                    if why:
                        return 0, 0.0, why, clock() - t0
                    self._cond.wait(timeout=min(left, 5.0 if stop is None else 0.25))
                    continue
                why = self._too_much(input_usd, min(minimum, requested), output_rate, free, kept, envelope)
                self._refused(call_id, why)
                return 0, 0.0, why, clock() - t0

    # Why a request that may cost ``input_usd`` and ``least`` output tokens at ``rate`` is not sent: ``free`` is left
    # of ``envelope`` for it, and ``kept`` for the routes beside its call's. (The lock is held.)
    def _too_much(self, input_usd: float, least: int, rate: float, free: float, kept: float, envelope: float) -> str:
        return (f"this request needs ${input_usd + least * rate:.2f} reserved for its worst case (its input, and "
                f"at least {least:,} output tokens), and ${max(free, 0):.2f} "
                f"of the ${envelope:.2f} allowance including the reserve is left "
                f"(${self.spent():.2f} spent, ${self.reserved():.2f} reserved for requests in "
                "flight" + (f", ${kept:.2f} kept for the routes beside it" if kept > 0 else "")
                + ")")

    # Returns: Why a request that costs up to ``usd`` would find no room even with nothing else in
    #   flight, in reserve_request's words, or "". Nothing is reserved or noted.
    def used_up(self, usd: float) -> str:
        with self._lock:
            envelope = self.envelope_usd if self.envelope_usd > 0 else self.run_usd_ceiling
            whole = envelope - self.spent()
            if usd <= 0 or envelope > 0 and usd <= whole:
                return ""
            return self._too_much(usd, 1, 0.0, whole, 0.0, envelope)

    # Ends a request: releases its reservation and adds its calculated cost to the call's
    #   outstanding amount, or keeps the reservation when it got no answer (cost None),
    #   since what the provider billed is unknown.
    # Side effects: Appends to `exceeded` when the calculated cost is above a non-zero
    #   reservation; updates the request history when role and model are given; adds nothing
    #   for a call already settled (it was counted at its reservation then); wakes waiters.
    def request_done(self, call_id: str, request_id: str, cost: float | None,
                     role: str = "", model: str = "") -> None:
        with self._cond:
            _, reserved = self.inflight.pop(request_id, (call_id, 0.0))
            if cost is not None and cost > reserved + 1e-9 and reserved:
                self.exceeded.append({"request_id": request_id, "call_id": call_id,
                                      "reserved_usd": round(reserved, 6),
                                      "calculated_usd": round(cost, 6)})
            if cost is not None and role and model:
                self._note_request(role, model, cost)
            if call_id not in self._settled:
                # Charged at its reservation already, if its call ended first.
                self.outstanding[call_id] += reserved if cost is None else max(cost, 0.0)
                if cost is None and reserved:
                    self.unknown[call_id] += reserved
            self._cond.notify_all()

    # ------------------------------------------------------------ rounds

    # ------------------------------------------------------------ summary

    # Returns: The ledger as a dict (read back by `carry`): spend by stage, role and builder,
    #   held amount (holds plus pending batch shares, as "reserved_usd"), outstanding,
    #   in-flight reservations, excesses, unresolved calls, the worst case counted in `usd`
    #   for unreported usage, the envelope, the pinned price table's version and digest, and
    #   the admission history.
    def summary(self) -> dict:
        with self._lock:
            return {
                "usd": round(self.usd, 6),
                "usd_ceiling": self.run_usd_ceiling,
                "tokens": self.tokens,
                "usd_by_stage": {k: round(v, 6) for k, v in sorted(self.usd_by_stage.items())},
                "usd_by_role": {k: round(v, 6) for k, v in sorted(self.usd_by_role.items())},
                "usd_by_builder": {k: round(v, 6) for k, v in sorted(self.usd_by_builder.items())},
                "reserved_usd": round(sum(h.amount for h in self.holds.values())
                                      + sum(b.pending * b.share for b in self.batches), 6),
                "outstanding_usd": round(sum(self.outstanding.values()), 6),
                "inflight_reserved_usd": round(sum(e for _, e in self.inflight.values()), 6),
                "exceeded": list(self.exceeded),
                "unresolved_usd": round(sum(self.unresolved.values()), 6),
                "unreported_usd": round(self.unreported_usd, 6),
                "unresolved": {k: round(v, 6) for k, v in sorted(self.unresolved.items())},
                "envelope_usd": self.envelope_usd,
                "prices": ({"version": self.prices.version, "sha256": self.prices.sha256}
                           if self.prices is not None else {}),
                "history": {"request_max": dict(sorted(self.request_max.items())),
                            "model_request_max": dict(sorted(self.model_request_max.items())),
                            "call_min": dict(sorted(self.call_min.items())),
                            "censored": dict(sorted(self.censored.items())),
                            "round_usd": dict(sorted(self.round_usd.items()))},
            }

    # Starts from where the run this one resumes left off: its recorded spend, tokens, stage
    #   spend and unresolved calls count here, its history informs admission, and its
    #   completed rounds are marked as carried.
    def carry(self, prior: dict) -> None:
        with self._lock:
            self.usd += float(prior.get("usd") or 0.0)
            self.unreported_usd += float(prior.get("unreported_usd") or 0.0)
            self.tokens += int(prior.get("tokens") or 0)
            for stage, usd in (prior.get("usd_by_stage") or {}).items():
                self.usd_by_stage[stage] += float(usd)
            for call, usd in (prior.get("unresolved") or {}).items():
                self.unresolved[str(call)] = float(usd)
            h = prior.get("history") or {}
            self.request_max.update(h.get("request_max") or {})
            self.model_request_max.update(h.get("model_request_max") or {})
            self.call_min.update(h.get("call_min") or {})
            self.censored.update(h.get("censored") or {})
            self.round_usd.update(h.get("round_usd") or {})
            self.carried_rounds |= {k for k, v in (h.get("round_usd") or {}).items() if v > 0}


# Returns: Money for a sentence: "$x.xx", or "under $0.01" for an amount above 0 and below $0.005.
def usd(x: float) -> str:
    return "under $0.01" if 0 < x < 0.005 else f"${x:.2f}"


