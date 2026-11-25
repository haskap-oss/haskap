# harness/runtime/dispatch_gate.py
# Purpose: Decides whether one provider request may be sent now (connection state, provider rules, billing, search).
# Used by: harness.runtime.proxy, harness.runtime.switchgate, harness.subscription.broker,
#   harness.agents.roles, harness.providers.availability, harness.research.run,
#   harness.research.search; tests under tests/spending, tests/providers, tests/planning,
#   tests/security and tests/github.
# decide() is the single rule for whether one request may leave Haskap now: a model request
# on an API key, a subscription runtime's session or turn, a runtime's web search, or a paid
# search Haskap sends itself. It checks, in order: the route is a known, supported adapter;
# the connection's switch reads "on" (accounts.gate_state: not turned off, not disconnected,
# credential generation and fingerprint not revoked); the provider's rules for the way in
# and for planner or unattended use (route_policy); for a search, the saved web search
# settings, the agent's permission, paid search approval and strict limits; for a model
# request on an API route behind the primary (position > 0), or on the primary of a run
# (``in_run``: a run's billing is in force and the work is unattended), an approved
# allowance above $0. A run's budget from the configuration is a limit, never that
# approval. The conversation with Haskap's paid primary is billed up to the
# conversation's own limit and is not checked against an allowance here. Billing is the
# connection's class (catalog or adapter), never inferred from what a credential looks like.
# Enforcement happens where the request is sent: harness.runtime.switchgate runs decide()
# under the lease each request is written in (for a sandboxed process, its supervisor does,
# reading the files the sandbox cannot). Pre-call entry checks (availability.spending_refusal)
# ask the same function. Limit: a request already written to a provider is not recalled;
# turning a connection or web search off stops only the next request.

from __future__ import annotations

import os
from dataclasses import asdict, dataclass

MODEL, SEARCH = "model", "search"
PURPOSES = (MODEL, SEARCH)
SUBSCRIPTION, API = "subscription", "api"

# Why a request was refused (nothing was sent), one code each.
UNKNOWN_ROUTE = "haskap_route_unknown"
UNSUPPORTED = "haskap_route_unsupported"
RESTRICTED = "haskap_route_restricted"
TURNED_OFF = "haskap_turned_off"
DISCONNECTED = "haskap_disconnected"
NOT_APPROVED = "haskap_paid_not_approved"
SEARCH_OFF = "haskap_search_off"
SEARCH_PROHIBITED = "haskap_search_prohibited"
PAID_SEARCH = "haskap_paid_search_not_authorized"
SEARCH_STRICT = "haskap_search_strict"
STATE_CODES = {"off": TURNED_OFF, "disconnected": DISCONNECTED}
# The placeholder api_key of a model client built outside the egress proxy
# (harness.agents.roles.build_llm): not a provider key, so whatever such a client sends
# to a real provider is refused unbilled. Every billable model request goes through the
# proxy, where it is decided.
NO_PROXY_KEY = "haskap-no-egress-proxy"


# What a run or conversation holds for one dispatch: facts fixed when it was approved, never
# a setting (settings are read at dispatch). Immutable.
# position: chain entry the request runs on (0 primary, n backup n). approved_usd: allowance
# approved for paid entries behind the primary. search: the agent's kept web search
# permission. paid_search: the run approved paid search. strict: strict search limits.
# model: the model a search runs on (search support can differ by model). where: "run"
# (unattended), "planner" (a person at the conversation) or "" when the dispatch does not
# know (a runtime session's search); "" skips the planner/run provider rule check. in_run:
# the request is made under a run's billing (policy.BILLING), so a paid primary needs the
# approved allowance too.
@dataclass(frozen=True)
class Authorization:
    position: int = 0
    approved_usd: float = 0.0
    search: bool = True
    paid_search: bool = False
    strict: bool = False
    model: str = ""
    where: str = ""
    in_run: bool = False

    # Returns: The fields as a plain dict (sent to the supervisor over the gate socket).
    def view(self) -> dict:
        return asdict(self)

    # Rebuilds an Authorization from view()'s dict as received from an untrusted process.
    # Returns: An Authorization; a non-dict gives all defaults below.
    # Fails closed: a missing or mistyped field takes the most restrictive value (position 1,
    # so an API route needs an allowance; approved_usd 0; search and paid_search only when
    # exactly True; strict and in_run unless exactly False). where is "planner" only when
    # sent as such, otherwise "run", so "" is never reproduced here.
    @classmethod
    def of(cls, doc) -> Authorization:
        d = doc if isinstance(doc, dict) else {}

        # Returns: v when it is an int or float (bool excluded), else default.
        def num(v, default):
            return v if isinstance(v, int | float) and not isinstance(v, bool) else default

        return cls(position=int(num(d.get("position"), 1)),
                   approved_usd=float(num(d.get("approved_usd"), 0.0)),
                   search=d.get("search") is True, paid_search=d.get("paid_search") is True,
                   strict=d.get("strict") is not False, model=str(d.get("model") or ""),
                   where="planner" if d.get("where") == "planner" else "run",
                   in_run=d.get("in_run") is not False)


