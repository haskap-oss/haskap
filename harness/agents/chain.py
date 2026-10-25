# harness/agents/chain.py
# Purpose: Ordered backup chains at execution: what each agent runs on, and when it moves to a
#   backup.
# Used by: harness.agents.sdk_stages (the chain loop), harness.agents.roles, harness.agents.spec,
#   harness.cli, harness.github.drafts, harness.pipeline,
#   harness.loop.calls,
#   harness.delegation (package, agents, runner), harness.research (helper_search, routes, run,
#   search_policy, search_switch), harness.runtime (dispatch_gate, proxy),
#   harness.specialists.documentation, harness.subscription (broker, continuation, plan_role,
#   policy, request_enforcement), harness.record.resume_needs, harness.workflow.agents and
#   harness.ui (reader, run_graph, search_view, server, troubleshooting).
#
# A run's definition freezes, per agent, an ordered chain of entries
# (parameters.agents: {"<agent id>": {"profile", "parent", "chain": [{route,
# model}, ...]}}). chain[0] is the primary and the rest are the person's saved
# backups, in order, at most POSITIONS. Each entry is a model and the connection
# that pays for it (route: an adapter id in harness.providers): claude-code is the
# Claude subscription and anthropic the Anthropic API for the same anthropic/...
# model, so the route says what a call costs.
# This module holds no connection and makes no request; the chain loop is
# harness.agents.sdk_stages (run_traced_role, _chained_call), and this module
# answers its questions:
# - Which agent is this call? CURRENT_AGENT (set by the call sites), else the
#   agent its role and builder slot stand for (agent_for).
# - Is this failure a reason to move on? cause_of. Only an entry that has become
#   unavailable (authentication or sign-in refused or expired, a model the route
#   does not serve, a refusal about the account in ROUTE_REFUSALS or a bare HTTP
#   403) or has hit a limit (a usage limit or used-up balance, a rate limit or
#   outage after the retries the call already makes) is left. Anything else (the
#   role could not finish, a malformed answer, a guard refusal, failing tests, the
#   step bound, a content refusal, a spending stop, an unclassified failure) ends
#   the call on the entry that ran it.
# - May the next entry take over? evaluate: the per-entry check of
#   harness.providers.availability.entry_check (capability, connection,
#   permission, mode, limits, billing, search, context and, for a reviewer, the
#   candidate's families), plus what the run itself found unusable (block) and,
#   for an entry that writes a candidate, whether it would leave a reviewer slot
#   without an independent model (independence_gap). Entries outside the chain
#   are never considered.
# - What does the Start screen say? routing_summary, from the frozen chains alone.
# A chain with no entry left ends the call through exhausted: a pause with the
# work saved (ChainPaused, a plan_role.PlanPaused) when a limit or a connection
# the person can put right is among the reasons, else ChainExhaustedError; the
# record says per entry why it could not take the work. Which connections are
# usable is read from local records, never asked of a provider; a sandboxed run
# reads them through its supervisor (routes_now) and keeps what it learns itself
# for the rest of the run (Block).

from __future__ import annotations

import json
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from harness.runtime.agent_profiles import POSITIONS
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

# The agent id a role stands for when its call site names none (the contract's
# top-level slots). A builder's is its position in the team.
ROLE_AGENTS = {
    "rnd_compare": "research", "synthesizer": "coordinator", "planner": "planner",
    "dependency_check": "dependency-check", "escalation": "escalation",
    "security_reviewer": "security-reviewer", "architecture_reviewer": "design-reviewer",
    "test_engineer": "test-engineer", "browser_acceptance": "browser-acceptance",
    "visual_inspector": "visual-inspector",
    "spec": "spec", "evaluator": "evaluator", "documentation": "documentation",
}
# The Evaluator judges work as a reviewer does: held to the same independence.
REVIEWER_PROFILES = frozenset({"reviewer-security", "reviewer-architecture", "lead-reviewer",
                               "reviewer-helper", "evaluator"})
# The roles whose verdicts judge a candidate: a team slot of any is a reviewer
# slot (a reviewer's helpers are not: they never count as a review), the
# Evaluator's included, held to the same independence.
REVIEWER_ROLES = frozenset({"security_reviewer", "architecture_reviewer", "evaluator"})

