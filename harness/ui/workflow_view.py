# harness/ui/workflow_view.py
# Purpose: Draws a loop workflow (a built-in loop, a workflow made agent by agent) as its workflow view, the graph style every workflow has.
# Used by: harness.ui.blueprint_graph, harness.ui.plan_preview, harness.ui.process_graph.
#
# Every workflow is drawn the way the Implementation workflow is: what it uses, its own
# steps in order (one card per agent step, a small card for each of Haskap's checks inside
# it, a step that runs on a condition dashed with its rule), the revisions (a step that
# sends the work back draws a Revision edge to the step it goes back to, in plain words,
# and the steps a revision repeats sit in an "Up to N rounds" box), and what it produces.
# A loop runs as a state machine (harness.loop.spec); this module translates the machine
# graph harness.ui.loop_graph draws into that view. Not drawn: the engine's ways to end
# (an ending shows on the run's header and its cards), the final verdict, the stall
# diagnosis and "else" moves. Haskap's frame (the task check, the reviews, the dependency
# check, the final checks and your approval) is the "Haskap around it" part of a
# workflow's own graph (own=True) and the cards around the steps in a plan or a run.
# view: a machine graph (a plan's preview, a workflow's own graph, or a run's graph with
# the lineage's records on its states, harness.ui.process_graph) as the workflow view;
# the cards keep their ids ("state:<workflow>:<state>"), so a run's states light them:
# the round a step is in, the revision edges taken. Only computes: nothing is written.

from __future__ import annotations

import copy
from typing import Any

# Where a workflow's steps lead when they leave it (its final verdict, its completed
# ending): what it produces, or what comes after it.
OUT = "\x00out"
EDGE_RANK = {"untaken": 0, "planned": 1, "done": 2, "active": 3}
# A stage's name over a Haskap step, by the step's action.
HASKAP_ROWS = {"check": "Haskap checks", "measure": "Haskap measures", "select": "Haskap selects",
               "judge": "Haskap verifies"}
# An agent step's role line, by its action.
ROLE_LINES = {"build": "Builds and commits", "call": "Answers", "evaluate": "Evaluates independently",
              "review": "Reviews"}
# A step's stage name by its mode, when the person gave it no name.
MODE_ROWS = {"write": "Build", "read": "Read", "review": "Review"}
# A step's condition (harness.workflow.composed.CONDITIONS) in a few words, for its card.
WHEN_TAGS = {"review_accepted": "If accepted", "review_revise": "If changes asked",
             "review_cannot_verify": "If not verified", "step_done": "If finished"}
# What sends the work back, in plain words: by a guard's term, or (NOT_CAUSES) its negation.
CAUSES = {"review_revise": "Changes asked", "repairable": "Fixable problem found",
          "gaps_remain": "Gaps remain", "milestones_left": "Next milestone",
          "candidates_left": "Next best candidate", "review_cannot_verify": "Not verified",
          "cause_environment": "Environment problem",
          "cad_disputed": "Builder disputes the CAD check"}
NOT_CAUSES = {"cad_check_passed": "CAD check failed", "step_done": "Not finished",
              "review_accepted": "Not accepted yet", "verified": "Not verified",
              "confirmed": "Not confirmed", "target_met": "Target not met"}
# The terms that bound a move rather than say why it is made.
BOUND_TERMS = frozenset({"bounds_left", "repairs_left", "design_revisions_left", "step_rounds_left",
                         "patience_left", "progress_made"})
# A frame card of a plan or a run, by its row: what it is called in the workflow view.
FRAME_ROWS = {"row:ticket": "Task", "row:gate": "Final checks", "row:approve": "Your decision",
              "row:report": "Report", "row:read": "Your reading"}
# Haskap's part inside a loop workflow that offers a candidate, for "Haskap around it"
# (beside harness.workflow.blueprints.GATES' own).
VERDICT_GATES = (
    {"step": "checks", "label": "Tests on each candidate",
     "does": "Runs the project's tests on each candidate the workflow offers, in a copy no agent "
             "can reach."},
    {"step": "reviews", "label": "Independent reviews",
     "does": "The independent reviewers review each candidate; a fixable problem goes back to the "
             "workflow's steps as revision instructions."},
    {"step": "deps", "label": "Dependency check",
     "does": "Assesses dependencies a candidate adds or updates, when it changes a dependency "
             "manifest."},
)


# Returns: the words of a guard's terms that say why (the bound terms left out); [] for
#   else or a guard of bounds only.
def _why(expr: str) -> list[tuple[bool, str]]:
    from harness.loop.spec import parse_guard

    if expr in ("", "else"):
        return []
    try:
        terms = parse_guard(expr)
    except ValueError:
        return []
    return [(neg, t) for neg, t in terms if t not in BOUND_TERMS]


# Returns: the cause of a move back in a few words, "" when the guard says none.
def _cause(expr: str) -> str:
    for neg, t in _why(expr):
        word = NOT_CAUSES.get(t) if neg else CAUSES.get(t)
        if word:
            return word
    for neg, t in _why(expr):
        from harness.ui import loop_graph as lg

        text = (lg.NOT_WORDS.get(t, "not " + lg.GUARD_WORDS.get(t, t)) if neg
                else lg.GUARD_WORDS.get(t, t))
        return text[:1].upper() + text[1:]
    return ""


# Returns: (rule, short rule, card tag) of a step that runs only when guard holds; for an
#   else among other guards, the other single guard negated, else "Otherwise".
def _rule(expr: str, others: list[str]) -> tuple[str, str, str]:
    from harness.ui import loop_graph as lg

    terms = _why(expr)
    if expr == "else":
        one = [_why(o) for o in others if o != "else"]
        if len(one) == 1 and len(one[0]) == 1:
            neg, t = one[0][0]
            terms = [(not neg, t)]
    if not terms:
        return ("Runs when the other moves do not apply.", "Otherwise", "Otherwise")
    words = " and ".join(lg.NOT_WORDS.get(t, "not " + lg.GUARD_WORDS.get(t, t)) if neg
                         else lg.GUARD_WORDS.get(t, t) for neg, t in terms)
    short = ", ".join(lg.NOT_SHORT.get(t, "not " + lg.GUARD_SHORT.get(t, t)) if neg
                      else lg.GUARD_SHORT.get(t, t) for neg, t in terms)
    return (f"Runs only if {words}.", "If " + words, "If " + short)


