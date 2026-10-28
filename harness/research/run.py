# harness/research/run.py
# Purpose: Research inside a run: which roles get the web tools, where searches run and what they cost.
# Used by: harness.agents.sdk_stages, harness.agents.spec, harness.agents.chain, harness.cli,
#   harness.record.resume_identity and 8 other modules.

# A role call gets web_search and fetch_url when the profiles of its role declare them
# (web_tools_by_role), or, for a role whose executor has web search only when allowed
# (permitted_roles), when the run's kept permissions let its agent search; RunResearch.tools_for
# holds both to those permissions. Fetching costs nothing. Where one call's search runs is decided
# on each call by the run's SearchPolicy against the connections as they are then
# (harness.research.routes): the role's own subscription runtime and its search tool, a bounded
# helper turn on the selected search connection's runtime (helper_search), or the paid Kimi
# Platform search. Paid search is never a fallback: it is used only when it is the selected search
# connection and search_policy.paid_refusal finds nothing against it.
#
# A paid search is admitted before it is sent: permit holds its most against the run's allowance
# (Ledger.hold_extra, atomic with model-request reservations), charge settles the hold under the
# calling role's stage, and release gives back the hold of a search that was not billed. At send
# time harness.runtime.dispatch_gate decides again, on the Authorization policy_for sets on the
# paid backend. Each charge is recorded as a ResearchCharged audit event beside its research.jsonl
# line; the post-run check research-unaccounted compares the two.

from __future__ import annotations

import contextlib
import threading
import uuid
from collections.abc import Collection, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The web tools a role call can be given.
WEB_TOOLS = frozenset({"web_search", "fetch_url"})


# Returns engine role -> the web tools its profiles declare, for a run's team; for a definition
# that names no team (version 1), the catalogue's research profile's.
def web_tools_by_role(definition: Mapping | None) -> dict[str, frozenset[str]]:
    from harness import catalog as cat_mod

    profiles = _team_profiles(definition)
    if profiles is None:
        # Version 1 runs the built-in pipeline: its research is the
        # catalogue's research profile.
        cat = cat_mod.catalog()
        profiles = [cat.profiles[p] for p in ("research",) if p in cat.profiles]
    out: dict[str, frozenset[str]] = {}
    for p in profiles:
        web = frozenset(p.tools) & WEB_TOOLS
        if web:
            out[p.role] = out.get(p.role, frozenset()) | web
    return out


# Returns the catalogue profiles of a definition's team: those of its slots (a variant's by its
# base profile, whose tools it has; ids not in the catalogue skipped), or, for parameters not
# resolved yet (a setup's team), the members of the stack they compile to ([] when they do not
# compile). None for a definition that names no team (version 1).
def _team_profiles(definition: Mapping | None) -> list | None:
    from harness import catalog as cat_mod
    from harness.workflow import stack

    slots = (definition or {}).get("slots")
    if isinstance(slots, list):
        cat = cat_mod.catalog()
        ids = dict.fromkeys(str(s.get("variant_of") or s.get("profile") or "").split("@")[0]
                            for s in slots if isinstance(s, dict))
        return [cat.profiles[i] for i in ids if i in cat.profiles]
    params = (definition or {}).get("parameters")
    if not stack.is_stack(params):
        return None
    from harness.workflow import definition as wd

    try:
        return list(wd._team_profiles(params)[2])
    except (stack.StackError, cat_mod.CatalogError):
        return []


# Returns the engine roles of a run's team whose executor has web search only when the run's
# permissions let the agent search (Executor.web_when_allowed) and whose profiles do not declare
# web tools (web_tools_by_role).
def permitted_roles(definition: Mapping | None) -> frozenset[str]:
    declared = web_tools_by_role(definition)
    return frozenset(p.role for p in _team_profiles(definition) or ()
                     if p.exec.web_when_allowed and p.role not in declared)


# Returns the engine roles of a run's team that can be given web search at all: those whose
# profiles declare web_search, and permitted_roles.
def web_capable_roles(definition: Mapping | None) -> frozenset[str]:
    return frozenset(r for r, web in web_tools_by_role(definition).items()
                     if "web_search" in web) | permitted_roles(definition)


