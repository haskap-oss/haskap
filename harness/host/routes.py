# harness/host/routes.py
# Purpose: Runs the routes of a routes node (harness.host.workflow.RoutesNode) at the same time
#   and brings their work together. Each route is driven as a run of its own steps: its own
#   LangGraph graph and checkpoint, on its own copy of the run's working copy
#   (harness.host.route_copies) and, when the plan names one, on its own machine. They share the
#   one process, model proxy, budget ledger, entry broker, audit log and journal of the run, so
#   another route costs its agents' memory and almost none of Haskap's.
# Used by: harness.host.graph (the action of a routes node), harness.host.lead (each member of a team
#   an agent leads is a RouteRun), tests/host/test_routes.py.
#
# What each route does on its own:
#   * a route that fails or stops does not stop the others: they finish, what finished is
#     brought together, and the node then ends failed, saying which route did not finish;
#   * a step whose machine is full of the steps beside it waits its turn there
#     (harness.machines.beside), and its route says so;
#   * a pause the person asks for stops every route between its steps;
#   * a route that needs the person (a checkpoint, a used-up allowance, a machine that is gone)
#     waits, and the others go on as far as they can. Then the run waits, and the answer goes to
#     the step that asked and to no other: every question has a number of its own ("ask"),
#     because LangGraph gives answers back by their order alone.
#
# Bringing the work together: the routes in the plan's order, each merged into the run's working
# copy. Where two changed the same place, an agent is given the conflict once; when it is not
# settled, the person decides. Haskap's checks after the routes then judge the whole.
#
# Files, in <run>/host/routes/<node>-<visit>/:
#   state.json        {"base", "asked", "asks": {route: n}, "merged": {route: {...}}, "pending",
#                     "tries": {route: {"n", "note", "unmarked"}}}
#   <route>/          its working copy (workspace) and checkpoint (checkpoint.json)
#   run.git, <route>.git   Haskap's snapshots (harness.host.route_copies)
# A resumed run reads them, so a finished route is not run again and a merge is not made twice.

from __future__ import annotations

import contextlib
import contextvars
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from langgraph.errors import GraphRecursionError
from langgraph.types import Command, interrupt

from harness.host import route_copies
from harness.host import workflow as hw
from harness.record import events
from harness.runtime import file_lock

FOLDER = "routes"
STATE = "state.json"
# The kinds of a question that only need the run to be resumed, not decided.
WAITS = ("budget", "machine")


# Where a route's own run stands: "ended" (halt: how), "asking" (ask: what of the person) or
# "paused" (the person asked the run to pause).
@dataclass
class Stand:
    status: str
    values: dict
    halt: dict | None = None
    ask: dict | None = None

    @property
    def done(self) -> bool:
        return self.status == "ended" and (self.halt or {}).get("kind") == "completed"