# Returns: k times in words ("once", "2 times").
def _times(k: int) -> str:
    return "once" if k == 1 else "twice" if k == 2 else f"{k} times"


# The kinds of a loop's states in the view: "step" (drawn), "frame" (its final verdict or
# report: Haskap's, around it), "end" (its endings) and "hidden" (the stall diagnosis).
def _kinds(loop_spec) -> dict[str, str]:
    out: dict[str, str] = {}
    for s, st in loop_spec.states.items():
        if st.action == "end":
            out[s] = "end"
        elif st.action == "report" or (st.action == "judge" and any(
                loop_spec.states[t.target].action == "end"
                and loop_spec.states[t.target].outcome == "completed" for t in st.next)):
            out[s] = "frame"
        elif st.action == "check" and st.check == "diagnose":
            out[s] = "hidden"
        else:
            out[s] = "step"
    return out


# The moves between a loop's drawn steps.
# Returns: (steps in the order the work flows (_flow), {step: [(target or OUT, guard)]}, the
#   frame's moves back [(frame state, step, guard)]); a move into the frame or the completed
#   ending leads OUT, a move into any other ending or the diagnosis is not drawn.
def _moves(loop_spec, kinds: dict[str, str]):
    # (Steps at once are drawn as their parallel step's.)
    grouped = {m for st in loop_spec.states.values() for m in st.group}
    names = [s for s in loop_spec.states if kinds[s] == "step" and s not in grouped]
    succ: dict[str, list[tuple[str, str]]] = {}
    for s in names:
        out: list[tuple[str, str]] = []
        for t in loop_spec.states[s].next:
            k = kinds[t.target]
            to = (t.target if k == "step" else OUT if k == "frame" or (
                k == "end" and loop_spec.states[t.target].outcome == "completed") else "")
            if to and not any(x == to for x, _g in out):
                out.append((to, t.guard))
        succ[s] = out
    back = [(f, t.target, t.guard) for f, k in kinds.items() if k == "frame"
            for t in loop_spec.states[f].next if kinds[t.target] == "step"]
    return _flow(names, succ, loop_spec.start), succ, back


# Orders a loop's steps as the work flows, from its moves alone (a saved plan keeps no order
# of its states): the shortest way from the start out of the workflow first; each other step
# right after the step that first leads into it (a branch after where it branches off, its
# own steps after it); a step only the final verdict sends the work to, last.
# Returns: the steps in that order.
def _flow(names: list[str], succ: dict, start: str) -> list[str]:
    prev: dict[str, str] = {start: ""}
    todo = [start] if start in succ else []
    main: list[str] = []
    while todo and not main:
        s = todo.pop(0)
        for t, _g in succ.get(s, ()):
            if t == OUT:
                main = [s]
                while prev[main[0]]:
                    main.insert(0, prev[main[0]])
                break
            if t not in prev:
                prev[t] = s
                todo.append(t)
    order = list(main) or ([start] if start in succ else [])
    # The others, in the order a walk from the start reaches them.
    seen, walk, todo = set(order), [], list(order)
    while todo:
        s = todo.pop(0)
        for t, _g in succ.get(s, ()):
            if t != OUT and t not in seen:
                seen.add(t)
                walk.append(t)
                todo.append(t)
    for t in walk:
        frm = next((s for s in order for x, _g in succ.get(s, ()) if x == t), None)
        if frm is None:
            order.append(t)
            continue
        i = order.index(frm) + 1
        # After the branch steps already placed after it.
        while i < len(order) and order[i] not in main:
            i += 1
        order.insert(i, t)
    return order + [s for s in names if s not in order]


# Returns: the steps on the shortest way from the start to OUT by forward moves (every step
#   when there is none).
def _main(steps: list[str], succ: dict, start: str) -> list[str]:
    pos = {s: i for i, s in enumerate(steps)}
    if start not in pos:
        return list(steps)
    prev: dict[str, str] = {start: ""}
    todo = [start]
    while todo:
        s = todo.pop(0)
        for t, _g in succ.get(s, ()):
            if t == OUT:
                path = [s]
                while prev[path[0]]:
                    path.insert(0, prev[path[0]])
                return path
            if pos[t] > pos[s] and t not in prev:
                prev[t] = s
                todo.append(t)
    return list(steps)


# The rounds boxes of a loop: the steps each move back repeats (overlapping spans one box), and
# how many rounds the box allows: a workflow made agent by agent, 1 + its revisions; a loop,
# its iteration bound where the box holds its iteration head, else 1 + the move's own bound.
# Inputs: loop_spec is the LoopSpec; bounds the phase's bounds; steps is True for agent steps.
# Returns: [(the box's steps in order, its most rounds)].
def rounds(loop_spec, bounds: dict, steps_workflow: bool) -> list[tuple[list[str], int]]:
    kinds = _kinds(loop_spec)
    steps, succ, _back = _moves(loop_spec, kinds)
    main = _main(steps, succ, loop_spec.start)
    pos = {s: i for i, s in enumerate(steps)}
    entries = {s: next((f for f in steps[:pos[s]] for t, _g in succ[f] if t == s), "") for s in steps}
    spans = []
    for s in steps:
        for t, guard in succ[s]:
            if t == OUT or t == s or pos[t] > pos[s]:
                continue
            said = bool(_cause(guard)) or s in main
            if not said and t == entries[s]:
                continue            # a conditional step's way back: said by its way in
            spans.append([pos[t], pos[s], _bound(guard, loop_spec.states[s], bounds) if said else 0])
    spans.sort()
    merged: list[list[int]] = []
    for lo, hi, k in spans:
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
            merged[-1][2] = max(merged[-1][2], k)
        else:
            merged.append([lo, hi, k])
    out = []
    for lo, hi, k in merged:
        inside = steps[lo:hi + 1]
        head = any(loop_spec.states[s].iteration for s in inside)
        out.append((inside, 1 + k if k and (steps_workflow or not head)
                    else int(bounds.get("iterations") or 0)))
    return out


