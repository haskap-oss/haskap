# harness/providers/chain.py
# Purpose: The connection side of moving a call to a backup: which connections are usable now,
#   why an entry (a model on a connection) was left, what a run found unusable, and the
#   failures of a connection the person turned off.
# Used by: harness.host.cli (the connections a host run starts with), harness.runtime.proxy
#   (a turned-off connection's failure), harness.runtime.dispatch_gate (the entry a call runs
#   on), harness.runtime.risk_model, harness.subscription (broker, policy and the loop's
#   plan_role and continuation), harness.providers.search; harness.agents.chain, which keeps
#   a loop run's per-agent chains (their profiles, builder slots, helpers and reviewers) and
#   forwards every name here to this module.
#
# An entry is a model and the connection that pays for it (route: an adapter id in
# harness.providers): claude-code is the Claude subscription and anthropic the Anthropic API
# for the same anthropic/... model, so the route says what a call costs. This module holds no
# connection and makes no request:
# - Is this failure a reason to move on? cause_of. Only an entry that has become
#   unavailable (authentication or sign-in refused or expired, a model the route
#   does not serve, a refusal about the account in ROUTE_REFUSALS or a bare HTTP
#   403) or has hit a limit (a usage limit or used-up balance, a rate limit or
#   outage after the retries the call already makes) is left. Anything else (the
#   role could not finish, a malformed answer, a guard refusal, failing tests, the
#   step bound, a content refusal, a spending stop, an unclassified failure) ends
#   the call on the entry that ran it.
# - Which connections are usable? routes_now: read from local records, never asked of a
#   provider; a sandboxed run reads them through its supervisor and keeps what it learns
#   itself for the rest of the run (Block).
# - Why was an entry left, in the record's words? Check, Tried, problem_of.
# Moved from harness.agents.chain unchanged; what stayed there is a loop run's alone.

from __future__ import annotations

import json
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from harness.subscription import classify

# How long a route that hit a rate limit or an outage is left alone when the
# provider gave no time of its own: Haskap's operational choice, not a
# provider's figure and never shown as a reset time.
COOLDOWN_SECONDS = 600
CHAIN_ROUTES_ENV = "HASKAP_CHAIN_ROUTES"

UNAVAILABLE, LIMIT = "unavailable", "limit"

# What a refusal (``classify.REFUSED``) says about the *connection* rather than
# the task: the account may not use this, needs a second step, a key limited to
# other scenarios, a plan whose conditions are not met. Anything else REFUSED
# means the request was bad or the content was refused: the task's, never a
# reason to change model.
ROUTE_REFUSALS = frozenset({
    "zai_no_permission", "zai_two_factor", "zai_key_scope", "zai_no_balance_plan",
    "zai_fair_usage", "zai_403", "permission_denied_error", "permission_error",
    "anthropic_permission", classify.SHARING_LIMIT + "_not_eligible",
    "subscription_sharing_user_not_eligible", "haskap_turned_off", "haskap_disconnected",
    "haskap_route_restricted", "openai_ip_not_allowed", "openai_unsupported_region"})
# The code of a call Haskap itself stopped because the person turned its
# connection off while it ran (``switched_off``): the connection, never the task.
TURNED_OFF = "haskap_turned_off"
# The same for a connection the person disconnected (or signed out of).
DISCONNECTED = "haskap_disconnected"
# Either: Haskap stopped the call at the person's word, read live before each
# entry, so it is never kept as a refusal or a block.
STOPPED = frozenset({TURNED_OFF, DISCONNECTED})
# How often a process tells that calls on an API connection complete, when
# nothing is kept for its key (``remember_api_outcome``): for the card's "Last
# used successfully" only.
LAST_USED_EVERY = 60.0
_LAST_TOLD: dict[tuple[str, str], float] = {}
CONTENT_REFUSALS = frozenset({"zai_content_filter", "content_filter", "cyberPolicy",
                              "misalignmentPolicyViolation"})


# Returns the model family of an entry from the capability registry (a GLM model on the GLM
# Coding Plan is zai whatever runtime runs it).
def entry_family(route: str, model: str) -> str:
    from harness.providers.availability import entry_family as family

    return family(route, model)


# One model on one connection (route).
@dataclass(frozen=True)
class Entry:
    route: str
    model: str

    # Returns {route, model}.
    def view(self) -> dict:
        return {"route": self.route, "model": self.model}