CURRENT_AGENT: ContextVar[str | None] = ContextVar("haskap_chain_agent", default=None)
# Set for a loop fan-out's helper call (harness.loop.calls), which runs under its lead's
# role: its role records then name the helper agent it ran as (CURRENT_AGENT).
LOOP_HELPER: ContextVar[bool] = ContextVar("haskap_chain_loop_helper", default=False)
# Capabilities one call needs beyond its agent's profile (harness.loop: an
# Evaluator scoring an interface from screenshots needs "vision").
EXTRA_NEEDS: ContextVar[tuple[str, ...]] = ContextVar("haskap_chain_extra_needs", default=())
# The families whose work is in the candidate under review: the builder's, its
# integrated helpers' (nested ones included) and every model of its chain that
# worked on it. Set around a reviewer's call and read by its helpers.
CANDIDATE_FAMILIES: ContextVar[frozenset[str] | None] = ContextVar(
    "haskap_candidate_families", default=None)
# The families already in the candidate that a contributor's call (the
# Documentation role's: harness.workflow.agents.CONTRIBUTOR_ROLES) writes into:
# its builder's, its builder's helpers' and every model of the builder's chain
# that worked on it. Set around that call by harness.agents.sdk_stages; None
# outside one.
CONTRIBUTING_TO: ContextVar[frozenset[str] | None] = ContextVar(
    "haskap_chain_contributing_to", default=None)
# The context, in tokens, the call about to move along a chain needs of its
# next entry: what it sends (``_chained_call``). None: not known.
NEED_TOKENS: ContextVar[int | None] = ContextVar("haskap_chain_need_tokens", default=None)


# Returns a low estimate of the tokens text takes (four bytes a token): an entry is refused
# for its context only when even this does not fit.
def need_of(text: str) -> int:
    return len((text or "").encode("utf-8")) // 4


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


# One agent's frozen chain: its id, profile, engine role, entries (primary first), parent
# and whether the person edited it.
@dataclass(frozen=True)
class AgentChain:
    agent_id: str
    profile: str
    role: str                        # the engine role (harness.models.Role value)
    entries: tuple[Entry, ...]
    parent: str | None = None
    edited: bool = False

    # Returns the capabilities every entry must have: the profile's needs (tool_calls for an
    # unknown profile) plus the call's EXTRA_NEEDS.
    @property
    def needs(self) -> tuple[str, ...]:
        from harness.runtime.agent_profiles import BY_ID

        d = BY_ID.get(self.profile)
        base = tuple(d.needs) if d is not None else ("tool_calls",)
        # What this one call needs beyond its profile (a loop Evaluator given
        # screenshots needs image input): a chain entry without it is skipped.
        return tuple(dict.fromkeys((*base, *(EXTRA_NEEDS.get() or ()))))

    # Returns the profile's display name, or the agent id for an unknown profile.
    @property
    def name(self) -> str:
        from harness.runtime.agent_profiles import BY_ID

        d = BY_ID.get(self.profile)
        return d.name if d is not None else self.agent_id

    # Returns the chain as a dict for records.
    def view(self) -> dict:
        return {"agent": self.agent_id, "profile": self.profile, "role": self.role,
                "parent": self.parent, "chain": [e.view() for e in self.entries]}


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


# Returns the agent profile the call of role being made now runs as: agent's chain's, else
# the active entry's, else the chain of the agent the role stands for in the run's policy
# (agent_for); "" when the run has no chains or none is found.
def calling_profile(role, agent: str | None = None) -> str:
    from harness.subscription.policy import current

    act = active()
    if agent is None and act is not None and act.profile:
        return act.profile
    chains = current().chains
    if not chains:
        return ""
    r = str(getattr(role, "value", role) or "")
    who = agent or (act.agent_id if act is not None else None) or agent_for(chains, r)
    c = chains.get(who or "")
    return c.profile if c is not None else ""


# Tells whether a profile judges work as a reviewer does (REVIEWER_PROFILES), a custom
# agent by the profile it runs as (agent_profiles.base_of).
def reviewer_profile(profile: str) -> bool:
    from harness.runtime.agent_profiles import base_of

    return profile in REVIEWER_PROFILES or base_of(profile) in REVIEWER_PROFILES


# Tells whether an agent's turns answer a person at the conversation (the Task Planner,
# agent id "spec", or a profile whose mode is interactive) rather than run unattended. The
# entry check and the dispatch gate both ask this.
def interactive(agent_id: str, profile: str = "") -> bool:
    from harness.runtime.agent_profiles import definition

    d = definition(profile)
    return agent_id == "spec" or (d is not None and d.mode == "interactive")


# ------------------------------------------------------------------ the chains

# Returns "api" (billed per token), "subscription" (a plan) or "unknown" for a route.
def kind_of(route: str) -> str:
    from harness import providers

    a = providers.adapter(route)
    if a is None:
        return "unknown"
    return "subscription" if a.route == providers.SUBSCRIPTION else "api"


# Returns the engine role a team slot stands for (security-reviewer, design-reviewer,
# builder slots ...); "" for an id that is not a slot.
def slot_role(agent_id: str) -> str:
    from harness.workflow.definition import BUILDER_SLOTS

    if agent_id in BUILDER_SLOTS:
        return "builder"
    return next((r for r, a in ROLE_AGENTS.items() if a == agent_id), "")


