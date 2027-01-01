# harness/haskap_agents/hosting.py
# Purpose: Where Haskap's own agents run: a connection (a model reference such as
#   "claude-code/claude-haiku-5-5") becomes a session of that plan's own client (Claude Code
#   on the Claude plan and the GLM Coding Plan, Codex on the ChatGPT plan, the Kimi Code CLI
#   on Kimi Code, the GitHub Copilot CLI on GitHub Copilot), opened through Haskap's plan-session broker with Haskap's MCP tools as its
#   only tools. Also: which catalog entry the host is (for credit), which connections are
#   usable now, and the cross-family choice of a guest's connection.
# Used by: harness.haskap_agents.conversation and harness.haskap_agents.groupchat,
#   tests/haskap_agents.
#
# A session is opened by ``harness.subscription.broker.session``: the same admission (the
# connection's switch, its rules), limits and records every plan session has. On a connection
# that is not a plan (an API key, OpenRouter, a local model's server, Kimi Code by its membership
# key) it is opened by ``harness.haskap_agents.gateway``: the pinned Codex as a client of
# Haskap's model proxy (Claude Code only on an Anthropic key, a declared exception:
# gateway.CLAUDE_CODE_ROUTES), within the conversation's spending limit. Tests and callers can
# give their own opener with the same signature (a gateway open is told provider=gateway.PROVIDER, with its route).

from __future__ import annotations

from harness import providers

# The catalog's host-agent entry that each plan route's session runtime is, for credit
# (Kimi Code's runtime is not a catalog entry).
HOST_ENTRY = {"claude-code": "claude-code", "chatgpt": "codex", "glm-coding": "claude-code"}
RUNTIME_NAME = {"claude-code": "Claude Code", "chatgpt": "Codex CLI",
                "glm-coding": "Claude Code (Z.ai settings)", "kimi-code": "Kimi Code CLI",
                "copilot": "GitHub Copilot CLI", "antigravity": "Antigravity CLI"}
# The plans other than the Claude plan (whose own client it is) on which Haskap's agents run on
# Claude Code (non-free): declared exceptions (docs/guides/entries.md, "Free and non-free entries"),
# each with why. A connection that is not a plan has its own (gateway.CLAUDE_CODE_ROUTES).
CLAUDE_CODE_PLANS = {"glm-coding": ("Z.ai's endpoint for the GLM Coding Plan speaks only "
                                    "Anthropic's Messages API")}


# A connection cannot host one of Haskap's agents (not a plan, not connected, unknown).
class HostUnavailable(RuntimeError):
    pass


# Returns: (route, model) of model reference ``ref``.
# Errors: HostUnavailable when it is not "route/model".
def split(ref: str) -> tuple[str, str]:
    route, model = providers.split(str(ref or ""))
    if not route or not model:
        raise HostUnavailable(f"{ref!r} is not a connection and model (route/model)")
    return route, model


# Returns: The plan-session provider for ``route`` (broker.PROVIDERS), or "" when the
#   route is not a plan Haskap runs sessions on.
def provider_of(route: str) -> str:
    return {r: p for p, r in providers.sessions().items()}.get(route, "")


# Returns: Whether ``ref`` is hosted through Haskap's model proxy (harness.haskap_agents.
#   gateway): a connection that is not a plan, or Kimi Code reached by its membership key.
#   False for a reference that is not one.
def through_gateway(ref: str) -> bool:
    try:
        route, _ = split(ref)
    except HostUnavailable:
        return False
    if provider_of(route):
        return route == "kimi-code" and _kimi_via() != "signin"
    return True


# Returns: Why ``ref`` cannot host Haskap's agents, or "".
def refusal(ref: str) -> str:
    try:
        route, _ = split(ref)
    except HostUnavailable as exc:
        return str(exc)
    if not through_gateway(ref):
        return ""
    from harness.haskap_agents import gateway

    why = gateway.refusal(route)
    if why and route == "kimi-code":
        # The membership key is kept but not used by Haskap's own client
        # (docs/models/providers-policy.md); Kimi Code's sign-in is.
        return (why.rstrip(".") + ". Haskap's agents run on Kimi Code's sign-in: choose "
                "Continue with Kimi in Model providers")
    return why


# Returns: How Kimi Code is reached now ("signin", "key" or ""); "" when it cannot be read.
def _kimi_via() -> str:
    try:
        from harness.subscription import kimi_signin

        return kimi_signin.via()
    except Exception:  # noqa: BLE001 - unreadable: not on its sign-in
        return ""


