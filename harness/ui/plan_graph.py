# harness/ui/plan_graph.py
# Purpose: The graph a Haskap plan's workflow is drawn as (page/graph.js draws it): one card for each
#   step (what it does, who does it and how long it should take), and "flow", the order they stand in:
#   one after another, at the same time, inside a step that leads the work, and an entry's own steps, for
#   its card to be opened to in place. Everything else a
#   step says is in the panel its card opens: the entry's version and licence, its own steps, what it
#   takes, where it goes back to and how many times at most. A step given items from the person's
#   Library names each in its Takes ("report.pdf from your Library"; harness.record.library_inputs).
#   A step done by one of the person's saved agents names it; one deleted, turned off or without the
#   version it pins says "Your agent · missing", blocked, with why (harness.host.saved_agents.problem).
#   A step two agents try at the same time (harness.host.race) is a step with work inside it: its card says
#   that two agents try it, its two attempts stand side by side in it, each with its agent and model (and
#   the team it leads), and in a run whose work went on and which is kept ("races": harness.ui.race_view).
#   In a run, what was sent back, and in which round each step is.
# Used by: harness.ui.plan_runs, harness.ui.agents_page, harness.ui.saved_workflow_routes (a
#   workflow's "graph"), harness.ui.host_runs (a run's, live; routes_of, its routes),
#   harness.haskap_agents.workflow_recipes (routes_of), tests/ui/test_plan_graph.py,
#   tests/ui/test_graph_overlaps_ui.py.
#
# The graph: {"run_id", "version", "run", "nodes", "flow", "sent_back"}.
#   A node: {"id" ("wf:<step>"; wf:uses, wf:out), "kind" (agent | check | human | io), "label", "who",
#     "state", "seconds" (expected; None unknown), "machine" (its name when it is not this PC or its
#     route's), "round" (2 and on: this step works again), "line" (more on what it is, in its panel),
#     "assignment", "credit", "own" ([{"id", "label", "line", "state"}], the entry's own steps), "inside"
#     ({"nodes", "flow"}: those steps as harness.entries.entry_graph draws them, for an entry with several;
#     a node's id "own:<id of its own>", its state in "own"),
#     "takes", "stops", "goes_back" ([{"to", "words"}]), "only" (when it runs, for a step that does not always), "saved_agent",
#     "race" (of a step two agents try: {"words" (why one's work went on)}), "attempt" (of one of its two
#     attempts: harness.ui.race_view.of_run's, with "step", "visit" and "decided"), "mark" (a short word on
#     how it did), "won" (once one went on: whether this one did)}.
#   The flow is a list of: {"card": node id}; {"fork": node id, "parts", "join" (whether its card says
#     something: the routes' work is being brought together, or could not be)}; {"lead": node id, "parts"}
#     (a card with work inside it; "how": "uses" where they are its tools, not a team it leads). A part:
#     {"id", "label", "machine", "state", "flow"}.
#   "sent_back": [{"from", "to"}] (node ids), what a run did go back, the latest last.

from __future__ import annotations

import hashlib
import json

from harness.ui.words import tr, tr_n

# The outcomes that are the usual way on: a step reached only by others runs on a condition.
USUAL = ("completed", "passed", "accept")


# Returns: The outcome ``x`` of a move as its words say it on the graph (x itself when unknown).
def _when(x: str) -> str:
    return {"completed": "", "passed": tr("If it passes"), "failed": tr("If it fails"),
            "accept": tr("If you accept"), "revise": tr("If you ask for changes"),
            "reject": tr("If you reject"), "stopped": tr("If it is stopped"),
            "cannot_verify": tr("If it cannot be checked")}.get(x, x)


# Returns: The task's reasons to stop (its kill criteria) behind person node ``n``'s question when
#   it is a planned task's ("Is this what you asked for? Stop if: ..."): the workflow's check node's
#   own list, else the question's, split where the plan joined them; [] for any other question.
def _stops(wf: dict, n: dict) -> list[str]:
    import re

    m = re.fullmatch(r"Is this what you asked for\? Stop if: (.+)\.", str(n.get("question") or ""),
                     re.DOTALL)
    if not m:
        return []
    for x in wf.get("nodes") or []:
        if x.get("type") == "check" and x.get("kill_criteria"):
            return [str(k) for k in x["kill_criteria"]]
    return [k.strip() for k in m.group(1).split("; ") if k.strip()]