# The entry a call is running on now (ACTIVE): agent id, index, entry and profile id.
@dataclass(frozen=True)
class Active:
    agent_id: str
    index: int
    entry: Entry
    profile: str = ""


ACTIVE: ContextVar[Active | None] = ContextVar("haskap_chain_active", default=None)


# Returns the Active entry of the current context, or None.
def active() -> Active | None:
    return ACTIVE.get()


# ------------------------------------------------------------------ the chains


# Returns "api" (billed per token), "subscription" (a plan) or "unknown" for a route.
def kind_of(route: str) -> str:
    from harness import providers

    a = providers.adapter(route)
    if a is None:
        return "unknown"
    return "subscription" if a.route == providers.SUBSCRIPTION else "api"


# Returns the (engine role, model) pairs some entry of route kind runs.
def pairs(chains: dict, kind: str) -> frozenset[tuple[str, str]]:
    return frozenset((c.role, e.model) for c in chains.values() for e in c.entries
                     if kind_of(e.route) == kind)


# Tells whether a route is supported (harness.providers.supported).
def _supported(route: str) -> bool:
    from harness import providers

    return providers.supported(route)


# Tells whether a route is an API route the run could actually spend on: billed per token
# and still supported.
def _paid(route: str) -> bool:
    from harness import providers

    return kind_of(route) == "api" and providers.supported(route)


# Tells whether any chain holds a paid API entry.
def has_api(chains: dict) -> bool:
    return any(_paid(e.route) for c in chains.values() for e in c.entries)


# Returns the API allowance this run's definition authorises, in dollars; 0 when none.
# allowance_approved is the person's approval (a positive number, or true for the run
# budget run_usd); no other amount counts. Without it there is no allowance, whatever the
# chains hold: a team of paid API entries alone is not an approval to spend, and its run
# budget is a limit only. chains is accepted for the callers that pass them.
def approved_allowance(params: dict | None, chains: dict | None = None) -> float:
    params = params or {}
    run_usd = float(params.get("run_usd") or 0)
    raw = params.get("allowance_approved")
    if isinstance(raw, bool):
        return run_usd if raw else 0.0
    if isinstance(raw, int | float):
        return float(raw) if raw > 0 else 0.0
    return 0.0


# ------------------------------------------------------------------ failures


# Why an entry was left: the failure and its class (UNAVAILABLE or LIMIT), the classify
# kind, code, label, reset time, whether confirmed, the provider's words and, for an entry
# ruled out before it ran, the connection's state.
@dataclass(frozen=True)
class Cause:
    klass: str                      # UNAVAILABLE or LIMIT
    kind: str                       # the classify kind, or "route_unavailable"
    code: str = ""
    label: str = ""
    reset_at: float | None = None
    confirmed: bool = True
    detail: str = ""
    # For an entry ruled out before it ran because its connection is not usable:
    # what the connection's state was (``harness.providers.availability``:
    # ``not_connected``, ``rejected``, ``expired``, ``not_permitted``, ...).
    route_state: str = ""

    # Returns the cause for records, with the provider's words on one line, scrubbed of
    # credentials and cut to 300 characters.
    def view(self) -> dict:
        from harness.runtime.credentials import scrub

        out = {"class": self.klass, "kind": self.kind, "code": self.code, "label": self.label,
               "reset_at": self.reset_at, "confirmed": self.confirmed}
        if self.route_state:
            out["route_state"] = self.route_state
        if self.detail:
            # The provider's own words, on one line, with any credential out.
            out["detail"] = scrub(" ".join(self.detail.split()))[:300]
        return out


