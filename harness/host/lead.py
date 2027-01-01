# harness/host/lead.py
# Purpose: An agent that leads a team in a run (harness.host.workflow.AgentNode.team): Claude Code,
#   Codex, one of the person's saved agents. Each member is a small workflow of its own, as a route
#   is (harness.host.routes.RouteRun). The agent works in the run's copy of the project and decides,
#   while it works, which member to start, with what task and how often, and whose change to bring
#   in. Haskap runs the members: each on a copy of its own, in its own jails, on the run's one budget,
#   recorded as the run's own steps, held and paused with it. So the agent is given no way to run
#   anything it could not before; it asks, and Haskap does it.
# Used by: harness.host.graph (the action of an agent node with a team), tests/host/test_lead.py.
#
# The agent asks through the tools of adapters/_shared/ask_tool.py (haskap-team), over its run's own
# socket (harness.entries.ask_person: op "team"), which Team.handle answers:
#   team            the members, what each does, where each stands; one member's results in full
#   start_work      a member started on a task, on a copy of the agent's working copy as it is now
#   wait_for_work   until a member ends (WAIT_SECONDS at most a call)
#   bring_in        a finished member's change merged into the agent's working copy; a place both
#                   changed is left marked there, for the agent to settle
#   stop_work       a member stopped
#
# What happens when:
#   * the agent ends its turn: members still working are stopped, and what was not brought in is
#     left out, which the step's result says;
#   * a member needs the person (a checkpoint before a step): asked as a question of the agent's
#     own run, the next time the agent waits;
#   * a member reaches the run's spending limit, or its machine is gone: the agent is stopped and the
#     run pauses there, as for any step. Once it is resumed the agent is started again, told where its
#     team stands, and the members that were working go on from their own checkpoints. So it is
#     after a crash.
#
# Files, in <run>/host/teams/<node>-<visit>/:
#   state.json                  {"starts": [a start: {"name" (<member>-<n>), "member", "task", "base",
#                               "status" (working, completed, failed, stopped), "detail", "said",
#                               "files", "theirs", "merged", "conflicts", "after" (what was brought in
#                               when it started: harness.host.go_back)}], "pending"}
#   <name>/<member>/            a start's working copy (workspace) and checkpoint (checkpoint.json)
#   run.git, <name>.git         Haskap's snapshots (harness.host.route_copies)

from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from harness.host import route_copies, routes, step_starts
from harness.host import workflow as hw
from harness.record import events
from harness.runtime import file_lock, plain_copy

FOLDER = "teams"
# The longest one call of wait_for_work waits (below every host agent's own limit on a tool call).
WAIT_SECONDS = 540
_POLL = 0.25
MAX_TASK = 8000
# How much of a member's results one answer holds, in characters.
RESULT_CHARS = 24_000
# What a member's closing words are cut to.
SAID_CHARS = 6000
# The most changed files one answer names.
FILES = 60


# Returns: What agent node ``node`` that leads a team is called: its saved agent's name, else its entry's.
def name_of(node) -> str:
    from harness.entries import registry

    if node.saved_agent is not None and node.saved_agent.name:
        return node.saved_agent.name
    with contextlib.suppress(ValueError):
        e = registry.get(node.agent)
        if e is not None:
            return e.manifest.name
    return node.agent