# Returns: (the round the work is in, the rounds its box allows) for a run of loop_spec (a LoopSpec
#   dict) now at state `at`, from the times each state was entered (visits) and the order the
#   states were entered (seen, latest last): the box of the step at `at`, else of the latest step
#   entered (its final verdict is after its rounds); None outside every box.
def round_at(loop_spec: dict, bounds: dict, visits: dict, at: str, seen: list[str],
             steps_workflow: bool) -> tuple[int, int] | None:
    from harness.loop.spec import LoopSpec

    try:
        loop = LoopSpec.model_validate(loop_spec)
    except ValueError:
        return None
    boxes = rounds(loop, {**loop.bounds.model_dump(), **(bounds or {})}, steps_workflow)
    inside = {s: b for b in boxes for s in b[0]}
    for m in (at, *reversed(seen)):
        box = inside.get(m) or next((inside[x] for x in inside if m in loop.states[x].group), None)
        if box is not None:
            n = int(visits.get(box[0][0]) or 0)
            return (min(n, box[1]) if box[1] else n, box[1]) if n else None
    return None


# Returns: an edge's state and taken count combined from edges es (the least far along of a
#   chain of moves, the most taken).
def _state_of(es: list[dict | None]) -> tuple[str, int]:
    es = [e for e in es if e]
    if not es:
        return "planned", 0
    st = min((e.get("state") or "planned" for e in es), key=lambda x: EDGE_RANK.get(x, 1))
    return st, min(int(e.get("taken") or 0) for e in es)


# Returns: a new edge with every field an edge has.
def _edge(frm: str, to: str, kind: str, label: str = "", *, state: str = "planned",
          taken: int = 0, **kw) -> dict:
    e = {"id": f"{kind}:{frm}->{to}", "from": frm, "to": to, "kind": kind, "state": state,
         "label": label, "conditional": False, **kw}
    if taken:
        e["taken"] = taken
    return e