# Returns the reason to leave an entry that a failure is, or None when it is the task's (or
# unknown), which never moves a call to another model.
# Returns: LIMIT for EXHAUSTED (confirmed) and for LIMITED, RATE_UNKNOWN or OUTAGE (as
#   confirmed as the failure says); UNAVAILABLE for AUTH and UNSUPPORTED, and for REFUSED
#   when its code is in ROUTE_REFUSALS or it is an HTTP 403 without a code, and not a
#   content refusal. None for everything else.
def cause_of(failure: classify.Failure | None) -> Cause | None:
    if failure is None:
        return None
    k = failure.kind
    if k == classify.EXHAUSTED:
        return Cause(LIMIT, k, failure.code, failure.label, failure.reset_at, True,
                     failure.detail)
    if k in (classify.LIMITED, classify.RATE_UNKNOWN, classify.OUTAGE):
        return Cause(LIMIT, k, failure.code, failure.label, failure.reset_at, failure.confirmed,
                     failure.detail)
    if k in (classify.AUTH, classify.UNSUPPORTED):
        return Cause(UNAVAILABLE, k, failure.code, failure.label, None, True, failure.detail)
    if k == classify.REFUSED and failure.code not in CONTENT_REFUSALS and (
            failure.code in ROUTE_REFUSALS
            or (failure.http_status == 403 and not failure.code)):
        return Cause(UNAVAILABLE, k, failure.code, failure.label, None, True, failure.detail)
    return None


# ------------------------------------------------------------------ connections


# Returns the connections as they are now, without any secret, for a run that cannot read
# them itself: {route: {connected, permitted, state, reason, switch, offered, limit,
# model_limits, refused_modes}}. Read by the supervisor.
def snapshot(route_ids=None) -> dict[str, dict]:
    from harness.providers import accounts

    out = {}
    for rid, r in accounts.routes().items():
        if route_ids is not None and rid not in route_ids:
            continue
        out[rid] = {"connected": r.connected, "permitted": r.permitted, "state": r.state,
                    "reason": r.reason, "switch": r.on,
                    "offered": sorted(r.offered) if r.offered is not None else None,
                    # The recorded usage limit as the one rule reads it
                    # (``accounts.limit_state``), so a run that cannot read the
                    # records judges a limit exactly as every page does.
                    **({"limit": r.limit} if r.limit else {}),
                    # An API key's refusals of single models (``api_limits``).
                    **({"model_limits": r.model_limits} if r.model_limits else {}),
                    # The ways of running it its provider does not allow
                    # (``route_policy``: read here, where the policy is).
                    **({"refused_modes": r.refused_modes} if r.refused_modes else {})}
    return out


# Marks in snap each connection that could not run when the run started as unusable, with
# why ("not_installed" when the reason mentions install, else "expired"); a connection
# already restricted by policy keeps its own reason.
# Returns: snap, changed in place.
def with_refusals(snap: dict[str, dict], refusals: dict[str, str]) -> dict[str, dict]:
    for route, why in (refusals or {}).items():
        if (snap.get(route) or {}).get("state") == "restricted":
            continue        # its own reason stands (harness.providers.route_policy)
        row = dict(snap.get(route) or {"connected": True, "permitted": True, "offered": None})
        row.update(state="not_installed" if "install" in why else "expired", reason=why)
        snap[route] = row
    return snap


# Tells whether this process runs inside a run's sandbox (the sandbox marker variable).
def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


LIVE_SECONDS = 2.0
_live: tuple[float, str, dict] | None = None


# Builds accounts.Route rows from a supervisor's snapshot. A route the snapshot does not
# mention is taken as connected, permitted and ready.
def _from_snapshot(snap: dict | None) -> dict:
    from harness import providers
    from harness.providers import accounts

    out = {}
    for rid, a in providers.registry().items():
        s = (snap or {}).get(rid)
        if s is None:
            out[rid] = accounts.Route(a, True, True, "ready")
            continue
        offered = s.get("offered")
        out[rid] = accounts.Route(
            a, bool(s.get("connected")), bool(s.get("permitted")), str(s.get("state") or "ready"),
            str(s.get("reason") or ""), frozenset(offered) if offered is not None else None,
            limit=s.get("limit") if isinstance(s.get("limit"), dict) else None,
            model_limits=(s.get("model_limits") if isinstance(s.get("model_limits"), dict)
                          else None),
            switch=s.get("switch") is not False,
            refused_modes=(s.get("refused_modes") if isinstance(s.get("refused_modes"), dict)
                           else None))
    return out


