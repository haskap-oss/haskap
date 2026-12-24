# harness/ui/plan_graph.py
# Purpose: The graph a Haskap plan's workflow is drawn as (page/graph.js draws it): each step
#   that runs a catalog entry is one workflow group of that entry's own steps (its manifest's
#   graph, harness.entries.entry_graph), which folds into one card and opens into its steps on
#   its own; a host agent's turn, an extracted agent, an entry with no drawn graph, Haskap's
#   checks and your decision are one card each; the workflow's moves join the entries' first
#   and last steps, a move back is a revision with how many times at most; what it ends with
#   is the Deliverables. Routes that run at the same time (a routes node) are bands one under
#   another ("routes": each with its name, machine and state), between a card that starts them and
#   one where their work is brought together; routes nested in a route are bands inside its band.
#   A step given items from the person's Library names each in its Takes
#   ("report.pdf from your Library"; harness.record.library_inputs). A step done by one of the
#   person's saved agents is an agent card with the agent's name and "Your agent" (its row
#   "Your agent"); one deleted, turned off or without the version it pins says "Your agent ·
#   missing", blocked, with why (harness.host.saved_agents.problem).
# Used by: harness.ui.plan_runs (the start form's workflows: "graph"),
#   tests/ui/test_graph_overlaps_ui.py.

from __future__ import annotations

import copy
import hashlib
import json

from harness.ui.words import tr, tr_n


# Returns: The outcome ``x`` of a move as its words say it on the graph (x itself when unknown).
def _when(x: str) -> str:
    return {"completed": "", "passed": tr("If it passes"), "failed": tr("If it fails"),
            "accept": tr("If you accept"), "revise": tr("If you ask for changes"),
            "reject": tr("If you reject"), "stopped": tr("If it is stopped"),
            "cannot_verify": tr("If it cannot be checked")}.get(x, x)


# Returns: A card of the workflow (graph.js's node shape) with ``fields``.
def _card(**fields) -> dict:
    base = {"parent": None, "attached_to": None, "role": "", "agent": "", "step": "",
            "state": "planned", "planned": False, "conditional": False, "model": {},
            "connection": {}, "planned_model": {}, "planned_connection": {}, "history": [],
            "progress": {"requests": None, "tool_calls": 0}, "start": "", "end": "",
            "elapsed_s": None, "result": "", "result_tone": "", "assignment": "", "detail": "",
            "links": [], "runs": [], "round": 0, "rounds": 0, "claim": {},
            "model_recorded": False, "tools": [], "candidates": [], "sub": "", "line": "",
            "repeats": "", "inject": []}
    return {**base, **fields}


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


# Returns: Machine ``machine`` as a route's band names it: its label in Settings, Machines, "This PC"
#   for this computer, "" for none named.
def _machine_label(machine: str) -> str:
    if not machine:
        return ""
    if machine == "local":
        return tr("This PC")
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


# Returns: (the card's label, its row's label, its other fields) for a step done by the person's
#   saved agent ``ref`` ({"id", "version", "name"}) in node ``n``: its name and "Your agent" (the
#   step's own words as its assignment, beside the agent's version); for one a step cannot use
#   now (harness.host.saved_agents.problem: deleted, that version gone, turned off), "Your agent ·
#   missing", the blocked state and why, in the person's words.
def _saved_agent_card(ref: dict, n: dict) -> tuple[str, str, dict]:
    from harness.host import saved_agents

    # (The second line of a step done by one of the person's saved agents, and of one that is
    # gone: "Your agent", "Your agent · missing".)
    name = str(ref.get("name") or n.get("label") or tr("Your agent"))
    version = int(ref.get("version") or 0)
    why = saved_agents.problem(str(ref.get("id") or ""), version, name)
    out = {"line": tr("Your agent · missing") if why else tr("Your agent"),
           "sub": tr("Your agent, version {n}", n=version) if version else tr("Your agent"),
           "saved_agent": {"id": str(ref.get("id") or ""), "version": version, "name": name,
                           **({"missing": why} if why else {})}}
    if why:
        out.update(state="blocked", detail=why, result=tr("Missing"))
    return name, tr("Your agent"), out


