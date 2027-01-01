# harness/host/routes.py
# Purpose: Runs the routes of a routes node (harness.host.workflow.RoutesNode) at the same time
#   and brings their work together. Each route is driven as a run of its own steps: its own
#   LangGraph graph and checkpoint, on its own copy of the run's working copy
#   (harness.host.route_copies) and, when the plan names one, on its own machine. They share the
#   one process, model proxy, budget ledger, entry broker, audit log and journal of the run, so
#   another route costs its agents' memory and almost none of Haskap's.
# Used by: harness.host.graph (the action of a routes node), harness.host.lead (each member of a team
#   an agent leads is a RouteRun), tests/host/test_host_routes.py.
#
# What each route does on its own:
#   * a route that fails or stops does not stop the others: they finish, what finished is
#     brought together, and the node then ends failed, saying which route did not finish;
#   * each may count on an equal part of what is left of the run's spending limit
#     (harness.record.budget.Share): none can use up another's, and what one leaves when it ends
#     is the others', so one that has used its own up goes on with that;
#   * a step whose machine is full of the steps beside it waits its turn there
#     (harness.machines.beside), and its route says so;
#   * a pause the person asks for stops every route between its steps;
#   * in a run Haskap drives live (harness.host.live_driving), each step of a route is looked at as
#     it ends, its last one too, and the route alone waits: a note, or a change to what is left of
#     its own plan, never holds the others. Stopping the run there stops them between their steps;
#   * a route that needs the person's answer (a checkpoint, a conflict in routes of its own) asks
#     at once, as a running step's question is asked (harness.entries.ask_person), and goes on with
#     the answer while the others work;
#   * once no other works, or for what only a resumed run can mend (a used-up allowance, a machine
#     that is gone), it waits with the run: the others go on as far as they can, then the run
#     waits, and the answer goes to the step that asked and to no other: every question has a
#     number of its own ("ask"), because LangGraph gives answers back by their order alone.
#
# Bringing the work together: the routes in the plan's order, each merged into the run's working
# copy. Where two changed the same place, an agent is given the conflict once; when it is not
# settled, the person decides. When two or more changed files, the project's tests then run on all
# of it together: work that passes by itself can fail beside another's. Where they fail and did
# not before the routes, the route they fail since is named and an agent is given the failure
# once. Haskap's checks after the routes then judge the whole.
#
# Files, in <run>/host/routes/<node>-<visit>/:
#   state.json        {"base", "asked", "asks": {route: n}, "merged": {route: {...}}, "pending",
#                     "tries": {route: {"n", "note", "unmarked"}},
#                     "tests": {"broke": route, "why", "output"}, "tested": words}
#   <route>/          its working copy (workspace) and checkpoint (checkpoint.json)
#   run.git, <route>.git   Haskap's snapshots (harness.host.route_copies)
# A resumed run reads them, so a finished route is not run again and a merge is not made twice.

from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from harness.host import live_driving, route_copies, step_starts
from harness.host import workflow as hw
from harness.record import events
from harness.runtime import file_lock, plain_copy
from harness.runtime.text_words import named
from harness.ui.words import N_

FOLDER = "routes"
STATE = "state.json"
# The kinds of a question that only need the run to be resumed, not decided.
WAITS = ("budget", "machine")
# What the person can answer a route that asks while the others work, and the decision each is
# (harness.host.graph.DECISIONS); trying again is for a conflict alone. Kept in English, and shown
# in the person's language (harness.ui.host_runs.asking_of).
ANSWERS = ((N_("Go on"), "", "approve"),
           (N_("Try again"), N_("Say what to do differently."), "revise"),
           (N_("Stop it"), "", "reject"))
_POLL = 0.25
# The longest the project's tests may take on the routes' work together, in seconds.
TEST_SECONDS = 900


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


# The most of a route's change that a look at it is given, in characters.
PATCH_CHARS = 60_000


