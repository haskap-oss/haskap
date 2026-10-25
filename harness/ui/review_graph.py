# harness/ui/review_graph.py
# Purpose: Draws the reviewable graph of the run the setup page would start, checked as Start checks it.
# Used by: harness.ui.server.
#
# The graph of the run a task's setup would start, for review before Start (the setup
# page's "View graph"). POST /api/plan/graph with {"review": true, "definition",
# "parameters", "session"}: the definition the setup page holds is checked here by
# UIState.workflow_check, the same call Start makes, and the graph is drawn from what
# that check resolves (graph_of), so it is the plan Start would hand to the run.
# "definition_sha256" is that definition's digest (harness.workflow.definition.sha256,
# recorded by the run as workflow_sha256); Start sends it back as reviewed_sha256 and
# UIState.start_run (and the run itself, through --reviewed-workflow-sha256) refuses a run
# whose resolved definition has another digest.
# Besides the plan graph's nodes and edges (run_graph.plan_graph), each agent's and
# helper's model chain as resolved (primary and backups, the entry it would begin on,
# and why an entry cannot be used now), what stops or changes the start on the agent it
# concerns, run-wide problems on the graph itself, and configured helpers that
# delegation leaves unused are drawn. A team whose parameters do not resolve is still
# drawn from its parameters, with its problems and no digest. Planned states only;
# nothing is sent to a provider, written or started.

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_AGENT_PATH = re.compile(r"^(?:parameters\.)?agents\.([^.]+)")


# Answers the setup page's review graph request.
# Inputs: state is the server's UIState (workflow_check, _workflow_config, config_path).
# Returns: (200, graph_of(...)) for the body's definition when it resolves, else for
#   its parameters when they resolve, else a draft drawn from the parameters with
#   startable=False; (400, error) for a malformed body or a check that raises OSError
#   or ValueError; (422, error) when a definition does not resolve and there are no
#   parameters, or the draft cannot be drawn.
def answer(state, body: Any) -> tuple[int, dict]:
    from harness.workflow import agents, v4
    from harness.workflow.definition import WorkflowError

    if not isinstance(body, dict):
        return 400, {"error": "expected an object"}
    sid = str(body.get("session") or "")
    definition = body.get("definition")
    params = body.get("parameters")
    if isinstance(definition, dict):
        mode = str(definition.get("mode") or "")
        try:
            checked = state.workflow_check(definition, mode, session_id=sid)
        except (OSError, ValueError) as exc:
            return 400, {"error": f"cannot check: {exc}"}
        if checked.get("definition"):
            return 200, graph_of(checked)
        if not isinstance(params, dict):
            return 422, {"error": "the team as set cannot be resolved",
                         "problems": checked.get("problems") or []}
    if not isinstance(params, dict):
        return 400, {"error": "give the resolved definition or the team's parameters"}
    # No resolved definition: the parameters as the setup page resolves them.
    try:
        checked = state.workflow_check(None, "", parameters=params, version=v4.VERSION,
                                       session_id=sid)
    except (OSError, ValueError) as exc:
        return 400, {"error": f"cannot check: {exc}"}
    if checked.get("definition"):
        return 200, graph_of(checked)
    # It does not resolve: drawn from its parameters, with what stops it, and
    # no digest (there is nothing Start could run).
    try:
        cfg = state._workflow_config("")
        derived = agents.derive(params) if agents.uses_agents(params) else params
        draft = v4.canonical(derived, cfg, state.config_path)
    except (WorkflowError, ValueError, KeyError, TypeError) as exc:
        return 422, {"error": f"the team as set cannot be drawn: {exc}",
                     "problems": checked.get("problems") or []}
    return 200, graph_of({**checked, "definition": draft}, startable=False)


