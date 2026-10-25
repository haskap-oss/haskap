# harness/workflow/connection_problems.py
# Purpose: Connection problems on the team page, said once per connection.
# Used by: harness.workflow.agents.
#
# When one connection is missing (no OpenAI key, a plan turned off), every
# agent with an entry on it would say so on its own card, and every agent that
# could not start would say it again as a team problem. group() folds them into
# one item per connection: what to do where the page offers it (Settings,
# Model providers) and which agents need it, those that cannot start without
# it named apart. Only connection problems are grouped; a model the role cannot
# use, a usage limit or a reviewer-independence conflict stays on its agent.

from __future__ import annotations

from harness import providers
from harness.providers.availability import NEEDS_CONNECTION

# What fixes each kind of connection problem, on the page that offers it.
_WHERE = "in Settings, Model providers"


# Returns: The one step that fixes a connection problem of this kind, as a
#   sentence naming where (for example "Add your OpenAI API key in Settings,
#   Model providers").
def action(route_id: str, kind: str) -> str:
    from harness.providers.availability import _route_name

    name = _route_name(route_id)
    a = providers.adapter(route_id)
    api = a is not None and a.route == providers.API
    if kind == "not_permitted":
        return f"Turn {name} back on {_WHERE}"
    if kind == "rejected":
        return (f"Replace your {name} key {_WHERE}; the provider refused it" if api
                else f"Sign in to {name} again {_WHERE}; the provider refused the sign-in")
    if kind == "expired":
        return f"Sign in to {name} again {_WHERE}"
    if kind == "not_installed":
        return f"Install what {name} needs {_WHERE}"
    if kind == "other_method":
        return f"Finish connecting {name} {_WHERE}"
    return f"Add your {name} key {_WHERE}" if api else f"Connect {name} {_WHERE}"


# Returns: True when a chain entry is unavailable only because of its
#   connection (its kind is in availability.NEEDS_CONNECTION).
def is_connection(entry: dict) -> bool:
    return not entry.get("available") and entry.get("kind") in NEEDS_CONNECTION


# Folds the team page's agent rows (team_view's agents: {id, name, chain:
# [{route, available, kind, ...}], blocked}) into one item per connection with
# a problem, in the order agents are shown.
# Returns: [{route, kind, message, anchor, needed_by: [names], cannot_start:
#   [names], agents: [ids]}]; cannot_start lists agents with no usable entry
#   whose every problem is a connection problem, and message says whether
#   this connection alone or another in their list would let them start.
def group(rows: list[dict]) -> list[dict]:
    by: dict[str, dict] = {}
    for r in rows:
        chain = r.get("chain") or []
        for e in chain:
            if not is_connection(e):
                continue
            g = by.setdefault(e["route"], {"route": e["route"], "kind": e["kind"],
                                           "anchor": f"#settings/providers/{e['route']}",
                                           "needed_by": [], "cannot_start": [], "agents": []})
            if r["id"] not in g["agents"]:
                g["agents"].append(r["id"])
                g["needed_by"].append(r.get("name") or r["id"])
        stuck = chain and not any(e.get("available") for e in chain) and all(
            is_connection(e) for e in chain)
        if stuck:
            routes = list(dict.fromkeys(e["route"] for e in chain))
            for rt in routes:
                by[rt]["cannot_start"].append(r.get("name") or r["id"])
                by[rt].setdefault("_alone", []).append(len(routes) == 1)
    out = []
    for g in by.values():
        msg = f"{action(g['route'], g['kind'])} (needed by: {', '.join(g['needed_by'])})."
        alone = g.pop("_alone", [])
        only = [n for n, a in zip(g["cannot_start"], alone, strict=True) if a]
        either = [n for n, a in zip(g["cannot_start"], alone, strict=True) if not a]
        if only:
            msg += f" {_and(only)} cannot start until this is done."
        if either:
            msg += (f" {_and(either)} cannot start until this or another connection in "
                    f"{'its' if len(either) == 1 else 'their'} list is fixed.")
        g["message"] = msg
        out.append(g)
    return out


# Returns: names joined as "a, b and c".
def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