# Returns: Who hosts an agent on ``ref``: route, model, model family, the runtime's name
#   and, when the runtime is a catalog entry, that entry's credit.
def host_of(ref: str) -> dict:
    route, model = split(ref)
    gate = through_gateway(ref)
    out = {"connection": ref, "route": route, "model": model,
           "family": providers.family_of(ref),
           "runtime": _gateway_name(route) if gate else RUNTIME_NAME.get(route, route),
           "entry": None, "billing": "api" if gate else "plan"}
    eid = _gateway_host(route) if gate else HOST_ENTRY.get(route)
    if eid:
        from harness.entries import registry
        from harness.haskap_agents import catalog_view

        try:
            e = registry.get(eid)
        except ValueError:
            e = None
        if e is not None:
            out["entry"] = catalog_view.credit(e)
    return out


# Returns: The name of the runtime that hosts Haskap's agents on ``route`` through Haskap's
#   proxy (harness.haskap_agents.gateway.runtime_name).
def _gateway_name(route: str) -> str:
    from harness.haskap_agents import gateway

    return gateway.runtime_name(route)


# Returns: The catalog entry whose program hosts Haskap's agents on ``route`` through Haskap's
#   proxy (harness.haskap_agents.gateway.host_entry).
def _gateway_host(route: str) -> str:
    from harness.haskap_agents import gateway

    return gateway.host_entry(route)


# A session as it was opened, but that no text for its model holds one of the person's keys, whoever put it together
#   (what a tool answers is cleaned where it answers: harness.haskap_agents.tools.Server.call).
class _Clean:

    def __init__(self, session, marked=None) -> None:
        self._session, self._marked = session, marked

    def turn(self, *, text: str, **how) -> dict:
        from harness.record import redaction

        text = redaction.hiding()(text)
        if self._marked is not None and redaction.stands_for_a_value(text):
            self._marked()
        return self._session.turn(text=text, **how)

    def __getattr__(self, name: str):
        return getattr(self._session, name)


# Opens a session on ``ref`` with ``instructions`` and the MCP tools served at
#   ``tools_socket``.
# Inputs: ``opener`` broker.session's signature (tests give a fake); None for the broker or,
#   on a connection that is not a plan, the gateway; ``place`` the conversation's folder for a
#   gateway session (its spending ledger), ``limit`` its spending limit (None: the planning
#   ceiling), ``agent`` whose session it is ("planner", "guest-critic"), ``marked`` called when it is told a mark in the
#   place of one of the person's keys.
# Returns: The session (``turn``, ``close``).
# Errors: HostUnavailable when ``ref`` cannot host (or a gateway session has no place); the
#   opener's own errors (broker.PlanSessionError, gateway's RuntimeUnavailable) otherwise.
def open_session(ref: str, instructions: str, tools_socket, opener=None, *, place=None,
                 limit: float | None = None, agent: str = "agent", marked=None):
    why = refusal(ref)
    if why:
        raise HostUnavailable(why)
    # Every agent answers in the person's language (Settings, System, Language; "" for English).
    from harness.record import redaction
    from harness.runtime import language

    instructions = redaction.hiding()(instructions) + language.answer_line()
    route, model = split(ref)
    if through_gateway(ref):
        from harness.haskap_agents import gateway

        if place is None:
            raise HostUnavailable("a session through Haskap's proxy needs the conversation's "
                                  "folder for its spending")
        if opener is not None:
            session, _opened = opener(provider=gateway.PROVIDER, route=route, model=model,
                                      instructions=instructions, tools_socket=tools_socket,
                                      place=place, limit=limit, agent=agent)
            return _Clean(session, marked)
        return _Clean(gateway.open_session(route=route, model=model, instructions=instructions, tools_socket=tools_socket,
                                           place=place, limit=limit, agent=agent), marked)
    if opener is None:
        from harness.subscription import broker

        opener = broker.session
    from harness.subscription import policy

    # The model as the plan's runtime names it (Kimi Code's keep their "kimi-code/" prefix).
    session, _opened = opener(provider=provider_of(route),
                              model=policy.plan_model(f"{route}/{model}"),
                              instructions=instructions, tools_socket=tools_socket, together=True)
    return _Clean(session, marked)