# The team agent node ``node`` leads on its ``visit``.
class Team:

    # Inputs: results and state: what the steps before made, and the run's state (its visits and
    #   edges taken), for the members to go on from.
    def __init__(self, run, node, visit: int, results: dict, state: dict) -> None:
        self.run, self.node, self.visit = run, node, visit
        self.before = {"results": results, "visits": dict(state.get("visits") or {}),
                       "taken": dict(state.get("taken") or {})}
        self.folder = run.host_dir / FOLDER / f"{node.id}-{visit}"
        self.held = routes.State(self.folder / routes.STATE)
        self.copies = route_copies.Copies(self.folder,
                                          leave_out=(".env",) if run.run_keys else ())
        self.workspace: Path | None = None
        # What a member waits for that only a resumed run gives (an interrupt of kind budget or
        # machine): the agent is stopped for it.
        self.needs: dict | None = None
        self.closed = False
        self._stopping: set[str] = set()        # the starts told to stop
        self._asking: dict[str, dict] = {}      # start -> what it asks of the person
        self._answers: dict[str, dict] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._cv = threading.Condition(threading.RLock())
        self._git = threading.Lock()            # one snapshot or merge at a time
        self._context = contextvars.copy_context()
        # The copies made for members that have not begun to work (route_copies.copy_tree's answers, by start).
        self._made: dict[str, tuple] = {}

    @property
    def starts(self) -> list[dict]:
        return self.held.doc.setdefault("starts", [])

    # Opens the team as its agent starts to work in ``workspace``: a merge cut short is finished, and
    #   the members that were working when the run was left go on.
    def open(self, workspace: Path) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.workspace, self.closed, self.needs = Path(workspace), False, None
        self._stopping.clear()
        pending = self.held["pending"]
        if pending:
            self.copies.settle(pending["commit"], self.workspace)
            self._brought(self._named(pending["name"]), pending["conflicts"])
        for s in self.starts:
            if s["status"] == "working":
                self._go(s)

    # Ends it: every member still working is stopped, unless the run only waits (``needs``) and they
    #   go on when it is resumed.
    def close(self) -> None:
        with self._cv:
            self.closed = True
            self._cv.notify_all()
        for t in list(self._threads.values()):
            while t.is_alive():
                t.join(0.5)
        if self.needs is None:
            for s in self.starts:
                if s["status"] == "working":
                    self._ended(s, "stopped", f"{name_of(self.node)} ended its turn first")

    # Returns: What the agent is told of its team, after its own task.
    def brief(self) -> str:
        lines = ["""\
## Your team

You lead a team in this run. Each member is an open-source project or an agent that Haskap runs for \
you, on a copy of this project of its own. The `haskap-team` tools start them (`start_work`), wait \
for them (`wait_for_work`) and merge what they changed into your working copy (`bring_in`).

Give each member the work it is there for, rather than doing it yourself: split the task, settle \
first what the parts share, then start every member that does not wait for another. Look at what each \
one made before you bring it in, start it again with what to do differently when it is not right, and \
check that the whole fits together. Only what you bring in counts, and members still working when you \
end your turn are stopped. """ + f"You may start members {hw.MAX_STARTS} times in all.", self._list()]
        if self.starts:
            lines.append("This run was interrupted and goes on now. What your team did before is "
                         "kept, as listed; members that were working are working again.")
        return "\n\n".join(lines)

    # ------------------------------------------------------------ what the agent asks

    # Answers one request of the agent's tools ({"do", "member", "task"}); ``ask`` asks the person a
    #   question with choices, ``gone`` says whether the tool still waits.
    # Returns: {"ok", "text"}.
    def handle(self, req: dict, ask, gone) -> dict:
        do, member = str(req.get("do") or ""), None
        asked = " ".join(str(req.get("member") or "").split())
        if asked:
            member = next((m for m in self.node.team if asked.lower() in (
                m.id.lower(), m.title.lower())), None)
            if member is None:
                return _no(f"No member of your team is called {asked!r}. " + self._list())
        elif do not in ("team", "wait_for_work"):
            return _no("Name the member. " + self._list())
        if do == "team":
            return _yes(self._results(member) if member else self._list())
        if do == "start_work":
            return self._start(member, str(req.get("task") or "").strip())
        if do == "wait_for_work":
            return self._wait(member, ask, gone)
        if do == "bring_in":
            return self._bring_in(member)
        if do == "stop_work":
            return self._stop(member)
        return _no(f"{do!r} is not something your team can be asked.")

    def _start(self, member: hw.Route, task: str) -> dict:
        name = member.title or member.id
        if not task:
            return _no("Say in `task` what it should do: it sees the project and your words only.")
        with self._cv:
            if self.closed or self.workspace is None:
                return _no("This run is ending.")
            if self._working(member):
                return _no(f"{name} is still working. Wait for it, or stop it first.")
            if len(self.starts) >= hw.MAX_STARTS:
                return _no(f"Your team was started {hw.MAX_STARTS} times, the most in one turn. "
                           "Finish with what is there.")
            n = 1 + sum(s["member"] == member.id for s in self.starts)
            s = {"name": f"{member.id}-{n}", "member": member.id, "task": task[:MAX_TASK],
                 "status": "working", "detail": "", "said": {}, "files": [], "merged": False,
                 "conflicts": [], "after": [x["name"] for x in self.starts if x["merged"]]}
            # (Taken now, so a second call finds it working while its copy is made.)
            self.starts.append(s)
        try:
            with self._git:
                s["base"] = self.copies.snapshot(route_copies.RUN, self.workspace,
                                                 str(self.held.doc.get("tip") or ""))
                dest = self.folder / s["name"] / member.id / "workspace"
                if dest.exists():
                    file_lock.rmtree(dest)
                self._made[s["name"]] = route_copies.copy_tree(self.workspace, dest)
                self.held.save(tip=s["base"])
        except (route_copies.CopiesError, OSError) as exc:
            with self._cv:
                self.starts.remove(s)
            return _no(f"{name} could not be given its copy of the project: {exc}")
        self._said(member, "started", detail=task[:2000])
        self._go(s)
        return _yes(f"{name} is working on it, on its own copy of the project. Start the next one, "
                    "go on yourself, or wait with `wait_for_work`.")

    def _wait(self, member, ask, gone) -> dict:
        end = time.monotonic() + WAIT_SECONDS
        waited = [s for s in self.starts if s["status"] == "working"
                  and (member is None or s["member"] == member.id)]
        if not waited:
            if member is not None:
                return _yes(self._results(member))
            return _yes("No member is working. " + self._list())
        while True:
            with self._cv:
                done = [s for s in waited if s["status"] != "working"]
                asks = next((s for s in waited if s["name"] in self._asking), None)
            if done:
                still = [self._member(s["member"]).title or s["member"] for s in waited
                         if s["status"] == "working"]
                return _yes("\n\n".join(self._results(self._member(s["member"])) for s in done)
                            + (f"\n\nStill working: {', '.join(still)}." if still else ""))
            if self.needs is not None or self.closed:
                return _no("This run is stopping here for now, and goes on later: "
                           + str((self.needs or {}).get("detail") or "it is ending")
                           + ". End your turn.")
            if asks is not None:
                self._ask_person(asks, ask)
                continue
            if gone():
                return _no("Nobody waits any more.")
            if time.monotonic() >= end:
                return _yes("Still working: " + ", ".join(
                    self._member(s["member"]).title or s["member"] for s in waited)
                    + ". Wait again, or go on with work of your own.")
            with self._cv:
                self._cv.wait(_POLL)

    # Asks the person what start ``s`` waits with (a checkpoint, a conflict in it), through the
    #   agent's own run, and gives it their answer; without one it is stopped.
    def _ask_person(self, s: dict, ask) -> None:
        name = self._member(s["member"]).title or s["member"]
        q = str(self._asking[s["name"]].get("question") or "Go on?")
        got = ask(f"{name}: {q}", ["Go on", "Stop it"])
        with self._cv:
            if got.get("answered"):
                self._answers[s["name"]] = {
                    "decision": "approve" if got.get("choice") == 0 else "reject", "by": "owner"}
            else:
                self._stopping.add(s["name"])
                s["detail"] = str(got.get("why") or "no answer came")
            self._asking.pop(s["name"], None)
            self._cv.notify_all()

    def _bring_in(self, member: hw.Route) -> dict:
        name = member.title or member.id
        s = self._last(member)
        if s is None:
            return _no(f"{name} has not been started.")
        if s["status"] == "working":
            return _no(f"{name} is still working. Wait for it first.")
        if s["merged"]:
            return _yes(f"{name}'s work was brought in already.")
        if s["status"] != "completed":
            return _no(f"{name} did not finish, so there is nothing to bring in: "
                       f"{s['detail'] or s['status']}. Start it again with what to do differently.")
        try:
            with self._git:
                def planned(commit: str, conflicts) -> None:
                    self.held.save(pending={"name": s["name"], "commit": commit,
                                            "conflicts": list(conflicts)})

                done = self.copies.merge(s["name"], s["theirs"], s["base"], self.workspace, planned)
                self._brought(s, list(done.conflicts))
        except (route_copies.CopiesError, OSError) as exc:
            return _no(f"{name}'s change could not be merged: {exc}. Your working copy is as it was; "
                       "save what you are writing and try again.")
        if s["conflicts"]:
            return _yes(f"{name}'s change is in your working copy, and you both changed the same "
                        f"places in: {', '.join(s['conflicts'][:FILES])}. Where a file could hold "
                        "both, it does, between <<<<<<< and >>>>>>> marks: make each such place do "
                        "what both meant, and take the marks out. Look at the others as they are now.")
        if not s["files"]:
            return _yes(f"{name} changed no file, so there was nothing to merge.")
        return _yes(f"{name}'s change is in your working copy: {_files(s['files'])}.")

    # Keeps that start ``s`` is in the agent's working copy, with what both had changed.
    def _brought(self, s: dict, conflicts: list[str]) -> None:
        s.update(merged=True, conflicts=conflicts)
        self.held.save(pending={})
        self._said(self._member(s["member"]), "conflict" if conflicts else "merged",
                   files=s["files"][:200], conflicts=conflicts[:200])
        with contextlib.suppress(OSError):
            file_lock.rmtree(self.folder / s["name"] / s["member"] / "workspace",
                             ignore_errors=True)

    def _stop(self, member: hw.Route) -> dict:
        name = member.title or member.id
        s = self._last(member)
        if s is None or s["status"] != "working":
            return _yes(f"{name} is not working.")
        with self._cv:
            self._stopping.add(s["name"])
            self._cv.notify_all()
        t = self._threads.get(s["name"])
        if t is not None:
            t.join(60)
        return _yes(f"{name} was stopped." if s["status"] != "working" else f"{name} is stopping.")

    # ------------------------------------------------------------ what the members do

    # Runs start ``s`` on a thread of its own, from its checkpoint when it has one.
    def _go(self, s: dict) -> None:
        self.held.save()
        ctx = self._context.copy()
        ctx.run(routes.leave_graph)
        t = threading.Thread(target=ctx.run, args=(self._work, s), daemon=True,
                             name=f"team-{s['name']}")
        self._threads[s["name"]] = t
        t.start()

    def _work(self, s: dict) -> None:
        r = self._run_of(s)
        try:
            # (Here, where it holds up nobody else: it can wait for a second.)
            if (made := self._made.pop(s["name"], None)) is not None:
                plain_copy.settle_indexes([made])
            stand = self._drive(s, r)
        except BaseException as exc:  # noqa: BLE001 - its agent is told, and may start it again
            self._keep(s, r.stand())
            self._ended(s, "failed", f"{type(exc).__name__}: {exc}")
            return
        if stand is None:
            return              # (the run waits: it goes on when that is resumed)
        self._keep(s, stand)
        if stand.status != "ended":
            self._ended(s, "stopped", s["detail"] or f"{name_of(self.node)} stopped it")
            return
        try:
            if stand.done:
                ws = self.folder / s["name"] / s["member"] / "workspace"
                with self._git:
                    theirs = self.copies.snapshot(s["name"], ws, s["base"])
                    s.update(theirs=theirs,
                             files=list(self.copies.changed(s["name"], s["base"], theirs)))
        except (route_copies.CopiesError, OSError) as exc:
            self._ended(s, "failed", f"its change could not be read: {exc}")
            return
        self._ended(s, "completed" if stand.done else "failed",
                    "" if stand.done else str((stand.halt or {}).get("detail") or ""))

    # Keeps what start ``s`` made, as its own run (``stand``) has it: its member's own steps alone.
    def _keep(self, s: dict, stand) -> None:
        v, mine = stand.values if stand is not None else {}, set(
            hw.route_nodes(self.run.workflow, self._member(s["member"]).start))
        trail = [k for k in v.get("trail") or () if k in mine]
        s["made"] = {"trail": trail,
                     "visits": {k: n for k, n in (v.get("visits") or {}).items() if k in trail},
                     "results": {k: x for k, x in (v.get("results") or {}).items() if k in trail}}

    # Returns: Where start ``s`` (its run ``r``) stands once it ended or was stopped; None when it waits with the run.
    def _drive(self, s: dict, r: routes.RouteRun):
        from harness.runtime import pause_request

        answer = {"allowance": True}
        while True:
            now = r.stand()
            stand = r.drive(answer if now is not None and now.status == "asking" else None)
            if stand.status == "ended":
                return stand
            kind = str((stand.ask or {}).get("kind") or "pause")
            with self._cv:
                if s["name"] in self._stopping:
                    return stand
                if kind in routes.WAITS and self.needs is None and not self.closed:
                    self.needs = dict(stand.ask)
                    self._cv.notify_all()
                if self.needs is not None:
                    return None
                if self.closed:
                    return stand
                if stand.status == "asking" and kind == "person":
                    self._asking[s["name"]] = dict(stand.ask)
                    self._cv.notify_all()
                    while s["name"] not in self._answers and not self._halted(s["name"]):
                        self._cv.wait(_POLL)
                    answer = self._answers.pop(s["name"], None)
                    self._asking.pop(s["name"], None)
                    continue
            # Paused with the run: it goes on when that does.
            answer = {"allowance": True}
            while pause_request.pause_requested(Path(self.run.run_dir)) \
                    and not self._halted(s["name"]):
                time.sleep(_POLL)

    # Returns: Whether start ``name`` is to stop where it is: told to, or the whole team is.
    def _halted(self, name: str) -> bool:
        return self.closed or self.needs is not None or name in self._stopping \
            or self.run.stopped()

    # Returns: The run of start ``s``: its member's steps, each told what the agent asks of it this
    #   time, going on from what its earlier starts counted.
    def _run_of(self, s: dict) -> routes.RouteRun:
        member = self._member(s["member"])
        mine = set(hw.route_nodes(self.run.workflow, member.start))
        asked = f"What {name_of(self.node)}, who leads this work, asks of you now:\n\n{s['task']}"
        nodes = [n.model_copy(update={"task": f"{n.task}\n\n{asked}".strip()})
                 if n.id in mine and hasattr(n, "task") else n for n in self.run.workflow.nodes]

        # What a step says as it ends is kept for the agent; a team's words never outlive its run.
        def record(event) -> None:
            if isinstance(event, events.AdapterFinished) and event.said:
                s["said"][event.state] = event.said[:SAID_CHARS]
            self.run.record(event)

        run = replace(self.run, workflow=self.run.workflow.model_copy(update={"nodes": nodes}),
                      record=record, stopped=lambda: self._halted(s["name"]),
                      workspace=self.workspace, live=False)
        earlier = self._state(before=s)
        # (Each start's visits are its own, also after one that was stopped inside a step.)
        n = [x["name"] for x in self.starts if x["member"] == member.id].index(s["name"])
        was = {**self.before["visits"], **earlier["visits"]}
        visits = {**was, **({k: int(was.get(k, 0)) + n for k in mine} if n else {})}
        start = {"results": {**self.before["results"], **earlier["results"]}, "visits": visits,
                 "taken": {k: n for k, n in self.before["taken"].items()
                           if k.split("#", 1)[0] not in mine}, "steps": 0, "trail": []}
        return routes.RouteRun(run, self.node, self.visit, member, self.folder / s["name"], start,
                               self.run.workflow.max_steps, start_id=s["name"])

    def _ended(self, s: dict, status: str, detail: str) -> None:
        with self._cv:
            s.update(status=status, detail=detail[:2000])
            self.held.save()
            self._cv.notify_all()
        step_starts.keep_end(replace(self.run, workspace=None), self.node.id, self.visit, s["name"])
        self._said(self._member(s["member"]), status, detail=detail[:2000], files=s["files"][:200])

    # ------------------------------------------------------------ what is told of them

    def _said(self, member: hw.Route, what: str, **more) -> None:
        routes.said(self.run, self.node, self.visit, member, what, lead=name_of(self.node), **more)

    def _named(self, name: str) -> dict:
        return next(s for s in self.starts if s["name"] == name)

    def _member(self, mid: str) -> hw.Route:
        return next(m for m in self.node.team if m.id == mid)

    def _last(self, member: hw.Route) -> dict | None:
        return next((s for s in reversed(self.starts) if s["member"] == member.id), None)

    def _working(self, member: hw.Route) -> bool:
        return any(s["status"] == "working" and s["member"] == member.id for s in self.starts)

    # Returns: The team as text: each member, its steps, where it stands.
    def _list(self) -> str:
        out = ["Your team:"]
        for m in self.node.team:
            steps = [n for k in hw.route_nodes(self.run.workflow, m.start)
                     if (n := self.run.workflow.node(k)).type != "routes"]
            s = self._last(m)
            stands = ("not started" if s is None else "work brought in" if s["merged"] else
                      {"working": "working", "completed": "finished, not brought in",
                       "failed": "did not finish", "stopped": "stopped"}[s["status"]])
            out.append(f"- {m.title or m.id} (`{m.id}`): " + "; then ".join(
                f"{n.label or n.id} ({getattr(n, 'entry', '') or getattr(n, 'agent', '')})"
                for n in steps) + f". {stands[0].upper()}{stands[1:]}.")
        return "\n".join(out)

    # Returns: What ``member`` did the last time, as text.
    def _results(self, member: hw.Route) -> str:
        from harness.host import graph

        name, s = member.title or member.id, self._last(member)
        if s is None:
            return f"{name} has not been started."
        if s["status"] == "working":
            return f"{name} is working on: {s['task'][:600]}"
        head = {"completed": f"{name} finished.", "failed": f"{name} did not finish: {s['detail']}",
                "stopped": f"{name} was stopped: {s['detail']}"}[s["status"]]
        got = self._of(s)["results"]
        parts = [head]
        for k, said in s["said"].items():
            parts.append(f"What {k} said it did:\n{said}")
        parts.append(graph._handoff(self.run, SimpleNamespace(inputs=list(got)), got))
        if s["status"] == "completed":
            parts.append(f"It changed {_files(s['files'])}." if s["files"] else "It changed no file.")
            if s["files"] and not s["merged"]:
                parts.append("Its copy is not in yours until you call `bring_in`.")
        text = "\n\n".join(p for p in parts if p)
        return text if len(text) <= RESULT_CHARS else text[:RESULT_CHARS] + "\n[... cut]"

    # Returns: What start ``s`` added to the run's state, of its member's own steps ({"results",
    #   "visits", "trail"}): a step whose change is in the agent's working copy worked there, one
    #   whose change is not is said to have changed nothing.
    def _of(self, s: dict) -> dict:
        from harness.host import run_files

        made = s.get("made") or {"results": {}, "visits": {}, "trail": []}
        here = {"workspace": run_files._rel(self.workspace or self.run.workspace, self.run.run_dir)} \
            if s["merged"] else {"shared": False}
        return {**made, "results": {k: {**r, **(here if r.get("shared") else {})}
                                    for k, r in made["results"].items()}}

    # Returns: What every start (those before ``before``, when given) added to the run's state.
    def _state(self, before: dict | None = None) -> dict:
        out: dict = {"results": {}, "visits": {}, "trail": []}
        for s in self.starts:
            if s is before:
                break
            if s["status"] == "working" and before is None:
                continue
            got = self._of(s)
            out["results"].update(got["results"])
            out["visits"].update(got["visits"])
            out["trail"] += got["trail"]
        return out

    # Returns: The state its members add to the run ("merge") and what became of each ("team":
    #   {member id: {"title", "status", "starts", "brought_in", "left_out" (its last change was not brought in),
    #   "files", "detail"}}).
    def outcome(self) -> dict:
        team = {}
        for m in self.node.team:
            mine = [s for s in self.starts if s["member"] == m.id]
            last = mine[-1] if mine else {}
            team[m.id] = {"title": m.title or m.id, "status": last.get("status", "not started"),
                          "starts": len(mine), "brought_in": any(s["merged"] for s in mine),
                          "left_out": last.get("status") == "completed" and bool(last.get("files"))
                          and not last.get("merged"),
                          "files": sorted({f for s in mine if s["merged"] for f in s["files"]}),
                          "detail": last.get("detail", "")}
        # (The bound on a team is on how often it is started, so its steps are not counted in the
        # run's bound of steps.)
        return {"merge": {**self._state(), "taken": {}, "steps": 0}, "team": team}