# Draws machine graph g (harness.ui.loop_graph.plan or .fragment, a run's with its records
# on it from harness.ui.process_graph) as the workflow view (see the module paragraph).
# Inputs: phases are the plan's phases (each "blueprint", "kind", "loop" (a LoopSpec dict
#   for a loop) and "bounds"); params the definition's parameters (a workflow's agent
#   steps); own draws the workflow alone (what it uses, its steps, what it produces; the
#   frame said in "Haskap around it"); run marks g as a run's graph.
# Returns: a new graph with g's other keys, rows without state machines, the rounds boxes
#   as "loops", and "view": "workflow"; g when it has no loop to translate.
def view(g: dict, phases: list[dict], params: dict | None = None, *, own: bool = False,
         run: bool = False) -> dict:
    from harness.loop.spec import LoopSpec
    from harness.workflow import blueprints as bp
    from harness.workflow import composed

    params = params or {}
    loops = [p for p in phases or [] if isinstance(p, dict) and p.get("kind") == "loop"
             and isinstance(p.get("loop"), dict)]
    if not loops:
        return g
    try:
        bps = bp.with_steps(params.get("steps"), params.get("stack"))
    except ValueError:
        bps = bp.blueprints()
    nodes = {n["id"]: n for n in g.get("nodes") or []}
    pair = {(e["from"], e["to"]): e for e in g.get("edges") or []}
    steps_of = {s.get("id"): s for s in composed.steps_of(params)}
    cad = any(s.get("mode") == "write" and {str(o.get("kind")) for o in s.get("outputs") or ()
                                             if isinstance(o, dict)} & composed.CAD_KINDS
              for s in steps_of.values())
    rows: list[dict] = []
    out_nodes: list[dict] = []
    edges: dict[str, dict] = {}
    boxes: list[dict] = []
    dropped: dict[str, str] = {}    # g's dropped node id -> its workflow
    exits_of: dict[str, list[str]] = {}
    revisions: list[tuple[str, str, str, dict | None, str]] = []   # frame moves back
    first_of: dict[str, list[str]] = {}
    alias: dict[str, list[str]] = {}  # a parallel step's id -> its members' cards

    # Adds edge e, merging one with the same id (the further state, the most taken).
    def add(e: dict) -> None:
        was = edges.get(e["id"])
        if was is None:
            edges[e["id"]] = e
        elif EDGE_RANK.get(e["state"], 1) > EDGE_RANK.get(was["state"], 1):
            was.update(state=e["state"], taken=max(int(was.get("taken") or 0),
                                                    int(e.get("taken") or 0)))

    for ph in loops:
        bid = str(ph["blueprint"])
        loop_spec = LoopSpec.model_validate(ph["loop"])
        b = bps.get(bid)
        bounds = {**loop_spec.bounds.model_dump(), **(ph.get("bounds") or {})}
        kinds = _kinds(loop_spec)
        steps, succ, back = _moves(loop_spec, kinds)
        main = _main(steps, succ, loop_spec.start)
        pos = {s: i for i, s in enumerate(steps)}
        nid = {s: f"state:{bid}:{s}" for s in loop_spec.states}
        for s, k in kinds.items():
            if k != "step":
                dropped[nid[s]] = bid
        mine = steps_of if bid == composed.COMPONENT else {}
        titles = {r.key: r.title for r in (b.roles if b is not None else ())}
        # The cards that stand for step s: a parallel step's members, else its own card.
        members = {s: ([nid[m] for m in loop_spec.states[s].group] if loop_spec.states[s].action == "parallel"
                       else [nid[s]]) for s in steps}
        names: dict[str, str] = {}
        entries: dict[str, str] = {}    # a step -> the earlier step that leads into it
        for s in steps:
            st = loop_spec.states[s]
            sd = mine.get(st.step or s) or {}
            row = f"row:{bid}:{s}"
            names[s] = (str(sd.get("label") or "") or (MODE_ROWS.get(str(sd.get("mode")), "")
                                                       if sd else "")
                        or (HASKAP_ROWS.get(st.action, "") if st.action not in ROLE_LINES
                            and st.action not in ("fanout", "parallel") else "")
                        or " ".join(s.split("_")).capitalize())
            if mine and st.action == "check":
                names[s] = "Haskap checks"
            if st.action == "parallel":
                names[s] = "At once"
            rows.append({"id": row, "label": names[s], "within": ""})
            # Who comes into it from an earlier step, and on what condition.
            entry = next(((f, gd) for f in steps[:pos[s]] for t, gd in succ[f] if t == s), None)
            if entry is not None:
                entries[s] = entry[0]
            conditional = s not in main
            rule = ("", "", "")
            if conditional and entry is not None:
                rule = _rule(entry[1], [gd for t, gd in succ[entry[0]] if t != s])
            elif conditional:
                rule = ("Runs only when Haskap's checks or reviews send the work back.",
                        "If the checks send it back", "If sent back")
            if sd.get("when"):
                conditional = True
                words = composed.CONDITIONS.get(sd["when"], sd["when"])
                rule = (words + ".", words, WHEN_TAGS.get(sd["when"], "On a condition"))
            for j, cid in enumerate(members[s]):
                src = nodes.get(cid)
                if src is None:
                    continue
                n = copy.deepcopy(src)
                n.update(row=row, order=j, parent=None, own=True)
                n.pop("loop", None)
                ms = loop_spec.states[cid.split(":")[2]]
                md = mine.get(ms.step or cid.split(":")[2]) or {}
                if n.get("kind") == "agent":
                    if md:
                        # The card names the agent; its details are titled by the step.
                        n["step_label"] = str(md.get("label") or "") or names[s]
                        n["label"] = str(md.get("agent_name") or n.get("step_agent")
                                         or n.get("label") or "")
                    elif titles.get(ms.agent):
                        n["label"] = titles[ms.agent]
                    line = ROLE_LINES.get(ms.action)
                    if ms.action == "call" and ms.read_only:
                        line = "Reads and answers"
                    if ms.action == "review" and cad and ("vision" in ms.needs or md.get("cad_view")):
                        line = "Reviews in 3D"
                    if line:
                        n["sub"] = line
                    if len(members[s]) > 1 and md.get("label") and md["label"] != n["label"]:
                        # Steps at once share one stage: each card names its step, then its agent.
                        n["sub"] = " · ".join(x for x in (n["label"], line) if x)
                        n["label"] = str(md["label"])
                elif n.get("kind") == "check":
                    n["haskap"] = True
                    if ms.action == "judge":
                        n.update(label="Checks and reviews", sub="Haskap verifies")
                if conditional:
                    n["conditional"] = True
                    n["condition"] = {"rule": rule[0], "short": rule[1], "tag": rule[2],
                                      "required": False, "rounds": {}}
                    n["detail"] = (rule[0] + " " + str(n.get("detail") or "")).strip()
                if run and len(members[s]) > 1:
                    # Steps at once: the engine records them as one; each member shows it.
                    whole = nodes.get(nid[s]) or {}
                    if n.get("state") in ("planned", "not_reached") and whole.get("visits"):
                        for f in ("state", "result", "visits", "current"):
                            if f in whole:
                                n[f] = copy.deepcopy(whole[f])
                out_nodes.append(n)
                # Its helpers and earlier attempts, under it as before.
                for x in g.get("nodes") or []:
                    if x.get("parent") == cid or x.get("attached_to") == cid:
                        k = copy.deepcopy(x)
                        k["row"] = row
                        out_nodes.append(k)
            doc = nodes.get(f"{nid[s]}:documentation")
            if doc is not None:
                # The Documentation role after the build, when its rule holds: a stage of its
                # own, as in Implementation.
                drow = f"row:{bid}:{s}:documentation"
                rows.append({"id": drow, "label": "Documentation", "within": ""})
                d = copy.deepcopy(doc)
                d.update(row=drow, order=0, parent=None, own=True)
                out_nodes.append(d)
        # What a move back names: a step by its stage, Haskap's step by its card.
        aim = {s: (names[s] if loop_spec.states[s].action not in HASKAP_ROWS or mine
                   else (nodes.get(nid[s]) or {}).get("label") or names[s]) for s in steps}
        if any(loop_spec.states[s].action == "judge" for s in steps):
            aim.update({s: "Checks and reviews" for s in steps if loop_spec.states[s].action == "judge"})
        # The moves between the steps, into what comes after and back.
        exits: list[str] = []
        sink_edges: dict[str, dict | None] = {}
        for s in steps:
            for t, guard in succ[s]:
                if t == OUT:
                    via = next((pair.get((nid[s], nid[x.target])) for x in loop_spec.states[s].next
                                if x.guard == guard), None)
                    for a in members[s]:
                        exits.append(a)
                        sink_edges[a] = via
                    continue
                e0 = pair.get((nid[s], nid[t]))
                state, taken = _state_of([e0]) if e0 else ("planned", 0)
                forward = pos[t] > pos[s]
                for a in members[s]:
                    for z in members[t]:
                        if forward:
                            add(_edge(a, z, "handoff", state=state, taken=taken))
                            continue
                        cause = _cause(guard)
                        if cause == CAUSES["repairable"] and loop_spec.states[s].action in HASKAP_ROWS:
                            cause = "Check failed"
                        if not cause and s not in main:
                            # A conditional step going on: a move like any other; back to
                            # the step it came from, the way in says it (no second line).
                            if t != entries.get(s):
                                add(_edge(a, z, "handoff", state=state, taken=taken))
                            continue
                        st_s = loop_spec.states[s]
                        k = _bound(guard, st_s, bounds)
                        cause = cause or ("Not accepted" if st_s.action in ("review", "evaluate")
                                          else "Not passed" if st_s.action in ("check", "measure")
                                          else "Next round")
                        if t == s:
                            # Again by itself (an output it must make is missing): said on its
                            # card, not a line from the card into itself.
                            card = next((n for n in out_nodes if n["id"] == a), None)
                            if card is not None and cause not in str(card.get("detail") or ""):
                                card["detail"] = (str(card.get("detail") or "") + f" {cause}: it runs "
                                                  f"again{f', up to {k} times' if k else ''}.").strip()
                            continue
                        label = f"{cause}: back to {aim[t]}" + (
                            f", up to {k} time{'' if k == 1 else 's'}" if k else "")
                        e = _edge(a, z, "revision", label, state=state, taken=taken,
                                  title=_full(guard), _said=(cause, aim[t], k))
                        add(e)
            doc = f"{nid[s]}:documentation"
            if doc in nodes:
                e0 = pair.get((nid[s], doc))
                add(_edge(nid[s], doc, "handoff", state=_state_of([e0])[0] if e0 else "planned"))
                on = next((x for x in succ[s] if pos.get(x[0], -1) > pos[s] or x[0] == OUT), None)
                if on is not None and on[0] != OUT:
                    e1 = pair.get((doc, nid[on[0]]))
                    for z in members[on[0]]:
                        add(_edge(doc, z, "handoff", state=_state_of([e1])[0] if e1 else "planned"))
                elif on is not None:
                    exits.append(doc)
                    sink_edges[doc] = next((e for (a, _z), e in pair.items() if a == doc), None)
        for f, t, guard in back:
            said = f"{_cause(guard) or 'Fixable problem found'}: back to {aim[t]}"
            revisions.append((bid, nid[t], said, pair.get((nid[f], nid[t])), _full(guard)))
        exits_of[bid] = [x for x in dict.fromkeys(exits)]
        # The main way out first.
        exits_of[bid].sort(key=lambda x: x.split(":")[2] not in main if x.count(":") == 2 else True)
        out_nodes_by = {n["id"]: n for n in out_nodes}
        for x in exits_of[bid]:
            if x in out_nodes_by:
                out_nodes_by[x]["_sink"] = sink_edges.get(x)
        first_of[bid] = members.get(loop_spec.start, [nid[loop_spec.start]])
        for s in steps:
            if len(members[s]) > 1 or members[s] != [nid[s]]:
                alias[nid[s]] = members[s]
        # The rounds: the steps each move back repeats, overlapping spans one box.
        for i, (inside, most) in enumerate(rounds(loop_spec, bounds, bid == composed.COMPONENT)):
            lid = f"rounds:{bid}:{i}"
            ids = {f"row:{bid}:{s}" for s in inside}
            ids |= {f"row:{bid}:{s}:documentation" for s in inside}
            for r in rows:
                if r["id"] in ids:
                    r["within"] = lid
            boxes.append({"id": lid, "label": f"Up to {most} rounds" if most else "Rounds",
                          "rows": [r["id"] for r in rows if r["id"] in ids], "round": 0,
                          "max_rounds": most, "blueprint": bid, "steps": inside})
    # A step's helpers and the steps at once under Haskap's card: their delegation lines.
    kept = {n["id"] for n in out_nodes}
    for e in g.get("edges") or []:
        if e.get("kind") == "delegation" and e["from"] in kept and e["to"] in kept:
            edges.setdefault(e["id"], copy.deepcopy(e))
    order = [p for p in phases if isinstance(p, dict) and p.get("kind") != "service"]
    if own:
        g2 = _own(g, loops[-1], bps, rows, out_nodes, edges, exits_of, first_of, revisions)
    else:
        g2 = _around(g, order, rows, out_nodes, edges, exits_of, alias, revisions, dropped)
    used = {n["row"] for n in g2["nodes"]}
    g2["rows"] = [r for r in g2["rows"] if r["id"] in used]
    for bx in boxes:
        bx["rows"] = [r for r in bx["rows"] if r in used]
    g2["loops"] = [bx for bx in boxes if bx["rows"]]
    if run:
        _lit(g2, nodes)
    for n in g2["nodes"]:
        n.pop("_sink", None)
    for e in g2["edges"]:
        e.pop("_said", None)
    ids = {n["id"] for n in g2["nodes"]}
    g2["edges"] = sorted((e for e in g2["edges"] if e["from"] in ids and e["to"] in ids),
                         key=lambda e: e["id"])
    g2["view"] = "workflow"
    _groups(g2, order)
    return g2