# One route of routes node ``node`` on its ``visit``, driven on its own copy and checkpoint.
class RouteRun:

    def __init__(self, run, node, visit: int, route: hw.Route, folder: Path, start: dict,
                 max_steps: int) -> None:
        from harness.host import graph

        self.route, self.workspace = route, folder / route.id / "workspace"
        self.start = start

        # Every event of the route's steps is the run's; an end node ends the route alone, so
        # it is not a step of the run.
        def record(event) -> None:
            if not (isinstance(event, events.HostStep) and event.node_type == "end"):
                run.record(event)

        self.run = replace(run, workspace=self.workspace if run.workspace is not None else None,
                           workflow=hw.route_workflow(run.workflow, route, max_steps),
                           machine=_machine(run, route), record=record, live=False,
                           waits=lambda machine: said(run, node, visit, route, "waiting",
                                                       machine=machine),
                           thread_id=f"{node.id}-{visit}-{route.id}")
        self.graph = graph.build(self.run, graph.FileSaver(folder / route.id / graph.CHECKPOINT))
        self.config = {"configurable": {"thread_id": self.run.thread_id},
                       "recursion_limit": max_steps + 10}

    # Returns: Where the route stands, from its checkpoint; None when it has not started.
    def stand(self) -> Stand | None:
        snap = self.graph.get_state(self.config)
        if not snap.values:
            return None
        values = dict(snap.values)
        if snap.interrupts:
            return Stand("asking", values, ask=dict(snap.interrupts[0].value or {}))
        if snap.next:
            return Stand("paused", values)
        return Stand("ended", values, halt=values.get("halt") or {
            "kind": "completed", "detail": "the route reached its end"})

    # Drives the route until it ends, asks for the person, is told to stop or the run is paused;
    #   ``answer``: the person's to the question it waits with.
    # Returns: Where it stands then.
    def drive(self, answer: dict | None = None) -> Stand:
        from harness.runtime import pause_request

        now = self.stand()
        if now is not None and (now.status == "ended"
                                or now.status == "asking" and answer is None):
            return now

        def paused() -> bool:
            return bool(pause_request.pause_requested(Path(self.run.run_dir))) or self.run.stopped()

        inp = self.start if now is None else Command(resume=answer) if answer is not None else None
        if now is None and paused():
            return Stand("paused", {})
        try:
            for _ in self.graph.stream(inp, self.config, stream_mode="updates",
                                       durability="sync"):
                if paused():
                    break
        except GraphRecursionError:
            return Stand("ended", dict(self.graph.get_state(self.config).values or {}),
                         halt={"kind": "resources_exhausted",
                               "detail": "the workflow's bound of steps was reached"})
        return self.stand()


# Returns: The machine route ``route``'s steps run on when they name none: its own, else the
#   run's ("" for this computer).
def _machine(run, route: hw.Route) -> str:
    if route.machine is None:
        return run.machine
    return "" if route.machine == "local" else route.machine


# Runs routes node ``node``: every route at the same time, then their work brought together.
# Returns: The node's result: outcome completed or failed, with each route's own under
#   "routes", and under "merge" what the routes' steps add to the run's state.
def run_routes(run, journal, node, visit: int, results: dict, state: dict) -> dict:
    from harness.host import graph

    folder = run.host_dir / FOLDER / f"{node.id}-{visit}"
    copies = route_copies.Copies(folder, leave_out=(".env",) if run.run_keys else ())
    held = State(folder / STATE)
    try:
        _copy_out(run, node, folder, copies, held)
    except (route_copies.CopiesError, OSError) as exc:
        return graph._failed(f"the routes could not be given their working copies: {exc}")
    # A route's steps go on counting their visits, and see what came before the routes.
    start = {"results": results, "visits": dict(state.get("visits") or {}),
             "taken": dict(state.get("taken") or {}), "steps": 0, "trail": []}
    left = max(1, run.workflow.max_steps - int(state.get("steps") or 0) - 1)
    routes = {r.id: RouteRun(run, node, visit, r, folder, start, left) for r in node.routes}
    answers: dict[str, dict] = {}
    while True:
        stands = _drive_all(run, node, visit, routes, answers, held)
        asking = {k: s for k, s in stands.items() if s.status == "asking"}
        if not asking and any(s.status == "paused" for s in stands.values()):
            interrupt({"kind": "pause", "node": node.id})
            answers = {}
            continue
        if not asking:
            break
        answers = _ask(asking, held)
    try:
        out = _bring_together(run, journal, node, visit, routes, stands, folder, copies, held,
                              results)
    except (route_copies.CopiesError, OSError) as exc:
        out = graph._failed(f"the routes' work could not be brought together: {exc}. Each "
                            "route's own copy is kept")
    out["merge"] = _state_of(run, node, stands, moved=out.get("outcome") == "completed")
    return out


# What a group of routes keeps between a run's sessions (the module header's state.json).
class State:

    def __init__(self, path: Path) -> None:
        from harness.host import graph

        self.path, self.doc = path, graph.read_json(path) or {}

    def __getitem__(self, key: str) -> dict:
        return self.doc.setdefault(key, {})

    def save(self, **fields) -> None:
        from harness.host import graph

        self.doc.update(fields)
        graph.write_json(self.path, self.doc)


