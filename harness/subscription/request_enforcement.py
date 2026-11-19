# harness/subscription/request_enforcement.py
# Purpose: States per route whether a turn's request grant (and so the run's request limit) is held hard or best effort.
# Used by: harness.subscription.plan_role (``overshoot``, ``view``), harness.subscription.request_budget
#   (``note``, ``providers_of``), harness.subscription.token_enforcement.
# The run's request limit (``request_limit``) gives each plan turn a grant before it
# is sent. None of the plan runtimes' model requests pass a hop Haskap controls: the
# Kimi Code CLI and Claude Code call their providers themselves from their own
# sandboxes (the GLM Coding Plan through its allow-list gate), and the Codex
# app-server calls OpenAI directly with its access token. Haskap does not carry or
# open the runtimes' own sign-ins, so a turn is held where the runtime has a limit
# of its own, checked before each request; where it has none, the limit is best
# effort and labelled so. Kind and overshoot come from the capability registry
# (models.yaml ``routes.<id>.request_bound``): API keys hard (the egress proxy
# refuses a request past the limit before it is sent); Kimi Code hard (the CLI's
# ``KIMI_LOOP_MAX_STEPS_PER_TURN`` set to each turn's grant, the CLI started again
# with it); Claude Code and the GLM Coding Plan hard (``--max-turns``; a web search's
# own request only within the grant); Codex best effort (Haskap interrupts the turn
# at its bound, and a request may already be on its way, so each turn reserves its
# grant plus ``overshoot`` in the run's ledger); GitHub Copilot best effort (Haskap holds
# its own tools' results at the grant, exactly, but a call the CLI answers itself can be one
# request late, so each turn reserves its grant plus 1). Requests a runtime sends outside its
# loop (a context compaction the CLI runs itself) are counted with the turn, not
# bounded by it.

from __future__ import annotations

from dataclasses import dataclass

HARD = "hard"
BEST_EFFORT = "best_effort"


# How one route holds a turn to its grant: ``kind`` (``HARD`` or ``BEST_EFFORT``) and
# ``overshoot`` from the capability registry, with the words the record, the docs
# and the budget line use.
@dataclass(frozen=True)
class Enforcement:
    kind: str
    # How the turn's grant is kept, in the words the record and the docs use.
    by: str
    # Requests a turn may send past its grant before Haskap's stop lands (0:
    # none can be); reserved with every turn of the route.
    overshoot: int = 0
    # What is counted but not bounded.
    residual: str = ""
    # The budget line's words for a best-effort route.
    note: str = ""


# The registry's ``request_bound`` kind and overshoot for capability route ``route``.
# Errors: Through ``capabilities.route`` for an unknown route (at import time here).
def _bound(route: str) -> dict:
    from harness.catalog import capabilities

    b = capabilities.route(route).request_bound
    return {"kind": b.kind, "overshoot": b.overshoot}


_CLAUDE = Enforcement(
    **_bound("claude-code"),
    by="Claude Code's own --max-turns, set to each turn's grant; a web search's own request "
    "only when Haskap allows it within the grant",
    residual="requests Claude Code makes outside its loop are counted, not bounded (none were "
             "seen with the pinned version)")

