# harness/ui/blueprint_graph.py
# Purpose: Draws one blueprint's own graph and adds blueprint ownership, handoff artifacts and delegation requirements to plan and run graphs.
# Used by: harness.ui.run_graph, harness.ui.plan_preview, harness.ui.loop_graph.
#
# Graphs of workflow blueprints (harness.workflow.blueprints) before anything runs, and
# what the blueprints say of a run's graph.
# fragment_graph: one blueprint's own workflow, for the Library's "View graph". Its
# steps, roles, leads and helpers come from the definition the engine would run it in
# (v4.canonical of the smallest plan it can run in, with the team built from the saved
# agent profiles), and only the blueprint's own part is drawn: its stages and branches,
# its agents with the models their saved profiles give, its helpers with the delegation
# it requires, and its boundaries (what it uses and what it produces, for which later
# blueprints and Haskap gates). Haskap's shared gates are named on those boundaries,
# never drawn as the blueprint's own stages. A loop blueprint's machine
# (harness.ui.loop_graph.fragment) is drawn as its workflow view
# (harness.ui.workflow_view), the same style.
# decorate: a stacked blueprint plan's graph with each node's owner (a blueprint, or
# Haskap for a shared gate), the artifact each handoff between blueprints carries, the
# helpers' required responsibilities, and the blueprints, wiring and gates for the
# dialog's header.
# run_decorate: a run's graph with each node's owner and the delegation requirements
# Haskap checked (blueprint_condition records).
# All only compute from the catalogue, saved agent profiles, connection states and (for
# run_decorate) the run's saved definition; no provider request, nothing written.

from __future__ import annotations

import copy

# Which steps produce each artifact (where its output boundary attaches).
_MADE_AT = {"plan": ("compare", "research"), "acceptance-tests": ("test_design",),
            # The candidate leaves the build, or the Documentation role after
            # it when its rule holds.
            "candidate": ("build", "document"), "browser-results": ("acceptance",),
            "visual-findings": ("inspection",),
            "verdict": ("review", "decide"), "revision": ("decide",),
            "findings": ("simulation",)}
_GATE_WORDS = {"ticket": "Haskap's task check", "checks": "Haskap's tests on each candidate",
               "app": "Haskap's application start", "deps": "the dependency check",
               "gate": "Haskap's final checks", "approve": "your approval",
               "report": "the report Haskap writes", "read": "you"}


# Returns the non-empty words as an English list joined by last ("" for none).
def _join(words: list[str], last: str = "and") -> str:
    words = [w for w in words if w]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + f" {last} " + words[-1] \
        if words else ""