# Returns: The ids of workflow ``wf``'s nodes in the order they run (harness.host.workflow
#   .in_order), its ends left out.
def _order(wf: dict) -> list[str]:
    from harness.host import workflow as hw

    ends = {n["id"] for n in wf.get("nodes") or [] if n.get("type") == "end"}
    return [i for i in hw.in_order(wf) if i not in ends]


# Returns: The routes of workflow ``wf``, and the members of the teams its agents lead, outermost
#   first: [{"id" ("rt:<node>/<route>"), "node", "route", "label", "machine", "depth" (0 for one in
#   no other), "lead" (whether ``node`` is an agent that leads it), "nodes" (the ids of its steps,
#   those of the routes nested in it too)}]; [] for a workflow that does not parse.
def routes_of(wf: dict) -> list[dict]:
    from harness.host import workflow as hw

    if not any(n.get("type") == "routes" or n.get("team") for n in wf.get("nodes") or []):
        return []
    try:
        parsed = hw.HostWorkflow.model_validate(wf)
    except ValueError:
        return []
    under = hw.routes_of(parsed)
    out = []
    for n in parsed.nodes:
        for r in hw.parts_of(n):
            out.append({"id": f"rt:{n.id}/{r.id}", "node": n.id, "route": r.id,
                        "label": r.title or r.id, "machine": r.machine or "",
                        "depth": len(under.get(n.id, ())), "lead": n.type == "agent",
                        "nodes": hw.route_nodes(parsed, r.start)})
    return sorted(out, key=lambda r: r["depth"])


# Returns: Machine ``machine`` as a step or a route names it: its label in Settings, Machines; ""
#   for this PC and for none named.
def _machine_label(machine: str) -> str:
    if machine in ("", "local"):
        return ""
    from harness.machines import registry

    try:
        return str(registry.get(machine).get("label") or machine)
    except registry.MachineError:
        return machine


# Returns: Where a route stands from its steps' ``states`` alone (a planned workflow's, or a run
#   whose record names no route yet).
def _route_state(route: dict, states: dict) -> str:
    mine = [states[n] for n in route["nodes"] if n in states]
    for s in ("failed", "waiting", "working", "paused", "stopped"):
        if s in mine:
            return s
    if mine and len(mine) == len(route["nodes"]):
        return "completed"
    return "working" if mine else "planned"


# Returns: The words on a move of the workflow: its outcomes in words, and how many times at
#   most when it is bounded.
def _words(e: dict) -> str:
    whens = [w for w in (_when(x) for x in e.get("when") or []) if w]
    text = whens[0] if whens else ""
    for w in whens[1:]:
        text = tr("{first} or {then}", first=text, then=w)
    if e.get("max"):
        text = tr_n(e["max"], "{when}, at most {n} time", "{when}, at most {n} times", when=text) \
            if text else tr_n(e["max"], "at most {n} time", "at most {n} times")
    return text


# Returns: The entry's own graph object for entry point ``point`` (harness.entries.entry_graph),
#   or None when it has none drawn.
def _entry_graph(entry: str, point: str):
    from harness.entries import entry_graph, registry

    e = registry.get(entry)
    if e is None or e.manifest.graph is None:
        return None, e
    try:
        return entry_graph.graph_object(e.manifest, point or ""), e
    except KeyError:
        return None, e


# Returns: The card fields of a step done by the person's saved agent ``ref`` ({"id", "version",
#   "name"}) in node ``n``: what it does, and the agent; for one a step cannot use now
#   (harness.host.saved_agents.problem: deleted, that version gone, turned off), "Your agent ·
#   missing", the blocked state and why, in the person's words.
def _saved_agent_card(ref: dict, n: dict) -> dict:
    from harness.host import saved_agents

    name = str(ref.get("name") or n.get("label") or tr("Your agent"))
    version = int(ref.get("version") or 0)
    why = saved_agents.problem(str(ref.get("id") or ""), version, name)
    title = str(n.get("title") or "")
    out = {"label": title or name, "who": name if title else tr("Your agent"),
           "line": tr("Your agent, version {n}", n=version) if version else tr("Your agent"),
           "saved_agent": {"id": str(ref.get("id") or ""), "version": version, "name": name,
                           **({"missing": why} if why else {})}}
    if why:
        out.update(who=tr("Your agent · missing"), state="blocked", detail=why, result=tr("Missing"))
    return out