# Returns: how many times a move back may be made, from its guard and the bounds (0 when
#   only the workflow's iterations bound it).
def _bound(guard: str, st, bounds: dict) -> int:
    from harness.loop.spec import parse_guard

    try:
        terms = {t for _n, t in parse_guard(guard)} if guard not in ("", "else") else set()
    except ValueError:
        terms = set()
    if "step_rounds_left" in terms:
        return int(st.rounds or 1)
    if "repairs_left" in terms:
        return int(bounds.get("repairs_per_requirement") or 0)
    if "design_revisions_left" in terms:
        return int(bounds.get("design_revisions") or 0)
    return 0


# Returns: a guard in full words, for an edge's tooltip.
def _full(guard: str) -> str:
    from harness.ui import loop_graph as lg

    try:
        return lg.guard_words(guard, False)
    except Exception:  # noqa: BLE001 - a guard this version cannot parse: no tooltip
        return ""


# Builds the workflow alone: its inputs ("Uses"), its steps and its outputs ("Produces"),
# the frame's moves back from a "Revision instructions" input as in Implementation, and
# "Haskap around it" (the blueprint card and gates on stack).
# Returns: the new graph.
def _own(g: dict, ph: dict, bps: dict, rows: list[dict], nodes: list[dict], edges: dict,
         exits_of: dict, first_of: dict, revisions: list) -> dict:
    from harness.ui.blueprint_graph import _io, _join
    from harness.workflow import blueprints as bp

    bid = str(ph["blueprint"])
    b = bps.get(bid)
    ins = [copy.deepcopy(n) for n in g.get("nodes") or [] if str(n["id"]).startswith("io:in:")]
    outs = [copy.deepcopy(n) for n in g.get("nodes") or [] if str(n["id"]).startswith("io:out:")]
    makes = b is not None and any(p.artifact == "candidate" for p in b.outputs)
    if not ins and b is not None:
        made_by = {a: [x.short or x.name for x in bps.values() if x.id != b.id
                       and any(p.artifact == a for p in x.outputs)] for a in bp.ARTIFACTS}
        for i, p in enumerate(b.inputs):
            name, what = bp.ARTIFACTS.get(p.artifact, (p.artifact, ""))
            frm = ("From Haskap's task check" if p.artifact == "task"
                   else "From " + (_join(made_by.get(p.artifact, []), "or") or "an earlier workflow"))
            ins.append(_io(f"io:in:{p.artifact}", name, frm, "row:in", i, what, "input", p.optional))
    if not outs and b is not None:
        for i, p in enumerate(b.outputs):
            name, what = bp.output_words(b.id, p.artifact)
            to = (["the independent reviews", "Haskap's final checks", "your approval"]
                  if p.artifact == "candidate" else ["the report Haskap writes"]
                  if p.artifact == "report" else [])
            outs.append(_io(f"io:out:{p.artifact}", name, "To " + _join(to) if to
                            else "Recorded with the run", "row:out", i, what, "output",
                            p.conditional))
    for n in ins:
        n["row"] = "row:in"
    for n in outs:
        n["row"] = "row:out"
    if revisions:
        frm = "From Haskap's checks and reviews, in later rounds"
        rv = _io("io:in:revision", "Revision instructions", frm, "row:in", len(ins),
                 "What Haskap's checks and the independent reviews found that a change can fix; "
                 "the next round must change it.", "input", True)
        # With what it uses when the work goes back to the first step (or the rounds it
        # begins), as in Implementation; else just before the step it goes back to, so its
        # line crosses none of the others.
        row_of = {n["id"]: n.get("row") for n in nodes}
        at = {r["id"]: i for i, r in enumerate(rows)}
        within = {r["id"]: r.get("within") or "" for r in rows}
        head = rows[0]["id"] if rows else ""
        aims = sorted({at[row_of[x[1]]] for x in revisions if row_of.get(x[1]) in at})
        near = all(rows[i]["id"] == head or (within[head] and rows[i]["within"] == within[head])
                   for i in aims)
        if near or not aims:
            ins.append(rv)
        else:
            k = aims[0]
            while k and within[rows[k]["id"]] and rows[k - 1].get("within") == within[rows[k]["id"]]:
                k -= 1
            rows.insert(k, {"id": "row:revision", "label": "Revision", "within": ""})
            rv.update(row="row:revision", order=0)
            nodes.insert(0, rv)
        for _bid, to, label, _e, title in revisions:
            e = _edge(rv["id"], to, "revision", label, title=title)
            e["id"] = f"handoff:{rv['id']}->{to}"
            e["conditional"] = True
            edges[e["id"]] = e
    for n in ins:
        if n["id"] == "io:in:revision":
            continue
        for t in first_of.get(bid, []):
            e = _edge(n["id"], t, "handoff", conditional=bool(n.get("conditional")))
            e["id"] = f"handoff:{n['id']}->{t}"
            edges[e["id"]] = e
    exits = exits_of.get(bid, [])
    for i, o in enumerate(outs):
        for x in exits[:1] if i else exits:
            e = _edge(x, o["id"], "handoff", conditional=bool(o.get("conditional")))
            e["id"] = f"handoff:{x}->{o['id']}"
            edges[e["id"]] = e
    out = {**{k: v for k, v in g.items() if k not in ("rows", "nodes", "edges", "loops", "groups")},
           "rows": [{"id": "row:in", "label": "Uses", "within": ""}] + rows
           + [{"id": "row:out", "label": "Produces", "within": ""}],
           "nodes": ins + nodes + outs, "edges": list(edges.values())}
    st = dict(out.get("stack") or {})
    gates = [x for x in st.get("gates") or [] if isinstance(x, dict)]
    if b is not None and not gates:
        gates = bp.library_card(b)["gates"]
    if makes and not any(x.get("step") == "reviews" for x in gates):
        at = 1 if gates and gates[0].get("step") == "ticket" else 0
        gates[at:at] = [{**x, "where": ""} for x in VERDICT_GATES]
    st["gates"] = gates
    out["stack"] = st
    if b is not None and not isinstance(out.get("blueprint"), dict):
        out["blueprint"] = {"id": b.id, "name": b.name, "short": b.short or b.name,
                            "purpose": b.purpose, "delegation": None}
    return out