# Draws blueprint bid alone (see the module paragraph).
# Returns: the plan graph with the blueprint's own details and boundaries, its library
#   card as "blueprint", a one-blueprint "stack" marked "fragment", "title" and a
#   "version" digest; a loop blueprint's graph comes from loop_graph.fragment, drawn by
#   workflow_view.view.
# Errors: KeyError for an unknown bid; errors of v4.build_parameters and v4.canonical
#   pass through.
def fragment_graph(bid: str, config, config_path) -> dict:
    from harness.ui import run_graph
    from harness.workflow import agents, v4
    from harness.workflow import blueprints as bp

    bps = bp.blueprints()
    b = bps[bid]
    if b.loop is not None:
        # A loop workflow's state machine (harness.ui.loop_graph) drawn as its
        # workflow view, as every workflow is (harness.ui.workflow_view).
        from harness.ui import loop_graph, workflow_view

        g = loop_graph.fragment(bid, config, config_path)
        phase = {"blueprint": bid, "kind": "loop",
                 "loop": b.loop.model_dump(mode="json", by_alias=True),
                 "bounds": ((g.get("stack") or {}).get("phases") or [{}])[0].get("bounds") or {}}
        return workflow_view.view(g, [phase], own=True)
    ids = bp.context_of(bid)
    # Boolean options are drawn on; a choices option previews its first non-default choice.
    opts = bp.OPTIONS.get(bid, ())
    for o in opts:
        ids = bp.with_option(ids, bid, o["id"], o["choices"][1]["id"] if o.get("choices") else True)
    ids, _ = bp.repair(ids)
    drawn = {bid} | {bp.selected_part(o, ids) for o in opts}
    lead_choices = [(o["lead"][0], o["lead"][1], o["part"]) for o in opts if o.get("lead")]
    for o in opts:
        role = bps[bp.selected_part(o, ids)].lead_role if o.get("choices") else None
        if role is not None and role.lead:
            lead_choices.append((role.profile, role.lead, bp.selected_part(o, ids)))
    children = {base: [h.profile for h in bps[part].lead_role.helpers]
                for base, _lead, part in lead_choices}
    params = v4.build_parameters(config, ids, children=children or None)
    # Drawn whether or not a helper's profile is saved here: one card per helper role.
    for base, lead_profile, _part in lead_choices:
        lead = next((aid for aid, a in params["agents"].items()
                     if a.get("profile") == lead_profile and not a.get("parent")), None)
        for kid in children.get(base, ()):
            if lead and not any(a.get("parent") == lead and a.get("profile") == kid
                                for a in params["agents"].values()):
                params["agents"][agents.child_id(lead, kid, params["agents"])] = {
                    "profile": kid, "parent": lead, "chain": [], "edited": False}
    derived = agents.derive(params)
    definition = v4.canonical(derived, config, config_path)
    team = agents.team_view(derived, problems=[])
    plan = definition["stack"]["plan"]
    steps_all = definition["steps"]
    own = {s["id"] for s in plan["steps"] if drawn & set(s.get("components") or [])}
    # A Haskap step inside the blueprint's own work (the application start of
    # a browser check) is drawn where it runs, marked as Haskap's.
    inner = {s["id"] for s in steps_all if any(s["id"] in bps[x].steps for x in drawn)
             and s["id"] not in own}
    keep = own | inner
    keep |= {s.get("within") for s in steps_all if s["id"] in keep and s.get("within")}
    steps = [{**s, "after": [a for a in s.get("after") or [] if a in keep]}
             for s in steps_all if s["id"] in keep]
    own_slots = {s["id"] for s in plan["slots"] if s.get("component") in drawn}
    agents_def = definition["parameters"].get("agents") or {}

    # Tells whether agent aid, or an agent above it through its "parent" links, fills one
    # of this blueprint's slots.
    def mine(aid: str) -> bool:
        seen = set()
        while aid and aid not in seen:
            if aid in own_slots:
                return True
            seen.add(aid)
            aid = (agents_def.get(aid) or {}).get("parent") or ""
        return False

    frag = copy.deepcopy(definition)
    frag["steps"] = steps
    frag["slots"] = [s for s in definition["slots"] if s["id"] in own_slots]
    frag["parameters"]["agents"] = {k: v for k, v in agents_def.items() if mine(k)}
    frag["stack"]["components"] = [bid]
    frag["stack"]["plan"] = {**plan, "steps": [s for s in plan["steps"] if s["id"] in keep],
                             "slots": [s for s in plan["slots"] if s["id"] in own_slots],
                             "components": [c for c in plan["components"] if c["id"] in drawn]}
    g = run_graph.plan_graph(frag, team)
    for o in opts:
        _own_details(g, bps[bp.selected_part(o, ids)], frag)
    _own_details(g, b, frag)
    _options(g, b, opts, bps, frag)
    _boundaries(g, b, bps, steps, definition, [bps[bp.selected_part(o, ids)] for o in opts])
    card = bp.library_card(b)
    g["blueprint"] = card
    g["stack"] = {"components": [{"id": b.id, "name": b.name, "short": b.short or b.name}],
                  "plan_sha256": "", "fragment": True,
                  "gates": card["gates"]}
    g["title"] = b.name
    import hashlib
    import json

    g.pop("version", None)
    g["version"] = hashlib.sha256(json.dumps(g, sort_keys=True, default=str)
                                  .encode()).hexdigest()[:20]
    return g