# Returns the connections as accounts.Route rows as they are now: the local records outside
# a sandbox when CHAIN_ROUTES_ENV is unset; otherwise what the supervisor reports through
# the broker (cached at most LIVE_SECONDS), else the snapshot the run started with
# (CHAIN_ROUTES_ENV), else every route usable. Switches turned off are always applied live
# (_fresh_switches). This is the check before a chain's next entry; where each request
# leaves, the switch is read again (harness.runtime.switchgate) and a disconnected route's
# key is dropped from the egress proxy. A request already sent is not recalled.
def routes_now() -> dict:
    global _live
    from harness.providers import accounts

    if not _sandboxed() and not os.environ.get(CHAIN_ROUTES_ENV):
        return accounts.routes()
    now = time.monotonic()
    where = os.environ.get("HASKAP_PLAN_SOCKET", "")
    if _live is not None and now - _live[0] < LIVE_SECONDS and _live[1] == where:
        return _fresh_switches(_from_snapshot(_live[2]))
    from harness.subscription import broker

    live = broker.remote_routes()
    if live is not None:
        _live = (now, where, live)
        return _fresh_switches(_from_snapshot(live))
    raw = os.environ.get(CHAIN_ROUTES_ENV)
    snap: dict | None = None
    if raw:
        try:
            snap = json.loads(raw)
        except ValueError:
            snap = None
    return _fresh_switches(_from_snapshot(snap))


# Marks off every connection the person has switched off or disconnected now, read from
# the supervisor at this moment (never a copy). A connection turned on again since stays as
# the copy says until the copy is renewed.
# Returns: a copy of rows with those changes.
def _fresh_switches(rows: dict) -> dict:
    from harness.providers import accounts
    from harness.runtime import switchgate

    now = switchgate.states()
    if not now:
        return rows
    out = dict(rows)
    for rid, state in now.items():
        r = out.get(rid)
        if r is None:
            continue
        if state == switchgate.DISCONNECTED and not r.disconnected:
            out[rid] = accounts._gone(r.adapter)
        elif state == switchgate.OFF and r.on:
            out[rid] = accounts._off(r.adapter, r.offered)
    return out


# Tells whether the person has turned route's Use this connection switch off, as it is now
# (the switch file, or the supervisor inside a sandbox; the run's copy only when no
# supervisor can be asked). Only the person's switch: a limit or a refused key does not
# count here. Where a request is sent the switch is read again under a lease
# (harness.runtime.switchgate); this is the check before a turn starts.
def switched_off(route: str) -> bool:
    if not route:
        return False
    from harness.runtime import switchgate

    try:
        return not switchgate.is_on(route)
    except switchgate.Unknown:
        # A sandboxed process with no supervisor to ask: what it was given.
        r = routes_now().get(route)
        return r is not None and not r.on


# Returns the failure a call stopped for a turned-off (or disconnected) connection ends on:
# REFUSED with HTTP 403 and code TURNED_OFF or DISCONNECTED, which cause_of reads as
# unavailable, so the chain moves to its next eligible entry or pauses when none is left.
def turned_off_failure(route: str, *, disconnected: bool = False) -> classify.Failure:
    if disconnected:
        return classify.Failure(classify.REFUSED, f"{_connection_name(route)} was disconnected "
                                "in Model providers", 403, DISCONNECTED)
    return classify.Failure(classify.REFUSED, f"{_connection_name(route)} was turned off in "
                            "Model providers", 403, TURNED_OFF)


# Returns turned_off_failure for the route as it is now: disconnected, or turned off
# (also when its state cannot be read).
def stopped_failure(route: str) -> classify.Failure:
    from harness.runtime import switchgate

    try:
        state = switchgate.state_of(route)
    except switchgate.Unknown:
        state = switchgate.OFF
    return turned_off_failure(route, disconnected=state == switchgate.DISCONNECTED)


# ------------------------------------------------------------------ what a run learned


# An entry or route the run itself found unusable, and until when (None: for the rest of
# the run).
@dataclass
class Block:
    cause: Cause
    until: float | None = None

    # Tells whether the block still holds at now.
    def live(self, now: float) -> bool:
        return self.until is None or self.until > now


# Returns what a failure takes out for the rest of the run: the whole route for an
# account-wide condition (AUTH, EXHAUSTED, REFUSED) and, on a subscription, for any limit
# (every model on it draws on one allowance); "route|model" otherwise (a model the route
# does not serve, an API key's rate limit or outage, which the provider keeps per model).
def _block_key(cause: Cause, route: str, model: str) -> str:
    if cause.kind in (classify.AUTH, classify.EXHAUSTED, classify.REFUSED) or (
            cause.klass == LIMIT and kind_of(route) == "subscription"):
        return route
    return f"{route}|{model}"


