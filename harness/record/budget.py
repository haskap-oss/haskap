# harness/record/budget.py
# Purpose: The budget ledger: what a run has spent and reserved, and what it may still start or send.
# Used by: harness.agents.{roles,sdk_stages,spec}, harness.cli, harness.delegation,
#   harness.delegation.runner, harness.github.drafts, harness.lifecycle,
#   harness.loop.{calls,engine,judge},
#   harness.pipeline, harness.record.rounds, harness.review.blind,
#   harness.specialists.{documentation,engine}, harness.subscription.{plan_role,request_limit},
#   scripts.live_check, scripts.negative_control.run; harness.runtime.proxy
#   calls the Ledger it is given (reserve_request, request_done) without importing it.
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
    # The call a delegated helper's hold was carved from (harness.delegation).
    parent: str = ""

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
    # The run's pinned price table (harness.record.prices.Snapshot).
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
    # call id -> why the proxy refused one of its requests (the envelope).
    refused_calls: dict[str, str] = field(default_factory=dict)
    # call id -> how many of its requests went through the proxy: such a
    # call is charged from the proxy's count, every upstream attempt in it.
    proxied: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    carried_rounds: set[str] = field(default_factory=set)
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
                # postrun's stage-ceiling-unused check (which asks whether a
                # stage was charged) would pass for any stage merely metered.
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
        held = self.holds[call_id].amount if call_id in self.holds else 0.0
        seen = self.outstanding.get(call_id, 0.0) + sum(
            e for c, e in self.inflight.values() if c == call_id)
        return max(held, seen)

    # Returns: For the run: recorded + unresolved + each running call's claim + pending batch
    #   shares. For one stage: that stage's recorded spend + the claims of calls held in it +
    #   its pending batch shares.
    def committed(self, stage: str | None = None) -> float:
        with self._lock:
            if stage is None:
                calls = (set(self.holds) | {c for c, v in self.outstanding.items() if v}
                         | {c for c, _ in self.inflight.values()})
                return (self.usd + sum(self.unresolved.values())
                        + sum(self._running(c) for c in calls)
                        + sum(b.pending * b.share for b in self.batches))
            return (self.usd_by_stage.get(stage, 0.0)
                    + sum(self._running(c) for c, h in self.holds.items() if h.stage == stage)
                    + sum(b.pending * b.share for b in self.batches if b.stage == stage))

    # Returns: (free, scope): the run ceiling minus what is committed, or the stage's ceiling
    #   minus the stage's commitments when that is less, and which limit it was. Caller holds the lock.
    def _free(self, stage: str) -> tuple[float, str]:
        run_left = self.run_usd_ceiling - self.committed()
        ceiling = self.stage_usd_ceilings.get(stage)
        if ceiling is None:
            return run_left, "run"
        stage_left = ceiling - self.committed(stage)
        return (run_left, "run") if run_left <= stage_left else (stage_left, f"stage {stage!r}")

    # What a running call may still spend outside its model requests (a billed web search).
    # Returns: (amount, limit name): the smallest of the run's working allowance, its
    #   stage's allowance and, when set, the envelope minus spent and reserved. Other calls'
    #   holds count in full; this call's own claim counts only at what it has spent so far,
    #   since its hold is for its model requests, which reserve_request bounds one by one.
    def room(self, *, stage: str, call_id: str = "") -> tuple[float, str]:
        with self._lock:
            own_claim = self._running(call_id) if call_id else 0.0
            own_seen = (self.outstanding.get(call_id, 0.0) + sum(
                e for c, e in self.inflight.values() if c == call_id)) if call_id else 0.0
            out = [(self.run_usd_ceiling - (self.committed() - own_claim + own_seen),
                    "run's working allowance")]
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

    # Reserves `usd` for a billed action outside model requests (a web search) before it is
    #   sent, atomically with every other reservation: it is an in-flight entry under `key`
    #   until settle_extra charges it or release_extra gives it back, so a model request
    #   reserved meanwhile cannot take the same money.
    # Returns: "" when held; otherwise why it does not fit (the action must not be sent).
    def hold_extra(self, *, key: str, call_id: str, stage: str, usd: float) -> str:
        with self._cond:
            room, scope = self.room(stage=stage, call_id=call_id)
            if room + 1e-9 < usd:
                return (f"a search can cost ${usd:.3f} and the {scope} has ${max(room, 0):.3f} "
                        "left")
            self.inflight[key] = (call_id, usd)
            return ""

    # Charges what a held action cost and releases its reservation in one step; wakes waiters.
    def settle_extra(self, key: str, *, stage: str, role: str, builder_id: str | None = None,
                     cost: float) -> None:
        with self._cond:
            self.charge(stage=stage, role=role, builder_id=builder_id, cost_usd=cost)
            self.inflight.pop(key, None)
            self._cond.notify_all()

    # Releases a reservation that was not charged (the action cost nothing); wakes waiters.
    def release_extra(self, key: str) -> None:
        with self._cond:
            if self.inflight.pop(key, None) is not None:
                self._cond.notify_all()

    # Returns: The run ceiling minus everything committed.
    def left(self) -> float:
        with self._lock:
            return self.run_usd_ceiling - self.committed()

    # ------------------------------------------------------------ admission

    # Estimates one request beyond a call's ceiling.
    # Returns: (amount, basis): the largest request recorded in this run (and its origins)
    #   for this role and model, else for the model, else a first-request estimate
    #   (prices.FIRST_REQUEST_INPUT / FIRST_REQUEST_OUTPUT) from the pinned table (today's
    #   table when no snapshot is pinned); (0.0, ...) when this call is never billed
    #   (harness.loop.calls.SdkAgents.batch's own exemption: the role's backend for this
    #   model is a subscription plan, not the API, so no per-token price is ever needed).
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
            from harness.subscription.policy import current

            if current().backend_for(role, model) != "api":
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

    # Admits `size` parallel calls together, or the most that fit when `shrinkable`.
    # Inputs: roles and models: every combination is priced and the largest request
    #   estimate and minimum are used for every member. members: the places of each role
    #   (Batch.members), when each role has its own.
    # Returns: The Batch; it is registered, and its members are admitted from it by
    #   `admit` while `current_batch` is set to it.
    # Errors: BudgetExceeded when not even one call fits (each member needs free / n minus
    #   the overshoot to be at least the minimum, and free / n above 0); the refusal is
    #   appended to `refusals`. Through overshoot_for when a model has no price.
    def open_batch(self, *, stage: str, roles, models, size: int,
                   shrinkable: bool, members: dict[str, int] | None = None) -> Batch:
        roles = tuple(roles)
        role = " or ".join(roles)
        models = list(models) or [""]
        over = [self.overshoot_for(r, m) for r in roles for m in models]
        overshoot, basis = max(over, key=lambda x: x[0])
        minimum, why = max((self.useful_minimum(r, overshoot) for r in roles),
                           key=lambda x: x[0])
        with self._lock:
            free, scope = self._free(stage)
            n = size
            while n >= 1:
                if free / n - overshoot >= minimum and free / n > 0:
                    break
                if not shrinkable:
                    n = 0
                    break
                n -= 1
            if n < 1:
                detail = (f"{size} {role} call(s) cannot start: ${max(free, 0):.2f} is left in the "
                          f"{scope} allowance, and each needs a ceiling of at least "
                          f"${minimum:.2f} ({why}) plus ${overshoot:.2f} for one request "
                          f"beyond it ({basis})")
                self.refusals.append(detail)
                raise BudgetExceeded(scope, self.committed(), self.run_usd_ceiling, "USD",
                                     stage=stage, detail=detail,
                                     unknown_usd=self.held_unknown())
            batch = Batch(stage=stage, roles=roles, size=n, wanted=size, share=free / n,
                          overshoot=overshoot, basis=basis, pending=n, minimum=minimum,
                          minimum_basis=why, members=dict(members or {}))
            self.batches.append(batch)
            return batch

    # Releases what members that never started were holding and unregisters the batch.
    def close_batch(self, batch: Batch) -> None:
        with self._lock:
            if batch in self.batches:
                self.batches.remove(batch)
            batch.pending = 0

    # Computes how one call of `role` on `model` in `stage` would be admitted now: the single
    #   rule `admit` applies and `admission_need` reports. A member of the open batch
    #   (current_batch, same stage, role in it, members pending, a place of its role left when
    #   the batch has places by role) is admitted from the batch;
    #   otherwise from `_free`, divided by the larger of `share` and `concurrent_calls`.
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
            minimum, why = self.useful_minimum(role, own)
            free, scope = self._free(stage)
            return Admission(batch=None, own=own, own_basis=own_basis, minimum=minimum, why=why,
                             slots=max(share, concurrent_calls.get(), 1), free=free, scope=scope)

    # Returns: What must be free (the run's working allowance, or the stage's when less) for
    #   `admit` to admit this call now; 0.0 for a member of an open batch; None when no price
    #   is known for the model.
    def admission_need(self, *, stage: str, role: str, model: str, share: int = 1) -> float | None:
        try:
            return self._admission(stage=stage, role=role, model=model, share=share).need
        except BudgetExceeded:
            return None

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
                self.holds[call_id] = hold
                return hold
            each = a.free / a.slots
            if a.free < a.need:
                detail = (f"a {role} call cannot start: ${max(each, 0):.2f} is left for it in "
                          f"the {a.scope} allowance, and it needs a ceiling of at least "
                          f"${a.minimum:.2f} ({a.why}) plus ${a.own:.2f} for one request beyond "
                          f"it ({a.own_basis})")
                self.refusals.append(detail)
                raise BudgetExceeded(a.scope, self.committed(), self.run_usd_ceiling, "USD",
                                     stage=stage, detail=detail,
                                     unknown_usd=self.held_unknown())
            hold = Hold(call_id, stage, role, model, ceiling=each - a.own, overshoot=a.own,
                        basis=a.own_basis, builder_id=builder_id)
            self.holds[call_id] = hold
            return hold

    # Admits a delegated helper's call inside the call that asked for it. Its ceiling is half
    #   of what the parent's ceiling has left (after the parent's outstanding and in-flight
    #   cost) minus one request, and the parent's ceiling shrinks by the helper's whole hold:
    #   a helper never gets fresh allowance and the two never hold the same money.
    # Returns: The helper's Hold.
    # Errors: BudgetExceeded (scope "delegation") when the parent holds nothing or the carved
    #   ceiling is below the useful minimum or not above 0 (its `unknown_usd`: how much of the
    #   parent's use is the worst case of requests with no usage report, `unknown`); through
    #   overshoot_for when the model has no price.
    def admit_child(self, *, call_id: str, parent_call: str, stage: str, role: str, model: str,
                    builder_id: str | None = None) -> Hold:
        own, own_basis = self.overshoot_for(role, model)
        minimum, why = self.useful_minimum(role, own)
        with self._lock:
            parent = self.holds.get(parent_call)
            if parent is None:
                detail = (f"a {role} call cannot start: the call that asked for it holds no "
                          "budget to share with a helper")
                self.refusals.append(detail)
                raise BudgetExceeded("delegation", self.committed(), self.run_usd_ceiling, "USD",
                                     stage=stage, detail=detail)
            spent = self.outstanding.get(parent_call, 0.0) + sum(
                e for c, e in self.inflight.values() if c == parent_call)
            left = parent.ceiling - spent
            ceiling = left / 2 - own
            if ceiling < minimum or ceiling <= 0:
                unknown = self.unknown.get(parent_call, 0.0)
                detail = (f"a {role} call cannot start: the asking call has ${max(left, 0):.2f} "
                          f"of its ${parent.ceiling:.2f} left, and a helper needs a ceiling of at "
                          f"least ${minimum:.2f} ({why}) plus ${own:.2f} for one request "
                          f"beyond it ({own_basis})"
                          + (f"; ${unknown:.2f} of what it used is the worst case of requests "
                             "answered with no usage report, counted in full" if unknown else ""))
                self.refusals.append(detail)
                stop = BudgetExceeded("delegation", self.committed(), self.run_usd_ceiling, "USD",
                                      stage=stage, detail=detail)
                stop.unknown_usd = round(unknown, 6)
                raise stop
            parent.ceiling -= ceiling + own
            hold = Hold(call_id, stage, role, model, ceiling=ceiling, overshoot=own,
                        basis=f"carved from {parent_call}: {own_basis}", builder_id=builder_id,
                        parent=parent_call)
            self.holds[call_id] = hold
            return hold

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
            self._cond.notify_all()
            if hold is None:
                return 0.0
            # Nothing spent is not a charge: a stage that was only admitted
            # must not read as charged (postrun's stage-ceiling-unused).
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

    # Moves a call whose cost cannot be calculated (its model has no known price) to
    #   `unresolved` at the larger of its hold and what the proxy saw it spend; never $0 by omission.
    # Returns: The amount recorded.
    # Side effects: Removes its hold, outstanding entry and in-flight reservations; wakes waiters.
    def unresolve(self, call_id: str) -> float:
        with self._cond:
            amount = round(self._running(call_id), 6)
            self.unresolved[call_id] = amount
            self.unreported[call_id] = amount
            self.holds.pop(call_id, None)
            self.outstanding.pop(call_id, None)
            for rid, (cid, _amt) in list(self.inflight.items()):
                if cid == call_id:
                    self.inflight.pop(rid, None)
            self._cond.notify_all()
            return amount

    # Ends the run with calls still holding: each becomes unresolved at the larger of its
    #   hold and what the proxy saw it spend (an empty call id as "unattributed").
    # Returns: The amounts added to `unresolved`, by call id.
    # Side effects: Clears holds, outstanding, in-flight reservations and batches; wakes waiters.
    def abandon(self) -> dict[str, float]:
        with self._cond:
            calls = (set(self.holds) | {c for c, v in self.outstanding.items() if v}
                     | {c for c, _ in self.inflight.values()})
            left = {c or "unattributed": round(self._running(c), 6) for c in calls}
            self.unresolved.update(left)
            self.holds.clear()
            self.outstanding.clear()
            self.inflight.clear()
            self.batches.clear()
            self._cond.notify_all()
            return left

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
    #   `unresolved`). A conversation's spend is counted from it (spec_session.ledger_mark).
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
    #   how long to wait for in-flight requests to free money.
    # Returns: (output limit, reserved USD, refusal reason or "", seconds waited). The limit is
    #   `requested` lowered to what fits in the envelope (envelope_usd, or the run ceiling
    #   when no envelope is set) minus spent and reserved. A request with both prices at 0
    #   is admitted at `requested` while its (zero) input fits; with no envelope and no run
    #   ceiling, any request that costs something is refused. A limit of 0 is a refusal.
    # Side effects: On success, records the reservation under request_id and counts the
    #   request for its call (`proxied`). When it does not fit and requests are in flight, it
    #   waits on the condition (releasing the lock, at most 5 s per wait) until `wait`
    #   seconds have passed; a refusal is appended to `refusals`. The check and the
    #   reservation happen under the ledger's lock, so parallel calls cannot reserve the
    #   same money.
    def reserve_request(self, *, call_id: str, request_id: str, input_usd: float,
                        output_rate: float, requested: int, minimum: int,
                        wait: float = 60.0, clock=time.monotonic) -> tuple[int, float, str, float]:
        t0 = clock()
        with self._cond:
            # A ledger opened without an envelope is bounded by its run ceiling;
            # one with neither (a reserve as large as the allowance) has nothing
            # to spend, so a request that costs anything is refused, never sent
            # unbounded.
            envelope = self.envelope_usd if self.envelope_usd > 0 else self.run_usd_ceiling
            free_of_charge = input_usd <= 0 and output_rate <= 0
            while True:
                free = envelope - self.spent() - self.reserved()
                # Output that costs nothing still needs its input to fit.
                fits = (int((free - input_usd) / output_rate + 1e-6)  # float noise
                        if output_rate > 0 else requested if free >= input_usd else 0)
                limit = min(requested, fits) if envelope > 0 or free_of_charge else 0
                if limit >= min(minimum, requested) and limit > 0:
                    amount = input_usd + limit * output_rate
                    self.inflight[request_id] = (call_id, amount)
                    self.proxied[call_id] += 1
                    return limit, amount, "", clock() - t0
                left = wait - (clock() - t0)
                if self.inflight and left > 0:
                    self._cond.wait(timeout=min(left, 5.0))
                    continue
                need = input_usd + min(minimum, requested) * output_rate
                free = envelope - self.spent() - self.reserved()
                why = (f"this request needs ${need:.2f} reserved for its worst case (its input, and "
                       f"at least {min(minimum, requested):,} output tokens), and ${max(free, 0):.2f} "
                       f"of the ${envelope:.2f} allowance including the reserve is left "
                       f"(${self.spent():.2f} spent, ${self.reserved():.2f} reserved for requests in "
                       "flight)")
                self.refusals.append(why)
                return 0, 0.0, why, clock() - t0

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

    # Marks a round's start; the previous open round is complete and its cost (spend since
    #   it started) is recorded in `round_usd`, never lowering a cost carried from the run
    #   this one continues (a replayed round costs next to nothing).
    def start_round(self, key: str) -> None:
        with self._lock:
            if self._round_open is not None:
                prev, at = self._round_open
                self.round_usd[prev] = max(self.round_usd.get(prev, 0.0), round(self.usd - at, 6))
            self._round_open = (key, self.usd)

    # Returns: (amount, basis): 0.0 for a round the continued run completed (its calls
    #   replay); else the most expensive completed round of this run and its origins; else
    #   an equal share of what is left of the working allowance (`left`, the amount the
    #   round is admitted against) for the rounds_left rounds still allowed, so a round with
    #   nothing measured yet is never planned above what is left.
    def round_estimate(self, *, key: str, rounds_left: int) -> tuple[float, str]:
        with self._lock:
            if key in self.carried_rounds:
                return 0.0, ("completed in the run this one continues: its calls replay at no "
                             "charge where they are the same calls")
            done = {k: v for k, v in self.round_usd.items() if v > 0}
        if done:
            key, cost = max(done.items(), key=lambda kv: kv[1])
            return cost, (f"the most expensive completed round (round "
                          f"{key.rsplit('/', 1)[-1]}) cost {usd(cost)}")
        left = max(self.left(), 0.0)
        n = max(rounds_left, 1)
        each = left / n
        return each, (f"no completed round to measure yet, so the ${left:.2f} left of the "
                      f"working allowance shared by the {n} round{'' if n == 1 else 's'} still "
                      f"allowed, {usd(each)}")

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


# Finds a BudgetExceeded in an exception, a nested ExceptionGroup or the `__cause__` chain.
#   Builders and reviewers run under asyncio.gather(return_exceptions=True), and a budget
#   stop can come back inside a group or as the cause of another exception; without
#   unwrapping it, a budget stop in review would be recorded as a review failure and the
#   run would keep spending.
# Returns: The first BudgetExceeded found, or None.
def find_budget_error(exc: BaseException) -> BudgetExceeded | None:
    if isinstance(exc, BudgetExceeded):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            found = find_budget_error(inner)
            if found is not None:
                return found
    cause = getattr(exc, "__cause__", None)
    return find_budget_error(cause) if cause is not None else None