# One dispatch decision: ok, the route, its billing class ("subscription", "api" or "" when
# unknown), for a refusal its code (one of the module's refusal constants) and the reason
# shown to the person, and the switch state as read. Immutable.
@dataclass(frozen=True)
class Decision:
    ok: bool
    route: str
    billing: str = ""
    code: str = ""
    reason: str = ""
    # The connection's switch as read: on, off or disconnected.
    state: str = "on"

    # Returns: The fields as a plain dict (the supervisor's reply over the gate socket).
    def view(self) -> dict:
        return asdict(self)

    # Rebuilds a Decision from view()'s dict.
    # Returns: A Decision; ok is True only when the dict says exactly True, so a missing or
    # malformed reply is a refusal (with an empty code and reason).
    @classmethod
    def of(cls, doc) -> Decision:
        d = doc if isinstance(doc, dict) else {}
        return cls(ok=d.get("ok") is True, route=str(d.get("route") or ""),
                   billing=str(d.get("billing") or ""), code=str(d.get("code") or ""),
                   reason=str(d.get("reason") or ""), state=str(d.get("state") or "on"))


# Classifies a route by the connection itself, never by the credential's shape (the GLM
# Coding Plan and a Kimi Code membership are subscriptions whatever their key looks like).
# Returns: "subscription" or "api"; the capability registry's billing is used first (any
#   value other than "subscription" counts as "api"), then the adapter's route kind; "" when
#   neither the registry nor providers.adapter knows the route.
def billing_class(route: str) -> str:
    from harness.catalog import capabilities  # the provider capability registry

    b = capabilities.billing_of(route)
    if b:
        return SUBSCRIPTION if b == SUBSCRIPTION else API
    from harness import providers

    a = providers.adapter(route)
    if a is None:
        return ""
    return SUBSCRIPTION if a.route == providers.SUBSCRIPTION else API


# Returns: True when this process runs inside a Haskap sandbox (sandbox.MARKER is set).
def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


# Returns: The web search settings as saved now (search_settings.saved()), never a run's
#   handed-in copy.
def _settings_now():
    from harness.runtime import search_settings

    return search_settings.saved()


# Decides whether one request on route may be sent now.
# Inputs: purpose is MODEL or SEARCH; auth defaults to Authorization() (primary, no
#   allowance, where ""); mode is the way in (route_policy.CLIENT or RUNTIME); state (on, off,
#   disconnected) and search (web search settings) are read now when None; generation and
#   fingerprint identify the credential the request carries.
# Returns: A Decision. Checked in order, the first failure wins: unknown adapter
#   (UNKNOWN_ROUTE), adapter marked unsupported (UNSUPPORTED), switch not "on" (TURNED_OFF or
#   DISCONNECTED; a credential from before a Disconnect reads as disconnected), provider rules
#   for mode, then for auth.where when set (RESTRICTED); a search then goes to _search; a model
#   request on an API route with approved_usd not above 0 is NOT_APPROVED when it is behind
#   the primary (position > 0), or on a run's primary (auth.in_run and where not "planner").
#   Anything else is ok.
# Errors: switchgate.Unknown through switchgate.decision, in a sandbox whose supervisor cannot
#   be asked (fail closed: no decision, so nothing is approved).
# Side effects: Reads the connections file and the saved search settings, or in a sandbox
#   asks the run's supervisor over its socket when state (or search, for a search) is None.
def decide(route: str, *, purpose: str = MODEL, auth: Authorization | None = None,
           mode: str = "", state: str | None = None, search=None,
           generation: int | None = None, fingerprint: str | None = None) -> Decision:
    auth = auth or Authorization()
    if (state is None or (purpose == SEARCH and search is None)) and _sandboxed():
        from harness.runtime import switchgate

        return switchgate.decision(route, purpose=purpose, auth=auth, mode=mode,
                                   generation=generation, fingerprint=fingerprint)
    from harness import providers
    from harness.providers import route_policy

    a = providers.adapter(route)
    if a is None:
        return Decision(False, route, "", UNKNOWN_ROUTE, f"{route!r} is not a connection Haskap "
                        "knows; not sent")
    billing = billing_class(route)
    if a.unsupported:
        return Decision(False, route, billing, UNSUPPORTED, a.unsupported)
    if state is None:
        from harness.providers import accounts

        state = accounts.gate_state(route, generation, fingerprint)
    if state != "on":
        gone = state == "disconnected"
        return Decision(False, route, billing, STATE_CODES.get(state, TURNED_OFF),
                        f"{a.name} was {'disconnected' if gone else 'turned off'} in Model "
                        "providers", state)
    r = route_policy.restriction(route, mode)
    # Also how the work runs: a person at the conversation (Haskap) or a run
    # unattended, where a provider's rules tell them apart.
    if auth.where:
        r = r or route_policy.restriction(route, route_policy.execution_mode(auth.where))
    if r is not None:
        return Decision(False, route, billing, RESTRICTED, r.text, state)
    if purpose == SEARCH:
        return _search(route, a.name, billing, auth, search if search is not None
                       else _settings_now(), state)
    if billing == API and not auth.approved_usd > 0 and (
            auth.position > 0 or (auth.in_run and auth.where != "planner")):
        # A paid entry behind the primary, or any paid entry of a run: only
        # with the allowance the person approved. A stored key, an enabled
        # connection, a subscription that failed or the configuration's run
        # budget is never that approval.
        return Decision(False, route, billing, NOT_APPROVED,
                        "No API spending limit was set for this "
                        f"{'conversation' if auth.where == 'planner' else 'run'}.", state)
    return Decision(True, route, billing, state=state)