# Returns the paid search backend for keys (search.choose_backend): KimiSearch when a Kimi
# Platform key is given and "kimi" is in permitted, else an UnavailableSearch.
def backend_for_run(keys: Mapping[str, str], permitted: Collection[str], *,
                    base_url: str | None = None):
    from harness.research.search import choose_backend

    return choose_backend(keys, permitted, base_url=base_url)


# ------------------------------------------------------------------ the spending

# What a research tool says when the run's search level (search_mode) is Disable.
SEARCH_OFF = ("web search is off for this run; fetching a known URL works without it")


# Says whether a team's parameters (or a definition's) turn web search off for the run: its run
# level (search_policy.run_mode) is Disable.
def search_off(params: Mapping | None) -> bool:
    from harness.research import search_policy

    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    return isinstance(params, Mapping) and search_policy.run_mode(params) == search_policy.DISABLE


# Returns the paid search backend a run is given: backend_for_run's only when search is not off,
# Kimi Platform is the selected search connection, and search_policy.paid_refusal finds nothing
# against it (paid search on in the run's search record, an agent that may search, an approved
# allowance above zero); otherwise an UnavailableSearch that says why and sends nothing,
# whatever keys the process holds. A key held for a model call is no search selection or budget.
def backend_for_definition(definition: Mapping | None, keys: Mapping[str, str],
                           permitted: Collection[str], *, base_url: str | None = None):
    from harness.research import routes, search_policy
    from harness.research.search import UnavailableSearch

    if search_off(definition):
        return UnavailableSearch(reason=SEARCH_OFF)
    params = (definition or {}).get("parameters") if isinstance(definition, Mapping) else None
    if isinstance(params, Mapping) and routes.selection(params).connection != routes.KIMI_PLATFORM:
        return UnavailableSearch(reason=NOT_SELECTED)
    # Paid search's one rule (``search_policy.paid_refusal``): a key held is
    # never an approval to search with it.
    why = search_policy.paid_refusal(definition)
    if why:
        return UnavailableSearch(f"paid search is not used in this run: {why}")
    return backend_for_run(keys, permitted, base_url=base_url)


NOT_SELECTED = ("paid Kimi Platform search is used only when it is selected as the run's "
                "search connection")


# Returns the connection a paid search would be billed to now, as {"route", "name", "env"}:
# Kimi Platform when its route is connected and permitted and not rejected, expired or
# unsupported; None otherwise. Reads local records only.
# Inputs: rts defaults to accounts.routes().
def search_route(rts=None) -> dict | None:
    from harness import providers
    from harness.providers import accounts
    from harness.research.search import KIMI

    rts = rts if rts is not None else accounts.routes()
    r = rts.get(KIMI)
    if r is not None and r.connected and r.permitted and r.state not in (
            "rejected", "expired", "unsupported"):
        a = providers.adapter(KIMI)
        return {"route": KIMI, "name": a.name, "env": a.env}
    return None


# Returns the team's top-level agents that may search: their role's profiles declare
# web_search, or the role is in permitted_roles (with the Task Planner on a conversation turn
# marked planner_search.MARK), held to search_policy.searching_agents (None there: no limit).
# Fails closed: a team that cannot be read, or a failure in searching_agents, gives no agent.
# Inputs: held False gives the agents whose roles declare web_search, whatever the permissions
#   say (to say search is off for them).
def research_agents(params: Mapping | None, *, held: bool = True) -> list[str]:
    from harness.agents import chain
    from harness.workflow import definition as wd

    chains = chain.chains_of(dict(params or {}))
    if not chains:
        return []
    definition = {"version": wd.CURRENT, "parameters": dict(params or {})}
    try:
        roles = web_tools_by_role(definition)
        permitted = permitted_roles(definition)
    except Exception:  # noqa: BLE001 - a malformed team is said elsewhere
        roles, permitted = {}, frozenset()
    from harness.research import planner_search

    if (params or {}).get(planner_search.MARK):
        # A conversation turn: its Task Planner, when its permission says so.
        permitted = permitted | {planner_search.ROLE}
    allowed: set[str] | None = set()
    with contextlib.suppress(Exception):
        from harness.research import search_policy

        allowed = search_policy.searching_agents(params)
    if not held:
        return sorted(aid for aid, c in chains.items()
                      if c.parent is None and "web_search" in roles.get(c.role, ()))
    return sorted(aid for aid, c in chains.items()
                  if c.parent is None and ("web_search" in roles.get(c.role, ())
                                           or c.role in permitted)
                  and (allowed is None or aid in allowed))