# Builds a plan's or a run's view: Haskap's task check, each workflow's steps (a phase
# before the loops as its agents), the reviews inside the final verdict, the final checks
# and your approval (or the report), with the hand-offs between them; the frame's moves
# back come from the reviews.
# Returns: the new graph.
def _around(g: dict, order: list[dict], rows: list[dict], nodes: list[dict], edges: dict,
            exits_of: dict, alias: dict, revisions: list, dropped: dict) -> dict:
    loop_rows = {r["id"]: r for r in rows}
    out_rows: list[dict] = []
    out_nodes: list[dict] = []
    seen: set[str] = set()
    placed = {n["id"] for n in nodes}
    for r in g.get("rows") or []:
        rid = r["id"]
        parts = rid.split(":")
        if rid in ("row:services", "row:gate", "row:approve", "row:report", "row:read"):
            continue
        if len(parts) >= 3 and parts[1] in exits_of and parts[2] != "uses":
            # A loop's machine rows: its steps instead, once.
            bid = parts[1]
            if bid in seen:
                continue
            seen.add(bid)
            out_rows += [x for x in rows if x["id"].startswith(f"row:{bid}:")]
            continue
        out_rows.append({"id": rid, "label": FRAME_ROWS.get(rid, r.get("label") or ""),
                         "within": r.get("within") or ""})
    services = [n for n in g.get("nodes") or [] if n.get("row") == "row:services"]
    if services:
        # "Review", as in Implementation; in a plan of several workflows, whose verdict it is.
        said = next((r.get("label") or "" for r in g.get("rows") or [] if r["id"] == "row:services"), "")
        out_rows.append({"id": "row:services", "label": said if "'s final verdict" in said else "Review",
                         "within": ""})
    for rid in ("row:gate", "row:approve", "row:report", "row:read"):
        if any(r["id"] == rid for r in g.get("rows") or []):
            out_rows.append({"id": rid, "label": FRAME_ROWS[rid], "within": ""})
    for n in g.get("nodes") or []:
        if n["id"] in dropped or str(n["id"]).startswith("state:") or n["id"] in placed:
            continue
        if n.get("parent") and str(n["parent"]).startswith("state:"):
            continue
        if n.get("attached_to") and str(n["attached_to"]).startswith("state:"):
            continue
        out_nodes.append(copy.deepcopy(n))
    out_nodes = [x for x in out_nodes if x["id"] not in placed]
    all_nodes = nodes + out_nodes
    by_id = {n["id"]: n for n in nodes}
    ids = {n["id"] for n in all_nodes}
    # The edges that do not touch a loop's machine stay as they are.
    for e in g.get("edges") or []:
        a, z = e["from"], e["to"]
        if a in dropped or z in dropped:
            continue
        if str(a).startswith("state:") and str(z).startswith("state:") and \
                str(a).split(":")[1] == str(z).split(":")[1]:
            continue
        for z2 in alias.get(z, [z]):
            if a in ids and z2 in ids:
                ne = copy.deepcopy(e)
                ne.update(id=f"{e['kind']}:{a}->{z2}", to=z2)
                edges.setdefault(ne["id"], ne)
    svc = [n["id"] for n in services]
    gate = "step:gate" if "step:gate" in ids else ""
    for e in g.get("edges") or []:
        a, z = e["from"], e["to"]
        if a not in dropped or z in dropped or z not in ids:
            continue
        bid = dropped[a]
        if str(z).startswith(f"state:{bid}:"):
            continue                # the final verdict's moves back: revisions, below
        if z == gate and svc and any(dropped.get(x["from"]) == dropped[a] for x in g.get("edges")
                                     if x["to"] in svc):
            # After the reviews: from them, not past them.
            for s in svc:
                state, taken = _state_of([e])
                ne = _edge(s, z, "handoff", state=state, taken=taken)
                edges.setdefault(ne["id"], ne)
            continue
        for x in exits_of.get(bid, []):
            sink = (by_id.get(x) or {}).get("_sink")
            state, taken = _state_of([sink, e]) if sink else _state_of([e])
            ne = copy.deepcopy(e)
            ne.update(id=f"{e['kind']}:{x}->{z}", state=state)
            ne["from"] = x
            if taken:
                ne["taken"] = taken
            else:
                ne.pop("taken", None)
            if str(ne.get("label") or "").endswith("×" + str(e.get("taken") or "")):
                ne["label"] = str(ne["label"]).rsplit(" ×", 1)[0].rsplit("×", 1)[0].strip()
            was = edges.get(ne["id"])
            if was is None or EDGE_RANK.get(state, 1) > EDGE_RANK.get(was["state"], 1):
                edges[ne["id"]] = ne
    # The final verdict's moves back: from the review card (_review_card), else the final checks.
    src = svc[0] if svc else gate
    final = str((order[-1] if order else {}).get("blueprint") or "")
    for _bid, to, label, e0, title in revisions:
        # Only the final workflow's verdict has the reviews; an earlier loop's verdict is
        # its own, inside it.
        if not src or to not in ids or _bid != final:
            continue
        state, taken = _state_of([e0]) if e0 else ("planned", 0)
        add = _edge(src, to, "revision", label, state=state, taken=taken, title=title,
                    _said=(label.split(": back to ")[0], label.split(": back to ")[-1], 0))
        edges.setdefault(add["id"], add)
    for r in out_rows:
        if r["id"] in loop_rows:
            r["within"] = loop_rows[r["id"]]["within"] or r.get("within") or ""
    if services:
        _review_card(all_nodes, edges, [n["id"] for n in services])
    out = {**{k: v for k, v in g.items() if k not in ("rows", "nodes", "edges", "loops")},
           "rows": out_rows, "nodes": all_nodes, "edges": list(edges.values())}
    return out