# Remembers in billing.blocks that the run found route (or the model on it) unusable: until
# the cause's reset time when it gives one in the future, for COOLDOWN_SECONDS for a rate
# limit or outage without one, else for the rest of the run. A call stopped by the person's
# switch is not blocked (the switch is read live before every entry).
def block(billing, route: str, model: str, cause: Cause, now: float | None = None) -> None:
    if cause.code in STOPPED:
        # The switch is read live before every entry (``routes_now``): turned
        # on again, the connection is eligible again in this same run.
        return
    now = time.time() if now is None else now
    if cause.reset_at and cause.reset_at > now:
        until: float | None = cause.reset_at
    elif cause.kind in (classify.LIMITED, classify.RATE_UNKNOWN, classify.OUTAGE):
        until = now + COOLDOWN_SECONDS
    else:
        until = None
    billing.blocks[_block_key(cause, route, model)] = Block(cause, until)


# Returns the live block on the route or on the model on it, or None; expired blocks are
# removed.
def blocked(billing, route: str, model: str, now: float | None = None) -> Block | None:
    now = time.time() if now is None else now
    for key in (route, f"{route}|{model}"):
        b = billing.blocks.get(key)
        if b is not None:
            if b.live(now):
                return b
            billing.blocks.pop(key, None)
    return None


# Records an API key the provider refused in a run (AUTH) as rejected, so every page that
# judges the connection says so until the person replaces it
# (provider_keys.record_rejection). Not done for a plan route (its broker records it) or
# inside a sandbox (the supervisor does it at the end, remember_run_refusals).
# Returns: True when recorded; a failure to record is swallowed.
def note_refusal(route: str, cause: Cause | None, *, where: str = "in a run",
                 started_at: float | None = None) -> bool:
    if cause is None or cause.kind != classify.AUTH or _sandboxed():
        return False
    from harness import providers

    a = providers.adapter(route)
    if a is None or a.route != providers.API:
        return False
    try:
        from harness.runtime import provider_keys

        provider_keys.record_rejection(route, where, started_at=started_at, code=cause.code)
    except Exception:  # noqa: BLE001 - the record of a refusal must not end the run
        return False
    return True


# Keeps beyond this run what an API key's provider answered a real call
# (harness.providers.api_limits, read by accounts.limit_state): a refusal cause of the kind
# kept there, or, with no cause, a completed call, which clears what was kept for the key
# and model. A completed call with nothing to clear is reported at most once a minute per
# connection and model (for the card's "Last used successfully"). Calls stopped by the
# person's switch keep nothing.
# Returns: True when kept; errors are swallowed.
# Side effects: writes the records directly outside a sandbox; inside one, reports through
#   the broker (broker.report_key_outcome), which keeps it for the run's starting key only.
def remember_api_outcome(route: str, model: str, cause: Cause | None = None) -> bool:
    from harness.providers import api_limits

    if route not in api_limits.ROUTES or (cause is not None and cause.code in STOPPED):
        # A call Haskap stopped because the person turned the connection off
        # says nothing about the key: nothing is kept, no Try again is used.
        return False
    failure = None
    if cause is None:
        r = routes_now().get(route)
        mid = model.split("/", 1)[-1]
        if r is None:
            return False
        if not (r.limit or (r.model_limits or {}).get(mid)):
            # Nothing kept to end: told only so the connection's card can say
            # when it last answered (``harness.providers.last_used``), at most
            # once a minute per connection and model from this process.
            now = time.monotonic()
            if now - _LAST_TOLD.get((route, model), -LAST_USED_EVERY) < LAST_USED_EVERY:
                return False
            _LAST_TOLD[(route, model)] = now
    else:
        failure = classify.Failure(cause.kind, cause.detail or cause.label, None, cause.code,
                                   cause.reset_at)
    try:
        if _sandboxed():
            from harness.subscription import broker

            return broker.report_key_outcome(route, "completed" if failure is None else "failed",
                                             failure.view() if failure is not None else None,
                                             model)
        from harness.providers import accounts

        return accounts.api_outcome(route, model, completed=failure is None, failure=failure)
    except Exception:  # noqa: BLE001 - the record of a refusal must not end the run
        return False