# Returns the engine role an agent plays (what reviewer independence, billing and the
# (role, model) kind of a run are keyed on). Any agent with a parent is "helper" whatever
# its profile says, and never counts as a review (it is still held to independence through
# is_reviewer). A lead variant (variant_of) in a team slot plays that slot's role.
# Otherwise the profile's role ("" for an unknown profile).
def role_of(agent_id: str, profile: str, parent: str | None = None) -> str:
    from harness.runtime.agent_profiles import BY_ID

    d = BY_ID.get(profile)
    own = d.role if d is not None else ""
    if parent:
        return "helper"
    if d is not None and d.variant_of:
        return slot_role(agent_id) or own
    return own


# Returns the frozen per-agent chains of a definition's parameters, each cut to POSITIONS
# entries; entries without a model are dropped and a missing route is taken from the
# model's provider prefix. {} for a definition that has none (unsupported: harness.record.
# run_build refuses it before it runs).
def chains_of(params: dict | None) -> dict[str, AgentChain]:
    from harness import providers

    agents = (params or {}).get("agents")
    if not isinstance(agents, dict):
        return {}
    out: dict[str, AgentChain] = {}
    for aid, raw in agents.items():
        if not isinstance(raw, dict):
            continue
        entries = []
        for c in raw.get("chain") or []:
            if not isinstance(c, dict) or not str(c.get("model") or "").strip():
                continue
            model = str(c["model"]).strip()
            entries.append(Entry(str(c.get("route") or "").strip() or providers.split(model)[0],
                                 model))
        if not entries:
            continue
        profile = str(raw.get("profile") or "")
        from harness.workflow import composed

        # An agent step's slot plays its step's engine role, whatever its agent's own.
        role = composed.slot_role(params, str(aid)) or role_of(str(aid), profile,
                                                                raw.get("parent") or None)
        out[str(aid)] = AgentChain(str(aid), profile, role,
                                   tuple(entries[:POSITIONS]), parent=raw.get("parent") or None,
                                   edited=bool(raw.get("edited")))
    return out


# Tells whether a definition has frozen chains.
def chain_mode(definition: dict | None) -> bool:
    return bool(chains_of((definition or {}).get("parameters")))


# Returns the (engine role, model) pairs some entry of route kind runs.
def pairs(chains: dict[str, AgentChain], kind: str) -> frozenset[tuple[str, str]]:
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
def has_api(chains: dict[str, AgentChain]) -> bool:
    return any(_paid(e.route) for c in chains.values() for e in c.entries)


# Returns the API allowance this run's definition authorises, in dollars; 0 when none.
# allowance_approved is the person's approval (a positive number, or true for the run
# budget run_usd); no other amount counts. Without it there is no allowance, whatever the
# chains hold: a team of paid API entries alone is not an approval to spend, and its run
# budget is a limit only. chains is accepted for the callers that pass them.
def approved_allowance(params: dict | None, chains: dict[str, AgentChain] | None = None) -> float:
    params = params or {}
    run_usd = float(params.get("run_usd") or 0)
    raw = params.get("allowance_approved")
    if isinstance(raw, bool):
        return run_usd if raw else 0.0
    if isinstance(raw, int | float):
        return float(raw) if raw > 0 else 0.0
    return 0.0



# Returns the agent a role call is when its call site did not say: CURRENT_AGENT when set,
# else a builder's slot by its place among the builders (None beyond the slots), else the
# role's top-level slot (ROLE_AGENTS), or None.
def agent_for(chains: dict[str, AgentChain], role: str, *, builder_id: str | None = None,
              builders=()) -> str | None:
    named = CURRENT_AGENT.get()
    if named:
        return named
    if role == "builder":
        from harness.workflow.definition import BUILDER_SLOTS

        ids = [getattr(b, "id", None) for b in builders]
        if builder_id in ids and ids.index(builder_id) < len(BUILDER_SLOTS):
            return BUILDER_SLOTS[ids.index(builder_id)]
        return None
    return ROLE_AGENTS.get(role)


# Returns the chain of a call whose agent the definition does not list: just the model it
# was given, on its adapter's route. Nothing to move to.
def single_entry_chain(agent_id: str, role: str, model: str, billing) -> AgentChain:
    from harness import providers

    a = providers.adapter_of(model)
    route = a.id if a is not None else ""
    return AgentChain(agent_id or role, "", role, (Entry(route, model),))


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