# Gives every route its copy of the run's working copy, once (a copy cut short is made again).
# Errors: route_copies.CopiesError; OSError.
def _copy_out(run, node, folder: Path, copies: route_copies.Copies, held: State) -> None:
    if held.doc.get("base") is not None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    base = ""
    if run.workspace is not None:
        base = copies.snapshot(route_copies.RUN, run.workspace)
        for r in node.routes:
            dest = folder / r.id / "workspace"
            if dest.exists():
                file_lock.rmtree(dest)
            route_copies.copy_tree(run.workspace, dest)
    held.save(base=base)


# Drives every route at the same time, each on a thread of its own, until each ended, asks or
#   is paused. A route that crashed is raised once the others have stopped, so the run ends as
#   a crashed step ends it and a resume goes on from every route's own checkpoint.
# Returns: {route id: where it stands}.
def _drive_all(run, node, visit: int, routes: dict[str, RouteRun], answers: dict[str, dict],
               held: State) -> dict[str, Stand]:
    from harness.record import budget

    stands: dict[str, Stand] = {}
    crashed: list[BaseException] = []
    lock = threading.Lock()

    def one(rid: str, r: RouteRun) -> None:
        try:
            before = r.stand()
            if before is None:
                said(run, node, visit, r.route, "started")
            # The run's allowance is shared out over the steps that run beside each other.
            budget.concurrent_calls.set(budget.concurrent_calls.get() * len(routes))
            got = r.drive(answers.get(rid))
            with lock:
                stands[rid] = got
            if got.status == "ended" and (before is None or before.status != "ended"):
                said(run, node, visit, r.route, "completed" if got.done else "failed",
                      detail=str((got.halt or {}).get("detail") or ""))
        except BaseException as exc:  # noqa: BLE001 - raised below, once the others stopped
            with lock:
                crashed.append(exc)

    threads = []
    for rid, r in routes.items():
        # (The run's own context, without the graph it is a step of: a route is no part of
        # that graph's checkpoint.)
        ctx = contextvars.copy_context()
        ctx.run(leave_graph)
        t = threading.Thread(target=ctx.run, args=(one, rid, r), daemon=True,
                             name=f"route-{rid}")
        t.start()
        threads.append(t)
    for t in threads:
        while t.is_alive():
            t.join(0.5)       # (short waits, so Ctrl-C is still heard)
    if crashed:
        raise crashed[0]
    return {rid: stands[rid] for rid in routes}


# Takes the current context out of the LangGraph run it is in.
def leave_graph() -> None:
    from langchain_core.runnables.config import var_child_runnable_config

    var_child_runnable_config.set(None)


# Has the run wait for what its routes ask (``asking``): the person's decision for one route, or
#   for the run to be resumed for all that wait on an allowance or a machine.
# Returns: {route id: its answer}, once the run is resumed with it.
def _ask(asking: dict[str, Stand], held: State) -> dict[str, dict]:
    waits = {k: s for k, s in asking.items() if (s.ask or {}).get("kind") in WAITS}
    person = {k: s for k, s in asking.items() if k not in waits}
    chosen = dict(list(person.items())[:1]) or waits
    first = next(iter(chosen))
    if first not in held["asks"]:
        held.save(asked=int(held.doc.get("asked") or 0) + 1,
                  asks={**held["asks"], first: int(held.doc.get("asked") or 0) + 1})
    ask = {**(chosen[first].ask or {}), "ask": held["asks"][first], "route": first}
    while True:
        # (A resumed node is given its earlier answers again, in order: each is passed over
        # until the one to this very question.)
        answer = interrupt(ask)
        if isinstance(answer, dict) and answer.get("ask") == ask["ask"]:
            break
    held.save(asks={k: n for k, n in held["asks"].items() if k != first})
    return {k: {a: v for a, v in answer.items() if a != "ask"} for k in chosen}


# Records what happened to route, or member of a team, ``route`` (harness.record.events.HostRoute).
def said(run, node, visit: int, route: hw.Route, what: str, **more) -> None:
    run.record(events.HostRoute(**{"node": node.id, "visit": visit, "route": route.id,
                                   "title": route.title or route.id, "status": what,
                                   "machine": _machine(run, route), **more}))


