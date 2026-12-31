# harness/entries/entry_graph.py
# Purpose: An entry's own steps, drawn by hand in its manifest (its `graph:` section), and the
#   graph object the page's graph renderer (harness/ui/page/graph.js) draws from them, with
#   the same ring Haskap puts around every entry: what it uses, its own steps, Haskap's checks
#   of what it made (by output kind), your decision, and what it produces.
# Used by: harness.entries.manifest (EntryManifest.graph is a Graph), harness.ui.entries_routes
#   (GET /api/catalog/<id>/graph), tests/entries/test_entry_graph.py.
#
# The section is the entry's own steps only, at a high level, in the words of the project
# itself: its agents, its own tool and check steps, steps side by side in one row, rounds
# (a loop box over consecutive rows), the moves back to an earlier step in a round, a step
# that repeats on its own (a loop box round its card: a part at a time, a try again), and a
# step that runs only on a condition. The ring is never written in a manifest: it is made
# here from the entry point (its inputs and outputs), identical for every entry, as the
# controls are. Authoring guide: docs/guides/entries.md, "How an entry is built".
#
# The graph object is drawn as a plan's workflow is (harness.ui.plan_graph's header): "flow" is the order
# its steps stand in, made here from the moves between them (_ordered): one after another, side by side where
# they part and meet again ({"fork", "how": "some" when only those that apply run, "parts"}), an agent's tools
# inside it ({"lead", "how": "uses", "parts"}), and rounds as a box round their steps ({"loop", "title", "why", "flow"}).

from __future__ import annotations

import re

from harness.platform import native
from harness.ui.words import N_, catalog_text, tr, tr_known, tr_n

_RULES = native.part("manifest")

# The edge target that leaves the entry's own steps for Haskap's checks.
END = "end"
# The longest label of a step that repeats (drawn under its card, in its loop box).
REPEAT_WORDS: int = _RULES.REPEAT_WORDS
# What each state is called on the graph (graph.js's own words are used where it has them), in
#   English; the graph object carries them in the person's language (states()).
STATES = {"planned": N_("Planned"), "queued": N_("Queued"), "working": N_("Working"),
          "waiting": N_("Waiting"), "paused": N_("Paused, work saved"),
          "completed": N_("Completed"), "blocked": N_("Finished: blocked"), "failed": N_("Failed"),
          "warning": N_("Finished: not a pass"), "interrupted": N_("Interrupted"),
          "stopped": N_("Stopped"), "skipped": N_("Skipped"), "not_reached": N_("Not reached"),
          "not_seen": N_("Not seen"),
          "not_applicable": N_("Not applicable")}
# Output kinds that are a change to the working copy, which gets Haskap's checks of a change.
CODE_KINDS = frozenset({"files", "candidate", "acceptance-tests"})


# The entry's own steps as its manifest has them, each checked (what each field means and what a graph is
# refused for are Rust: harness/platform/shared/native/src/entries/entry_graph.rs).
Step, Row, Loop, Edge = _RULES.Step, _RULES.Row, _RULES.Loop, _RULES.Edge
# Rows in order, rounds over some of them, and the moves between steps; and the section: a shared default,
# and a whole graph of their own for the entry points that work differently (Graph.flow).
Flow, Graph = _RULES.Flow, _RULES.Graph


# ------------------------------------------------------------------ the graph object


# A card of the graph, with what is given of it.
def _node(**o) -> dict:
    return {"who": "", "state": "planned", "seconds": None, "assignment": "", "detail": "", "line": "", "repeats": "",
            **o}


# Returns: The graph's state names in the person's language.
def states() -> dict[str, str]:
    return {k: tr_known(v) for k, v in STATES.items()}


# Returns: The short tag of a step that runs on a condition (its when_tag, else its rule made
#   an "If ..." phrase), in English as its manifest has it.
def tag_of(s: Step) -> str:
    return s.when_tag.strip() or re.sub(r"^When\b", "If", s.when.strip()).rstrip(".")


# Returns: Every text of graph ``g`` (a manifest's `graph:`) the page shows, in English, for the
#   catalog's translations (harness.ui.words.catalog_keys): its rows', steps' (label, note, what
#   it does, its condition and tag), loops' and moves' words, of its main graph and of each entry
#   point's own.
def texts(g: Graph) -> list[str]:
    out: list[str] = []
    for f in (g, *g.entry_points.values()):
        for r in f.rows:
            out.append(r.label)
            for st in r.steps:
                out += [st.label, st.note, st.does, st.when, tag_of(st) if st.when else ""]
        out += [lp.label for lp in f.loops] + [e.label for e in f.edges]
    return [t for t in out if t and t.strip()]


