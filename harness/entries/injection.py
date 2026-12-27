# harness/entries/injection.py
# Purpose: Where Haskap (the one agent) or the person can step into a run, declared by every
#   adapter and delivered the same way for every entry:
#   * between: before and after every entry (always), and between its own steps where its
#     manifest declares a point (``injection.between``: after one of its graph's steps). Before
#     or after an entry, another agent or entry is put into the workflow there (insert), and
#     may pass the work on or send it back to the step before it, at most a stated number of
#     times. Between its own steps, Haskap holds the entry when its live signals show it has
#     finished that step (harness.entries.signals), so Haskap or the person can look, write a
#     note, and let it go on;
#   * running: while it runs, a note the person or Haskap writes goes into its next model
#     request through Haskap's proxy (harness.entries.steering), on every connection whose
#     requests pass the proxy; on one whose do not (a plan's own client on its own sign-in), by
#     an inside point that carries notes; and one step can be held and let go (its way out at
#     the proxy and gates, then its whole jail), as a pause holds the run;
#   * inside: points the project itself has (its hooks, tool calls or MCP servers), declared in
#     ``injection.inside`` and delivered where its adapter already has its hook: a note given
#     with a hook's answer (Claude Code's PreToolUse ``additionalContext``).
#   Also the marks the graph draws (graph_marks) and the declared exceptions of a connection on
#   which a running note cannot be given (``injection.exceptions``, each with its reason, held
#   by tests/entries/test_injection.py as connections are by test_contract.py).
# Used by: harness.entries.manifest (EntryManifest.injection), harness.entries.entry_graph
#   (the marks), harness.entries.run (what delivers a note), harness.host.workflow (insert),
#   harness.ui.host_runs, tests/entries/test_injection.py.

from __future__ import annotations

import copy
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# A point between two of the entry's own steps: after step ``after`` of its graph.
class BetweenPoint(_Strict):
    after: str
    label: str = ""


# A point inside the project: one of its hooks (``at`` hook, its ``event``: PreToolUse), its
# tool calls (tool) or an MCP server's calls (mcp), before the ``tools`` it names; in step
# ``step`` of its graph (the mark is drawn there); what Haskap can give there (``carries``: a
# note, added to what the model sees next).
class InsidePoint(_Strict):
    id: str
    at: Literal["hook", "tool", "mcp", "session"]
    event: str = ""
    tools: tuple[str, ...] = ()
    step: str = ""
    label: str
    carries: tuple[Literal["note"], ...] = ("note",)

    @model_validator(mode="after")
    def _sound(self) -> InsidePoint:
        if not _ID.match(self.id):
            raise ValueError(f"inside point {self.id!r} must be lower-case letters, digits "
                             "and dashes")
        if self.at == "hook" and self.event not in HOOK_EVENTS:
            raise ValueError(f"inside point {self.id}: a hook point names its event "
                             f"({', '.join(HOOK_EVENTS)})")
        if not self.label.strip():
            raise ValueError(f"inside point {self.id} needs a label")
        return self


# A connection on which a note cannot reach the entry while it runs, on purpose, with the plain
# reason its page shows.
class RunningException(_Strict):
    connection: str
    reason: str

    @model_validator(mode="after")
    def _sound(self) -> RunningException:
        from harness.entries.manifest import CONNECTIONS

        if self.connection not in CONNECTIONS:
            raise ValueError(f"injection exception names connection {self.connection!r}")
        if len(self.reason.split()) < 4:
            raise ValueError("an injection exception gives its reason in plain words")
        return self


# The hook events an inside point can be delivered at (where an adapter already has a hook).
HOOK_EVENTS = ("PreToolUse",)


class Injection(_Strict):
    between: tuple[BetweenPoint, ...] = ()
    inside: tuple[InsidePoint, ...] = ()
    exceptions: tuple[RunningException, ...] = ()

    @model_validator(mode="after")
    def _once(self) -> Injection:
        ids = [p.id for p in self.inside]
        if len(set(ids)) != len(ids):
            raise ValueError("injection.inside names a point twice")
        after = [b.after for b in self.between]
        if len(set(after)) != len(after):
            raise ValueError("injection.between names a step twice")
        conns = [x.connection for x in self.exceptions]
        if len(set(conns)) != len(conns):
            raise ValueError("injection.exceptions names a connection twice")
        return self

    # Returns: The inside point that carries notes at a hook, or None.
    def note_hook(self) -> InsidePoint | None:
        return next((p for p in self.inside if p.at == "hook" and "note" in p.carries), None)

    # Returns: The inside point a note is given by where requests do not pass the proxy: its
    #   own session's input (a user turn), else a hook that carries notes; None for none.
    def note_point(self) -> InsidePoint | None:
        return next((p for p in self.inside if p.at == "session" and "note" in p.carries),
                    None) or self.note_hook()


NONE = Injection()


def of(m) -> Injection:
    return getattr(m, "injection", None) or NONE