# The card of Haskap's review after the steps: the reviewers (and the dependency check) are
# drawn under one "Reviews" card (the independent review), as a lead's helpers are, so one line goes into the
# review, one out of it to the final checks, and its send-back leaves from it.
REVIEW = "verdict:reviews"
# A card's states, the furthest along first, for the review card's own (from its reviewers').
REVIEW_STATES = ("working", "waiting", "queued", "paused", "failed", "blocked", "warning",
                 "interrupted", "stopped", "completed", "skipped", "not_applicable", "not_reached",
                 "planned")


# Puts the reviewers svc under the review card (REVIEW) and joins the lines into and out of
# them on it: each move into a reviewer is one move into the review, each out of one (to the
# final checks) one out of it, and a move back from one leaves from it.
# Side effects: Changes nodes and edges in place.
def _review_card(nodes: list[dict], edges: dict, svc: list[str]) -> None:
    from harness.ui.loop_graph import _blank

    mine = [n for n in nodes if n["id"] in svc]
    seen = [n.get("state") or "planned" for n in mine if not n.get("conditional")] or \
        [n.get("state") or "planned" for n in mine]
    busy = [x for x in seen if x in REVIEW_STATES[:9]]
    state = (busy[0] if busy else "completed" if "completed" in seen and all(
        x in ("completed", "skipped", "not_applicable") for x in seen) else
        "not_reached" if "not_reached" in seen else
        # Every one of them skipped (or not applicable): the review card is too, never planned.
        ("skipped" if "skipped" in seen else "not_applicable")
        if all(x in ("skipped", "not_applicable") for x in seen) else "planned")
    names = [str(n.get("label") or "") for n in mine if not n.get("conditional")]
    card = _blank(REVIEW, kind="check", row="row:services", label="Reviews",
                  sub="Haskap's review", haskap=True, owner="haskap", state=state,
                  planned=state == "planned",
                  detail="Haskap's review of the steps' candidate: " + ", ".join(names)
                  + (" and the dependency check, when a dependency manifest changed."
                     if any(n.get("conditional") for n in mine) else "."))
    nodes.insert(nodes.index(mine[0]), card)
    for j, n in enumerate(mine):
        n.update(parent=REVIEW, order=j)
    for e in list(edges.values()):
        a, z = e["from"], e["to"]
        if (a in svc) == (z in svc):
            continue
        edges.pop(e["id"])
        ne = {**e, "from": REVIEW if a in svc else a, "to": REVIEW if z in svc else z}
        ne["id"] = f"{ne['kind']}:{ne['from']}->{ne['to']}"
        if z in svc and e.get("label"):
            ne["label"] = ""        # its rule is on the dependency check's card
        was = edges.get(ne["id"])
        if was is None or EDGE_RANK.get(ne["state"], 1) > EDGE_RANK.get(was["state"], 1):
            edges[ne["id"]] = ne
    for n in mine:
        e = _edge(REVIEW, n["id"], "delegation", state="done" if n.get("state") in
                  ("completed", "warning", "failed", "blocked") else "planned")
        edges[e["id"]] = e