# Tells whether a call must be independent of the candidate's authors: a reviewer or the
# Evaluator, a helper with reviewer permissions or serving a reviewer, or a reviewer profile.
def is_reviewer(role: str, chain: AgentChain, permissions: str | None = None) -> bool:
    return (role in ("security_reviewer", "architecture_reviewer", "evaluator")
            or (role == "helper" and (permissions == "reviewer" or _serves() == "reviewer"))
            or reviewer_profile(chain.profile))


# Returns what the helper this call is for serves ("reviewer" under a Lead Reviewer), or ""
# outside a helper.
def _serves() -> str:
    from harness import delegation as dlg

    node = dlg.helper_node() if hasattr(dlg, "helper_node") else None
    return str(getattr(node, "serves", "") or "")


# Returns the team slot an agent sits under (itself when it is one); a cycle or a parent
# outside the team ends the walk where it is.
def _root_of(chains: dict[str, AgentChain], c: AgentChain) -> AgentChain:
    seen = {c.agent_id}
    while c.parent and c.parent in chains and c.parent not in seen:
        c = chains[c.parent]
        seen.add(c.agent_id)
    return c


# Returns the run's reviewer slots: top-level chains whose role is in REVIEWER_ROLES.
def reviewer_slots(chains: dict[str, AgentChain]) -> list[AgentChain]:
    return [c for aid, c in sorted(chains.items()) if c.parent is None
            and c.role in REVIEWER_ROLES]


# Tells whether a reviewer's entry could review at some point of this run: connected,
# permitted and capable (a current limit passes), and not blocked by the run as unavailable.
def _review_usable(c: AgentChain, i: int, *, billing, routes: dict, now: float | None) -> bool:
    from harness.providers import availability

    e = c.entries[i]
    a = availability.of({"route": e.route, "model": e.model}, c.needs, profile=c.profile,
                        rts=routes)
    if not (a["available"] or a["kind"] == "limited"):
        return False
    b = blocked(billing, e.route, e.model, now)
    return b is None or b.cause.klass != UNAVAILABLE


# For a call on entry of a chain under a builder or a contributor (the agent itself or a
# helper below one): returns (the families that then wrote the candidate, each reviewer
# slot's first entry outside those families that could review in this run, index None when
# none is left). The families are the entry's own, those of entries this call already
# worked on (worked), and the primary of every other agent in the same tree; for a
# contributor (the Documentation role) also those already in the candidate it writes into
# (CONTRIBUTING_TO; when not set, the primary of every builder's tree). None when the call
# writes nothing a reviewer reads. Recomputed whenever a writer moves along its chain.
def reviewer_choices(chain: AgentChain, entry: Entry, *, billing, routes: dict,
                     worked: frozenset[str] = frozenset(), now: float | None = None):
    from harness.workflow.agents import CONTRIBUTOR_ROLES

    chains = getattr(billing, "chains", None) or {}
    if chains.get(chain.agent_id) is None:
        return None
    root = _root_of(chains, chains[chain.agent_id])
    if root.role == "builder":
        base: set[str] = set()
    elif root.role in CONTRIBUTOR_ROLES:
        given = CONTRIBUTING_TO.get()
        base = set(given) if given is not None else {
            entry_family(c.entries[0].route, c.entries[0].model) for c in chains.values()
            if c.entries and _root_of(chains, c).role == "builder"}
    else:
        return None
    written = {entry_family(entry.route, entry.model), *worked, *base}
    for other in chains.values():
        if other.agent_id != chain.agent_id and _root_of(chains, other).agent_id == root.agent_id:
            first = other.entries[0]
            written.add(entry_family(first.route, first.model))
    written.discard("")
    rows = []
    for rev in reviewer_slots(chains):
        k = next((i for i, e in enumerate(rev.entries)
                  if entry_family(e.route, e.model) not in written
                  and _review_usable(rev, i, billing=billing, routes=routes, now=now)), None)
        rows.append({"agent": rev.agent_id, "name": rev.name, "index": k,
                     **(rev.entries[k].view() if k is not None else {})})
    return frozenset(written), rows


# Returns the first reviewer slot that a call on entry would leave with no usable entry
# outside the candidate's families, as (reviewer chain, those families); None when every
# reviewer slot keeps one, or the call writes nothing a reviewer reads.
def independence_gap(chain: AgentChain, entry: Entry, *, billing, routes: dict,
                     worked: frozenset[str] = frozenset(), now: float | None = None):
    got = reviewer_choices(chain, entry, billing=billing, routes=routes, worked=worked, now=now)
    if got is None:
        return None
    written, rows = got
    chains = billing.chains
    lost = next((r for r in rows if r["index"] is None), None)
    return (chains[lost["agent"]], written) if lost is not None else None