# One route of routes node ``node`` on its ``visit``, driven on its own copy and checkpoint.
#   ``change()`` gives what it changed so far, as a patch; ``stopping``, shared with the routes
#   beside it, is set when the run is to stop for its plan to be changed; ``start_id``: which start of
#   a member of a team it is (harness.host.lead).
class RouteRun:

    def __init__(self, run, node, visit: int, route: hw.Route, folder: Path, start: dict,
                 max_steps: int, *, change=lambda: "", stopping: threading.Event | None = None,
                 start_id: str = "") -> None:
        self.route, self.workspace = route, folder / route.id / "workspace"
        self.start, self.change = start, change
        self.stopping = stopping or threading.Event()
        self.node_id, self.folder, self.max_steps = node.id, folder, max_steps

        # Every event of the route's steps is the run's; an end node ends the route alone, so
        # it is not a step of the run.
        def record(event) -> None:
            if not (isinstance(event, events.HostStep) and event.node_type == "end"):
                run.record(event)

        self.run = replace(run, workspace=self.workspace if run.workspace is not None else None,
                           workflow=hw.route_workflow(run.workflow, route, max_steps),
                           machine=_machine(run, route), record=record,
                           waits=lambda machine: said(run, node, visit, route, "waiting",
                                                       machine=machine),
                           thread_id=f"{node.id}-{visit}-{route.id}",
                           within=(*run.within, {"node": node.id, "visit": visit,
                                                 "id": start_id or route.id,
                                                 "member": route.id if start_id else ""}))
        self._build()

    # Compiles the route's steps as its workflow has them, over its checkpoint.
    def _build(self) -> None:
        from harness.host import graph

        self.graph = graph.build(self.run, graph.FileSaver(
            self.folder / self.route.id / graph.CHECKPOINT, self.run.disk))
        self.config = {"configurable": {"thread_id": self.run.thread_id},
                       "recursion_limit": self.run.workflow.max_steps + 10}

    # Takes up the run's plan as it was changed since, and goes on where that says (after the step
    #   that ran last).
    # Returns: Whether it was changed after that step.
    def _changed(self) -> bool:
        trail = (self.graph.get_state(self.config).values or {}).get("trail") or []
        to = live_driving.take_route(Path(self.run.run_dir), trail[-1]) if trail else None
        if to is None:
            return False
        # (A step more, and one after a check, may run in it.)
        self.max_steps += 2
        self._renewed()
        from langgraph.graph import END as GRAPH_END

        end = {hw.JOIN, hw.END}
        self.graph.update_state(self.config, {"route": GRAPH_END if to["to"] in end else to["to"]},
                                as_node=trail[-1])
        return True

    # Takes up the run's plan as it is now, when this route's part of it was changed.
    # Returns: Whether it was.
    def _renewed(self) -> bool:
        wf = plan_now(self.run)
        node = wf.node(self.node_id)
        self.route = next((r for r in hw.parts_of(node) if r.id == self.route.id), self.route) \
            if node is not None else self.route
        now = newer(self.run.workflow, hw.route_workflow(wf, self.route, self.max_steps))
        if now is not None:
            self.run = replace(self.run, workflow=now)
            self._build()
        return now is not None

    # Has the route wait for Haskap to look at the step that just ended, in a run it drives live;
    #   ``cut()`` says the run is paused or stopped meanwhile.
    # Returns: "on", "change" (its plan was changed), "cut" (the pause came first) or "stop" (the
    #   run stops here).
    def _looked_at(self, cut) -> str:
        from harness.host import replan
        from harness.record import redaction

        snap = self.graph.get_state(self.config)
        values = snap.values or {}
        trail = list(values.get("trail") or [])
        node = self.run.workflow.node(trail[-1]) if trail else None
        if node is None or values.get("halt") or node.type not in (*replan.WORK, "routes"):
            return "on"
        result = (values.get("results") or {}).get(node.id) or {}
        self.run.safe()
        go = live_driving.wait(Path(self.run.run_dir), {
            "n": live_driving.number(), "at": node.id, "type": node.type,
            "status": str(result.get("status") or ""), "outcome": str(result.get("outcome") or ""),
            "detail": str(result.get("detail") or "")[:4000],
            "next": snap.next[0] if snap.next else hw.JOIN, "trail": trail,
            "route": self.route.title or self.route.id, "path": [self.node_id, self.route.id],
            # (No key of the person's in it: another model reads it.)
            "patch": redaction.hiding()(self.change())[:PATCH_CHARS]}, cut)
        if go == "change":
            self._changed()
            return "change"
        return "stop" if go == "pause" else go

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
    # Returns: Where it stands then, safe on the disk (its copy of the work goes once that is brought together).
    def drive(self, answer: dict | None = None) -> Stand:
        try:
            return self._drive(answer)
        finally:
            self.run.safe()

    def _drive(self, answer: dict | None) -> Stand:
        from harness.runtime import pause_request

        now = self.stand()
        # (Its plan may have been changed while the run was paused, after its last step too.)
        if now is not None and now.status != "asking" and self._changed():
            now = self.stand()
        if now is not None and (now.status == "ended"
                                or now.status == "asking" and answer is None):
            return now

        from langgraph.errors import GraphRecursionError
        from langgraph.types import Command

        def paused() -> bool:
            return self.stopping.is_set() or self.run.stopped() \
                or bool(pause_request.pause_requested(Path(self.run.run_dir)))

        if answer is not None and now is not None and "ask" in (now.ask or {}):
            # (It passes on the question of a route of its own: the answer is to that one.)
            answer = {**answer, "ask": now.ask["ask"]}
        inp = self.start if now is None else Command(resume=answer) if answer is not None else None
        if now is None and paused():
            return Stand("paused", {})
        go = "change"
        try:
            while go == "change":
                go = ""
                for got in self.graph.stream(inp, self.config, stream_mode="updates",
                                             durability="sync"):
                    if paused():
                        break
                    if "__interrupt__" in got or not self.run.live:
                        continue
                    go, inp = self._looked_at(paused), None
                    # (A change in routes of its own changes this one's plan as well.)
                    if go == "on" and self._renewed():
                        go = "change"
                    if go != "on" or paused():
                        break
                if go == "change" and (paused() or not self.graph.get_state(self.config).next):
                    break
            if go in ("stop", "cut"):
                # (Also after its last step: its plan may be changed before the run goes on.)
                if go == "stop":
                    self.stopping.set()
                return Stand("paused", self.stand().values)
        except GraphRecursionError:
            return Stand("ended", dict(self.graph.get_state(self.config).values or {}),
                         halt={"kind": "resources_exhausted",
                               "detail": "the workflow's bound of steps was reached"})
        return self.stand()