# Merges the finished routes' changes into the run's working copy, in the plan's order.
# Returns: The node's result.
# Errors: route_copies.CopiesError; OSError.
def _bring_together(run, journal, node, visit: int, routes: dict[str, RouteRun],
                    stands: dict[str, Stand], folder: Path, copies: route_copies.Copies,
                    held: State, results: dict) -> dict:
    told, problems = {}, []
    for r in node.routes:
        name, stand = r.title or r.id, stands[r.id]
        told[r.id] = {"title": name, "status": "completed" if stand.done else "failed",
                      "detail": str((stand.halt or {}).get("detail") or "")[:1000], "files": []}
        if not stand.done:
            problems.append(f"{name} did not finish: {told[r.id]['detail']}")
            continue
        if run.workspace is None:
            continue
        got = held["merged"].get(r.id)
        if got is None:
            got = _merge(run, node, visit, r, routes[r.id], copies, held)
        told[r.id]["files"] = got["files"]
        if got["conflicts"] and not got.get("settled"):
            why = _settle(run, journal, node, visit, r, got["conflicts"], held, results)
            if why:
                told[r.id].update(status="failed", detail=why)
                problems.append(why)
                # What it left is not a state to merge the next route into.
                break
            held.save(merged={**held["merged"], r.id: {**got, "settled": True}})
    if not problems:
        _tidy(node, routes, folder)
    n = len(node.routes)
    return {"status": "failed" if problems else "completed",
            "outcome": "failed" if problems else "completed",
            "detail": ("; ".join(problems) if problems else
                       f"{n} routes ran at the same time and their work was brought together")[:4000],
            "outputs": [], "problems": problems, "routes": told}


# Merges route ``route``'s copy into the run's working copy and keeps what it did, so it is not
#   made twice.
# Returns: {"files", "conflicts"}.
def _merge(run, node, visit: int, route: hw.Route, own: RouteRun, copies: route_copies.Copies,
           held: State) -> dict:
    pending = held["pending"]
    if pending.get("route") == route.id:
        # Cut short while it was written: the merged state is finished as it was planned.
        copies.settle(pending["commit"], run.workspace)
        got = {"files": pending["files"], "conflicts": pending["conflicts"]}
    else:
        base = held.doc["base"]
        theirs = copies.snapshot(route.id, own.workspace, base)
        files = list(copies.changed(route.id, base, theirs))

        def planned(commit: str, conflicts) -> None:
            held.save(pending={"route": route.id, "commit": commit, "files": files,
                               "conflicts": list(conflicts)})

        done = copies.merge(route.id, theirs, base, run.workspace, planned)
        got = {"files": files, "conflicts": list(done.conflicts)}
    held.save(merged={**held["merged"], route.id: got}, pending={})
    said(run, node, visit, route, "conflict" if got["conflicts"] else "merged",
          files=got["files"][:200], conflicts=got["conflicts"][:200])
    return got