# Runs every constraint a call on chain.entries[idx] must satisfy now.
# Inputs: billing carries the run's allowance, blocks, chains and search settings; worked is
#   the families of entries this call already did work on.
# Returns: {check name: Check}. The entry's own checks come from availability.entry_check
#   (for a reviewer, avoiding CANDIDATE_FAMILIES); a policy-restricted way in fails
#   availability with route_policy.CODE; a known limit fails availability with its LIMIT
#   cause (an API model the account is not given is UNAVAILABLE). When those pass, a run
#   block fails availability, and a non-reviewer entry that would leave a reviewer slot
#   without an independent model fails independence. Spending applies only to API routes.
def evaluate(chain: AgentChain, idx: int, *, billing, routes: dict, role: str,
             permissions: str | None = None, now: float | None = None,
             worked: frozenset[str] = frozenset()) -> dict[str, Check]:
    from harness.providers import availability

    e = chain.entries[idx]
    out = {n: Check(n) for n in CHECKS}
    reviewer = is_reviewer(role, chain, permissions)
    where = "planner" if interactive(chain.agent_id, chain.profile) else "run"
    ctx = availability.Context(
        where, float(billing.allowance_usd or 0.0),
        search_required=chain.agent_id in (getattr(billing, "search_required", None) or ()),
        search_params=getattr(billing, "search_params", None),
        need_tokens=NEED_TOKENS.get(),
        avoid_families=(CANDIDATE_FAMILIES.get() or frozenset()) if reviewer else frozenset())
    r = availability.entry_check(e.view(), idx, profile=chain.profile, needs=chain.needs,
                                 rts=routes, ctx=ctx)
    kind, why = r["kind"], r["reason"]
    if r["ok"]:
        pass
    elif kind == "restricted":
        # A way into the connection the provider's rules do not let Haskap
        # use (``route_policy``): recorded with the policy's own code, the
        # one the proxy and the broker refuse with, never as a capability.
        from harness.providers import route_policy

        out["availability"] = Check(
            "availability", False, True, why,
            Cause(UNAVAILABLE, classify.REFUSED, route_policy.CODE, why, None, True,
                  route_state=kind))
    elif r["check"] == "capability":
        out["capability"] = Check("capability", False, True, why)
    elif r["check"] == "permitted":
        out["permitted"] = Check("permitted", False, True, why, state="not_permitted")
    elif kind == "limited":
        # The reset time is the provider's (``accounts.limit_state``); None
        # says it gave none, never a time of Haskap's own. An API key's kept
        # refusal (``api_limits``) is the failure it was: a balance used up, a
        # rate limit, an outage, or a model the account is not given (which
        # is the connection being unavailable for that model, not a limit).
        lim = r.get("limit") or {}
        api_kind = str(lim.get("kind") or "") if lim.get("problem") else ""
        out["availability"] = Check(
            "availability", False, True, why,
            Cause(UNAVAILABLE if api_kind == classify.UNSUPPORTED else LIMIT,
                  api_kind or classify.EXHAUSTED,
                  (str(lim.get("code") or "") if api_kind else "") or "route_limited",
                  why, lim.get("reset_at"), True))
    elif r["check"] in out and r["check"] != "availability":
        out[r["check"]] = Check(r["check"], False, True, why)
    else:
        out["availability"] = Check("availability", False, True, why, state=kind)
    if not r["ok"]:
        pass
    elif (b := blocked(billing, e.route, e.model, now)) is not None:
        out["availability"] = Check("availability", False, True, _blocked_reason(b), b.cause)
    elif not reviewer:
        # A writer's entry (a builder's, the Documentation role's, their helpers')
        # is held to the reviewers it leaves: one whose families would leave a
        # reviewer slot of this run (the Evaluator's included) with nobody
        # independent to review the candidate is not paid for.
        gap = independence_gap(chain, e, billing=billing, routes=routes, worked=worked, now=now)
        if gap is not None:
            rev, written = gap
            out["independence"] = Check(
                "independence", False, True,
                f"{entry_family(e.route, e.model)} would leave {rev.name} with no model outside "
                f"the families that wrote the candidate ({', '.join(sorted(written))}), so it "
                "could not be reviewed.")
    out["independence"].applies = reviewer or not out["independence"].ok
    out["spending"].applies = kind_of(e.route) == "api"
    return out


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
def start_index(chain: AgentChain, wanted_model: str, billing=None, routes: dict | None = None,
                *, resume: int | None = None) -> int:
    if resume is not None:
        return resume
    for i, e in enumerate(chain.entries):
        if e.model == wanted_model:
            return i
    return 0