# Returns: The card fields of entry step ``n``: what it makes and which entry does it, its credit
#   (version, licence) and its own steps, those of a finished step finished.
def _entry_card(n: dict, state: str) -> dict:
    from harness.entries import areas

    g, e = _entry_graph(n["entry"], n.get("entry_point") or "")
    name = e.manifest.name if e is not None else str(n["entry"])
    out = {"label": str(n.get("title") or "") or name, "who": name}
    if e is not None:
        c = e.manifest
        out["credit"] = " · ".join(x for x in (
            c.upstream.tag or c.upstream.commit[:12], areas.licence_line(c) if c.upstream.licence else "",
            tr("checks{#what the entry's step does}") if n.get("check") else tr("run unmodified")) if x)
    if g is not None:
        own = [x for x in g["nodes"] if not x["id"].startswith("haskap:")]
        out["own"] = [{"id": x["id"].removeprefix("own:"), "label": x["label"], "line": x["who"] or x["line"],
                       "state": "completed" if state == "completed" else "planned"} for x in own]
        if len(own) > 1:
            keep = ("id", "kind", "label", "who", "line", "assignment", "repeats", "only", "condition", "goes_back")
            out["inside"] = {"nodes": [{k: x[k] for k in keep if x.get(k)} for x in own],
                             "flow": [it for it in g["flow"] if not str(it.get("card")).startswith("haskap:")]}
    return out


# Returns: The card fields of node ``n`` of workflow ``wf`` in ``state``.
def _card_of(wf: dict, n: dict, state: str) -> dict:
    from harness.record import library_inputs
    from harness.ui import go_back, host_runs

    kind, mine = n.get("type"), n.get("saved_agent")
    out = {"kind": "agent", "label": go_back.name_of(n, wf), "who": host_runs._does(n), "state": state}
    if kind == "agent" and isinstance(mine, dict):
        out |= _saved_agent_card(mine, n)
    elif kind == "entry" and n.get("entry"):
        out |= _entry_card(n, state)
    elif kind == "extracted":
        out["line"] = tr("{entry}'s agent {agent}", entry=out["who"], agent=n.get("agent"))
    elif kind == "check":
        out |= {"kind": "check", "label": tr("Results checked"), "who": "",
                "line": tr("Haskap's checks of what the steps made")}
    elif kind == "routes":
        out |= {"kind": "check", "label": tr("Work brought together"), "who": "",
                "line": tr("One route after another")}
    elif kind == "person":
        # A planned task's decision asks the question alone; its reasons to stop are a list in the
        # side panel (graph.js), not one run-on line.
        stops = _stops(wf, n)
        out |= {"kind": "human", "label": tr("Your decision"), "who": "",
                "line": tr("Is this what you asked for?") if stops
                else host_runs.question_words(n.get("question") or ""), **({"stops": stops} if stops else {})}
    if n.get("team"):
        out["who"] = tr("{agent} leads a team of {n}", n=len(n["team"]), agent=host_runs.leader_name(n))
    if out["who"] == out["label"]:
        out["who"] = ""
    if n.get("task"):
        out["assignment"] = n["task"]
    if n.get("library"):
        out["takes"] = library_inputs.takes_words(n["library"])
    return out


# Returns: The card fields of step ``n`` that two agents try at the same time, in ``state``, by what came of
#   its race in a run (``race``: harness.ui.race_view.of_run's; None before it starts).
def _raced_card(wf: dict, n: dict, state: str, race: dict | None) -> dict:
    from harness.ui import go_back

    out = _card_of(wf, n, state)
    return {**{k: out[k] for k in ("assignment", "takes") if k in out}, "kind": "agent",
            "label": go_back.name_of(n, wf), "state": state,
            "who": race["said"] if race else tr("Two agents try it"), "race": {"words": (race or {}).get("words", "")}}