# Settles the files ``conflicts`` that route ``route`` and what was merged before it both
#   changed: an agent is given the marked files once; what it leaves, and what Git could not mark
#   (a file one deleted and the other changed, one that is not text), the person decides: go on
#   with the files as they are, have the agent try again with a note, or stop.
# Returns: "" when it is settled, else why not.
def _settle(run, journal, node, visit: int, route: hw.Route, conflicts: list[str],
            held: State, results: dict) -> str:
    from harness.host import graph

    name, key = route.title or route.id, f"merge:{route.id}"
    kept = held["tries"].get(route.id) or {}
    tries, note = int(kept.get("n") or 0), str(kept.get("note") or "")
    unmarked = list(kept["unmarked"]) if kept else [
        f for f in conflicts if f not in route_copies.still_marked(run.workspace, conflicts)]

    def keep() -> None:
        held.save(tries={**held["tries"],
                         route.id: {"n": tries, "note": note, "unmarked": unmarked}})

    while True:
        if tries == 0 or note:
            tries += 1
            keep()
        if route_copies.still_marked(run.workspace, conflicts) or note:
            turn = hw.AgentNode(type="agent", id=f"{node.id}-merge",
                                agent=graph.host_agent_for(run.route), workspace="shared",
                                task=_merge_task(name, conflicts, note))
            order = [r.id for r in node.routes].index(route.id)
            graph._run_entry(run, journal, turn, visit * 1000 + order * 100 + tries, results)
            if note:
                # The person said what to do with the files Git could not mark, too.
                note, unmarked = "", []
                keep()
        left = [*route_copies.still_marked(run.workspace, conflicts), *unmarked]
        if not left:
            return ""
        if key not in held["asks"]:
            n = int(held.doc.get("asked") or 0) + 1
            held.save(asked=n, asks={**held["asks"], key: n})
        ask = {"kind": "person", "node": node.id, "visit": visit, "ask": held["asks"][key],
               "question": conflict_question(name, left), "of": [], "approval_mode": {},
               "not_reviewed": ""}
        while True:
            answer = interrupt(ask)
            if isinstance(answer, dict) and answer.get("ask") == ask["ask"]:
                break
        held.save(asks={k: n for k, n in held["asks"].items() if k != key})
        if answer.get("decision") == "approve":
            return ""
        if answer.get("decision") != "revise":
            return (f"{name} and the routes before it changed the same places in "
                    f"{', '.join(left[:5])}, and you stopped the run there")
        note = str(answer.get("note") or "").strip() or "Settle every place that is still marked."


# Returns: What the agent that settles a merge conflict is told.
def _merge_task(name: str, files: list[str], note: str) -> str:
    return ("Several people worked on copies of this project at the same time, and their changes "
            f"are being brought together. The work called \"{name}\" and the work merged before it "
            "both changed these files:\n\n" + "\n".join(f"- {f}" for f in files[:200])
            + "\n\nWhere Git could not put the two together, the file holds both versions between "
            "the marks <<<<<<<, ======= and >>>>>>>. Change each such place so that it does what "
            "both changes meant, and take the marks out. Change nothing else, and do not commit."
            + (f"\n\nThe person says: {note}" if note else ""))


# Returns: The question the person is asked about files ``files`` route ``name`` changed as well.
def conflict_question(name: str, files: list[str]) -> str:
    more = f" and {len(files) - 5} more" if len(files) > 5 else ""
    return (f"{name} and another route changed the same places in {', '.join(files[:5])}{more}. "
            "Go on with these files as they are now?")


# Removes the routes' working copies once their work is in the run's own; their checkpoints and
#   snapshots stay.
def _tidy(node, routes: dict[str, RouteRun], folder: Path) -> None:
    for rid in routes:
        with contextlib.suppress(OSError):
            file_lock.rmtree(folder / rid / "workspace", ignore_errors=True)


# Returns: What the steps of the routes add to the run's state ({"results", "visits", "taken",
#   "trail", "steps"}); with ``moved``, a step that worked in its route's copy is said to have
#   worked in the run's, where its work now is.
def _state_of(run, node, stands: dict[str, Stand], *, moved: bool) -> dict:
    from harness.host import graph

    out: dict = {"results": {}, "visits": {}, "taken": {}, "trail": [], "steps": 0}
    for r in node.routes:
        mine = set(hw.route_nodes(run.workflow, r.start))
        v = stands[r.id].values
        for k, got in (v.get("results") or {}).items():
            if k in mine:
                here = {"workspace": graph._rel(run.workspace, run.run_dir)} \
                    if moved and got.get("shared") and run.workspace is not None else {}
                out["results"][k] = {**got, **here}
        out["visits"].update({k: n for k, n in (v.get("visits") or {}).items() if k in mine})
        out["taken"].update({k: n for k, n in (v.get("taken") or {}).items()
                             if k.split("#", 1)[0] in mine})
        out["trail"] += [k for k in v.get("trail") or () if k in mine]
        out["steps"] += int(v.get("steps") or 0)
    return out


__all__ = ("RouteRun", "State", "conflict_question", "leave_graph", "run_routes", "said")