# Returns (chain, entry) for a new call of role on wanted_model, before it starts: the agent's
# chain (agent_for, else the chain of that role naming the model) and the entry the chain loop
# would start on now (from start_index, the first entry that passes every check of evaluate,
# with the connections read now). (None, None) when the run has no such chain; (chain, None)
# when no entry passes now. Used to size a batch by the entries that will be dispatched.
def dispatch_entry(billing, role: str, wanted_model: str, *, builder_id: str | None = None,
                   builders=(), routes: dict | None = None):
    chains = getattr(billing, "chains", None) or {}
    agent = agent_for(chains, role, builder_id=builder_id, builders=builders)
    c = chains.get(agent) if agent else None
    if c is None:
        holding = sorted(a for a, x in chains.items()
                         if x.role == role and any(e.model == wanted_model for e in x.entries))
        c = chains[holding[0]] if holding else None
    if c is None:
        return None, None
    rts = routes if routes is not None else routes_now()
    for i in range(start_index(c, wanted_model), len(c.entries)):
        if not failed(evaluate(c, i, billing=billing, routes=rts, role=role)):
            return c, c.entries[i]
    return c, None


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


# Returns the per-entry account of a chain that ran out: limit (some entry was left for a
# limit), connection (some entry needs the person), the earliest reset time any limit gave,
# and the ledger's allowance view when given.
def exhausted_view(chain: AgentChain, tried: list[Tried], *, allowance: dict | None = None) -> dict:
    resets = [t.cause.reset_at for t in tried if t.cause is not None
              and t.cause.klass == LIMIT and t.cause.reset_at]
    limit = any(t.cause is not None and t.cause.klass == LIMIT for t in tried)
    connection = any(needs_connection(t.entry.route, t.cause) for t in tried)
    out = {"agent": chain.agent_id, "profile": chain.profile, "role": chain.role,
           "entries": [t.view() for t in tried], "limit": limit, "connection": connection,
           "reset_at": min(resets) if resets else None}
    if allowance:
        out["allowance"] = allowance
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


# Returns an entry as a person reads it: the model's name on its connection's name.
def _name_of(route: str, model: str) -> str:
    try:
        from harness.workflow import resolve

        shown = resolve.model_name(model)
    except Exception:  # noqa: BLE001 - a label, not a dependency
        shown = model
    return f"{shown} on {_connection_name(route)}"


# Raised when every entry of an agent's chain was tried or ruled out and no reason is a
# limit or a connection the person can put right (those pause instead: ChainPaused).
class ChainExhaustedError(RuntimeError):
    # Builds the message listing each entry and why it could not run; keeps the view.
    def __init__(self, view: dict, name: str = ""):
        self.view = view
        who = name or view["agent"]
        steps = "; ".join(
            f"{e['index'] + 1}. {_name_of(e['route'], e['model'])}: "
            f"{(e.get('cause') or {}).get('label') or e['reason'] or e['outcome']}"
            for e in view["entries"])
        super().__init__(f"No model in {who}'s chain could run it: {steps}")

    # Returns "auth" when every entry that ran was refused its credential, else "failed".
    @property
    def kind(self) -> str:
        ran = [e for e in self.view["entries"] if e["outcome"] == "failed"]
        return "auth" if ran and all((e.get("cause") or {}).get("kind") == classify.AUTH
                                     for e in ran) else "failed"


_PAUSED = None


# Returns the ChainPaused class, created on first use because plan_role is the broker's
# module and is not loaded with this one.
def paused_class():
    global _PAUSED
    if _PAUSED is None:
        from harness.subscription import plan_role

        # The plan-limit pause (plan_role.PlanPaused) of an agent whose chain ran out. reason is
        # "limit" or "credentials"; agent is the agent id.
        class ChainPaused(plan_role.PlanPaused):
            reason = "limit"

            # Builds the pause; detail, when given, replaces the message with person-readable words.
            def __init__(self, failure, *, detail: str = "", **kw):
                super().__init__(failure, **kw)
                if detail:
                    # In the words a person reads (the agent and each connection by name),
                    # not the ids the records carry: this is the stop's recorded detail.
                    self.detail = detail
                    self.args = (detail,)

            # Returns the base checkpoint data plus the pause reason and agent.
            def checkpoint_extra(self) -> dict:
                extra = super().checkpoint_extra()
                extra["reason"] = self.reason
                if self.agent:
                    extra["agent"] = self.agent
                return extra

            agent = ""

        _PAUSED = ChainPaused
    return _PAUSED