# Returns: Loop ``lp``'s title in the person's language: its own words, else how many times or
#   rounds.
def _loop_title(lp: Loop) -> str:
    if lp.label.strip():
        return catalog_text(lp.label)
    return tr_n(lp.rounds or 0, "Up to {n} time", "Up to {n} times") if lp.repeats \
        else tr_n(lp.rounds or 0, "Up to {n} round", "Up to {n} rounds")


def _edge(a: str, b: str, kind: str = "handoff", label: str = "") -> dict:
    return {"id": f"{kind}:{a}->{b}", "from": a, "to": b, "kind": kind, "state": "planned",
            "label": label}


def _words(names: list[str]) -> str:
    return names[0] if len(names) == 1 else tr("{list} and {last}", list=", ".join(names[:-1]),
                                                last=names[-1])


# Returns: The name of output kind ``kid`` in the person's language (the catalog's words,
#   harness.ui.words.catalog_text), or the id.
def _kind_name(kid: str) -> str:
    from harness.entries import kinds

    k = kinds.get(kid)
    return catalog_text(k.name) if k else kid


# Returns: Haskap's checks of what entry point ``point`` makes, by output kind, as
#   harness.host.graph._check runs them on a run of one entry: [(id, label, what it does)].
def ring_checks(point) -> list[tuple[str, str, str]]:
    kinds_out = [o.kind for o in point.outputs]
    names = _words(sorted({_kind_name(k) for k in kinds_out}))
    out = [("each", tr("Deliverables checked"),
            tr("Haskap checks each deliverable is what it says it is ({names}), and unchanged "
               "since it was made.", names=names))]
    if any(k in CODE_KINDS for k in kinds_out):
        out.append(("change", tr("Change checked"),
                    tr("Haskap's checks of the change to your files: the tests in the sandbox, "
                       "secrets, dependencies and protected paths, and reviews by another model "
                       "family.")))
        return out
    out.append(("review", tr("Second review"),
                tr("A model of another family than the one it ran on reviews what it made.")))
    if "report" in kinds_out:
        out.append(("quotes", tr("Quotes checked"),
                    tr("Each quotation in the report is looked up in the source it cites.")))
    return out


# Returns: The steps of ``flow`` (a manifest's `graph:`) in the order they stand, as the graph's "flow" has
#   them (see the header; harness/platform/shared/native/src/entries/flow_order.rs); ``why`` ({step id:
#   [reason]}) is why each goes back.
def _ordered(flow: Flow, why: dict[str, list[str]]) -> list[dict]:
    return _RULES.arranged(flow, {lp.id: _loop_title(lp) for lp in flow.loops}, why)


