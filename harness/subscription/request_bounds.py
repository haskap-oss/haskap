# harness/subscription/request_bounds.py
# Purpose: The model requests one call of a role may make: browser roles' own bound, a call's given bound, what a person added.
# Used by: harness.subscription.plan_role, harness.agents.roles, harness.cli, harness.specialists.documentation,
#   harness.workflow.definition, harness.ui (server, plan_preview, reader, review_graph).
# Every role's call is bounded by ``max_iterations_per_agent`` (the SDK's step
# bound on API keys, the plan call's request bound on a subscription;
# ``plan_role.request_bound``). A browser role (browser acceptance, visual
# inspection) spends one request per page action, so it has
# its own bound: its catalog profile's ``limits.requests_per_call``, else
# ``BROWSER_REQUESTS_DEFAULT``, never above ``BROWSER_REQUESTS_CAP``, plus what a
# person added to a resumed run ("Continue with N more", ``harness resume
# --more-requests N``; ``set_added``). A call can also be given its own bound by
# the code that makes it (``CALL_BOUND``): the Documentation role's, in proportion
# to the change (``harness.specialists.doc_brief.request_bound``). A custom agent's
# record may lower its calls' bound (``custom_bound``), never raise it. This is not a
# configuration setting: the configuration is part of a run's saved definition,
# and a new field there would make every saved run read as changed.

from __future__ import annotations

import contextvars

BROWSER_ROLES = ("browser_acceptance", "visual_inspector")
# The catalog profile each browser role runs.
PROFILE_OF = {"browser_acceptance": "browser-acceptance", "visual_inspector": "visual-inspector"}
BROWSER_REQUESTS_DEFAULT = 120
BROWSER_REQUESTS_CAP = 400
# What a person added to this resumed run's calls ("Continue with N more"):
# set once by harness.cli._with_request_bound in the process that runs them.
_ADDED = 0
# (role, bound) for the call being made in this context, set around it by the
# code that makes it (harness.specialists.documentation.run_for_build).
CALL_BOUND: contextvars.ContextVar[tuple[str, int] | None] = contextvars.ContextVar(
    "haskap_call_request_bound", default=None)


# Sets what a person added to this process's calls (negative values become 0).
# Side effects: Sets the module global ``_ADDED``.
def set_added(n: int) -> None:
    global _ADDED
    _ADDED = max(0, int(n or 0))


# What a person added to this process's calls.
def added() -> int:
    return _ADDED


# A role's name, from a Role enum member or a string ("" for None).
def _role(role) -> str:
    return str(getattr(role, "value", role) or "")


# The browser role's catalog profile ``limits.requests_per_call``.
# Returns: The value, or None for a non-browser role, an unset value or a catalog
#   that cannot be read.
def _profile_bound(role: str) -> int | None:
    pid = PROFILE_OF.get(role)
    if not pid:
        return None
    try:
        from harness.catalog import catalog

        return catalog().profile(pid).limits.requests_per_call
    except Exception:  # noqa: BLE001 - no profile: the run's default applies
        return None


# A role's own bound per call, before anything a person added.
# Inputs: ``config`` is unused.
# Returns: The bound in ``CALL_BOUND`` when it names this role; a browser role's
#   bound (profile or default, capped); None for every other role.
def own(config, role) -> int | None:
    r = _role(role)
    given = CALL_BOUND.get()
    if given is not None and given[0] == r:
        return int(given[1])
    if r not in BROWSER_ROLES:
        return None
    return min(int(_profile_bound(r) or BROWSER_REQUESTS_DEFAULT), BROWSER_REQUESTS_CAP)


# The model requests one call of ``role`` may make, as the run applies it.
# Returns: ``own`` plus ``added()`` for a role with its own bound; otherwise
#   ``config.max_iterations_per_agent`` (which already includes what was added), or 0;
#   lowered, never raised, to a custom agent's own requests per call plus ``added()``
#   when the call is that agent's (``custom_bound``).
def for_role(config, role) -> int:
    mine = own(config, role)
    n = (int(getattr(config, "max_iterations_per_agent", 0) or 0) if mine is None
         else mine + added())
    cap = custom_bound(role)
    if cap is None:
        return n
    return min(n, cap + added()) if n > 0 else cap + added()


# The requests per call the custom agent making this call of ``role`` set for itself
# (harness.catalog.custom.limits_of, by the call's profile: chain.calling_profile).
# Returns: The bound, or None for a helper, a call that is no custom agent's, or one that
#   set none.
def custom_bound(role) -> int | None:
    r = _role(role)
    if not r or r == "helper":
        return None
    from harness.agents.chain import calling_profile

    pid = calling_profile(r)
    if not pid:
        return None
    from harness.catalog import custom

    got = (custom.limits_of(pid) or {}).get("requests_per_call")
    return int(got) if isinstance(got, int) and not isinstance(got, bool) and got > 0 else None


# Adds ``requests_per_call`` and ``requests_per_call_browser`` to a graph's agent,
# attempt and helper nodes.
# Inputs: ``recorded`` maps role to the bound its latest ``plan_call`` recorded,
#   used first; otherwise ``own``, or ``config.max_iterations_per_agent`` when
#   ``config`` is given. Nodes with no bound found are left unchanged.
# Returns: ``graph`` itself, changed in place.
def annotate(graph: dict, config=None, recorded: dict | None = None) -> dict:
    for n in graph.get("nodes") or []:
        role = str(n.get("role") or "")
        if n.get("kind") not in ("agent", "attempt", "helper") or not role:
            continue
        got = (recorded or {}).get(role)
        if got is None:
            mine = own(config, role)
            got = mine if mine is not None else (
                int(config.max_iterations_per_agent) if config is not None else None)
        if got:
            n["requests_per_call"] = int(got)
            n["requests_per_call_browser"] = role in BROWSER_ROLES
    return graph


__all__ = ("BROWSER_REQUESTS_CAP", "BROWSER_REQUESTS_DEFAULT", "BROWSER_ROLES", "added",
           "custom_bound", "for_role", "own", "set_added")