# Returns: The plan of ``run`` as it is now, whole (host/workflow.json): it may have been changed
#   while its routes ran.
def plan_now(run) -> hw.HostWorkflow:
    from harness.host import run_files

    got = run_files.read_json(run.host_dir / run_files.WORKFLOW)
    return hw.parse(got) if isinstance(got, dict) else run.workflow


# Returns: ``now`` when its steps are not those of ``was``, else None.
def newer(was: hw.HostWorkflow, now: hw.HostWorkflow) -> hw.HostWorkflow | None:
    return now if (now.nodes, now.edges) != (was.nodes, was.edges) else None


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
    stopping = threading.Event()

    # Returns: What route ``rid`` changed so far, as a patch.
    def change(rid: str) -> str:
        if run.workspace is None:
            return ""
        with contextlib.suppress(route_copies.CopiesError, OSError):
            return copies.patch(rid, folder / rid / "workspace", held.doc["base"])
        return ""

    routes = {r.id: RouteRun(run, node, visit, r, folder, start, left, stopping=stopping,
                             change=lambda rid=r.id: change(rid)) for r in node.routes}
    answers: dict[str, dict] = {}
    while True:
        stands = _drive_all(run, node, visit, routes, answers, held)
        asking = {k: s for k, s in stands.items() if s.status == "asking"}
        if stopping.is_set() or not asking and any(s.status == "paused" for s in stands.values()):
            graph.stop_here({"kind": "pause", "node": node.id,
                             **({"reason": "plan"} if stopping.is_set() else {})})
        if not asking:
            break
        answers = _ask(asking, held)
    # (What came of steps put in meanwhile is the run's as well.)
    if run.live:
        run = replace(run, workflow=plan_now(run))
        node = run.workflow.node(node.id) or node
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
        from harness.host import run_files

        self.path, self.doc = path, run_files.read_json(path) or {}

    def __getitem__(self, key: str) -> dict:
        return self.doc.setdefault(key, {})

    def save(self, **fields) -> None:
        from harness.host import run_files

        self.doc.update(fields)
        run_files.write_json(self.path, self.doc)