TABLE: dict[str, Enforcement] = {
    "api": Enforcement(**_bound("openai"),
                       by="Haskap's egress proxy counts each request and refuses one past "
                          "the run's limit before it is sent"),
    "kimi-code-signin": Enforcement(
        **_bound("kimi-code"),
        by="the Kimi Code CLI's own step limit, set to each turn's grant (the CLI started "
              "again with it, the session loaded with its tools) and checked by the CLI before "
              "each request",
        residual="a context compaction the CLI runs itself is a request outside its steps: "
                 "counted, not bounded"),
    "claude-code": _CLAUDE,
    "glm-coding": _CLAUDE,
    "openai": Enforcement(
        **_bound("chatgpt"),
        by="Haskap interrupts the Codex turn once its bound is reached; the "
           "app-server has no request limit of its own and calls OpenAI directly",
        residual="a turn can send up to 2 requests past its grant before the stop lands; "
                 "they are counted, and kept within the run's limit by reserving them",
        note="a turn can send up to 2 requests past its bound before Haskap's stop lands, so "
             "each of its turns holds 2 more in reserve"),
    "copilot": Enforcement(
        **_bound("copilot"),
        by="Haskap holds each of its own tools' results at the turn's grant (the CLI's MCP "
           "bridge reaches Haskap's tools only through the session's gate) and ends the "
           "copilot process there; the CLI has no request limit of its own",
        residual="a call the CLI answers itself (a tool the model was not given, or one of "
                 "the CLI's own, denied) goes back with no hop of Haskap's: at the grant Haskap "
                 "ends the process at once, and the one request that can already be on its way "
                 "is reserved; a context compaction the CLI runs in the background is outside "
                 "the turn's requests",
        note="a turn can send 1 request past its bound when the model calls a tool the CLI "
             "answers itself, so each of its turns holds 1 more in reserve and the run stops "
             "up to 1 request early, never late"),
}

# How the person knows each route (the connection names on the page).
NAMES = {"openai": "ChatGPT (Codex)", "kimi-code-signin": "Kimi Code",
         "claude-code": "Claude Code", "glm-coding": "GLM Coding Plan (Claude Code)",
         "copilot": "GitHub Copilot", "api": "API keys"}


# The entry for a plan provider id (``openai``, ``kimi-code-signin``, ``claude-code``,
# ``glm-coding``, ``copilot``); anything else is the API route, through the egress proxy.
# Inputs: ``fresh`` (first turn of a new session) is unused: every route holds a
#   first and a later turn alike.
def of(provider: str, fresh: bool = True) -> Enforcement:
    return TABLE.get(provider) or TABLE["api"]


# The margin a turn of ``provider`` reserves with its grant.
def overshoot(provider: str, fresh: bool = False) -> int:
    return of(provider, fresh).overshoot


# The largest margin a turn on any of ``routes`` (route ids, a chain's entries) reserves with
# its grant: what a one-shot call's request limit adds to its own bound so the turn can be
# granted at all (2 on ChatGPT's Codex, 0 where the bound is hard).
def overshoot_of_routes(routes) -> int:
    from harness.subscription.broker import ROUTE_OF

    provider = {route: p for p, route in ROUTE_OF.items()}
    return max((overshoot(provider.get(r, "api")) for r in routes or ()), default=0)


# The route's entry as the run's record keeps it (kind, by, overshoot, residual).
def view(provider: str, fresh: bool = True) -> dict:
    e = of(provider, fresh)
    return {"kind": e.kind, "by": e.by, "overshoot": e.overshoot,
            **({"residual": e.residual} if e.residual else {})}


# The plan providers a definition's agents may run on (any entry of their chains,
# since a call may move to one), ``api`` for an API entry.
# Returns: A sorted list, or None when the chains cannot be listed (none, or an
#   error reading them).
def providers_of(definition: dict | None) -> list[str] | None:
    try:
        from harness.agents import chain
        from harness.subscription.broker import ROUTE_OF

        chains = chain.chains_of((definition or {}).get("parameters"))
    except Exception:  # noqa: BLE001 - unknown: every route is named
        return None
    if not chains:
        return None
    provider = {route: p for p, route in ROUTE_OF.items()}
    return sorted({provider.get(e.route, "api") for c in chains.values() for e in c.entries})


# The budget line's words for the best-effort routes among ``providers`` (every
# route in ``TABLE`` when None); "" when all are hard.
def note(providers=None) -> str:
    entries = [(p, e) for p in dict.fromkeys(providers if providers is not None else TABLE)
               for e in dict.fromkeys((of(p), of(p, fresh=False))) if e.kind == BEST_EFFORT]
    return " ".join(f"On {NAMES.get(p, p)} the limit is kept best effort: {e.note}."
                    for p, e in entries)


__all__ = ("BEST_EFFORT", "HARD", "TABLE", "Enforcement", "note", "of", "overshoot", "view")