# Sets each agent's and helper's responsibility in blueprint b and what its delegation
# requires, marks Haskap's gates, and labels the delegation edges to required helpers
# "Required".
# Side effects: Changes g's nodes and edges in place.
def _own_details(g: dict, b, definition: dict) -> None:
    from harness.workflow import blueprints as bp

    agents_def = definition["parameters"].get("agents") or {}
    by_profile = {r.profile: r for r in b.roles}
    lead_of = {r.lead: r for r in b.roles if r.lead}
    for n in g["nodes"]:
        a = agents_def.get(n.get("agent") or "") or {}
        prof = str(a.get("profile") or "")
        if n["kind"] == "agent":
            r = by_profile.get(prof) or lead_of.get(prof)
            if r is not None:
                n["assignment"] = r.responsibility
                n["owner"] = b.id
        elif n["kind"] == "helper":
            parent = (agents_def.get(a.get("parent") or "") or {}).get("profile", "")
            r = lead_of.get(parent)
            h = next((x for x in (r.helpers if r else ()) if x.profile == prof), None)
            if h is not None:
                req = b.delegation
                n["assignment"] = h.responsibility
                n["required"] = bool(req and req.required)
                if req and req.required:
                    n["detail"] = (f"Required by {b.name}: Haskap checks that at least "
                                   f"{req.min_contributions} helper contribution"
                                   f"{'s' if req.min_contributions != 1 else ''} reached the "
                                   "lead" + (" and was integrated" if req.integrated else "")
                                   + ".")
                n["owner"] = b.id
        elif n.get("step") in bp.GATES:
            n["haskap"] = True
            n["owner"] = "haskap"
            n["detail"] = "Haskap: " + bp.GATES[n["step"]]["does"]
    for e in g["edges"]:
        if e["kind"] == "delegation" and not e.get("label"):
            to = next((n for n in g["nodes"] if n["id"] == e["to"]), {})
            if to.get("required"):
                e["label"] = "Required"


# Marks the cards blueprint b's options bring (blueprints.OPTIONS; the graph is drawn with
# every option on) as optional: dashed, with the option's rule. An option with a lead keeps
# the role's card, named as the role and saying the lead it runs as, and dashes its
# helpers; another option dashes its part's own steps.
# Side effects: Changes g's nodes and edges in place.
def _options(g: dict, b, opts, bps: dict, definition: dict) -> None:
    from harness import catalog as cat_mod
    from harness.workflow import blueprints as bp

    agents_def = definition["parameters"].get("agents") or {}
    cat = cat_mod.catalog()
    dashed: set[str] = set()
    for o in opts:
        selected = bp.selected_part(o, definition["parameters"].get("stack"))
        part = bps[selected]
        choice = next((c for c in o.get("choices") or () if c["part"] == selected), {})
        tag = choice.get("label", o["tag"])
        cond = {"rule": o["rule"], "short": "With " + tag, "tag": tag,
                "required": False, "rounds": {}, "option": o["id"]}
        role = part.lead_role
        lead = (o.get("lead") or ((role.profile, role.lead) if role is not None and role.lead else None))
        for n in g["nodes"]:
            prof = str((agents_def.get(n.get("agent") or "") or {}).get("profile") or "")
            if lead and n["kind"] == "agent" and prof == lead[1]:
                base = cat.profiles.get(lead[0])
                n["label"] = base.name if base is not None else n["label"]
                n["sub"] = f"{cat.variants[prof].name} when {tag} is on" \
                    if prof in cat.variants else n.get("sub", "")
                n["detail"] = (o["rule"] + " " + str(n.get("detail") or "")).strip()
            elif (lead and n["kind"] == "helper") or (
                    not lead and n.get("owner") == part.id
                    and n["kind"] in ("agent", "helper", "check", "attempt")):
                n["conditional"] = True
                n["condition"] = dict(cond)
                n["detail"] = (o["rule"] + " " + str(n.get("detail") or "")).strip()
                dashed.add(n["id"])
    for e in g["edges"]:
        if e["to"] in dashed or e["from"] in dashed:
            e["conditional"] = True
            if e["kind"] == "delegation" and e["to"] in dashed:
                e["label"] = next(n["condition"]["short"] for n in g["nodes"]
                                  if n["id"] == e["to"])