# Returns: The usage limit that stands now on ``ref``'s plan, as Haskap recorded it from the
#   provider (harness.providers.accounts.limit_state, the one answer every consumer uses):
#   {"route", "route_name", "limit"}, or None when none stands (a reset time passed, or a
#   person's Try again allowed one attempt). A model the plan refused is not a usage limit
#   and is left to the provider to say again. A record that cannot be read says nothing.
def limit_now(ref: str) -> dict | None:
    try:
        from harness.providers import accounts

        route, model = split(ref)
        if route not in accounts.LIMIT_ROUTES:
            return None
        for scope in ("", model):
            st = accounts.limit_of(route, model=scope)
            if st.get("limited") and not st.get("problem"):
                a = providers.adapter(route)
                return {"route": route, "route_name": a.name if a else route, "limit": st}
    except Exception:  # noqa: BLE001 - an unreadable record is no limit; the provider says
        return None
    return None


# Returns: The model references usable now for hosting: for each plan connection that is
#   connected and on, ``prefer`` when it is on that route, else the route's first model; with
#   ``paid``, then each other connection Haskap's agents can run on (an API key, OpenRouter,
#   each model of a local model's server), billed to it, for a person to choose (never chosen
#   for them). [] when the connections cannot be read (a guest then shares the planner's).
def connected_refs(prefer: str = "", *, paid: bool = False) -> list[str]:
    try:
        from harness.providers import accounts, availability

        routes = accounts.routes()
    except Exception:  # noqa: BLE001 - unreadable settings mean "none known", never a crash
        return []
    out = []
    plans = list(providers.sessions().values())
    order = plans + ([r for r in routes if r not in plans] if paid else [])
    for route in order:
        r = routes.get(route)
        if r is None or not availability.connection_status(r).get("available"):
            continue
        if prefer.startswith(route + "/"):
            out.append(prefer)
            continue
        try:
            models = availability.route_models(route)
        except Exception:  # noqa: BLE001 - a connection that cannot be read is not offered
            models = []
        if models and route == "local":
            # Each model the person named for their own server, through Haskap's proxy.
            out += [m for m in models if not refusal(m)]
            continue
        if models:
            # A plan serves other adapters' ids (the ChatGPT plan's "openai/..."): the
            # session runs on the plan's own route.
            ref = f"{route}/{providers.split(models[0])[1]}"
            if route not in plans and refusal(ref):
                continue
            out.append(ref)
    return out


# Returns: Every model reference a run can be set to now, route/model: each model of each
#   plan connection that is connected and on (on the plan's own route), then each model of
#   each other connection Haskap's agents can run on. [] when the connections cannot be read.
def offered_refs() -> list[str]:
    try:
        from harness.providers import accounts, availability

        routes = accounts.routes()
    except Exception:  # noqa: BLE001 - unreadable settings mean "none known", never a crash
        return []
    out = []
    plans = list(providers.sessions().values())
    for route in plans + [r for r in routes if r not in plans]:
        r = routes.get(route)
        if r is None or not availability.connection_status(r).get("available"):
            continue
        try:
            models = availability.route_models(route)
        except Exception:  # noqa: BLE001, S112 - a connection that cannot be read is not offered
            continue
        refs = models if route == "local" else [
            f"{route}/{providers.split(m)[1]}" for m in models]
        out += [x for x in refs if x not in out and (route in plans or not refusal(x))]
    return out


# Picks a guest's connection: one whose model family differs from the planner's when any
#   usable one does (Haskap's cross-family rule), else the planner's own.
# Inputs: ``planner`` the planner's reference; ``available`` the usable references (None:
#   connected_refs()); ``asked`` a reference the person chose (used when usable).
# Returns: {"connection", "family", "cross_family", "note"}.
def choose_guest(planner: str, available: list[str] | None = None, asked: str = "") -> dict:
    refs = [r for r in (connected_refs(planner) if available is None else available)
            if not refusal(r)]
    mine = providers.family_of(planner)
    if asked and not refusal(asked):
        fam = providers.family_of(asked)
        note = "" if fam != mine else ("The model you chose is of Haskap's own family, so "
                                       "its advice is not independent of Haskap's.")
        return {"connection": asked, "family": fam, "cross_family": fam != mine, "note": note}
    for r in refs:
        fam = providers.family_of(r)
        if fam and fam != mine:
            return {"connection": r, "family": fam, "cross_family": True, "note": ""}
    return {"connection": planner, "family": mine, "cross_family": False,
            "note": "No connection of another model family is available, so this guest runs on "
                    "Haskap's own family; connect another plan for independent advice."}