# Builds the exception that ends a call whose chain ran out.
# Returns: ChainPaused (work saved, resumable) when a limit is among the reasons, carrying
#   the soonest-resetting limit, or when an entry's connection needs the person, as an AUTH
#   failure; else ChainExhaustedError. The caller raises it.
def exhausted(chain: AgentChain, tried: list[Tried], *, role: str, stage: str | None,
              thread_id: str = "", allowance: dict | None = None):
    view = exhausted_view(chain, tried, allowance=allowance)
    if not view["limit"] and not view["connection"]:
        return ChainExhaustedError(view, chain.name)
    Paused = paused_class()
    limited = [t for t in tried if t.cause is not None and t.cause.klass == LIMIT]
    if limited:
        soonest = min(limited, key=lambda t: t.cause.reset_at or float("inf"))
        c = soonest.cause
        failure = classify.Failure(c.kind, c.detail or c.label, None, c.code, view["reset_at"])
        reason, note = "limit", f"no backup is left in {chain.name}'s chain"
        at = soonest
    else:
        at = next(t for t in tried if needs_connection(t.entry.route, t.cause))
        c = at.cause
        # What the connection needs is the person's, whichever way it was found
        # out: the provider refusing the key, or the route found unusable before
        # any request. Always an authentication failure, never a reset time.
        failure = classify.Failure(classify.AUTH, c.detail or c.label, None, c.code, None)
        reason, note = "credentials", f"no connection in {chain.name}'s chain can be used"
    slug = at.entry.model.split("/", 1)[-1]
    steps = "; ".join(f"{_connection_name(t.entry.route)}: {_left_words(t)}"
                      for t in tried if t.cause is not None)
    stop = Paused(failure, provider=at.entry.route, model=slug, role=role, thread_id=thread_id,
                  stage=stage, note=note,
                  detail=f"{chain.name} {'cannot continue' if reason == 'credentials' else 'paused'}"
                         f" ({steps}); {note}")
    stop.chain, stop.reason, stop.agent = view, reason, chain.agent_id
    return stop


# Returns why an entry of a chain that ran out was left, in a few words: its connection problem
# (continuation.PROBLEM_WORDS), else the spending refusal, else its cause's own label.
def _left_words(t: Tried) -> str:
    from harness.subscription.continuation import PROBLEM_WORDS

    problem = problem_of(t.entry.route, t.cause)
    if problem in PROBLEM_WORDS:
        return PROBLEM_WORDS[problem]
    if t.cause is not None and t.cause.code == "spending":
        return "not admitted by the API spending limit"
    label = (t.cause.label if t.cause is not None else "").strip().rstrip(".")
    return (label[:1].lower() + label[1:]) if label else "not usable"


# Returns why the ledger refused to start a call (a BudgetExceeded at admission), in a person's
# words, by the limit that refused it: the share of the call that asked for a helper (scope
# "delegation"), a stage's share of the API spending limit, a model with no known price, else
# the run's approved allowance.
def admission_words(stop, stage: str | None = None) -> str:
    scope = str(getattr(stop, "scope", "") or "")
    if scope == "delegation":
        unknown = float(getattr(stop, "unknown_usd", 0.0) or 0.0)
        return ("The agent that asked for this helper has too little of its share of the API "
                "spending limit left to give it"
                + (f": ${unknown:.2f} of its share is counted for requests the provider answered "
                   "with an error and no usage report, at their worst case" if unknown else "")
                + ".")
    unknown = float(getattr(stop, "unknown_usd", 0.0) or 0.0)
    # Requests with no usage report are counted at their worst case; said apart, so a
    # reservation never reads as money charged.
    held = (f" Up to ${unknown:.2f} of what is counted against it is held for requests whose "
            "usage was not reported, at their worst case: it is not confirmed spending."
            if unknown >= 0.005 else "")
    if scope.startswith("stage"):
        return (f"The {stage or 'stage'} stage's share of the API spending limit is used up."
                if stage else "This stage's share of the API spending limit is used up.") + held
    if scope == "price":
        return "No price is known for this model in the run's price table."
    return "Your approved allowance for this run is used up." + held


# Returns what the run's ledger says of the approved allowance for the record of a chain
# that ran out: approved, spent (with the part of it counted at a worst case for unreported
# usage, unreported_usd), working and left amounts, and for each API entry what must
# be free for one call of this role in stage to be admitted (none for a delegated helper). {}
# without a ledger or when the ledger cannot be read.
def allowance_view(ledger, chain: AgentChain, role: str, *, stage: str | None,
                   share: int = 1) -> dict:
    if ledger is None:
        return {}
    out: dict = {}
    try:
        out["left_usd"] = round(max(float(ledger.left()), 0.0), 6)
        out["spent_usd"] = round(float(ledger.usd), 6)
        out["unreported_usd"] = round(float(getattr(ledger, "unreported_usd", 0.0) or 0.0), 6)
        out["working_usd"] = round(float(ledger.run_usd_ceiling), 6)
        out["approved_usd"] = round(float(ledger.envelope_usd or ledger.run_usd_ceiling), 6)
    except Exception:  # noqa: BLE001 - a record, never a reason the call fails
        return {}
    needed: dict[str, float] = {}
    # A delegated helper's share is carved from the call that asked for it
    # (Ledger.admit_child), never admitted on its own: no figure of its own.
    for e in chain.entries if role != "helper" else ():
        if kind_of(e.route) == "api":
            n = ledger.admission_need(stage=stage, role=role, model=e.model, share=share)
            if n is not None:
                needed[f"{e.route}|{e.model}"] = round(n, 6)
    if needed:
        out["needed_usd"] = needed
    return out