# For a run that has ended, records as refused every API key its audit shows the provider
# refused (an auth cause in a chain_transition or a chain_exhausted entry), unless the key
# was replaced after the run began. Run by the supervisor, outside the sandbox.
# Returns: the routes recorded.
def remember_run_refusals(run_dir) -> list[str]:
    from pathlib import Path

    from harness.record.jsonl import read_jsonl

    try:
        audit = list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except (OSError, ValueError):
        return []
    start = next((e for e in audit if e.get("event") == "run_start"), {})
    began: float | None = None
    try:
        from datetime import datetime

        began = datetime.fromisoformat(str(start.get("ts"))).timestamp() if start.get("ts") else None
    except ValueError:
        began = None
    seen: list[str] = []
    for e in audit:
        rows = []
        if e.get("event") == "chain_transition":
            rows.append((e.get("from_route"), e.get("cause") or {}))
        elif e.get("event") == "chain_exhausted":
            rows += [(x.get("route"), x.get("cause") or {}) for x in e.get("entries") or []
                     if x.get("outcome") == "failed"]
        for route, cause in rows:
            if route in seen or cause.get("kind") != classify.AUTH or not route:
                continue
            c = Cause(str(cause.get("class") or UNAVAILABLE), classify.AUTH,
                      str(cause.get("code") or ""), str(cause.get("label") or ""))
            if note_refusal(str(route), c, where=f"in run {Path(run_dir).name}", started_at=began):
                seen.append(str(route))
    return seen


# ------------------------------------------------------------------ checking an entry


# The result of one constraint (CHECKS) on one entry, with the cause, connection state or
# allowance figures that explain a failure.
@dataclass
class Check:
    name: str
    ok: bool = True
    applies: bool = True
    reason: str = ""
    # For a check that failed because the connection is at a limit the run knows
    # of: what that was (a limit, not only a missing connection).
    cause: Cause | None = None
    # For an availability check that failed on the connection itself: its state
    # (``availability.of``'s kind: ``rejected``, ``expired``, ``not_connected``...).
    state: str = ""
    # For a spending check the ledger refused: what the allowance had and what the
    # call needed (``allowance_view``).
    figures: dict = field(default_factory=dict)

    # Returns {ok, applies, reason}.
    def view(self) -> dict:
        return {"ok": self.ok, "applies": self.applies, "reason": self.reason}


CHECKS = ("capability", "availability", "permitted", "independence", "spending", "search",
          "context")


# Returns the words for an entry blocked earlier in this run.
def _blocked_reason(b: Block) -> str:
    label = b.cause.label or "it refused the call"
    return f"Earlier in this run: {label}."


# Returns the names of the checks that failed.
def failed(checks: dict[str, Check]) -> list[str]:
    return [n for n, c in checks.items() if not c.ok]


# Returns why an entry was ruled out before it ran: the first failed check's own cause (a
# known limit), else an UNAVAILABLE cause named after that check.
def skip_cause(checks: dict[str, Check]) -> Cause:
    for n in CHECKS:
        c = checks[n]
        if not c.ok:
            if c.cause is not None:
                return c.cause
            kind = "route_unavailable" if n in ("availability", "permitted") else "constraint"
            return Cause(UNAVAILABLE, kind, n, c.reason, None, True, route_state=c.state)
    return Cause(UNAVAILABLE, "route_unavailable")


# Returns the reason of the first failed check, or "".
def reason_of(checks: dict[str, Check]) -> str:
    for n in CHECKS:
        if not checks[n].ok:
            return checks[n].reason
    return ""


# ------------------------------------------------------------------ choosing and recording


# Returns where a new call starts on its chain: the resumed index when given, else the first
# entry whose model is wanted_model (a reviewer's selection already skipped the candidate's
# families), else 0. Unusable entries are skipped by the chain loop, not here.
def start_index(chain, wanted_model: str, billing=None, routes: dict | None = None,
                *, resume: int | None = None) -> int:
    if resume is not None:
        return resume
    for i, e in enumerate(chain.entries):
        if e.model == wanted_model:
            return i
    return 0


# What an entry's failure says about the connection, in one word, for the record
# and for the page (``Tried.view``'s ``problem``): a key the provider refused, a
# sign-in that ended, a plan that expired, a connection that is not there, or a
# limit. The vocabulary is small and fixed; the provider's own words are kept in
# ``cause``.
SIGN_IN_ROUTES = frozenset({"claude-code", "chatgpt"})
PLAN_EXPIRED_CODES = frozenset({"zai_plan_expired", "zai_enterprise_expired"})
BALANCE_CODES = frozenset({"zai_no_balance_api", "openai_insufficient_quota",
                           "anthropic_credit_balance", "openai_spend_limit",
                           "anthropic_usage_limit", "anthropic_spend_cap",
                           "exceeded_current_quota_error"})