# Adds the blueprint's input and output boundaries as nodes of their own (kind "io") in
# a first "Uses" and a last "Produces" row, with handoff edges to and from its stages,
# and renames a shared browser-check row for the one check this blueprint does there.
# Side effects: Changes g's rows, nodes and edges in place.
def _boundaries(g: dict, b, bps: dict, steps: list[dict], definition: dict,
                parts: list | None = None) -> None:
    from harness.ui import run_graph
    from harness.workflow import blueprints as bp

    rows = run_graph._rows(steps)
    step_row = {sid: r["id"] for r in rows for sid in r["steps"]}
    # A stage named for what this blueprint does there (the run graph names
    # the shared row of a change's two browser checks for both).
    own_label = {("acceptance",): "Browser acceptance", ("inspection",): "Visual inspection"}
    by_id = {r["id"]: tuple(sorted(r["steps"])) for r in rows}
    for r in g["rows"]:
        r["label"] = own_label.get(by_id.get(r["id"], ()), r["label"])
    shown = {r["id"] for r in g["rows"]}
    nodes = {n["id"]: n for n in g["nodes"]}

    # Returns the top-level agent, check and human node ids in the shown rows of the given
    # steps; for the "decide" step only the coordinator (synthesizer), when present.
    def at(step_ids) -> list[str]:
        rids = {step_row.get(s) for s in step_ids if step_row.get(s) in shown}
        out = [n["id"] for n in g["nodes"] if n["row"] in rids and not n.get("parent")
               and n["kind"] in ("agent", "check", "human")]
        # The coordinator decides; it is the revision's source.
        if set(step_ids) == {"decide"}:
            out = [x for x in out if nodes[x].get("role") == "synthesizer"] or out
        return out

    top_row = g["rows"][0]["id"] if g["rows"] else ""
    first = [n["id"] for n in g["nodes"] if n["row"] == top_row and not n.get("parent")
             and n["kind"] in ("agent", "check", "human")]
    # A first stage only an option runs: the task goes to the next stage too, and what the
    # workflow uses when others run first goes to that stage only (the option's part uses
    # the task alone).
    main = first
    if first and all(nodes[x].get("conditional") for x in first) and len(g["rows"]) > 1:
        main = [n["id"] for n in g["nodes"] if n["row"] == g["rows"][1]["id"]
                and not n.get("parent") and n["kind"] in ("agent", "check", "human")]
        first = first + main
    # Other workflows by name; a part of one (bp.PARTS) as its workflow, Haskap's own as
    # the independent reviews.
    parts = parts or []
    mine = {b.id} | {x.id for x in parts}

    def named(x) -> str:
        wf = bp.workflow_of(x.id)
        return ("the independent reviews" if not wf else
                (bps[wf].short or bps[wf].name) if wf in bps else x.short or x.name)

    made_by = {a: list(dict.fromkeys(named(x) for x in bps.values() if x.id not in mine
                                     and any(p.artifact == a for p in x.outputs)))
               for a in bp.ARTIFACTS}
    used_by = {a: list(dict.fromkeys(named(x) for x in bps.values() if x.id not in mine
                                     and any(p.artifact == a for p in x.inputs)))
               for a in bp.ARTIFACTS}
    inside = {p.artifact for x in parts for p in x.outputs}
    gates_of = {a: [g_ for g_, gd in bp.GATES.items() if a in gd["consumes"]
                    and set(gd["workflows"]) & set(b.workflows)
                    and (not gd["when"] or b.id in gd["when"] or a != "candidate")]
                for a in bp.ARTIFACTS}
    new_nodes, new_edges = [], []
    # What it must have, one node each; what it uses when another workflow
    # runs first, together in one (each with where it comes from).
    must = [p for p in b.inputs if not p.optional or p.artifact in ("revision", "candidate")]
    extra = [p for p in b.inputs if p not in must and p.artifact not in inside]
    # An option's outputs are produced only with the option on.
    outs = [p for p in b.outputs] + [
        bp.Port(artifact=p.artifact, conditional=True) for x in parts for p in x.outputs
        if p.artifact not in {q.artifact for q in b.inputs} | {q.artifact for q in b.outputs}]
    for i, p in enumerate(must):
        name, what = bp.ARTIFACTS[p.artifact]
        if p.artifact == "task":
            frm = "From Haskap's task check"
        elif p.artifact == "revision":
            frm = "From " + _join(made_by[p.artifact], "or") + ", in later rounds"
        elif p.artifact == "candidate" and "investigate" in b.workflows:
            frm = "Each candidate, or the current app"
            what += (" In a change, each candidate whose tests passed; in a report, the current "
                     "application, started by Haskap from the base revision.")
        else:
            frm = "From " + _join(made_by[p.artifact], "or")
        nid = f"io:in:{p.artifact}"
        new_nodes.append(_io(nid, name, frm, "row:in", i, what, "input", p.optional))
        targets = at(("build",)) if p.artifact == "revision" else first
        for t in targets:
            new_edges.append({"id": f"handoff:{nid}->{t}", "from": nid, "to": t,
                              "kind": "revision" if p.artifact == "revision" else "handoff",
                              "state": "planned", "label": ("If no candidate is eligible"
                                                            if p.artifact == "revision" else ""),
                              "conditional": p.artifact == "revision"})
    if extra:
        names = [bp.ARTIFACTS[p.artifact][0] for p in extra]
        nid = "io:in:optional"
        node = _io(nid, "When they run first", _join(names, "and"), "row:in", len(must),
                   " ".join(f"{bp.ARTIFACTS[p.artifact][0]}: from {_join(made_by[p.artifact], 'or')}."
                            for p in extra), "input", True)
        node["artifacts"] = [p.artifact for p in extra]
        new_nodes.append(node)
        for t in main:
            new_edges.append({"id": f"handoff:{nid}->{t}", "from": nid, "to": t,
                              "kind": "handoff", "state": "planned", "label": "",
                              "conditional": True})
    for i, p in enumerate(outs):
        name, what = bp.ARTIFACTS[p.artifact]
        to = used_by[p.artifact] + [_GATE_WORDS[x] for x in gates_of[p.artifact]]
        if p.artifact == "plan" and "investigate" in b.workflows:
            to.append(_GATE_WORDS["report"]) if _GATE_WORDS["report"] not in to else None
        words = "To " + _join(list(dict.fromkeys(to))) if to else "Recorded with the run"
        nid = f"io:out:{p.artifact}"
        new_nodes.append(_io(nid, name, words, "row:out", i, what, "output", p.conditional))
        opt = next((o for o in bp.OPTIONS.get(b.id, ()) for x in parts
                    if x.id in bp.option_parts(o) and p not in b.outputs
                    and any(q.artifact == p.artifact for q in x.outputs)), None)
        # From the cards of the workflow that makes it: an option's part, else the rest.
        made = [s for s in at(_MADE_AT.get(p.artifact, ()))
                if (nodes[s].get("owner") in bp.option_parts(opt) if opt else
                    nodes[s].get("owner") not in {x.id for x in parts} - {
                        o["part"] for o in bp.OPTIONS.get(b.id, ()) if o.get("lead")})]
        for s in made:
            tag = next((c["label"] for c in (opt or {}).get("choices") or ()
                        if nodes[s].get("owner") == c["part"]), (opt or {}).get("tag", ""))
            new_edges.append({"id": f"handoff:{s}->{nid}", "from": s, "to": nid,
                              "kind": "handoff", "state": "planned",
                              "label": ("With " + tag if opt else
                                        "If no candidate is eligible" if p.conditional else ""),
                              "conditional": p.conditional})
    g["rows"] = ([{"id": "row:in", "label": "Uses", "within": ""}] + g["rows"]
                 + [{"id": "row:out", "label": "Produces", "within": ""}])
    g["nodes"] = new_nodes + g["nodes"] + []
    g["edges"] = g["edges"] + new_edges