# The search part of decide(), after the connection checks passed.
# Inputs: name is the adapter's display name; s is the web search settings; state is the
#   switch as read (copied into the Decision).
# Returns: A Decision, first failure wins: the agent's permission (SEARCH_PROHIBITED); for
#   an API route, paid search on in s AND approved by the run, then a backend serving auth.model
#   (PAID_SEARCH); for any route, routes.strict_refusal under auth.strict, which refuses a
#   route whose search can only be stopped after it is sent (SEARCH_STRICT). Else ok.
def _search(route: str, name: str, billing: str, auth: Authorization, s, state: str) -> Decision:
    from harness.providers.search import routes, search_policy

    if not auth.search:
        return Decision(False, route, billing, SEARCH_PROHIBITED,
                        "This agent may not search in this run (its web search permission).",
                        state)
    if billing == API:
        if not (s.paid_enabled and auth.paid_search):
            return Decision(False, route, billing, PAID_SEARCH,
                            search_policy.UNAVAILABLE[search_policy.PAID_NOT_AUTHORIZED], state)
        why = routes.backend_refusal(route, auth.model)
        if why:
            return Decision(False, route, billing, PAID_SEARCH, f"{name}: {why}", state)
        if auth.in_run and not auth.approved_usd > 0:
            # A run's paid search, as any paid request of a run: only with a spending limit.
            return Decision(False, route, billing, NOT_APPROVED,
                            "No API spending limit was set for this run.", state)
    why = routes.strict_refusal(route, auth.model, strict=auth.strict)
    if why:
        return Decision(False, route, billing, SEARCH_STRICT, f"{name}: {why}", state)
    return Decision(True, route, billing, state=state)


# Builds the Authorization of the call running now from context variables.
# Inputs: billing is a policy billing object (default: policy.BILLING.get()); search,
#   paid_search, strict and model are copied in as given.
# Returns: An Authorization with position = the active chain entry's index (0 when no entry
#   is active), approved_usd = the billing's allowance_usd (0 when there is no billing),
#   where = "planner" when agent_profiles.interactive judges the active entry the conversation's,
#   else "run" (also "run" when no entry is active), and in_run when there is a billing
#   other than a conversation with Haskap's (RunBilling.conversation).
def for_call(billing=None, *, search: bool = True, paid_search: bool = False,
             strict: bool = False, model: str = "") -> Authorization:
    from harness.providers import chain
    from harness.runtime.agent_profiles import interactive
    from harness.subscription import policy

    b = billing if billing is not None else policy.BILLING.get()
    act = chain.active()
    position = act.index if act is not None else 0
    approved = float(b.allowance_usd or 0.0) if b is not None else 0.0
    # The same reading the entry check made (``harness.agents.chain.evaluate``), so an entry
    # that passed there as the conversation's is not judged here as a run's.
    where = "planner" if act is not None and interactive(act.agent_id, act.profile) else "run"
    return Authorization(position=position, approved_usd=approved, search=search,
                         paid_search=paid_search, strict=strict, model=model, where=where,
                         in_run=b is not None and not getattr(b, "conversation", False))