# Returns: The graph object of entry point ``point_id`` (its first when "") of manifest m, in
#   graph.js's format: {run_id, schema, version, run (a preview), nodes, flow (see the header), edges (its
#   moves), states, injection}.
# Errors: LookupError when m has no graph; KeyError for an entry point it does not have.
def graph_object(m, point_id: str = "") -> dict:
    if m.graph is None:
        raise LookupError(f"{m.id} has no graph yet")
    point = next((p for p in m.entry_points if p.id == point_id), None) if point_id \
        else m.entry_points[0]
    if point is None:
        raise KeyError(point_id)
    flow = m.graph.flow(point.id)
    # (Every word is in the person's language: Haskap's own through tr, the entry's own, from
    # its manifest, and the kinds' names through the catalog's translations.)
    repeats = {lp.repeats: _loop_title(lp) for lp in flow.loops if lp.repeats}
    from harness.entries.manifest import workspace_of

    mode = workspace_of(m, point)
    workspace = {"rw": tr("a copy of your files to work on"), "ro": tr("your files, read only"),
                 "none": ""}[mode]
    # (Each kind once: an entry point may take two inputs of one kind.)
    ins = list(dict.fromkeys(_kind_name(i.kind) for i in point.inputs))
    uses_line = {"rw": tr("With a copy of your files"), "ro": tr("With your files, read only"),
                 "none": ""}[mode]
    gives = ", ".join([*ins, *([workspace] if workspace else [])])
    nodes = [_node(id="haskap:uses", kind="io", label=_words(ins) if ins else tr("Your request"),
                   line=uses_line,
                   assignment=tr("What Haskap gives it: {what}.",
                                 what=gives or tr("your request")))]
    # Why each step goes back to an earlier one, and on what condition it goes on.
    moves: dict[tuple[str, bool], list[dict]] = {}
    for e in flow.edges:
        for t in e.to:
            if e.label:
                moves.setdefault((e.from_, e.back), []).append(
                    {"to": "haskap:checks" if t == END else f"own:{t}", "words": catalog_text(e.label)})
    for s in (s for r in flow.rows for s in r.steps):
        cond = {}
        if s.when:
            rule, tag = catalog_text(s.when), catalog_text(tag_of(s))
            cond = {"only": tag, "condition": {"rule": rule, "short": tag, "tag": tag, "required": False,
                                               "rounds": {"0": {"occurred": None,
                                                                "reason": tr("Not decided yet.")}}}}
        nodes.append(_node(id=f"own:{s.id}", kind="agent" if s.kind == "agent" else "check",
                           label=catalog_text(s.label), who=catalog_text(s.note) if s.note else "",
                           line="" if s.note or s.kind != "agent" else tr("{name}'s own step", name=m.name),
                           assignment=catalog_text(s.does), repeats=repeats.get(s.id, ""),
                           goes_back=moves.get((s.id, True), []), goes_on=moves.get((s.id, False), []), **cond))
    nodes.append(_node(id="haskap:checks", kind="check", label=tr("Results checked"),
                       line=tr("Haskap's checks of what the steps made"),
                       own=[{"id": cid, "label": label, "line": does, "state": "planned"}
                            for cid, label, does in ring_checks(point)]))
    nodes.append(_node(
        id="haskap:approve", kind="human", label=tr("Your decision"),
        assignment=tr("Your approval mode, chosen by the send button, decides whether you are "
                      "asked; real-world actions always ask."),
        condition={"rule": tr("When Haskap's checks pass."), "short": tr("If the checks pass"),
                   "tag": tr("If the checks pass"), "required": True,
                   "rounds": {"0": {"occurred": None, "reason": tr("Not decided yet.")}}}))
    required = list(dict.fromkeys(_kind_name(o.kind) for o in point.outputs if o.required))
    optional = [k for k in dict.fromkeys(_kind_name(o.kind) for o in point.outputs if not o.required)
                if k not in required]
    nodes.append(_node(id="haskap:produces", kind="io", label=_words(required) if required
                       else _words(optional),
                       line=tr("To Deliverables") + (
                           " · " + tr("if made: {kinds}", kinds=_words(optional))
                           if required and optional else ""),
                       assignment=tr("What it made, checked, in the run's Deliverables.")))
    edges = []
    reached = {t for e in flow.edges if not e.back for t in e.to}
    # A step with any move of its own (on, or back into its round) is not led to the end.
    onward = {e.from_ for e in flow.edges}
    edges += [_edge("haskap:uses", f"own:{sid}") for sid in flow.step_ids() if sid not in reached]
    for e in flow.edges:
        edges += [_edge(f"own:{e.from_}", "haskap:checks" if t == END else f"own:{t}",
                        "revision" if e.back else "handoff", catalog_text(e.label)) for t in e.to]
    edges += [_edge(f"own:{sid}", "haskap:checks") for sid in flow.step_ids() if sid not in onward]
    edges.append(_edge("haskap:checks", "haskap:approve", label=tr("If the checks pass")))
    edges.append(_edge("haskap:approve", "haskap:produces"))
    rid = f"catalog-{m.id}"
    why = {s: [x["words"] for x in them] for (s, back), them in moves.items() if back}
    g = {"nodes": nodes, "edges": edges,
         "flow": [{"card": "haskap:uses"}, *_ordered(flow, why),
                  *({"card": f"haskap:{k}"} for k in ("checks", "approve", "produces"))]}
    # Where Haskap or the person can step in: each step and move it is at.
    from harness.entries import injection

    injection.place_marks(m, point.id, g)
    return {"run_id": rid, "injection": g["injection"], "schema": 1, "version": f"{m.id}:{point.id}:{m.pin[:12]}",
            "run": {"id": rid, "status": "planned", "phase": "planned", "label": tr("Planned"),
                    "running": False, "started": "", "ended": "", "state": "planned", "preview": True},
            "nodes": nodes, "flow": g["flow"], "edges": edges, "states": states()}