# Returns the paid web search this team could use as rows of the Start screen's paid routes,
# one per agent that may search: {agent, route, kind "web_search", model naming the service}.
# [] when search is off, the paid search is not the selected search connection, no agent may
# search, or no connection holds a key this run may spend on (search_route).
def search_rows(params: Mapping | None, rts=None) -> list[dict]:
    from harness.research import routes

    if search_off(params) or routes.selection(params).connection != routes.KIMI_PLATFORM:
        return []
    agents = research_agents(params)
    found = search_route(rts) if agents else None
    if found is None:
        return []
    return [{"agent": aid, "route": found["route"], "kind": "web_search",
             "model": f"Web search ({found['name']})"} for aid in agents]


# Returns the web search a team's run would include as a paid route: search_rows, which lists it
# only when the paid Kimi Platform search is the selected search connection, never because the
# team has another API route.
def paid_search_rows(params: Mapping | None, rts=None) -> list[dict]:
    return search_rows(params, rts)


# Returns what to tell a person whose team has an agent declaring web search that has no search
# route for this run (routes.agents_without_search): why, distinguishing an explicit web
# permission restriction from a missing search route. "" when no agent declares web search,
# when the paid search is selected and listed
# among the paid routes, or when every such agent can search.
def search_off_note(params: Mapping | None, rts=None) -> str:
    from harness.research import routes, search_policy

    params = dict(params or {})
    if not research_agents(params, held=False):
        return ""
    permissions = search_policy.for_run({"parameters": params})
    if permissions is not None and not permissions.global_on:
        return ("Web search is off in Settings → Web search. This workflow can use the "
                "repository and supplied material, but cannot check external sources.")
    if search_off(params):
        return ("Web search is off for this run. This workflow can use the repository and "
                "supplied material, but cannot check external sources.")
    if routes.selection(params).connection == routes.KIMI_PLATFORM \
            and paid_search_rows(params, rts):
        # The paid search is selected and listed among the run's paid routes:
        # what it still needs (the spending approval) is the Start page's own.
        return ""
    missing = routes.agents_without_search(params, rts=rts)
    if not missing:
        return ""
    why = next(iter(sorted(missing.values())))
    return (f"Web search is not available to every research agent: {why}. "
            "Fetching a known URL still works.")


