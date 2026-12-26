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


# Returns: The steps of ``flow`` (a manifest's `graph:`) in the order they stand, as the graph's "flow" has it
#   (see the header), each step as {"card": its id}; ``why`` ({step id: [reason]}) is why each goes back.
def _ordered(flow: Flow, why: dict[str, list[str]]) -> list[dict]:
    steps = {s.id: s for r in flow.rows for s in r.steps}
    order = list(steps)
    on: dict[str, list[str]] = {s: [] for s in order}
    back: dict[str, list[str]] = {s: [] for s in order}
    for e in flow.edges:
        (back if e.back else on)[e.from_] += e.to
    # (A step with no move on leads to the end; one whose only moves are back into its round, nowhere else.)
    goes = {s: to or ([] if back[s] else [END]) for s, to in on.items()}

    # An agent that uses tools in rounds: they are inside it.
    tools: dict[str, list[str]] = {}
    inner: set[str] = set()
    for lp in flow.loops:
        rows = [[s.id for s in r.steps] for r in flow.rows if r.id in lp.rows]
        if len(rows) == 2 and len(rows[0]) == 1 and steps[rows[0][0]].kind == "agent" and all(
                not on[x] and back[x] == rows[0] for x in rows[1]):
            tools[rows[0][0]] = rows[1]
            inner.add(lp.id)
    skip = {x for mine in tools.values() for x in mine}
    for a in tools:
        goes[a] = [x for x in goes[a] if x not in skip] or [END]

    def fork(parts: list[list[dict]]) -> dict:
        some = any(steps[_ids(p)[0]].when for p in parts)
        return {"fork": "fork:" + _ids(parts[0])[0], "how": "some" if some else "", "parts": parts}

    # Everything ``sid`` can lead to, itself too.
    def reach(sid: str) -> set[str]:
        seen, todo = set(), [sid]
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo += goes.get(x, [])
        return seen

    # The steps from ``starts`` up to ``stop``. Errors: ValueError where the ways between them cross.
    def between(starts: list[str], stop: str) -> list[dict]:
        out: list[dict] = []
        while True:
            starts = list(dict.fromkeys(starts))
            if len(starts) > 1:
                starts = [s for s in starts if s != stop]
            if starts in ([stop], []):
                return out
            if starts == [END]:
                raise ValueError("one way goes past where they meet")
            if len(starts) == 1:
                out.append({"card": starts[0]})
                starts = goes[starts[0]] or [stop]
                continue
            both = set.intersection(*(reach(s) for s in starts))
            # (Where one of them leads into another, that one is where they meet.)
            meet = min(both, key=lambda x: order.index(x) if x != END else len(order), default=stop)
            parts = [p for s in starts if s != meet and (p := between([s], meet))]
            every = [x for p in parts for x in _ids(p)]
            if len(every) != len(set(every)):
                raise ValueError("the ways cross")
            out += parts[0] if len(parts) == 1 else [fork(parts)]
            starts = [meet]

    # The same by its rows: a row's steps one after another where one leads to the next, else side by side.
    def by_rows() -> list[dict]:
        out: list[dict] = []
        for r in flow.rows:
            chains: list[list[str]] = []
            for s in r.steps:
                if s.id in skip:
                    continue
                before = next((c for c in chains if s.id in goes[c[-1]]), None)
                if before is None:
                    chains.append([s.id])
                else:
                    before.append(s.id)
            parts = [[{"card": x} for x in c] for c in chains]
            out += [fork(parts)] if len(parts) > 1 else parts[0] if parts else []
        return out

    # ``items`` with the steps that repeat in a box each. Errors: ValueError where a round's steps do not stand
    #   one after another.
    def boxed(items: list[dict]) -> list[dict]:
        if set(_ids(items)) != set(order) - skip:
            raise ValueError("a step is left out")
        for lp in flow.loops:
            if lp.repeats or lp.id in inner:
                continue
            mine = {s.id for r in flow.rows if r.id in lp.rows for s in r.steps} - skip
            at = [i for i, it in enumerate(items) if set(_ids([it])) & mine]
            if set(_ids(items[at[0]:at[-1] + 1])) != mine:
                raise ValueError(f"the steps of {lp.id} do not stand together")
            said = list(dict.fromkeys(w for s in order if s in mine for w in why.get(s, []) if w))
            items[at[0]:at[-1] + 1] = [{"loop": "loop:" + lp.id, "title": _loop_title(lp), "why": " · ".join(said),
                                        "flow": items[at[0]:at[-1] + 1]}]
        return items

    led = {x for s in order if s not in skip for x in goes[s]}
    try:
        items = boxed(between([s for s in order if s not in skip and s not in led], END))
    except ValueError:
        items = boxed(by_rows())

    # Each agent with its tools inside it.
    def put(them: list[dict]) -> list[dict]:
        out = []
        for it in them:
            if it.get("card") in tools:
                out.append({"lead": it["card"], "how": "uses", "parts": [[{"card": x}] for x in tools[it["card"]]]})
            elif "parts" in it:
                out.append({**it, "parts": [put(p) for p in it["parts"]]})
            else:
                out.append({**it, "flow": put(it["flow"])} if "flow" in it else it)
        return out

    return put(items)


# Returns: The ids of the steps in ``items`` (_ordered's), in the order they stand.
def _ids(items: list[dict]) -> list[str]:
    out = []
    for it in items:
        out += [it[k] for k in ("card", "lead") if k in it]
        out += [x for p in it.get("parts", ()) for x in _ids(p)] + _ids(it.get("flow", []))
    return out


# Returns: ``items`` (_ordered's) as the graph object's flow has them: its steps' node ids, each part named.
def _flow(items: list[dict]) -> list[dict]:
    out = []
    for it in items:
        new = {**it, **{k: "own:" + it[k] for k in ("card", "lead") if k in it}}
        if "parts" in it:
            name = it.get("fork") or new["lead"]
            new["parts"] = [{"id": f"{name}/{i}", "label": "", "machine": "", "state": "planned", "flow": _flow(p)}
                            for i, p in enumerate(it["parts"])]
        if "flow" in it:
            new["flow"] = _flow(it["flow"])
        out.append(new)
    return out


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
         "flow": [{"card": "haskap:uses"}, *_flow(_ordered(flow, why)),
                  *({"card": f"haskap:{k}"} for k in ("checks", "approve", "produces"))]}
    # Where Haskap or the person can step in: each step and move it is at.
    from harness.entries import injection

    injection.place_marks(m, point.id, g)
    return {"run_id": rid, "injection": g["injection"], "schema": 1, "version": f"{m.id}:{point.id}:{m.pin[:12]}",
            "run": {"id": rid, "status": "planned", "phase": "planned", "label": tr("Planned"),
                    "running": False, "started": "", "ended": "", "state": "planned", "preview": True},
            "nodes": nodes, "flow": g["flow"], "edges": edges, "states": states()}