# Gives every route its copy of the run's working copy, once (a copy cut short is made again).
# Errors: route_copies.CopiesError; OSError.
def _copy_out(run, node, folder: Path, copies: route_copies.Copies, held: State) -> None:
    if held.doc.get("base") is not None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    base = ""
    if run.workspace is not None:
        base, made = copies.snapshot(route_copies.RUN, run.workspace), []
        for r in node.routes:
            dest = folder / r.id / "workspace"
            if dest.exists():
                file_lock.rmtree(dest)
            made.append(route_copies.copy_tree(run.workspace, dest))
        plain_copy.settle_indexes(made)
    held.save(base=base)


# Drives every route at the same time, each on a thread of its own, until each ended, asks with no
#   other at work, or is paused. A route that crashed is raised once the others have stopped, so the run ends as
#   a crashed step ends it and a resume goes on from every route's own checkpoint.
# Returns: {route id: where it stands}.
def _drive_all(run, node, visit: int, routes: dict[str, RouteRun], answers: dict[str, dict],
               held: State) -> dict[str, Stand]:
    from harness.record import budget

    stands: dict[str, Stand] = {}
    crashed: list[BaseException] = []
    lock = threading.Lock()
    ledger = getattr(getattr(run.proxy, "state", None), "ledger", None)
    left = [rid for rid, r in routes.items() if (at := r.stand()) is None or at.status != "ended"]
    shares = dict(zip(left, ledger.open_shares(len(left)), strict=True)) if ledger is not None else {}
    # The routes at work: one that waits (for the person, for money) is not.
    working = set(routes)
    _withdraw(run, {k for r in node.routes for k in hw.route_nodes(run.workflow, r.start)})

    # What route ``r`` waits with, once it can go on with it while another is at work: the person's
    #   answer, or more of the allowance; else None.
    def answered(rid: str, r: RouteRun, stand: Stand) -> dict | None:
        with lock:
            working.discard(rid)
        others = lambda: bool(working) and not crashed
        kind = (stand.ask or {}).get("kind")
        if kind == "budget" and rid in shares:
            got = {"allowance": True} if _more(
                run, ledger, shares[rid], others,
                lambda: said(run, node, visit, r.route, "share")) else None
        else:
            if (stand.ask or {}).get("reason") == "plan":
                # (Routes of its own stopped for the run's plan: so do the ones beside it.)
                r.stopping.set()
            got = _ask_now(run, r.route, stand.ask or {}, others) if kind == "person" else None
        if got is not None:
            with lock:
                working.add(rid)
        return got

    def one(rid: str, r: RouteRun) -> None:
        try:
            before = r.stand()
            if before is None:
                said(run, node, visit, r.route, "started")
            # (One that ended has no share: what is left is for those still to run.)
            if rid in shares:
                budget.current_share.set(shares[rid])
            got = r.drive(answers.get(rid))
            while got.status == "asking" and (answer := answered(rid, r, got)) is not None:
                got = r.drive(answer)
            with lock:
                stands[rid] = got
            if got.status == "ended" and (before is None or before.status != "ended"):
                step_starts.keep_end(r.run, node.id, visit, rid)
                said(run, node, visit, r.route, "completed" if got.done else "failed",
                      detail=str((got.halt or {}).get("detail") or ""))
        except BaseException as exc:  # noqa: BLE001 - raised below, once the others stopped
            with lock:
                crashed.append(exc)
        finally:
            if rid in shares:
                ledger.close_share(shares[rid])
            with lock:
                working.discard(rid)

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


# Waits, while ``others()`` are at work and the run is neither paused nor stopped, for ``share`` to
#   have more of the allowance left than now (another route ended and left some); ``told()`` is
#   called when it has to wait.
# Returns: Whether it has.
def _more(run, ledger, share, others, told) -> bool:
    had = ledger.open_to(share)
    if _at_work(run, others):
        told()
    while _at_work(run, others) and ledger.open_to(share) <= had + 0.0001:
        time.sleep(_POLL)
    return ledger.open_to(share) > had + 0.0001 and not _held(run)


# Returns: Whether the person paused or stopped the run.
def _held(run) -> bool:
    from harness.runtime import pause_request

    return bool(run.stopped()) or bool(pause_request.pause_requested(Path(run.run_dir)))


# Returns: Whether ``others()`` are at work in a run that goes on.
def _at_work(run, others) -> bool:
    return others() and not _held(run)