# Returns: The problems of manifest ``m``'s injection points against its graph: a between
#   point after a step every entry point's graph has, an inside point's step a step it has.
def problems(m) -> list[str]:
    inj = of(m)
    out = []
    if (inj.between or any(p.step for p in inj.inside)) and m.graph is None:
        return ["its injection points name steps of its graph, and it has none"]
    steps = {s for p in m.entry_points for s in m.graph.flow(p.id).step_ids()} \
        if m.graph is not None else set()
    for b in inj.between:
        if b.after not in steps:
            out.append(f"injection.between names {b.after!r}, which is not a step of its graph")
    for p in inj.inside:
        if p.step and p.step not in steps:
            out.append(f"inside point {p.id} is in {p.step!r}, which is not a step of its graph")
    return out


# Returns: How a note written while ``m`` runs on ``connection`` reaches it: ("proxy", "")
#   when its model requests pass Haskap's proxy, ("session:<point>", "") when they do not and
#   it reads its turns from its own session's input (a user turn of its own), ("hook:<point>",
#   "") when a hook of it carries notes, ("", why) when none can (it calls no model, or a declared
#   exception's reason, or the gap's own words when nothing is declared).
def running_delivery(m, connection: str) -> tuple[str, str]:
    from harness.entries import support

    if m.models is None:
        # A skill pack's notes reach its host's run (the host's delivery).
        return "proxy", ""
    if m.models.protocol == "none":
        return "", "it calls no model, so there is no model request to add a note to"
    route = m.models.connections.get(connection)
    if route in (None, "unsupported"):
        return "", "it does not run on this connection"
    gated = route == "native" and support.NATIVE_WAY.get(connection) == "gate"
    if not gated:
        return "proxy", ""
    point = of(m).note_point()
    if point is not None:
        return f"{'session' if point.at == 'session' else 'hook'}:{point.id}", ""
    x = next((x for x in of(m).exceptions if x.connection == connection), None)
    if x is not None:
        return "", " ".join(x.reason.split())
    return "", ("on this connection its requests go through its own sign-in, not Haskap's "
                "proxy, and it has no inside point that carries a note")


# Returns: Whether ``m`` on ``connection`` has a gap in running notes (support.gap's style: what
#   the adapter does not deliver, whatever is declared).
def running_gap(m, connection: str) -> bool:
    how, _why = running_delivery(m, connection)
    if how:
        return False
    return not (m.models is not None and m.models.protocol == "none") and \
        m.models.connections.get(connection) not in (None, "unsupported")


# Returns: Every injection point of ``m``'s entry point ``point_id`` (its first when ""), as
#   its page and the run page list them: [{"id", "kind" (between | running | inside), "where"
#   (before, after, after:<own step>, running, or the inside point's step), "label", "how" (how
#   Haskap delivers it, in words)}].
def points(m, point_id: str = "") -> list[dict]:
    from harness.ui.words import catalog_text, tr

    inj = of(m)
    # (In the person's language: Haskap's own words through tr, the entry's own labels through
    # the catalog's translations.)
    out = [{"id": "before", "kind": "between", "where": "before",
            "label": tr("Before it"), "how": tr("Another agent or entry runs first, and hands it on.")},
           {"id": "after", "kind": "between", "where": "after", "label": tr("After it"),
            "how": tr("Another agent or entry looks at what it made and passes it on, or sends "
                      "it back to it, at most the times you say.")}]
    steps = set(m.graph.flow(point_id or m.entry_points[0].id).step_ids()) \
        if m.graph is not None else set()
    for b in inj.between:
        if b.after in steps:
            out.append({"id": f"after-{b.after}", "kind": "between", "where": f"after:{b.after}",
                        "label": catalog_text(b.label) if b.label else tr("Between its own steps"),
                        "how": tr("Haskap holds it when it has finished this step, so you or "
                                  "Haskap can look, write a note and let it go on.")})
    from harness.entries.manifest import calls_model

    if calls_model(m, point_id or m.entry_points[0].id):
        out.append({"id": "running", "kind": "running", "where": "running",
                    "label": tr("While it works"),
                    "how": tr("A note you or Haskap write goes into its next model request, "
                              "marked as a note and recorded; it can be held and let go.")})
    else:
        out.append({"id": "running", "kind": "running", "where": "running",
                    "label": tr("While it works"),
                    "how": tr("It can be held and let go (it calls no model, so takes no note).")})
    for p in inj.inside:
        event = p.event or p.at
        note = "note" in p.carries
        if p.at == "session":
            how = tr("A note reaches it as a message of yours in its own session.")
        elif p.tools:
            how = tr("At its own {event} before {tools}, Haskap can give it a note.",
                     event=event, tools=", ".join(p.tools)) if note else tr(
                "At its own {event} before {tools}, Haskap checks what it is about to do.",
                event=event, tools=", ".join(p.tools))
        else:
            how = tr("At its own {event}, Haskap can give it a note.", event=event) if note \
                else tr("At its own {event}, Haskap checks what it is about to do.", event=event)
        out.append({"id": p.id, "kind": "inside", "where": p.step or "inside",
                    "label": catalog_text(p.label), "how": how})
    return out


