# harness/research/search_switch.py
# Purpose: Changes a run's search connection on resume, by the person's explicit choice only.
# Used by: harness.cli, harness.ui.server, harness.record.resume_preview.

# Changes a resumed run's search connection, only on the person's explicit choice
# (harness.cli applies and records it; harness.ui.server checks it before a resume).
# What may be chosen (choices): the selectable search connections, other than the one in
# force, under the run's kept permissions (search_policy.for_run). A run whose permissions
# let no agent search offers nothing.
# Paid search (Kimi Platform) is eligible only when search_policy.paid_refusal passes for
# the run with it selected and Settings as saved now. Choosing it needs a fresh approved
# amount (check: approve_usd), above zero and within the run's API allowance; the amount
# is turned into a number of searches (amount divided by the price of one search,
# rounded down, at least one), and apply lowers the resumed run's search limit to that
# number. An approval the run was given before never covers it.
# The record (event): search_connection_changed with from, to, who, when, why and any
# approval, written by the caller on the resumed run. Earlier research records keep the
# connection they were made on; apply writes the new selection into the resumed run's
# definition, so later resumes read it from there. Nothing else in the run changes.

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EVENT = "search_connection_changed"
# Environment handed from the supervisor (which can read the connections) to
# the sandboxed resume: the decided switch, as JSON.
ENV = "HASKAP_SEARCH_SWITCH"
# Each agent's own subscription search, with the saved fallback (no single
# search connection selected for the run).
OWN = ""


# Returns the definition's "parameters" mapping, the mapping itself when it has none,
# or {} when definition is not a mapping.
def _params(definition: Mapping | None) -> Mapping:
    if not isinstance(definition, Mapping):
        return {}
    p = definition.get("parameters")
    return p if isinstance(p, Mapping) else definition


# Returns a connection's name for the record: "each agent's own subscription search"
# for "" (OWN), the route's name, or the id itself when the route cannot be read.
def _name(connection: str, rts: Mapping | None = None) -> str:
    from harness.research import routes

    if not connection:
        return "each agent's own subscription search"
    try:
        return routes.route_for(connection, rts).name
    except Exception:  # noqa: BLE001 - a record without a name keeps its id
        return connection


# Returns every search_connection_changed event recorded on this run and the runs it
# continues (harness.record.lineage), oldest first, each with its run_id. An unreadable
# audit.jsonl is skipped.
# Side effects: reads each run's audit.jsonl.
def history(run_dir: Path) -> list[dict]:
    from harness.record import lineage
    from harness.record.jsonl import read_jsonl

    run_dir = Path(run_dir)
    dirs = list(reversed(lineage.dirs(run_dir)))
    out: list[dict] = []
    for d in dirs:
        try:
            rows = list(read_jsonl(d / "audit.jsonl"))
        except Exception:  # noqa: BLE001, S112 - an unreadable run says nothing here
            continue
        out += [{**r, "run_id": r.get("run_id") or d.name} for r in rows if r.get("event") == EVENT]
    return out


# Returns the search connection the run's definition selects, as {connection, name}.
def in_force(definition: Mapping | None, rts: Mapping | None = None) -> dict:
    from harness.research import routes

    conn = routes.selection(_params(definition)).connection
    return {"connection": conn, "name": _name(conn, rts)}


# Says why no search connection may be chosen for this run.
# Returns: (the reason or "", the run's effective permissions as search_policy.Persisted,
#   or None when the run has no saved team or they cannot be read). Blocked when there is
#   no saved team, its search permissions cannot be read (search_policy.for_run raises:
#   nothing is switched), Settings' web search is off, search is off for the run, or no
#   agent may search.
def _blocked(definition: Mapping | None) -> tuple[str, Any]:
    from harness.research import routes, search_policy

    params = _params(definition)
    if not params:
        return "this run has no saved team, so its search connection cannot be changed", None
    try:
        pol = search_policy.for_run(definition if isinstance(definition, Mapping) else None)
    except Exception as exc:  # noqa: BLE001 - unreadable permissions switch nothing
        return (f"this run's search permissions could not be read ({type(exc).__name__}), "
                "so nothing is changed; resume it as it is"), None
    if pol is None:
        return "this run has no saved team, so its search connection cannot be changed", None
    if pol.mode == search_policy.DISABLE or routes.selection(params).off:
        return "web search was turned off for this run", pol
    if not any(e.get("search") for e in pol.agents.values()):
        return "no agent of this run may search (its permissions, kept when it started)", pol
    return "", pol


# Says why the paid route may not be chosen for this run: search_policy.paid_refusal for
# the run with Kimi Platform selected and Settings as saved now; "" when it may (a fresh
# approval is still needed, see check).
def _paid_ok(definition: Mapping | None) -> str:
    from harness.research import routes, search_policy
    from harness.runtime import search_settings

    params = {**dict(_params(definition)), "search_connection": routes.KIMI_PLATFORM}
    return search_policy.paid_refusal(params, settings=search_settings.saved())