# ------------------------------------------------------------------ validating a team

# Checks a team's routing before Start from its agents' chains alone, against local records
# (rts, default routes_now), sending nothing.
# Returns: {policy, roles (one row per entry with backend and status), requires_api,
#   problems (an agent with no entry that can run now), ok, reason}. A primary that cannot
#   run is not a problem while a backup can.
def validate(definition: dict, *, rts: dict | None = None) -> dict:
    from harness.providers import availability
    from harness.subscription import policy

    params = (definition or {}).get("parameters") or {}
    chains = chains_of(params)
    rts = rts if rts is not None else routes_now()
    rows: list[dict] = []
    problems: list[dict] = []
    for aid in sorted(chains):
        c = chains[aid]
        usable = False
        why: list[str] = []
        for i, e in enumerate(c.entries):
            a = availability.of({"route": e.route, "model": e.model}, c.needs, profile=c.profile,
                                rts=rts)
            usable = usable or a["available"]
            if not a["available"]:
                why.append(f"{e.model}: {a['reason']}")
            rows.append({"slot": aid, "name": c.name, "role": c.role, "model": e.model,
                         "route": e.route, "entry": i,
                         "backend": "plan" if kind_of(e.route) == "subscription" else "api",
                         "status": "available" if a["available"] else "unavailable",
                         "status_label": a["state"], "why": a["reason"]})
        if not usable:
            problems.append({"field": f"parameters.agents.{aid}", "message":
                             f"{c.name} has no model that can run now ({'; '.join(why)})"})
    reason = problems[0]["message"] if problems else ""
    return {"policy": policy.CHAINS, "roles": rows,
            "requires_api": has_api(chains), "problems": problems, "ok": not problems,
            "reason": reason}


# ------------------------------------------------------------------ the Start screen

# Returns what the run will use, from the frozen chains only (the same data execution
# reads): api_assigned (agents whose primary is a paid API route),
# subscription_with_backup (other agents with supported backups), possible_api_routes
# (every paid entry behind a primary, plus paid web search rows from
# research.run.paid_search_rows), requires_allowance and allowance_usd, on_exhaustion
# ("pause" or "save_and_resume") and web_search_note.
def routing_summary(definition: dict | None, rts=None) -> dict:
    params = (definition or {}).get("parameters") or {}
    chains = chains_of(params)
    names: dict[str, int] = {}
    for c in chains.values():
        names[c.name] = names.get(c.name, 0) + 1

    # Returns an agent's display name, with its id when two agents share the name.
    def name(c: AgentChain) -> str:
        return c.name if names[c.name] == 1 else f"{c.name} ({c.agent_id})"

    api_assigned, with_backup, possible = [], [], []
    for aid in sorted(chains):
        c = chains[aid]
        primary = c.entries[0]
        if _paid(primary.route):
            api_assigned.append({"agent": aid, "name": name(c), "route": primary.route,
                                 "model": primary.model})
        elif backups := [e for e in c.entries[1:] if _supported(e.route)]:
            with_backup.append({
                "agent": aid, "name": name(c), "route": primary.route, "model": primary.model,
                "backups": [{"route": e.route, "model": e.model,
                             "kind": "api" if kind_of(e.route) == "api" else "subscription"}
                            for e in backups]})
        for e in c.entries[1:]:
            if _paid(e.route):
                row = {"agent": aid, "route": e.route, "model": e.model}
                if row not in possible:
                    possible.append(row)
    from harness.research import run as research_run

    search = research_run.paid_search_rows(params, rts)
    requires = has_api(chains) or bool(search)
    allowance = approved_allowance(params, chains)
    return {
        "api_assigned": api_assigned,
        "subscription_with_backup": with_backup,
        "possible_api_routes": possible + search,
        "requires_allowance": requires,
        "allowance_usd": (allowance or None) if requires else None,
        "on_exhaustion": ("save_and_resume"
                          if params.get("on_chain_exhausted") == "save_and_resume" else "pause"),
        # Web search that could be used but is not one of this run's paid routes
        # (off by default on subscriptions only): what to tell the person.
        "web_search_note": research_run.search_off_note(params, rts),
    }