# Returns what an entry's cause says about the connection, by kind and code (never by the
# provider's wording): key_rejected, signed_out, plan_expired, not_connected, not_permitted,
# not_installed, other_method, refused, restricted, limit, balance, rate, outage,
# unsupported or other.
def problem_of(route: str, cause: Cause | None, outcome: str = "failed") -> str:
    if cause is None:
        return "other"
    k, code = cause.kind, cause.code
    if k == classify.AUTH:
        if code in PLAN_EXPIRED_CODES:
            return "plan_expired"
        return "signed_out" if route in SIGN_IN_ROUTES else "key_rejected"
    if k == "route_unavailable":
        state = cause.route_state
        if state == "expired":
            if route in SIGN_IN_ROUTES:
                return "signed_out"
            return "plan_expired" if "expired" in (cause.label or "").lower() else "key_rejected"
        return {"rejected": "key_rejected", "not_connected": "not_connected",
                "not_permitted": "not_permitted", "not_installed": "not_installed",
                "other_method": "other_method"}.get(state, "other")
    if k == classify.REFUSED:
        from harness.providers import route_policy

        # A way in or a run mode the provider's rules do not allow
        # (harness.providers.route_policy): nothing on the card puts it right.
        return ("not_permitted" if code == TURNED_OFF else
                "not_connected" if code == DISCONNECTED else
                "restricted" if code == route_policy.CODE else "refused")
    if k == classify.EXHAUSTED:
        return "balance" if code in BALANCE_CODES or kind_of(route) == "api" else "limit"
    if k in (classify.LIMITED, classify.RATE_UNKNOWN):
        return "rate"
    if k in (classify.OUTAGE, classify.AMBIGUOUS):
        return "outage"
    if k == classify.UNSUPPORTED:
        return "unsupported"
    return "other"


# What the person can put right on the connection's own card: a key or sign-in
# that was refused, ended or missing, a plan that expired, a connection turned
# off for new runs, a runtime that is not installed. A pause is for these (and
# for limits); nothing else about a chain that ran out is the person's to fix
# here.
CONNECTION_PROBLEMS = frozenset({"key_rejected", "signed_out", "plan_expired", "not_connected",
                                 "not_permitted", "not_installed", "other_method", "refused"})


# Tells whether an entry was left because its connection needs the person
# (CONNECTION_PROBLEMS), as opposed to a limit, a model it cannot serve or the task.
def needs_connection(route: str, cause: Cause | None) -> bool:
    return (cause is not None and cause.klass == UNAVAILABLE
            and problem_of(route, cause) in CONNECTION_PROBLEMS)


# One entry's part in a call (failed or skipped, with its cause and checks), for the record
# of why a chain ran out.
@dataclass
class Tried:
    index: int
    entry: Entry
    outcome: str                    # "failed" or "skipped"
    cause: Cause | None = None
    checks: dict[str, Check] = field(default_factory=dict)

    # Returns the entry's record: reason, cause, problem, failed checks and, for a refused
    # spending check, the allowance figures.
    def view(self) -> dict:
        reason = (self.cause.label if self.cause is not None and self.outcome == "failed"
                  else reason_of(self.checks) if self.checks else "")
        out = {"index": self.index, **self.entry.view(), "outcome": self.outcome,
               "reason": reason or (self.cause.label if self.cause else "")}
        if self.cause is not None:
            out.update(cause=self.cause.view(), problem=problem_of(self.entry.route, self.cause))
        if self.checks:
            out["failed_checks"] = failed(self.checks)
            spend = self.checks.get("spending")
            if spend is not None and not spend.ok and spend.figures:
                out["allowance"] = dict(spend.figures)
        return out


# Returns a connection's display name as the Troubleshooting report uses it, else its
# adapter's name, else the route id.
def _connection_name(route: str) -> str:
    from harness import providers

    try:
        from harness.ui import troubleshooting as ts

        return ts.connection_of(route)
    except Exception:  # noqa: BLE001 - a label
        a = providers.adapter(route)
        return a.name if a is not None else route