# Builds the review graph of a UIState.workflow_check answer (its resolved
# "definition", "team" view and "problems"); the one function the setup page's graph
# comes from.
# Inputs: startable=False marks a draft drawn from parameters that do not resolve.
# Returns: run_graph.plan_graph's graph with request bounds, each agent node's "chain",
#   "web_search" (from the kept search policy) and "preflight" items, unused helpers
#   moved from the nodes to "available", a "review" block ("definition_sha256" empty
#   for a draft, "startable" the check's ok unless a draft, "resolved", "problems",
#   "blocked", ...), run fields marking a planned preview, and "version", a digest of
#   the graph.
def graph_of(checked: dict, *, startable: bool | None = None) -> dict:
    from harness.ui import run_graph
    from harness.workflow import definition as wf

    definition = checked["definition"]
    team = checked.get("team") or None
    problems = [p for p in checked.get("problems") or [] if isinstance(p, dict)]
    ok = bool(checked.get("ok")) if startable is None else bool(startable and checked.get("ok"))
    resolved = startable is not False
    g = run_graph.plan_graph(definition, team)
    # Each agent's requests per call (a browser role's own bound).
    from harness.subscription import request_bounds

    request_bounds.annotate(g)
    params = definition.get("parameters") or {}
    agents_view = {a["id"]: a for a in (team or {}).get("agents") or [] if a.get("id")}
    nodes = {n["id"]: n for n in g["nodes"]}

    # Configured helpers that never run in this plan (delegation off): set
    # apart, with why, not drawn as planned work.
    unused = []
    for nid, n in list(nodes.items()):
        a = agents_view.get(n.get("agent") or "")
        if n["kind"] == "helper" and a is not None and a.get("runs") is False:
            unused.append({"id": nid, "label": n["label"], "parent": n.get("parent"),
                           "model": n.get("planned_model") or {},
                           "why": "Delegation is off for this run, so no lead can ask it."})
            del nodes[nid]
    if unused:
        gone = {u["id"] for u in unused}
        g["nodes"] = [n for n in g["nodes"] if n["id"] not in gone]
        g["edges"] = [e for e in g["edges"] if e["from"] not in gone and e["to"] not in gone]

    # What each agent would run on, in order, as resolved now.
    for n in g["nodes"]:
        a = agents_view.get(n.get("agent") or "")
        if a is None:
            continue
        begins = (a.get("effective") or {}).get("index")
        if begins is None:
            begins = next((i for i, c in enumerate(a.get("chain") or []) if c.get("available")),
                          None)
        n["chain"] = [{
            "position": "Primary" if i == 0 else f"Backup {i}",
            "model": {"ref": c.get("model", ""), "name": c.get("name") or c.get("model", "")},
            "connection": {"id": c.get("route", ""), "name": c.get("route_name") or c.get("route", ""),
                           "kind": c.get("route_kind", "")},
            "available": bool(c.get("available")), "state": c.get("state", ""),
            "reason": c.get("reason", ""), "begins": i == begins,
        } for i, c in enumerate(a.get("chain") or [])]

    # Who may search the web, as the run keeps it (harness.research.search_policy).
    # The same words as the agent cards (harness.ui.search_permission).
    from harness.ui import search_permission

    kept = (params.get("search_policy") or {}).get("agents") \
        if isinstance(params.get("search_policy"), dict) else None
    for n in g["nodes"]:
        e = (kept or {}).get(n.get("agent") or "")
        if isinstance(e, dict) and e.get("capable", True):
            perm = search_permission.of(e)
            n["web_search"] = {"search": bool(e.get("search")), "fetch": bool(e.get("fetch")),
                               "reason": e.get("reason", ""), "state": perm["state"],
                               "line": perm["line"]}

    # What stops the start, or changes it, on the agent it concerns.
    run_level: list[dict] = []

    # Adds a preflight item to agent aid's node, once per message.
    # Returns: False when the plan has no node for that agent, else True.
    def add(aid: str, tone: str, message: str, kind: str) -> bool:
        n = nodes.get(f"agent:{aid}")
        if n is None:
            return False
        items = n.setdefault("preflight", [])
        if message and not any(x["message"] == message for x in items):
            items.append({"tone": tone, "message": message, "kind": kind})
        return True

    for p in problems:
        m = _AGENT_PATH.match(str(p.get("path") or ""))
        kind = "independence" if "independent" in str(p.get("message") or "") \
            or "shares a model family" in str(p.get("message") or "") else (
            p.get("code") or "invalid")
        if not (m and add(m.group(1), "err", _sentence(p.get("message")), kind)):
            run_level.append({"message": _sentence(p.get("message")), "code": p.get("code") or ""})
    # Tells whether agent aid's node already has an error preflight item.
    def said(aid: str) -> bool:
        return any(x["tone"] == "err" for x in (nodes.get(f"agent:{aid}") or {}).get(
            "preflight") or [])

    for aid, a in agents_view.items():
        # The team view's own words, where no problem above said it already.
        if a.get("blocked") and not said(aid):
            add(aid, "err", _sentence((a["blocked"] or {}).get("message")), "unavailable")
        if not (a.get("chain") or []) and a.get("runs") is not False and not said(aid):
            add(aid, "err", f"{a.get('name') or aid} has no model yet.", "not_configured")
    for note in (team or {}).get("notes") or []:
        aid = str(note.get("agent") or "")
        if aid and note.get("message"):
            add(aid, "warn", _sentence(note["message"]),
                "backup" if note.get("begins_on") else "note")
    for n in g["nodes"]:
        items = n.get("preflight") or []
        if not items:
            continue
        n["blocked_start"] = any(x["tone"] == "err" for x in items)
        # The tab on the card: what it is, in two or three words.
        n["preflight_tab"] = ("Cannot start" if n["blocked_start"] else
                              "Begins on a backup" if any(x["kind"] == "backup" for x in items)
                              else "See details")

    stack = definition.get("stack") or {}
    digest = wf.sha256(definition) if resolved else ""
    deleg = params.get("delegation") if isinstance(params.get("delegation"), dict) else {}
    g["available"] = [*(g.get("available") or []), *unused]
    g["review"] = {
        "definition_sha256": digest,
        "plan_sha256": stack.get("plan_sha256", ""),
        "version": definition.get("version"),
        "startable": ok,
        "resolved": resolved,
        "stack": [c["name"] for c in (g.get("stack") or {}).get("components") or []],
        # The stages one after another, as the plan runs them.
        "order": [r["label"] for r in g.get("rows") or []],
        "max_rounds": params.get("max_rounds"),
        "delegation": {k: deleg.get(k) for k in ("enabled", "max_depth", "max_children",
                                                  "concurrency") if k in deleg},
        "problems": run_level,
        "blocked": [n["id"] for n in g["nodes"] if n.get("blocked_start")],
    }
    run = g.setdefault("run", {})
    run.update({"label": "Planned", "status": "planned", "phase": "planned", "preview": True,
                "running": False})
    g.pop("version", None)
    g["version"] = hashlib.sha256(json.dumps(g, sort_keys=True, default=str)
                                  .encode()).hexdigest()[:20]
    return g


# Returns text with a capital first letter and a final stop ("" for none).
def _sentence(text: Any) -> str:
    t = str(text or "").strip()
    if not t:
        return ""
    t = t[0].upper() + t[1:]
    return t if t.endswith((".", "!", "?")) else t + "."