# Places the injection marks of ``m``'s entry point ``point_id`` on graph object ``g``
# (harness.entries.entry_graph.graph_object's nodes and edges), each mark {"id", "kind",
# "label"} in a node's or edge's "inject" list: before it on the moves from what it uses,
# after it on the moves into Haskap's checks, a between point on its step, the running point
# on its agent steps, an inside point on its step (or its first agent step). Also
# g["injection"]: every point (points).
def place_marks(m, point_id: str, g: dict) -> None:
    pts = points(m, point_id)
    g["injection"] = pts
    nodes = {n["id"]: n for n in g["nodes"]}
    for n in g["nodes"]:
        n.setdefault("inject", [])
    for e in g["edges"]:
        e.setdefault("inject", [])
    agents = [n["id"] for n in g["nodes"] if n["id"].startswith("own:") and n["kind"] == "agent"]
    for p in pts:
        mark = {"id": p["id"], "kind": p["kind"], "label": p["label"]}
        w = p["where"]
        if w == "before":
            for e in g["edges"]:
                if e["from"] == "haskap:uses" and e["to"].startswith("own:"):
                    e["inject"].append(mark)
        elif w == "after":
            for e in g["edges"]:
                if e["from"].startswith("own:") and e["to"].startswith("haskap:check") \
                        and e["kind"] != "revision":
                    e["inject"].append(mark)
        elif w == "running":
            for a in agents:
                nodes[a]["inject"].append(mark)
        else:
            where = w.split(":", 1)[1] if w.startswith("after:") else w
            target = f"own:{where}" if f"own:{where}" in nodes else (agents[0] if agents else "")
            if target:
                nodes[target]["inject"].append(mark)


# ------------------------------------------------------------------ into a host workflow

# The outcomes an inserted node sends the work back on: a reviewing agent's revise, an entry
# run as a check's failed.
def _back_when(node: dict) -> list[str]:
    if node.get("type") == "agent" and node.get("verdict_file"):
        return ["revise"]
    if node.get("type") == "entry" and node.get("check") is not None:
        return ["failed"]
    return []


# Puts ``node`` (a host workflow node, as data) into workflow ``data`` (a host workflow, as
# data) after step ``after`` (or before it, ``before``): what that step went on to on its way
# on now goes to the node first, which hands on to it; after a step, the node may send the
# work back to the step, at most ``send_back`` times (a reviewing agent's revise, a check's
# failed), and the step is then given what the node said. A step's failure still goes where it
# went.
# Returns: The new workflow, as data, checked (harness.host.workflow.parse).
# Errors: ValueError when the step is not one, the node's id is taken, the step goes on to more
#   than one next step (where to put it is not clear), or a send-back is asked of a node that
#   cannot send back.
def insert(data: dict, node: dict, *, after: str = "", before: str = "",
           send_back: int = 0) -> dict:
    from harness.host import workflow as hw

    wf = copy.deepcopy(data)
    nodes = wf.get("nodes") or []
    at = after or before
    if bool(after) == bool(before):
        raise ValueError("insert a node after one step or before one")
    step = next((n for n in nodes if n.get("id") == at), None)
    if step is None or step.get("type") not in ("entry", "agent", "extracted"):
        raise ValueError(f"{at!r} is not an entry, agent or extracted step of this workflow")
    nid = str(node.get("id") or "")
    if any(n.get("id") == nid for n in nodes):
        raise ValueError(f"the workflow already has a step {nid!r}")
    edges = wf.setdefault("edges", [])
    onward_words = {"completed", "accept", "passed"}
    if before:
        if send_back:
            raise ValueError("a node put before a step hands on to it; it sends nothing back")
        for e in edges:
            if e.get("to") == at:
                e["to"] = nid
        if wf.get("start") == at:
            wf["start"] = nid
        edges.append({"from": nid, "to": at})
        nodes.append(dict(node))
        return hw.parse(wf).dump()
    mine = [e for e in edges if e.get("from") == at]
    # Onward: the edges taken when the step went well; one with no condition is taken otherwise,
    # so it is onward only when no such edge is (else it is where a failure goes).
    onward = [e for e in mine if set(e.get("when") or ()) & onward_words] or [
        e for e in mine if not e.get("when")]
    targets = {e.get("to") for e in onward}
    if len(targets) != 1:
        raise ValueError(f"{at} goes on to {len(targets)} next steps; put the node after a step "
                         "that goes on to one")
    target = next(iter(targets))
    for e in onward:
        e["to"] = nid
    back = _back_when(node)
    if send_back and not back:
        raise ValueError("only a reviewing agent (with a verdict file) or an entry run as a "
                         "check can send work back")
    if send_back:
        if not 1 <= send_back <= hw.HARD_MAX_EDGE:
            raise ValueError(f"it may send the work back 1 to {hw.HARD_MAX_EDGE} times")
        edges.append({"from": nid, "to": at, "when": back, "max": int(send_back)})
        # The step is given what the node said when it runs again.
        if nid not in (step.get("inputs") or []):
            step["inputs"] = [*(step.get("inputs") or []), nid]
    edges.append({"from": nid, "to": target})
    node = {**node, "inputs": [*(node.get("inputs") or []), *([at] if at not in
                                                              (node.get("inputs") or []) else [])]}
    nodes.append(node)
    return hw.parse(wf).dump()