# Lists what the person may choose when resuming.
# Returns: {current: {connection, name}, now: the search the resume would have in words
#   ("none" when the run's permissions let no search happen, else current's name),
#   blocked: why nothing may be chosen ("" when something may), choices: [{connection, name,
#   billing, billing_words, eligible, why, paid, max_cost_usd}]}. The current connection is
#   never listed; choices is empty when blocked.
# Side effects: reads the connection records (accounts.routes) when rts is None.
def choices(definition: Mapping | None, rts: Mapping | None = None) -> dict:
    from harness.research import routes

    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    cur = in_force(definition, rts)
    why, _pol = _blocked(definition)
    out: list[dict] = []
    if not why:
        paid_why = _paid_ok(definition)
        for conn, r in routes.routes(rts).items():
            if conn == cur["connection"]:
                continue
            paid = r.billing == routes.API
            reason = "" if r.selectable else (r.reason or "it cannot search now")
            if not reason and paid:
                reason = paid_why
            out.append({"connection": conn, "name": r.name, "billing": r.billing,
                        "billing_words": r.billing_words, "paid": paid,
                        "max_cost_usd": r.max_cost_usd, "eligible": not reason, "why": reason})
    # Blocked with the permissions read: Settings' or the run's search is off, or no
    # agent may search, so the resume searches nowhere.
    now = "none" if why and _pol is not None else cur["name"]
    return {"current": cur, "now": now, "blocked": why, "choices": out}


# Validates a switch to connection and builds the record of it.
# Inputs: by names who chose it; reason is cut to 300 characters; approve_usd is the
#   fresh approved amount for a paid route.
# Returns: (the switch dict, "") or (None, why it is refused). Refused when the run is
#   blocked, the connection is already in force, it is not a listed choice or not
#   eligible, or, for a paid route, the amount is missing, not a finite number above
#   zero, above the run's API allowance (chain.approved_allowance), or less than one
#   search's price. A paid switch carries approval {usd, searches, by}.
def check(definition: Mapping | None, connection: str, *, by: str, reason: str = "",
          approve_usd: float | None = None, origin_run_id: str = "",
          rts: Mapping | None = None) -> tuple[dict | None, str]:
    connection = str(connection or "").strip()
    view = choices(definition, rts)
    if view["blocked"]:
        return None, f"the search connection cannot be changed: {view['blocked']}"
    if connection == view["current"]["connection"]:
        return None, f"{view['current']['name']} is already this run's search connection"
    pick = next((c for c in view["choices"] if c["connection"] == connection), None)
    if pick is None:
        return None, f"{connection or 'that'} is not a search connection Haskap can use"
    if not pick["eligible"]:
        return None, f"{pick['name']} cannot be chosen: {pick['why']}"
    approval = None
    if pick["paid"]:
        try:
            usd = float(approve_usd) if approve_usd is not None else 0.0
        except (TypeError, ValueError):
            usd = 0.0
        if not usd > 0 or not math.isfinite(usd):
            return None, (f"{pick['name']} is paid per search: approve a spending cap for its "
                          "searches first (an earlier approval does not cover a new paid route)")
        from harness.agents import chain

        allowance = chain.approved_allowance(dict(_params(definition)))
        if usd > allowance:
            return None, (f"the cap of ${usd:.2f} is above the run's API allowance of "
                          f"${allowance:.2f}")
        n = int(usd // float(pick["max_cost_usd"] or 1)) if pick["max_cost_usd"] else 0
        if n < 1:
            return None, (f"a cap of ${usd:.2f} does not cover one search "
                          f"(${pick['max_cost_usd']:.3f} each)")
        approval = {"usd": round(usd, 4), "searches": n, "by": by}
    return {"from_connection": view["current"]["connection"], "from_name": view["current"]["name"],
            "to_connection": connection, "to_name": pick["name"], "by": by or "the command line",
            "reason": str(reason or "").strip()[:300], "at": datetime.now(UTC).isoformat(),
            "paid": bool(pick["paid"]), "approval": approval,
            "origin_run_id": origin_run_id}, ""


# Returns the definition a resumed run executes with the switch applied: search_connection
# set to the new connection and, for an approval, search_limit lowered to the approved
# number of searches. Without a switch, or for a definition without parameters, the
# definition as given.
def apply(definition: dict, switch: Mapping | None) -> dict:
    if not switch or not isinstance(definition, dict) \
            or not isinstance(definition.get("parameters"), Mapping):
        return definition
    from harness.research import routes

    params = dict(definition["parameters"])
    params["search_connection"] = str(switch.get("to_connection") or "")
    approval = switch.get("approval") or {}
    if approval.get("searches"):
        # The approved paid searches (a spending approval, kept): the run had no search
        # limit of its own, or a lower one.
        had = routes.search_limit(params)
        params["search_limit"] = int(approval["searches"]) if had is None \
            else min(had, int(approval["searches"]))
    return {**definition, "parameters": params}


# Returns the record of a switch as an events.SearchConnectionChanged event, with only the
# fields that are set.
def event(switch: Mapping):
    from harness.record import events

    return events.SearchConnectionChanged(**{k: switch.get(k) for k in (
        "from_connection", "from_name", "to_connection", "to_name", "by", "reason", "at", "paid",
        "approval", "origin_run_id") if switch.get(k) is not None})