# Returns: The graph object of host workflow ``wf`` (haskap-host/1, as data) for graph.js: rows,
#   nodes, edges, loops and one group per entry step (kind "entry": its rows, its nodes, its
#   label and one line of credit), planned; ``states`` ({node id: state}, a live run's) colours
#   the steps (an entry's group takes its node's state, its first own step working), and
#   ``route_states`` ({(routes node id, route id): state}) its routes.
def of_workflow(wf: dict, states: dict | None = None, route_states: dict | None = None) -> dict:
    states = states or {}
    routes = routes_of(wf)
    # The innermost route each step is in ("" for the workflow's own flow).
    home = {n: r["id"] for r in routes for n in r["nodes"]}
    nodes, rows, edges, loops, groups = [], [], [], [], []
    ends: dict[str, dict] = {}            # workflow node -> {"firsts", "lasts"}
    byid = {n["id"]: n for n in wf.get("nodes") or []}
    template = None
    order = 0

    def row(rid: str, label: str, route: str = "") -> str:
        rows.append({"id": rid, "label": label, "within": "", **({"route": route} if route else {})})
        return rid

    def edge(a: str, b: str, kind: str = "handoff", label: str = "") -> None:
        eid = f"{kind}:{a}->{b}"
        if any(x["id"] == eid for x in edges):
            return
        edges.append({"id": eid, "from": a, "to": b, "kind": kind, "state": "planned",
                      "label": label, "inject": []})

    nodes.append(_card(id="wf:uses", kind="io", label=tr("Your request"),
                       row=row("wf:row:uses", tr("Uses")), order=0,
                       line=tr("From your conversation"),
                       state="completed" if states else "planned"))
    ordered = _order(wf)
    # An entry that does several of the steps: each of its cards is named by what the step makes.
    does = [n["entry"] for n in byid.values() if n.get("type") == "entry" and n.get("entry")]
    # A routes node's first card is drawn before its routes' steps, its second after them; the card
    # of an agent that leads a team, before its members' steps, and one for what it brings in after.
    begins = {}
    for r in reversed([r for r in routes if not r["lead"]]):
        at = min((ordered.index(k) for k in r["nodes"] if k in ordered), default=None)
        if at is not None and (r["node"] not in begins or at <= begins[r["node"]]):
            begins[r["node"]] = at
    # Draws the card where the team of each agent ends with the step just drawn, innermost first.
    def brought_in(at: int) -> None:
        for boss in dict.fromkeys(r["node"] for r in reversed(routes) if r["lead"]):
            mine = {k for r in routes if r["node"] == boss for k in r["nodes"]}
            if at != max(i for i, k in enumerate(ordered) if k in mine):
                continue
            nodes.append(_card(id=f"wf:{boss}:team", kind="agent", label=tr("The team's work brought in"),
                               line=tr("What its leader takes"),
                               state="completed" if states.get(boss) == "completed" else "planned",
                               order=order * 100 + 99,
                               row=row(f"wf:row:{boss}:team", tr("Team"), home.get(boss, ""))))

    for at, nid in enumerate(ordered):
        if at:
            brought_in(at - 1)
        for fork in [r["node"] for r in routes if not r["lead"] and begins.get(r["node"]) == at]:
            if fork in ends:
                continue
            n = len(byid[fork]["routes"])
            mine = [r for r in routes if r["node"] == fork]
            begun = any(k in states for r in mine for k in r["nodes"]) or any(
                (route_states or {}).get((fork, r["route"])) for r in mine)
            order += 1
            nodes.append(_card(id=f"wf:{fork}:split", kind="check", haskap=True,
                               label=tr_n(n, "{n} route", "{n} routes"),
                               line=tr("At the same time"),
                               state="completed" if begun else "planned", order=order * 100,
                               row=row(f"wf:row:{fork}:split", tr("Routes"), home.get(fork, ""))))
            ends[fork] = {"firsts": [f"wf:{fork}:split"], "lasts": ["wf:" + fork]}
        n = byid[nid]
        order += 1
        state = states.get(nid, "planned")
        kind = n.get("type")
        band = home.get(nid, "")
        if kind == "entry" and n.get("entry"):
            g, e = _entry_graph(n["entry"], n.get("entry_point") or "")
            if g is not None:
                template = template or g
                pre = nid + "/"
                own = [x for x in g["nodes"] if not x["id"].startswith("haskap:")]
                own_rows = [r for r in g["rows"] if any(x["row"] == r["id"] for x in own)]
                ranked = sorted(own, key=lambda x: ([r["id"] for r in own_rows].index(x["row"]),
                                                    x.get("order", 0)))
                for x in own:
                    s = state
                    if state == "working":
                        s = "completed" if x is ranked[0] and len(ranked) > 1 else "working" \
                            if x is (ranked[1] if len(ranked) > 1 else ranked[0]) else "planned"
                    nodes.append({**copy.deepcopy(x), "id": pre + x["id"], "row": pre + x["row"],
                                  "state": s, "order": order * 100 + int(x.get("order") or 0)})
                for r in own_rows:
                    rows.append({**r, "id": pre + r["id"], **({"route": band} if band else {}),
                                 "within": pre + r["within"] if r.get("within") else ""})
                for lp in g.get("loops") or []:
                    loops.append({**copy.deepcopy(lp), "id": pre + lp["id"],
                                  "rows": [pre + r for r in lp.get("rows") or []]})
                for x in g["edges"]:
                    if not x["from"].startswith("haskap:") and not x["to"].startswith("haskap:"):
                        edges.append({**copy.deepcopy(x), "id": pre + x["id"], "from": pre + x["from"],
                                      "to": pre + x["to"], "state": "planned"})
                firsts = [pre + x["to"] for x in g["edges"] if x["from"] == "haskap:uses"]
                lasts = [pre + x["from"] for x in g["edges"] if not x["from"].startswith("haskap:")
                         and x["to"].startswith("haskap:") and x.get("kind") != "revision"]
                firsts = firsts or [pre + ranked[0]["id"]]
                lasts = lasts or [pre + ranked[-1]["id"]]
                if n.get("library"):
                    # What it takes from the person's Library, on its first steps' Takes.
                    from harness.record import library_inputs

                    words = library_inputs.takes_words(n["library"])
                    for x in nodes:
                        if x["id"] in firsts:
                            x["takes"] = [*words, *(t for t in x.get("takes") or []
                                                    if t not in words)]
                from harness.entries import areas

                c = e.manifest
                credit = " · ".join(x for x in (c.upstream.tag or c.upstream.commit[:12],
                                                areas.licence_line(c) if c.upstream.licence
                                                else "",
                                                tr("checks{#what the entry's step does}")
                                                if n.get("check") else tr("run unmodified"))
                                  if x)
                titled = bool(n.get("title")) and does.count(n["entry"]) > 1
                groups.append({"id": "grp:" + nid, "label": n["title"] if titled else c.name,
                               "summary": f"{c.name} · {credit}" if titled else credit,
                               "state": state, "rows": [pre + r["id"] for r in own_rows],
                               "nodes": [pre + x["id"] for x in own], "kind": "entry",
                               "rowLabel": tr("Checks with an entry") if n.get("check")
                               else tr("Entry"),
                               "shared": ""})
                ends[nid] = {"firsts": firsts, "lasts": lasts}
                continue
        # One card: a host agent's turn, an extracted agent, an entry with no drawn graph,
        # Haskap's checks, your decision.
        label, line, card_kind, rlabel = (n.get("label") or n.get("entry") or nid, "", "agent",
                                          tr("Step"))
        mine = n.get("saved_agent") if kind == "agent" else None
        extra: dict = {}
        if isinstance(mine, dict):
            # One of the person's saved agents: a step with its name and "Your agent", in the
            # host agents' lane; one deleted (or without the version it pins, or turned off)
            # says it is missing, and why.
            label, rlabel, extra = _saved_agent_card(mine, n)
            line = extra.pop("line")
            if extra.get("state"):
                state = extra.pop("state")
        elif kind == "agent":
            line, rlabel = tr("A turn of {agent}", agent=n.get("agent")), tr("Host agent")
        elif kind == "extracted":
            line = tr("{entry}'s agent {agent}", entry=n.get("entry"), agent=n.get("agent"))
            rlabel = tr("Agent")
        elif kind == "entry":
            line, card_kind, rlabel = f"{n.get('entry')} · {n.get('entry_point')}", "tool", \
                tr("Entry")
        elif kind == "check":
            label, card_kind, rlabel = tr("Results checked"), "check", tr("Haskap checks")
            line = tr("Haskap's checks of what the steps made")
        elif kind == "routes":
            label, card_kind, rlabel = tr("Work brought together"), "check", tr("Routes")
            line = tr("One route after another")
        elif kind == "person":
            label, card_kind, rlabel = tr("Your decision"), "human", tr("Your decision")
            from harness.ui.host_runs import question_words

            line = question_words(n.get("question") or "")
            stops = _stops(wf, n)
            if stops:
                # A planned task's decision: the card asks the question alone; its reasons to
                # stop are a list in the side panel (graph.js), not one run-on line.
                line, extra["stops"] = tr("Is this what you asked for?"), stops
        cid = "wf:" + nid
        if n.get("team"):
            from harness.ui import host_runs

            line = tr("{agent} leads a team of {n}", n=len(n["team"]), agent=host_runs.leader_name(n))
            label = n.get("title") or label
            rlabel = tr("Team leader")
        from harness.record import library_inputs

        nodes.append(_card(id=cid, kind=card_kind, label=label, line=line, state=state,
                           row=row("wf:row:" + nid, rlabel, band), order=order * 100,
                           haskap=kind in ("check", "routes"), assignment=n.get("task") or "",
                           # What it takes from the person's Library (its Takes).
                           **({"takes": library_inputs.takes_words(n["library"])}
                              if n.get("library") else {}), **extra))
        ends.setdefault(nid, {"firsts": [cid],
                              "lasts": [f"wf:{nid}:team" if n.get("team") else cid]})
    if ordered:
        brought_in(len(ordered) - 1)
    nodes.append(_card(id="wf:out", kind="io", label=tr("Deliverables"),
                       line=tr("Checked, for your decision"),
                       row=row("wf:row:out", tr("Deliverables")), order=(order + 1) * 100))
    first = ends.get(wf.get("start"))
    for a in ["wf:uses"]:
        for b in (first or {}).get("firsts", []):
            edge(a, b)
    # (A move to a routes node goes to where its routes start.)
    rank = {nid: begins.get(nid, i) - 0.5 if nid in begins else i for i, nid in enumerate(ordered)}
    for r in routes:
        start = next(x["start"] for x in byid[r["node"]]["team" if r["lead"] else "routes"]
                     if x["id"] == r["route"])
        for b in (ends.get(start) or {}).get("firsts", []):
            edge(f"wf:{r['node']}" if r["lead"] else f"wf:{r['node']}:split", b)
    for e in wf.get("edges") or []:
        a, b = ends.get(e.get("from")), e.get("to")
        if a is None:
            continue
        if b == "join":
            into = next((r["node"] + (":team" if r["lead"] else "") for r in reversed(routes)
                         if e["from"] in r["nodes"]), "")
            for x in a["lasts"] if into else ():
                edge(x, "wf:" + into)
            continue
        if b == "end":
            for x in a["lasts"]:
                edge(x, "wf:out", "handoff", _words(e) if e.get("when") else "")
            continue
        if b not in ends:
            continue          # a move to an end of its own (blocked, not passed, rejected)
        back = rank.get(b, 0) <= (ordered.index(e["from"]) if e["from"] in ordered else 0)
        for x in a["lasts"]:
            for y in ends[b]["firsts"]:
                edge(x, y, "revision" if back else "handoff", _words(e))
    base = template or {"run": {"id": "plan", "status": "planned", "phase": "planned",
                                "label": tr("Planned"), "running": False, "started": "", "ended": "",
                                "working": 0, "team": True, "state": "planned",
                                "current_round": 0, "fault": None, "incomplete": []},
                        "states": {}, "available": [], "standing": None, "schema": 1}
    body = {"rows": rows, "loops": loops, "nodes": nodes, "edges": edges, "groups": groups,
            **({"routes": [
                {"id": r["id"], "label": r["label"], "depth": r["depth"], "node": r["node"],
                 "lead": r["lead"],
                 "machine": _machine_label(r["machine"]),
                 "state": (route_states or {}).get((r["node"], r["route"]))
                 or _route_state(r, states),
                 "rows": [q["id"] for q in rows if q.get("route") in
                          [r["id"], *(x["id"] for x in routes if x["node"] in r["nodes"])]]}
                for r in routes]} if routes else {})}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]
    live = bool(states)
    run = {**copy.deepcopy(base["run"]), "id": "plan-" + digest,
           **({"status": "running", "phase": "running", "label": tr("Running"), "running": True,
               "state": "running", "preview": False} if live else {"preview": True})}
    return {"run_id": "plan-" + digest, "schema": base.get("schema", 1), "version": "plan:" + digest,
            "run": run, "states": base.get("states", {}), "available": [], "standing": None,
            "injection": [], **body, "maxCol": 4}
