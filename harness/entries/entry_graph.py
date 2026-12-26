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

from __future__ import annotations

import itertools
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from harness.ui.words import N_, catalog_text, tr, tr_known, tr_n

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
# The edge target that leaves the entry's own steps for Haskap's checks.
END = "end"
# What each state is called on the graph (graph.js's own words are used where it has them), in
#   English; the graph object carries them in the person's language (states()).
STATES = {"planned": N_("Planned"), "queued": N_("Queued"), "working": N_("Working"),
          "waiting": N_("Waiting"), "paused": N_("Paused, work saved"),
          "completed": N_("Completed"), "blocked": N_("Finished: blocked"), "failed": N_("Failed"),
          "warning": N_("Finished: not a pass"), "interrupted": N_("Interrupted"),
          "stopped": N_("Stopped"), "skipped": N_("Skipped"), "not_reached": N_("Not reached"),
          "not_seen": N_("Not seen"),
          "not_applicable": N_("Not applicable")}
# The longest label of a step that repeats (drawn under its card, in its loop box).
REPEAT_WORDS = 36
# Output kinds that are a change to the working copy, which gets Haskap's checks of a change.
CODE_KINDS = frozenset({"files", "candidate", "acceptance-tests"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def _ident(v: str, what: str) -> str:
    if not _ID.match(v):
        raise ValueError(f"{what} {v!r} must be lower-case letters, digits and dashes")
    return v


# One of the entry's own steps.
class Step(_Strict):
    id: str
    # agent: one of the project's agents (or its agent at one stage of its work); tool: a
    # program step of the project's own (a build, a render, an export); check: the project's
    # own check of its work.
    kind: Literal["agent", "tool", "check"]
    label: str
    # What it does, in a sentence (the step's details on the graph).
    does: str = ""
    # A short line on its card; an agent's default is "<entry name>'s own step".
    note: str = ""
    # It runs only on this condition: the rule in a sentence ("When ..."), and its short form
    # on the card (default: the rule as "If ...").
    when: str = ""
    when_tag: str = ""

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if v == END:
            raise ValueError(f"a step cannot be called {END!r} (the way out to Haskap's checks)")
        return _ident(v, "step id")

    @model_validator(mode="after")
    def _words(self) -> Step:
        if not self.label.strip():
            raise ValueError(f"step {self.id!r} needs a label")
        if self.when_tag and not self.when:
            raise ValueError(f"step {self.id!r}: when_tag is the short form of its when")
        return self


# One stage: its steps, side by side.
class Row(_Strict):
    id: str
    label: str
    steps: tuple[Step, ...]

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _ident(v, "row id")

    @model_validator(mode="after")
    def _some(self) -> Row:
        if not self.steps:
            raise ValueError(f"row {self.id!r} has no steps")
        if not self.label.strip():
            raise ValueError(f"row {self.id!r} needs a label")
        return self


# Rounds over consecutive rows (rows), or one step repeated on its own (repeats: its id, a
# part at a time, a try again): "Up to N rounds" ("Up to N times") when the project bounds them
# (rounds), else its own words for when they end (label).
class Loop(_Strict):
    id: str
    rows: tuple[str, ...] = ()
    repeats: str = ""
    rounds: int | None = Field(default=None, ge=2, le=100)
    label: str = ""

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _ident(v, "loop id")

    @model_validator(mode="after")
    def _named(self) -> Loop:
        if self.rows and self.repeats:
            raise ValueError(f"loop {self.id!r} is rounds over rows or one step repeated "
                             "(repeats), not both")
        if not self.rows and not self.repeats:
            raise ValueError(f"loop {self.id!r} names no rows (or the step it repeats)")
        if self.rounds is None and not self.label.strip():
            what = "times" if self.repeats else "rounds"
            raise ValueError(f"loop {self.id!r} says how many {what} (rounds) or when they end "
                             "(label)")
        if self.repeats and len(self.title) > REPEAT_WORDS:
            raise ValueError(f"loop {self.id!r}: a repeat's label is drawn round its card, so "
                             f"keep it to {REPEAT_WORDS} characters (the rest goes in the "
                             "step's does)")
        return self

    @property
    def title(self) -> str:
        return self.label.strip() or (f"Up to {self.rounds} times" if self.repeats
                                      else f"Up to {self.rounds} rounds")


# A move from one step to the next (to: one step, several, or "end"); back: a move to an
# earlier step within rounds, with its reason as the label.
class Edge(_Strict):
    from_: str = Field(alias="from")
    to: tuple[str, ...]
    label: str = ""
    back: bool = False

    @field_validator("to", mode="before")
    @classmethod
    def _to(cls, v):
        return (v,) if isinstance(v, str) else v


# The entry's own steps: rows in order, rounds over some of them, and the moves between steps.
# A step no move reaches is where the entry starts (after what it uses); a step with no move
# on leads to Haskap's checks, as does a move to "end". A step whose only moves are back into
# its round leads nowhere else (an agent's tool, back to the agent each time), so from every
# step some way must lead on to the end.
class Flow(_Strict):
    rows: tuple[Row, ...]
    loops: tuple[Loop, ...] = ()
    edges: tuple[Edge, ...] = ()

    @model_validator(mode="after")
    def _coherent(self) -> Flow:
        if not self.rows:
            raise ValueError("a graph has at least one row")
        rows = [r.id for r in self.rows]
        if len(rows) != len(set(rows)):
            raise ValueError("row ids must be unique")
        row_of: dict[str, int] = {}
        for i, r in enumerate(self.rows):
            for s in r.steps:
                if s.id in row_of:
                    raise ValueError(f"step id {s.id!r} is used twice")
                row_of[s.id] = i
        loop_of: dict[int, str] = {}
        repeated: set[str] = set()
        for lp in self.loops:
            if lp.repeats:
                # One step repeated on its own: no rows of its own, and no move back (its
                # repeats are drawn round it).
                if lp.repeats not in row_of:
                    raise ValueError(f"loop {lp.id!r} repeats {lp.repeats!r}, which is not a step")
                if lp.repeats in repeated:
                    raise ValueError(f"step {lp.repeats!r} is repeated by two loops")
                repeated.add(lp.repeats)
                continue
            missing = [r for r in lp.rows if r not in rows]
            if missing:
                raise ValueError(f"loop {lp.id!r} names rows it does not have: {missing}")
            at = sorted(rows.index(r) for r in lp.rows)
            if len(set(at)) != len(at) or at != list(range(at[0], at[0] + len(at))):
                raise ValueError(f"loop {lp.id!r}: its rows must be consecutive, each once")
            for i in at:
                if i in loop_of:
                    raise ValueError(f"row {rows[i]!r} is in two loops")
                loop_of[i] = lp.id
        if len({lp.id for lp in self.loops}) != len(self.loops):
            raise ValueError("loop ids must be unique")
        seen: set[tuple[str, str]] = set()
        looped: set[str] = set()
        forward: dict[str, list[str]] = {s: [] for s in row_of}
        moves: dict[str, list[str]] = {s: [] for s in row_of}
        for e in self.edges:
            if e.from_ not in row_of:
                raise ValueError(f"an edge starts at {e.from_!r}, which is not a step")
            if not e.to:
                raise ValueError(f"the edge from {e.from_!r} goes nowhere")
            for t in e.to:
                if t != END and t not in row_of:
                    raise ValueError(f"the edge from {e.from_!r} goes to {t!r}, which is not "
                                     f"a step (or {END!r})")
                if (e.from_, t) in seen:
                    raise ValueError(f"the edge {e.from_!r} -> {t!r} is given twice")
                seen.add((e.from_, t))
                moves[e.from_].append(t)
                if t == e.from_:
                    raise ValueError(f"the edge from {e.from_!r} goes to itself")
                if e.back:
                    if t == END:
                        raise ValueError(f"a move back from {e.from_!r} goes to an earlier "
                                         "step, not to the end")
                    a, b = row_of[e.from_], row_of[t]
                    if b > a:
                        raise ValueError(f"the move back {e.from_!r} -> {t!r} goes forward")
                    if loop_of.get(a) is None or loop_of.get(a) != loop_of.get(b):
                        raise ValueError(f"the move back {e.from_!r} -> {t!r} is within one "
                                         "loop's rows (a round repeated)")
                    if not e.label.strip():
                        raise ValueError(f"the move back {e.from_!r} -> {t!r} says why "
                                         "(label)")
                    looped.add(loop_of[a])
                elif t != END:
                    if row_of[t] < row_of[e.from_]:
                        raise ValueError(f"the edge {e.from_!r} -> {t!r} goes to an earlier "
                                         "row: a move back is marked back: true")
                    forward[e.from_].append(t)
        for lp in self.loops:
            if lp.rows and lp.id not in looped:
                raise ValueError(f"loop {lp.id!r} has no move back within it (back: true)")
        # Forward moves never come round to where they started.
        state: dict[str, int] = {}

        def visit(n: str) -> None:
            state[n] = 1
            for t in forward[n]:
                if state.get(t) == 1:
                    raise ValueError(f"the moves forward come back round to {t!r}: a move "
                                     "back is marked back: true")
                if t not in state:
                    visit(t)
            state[n] = 2

        for n in forward:
            if n not in state:
                visit(n)
        # From every step, its moves (forward or back) lead on to the end: a round always has
        # a way out. A step with no move at all leads there itself.
        ends = {n for n, to in moves.items() if not to or END in to}
        changed = True
        while changed:
            changed = False
            for n, to in moves.items():
                if n not in ends and any(t in ends for t in to):
                    ends.add(n)
                    changed = True
        stuck = [n for n in moves if n not in ends]
        if stuck:
            raise ValueError(f"no move ever leads on from {stuck} to the end (a round needs a "
                             f"way out: a move to {END!r}, or a step with no move on)")
        return self

    # Returns: The ids of its steps in row order.
    def step_ids(self) -> list[str]:
        return [s.id for r in self.rows for s in r.steps]


# The section: a shared default, and a whole graph of their own for the entry points that
# work differently (by entry point id).
class Graph(Flow):
    entry_points: dict[str, Flow] = {}

    # Returns: The flow drawn for entry point ``point_id``.
    def flow(self, point_id: str) -> Flow:
        return self.entry_points.get(point_id, self)


# ------------------------------------------------------------------ the graph object


def _node(**o) -> dict:
    n = {"parent": None, "attached_to": None, "role": "", "agent": "", "step": "",
         "state": "planned", "planned": False, "conditional": False, "model": {},
         "connection": {}, "planned_model": {}, "planned_connection": {}, "history": [],
         "progress": {"requests": None, "tool_calls": 0}, "start": "", "end": "",
         "elapsed_s": None, "result": "", "result_tone": "", "assignment": "", "detail": "",
         "links": [], "runs": [], "round": 0, "rounds": 0, "claim": {},
         "model_recorded": False, "tools": [], "candidates": [], "sub": "", "line": "",
         "repeats": ""}
    n.update(o)
    return n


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
#   harness.host.graph._check runs them on a run of one entry: [(id, label, its line on the
#   card, what it does)].
def ring_checks(point) -> list[tuple[str, str, str, str]]:
    kinds_out = [o.kind for o in point.outputs]
    names = _words(sorted({_kind_name(k) for k in kinds_out}))
    out = [("each", tr("Deliverables checked"), "",
            tr("Haskap checks each deliverable is what it says it is ({names}), and unchanged "
               "since it was made.", names=names))]
    if any(k in CODE_KINDS for k in kinds_out):
        out.append(("change", tr("Change checked"), tr("Tests, secrets, reviews"),
                    tr("Haskap's checks of the change to your files: the tests in the sandbox, "
                       "secrets, dependencies and protected paths, and reviews by another model "
                       "family.")))
        return out
    out.append(("review", tr("Second review"), tr("Another model family"),
                tr("A model of another family than the one it ran on reviews what it made.")))
    if "report" in kinds_out:
        out.append(("quotes", tr("Quotes checked"), tr("Against their sources"),
                    tr("Each quotation in the report is looked up in the source it cites.")))
    return out


# Returns: The graph object of entry point ``point_id`` (its first when "") of manifest m, in
#   graph.js's format: {run_id, schema, version, run (a preview), rows, loops, nodes, edges,
#   states, available, standing}.
# Errors: LookupError when m has no graph; KeyError for an entry point it does not have.
def graph_object(m, point_id: str = "") -> dict:
    if m.graph is None:
        raise LookupError(f"{m.id} has no graph yet")
    point = next((p for p in m.entry_points if p.id == point_id), None) if point_id \
        else m.entry_points[0]
    if point is None:
        raise KeyError(point_id)
    flow = m.graph.flow(point.id)
    loop_of = {r: lp for lp in flow.loops for r in lp.rows}
    # A step repeated on its own: its loop drawn round its card (graph.js `repeats`).
    # (Every word is in the person's language: Haskap's own through tr, the entry's own, from
    # its manifest, and the kinds' names through the catalog's translations.)
    repeats = {lp.repeats: _loop_title(lp) for lp in flow.loops if lp.repeats}
    rows = [{"id": "row:uses", "label": tr("Uses"), "within": ""}]
    rows += [{"id": f"row:own-{r.id}", "label": catalog_text(r.label),
              "within": f"loop:{loop_of[r.id].id}" if r.id in loop_of else ""}
             for r in flow.rows]
    rows += [{"id": "row:checks", "label": tr("Haskap checks"), "within": ""},
             {"id": "row:approve", "label": tr("Your decision"), "within": ""},
             {"id": "row:produces", "label": tr("Deliverables"), "within": ""}]
    loops = [{"id": f"loop:{lp.id}", "label": _loop_title(lp),
              "rows": [f"row:own-{r}" for r in lp.rows], "round": 0,
              "max_rounds": lp.rounds or 0, "rounds": []} for lp in flow.loops if lp.rows]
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
                   line=uses_line, row="row:uses", order=1,
                   assignment=tr("What Haskap gives it: {what}.",
                                 what=gives or tr("your request")))]
    order = 10
    for r in flow.rows:
        for s in r.steps:
            graph_kind = "agent" if s.kind == "agent" else "check"
            note = catalog_text(s.note) if s.note else (
                tr("{name}'s own step", name=m.name) if s.kind == "agent" else "")
            cond = {}
            if s.when:
                rule, tag = catalog_text(s.when), catalog_text(tag_of(s))
                cond = {"conditional": True,
                        "condition": {"rule": rule, "short": tag, "tag": tag, "required": False,
                                      "rounds": {"0": {"occurred": None,
                                                       "reason": tr("Not decided yet.")}}}}
            nodes.append(_node(id=f"own:{s.id}", kind=graph_kind, label=catalog_text(s.label),
                               sub=note if graph_kind == "agent" else "",
                               line=note if graph_kind == "check" else "",
                               row=f"row:own-{r.id}", order=order,
                               assignment=catalog_text(s.does),
                               repeats=repeats.get(s.id, ""), **cond))
            order += 1
        order += 10 - order % 10
    checks = ring_checks(point)
    for i, (cid, label, line, does) in enumerate(checks):
        nodes.append(_node(id=f"haskap:check-{cid}", kind="check", label=label, line=line,
                           row="row:checks", order=100 + i, assignment=does))
    nodes.append(_node(
        id="haskap:approve", kind="human", label=tr("Your approval"), row="row:approve",
        order=200, conditional=True,
        assignment=tr("Your approval mode, chosen by the send button, decides whether you are "
                      "asked; real-world actions always ask."),
        condition={"rule": tr("When Haskap's checks pass."), "short": tr("If the checks pass"),
                   "tag": tr("If the checks pass"), "required": True,
                   "rounds": {"0": {"occurred": None, "reason": tr("Not decided yet.")}}}))
    required = list(dict.fromkeys(_kind_name(o.kind) for o in point.outputs if o.required))
    optional = [k for k in dict.fromkeys(_kind_name(o.kind) for o in point.outputs if not o.required)
                if k not in required]
    nodes.append(_node(id="haskap:produces", kind="io", label=_words(required) if required
                       else _words(optional), row="row:produces", order=300,
                       line=tr("To Deliverables") + (
                           " · " + tr("if made: {kinds}", kinds=_words(optional))
                           if required and optional else ""),
                       assignment=tr("What it made, checked, in the run's Deliverables.")))
    edges = []
    reached = {t for e in flow.edges if not e.back for t in e.to}
    # A step with any move of its own (on, or back into its round) is not led to the end.
    onward = {e.from_ for e in flow.edges}
    first_check = f"haskap:check-{checks[0][0]}"
    for sid in flow.step_ids():
        if sid not in reached:
            edges.append(_edge("haskap:uses", f"own:{sid}"))
    # Moves back to one step for one reason (each of an agent's tools, back to it) say it
    # once, as does one move to several steps.
    said: set[tuple[str, str]] = set()
    for e in flow.edges:
        for i, t in enumerate(e.to):
            if e.back:
                words = "" if (t, e.label) in said else catalog_text(e.label)
                said.add((t, e.label))
                edges.append(_edge(f"own:{e.from_}", f"own:{t}", "revision", words))
            else:
                edges.append(_edge(f"own:{e.from_}", first_check if t == END else f"own:{t}",
                                   label="" if i else catalog_text(e.label)))
    for sid in flow.step_ids():
        if sid not in onward:
            edges.append(_edge(f"own:{sid}", first_check))
    for (a, *_x), (b, *_y) in itertools.pairwise(checks):
        edges.append(_edge(f"haskap:check-{a}", f"haskap:check-{b}"))
    edges.append(_edge(f"haskap:check-{checks[-1][0]}", "haskap:approve",
                       label=tr("If the checks pass")))
    edges.append(_edge("haskap:approve", "haskap:produces"))
    rid = f"catalog-{m.id}"
    g = {"rows": rows, "loops": loops, "nodes": nodes, "edges": edges}
    # Where Haskap or the person can step in: a small mark on each step and move it is at.
    from harness.entries import injection

    injection.place_marks(m, point.id, g)
    return {"run_id": rid, "injection": g["injection"], "schema": 1, "version": f"{m.id}:{point.id}:{m.pin[:12]}",
            "run": {"id": rid, "status": "planned", "phase": "planned", "label": tr("Planned"),
                    "running": False, "started": "", "ended": "", "working": 0, "team": True,
                    "state": "planned", "current_round": 0, "fault": None, "incomplete": [],
                    "preview": True},
            "rows": rows, "loops": loops, "nodes": nodes, "edges": edges, "states": states(),
            "available": [], "standing": None}
