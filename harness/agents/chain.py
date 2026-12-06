# harness/agents/chain.py
# Purpose: A loop run's ordered backup chains: what each agent of its team runs on, and when it
#   moves to a backup.
# Used by: harness.agents.sdk_stages (the chain loop), harness.agents.roles,
#   harness.cli, harness.github.drafts, harness.pipeline,
#   harness.loop.calls,
#   harness.delegation (package, agents, runner), harness.research (run, search_switch),
#   harness.providers.search (routes, search_policy: a loop team's chains),
#   harness.runtime.risk_model (the saved risk-checker profile's caller, leaves_model),
#   harness.specialists.documentation, harness.subscription (broker, continuation, plan_role,
#   policy, request_bounds, request_enforcement: a loop run's frozen chains),
#   harness.record.resume_needs, harness.workflow.agents and
#   harness.ui (reader, run_graph, search_view, server, troubleshooting).
#
# The connection side (which connections are usable, why an entry was left, what a run found
# unusable, a turned-off connection's failure) moved to harness.providers.chain. Every name of
# it is still read here (module __getattr__ forwards it, so a test that replaces one there
# replaces it for this module's callers too); this module keeps what is a loop run's alone: its
# team's per-agent chains, their profiles, builder slots, helpers, contributors and reviewers.
#
# A run's definition freezes, per agent, an ordered chain of entries
# (parameters.agents: {"<agent id>": {"profile", "parent", "chain": [{route,
# model}, ...]}}). chain[0] is the primary and the rest are the person's saved
# backups, in order, at most POSITIONS. Each entry is a model and the connection
# that pays for it (harness.providers.chain.Entry).
# This module holds no connection and makes no request; the chain loop is
# harness.agents.sdk_stages (run_traced_role, _chained_call), and this module
# answers its questions:
# - Which agent is this call? CURRENT_AGENT (set by the call sites), else the
#   agent its role and builder slot stand for (agent_for).
# - Is this failure a reason to move on? harness.providers.chain.cause_of.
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
# record says per entry why it could not take the work.

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

from harness.providers import chain as _p
from harness.runtime.agent_profiles import (  # noqa: F401 - re-exported for its callers
    POSITIONS,
    REVIEWER_PROFILES,
    interactive,
    reviewer_profile,
)
from harness.subscription import classify

# The names that moved to harness.providers.chain, read there whenever they are read here.
_MOVED = frozenset({
    "ACTIVE", "Active", "BALANCE_CODES", "Block", "CHAIN_ROUTES_ENV", "CHECKS",
    "CONNECTION_PROBLEMS", "CONTENT_REFUSALS", "COOLDOWN_SECONDS", "Cause", "Check",
    "DISCONNECTED", "Entry", "LAST_USED_EVERY", "LIMIT", "LIVE_SECONDS", "PLAN_EXPIRED_CODES",
    "ROUTE_REFUSALS", "SIGN_IN_ROUTES", "STOPPED", "TURNED_OFF", "Tried", "UNAVAILABLE",
    "_LAST_TOLD", "_block_key", "_blocked_reason", "_connection_name", "_fresh_switches",
    "_from_snapshot", "_live", "_paid", "_sandboxed", "_supported", "active",
    "approved_allowance", "block", "blocked", "cause_of", "entry_family", "failed", "has_api",
    "kind_of", "needs_connection", "note_refusal", "pairs", "problem_of", "reason_of",
    "remember_api_outcome", "remember_run_refusals", "routes_now", "skip_cause", "snapshot",
    "start_index", "stopped_failure", "switched_off", "turned_off_failure", "with_refusals",
})