# Asks the person what route ``route`` waits with (``ask``), as a running step's question, while
#   ``others()`` are at work and the run is neither paused nor stopped.
# Returns: The decision; None when it is left for the run itself to wait with (_ask).
def _ask_now(run, route: hw.Route, ask: dict, others) -> dict | None:
    from harness.entries import ask_person

    if not _at_work(run, others):
        return None
    can = [a for a in ANSWERS if a[2] != "revise" or not ask.get("checkpoint")]
    name = route.title or route.id
    run.safe()
    q = ask_person.ask(run.run_dir, f"{name}: {ask.get('question') or ''}"[:ask_person.MAX_QUESTION],
                       [{"label": label, "detail": detail} for label, detail, _ in can], False,
                       step=str(ask.get("node") or ""), max_s=0)

    def told(status: str, **more) -> None:
        run.record(events.AdapterQuestion(
            ticket_id=run.run_id, state=str(ask.get("node") or ""), entry_id=name,
            question_id=q["id"], status=status, question=str(ask.get("question") or ""),
            choices=[label for label, _, _ in can], **more))

    told("asked")
    while (got := ask_person.take(run.run_dir, q["id"])) is None and _at_work(run, others):
        time.sleep(_POLL)
    # (An answer given just as the last other route ended counts.)
    got = got or ask_person.take(run.run_dir, q["id"])
    ask_person.finish(run.run_dir, q["id"], "answered" if got else "withdrawn", got=got)
    if got is None:
        told("withdrawn")
        return None
    told("answered", answer=got["answer"], choice=got["choice"], by=got["by"])
    return {"decision": can[got["choice"]][2], "note": got["note"], "by": got["by"]}


# Takes back the questions steps ``steps`` were waiting with when the run ended under them.
def _withdraw(run, steps: set[str]) -> None:
    from harness.entries import ask_person

    for q in ask_person.pending(run.run_dir):
        if not q.get("entry_id") and q.get("step") in steps:
            ask_person.finish(run.run_dir, q["id"], "withdrawn")