# Where one role call's web search runs, for one run: its search selection, whether paid search
# is approved, the approved allowance (cap_usd), the search counter (limit and used), the paid
# backend (used only when selected) and the kept permissions. Every call is resolved against
# the connections as they are then, so a connection turned off or disconnected during the run
# is refused at its next search.
@dataclass
class SearchPolicy:

    selection: Any
    paid_approved: bool
    cap_usd: float
    counter: Any
    paid: Any
    params: Mapping | None = None
    # The connections now (``chain.routes_now``); a test gives its own.
    rts: Any = None
    # ``broker.session`` for helper turns; a test gives a stand-in.
    session: Any = None
    # Set when the run stops: every helper search running ends.
    stopped: threading.Event = field(default_factory=threading.Event)
    # Who may search in this run (``search_policy.for_run``: the effective
    # permissions kept with the run); None: no agent gets a web tool.
    permissions: Any = None
    # Strict search limits (``routes.strict_of``): no search on a route or
    # model that keeps the run's limit only after a search is sent.
    strict: bool = False

    # Returns the connections now: the policy's rts (called when it is a factory), else
    # chain.routes_now().
    def _rts(self):
        if self.rts is not None:
            return self.rts() if callable(self.rts) else self.rts
        from harness.agents import chain

        return chain.routes_now()

    # Returns the search route (routes.Resolution) a call on connection, on model, gets now:
    # refused when the run's selection turns search off, the kept permissions could not be read
    # (their refusal) or they say search is off in Settings; else routes.resolve with the run's selection, paid approval, cap, default and
    # strict setting.
    def resolve(self, connection: str, model: str = ""):
        from harness.research import routes

        if self.selection.off:
            return routes.Resolution(None, refusal=SEARCH_OFF)
        if getattr(self.permissions, "refusal", ""):
            # The run's permissions could not be read: no search at all.
            return routes.Resolution(None, refusal=self.permissions.refusal)
        if self.permissions is not None and not self.permissions.global_on:
            from harness.research import search_policy

            return routes.Resolution(None, refusal=search_policy.UNAVAILABLE[
                search_policy.USER_DISABLED])
        return routes.resolve(connection, selected=self.selection.connection or None,
                              paid_approved=self.paid_approved, cap_usd=self.cap_usd,
                              rts=self._rts(), default=self.selection.default or None,
                              model=model, strict=self.strict)

    # Returns the record fields of a search on route: connection, route, engine, mode, via,
    # billing, executes, and the runtime and its version when known (refusals.runtime_of).
    def _meta(self, route, via: str) -> dict:
        from harness.research import refusals

        runtime, version = refusals.runtime_of(route.connection)
        return {"connection": route.connection, "route": route.route, "engine": route.engine,
                "mode": self.search_mode(route.connection) or route.mode, "via": via,
                "billing": route.billing, "executes": route.executes,
                **({"runtime": runtime, "runtime_version": version} if runtime else {})}

    # Returns Codex's search mode for this run (routes.codex_mode) on the ChatGPT connection; ""
    # for every other connection, whose search has one mode.
    def search_mode(self, connection: str) -> str:
        from harness.research import routes

        return routes.codex_mode(bool(self.selection.required)) \
            if connection == routes.CHATGPT else ""

    # Returns the record fields of a search the role's own runtime ran on connection.
    def route_meta(self, connection: str) -> dict:
        from harness.research import routes

        return self._meta(routes.route_for(connection, self._rts()), routes.OWN)

    # Returns how many searches a role call on connection's runtime (on model) may make with that
    # runtime's own search tool: the run's searches left. None when none are left, or when the
    # call does not search with its own tool: resolve refuses it (strict limits included), it is
    # routed elsewhere, or that provider was not granted in this process (routes.granted_here).
    def own_grant(self, connection: str, model: str = "") -> int | None:
        from harness.research import routes

        r = self.resolve(connection, model)
        if not r.ok or r.via != routes.OWN or r.route.executes != routes.RUNTIME \
                or not routes.granted_here(routes.PROVIDER_OF[r.route.connection]):
            return None
        return self.counter.left or None

    # Returns (the backend Haskap's web_search tool uses for a call on connection now, its record
    # fields). A refused route gives an UnavailableSearch with the refusal (failure_kind "quota"
    # when the target connection has a usage limit recorded, "refused" when its provider refused
    # search) and fields naming only the target connection. The paid route gives the run's paid
    # backend. Otherwise a helper turn (RuntimeSearch) on the route's runtime with the run's
    # search counter, the helper time and request limits, ended when cancelled() is true or the
    # run stops; an UnavailableSearch instead when that provider was not granted in this process
    # or strict limits refuse its helper model (routes.helper_strict_refusal).
    def backend_for(self, connection: str, *, cancelled=lambda: False, loop=None):
        from harness.research import routes
        from harness.research.helper_search import RuntimeSearch
        from harness.research.search import UnavailableSearch

        r = self.resolve(connection)
        if not r.ok:
            gone = UnavailableSearch(reason=r.refusal)
            target = self.selection.connection or self.selection.default or connection
            status = routes.route_for(target, self._rts()).status if target else ""
            if status == routes.LIMITED:
                # A usage limit recorded on the connection: a quota refusal.
                gone.failure_kind = "quota"
            elif status == routes.REFUSED:
                # The provider refused search for the sign-in (kept, with its
                # reason: harness.research.refusals).
                gone.failure_kind = "refused"
            return gone, {"connection": target or None}
        meta = self._meta(r.route, r.via)
        if r.via == routes.PAID:
            return self.paid, meta
        meta["via"] = routes.HELPER
        if not routes.granted_here(routes.PROVIDER_OF[r.route.connection]):
            return (UnavailableSearch(reason=f"{r.route.name}: this run was started without "
                                             "search on it"), meta)
        meta["model"] = routes.helper_model(r.route.connection, self.params)
        denied = routes.helper_strict_refusal(r.route.connection, self.params, strict=self.strict)
        if denied:
            # Its helper model's search is best effort: not under strict limits.
            return UnavailableSearch(reason=f"{r.route.name}: {denied}"), meta
        return RuntimeSearch(r.route, model=meta["model"],
                             counter=self.counter, session=self.session,
                             search_mode=self.search_mode(r.route.connection),
                             timeout=routes.HELPER_TIMEOUT_SECONDS,
                             max_requests=routes.HELPER_MAX_REQUESTS,
                             cancelled=lambda: cancelled() or self.stopped.is_set(),
                             status=lambda: routes.route_for(r.route.connection,
                                                             self._rts()), loop=loop,
                             strict=self.strict), meta