# Returns a boundary node (kind "io") with every field a graph node has; side is
# "input" or "output" and optional draws it as conditional.
def _io(nid: str, name: str, sub: str, row: str, order: int, what: str, side: str,
        optional: bool) -> dict:
    return {"id": nid, "kind": "io", "label": name, "sub": sub, "row": row, "order": order,
            "parent": None, "attached_to": None, "role": "", "agent": "", "step": "",
            "state": "planned", "planned": True, "conditional": bool(optional),
            "model": {}, "connection": {}, "planned_model": {}, "planned_connection": {},
            "history": [], "progress": {"requests": None, "tool_calls": 0}, "start": "",
            "end": "", "elapsed_s": None, "result": "", "result_tone": "", "assignment": what,
            "detail": sub + ".", "links": [], "runs": [], "round": 0, "rounds": 0,
            "io": side, "components": []}


# Adds what a run's blueprints say of its graph: each node's owner and Haskap's gates
# marked (decorate without artifact edges, since a run draws what happened), and each
# delegation requirement Haskap checked (blueprint_condition records) on the lead it
# concerns, met or not, with its helpers; a lead whose requirement was not met is drawn
# in the warning state (_tone_unmet).
# Returns: g, changed in place (no owners when the run's definition cannot be read).
def run_decorate(g: dict, run_dir, raw: list[dict]) -> dict:
    from harness.ui import reader
    from harness.workflow import agents as agents_mod

    try:
        definition = reader.reader_workflow(run_dir)
    except Exception:  # noqa: BLE001 - a run without a readable definition: as it was
        definition = None
    if isinstance(definition, dict):
        g = decorate(g, definition, artifact_edges=False)
    conds = [r for r in raw if isinstance(r, dict) and r.get("event") == "blueprint_condition"]
    if not conds:
        return g
    params = (definition or {}).get("parameters") or {}
    try:
        slot_of = {bid: v.get("slot") for bid, v in agents_mod.builder_ids_of(params).items()}
    except Exception:  # noqa: BLE001
        slot_of = {}
    out = []
    for r in conds:
        role = str(r.get("role") or "")
        slot = "research" if role == "rnd_compare" else slot_of.get(str(r.get("builder_id") or ""),
                                                                    "")
        bid = str(r.get("builder_id") or "")
        if role == "helper" and "." in bid:
            # A lead under a lead: its label is its lead's and its own node
            # id ("<lead>.d2"), so its requirement is on that helper's card.
            node = next((n for n in g["nodes"] if n.get("kind") == "helper"
                         and n.get("id") == "helper:" + bid.rsplit(".", 1)[1]), None)
        else:
            node = next((n for n in g["nodes"] if n.get("kind") == "agent" and not n.get("parent")
                         and (n.get("agent") == slot if slot else n.get("role") == role)), None)
        row = {"blueprint": r.get("blueprint"), "role": role, "round": r.get("round") or 0,
               "builder_id": r.get("builder_id") or "", "met": bool(r.get("met")),
               "corrected": bool(r.get("corrected")), "required": r.get("required") or 1,
               "helpers": [h.get("node") for h in r.get("helpers") or []],
               "node": node["id"] if node else "", "detail": r.get("detail") or ""}
        out.append(row)
        if node is not None:
            node.setdefault("workflow_conditions", []).append(row)
            word = "met" if row["met"] else "NOT met"
            node["detail"] = ((node.get("detail") or "") + f" Delegation required by its "
                              f"workflow: {word} ({row['detail']}).").strip()
    g["workflow_conditions"] = out
    _tone_unmet(g, out)
    return g