# Returns: The card fields of the two attempts at step ``n``, tried on ``model``, by its ``race`` as _raced_card
#   has it: {node id: fields}, over those its node ``nodes`` gives it. ``put`` is the machine the step is on.
def _attempt_cards(n: dict, race: dict | None, model: str, put: str, nodes: dict[str, dict]) -> dict[str, dict]:
    from harness.host import workflow as hw
    from harness.ui import race_view, step_details

    nid, out = str(n["id"]), {}
    tries = (race or {}).get("attempts") or [
        {**x, "id": t, "node": hw.attempt_id(nid, t), "state": "planned"}
        for t, x in zip(hw.TRIES, race_view.planned(n, model), strict=True)]
    decided = bool(race) and race["state"] == "decided"
    # (The same agent twice on the same model: numbered, as their names are; on a model not known yet: said.)
    same = len({a["name"] for a in tries}) == 1
    twins = not same and len({(a["agent"], a.get("model")) for a in tries}) == 1
    for k, a in enumerate(tries):
        who = a.get("model") or (a["name"] if a["name"] != a["agent"] else tr("Another model") if same and k else "")
        team = (nodes.get(a["node"]) or {}).get("team")
        if team:
            who = tr("{agent} leads a team of {n}", n=len(team), agent=who or a["agent"])
        own = str((nodes.get(a["node"]) or {}).get("machine") or "")
        out[a["node"]] = {
            "label": f"{a['agent']} {k + 1}" if twins else a["agent"], "who": who, "state": a["state"], "detail": a.get("detail") or "",
            **({"machine": step_details.machine_name(own)} if own and own != put and n["race"].get("machine") else {}),
            **({"mark": a["line"]} if a.get("line") and a["state"] in ("completed", "skipped") else {}),
            **({"won": a["won"]} if decided and race["winner"] else {}),
            "attempt": {**{x: a.get(x) for x in ("id", "name", "take", "patch", "checks", "files", "more_files")},
                        "step": nid, "visit": (race or {}).get("visit") or 0, "decided": decided}}
    return out


# Returns: {node id: its place} in the order the steps of workflow ``wf`` run; a routes node's is just
#   before its routes' first step, which a move to it goes to.
def _places(wf: dict, routes: list[dict]) -> dict[str, float]:
    at = {n: float(i) for i, n in enumerate(_order(wf))}
    for r in reversed(routes):
        if not r["lead"]:
            at[r["node"]] = min([at.get(r["node"], 0.0), *(at[n] - 0.5 for n in r["nodes"] if n in at)])
    return at


# Returns: Each move of workflow ``wf`` that goes back to an earlier step, as its data has it.
def _back_moves(wf: dict, routes: list[dict]) -> list[dict]:
    at = _places(wf, routes)
    return [e for e in wf.get("edges") or [] if e.get("from") in at and e.get("to") in at
            and at[e["to"]] <= at[e["from"]]]


# Returns: ([{"from", "to"}] (step ids), what the run with records ``rows`` of workflow ``wf`` sent back, the
#   latest last; the ids of the steps it is to do again and has not begun again yet).
def sent_back(wf: dict, rows: list[dict]) -> tuple[list[dict], set[str]]:
    routes = routes_of(wf)
    moves, at = _back_moves(wf, routes), _places(wf, routes)
    homes = {k: {r["id"] for r in routes if k in r["nodes"]} for k in at}
    out: list[dict] = []
    again: set[str] = set()
    for r in rows if moves else ():
        node = str(r.get("state" if r.get("event") == "adapter_started" else "node") or "")
        again.discard(node)
        if r.get("event") != "host_step":
            continue
        e = next((e for e in moves if e["from"] == node
                  and str(r.get("outcome")) in (e.get("when") or ["completed"])), None)
        step = {"from": node, "to": str(e["to"])} if e else None
        # (Past its most times, the move is not taken.)
        if step is None or (e.get("max") and out.count(step) >= e["max"]):
            continue
        out.append(step)
        # (Asked for inside a route, the routes beside it go on.)
        again |= {k for k in at if at[step["to"]] <= at[k] <= at[node] and homes[node] <= homes[k]}
    return out, again