# Builds a run's SearchPolicy from its definition.
# Inputs: paid is the paid backend from backend_for_definition; prior is the searches the runs it
#   continues already used (search_usage.before), counted against its limit so a resume or a retry
#   does not start the limit afresh.
# Returns: the policy: paid search approved when the definition has parameters, its
#   permissions could be read and search_policy.paid_refusal finds nothing, cap_usd
#   chain.approved_allowance, a SearchCounter at routes.search_limit, the kept
#   permissions (search_policy.for_run, which works them out now for a definition that
#   keeps none) and routes.strict_of. Fails closed: when the permissions cannot be read
#   (no definition, for_run gives none or raises) they are search_policy.unreadable, which
#   allows no web tool and says why (RunResearch records it).
# Side effects: on a backend that sends (it has _open, as KimiSearch has) sets authorization, the
#   dispatch_gate.Authorization on which harness.runtime.dispatch_gate decides each paid search
#   again as it is sent, with the settings then. Without it, search._open_leased uses an
#   Authorization without paid search, which the gate refuses.
def policy_for(definition: Mapping | None, paid, *, prior: int = 0) -> SearchPolicy:
    from harness.agents import chain
    from harness.research import routes, search_policy
    from harness.research.helper_search import SearchCounter
    from harness.runtime import dispatch_gate

    params = (definition or {}).get("parameters") if isinstance(definition, Mapping) else None
    params = params if isinstance(params, Mapping) else {}
    allowance = chain.approved_allowance(dict(params)) if params else 0.0
    try:
        permissions = search_policy.for_run(definition) if isinstance(definition, Mapping) \
            else None
        if permissions is None:
            permissions = search_policy.unreadable(
                "this run has no definition to read its search permissions from, so no "
                "agent may search or read pages")
    except Exception as exc:  # noqa: BLE001 - unreadable permissions grant nothing
        permissions = search_policy.unreadable(
            f"this run's search permissions could not be read ({type(exc).__name__}), so "
            "no agent may search or read pages")
    paid_approved = bool(params) and not permissions.refusal \
        and not search_policy.paid_refusal(definition)
    if hasattr(paid, "_open"):
        # What the run holds for its paid searches, for their dispatch.
        paid.authorization = dispatch_gate.Authorization(
            paid_search=paid_approved, strict=routes.strict_of(params), approved_usd=allowance)
    return SearchPolicy(selection=routes.selection(params),
                        paid_approved=paid_approved, cap_usd=allowance,
                        counter=SearchCounter(limit=routes.search_limit(params),
                                              used=max(0, int(prior or 0))), paid=paid,
                        params=params, permissions=permissions,
                        strict=routes.strict_of(params))


# Returns a SearchPolicy that allows nothing: no selection, no paid search, a zero cap and limit,
# and permissions search_policy.unreadable(reason), for a run whose policy could not be made.
def closed_policy(reason: str, paid=None) -> SearchPolicy:
    from harness.research import routes, search_policy
    from harness.research.helper_search import SearchCounter

    return SearchPolicy(selection=routes.selection({}), paid_approved=False, cap_usd=0.0,
                        counter=SearchCounter(limit=0, used=0), paid=paid, params={},
                        permissions=search_policy.unreadable(reason), strict=True)