# Draws a lead whose work ended but whose latest delegation requirement check in a round
# was not met in the warning state, with the requirement as its result, at any nesting
# level, so a nested lead cannot show "Completed" while only the final checks say its
# requirement failed.
# Side effects: Changes the nodes (and their rounds_view entries) in place.
def _tone_unmet(g: dict, rows: list[dict]) -> None:
    last: dict[tuple[str, int], dict] = {}
    for row in rows:
        if row["node"]:
            last[(row["node"], int(row["round"] or 0))] = row
    nodes = {n["id"]: n for n in g["nodes"]}
    for (nid, rnd), row in last.items():
        if row["met"] or nid not in nodes:
            continue
        n = nodes[nid]
        n_req = int(row["required"] or 1)
        said = (f"Its delegation requirement was not met: {len(row['helpers'])} helper "
                f"contribution{'' if len(row['helpers']) == 1 else 's'} (required {n_req}).")
        # The card as it stands now: only its latest round's check decides it.
        latest = max(r for (x, r) in last if x == nid)
        views = [n] if rnd == latest else []
        rv = (n.get("rounds_view") or {}).get(str(rnd)) if rnd else None
        if isinstance(rv, dict):
            views.append(rv)
        for v in views:
            if v.get("state") in ("completed", "warning"):
                v["state"] = "warning"
                v["result_tone"] = "warn"
                v["result"] = (said + " " + (v.get("result") or "")).strip()
        if rnd == latest:
            n["requirement_unmet"] = True