# Has the run wait for what its routes ask (``asking``): the person's decision for one route, or
#   for the run to be resumed for all that wait on an allowance or a machine.
# Returns: {route id: its answer}, once the run is resumed with it.
def _ask(asking: dict[str, Stand], held: State) -> dict[str, dict]:
    from langgraph.types import interrupt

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
            got = {**got, "settled": True}
        if "state" not in got:
            held.save(merged={**held["merged"], r.id: {
                **got, "state": copies.snapshot(route_copies.RUN, run.workspace, held.doc["base"])}})
    tested = ""
    if not problems:
        tested = _test_together(run, journal, node, visit, folder, copies, held, results)
        _tidy(node, routes, folder)
    n = len(node.routes)
    return {"status": "failed" if problems else "completed",
            "outcome": "failed" if problems else "completed",
            "detail": ("; ".join(problems) if problems else
                       f"{n} routes ran at the same time and their work was brought together"
                       + (f"; {tested}" if tested else ""))[:4000],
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


# Runs the project's tests on the routes' work together, when two or more of them changed files and
#   it has tests. Where they fail and passed before the routes, the first route they fail since is
#   named and an agent is given the failure, once.
# Returns: How that went, in words; "" when the tests say nothing of it (none, or they cannot run).
def _test_together(run, journal, node, visit: int, folder: Path, copies: route_copies.Copies,
                   held: State, results: dict) -> str:
    from harness.host import checks, graph
    from harness.runtime import host_git, testing

    changed = [r for r in node.routes if (held["merged"].get(r.id) or {}).get("files")]
    if run.workspace is None or len(changed) < 2 or "tested" in held.doc:
        return str(held.doc.get("tested") or "")
    command = run.tests or checks.tests_of_change(run.workspace)
    if not command:
        return ""

    # Returns: What the tests say of commit ``commit``.
    def tests(commit: str):
        try:
            tree = copies.export(route_copies.RUN, commit, folder / "tests")
            return testing.run_tests(command=command, cwd=tree, timeout=TEST_SECONDS)
        finally:
            file_lock.rmtree(folder / "tests", ignore_errors=True)

    # Tests the working copy as it is now; what ends the look at it is kept, so it is not made twice.
    def now():
        return tests(copies.snapshot(route_copies.RUN, run.workspace, held.doc["base"]))

    def ends(words: str) -> str:
        held.save(tested=words)
        return words

    try:
        broke = held["tests"]
        if not broke:
            got = now()
            if got.passed:
                said(run, node, visit, changed[-1], "tests_passed")
                return ends("the project's tests pass with it all together")
            if got.runner_error or got.collected_nothing:
                return ends("")
            if not tests(held.doc["base"]).passed:
                return ends("the project's tests fail, as they did before the routes")
            # (They pass before the routes and fail after the last: halved until one is left.)
            low, high = 0, len(changed) - 1
            while low < high:
                mid = (low + high) // 2
                if tests(held["merged"][changed[mid].id]["state"]).passed:
                    low = mid + 1
                else:
                    high = mid
            failing = ", ".join(got.failing_tests[:5]) or (
                got.summary.strip().splitlines() or [f"{command} ended {got.exit_code}"])[-1]
            from harness.record import redaction

            broke = {"broke": changed[low].id, "why": failing[:400],
                     "output": redaction.hiding()(got.output)[-12_000:]}
            held.save(tests=broke)
            said(run, node, visit, changed[low], "tests_failed", detail=broke["why"])
        since = next(r for r in changed if r.id == broke["broke"])
        name = since.title or since.id
        order = [r.id for r in node.routes].index(since.id)
        graph._run_entry(run, journal, hw.AgentNode(
            type="agent", id=f"{node.id}-mend", agent=graph.host_agent_for(run.route),
            workspace="shared", task=_mend_task(name, command, broke["output"],
                                                held["merged"][since.id]["files"])),
            visit * 1000 + order * 100 + 99, results)
        got = now()
    except (host_git.GitError, route_copies.CopiesError, ValueError) as exc:
        return ends(f"the project's tests could not be run on it: {str(exc)[:300]}")
    if got.passed:
        said(run, node, visit, since, "tests_mended")
        return ends(f"the project's tests failed since {name} was brought in, and an agent put it right")
    said(run, node, visit, since, "tests_left", detail=broke["why"])
    return ends(f"the project's tests fail since {name} was brought in ({broke['why']}), and an "
                "agent could not put it right")


# Returns: What the agent that puts right what the tests found is told.
def _mend_task(name: str, command: str, output: str, files: list[str]) -> str:
    return ("Several people worked on copies of this project at the same time, and their changes have "
            f"been brought together here. The project's tests (`{command}`) passed before, and fail "
            f"since the work called \"{name}\" was brought in. It changed:\n\n"
            + "\n".join(f"- {f}" for f in files[:200])
            + "\n\nFind why the pieces do not work together and put it right, so that the tests pass "
            "and both pieces of work still do what they were made for. Do not change or remove a test "
            "to make it pass, unless the test itself says what one of the changes was asked to "
            f"change. Do not commit.\n\nWhat the tests said last:\n\n{output}")


# Settles the files ``conflicts`` that route ``route`` and what was merged before it both
#   changed: an agent is given the marked files once; what it leaves, and what Git could not mark
#   (a file one deleted and the other changed, one that is not text), the person decides: go on
#   with the files as they are, have the agent try again with a note, or stop.
# Returns: "" when it is settled, else why not.
def _settle(run, journal, node, visit: int, route: hw.Route, conflicts: list[str],
            held: State, results: dict) -> str:
    from langgraph.types import interrupt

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
                    f"{', '.join(named(f) for f in left[:5])}, and you stopped the run there")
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
    return (f"{name} and another route changed the same places in {', '.join(named(f) for f in files[:5])}{more}. "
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
    from harness.host import run_files

    out: dict = {"results": {}, "visits": {}, "taken": {}, "trail": [], "steps": 0}
    for r in node.routes:
        mine = set(hw.route_nodes(run.workflow, r.start))
        v = stands[r.id].values
        for k, got in (v.get("results") or {}).items():
            if k in mine:
                here = {"workspace": run_files._rel(run.workspace, run.run_dir)} \
                    if moved and got.get("shared") and run.workspace is not None else {}
                out["results"][k] = {**got, **here}
        out["visits"].update({k: n for k, n in (v.get("visits") or {}).items() if k in mine})
        out["taken"].update({k: n for k, n in (v.get("taken") or {}).items()
                             if k.split("#", 1)[0] in mine})
        out["trail"] += [k for k in v.get("trail") or () if k in mine]
        out["steps"] += int(v.get("steps") or 0)
    return out


__all__ = ("RouteRun", "State", "conflict_question", "leave_graph", "run_routes", "said")