# Makes the research of a run as it starts (the CLI sets RESEARCH to it): the paid backend
# (backend_for_definition), the web tools by role (web_tools_by_role) and the policy
# (policy_for). Never raises and never fails open: a backend that cannot be made is an
# UnavailableSearch, roles that cannot be read are none, and a policy that cannot be made is
# closed_policy, whose refusal RunResearch records in research.jsonl. (An agent's terminal
# network is not decided here: harness.runtime.terminal_net.decide.)
# Inputs: keys and permitted as backend_for_definition takes them; prior as policy_for.
def for_run_start(definition: Mapping | None, *, run_dir: Path, keys: Mapping[str, str],
                  permitted: Collection[str], base_url: str | None = None, audit=None,
                  prior: int = 0) -> RunResearch:
    from harness.research.search import UnavailableSearch

    try:
        paid = backend_for_definition(definition, keys, permitted, base_url=base_url)
    except Exception as exc:  # noqa: BLE001 - no paid search when it cannot be set up
        paid = UnavailableSearch(reason=f"paid search could not be set up ({type(exc).__name__})")
    try:
        roles = web_tools_by_role(definition)
    except Exception:  # noqa: BLE001 - an unreadable team declares no web tool
        roles = {}
    try:
        policy = policy_for(definition, paid, prior=prior)
    except Exception as exc:  # noqa: BLE001 - a policy that cannot be made allows nothing
        policy = closed_policy(f"this run's search policy could not be made "
                               f"({type(exc).__name__}), so no agent may search or read pages",
                               paid)
    return RunResearch(run_dir=Path(run_dir), roles=roles, backend=paid, audit=audit,
                       policy=policy)