# Adds owners, the artifacts on handoffs between blueprints, required helpers, and the
# blueprints, wiring and gates for the header to a stacked blueprint plan's graph.
# Inputs: artifact_edges=False (a run) adds no artifact edges; machine=True keeps a plan of
#   loop workflows as its state machines (harness.ui.process_graph puts a run's records on
#   them before it draws the workflow view).
# Returns: g, changed in place; unchanged for a plan of another format or when the
#   blueprints cannot be loaded. A preview of a plan of loop workflows (phases) is
#   redrawn by loop_graph.plan and drawn as the workflow view (harness.ui.workflow_view).
def decorate(g: dict, definition: dict, *, artifact_edges: bool = True,
             machine: bool = False) -> dict:
    from harness.workflow import blueprints as bp

    plan = ((definition or {}).get("stack") or {}).get("plan") or {}
    if plan.get("format") != bp.FORMAT:
        return g
    try:
        bps = bp.blueprints()
    except bp.BlueprintError:
        return g
    from harness.workflow import composed

    # Each blueprint of the plan as the page names it (the agent steps as the run names them).
    steps_name = composed.name_of((definition or {}).get("parameters"))
    named = {x.get("id"): steps_name if x.get("id") == composed.COMPONENT
             else bps[x["id"]].name if x.get("id") in bps else x.get("name")
             for x in plan.get("blueprints") or [] if isinstance(x, dict)}
    if plan.get("phases") and (g.get("run") or {}).get("preview"):
        # A plan of loop workflows: its phases, each loop as its state
        # machine (harness.ui.loop_graph). A run's graph draws what ran.
        from harness.ui import loop_graph

        g = loop_graph.plan(g, definition)
        st = g.setdefault("stack", {})
        st["blueprints"] = [{"id": x["id"], "name": named[x["id"]], "inputs": x["inputs"],
                             "outputs": x["outputs"], "delegation": x.get("delegation")}
                            for x in plan.get("blueprints") or []]
        st["wiring"] = plan.get("wiring") or []
        st["gates"] = plan.get("gates") or []
        st["merged"] = plan.get("merged") or []
        if machine:
            return g
        # Drawn as the workflow view, as every workflow is (harness.ui.workflow_view).
        from harness.ui import workflow_view

        return workflow_view.view(g, plan.get("phases") or [], (definition or {}).get("parameters"))
    agents_def = (definition.get("parameters") or {}).get("agents") or {}
    slot_owner = {s["id"]: s.get("component") or "" for s in plan.get("slots") or []}
    step_owner = {s["id"]: (s.get("components") or [""])[0] for s in plan.get("steps") or []}
    nodes = {n["id"]: n for n in g["nodes"]}

    # Returns the owner of node n: the blueprint of its slot (a helper's through its
    # parents), "haskap" for Haskap's steps (and the acceptance tests step), or "".
    def owner(n: dict) -> str:
        if n["kind"] == "helper":
            aid = n.get("agent") or ""
            seen = set()
            while aid and aid not in seen and aid not in slot_owner:
                seen.add(aid)
                aid = (agents_def.get(aid) or {}).get("parent") or ""
            return slot_owner.get(aid, "") or ""
        if n.get("agent") and n["agent"] in slot_owner:
            return slot_owner[n["agent"]] or "haskap"
        if n["id"] == "step:acceptance_tests":
            # The test engineer's tests, run by Haskap on a copy of each candidate.
            return "haskap"
        if n.get("step"):
            return step_owner.get(n["step"]) or "haskap"
        return ""

    for n in g["nodes"]:
        n["owner"] = owner(n)
        if n["owner"] == "haskap":
            n["haskap"] = True
            if n.get("step") in bp.GATES:
                rest = str(n.get("detail") or "").split("Planned. Nothing has run.")
                n["detail"] = ("Haskap gate: " + bp.GATES[n["step"]]["does"] + " "
                               + "".join(rest).strip()).strip()
        elif n["kind"] == "helper" and n["owner"] in bps:
            b = bps[n["owner"]]
            prof = (agents_def.get(n.get("agent") or "") or {}).get("profile", "")
            h = next((x for r in b.roles for x in r.helpers if x.profile == prof), None)
            # A run's helper keeps what its records say (its task, why it failed or
            # was refused); the blueprint's words stand where they say nothing.
            ran = n.get("planned") is False
            if h is not None:
                if not (ran and n.get("assignment")):
                    n["assignment"] = h.responsibility
                if b.delegation and b.delegation.required:
                    n["required"] = True
                    if not (ran and n.get("detail")):
                        n["detail"] = (f"Required by {b.name}: checked by Haskap from the "
                                       "delegation records.")
            elif b.delegation and b.delegation.required and _is_lead(prof) and any(
                    r.get("nested") for r in (plan.get("delegation_required") or {}).values()):
                # A lead under the lead: given a share of the work, and it
                # delegates in turn (harness.workflow.blueprint_run).
                n["required"] = True
                if not (ran and n.get("assignment")):
                    n["assignment"] = ("A lead under the lead: it is given a share of the work "
                                       "and delegates in turn to its own helpers.")
                if not (ran and n.get("detail")):
                    n["detail"] = (f"Required by {b.name}: its lead must give it a part, and it "
                                   "must delegate to its own helper; both are checked by Haskap "
                                   "from the delegation records.")
    wiring = plan.get("wiring") or []
    for e in g["edges"]:
        if e["kind"] == "delegation" and nodes.get(e["to"], {}).get("required") \
                and not e.get("label"):
            e["label"] = "Required"
        if e["kind"] != "handoff" or e.get("label"):
            continue
        a, z = nodes.get(e["from"]) or {}, nodes.get(e["to"]) or {}
        oa, oz = a.get("owner") or "", z.get("owner") or ""
        if not oa or not oz or oa == oz:
            continue
        names = []
        for w in wiring:
            # From a blueprint to the next (or into a Haskap gate that takes it),
            # or passed on by a Haskap gate to the blueprint that uses it.
            gates = w.get("gates") or []
            given = oa != "haskap" and w.get("from") == oa and (
                oz in (w.get("to") or []) or (oz == "haskap" and z.get("step") in gates))
            passed = oa == "haskap" and oz != "haskap" and oz in (w.get("to") or []) \
                and a.get("step") in gates
            if given or passed:
                names.append(w["name"])
        if oa == "haskap" and a.get("step") == "ticket":
            names.append(bp.ARTIFACTS["task"][0])
        if names:
            e["label"] = _join(list(dict.fromkeys(names)))
            e["carries"] = list(dict.fromkeys(names))
    if artifact_edges:
        _artifact_edges(g, wiring, nodes)
    st = g.setdefault("stack", {})
    st["blueprints"] = [{"id": x["id"], "name": named[x["id"]],
                         "inputs": x["inputs"], "outputs": x["outputs"],
                         "delegation": x.get("delegation")} for x in plan.get("blueprints") or []]
    st["wiring"] = wiring
    st["gates"] = plan.get("gates") or []
    st["merged"] = plan.get("merged") or []
    return g


