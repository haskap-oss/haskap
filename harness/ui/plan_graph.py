# harness/ui/plan_graph.py
# Purpose: The graph a Haskap plan's workflow is drawn as (page/graph.js draws it): each step
#   that runs a catalog entry is one workflow group of that entry's own steps (its manifest's
#   graph, harness.entries.entry_graph), which folds into one card and opens into its steps on
#   its own; a host agent's turn, an extracted agent, an entry with no drawn graph, Haskap's
#   checks and your decision are one card each; the workflow's moves join the entries' first
#   and last steps, a move back is a revision with how many times at most; what it ends with
#   is the Deliverables. A step given items from the person's Library names each in its Takes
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


# Returns: The node ids of workflow ``wf`` in the order they are first reached from its start
#   (ends left out).
def _order(wf: dict) -> list[str]:
    nodes = {n["id"]: n for n in wf.get("nodes") or []}
    edges = wf.get("edges") or []
    out, seen, queue = [], set(), [wf.get("start")]
    while queue:
        nid = queue.pop(0)
        if nid in seen or nid not in nodes:
            continue
        seen.add(nid)
        if nodes[nid].get("type") != "end":
            out.append(nid)
        queue += [e["to"] for e in edges if e.get("from") == nid]
    out += [i for i, n in nodes.items() if i not in seen and n.get("type") != "end"]
    return out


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
#   the steps (an entry's group takes its node's state, its first own step working).
def of_workflow(wf: dict, states: dict | None = None) -> dict:
    states = states or {}
    nodes, rows, edges, loops, groups = [], [], [], [], []
    ends: dict[str, dict] = {}            # workflow node -> {"firsts", "lasts"}
    byid = {n["id"]: n for n in wf.get("nodes") or []}
    template = None
    order = 0

    def row(rid: str, label: str) -> str:
        rows.append({"id": rid, "label": label, "within": ""})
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
    for nid in _order(wf):
        n = byid[nid]
        order += 1
        state = states.get(nid, "planned")
        kind = n.get("type")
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
                    rows.append({**r, "id": pre + r["id"],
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
                groups.append({"id": "grp:" + nid, "label": c.name, "summary": credit,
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
        from harness.record import library_inputs

        nodes.append(_card(id=cid, kind=card_kind, label=label, line=line, state=state,
                           row=row("wf:row:" + nid, rlabel), order=order * 100,
                           haskap=kind == "check", assignment=n.get("task") or "",
                           # What it takes from the person's Library (its Takes).
                           **({"takes": library_inputs.takes_words(n["library"])}
                              if n.get("library") else {}), **extra))
        ends[nid] = {"firsts": [cid], "lasts": [cid]}
    nodes.append(_card(id="wf:out", kind="io", label=tr("Deliverables"),
                       line=tr("Checked, for your decision"),
                       row=row("wf:row:out", tr("Deliverables")), order=(order + 1) * 100))
    first = ends.get(wf.get("start"))
    for a in ["wf:uses"]:
        for b in (first or {}).get("firsts", []):
            edge(a, b)
    rank = {nid: i for i, nid in enumerate(_order(wf))}
    for e in wf.get("edges") or []:
        a, b = ends.get(e.get("from")), e.get("to")
        if a is None:
            continue
        if b == "end":
            for x in a["lasts"]:
                edge(x, "wf:out", "handoff", _words(e) if e.get("when") else "")
            continue
        if b not in ends:
            continue          # a move to an end of its own (blocked, not passed, rejected)
        back = rank.get(b, 0) <= rank.get(e["from"], 0)
        for x in a["lasts"]:
            for y in ends[b]["firsts"]:
                edge(x, y, "revision" if back else "handoff", _words(e))
    base = template or {"run": {"id": "plan", "status": "planned", "phase": "planned",
                                "label": tr("Planned"), "running": False, "started": "", "ended": "",
                                "working": 0, "team": True, "state": "planned",
                                "current_round": 0, "fault": None, "incomplete": []},
                        "states": {}, "available": [], "standing": None, "schema": 1}
    body = {"rows": rows, "loops": loops, "nodes": nodes, "edges": edges, "groups": groups}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]
    live = bool(states)
    run = {**copy.deepcopy(base["run"]), "id": "plan-" + digest,
           **({"status": "running", "phase": "running", "label": tr("Running"), "running": True,
               "state": "running", "preview": False} if live else {"preview": True})}
    return {"run_id": "plan-" + digest, "schema": base.get("schema", 1), "version": "plan:" + digest,
            "run": run, "states": base.get("states", {}), "available": [], "standing": None,
            "injection": [], **body, "maxCol": 4}