# A run's research, set in RESEARCH by the CLI for a run and by harness.agents.spec for a
# conversation turn (built by planner_search.research_for): the web tools each role's profiles declare, the paid backend, the audit log charges are
# recorded in, and the SearchPolicy that decides where each call's search runs.
@dataclass
class RunResearch:
    run_dir: Path
    roles: dict[str, frozenset[str]]
    backend: Any
    audit: Any = None
    installed: list[str] = field(default_factory=list)
    # Where each call's search runs (``SearchPolicy``); None: ``backend``
    # for every call (a run set up without one).
    policy: SearchPolicy | None = None
    _permitted_roles: frozenset[str] | None = field(default=None, repr=False)

    # Ends every helper search running for the run (sets the policy's stopped event).
    def stop(self) -> None:
        if self.policy is not None:
            self.policy.stopped.set()

    # Returns the web tools a role call gets. A Dependency check judging an added or upgraded
    # dependency (dependency_search.NEEDED, when search_policy.dependency_auto allows it) gets
    # web_search, with fetch_url when the permissions allow fetching; one whose Auto permission
    # is held to such calls (search_policy.dependency_held) gets nothing on any other call. A
    # role whose profiles declare no web tool gets web_search (and fetch_url when allowed) only
    # when it is in permitted_roles and the kept permissions let its agent search. A role that
    # declares web tools gets them held to the kept permissions (Persisted.web_for). A policy
    # without permissions gives nothing; only research without a policy (a test's setup) gives
    # the declared tools unheld.
    def tools_for(self, role: str, agent: str | None = None) -> frozenset[str]:
        web = self.roles.get(role, frozenset())
        permissions = getattr(self.policy, "permissions", None)
        from harness.research import dependency_search, search_policy

        if self.policy is not None and permissions is None:
            return frozenset()
        params = getattr(self.policy, "params", None)
        needed = dependency_search.NEEDED.get()
        if needed and search_policy.dependency_auto(permissions, params, agent, role):
            # Auto for a Dependency check judging an added or upgraded
            # dependency: it searches (its kept record is as for any run).
            return web | {"web_search"} | (frozenset({"fetch_url"})
                                           if permissions.allows("fetch_url", agent, role)
                                           else frozenset())
        if not needed and search_policy.dependency_held(permissions, params, agent, role):
            # Auto lets a Dependency check search only for a dependency added
            # or upgraded: this call judges none.
            return frozenset()
        if not web:
            if permissions is None or role not in self._permitted() \
                    or not permissions.allows("web_search", agent, role):
                return frozenset()
            return frozenset({"web_search"}) | (
                frozenset({"fetch_url"}) if permissions.allows("fetch_url", agent, role)
                else frozenset())
        return permissions.web_for(web, agent, role) if permissions is not None else web

    # Records why no agent of the run may use a web tool when its permissions could not be
    # read (search_policy.unreadable): one "limitation" row in research.jsonl, agent "haskap",
    # code permissions_unreadable. Errors are suppressed.
    def __post_init__(self) -> None:
        why = getattr(getattr(self.policy, "permissions", None), "refusal", "")
        if why:
            from harness.research.records import ResearchLog

            with contextlib.suppress(Exception):
                ResearchLog(self.run_dir, agent="haskap")._write(
                    "limitation", {"code": "permissions_unreadable", "message": why[:400]})

    # Returns permitted_roles of the policy's team, worked out once; empty when the team cannot be
    # read.
    def _permitted(self) -> frozenset[str]:
        if self._permitted_roles is None:
            from harness.workflow import definition as wd

            params = getattr(self.policy, "params", None) or {}
            try:
                self._permitted_roles = permitted_roles(
                    {"version": wd.CURRENT, "parameters": dict(params)})
            except Exception:  # noqa: BLE001 - an unreadable team grants nothing more
                self._permitted_roles = frozenset()
        return self._permitted_roles

    # Installs the web tools for one role call (research.tools.install) with its research log and
    # its paid-search accounting (permit, charge, release).
    # Inputs: web is narrowed to WEB_TOOLS; label names the agent in the records; ledger is the
    #   run's budget ledger (None: every billed search is refused); independent marks a reviewer's,
    #   the Evaluator's or their helpers' call, whose records are kept from the builders.
    # Returns: (the handle the tool specs carry, the call's context: call_id, stage, role,
    #   builder_id, web and handle; the caller sets call_id once the call is admitted), or None
    #   when no web tool is left.
    def install(self, *, web: frozenset[str], label: str, stage: str, role: str,
                ledger, builder_id: str | None = None,
                independent: bool = False) -> tuple[str, dict] | None:
        from harness.research.records import ResearchLog
        from harness.research.tools import ResearchSetup, install
        from harness.subscription import search_cap

        web = frozenset(web) & WEB_TOOLS
        if not web:
            return None
        ctx: dict = {"call_id": "", "stage": stage, "role": role, "builder_id": builder_id,
                     "web": web}

        # A billed search holds its most against the run's limit before it is
        # sent (``Ledger.hold_extra``), like a model request's reservation, so
        # searches and requests running at once cannot pass the limit
        # together; its charge replaces the hold, or the hold is given back.
        # The hold's key is kept per thread: this relies on a search's permit, send and charge
        # or release running in one thread, one search at a time.
        held = threading.local()

        # Admits a search that can cost up to usd before it is sent.
        # Returns: None when admitted (a free one always is); otherwise why it is refused. With a
        #   ledger that keeps holds, usd is held (Ledger.hold_extra): other calls' holds count in
        #   full, this call's own hold (its model requests') only at what it has spent. A ledger
        #   that cannot hold (no hold_extra) refuses every billed search: checking its room
        #   alone would let searches running at once pass the allowance together.
        def permit(tool: str, usd: float):
            if usd <= 0:
                return None
            if ledger is None:
                return "this run has no allowance to charge a search to"
            if not hasattr(ledger, "hold_extra"):
                return ("this run's allowance cannot hold a search's cost before it is sent; "
                        "read pages you already know with fetch_url instead")
            key = f"search-{uuid.uuid4().hex[:12]}"
            why = ledger.hold_extra(key=key, call_id=ctx["call_id"], stage=stage, usd=usd)
            if why:
                return why + "; read pages you already know with fetch_url instead"
            held.key = key
            return None

        # Gives back the hold of a search that was not billed; nothing when none is held.
        def release() -> None:
            key = getattr(held, "key", "")
            held.key = ""
            if key and ledger is not None:
                ledger.release_extra(key)

        # Charges a billed search: settles its hold on the ledger under the call's stage and role
        # (charges the ledger directly when nothing was held), then records ResearchCharged when
        # the run has an audit log; a failure to record that event is ignored.
        def charge(usd: float, detail: dict) -> None:
            from harness.record import events

            key = getattr(held, "key", "")
            held.key = ""
            if ledger is not None and key:
                ledger.settle_extra(key, stage=stage, role=role, builder_id=builder_id, cost=usd)
            elif ledger is not None:
                ledger.charge(stage=stage, role=role, builder_id=builder_id, cost_usd=usd)
            if self.audit is not None:
                with contextlib.suppress(Exception):
                    self.audit.record(events.ResearchCharged(
                        call_id=ctx["call_id"], stage=stage, role=role, agent=label,
                        tool=str(detail.get("tool") or ""),
                        backend=str(detail.get("backend") or ""),
                        status=int(detail.get("status") or 0),
                        results=int(detail.get("results") or 0), cost_usd=round(usd, 6)))

        handle = install(ResearchSetup(log=ResearchLog(self.run_dir, agent=label, role=role,
                                                       independent=independent),
                                       charge=charge, permit=permit, backend=self.backend,
                                       web=web, release=release, policy=self.policy,
                                       per_call=search_cap.per_call(role)))
        ctx["handle"] = handle
        return handle, ctx

    # Records in the agent's research log the findings its answer rests on (_findings_of), each with
    # the cited sources this run read; sources cited but not read are named in its uncertainty, and
    # a part citing nothing is skipped. Then derives the citations of the agent's own-runtime
    # searches (own_citations.derive; a failure there is ignored).
    # Returns: how many findings were recorded (one the log refuses with ValueError is not counted).
    def note_findings(self, label: str, out: Any) -> int:
        from harness.research.records import Finding, ResearchLog

        log = ResearchLog(self.run_dir, agent=label)
        known = {r.get("id") for r in log.entries() if r.get("kind") == "source"}
        n = 0
        cites: list[str] = []
        for question, finding, cited, alternatives, uncertainty in _findings_of(out):
            ids = tuple(s for s in cited if s in known)
            cites += ids
            unread = [s for s in cited if s not in known]
            if not ids and not cited:
                continue
            if unread:
                uncertainty = ((uncertainty + " ").lstrip() + "Cited but not read in this run: "
                               + ", ".join(unread[:10]) + ".")
            with contextlib.suppress(ValueError):
                log.add_finding(Finding(question=question[:500], finding=finding[:2000],
                                        source_ids=ids, alternatives=tuple(alternatives),
                                        uncertainty=uncertainty[:1000]))
                n += 1
        # The agent's own-runtime searches, cited by its answer (the helper
        # path's rule: harness.research.own_citations).
        from harness.research import own_citations

        with contextlib.suppress(Exception):
            own_citations.derive(self.run_dir, label, out, cited_ids=cites)
        return n


# Yields (question, finding, cited source ids, alternatives, uncertainty) for each approach of an
# answer with approaches, or else for each finding of a delegated report that cites src-<id>
# source ids.
def _findings_of(out: Any):
    import re

    approaches = getattr(out, "approaches", None)
    if approaches:
        others = [a.id for a in approaches]
        for a in approaches:
            yield (f"Approach {a.id}", a.overview, list(getattr(a, "sources", []) or []),
                   [o for o in others if o != a.id], getattr(a, "risks", "") or "")
        return
    findings = getattr(out, "findings", None)
    if findings is not None and hasattr(out, "report"):
        ids = re.compile(r"\bsrc-[0-9a-f]{10}\b")
        for f in findings:
            cited = ids.findall(f)
            if cited:
                yield ("Delegated assignment", f, cited, list(out.alternatives or []),
                       "; ".join(out.uncertainties or []))


# The current run's RunResearch (set by the CLI or harness.agents.spec); None outside one.
RESEARCH: ContextVar[RunResearch | None] = ContextVar("haskap_research", default=None)
