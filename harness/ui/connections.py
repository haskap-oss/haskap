# harness/ui/connections.py
# Purpose: Groups the connections a run's agents are on now and have used, from the run's recorded events.
# Used by: harness.ui.reader.
#
# connections(raw, params, live=...) answers two questions for the run page from the
# run's audit events only:
# "now": the connection each agent working right now is on (a live run only). An
# agent's connection is the last one its own records name: the call it dispatched
# (call_dispatched), the call it finished (plan_call), the entry its chain switched it
# to (chain_transition with outcome switched), or, before any of those, the entry the
# run resolved for it to begin on (resolved_routes, begins). A helper's is its latest
# delegation_routed until delegation_finished.
# "used": every connection some agent's call went through, with who used it.
# Both are grouped by connection, so a header names each connection once. Nothing here
# reads a plan's usage or the usage policy. Events that are not dicts and fields of the
# wrong type are ignored.

from __future__ import annotations

from typing import Any

# A role as its agent profile names it, for records that name only the role.
ROLE_PROFILE = {"rnd_compare": "research", "test_engineer": "test-engineer", "builder": "builder",
                "security_reviewer": "reviewer-security",
                "architecture_reviewer": "reviewer-architecture", "synthesizer": "coordinator",
                "dependency_check": "dependency-check", "escalation": "escalation",
                "planner": "planner", "spec": "spec", "browser_acceptance": "browser-acceptance",
                "visual_inspector": "visual-inspector",
                "evaluator": "evaluator", "documentation": "documentation"}


# Returns x when it is a string, else "".
def _s(x: Any) -> str:
    return x if isinstance(x, str) else ""


# Returns the route kind of the provider adapter for route, or "" when none is registered.
def _kind(route: str) -> str:
    from harness import providers

    a = providers.adapter(route)
    return a.route if a is not None else ""


# Returns the display name of the provider adapter for route, or route itself when none.
def _route_name(route: str) -> str:
    from harness import providers

    a = providers.adapter(route)
    return a.name if a is not None else route


# Returns the display name of the agent profile with id profile, or "" when unknown.
def _profile_name(profile: str) -> str:
    from harness.runtime.agent_profiles import BY_ID

    d = BY_ID.get(profile)
    return d.name if d is not None else ""


# Groups the connections a run's agents are on now and have used.
# Inputs: raw is the run's audit events in order; params the run's parameters, whose
#   "agents" map gives each agent's profile and so its display name; "now" is filled
#   only when live is true.
# Returns: {"now": [group], "used": [group]}; a group is {"route", "route_name", "kind",
#   "models", "agents"} with agents by display name in first-seen order.
def connections(raw: list[dict], params: dict | None = None, *, live: bool = False) -> dict:
    agents_def = (params or {}).get("agents") if isinstance((params or {}).get("agents"), dict) else {}

    # Returns an agent's display name: its profile's name (from the profile given, the
    # run's agents map, or the role's default profile), else the role in words, else the id.
    def name_of(agent_id: str, role: str, profile: str = "") -> str:
        a = agents_def.get(agent_id) if agent_id else None
        prof = profile or (a.get("profile") if isinstance(a, dict) else "") or ""
        return (_profile_name(prof) or _profile_name(ROLE_PROFILE.get(role, ""))
                or (" ".join(role.split("_")).capitalize() if role else agent_id))

    begins: dict[str, dict] = {}            # agent id -> the entry it begins on
    begins_by_role: dict[str, list[dict]] = {}
    current: dict[tuple, dict] = {}         # (role, builder_id, candidate_id) -> entry
    open_roles: dict[tuple, str] = {}
    helpers_now: dict[str, dict] = {}
    used: list[dict] = []

    # Appends one use of route by who to the "used" rows (ignored when route is empty).
    def note_used(route: str, model: str, who: str) -> None:
        if route:
            used.append({"route": route, "model": model, "name": who})

    for e in raw if isinstance(raw, list) else []:
        if not isinstance(e, dict):
            continue
        ev = e.get("event")
        ident = (_s(e.get("role")), _s(e.get("builder_id")), _s(e.get("candidate_id")))
        if ev == "resolved_routes":
            routes = e.get("routes")
            for r in routes if isinstance(routes, list) else []:
                if isinstance(r, dict) and r.get("begins"):
                    begins[_s(r.get("agent"))] = r
                    begins_by_role.setdefault(_s(r.get("role")), []).append(r)
        elif ev == "role_started":
            open_roles[ident] = _s(e.get("ts"))
        elif ev == "role_ended":
            open_roles.pop(ident, None)
            current.pop(ident, None)
        elif ev in ("call_dispatched", "plan_call"):
            route = _s(e.get("route"))
            if route:
                current[ident] = {"route": route, "model": _s(e.get("model")),
                                  "agent_id": _s(e.get("agent_id"))}
                note_used(route, _s(e.get("model")), name_of(_s(e.get("agent_id")), ident[0]))
        elif ev == "chain_transition" and e.get("outcome") == "switched":
            route = _s(e.get("to_route"))
            current[ident] = {"route": route, "model": _s(e.get("to_model")),
                              "agent_id": _s(e.get("agent_id"))}
            # The call moved on to it: it is used from here.
            note_used(route, _s(e.get("to_model")), name_of(_s(e.get("agent_id")), ident[0]))
        elif ev == "delegation_routed":
            node = _s(e.get("node_id"))
            who = name_of(_s(e.get("agent")), "helper")
            helpers_now[node] = {"route": _s(e.get("route")), "model": _s(e.get("model")),
                                 "name": who}
            note_used(_s(e.get("route")), _s(e.get("model")), who)
        elif ev == "delegation_finished":
            helpers_now.pop(_s(e.get("node_id")), None)

    now: list[dict] = []
    if live:
        for ident in open_roles:
            role, builder_id, _ = ident
            cur = current.get(ident)
            if cur is None:
                rows = begins_by_role.get(role) or []
                row = next((r for r in rows if builder_id and _s(r.get("slot")) == builder_id),
                           rows[0] if rows else None)
                if row is None:
                    continue
                cur = {"route": _s(row.get("route")), "model": _s(row.get("model")),
                       "agent_id": _s(row.get("agent"))}
            agent_id = cur.get("agent_id") or ""
            if not agent_id:
                row = next((r for r in begins_by_role.get(role) or []), None)
                agent_id = _s((row or {}).get("agent"))
            now.append({"route": cur["route"], "model": cur["model"],
                        "name": name_of(agent_id, role)})
        now += [dict(h) for h in helpers_now.values()]
    return {"now": _grouped(now), "used": _grouped(used)}


# Returns rows grouped by route in first-seen order (rows without a route are dropped),
# each group with its distinct models and agent names.
def _grouped(rows: list[dict]) -> list[dict]:
    out: dict[str, dict] = {}
    for r in rows:
        route = r.get("route") or ""
        if not route:
            continue
        g = out.setdefault(route, {"route": route, "route_name": _route_name(route),
                                   "kind": _kind(route), "models": [], "agents": []})
        if r.get("model") and r["model"] not in g["models"]:
            g["models"].append(r["model"])
        if r.get("name") and r["name"] not in g["agents"]:
            g["agents"].append(r["name"])
    return list(out.values())