# Returns: The harness.providers.chain name ``name`` (one of _MOVED), as it is there now.
# Errors: AttributeError for any other name.
def __getattr__(name: str):
    if name in _MOVED:
        return getattr(_p, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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


# One agent's frozen chain: its id, profile, engine role, entries (primary first), parent
# and whether the person edited it.
@dataclass(frozen=True)
class AgentChain:
    agent_id: str
    profile: str
    role: str                        # the engine role (harness.models.Role value)
    entries: tuple[_p.Entry, ...]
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


# Returns the agent profile the call of role being made now runs as: agent's chain's, else
# the active entry's, else the chain of the agent the role stands for in the run's policy
# (agent_for); "" when the run has no chains or none is found.
def calling_profile(role, agent: str | None = None) -> str:
    from harness.subscription.policy import current

    act = _p.active()
    if agent is None and act is not None and act.profile:
        return act.profile
    chains = current().chains
    if not chains:
        return ""
    r = str(getattr(role, "value", role) or "")
    who = agent or (act.agent_id if act is not None else None) or agent_for(chains, r)
    c = chains.get(who or "")
    return c.profile if c is not None else ""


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
            entries.append(_p.Entry(str(c.get("route") or "").strip() or providers.split(model)[0],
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
    return AgentChain(agent_id or role, "", role, (_p.Entry(route, model),))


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
    b = _p.blocked(billing, e.route, e.model, now)
    return b is None or b.cause.klass != _p.UNAVAILABLE


# For a call on entry of a chain under a builder or a contributor (the agent itself or a
# helper below one): returns (the families that then wrote the candidate, each reviewer
# slot's first entry outside those families that could review in this run, index None when
# none is left). The families are the entry's own, those of entries this call already
# worked on (worked), and the primary of every other agent in the same tree; for a
# contributor (the Documentation role) also those already in the candidate it writes into
# (CONTRIBUTING_TO; when not set, the primary of every builder's tree). None when the call
# writes nothing a reviewer reads. Recomputed whenever a writer moves along its chain.
def reviewer_choices(chain: AgentChain, entry: _p.Entry, *, billing, routes: dict,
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
            _p.entry_family(c.entries[0].route, c.entries[0].model) for c in chains.values()
            if c.entries and _root_of(chains, c).role == "builder"}
    else:
        return None
    written = {_p.entry_family(entry.route, entry.model), *worked, *base}
    for other in chains.values():
        if other.agent_id != chain.agent_id and _root_of(chains, other).agent_id == root.agent_id:
            first = other.entries[0]
            written.add(_p.entry_family(first.route, first.model))
    written.discard("")
    rows = []
    for rev in reviewer_slots(chains):
        k = next((i for i, e in enumerate(rev.entries)
                  if _p.entry_family(e.route, e.model) not in written
                  and _review_usable(rev, i, billing=billing, routes=routes, now=now)), None)
        rows.append({"agent": rev.agent_id, "name": rev.name, "index": k,
                     **(rev.entries[k].view() if k is not None else {})})
    return frozenset(written), rows


# Returns the first reviewer slot that a call on entry would leave with no usable entry
# outside the candidate's families, as (reviewer chain, those families); None when every
# reviewer slot keeps one, or the call writes nothing a reviewer reads.
def independence_gap(chain: AgentChain, entry: _p.Entry, *, billing, routes: dict,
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
             worked: frozenset[str] = frozenset()) -> dict[str, _p.Check]:
    from harness.providers import availability

    e = chain.entries[idx]
    out = {n: _p.Check(n) for n in _p.CHECKS}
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

        out["availability"] = _p.Check(
            "availability", False, True, why,
            _p.Cause(_p.UNAVAILABLE, classify.REFUSED, route_policy.CODE, why, None, True,
                  route_state=kind))
    elif r["check"] == "capability":
        out["capability"] = _p.Check("capability", False, True, why)
    elif r["check"] == "permitted":
        out["permitted"] = _p.Check("permitted", False, True, why, state="not_permitted")
    elif kind == "limited":
        # The reset time is the provider's (``accounts.limit_state``); None
        # says it gave none, never a time of Haskap's own. An API key's kept
        # refusal (``api_limits``) is the failure it was: a balance used up, a
        # rate limit, an outage, or a model the account is not given (which
        # is the connection being unavailable for that model, not a limit).
        lim = r.get("limit") or {}
        api_kind = str(lim.get("kind") or "") if lim.get("problem") else ""
        out["availability"] = _p.Check(
            "availability", False, True, why,
            _p.Cause(_p.UNAVAILABLE if api_kind == classify.UNSUPPORTED else _p.LIMIT,
                  api_kind or classify.EXHAUSTED,
                  (str(lim.get("code") or "") if api_kind else "") or "route_limited",
                  why, lim.get("reset_at"), True))
    elif r["check"] in out and r["check"] != "availability":
        out[r["check"]] = _p.Check(r["check"], False, True, why)
    else:
        out["availability"] = _p.Check("availability", False, True, why, state=kind)
    if not r["ok"]:
        pass
    elif (b := _p.blocked(billing, e.route, e.model, now)) is not None:
        out["availability"] = _p.Check("availability", False, True, _p._blocked_reason(b), b.cause)
    elif not reviewer:
        # A writer's entry (a builder's, the Documentation role's, their helpers')
        # is held to the reviewers it leaves: one whose families would leave a
        # reviewer slot of this run (the Evaluator's included) with nobody
        # independent to review the candidate is not paid for.
        gap = independence_gap(chain, e, billing=billing, routes=routes, worked=worked, now=now)
        if gap is not None:
            rev, written = gap
            out["independence"] = _p.Check(
                "independence", False, True,
                f"{_p.entry_family(e.route, e.model)} would leave {rev.name} with no model outside "
                f"the families that wrote the candidate ({', '.join(sorted(written))}), so it "
                "could not be reviewed.")
    out["independence"].applies = reviewer or not out["independence"].ok
    out["spending"].applies = _p.kind_of(e.route) == "api"
    return out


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
    rts = routes if routes is not None else _p.routes_now()
    for i in range(_p.start_index(c, wanted_model), len(c.entries)):
        if not _p.failed(evaluate(c, i, billing=billing, routes=rts, role=role)):
            return c, c.entries[i]
    return c, None


# Returns the per-entry account of a chain that ran out: limit (some entry was left for a
# limit), connection (some entry needs the person), the earliest reset time any limit gave,
# and the ledger's allowance view when given.
def exhausted_view(chain: AgentChain, tried: list[_p.Tried], *, allowance: dict | None = None) -> dict:
    resets = [t.cause.reset_at for t in tried if t.cause is not None
              and t.cause.klass == _p.LIMIT and t.cause.reset_at]
    limit = any(t.cause is not None and t.cause.klass == _p.LIMIT for t in tried)
    connection = any(_p.needs_connection(t.entry.route, t.cause) for t in tried)
    out = {"agent": chain.agent_id, "profile": chain.profile, "role": chain.role,
           "entries": [t.view() for t in tried], "limit": limit, "connection": connection,
           "reset_at": min(resets) if resets else None}
    if allowance:
        out["allowance"] = allowance
    return out


# Returns an entry as a person reads it: the model's name on its connection's name.
def _name_of(route: str, model: str) -> str:
    try:
        from harness.workflow import resolve

        shown = resolve.model_name(model)
    except Exception:  # noqa: BLE001 - a label, not a dependency
        shown = model
    return f"{shown} on {_p._connection_name(route)}"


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
def exhausted(chain: AgentChain, tried: list[_p.Tried], *, role: str, stage: str | None,
              thread_id: str = "", allowance: dict | None = None):
    view = exhausted_view(chain, tried, allowance=allowance)
    if not view["limit"] and not view["connection"]:
        return ChainExhaustedError(view, chain.name)
    Paused = paused_class()
    limited = [t for t in tried if t.cause is not None and t.cause.klass == _p.LIMIT]
    if limited:
        soonest = min(limited, key=lambda t: t.cause.reset_at or float("inf"))
        c = soonest.cause
        failure = classify.Failure(c.kind, c.detail or c.label, None, c.code, view["reset_at"])
        reason, note = "limit", f"no backup is left in {chain.name}'s chain"
        at = soonest
    else:
        at = next(t for t in tried if _p.needs_connection(t.entry.route, t.cause))
        c = at.cause
        # What the connection needs is the person's, whichever way it was found
        # out: the provider refusing the key, or the route found unusable before
        # any request. Always an authentication failure, never a reset time.
        failure = classify.Failure(classify.AUTH, c.detail or c.label, None, c.code, None)
        reason, note = "credentials", f"no connection in {chain.name}'s chain can be used"
    slug = at.entry.model.split("/", 1)[-1]
    steps = "; ".join(f"{_p._connection_name(t.entry.route)}: {_left_words(t)}"
                      for t in tried if t.cause is not None)
    stop = Paused(failure, provider=at.entry.route, model=slug, role=role, thread_id=thread_id,
                  stage=stage, note=note,
                  detail=f"{chain.name} {'cannot continue' if reason == 'credentials' else 'paused'}"
                         f" ({steps}); {note}")
    stop.chain, stop.reason, stop.agent = view, reason, chain.agent_id
    return stop


# Returns why an entry of a chain that ran out was left, in a few words: its connection problem
# (continuation.PROBLEM_WORDS), else the spending refusal, else its cause's own label.
def _left_words(t: _p.Tried) -> str:
    from harness.subscription.continuation import PROBLEM_WORDS

    problem = _p.problem_of(t.entry.route, t.cause)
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
        if _p.kind_of(e.route) == "api":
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
    rts = rts if rts is not None else _p.routes_now()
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
                         "backend": "plan" if _p.kind_of(e.route) == "subscription" else "api",
                         "status": "available" if a["available"] else "unavailable",
                         "status_label": a["state"], "why": a["reason"]})
        if not usable:
            problems.append({"field": f"parameters.agents.{aid}", "message":
                             f"{c.name} has no model that can run now ({'; '.join(why)})"})
    reason = problems[0]["message"] if problems else ""
    return {"policy": policy.CHAINS, "roles": rows,
            "requires_api": _p.has_api(chains), "problems": problems, "ok": not problems,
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
        if _p._paid(primary.route):
            api_assigned.append({"agent": aid, "name": name(c), "route": primary.route,
                                 "model": primary.model})
        elif backups := [e for e in c.entries[1:] if _p._supported(e.route)]:
            with_backup.append({
                "agent": aid, "name": name(c), "route": primary.route, "model": primary.model,
                "backups": [{"route": e.route, "model": e.model,
                             "kind": "api" if _p.kind_of(e.route) == "api" else "subscription"}
                            for e in backups]})
        for e in c.entries[1:]:
            if _p._paid(e.route):
                row = {"agent": aid, "route": e.route, "model": e.model}
                if row not in possible:
                    possible.append(row)
    from harness.research import run as research_run

    search = research_run.paid_search_rows(params, rts)
    requires = _p.has_api(chains) or bool(search)
    allowance = _p.approved_allowance(params, chains)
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


# What leaves a model for the next in a chain (a loop run's drafting call, harness.github.drafts,
# and the saved risk checker, harness.runtime.risk_model): it became unavailable (the connection
# refused the key, the sign-in ended, the model is not served) or it hit a limit (a balance used
# up, a plan's usage limit, a rate limit or an outage that stayed through the bounded retries).
# Read from the provider error's status and type, or, for a call on a plan, from the failure its
# runtime classified (``harness.subscription.classify``): never from its words. Anything else (a
# task that went wrong, a spending stop, a malformed answer, a cancelled call) is not a reason
# to change model.
_LIMIT_TYPES = frozenset({"RateLimitError", "ServiceUnavailableError", "InternalServerError",
                          "APIConnectionError", "APITimeoutError", "Timeout"})
_NOT_A_REASON = frozenset({"BudgetExceeded", "CancelledError", "ValidationError"})


# Returns the provider's own message of a failure on one line, scrubbed of credentials and
# cut to 300 characters.
def _provider_words(exc: BaseException) -> str:
    from harness.runtime.credentials import scrub

    text = f"{type(exc).__name__}: {exc}".strip()
    return scrub(" ".join(text.split()))[:300]


# Builds a Cause for a failure read from an API error.
def _cause(klass: str, kind: str, label: str, detail: str = "", reset_at: float | None = None):
    return _p.Cause(klass, kind, "", label, reset_at, True, detail)


# Tells whether a failure is the current model being unavailable or at a limit, walking the
# exception's cause and context chain.
# Returns: {"kind": "unavailable" | "limit", "label", "cause", ...} or None. A plan call's
#   classify.Failure is judged by cause_of; an API error by its status or type: 401,
#   403 or authentication/permission errors unavailable (auth); 404 unavailable; 402 a
#   used-up balance; 429 a rate limit; 500, 502, 503, 504, 529 or the connection and timeout
#   types an outage. A budget stop, cancellation or validation error anywhere in the chain
#   gives None.
def leaves_model(exc: BaseException) -> dict | None:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        name, status = type(cur).__name__, getattr(cur, "status_code", None)
        if name in _NOT_A_REASON:
            return None
        failure = getattr(cur, "failure", None)
        if isinstance(failure, classify.Failure):
            # A call on a plan: what its runtime and the provider said, as
            # ``classify`` read it. A failure that is the task's (the role
            # could not finish, a bad request, an interrupted connection) is
            # not a reason to leave the plan.
            c = _p.cause_of(failure)
            if c is None:
                return None
            return {"kind": c.klass, "label": c.label, "auth": failure.kind == classify.AUTH,
                    "detail": _provider_words(cur), "reset_at": c.reset_at, "cause": c,
                    "plan": True}
        if status in (401, 403) or name in {"AuthenticationError", "PermissionDeniedError"}:
            label = "The connection refused the key"
            return {"kind": "unavailable", "label": label, "auth": True,
                    "detail": _provider_words(cur),
                    "cause": _cause(_p.UNAVAILABLE, classify.AUTH, label,
                                    _provider_words(cur))}
        if status == 404 or name == "NotFoundError":
            label = "The connection does not serve this model"
            return {"kind": "unavailable", "label": label,
                    "cause": _cause(_p.UNAVAILABLE, classify.UNSUPPORTED, label)}
        if status == 402:
            label = "The balance is used up"
            return {"kind": "limit", "label": label,
                    "cause": _cause(_p.LIMIT, classify.EXHAUSTED, label)}
        if status == 429 or name == "RateLimitError":
            label = "The provider kept rate-limiting the requests"
            return {"kind": "limit", "label": label,
                    "cause": _cause(_p.LIMIT, classify.LIMITED, label)}
        if status in (500, 502, 503, 504, 529) or name in _LIMIT_TYPES:
            label = "The provider kept failing to answer"
            return {"kind": "limit", "label": label,
                    "cause": _cause(_p.LIMIT, classify.OUTAGE, label)}
        cur = cur.__cause__ or cur.__context__
    return None