# Returns: The graph of host workflow ``wf`` (haskap-host/1, as data) for graph.js (see the header),
#   planned; ``states`` ({node id: state}, a live run's) are its steps', ``route_states`` ({(routes
#   node id, route id): state}) its routes', and ``seconds`` ({node id: seconds}) how long each step should
#   take, by default what Haskap knows of them without your past runs; ``modifiers`` (the plan's or the
#   run's: [{"kind", "step", "settings"}]) put a step on a machine; ``races`` (harness.ui.race_view.of_run)
#   is what came of its steps two agents try, and ``model`` the model steps with none of their own run on.
def of_workflow(wf: dict, states: dict | None = None, route_states: dict | None = None,
                seconds: dict | None = None, modifiers: list[dict] | None = None,
                races: dict | None = None, model: str = "") -> dict:
    from harness.host import workflow as hw

    states = states or {}
    put = {m.get("step"): str((m.get("settings") or {}).get("machine") or "")
           for m in modifiers or [] if m.get("kind") == "machine"}
    if seconds is None:
        from harness.host import step_time

        known = step_time.of_workflow(wf, None) or {}
        seconds = {k: v["seconds"] for k, v in (known.get("steps") or {}).items()}
    # (Each step two agents try with its two attempts inside it.)
    wf, raced = hw.opened(wf)
    routes = routes_of(wf)
    # The innermost route each step is in ("" for the workflow's own flow), and its machine.
    home = {n: r["id"] for r in routes for n in r["nodes"]}
    machine = {n: r["machine"] for r in routes for n in r["nodes"] if r["machine"]}
    byid = {n["id"]: n for n in wf.get("nodes") or []}
    ordered = _order(wf)
    tries: dict[str, dict] = {}
    for nid, n in raced.items():
        tries |= _attempt_cards(n, (races or {}).get(nid), model, put.get(nid) or str(n.get("machine") or ""), byid)
    nodes = [{"id": "wf:uses", "kind": "io", "label": tr("Your request"), "line": tr("From your conversation"),
              "state": "completed" if states else "planned"}]
    into: dict[str, list[dict]] = {}
    for e in wf.get("edges") or []:
        into.setdefault(str(e.get("to")), []).append(e)
    back = _back_moves(wf, routes)
    for nid in ordered:
        n, state = raced.get(nid) or byid[nid], states.get(nid, "planned")
        card = {"id": "wf:" + nid, "seconds": seconds.get(nid),
                **(_raced_card(wf, n, state, (races or {}).get(nid)) if nid in raced else _card_of(wf, n, state))}
        if nid in tries:
            # (Its saved agent's own words stay when it cannot be used.)
            gone = {k: card[k] for k in ("who", "state", "detail")} if (card.get("saved_agent") or {}).get("missing") else {}
            card |= tries[nid] | gone
        mine = "" if nid in tries else put.get(nid) or str(n.get("machine") or "")
        if mine and mine != machine.get(nid, ""):
            card["machine"] = _machine_label(mine)
        goes = [{"to": "wf:" + str(e["to"]), "words": _words(e)} for e in back if e["from"] == nid]
        if goes:
            card["goes_back"] = goes
        on = [e for e in into.get(nid, []) if e not in back]
        if on and all(e.get("when") and not set(e["when"]) & set(USUAL) for e in on):
            card["only"] = _words(on[0])
        nodes.append(card)
    nodes.append({"id": "wf:out", "kind": "io", "label": tr("Deliverables"),
                  "line": tr("Checked, for your decision"), "state": "planned"})

    # The steps of route ``rid`` ("" for the workflow's own flow), in order.
    def flow(rid: str) -> list[dict]:
        out = []
        for nid in ordered:
            if home.get(nid, "") != rid:
                continue
            parts = [{"id": r["id"], "label": "" if nid in raced else r["label"], "machine": _machine_label(r["machine"]),
                      "state": (route_states or {}).get((nid, r["route"])) or _route_state(r, states),
                      "flow": flow(r["id"])} for r in routes if r["node"] == nid]
            if not parts:
                out.append({"card": "wf:" + nid})
            elif byid[nid].get("type") == "routes" and nid not in raced:
                out.append({"fork": "wf:" + nid, "parts": parts,
                            "join": states.get(nid, "planned") not in ("planned", "completed", "skipped")})
            else:
                out.append({"lead": "wf:" + nid, "parts": parts})
        return out

    body = {"nodes": nodes, "flow": [{"card": "wf:uses"}, *flow(""), {"card": "wf:out"}]}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]
    live = bool(states)
    return {"run_id": "plan-" + digest, "version": "plan:" + digest, **body, "sent_back": [],
            "run": {"id": "plan-" + digest, "status": "running" if live else "planned",
                    "phase": "running" if live else "planned", "state": "running" if live else "planned",
                    "label": tr("Running") if live else tr("Planned"), "running": live, "preview": not live}}