# Puts a run's records on the view: the rounds a box has used ("Rounds: 2 of up to 3"),
# each step's round ("Round 2 of 3"), the revision edges taken ("sent back once") and
# each step's last move in the view's words.
# Side effects: Changes g's loops, nodes and edges in place.
def _lit(g: dict, machine: dict) -> None:
    by_id = {n["id"]: n for n in g["nodes"]}
    names = {}
    for r in g["rows"]:
        for n in g["nodes"]:
            if n.get("row") == r["id"] and not n.get("parent"):
                # A step by its stage; Haskap's step by its card.
                names.setdefault(n["id"], n["label"] if n.get("kind") == "check" else r["label"])
    for bx in g.get("loops") or []:
        cards = [n for n in g["nodes"] if n.get("row") in bx["rows"] and str(n["id"]).startswith("state:")
                 and not n.get("parent")]
        head = [int(n.get("visits") or 0) for n in cards if n.get("row") == (bx["rows"] or [""])[0]]
        used = max(head or [0])
        most = int(bx.get("max_rounds") or 0)
        bx["round"] = used
        if used and most:
            bx["label"] = f"Rounds: {used} of up to {most}"
        for n in cards:
            v = int(n.get("visits") or 0)
            # (Where an earlier run did its work, or took it up, says more: kept.)
            if v and most and not n.get("in_run") and not n.get("taken_up"):
                n["line"] = f"Round {min(v, most)} of {most}"
            n.pop("tally", None)
    for n in g["nodes"]:
        if not str(n["id"]).startswith("state:"):
            continue
        n.pop("tally", None)
        x = n.get("last_exit")
        if not isinstance(x, dict) or n.get("current"):
            continue
        to = f"state:{n['id'].split(':')[1]}:{x.get('to')}"
        where = names.get(to) or ((by_id.get(to) or {}).get("label"))
        if not where:
            to_card = machine.get(to) or {}
            where = ("Haskap's review" if to_card.get("sub") == "Verdict"
                     else "the report" if to_card.get("label") == "Report written"
                     else str(to_card.get("label") or "the end").lower()
                     if to_card.get("kind") == "outcome" else "the stall diagnosis"
                     if to_card.get("label") == "Stall diagnosed" else to_card.get("label") or "")
        from harness.ui import process_graph

        words = process_graph._guard_words(str(x.get("guard") or ""))
        n["result"] = f"Last: {words[:1].lower() + words[1:]} → {where}" if words else f"Last: → {where}"
    # A loop that ended other than completed: the card where it ended says so (the endings are
    # not cards; the run's header says the whole of it). That is the state whose last move went
    # into the ending: a step's card; for a state that is not a card (the final verdict), the
    # final checks', else the reviews' card, when the run reached them; else the last step its
    # work reached.
    ends = [x for x in machine.values() if x.get("kind") == "outcome" and x.get("visits")
            and x.get("outcome") != "completed" and not x.get("resumed")]
    reached = [by_id[x] for x in ("step:gate", REVIEW) if x in by_id
               and by_id[x].get("state") not in ("planned", "not_reached", "skipped", "queued")]
    for end in ends:
        bid, aim = str(end["id"]).split(":")[1], str(end["id"]).split(":")[-1]
        into = [n for n in machine.values() if str(n.get("id")).startswith(f"state:{bid}:")
                and isinstance(n.get("last_exit"), dict) and n["last_exit"].get("to") == aim]
        src = max(into, key=lambda n: str(n.get("last_at") or ""), default=None)
        frame = src is not None and src["id"] not in by_id and bool(reached)
        mine = [n for n in g["nodes"] if str(n["id"]).startswith(f"state:{bid}:") and not n.get("parent")
                and n.get("visits")]
        last = (reached[0] if frame else by_id[src["id"]] if src is not None and src["id"] in by_id
                else max(mine, key=lambda n: str(n.get("last_at") or ""), default=None))
        if last is not None:
            word = str(end.get("label") or "Ended")
            last["line"] = f"Ended: {word}"
            last["result"] = ((f"The workflow ended here: {word.lower()}. " if frame else
                               f"The workflow ended after this step: {word.lower()}. ")
                              + str(last.get("result") or "")).strip()
    for e in g["edges"]:
        k = int(e.get("taken") or 0)
        if e["kind"] == "revision" and k and e.get("_said"):
            cause, aim, most = e["_said"]
            e["label"] = (f"{cause}: sent back to {aim} {_times(k)}"
                          + (f" (up to {most})" if most else ""))


# Keeps a plan of several workflows foldable: each group holds the view's rows and cards of
# its workflow; one workflow alone is not a group.
# Side effects: Sets g["groups"] in place.
def _groups(g: dict, order: list[dict]) -> None:
    groups = g.get("groups") or []
    if len([p for p in order if p.get("kind") != "service"]) < 2:
        g["groups"] = []
        return
    out = []
    for gr in groups:
        bid = gr.get("blueprint") or ""
        if gr.get("kind") == "verdict":
            rs = [r["id"] for r in g["rows"] if r["id"] == "row:services"]
        elif gr.get("kind") == "loop":
            rs = [r["id"] for r in g["rows"] if r["id"].startswith(f"row:{bid}:")]
        else:
            rs = [r["id"] for r in g["rows"] if r["id"] == f"row:phase:{bid}"]
        mine = [n["id"] for n in g["nodes"] if n.get("row") in rs]
        if rs and mine:
            out.append({**gr, "rows": rs, "nodes": mine})
    g["groups"] = out if len(out) >= 2 else []


__all__: Any = ("view",)