# Runs agent node ``node`` as the leader of its team.
# Returns: The node's result, with each member's part under "team" and, under "merge", what the
#   members' steps add to the run's state.
def run_lead(run, journal, node, visit: int, results: dict, state: dict) -> dict:
    from harness.host import graph
    from harness.record import budget

    # Its members may work on its own place on a plan, when no other is free.
    from harness.subscription import account_slots

    places = account_slots.TEAM.set(account_slots.Loan(account_slots.TEAM.get()))
    team = Team(run, node, visit, results, state)
    # The run's allowance is shared out over the agent and the members beside it.
    share = budget.concurrent_calls.set(budget.concurrent_calls.get() * (1 + len(node.team)))
    team._context = contextvars.copy_context()
    try:
        result = graph._run_entry(run, journal, node, visit, results, team=team)
    finally:
        budget.concurrent_calls.reset(share)
        account_slots.TEAM.reset(places)
        team.close()
    got = team.outcome()
    left = [t["title"] for t in got["team"].values() if t["left_out"]]
    if left and result.get("status") == "completed":
        result["detail"] = (f"{result.get('detail') or ''}\n\nNot brought in: "
                            f"{', '.join(left)}.").strip()[:4000]
    if result.get("status") == "completed":
        for s in team.starts:
            with contextlib.suppress(OSError):
                file_lock.rmtree(team.folder / s["name"] / s["member"] / "workspace",
                                 ignore_errors=True)
    return {**result, **got}


def _yes(text: str) -> dict:
    return {"ok": True, "text": text}


def _no(text: str) -> dict:
    return {"ok": False, "text": text}


# Returns: ``files`` in a sentence ("3 files: a.py, b.py, c.py").
def _files(files: list[str]) -> str:
    more = f" and {len(files) - FILES} more" if len(files) > FILES else ""
    return f"{len(files)} file{'' if len(files) == 1 else 's'}: {', '.join(files[:FILES])}{more}"


__all__ = ("Team", "name_of", "run_lead")