# Adds one labelled handoff edge from producer to consumer for each output handed to a
# later blueprint that no drawn handoff carries (research's plan reaches the builders
# past the test engineer), unless a drawn edge already leads to the consumer from one of
# the wiring's Haskap gates (a gate that takes it).
# Side effects: Appends edges to g in place.
def _artifact_edges(g: dict, wiring: list[dict], nodes: dict) -> None:
    edges = {(e["from"], e["to"]) for e in g["edges"]}
    out_of: dict[str, set[str]] = {}
    for a, z in edges:
        out_of.setdefault(a, set()).add(z)

    # Returns the top-level agent node ids of owner, limited to the given steps when any.
    def tops(owner: str, steps) -> list[str]:
        return [n["id"] for n in g["nodes"] if n.get("owner") == owner and not n.get("parent")
                and n["kind"] == "agent" and (not steps or _step_of(n) in steps)]

    for w in wiring:
        src = w.get("from") or ""
        if not src or w.get("artifact") in ("revision", "verdict"):
            continue
        made = tops(src, _MADE_AT.get(w["artifact"], ()))
        for dst in w.get("to") or []:
            took = [x for x in tops(dst, ()) if not nodes.get(x, {}).get("conditional")]
            for a in made:
                for z in took:
                    if (a, z) in edges:
                        continue
                    # Carried to it through one of Haskap's gates that takes it.
                    via = any(nodes.get(m, {}).get("haskap") and nodes[m].get("step") in
                              (w.get("gates") or []) and z in out_of.get(m, set())
                              for m in list(out_of))
                    if via:
                        continue
                    eid = f"handoff:{a}->{z}"
                    if any(e["id"] == eid for e in g["edges"]):
                        continue
                    g["edges"].append({"id": eid, "from": a, "to": z, "kind": "handoff",
                                       "state": "planned", "label": w["name"],
                                       "carries": [w["name"]], "conditional": False})
                    edges.add((a, z))
                    out_of.setdefault(a, set()).add(z)


# Returns the engine step an agent node works in, from its "row:<step>" row id.
def _step_of(n: dict) -> str:
    row = str(n.get("row") or "")
    return row[4:] if row.startswith("row:") else ""


# Tells whether agent profile profile_id is a lead (may delegate).
def _is_lead(profile_id: str) -> bool:
    from harness.runtime import agent_profiles as ap

    d = ap.BY_ID.get(str(profile_id or ""))
    return bool(d is not None and d.lead)
