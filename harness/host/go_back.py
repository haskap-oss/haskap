# harness/host/go_back.py
# Purpose: Goes back to an earlier step of a run and tries another way from there. The old run is left as
#   it is, and a new one takes up from where it stood as that step began (harness.host.step_starts):
#   the same results, visits and spending, the working copy as it was, the records of what was done
#   before, and nothing of what came after.
# Used by: harness.host.cli (`harness host back`), harness.ui.go_back (what the page says before it, and
#   starting it), tests/host/test_go_back.py.
#
# Why a new run and not the old one wound back: a run's records, checked candidates, approvals and
# published branches name each other by commit and by run, and its page, the conversation, the Library
# and its pull request read them for as long as they exist. A run of its own keeps all of that true,
# lets the two be compared, and is the conversation's next round as Fix it and try again is.
#
# What each place is:
#   * a step of the run's own flow: the run's state then, and the copy as it was;
#   * routes that run at the same time, or an agent with a team: that step from its start, with every
#     route or member in it;
#   * a step inside a route: the routes beside it are kept, not run again. One that had finished is taken
#     as it ended; one that failed goes on from the step it failed at (or the work could never come
#     together); one that had not ended goes on from where it was. Then all are brought together again;
#   * a step of a member of a team: the agent that leads it starts its turn again, as it does after a
#     crash, told where its team stands, on its copy as it was when that member started; the member goes
#     on from the step, and the members started before it are kept. What was started after it is not.
#   * a step that ran more than once: each time is a place of its own.
#   * a step two agents tried at the same time (harness.host.race): both try it again. Or, with ``take``, the
#     attempt whose work did not go on is taken instead: neither tries it again, both attempts and their
#     records are kept, and the run goes on with that one's change.
#
# The plan is the run's own as it was when the step began, with what each kept route's part of it had
# become: never the conversation's newest plan.

from __future__ import annotations

import bisect
import copy
import json
import os
import re
import shutil
import time
from pathlib import Path

from harness.host import (
    lead,
    race,
    route_copies,
    routes,
    run_files,
    step_starts,
    subcycle,
)
from harness.host import workflow as hw
from harness.host.kept_copies import KeptError
from harness.host.replan import WORK
from harness.host.run_files import RUN_FILE
from harness.platform import native
from harness.record import events
from harness.record.jsonl import append_text, read_steps
from harness.runtime import file_lock, plain_copy
from harness.ui.words import Said

MAX_NOTE = 2000
_LAST = float("inf")
# What brings routes' work together, or a member's into its agent's: said again when it is done again.
_TOGETHER = frozenset({"merged", "conflict", "tests_passed", "tests_failed", "tests_mended", "tests_left"})
# The records of a run and of its steps' requests.
AUDIT, PROXY = "audit.jsonl", "proxy.jsonl"
# What the window keeps for a run beside the runs (harness.ui.host_runs) that the run itself reads.
OURS = ("library", "documents")
# Where the routes, the attempts and the teams of a run's steps are, in its host folder.
BESIDE = (routes.FOLDER, race.FOLDER, lead.FOLDER)


# Why a run cannot go back to a step, for the page (harness.ui.words.said_error_text) and in English;
#   ``kind``: running, not_run, not_kept, plan, note, model or run.
class GoBackError(Said, ValueError):
    def __init__(self, why="", /, kind: str = "run", **values):
        super().__init__(why, **values)
        self.kind = kind


# Returns: What is called ``name`` in the folder of each route, attempt and member's start in host folder ``host``: Haskap's
#   own, never one of that name in a project they work in.
def _beside(host: Path, name: str) -> list[Path]:
    return [p for d in BESIDE for p in (host / d).glob(f"*/*/{'*/' if d == lead.FOLDER else ''}{name}")]


# Returns: The step a row of a run's records is about, "" when it names none.
def _owner(row: dict) -> str:
    if row.get("event") == "host_route":
        return f"route:{row.get('node')}:{row.get('route')}"
    return next((str(row[k]) for k in ("state", "node", "step", "for_step") if isinstance(row.get(k), str)
                 and row[k]), "")


# Where run ``run_dir`` goes back to: step ``node``, its ``visit`` (0: the last time it ran). Reading it
#   changes nothing.
class Back:

    # ``take``: the attempt at the step to take instead of the one whose work went on ("" for neither).
    # Errors: GoBackError when that place cannot be gone back to.
    def __init__(self, run_dir: Path, node: str, visit: int = 0, take: str = "") -> None:
        from harness.host import runs

        self.dir, self.take, self.taken = Path(run_dir), take, ("", "")
        self.host = self.dir / run_files.HOST_DIR
        # (An attempt at a step is no place of its own: its step is.)
        self.tries = hw.attempts(run_files.read_json(self.host / run_files.WORKFLOW) or {})
        self.node = node = hw.step_of(self.tries, node)
        self.settings = run_files.read_json(self.host / RUN_FILE)
        if not isinstance(self.settings, dict):
            raise GoBackError("This run’s own records cannot be read, so it cannot go back to a step.")
        if (runs.describe(self.dir) or {}).get("state") == "running":
            raise GoBackError("This run is still working. Pause or stop it, then go back to a step.",
                              kind="running")
        self.rows = read_steps(self.dir / AUDIT)
        self.visits = sorted({int(r.get("visit") or 0) for r in self.rows
                              if r.get("event") == "host_step" and r.get("node") == node})
        if not self.visits:
            raise GoBackError("That step has not finished in this run, so there is nothing to go back to.",
                              kind="not_run")
        self.visit = int(visit) or self.visits[-1]
        if self.visit not in self.visits:
            raise GoBackError("That step did not run that many times.", kind="not_run")
        self.kept = step_starts.contents(self.dir)
        self.at = self._start(node, self.visit)
        # The routes and teams it is in, outermost first, each with its own start.
        self.levels = [(w, self._start(w["node"], int(w["visit"]))) for w in self.at["within"]]
        self.plan = self._plan()
        self.tries = {**self.tries, **hw.attempts(self.plan.dump())}
        self._limits()
        if take:
            self._taking()

    # Has the attempts at the step kept, whole, for the one the person takes instead.
    # Errors: GoBackError when it cannot be taken.
    def _taking(self) -> None:
        held = run_files.read_json(self.host / race.FOLDER / f"{self.node}-{self.visit}" / routes.STATE)
        rows = held.get("attempts") if isinstance(held, dict) else None
        row = rows.get(self.take) if isinstance(rows, dict) and len(rows) == len(hw.TRIES) else None
        if row is None:
            raise GoBackError("Haskap did not keep both attempts at that step, so the other one cannot be taken.",
                              kind="not_kept")
        if row.get("status") != "completed":
            raise GoBackError("{name} did not finish that step, so its work cannot be taken.", kind="not_kept",
                              name=str(row.get("name") or self.take))
        if (held.get("decided") or {}).get("winner") == self.take:
            raise GoBackError("{name}'s work is the one that went on.", kind="not_kept",
                              name=str(row.get("name") or self.take))
        # (Whose work goes on, and whose not.)
        self.taken = (str(row.get("name") or self.take), next(
            (str(r.get("name") or k) for k, r in rows.items() if k != self.take), ""))
        # (Their records are kept up to where the step ended: a later time of it is not.)
        end = next(at for at, r in _rows(self.dir / AUDIT, "host_step") if r.get("node") == self.node and int(r.get("visit") or 0) == self.visit)
        later = [r for r in self._starts() if r["logs"].get(AUDIT, 0) > end]
        upto = min(later, key=lambda r: r["logs"][AUDIT])["logs"] if later else dict.fromkeys(
            self._records(), _LAST)
        under = {k for k in self.tries if self._raced(k) == self.node}
        for o in [*under, *(f"route:{self.node}:{t}" for t in hw.TRIES)]:
            self.upto[o] = upto

    # Returns: The step of the plan whose attempt ``nid`` is, or is a member of the team of ("" for none).
    def _raced(self, nid: str) -> str:
        if nid not in self.tries:
            return ""
        own, _t = self.tries[nid]
        return next((n.id for n in self.plan.nodes if getattr(n, "race", None) is not None and (
            n.id == own or own in [k for r in hw.parts_of(n) for k in hw.route_nodes(self.plan, r.start)])), "")

    # Returns: The steps that start with node ``start`` of a route (harness.host.workflow.route_nodes), with the
    #   attempts at them and what their records are of.
    def _steps_from(self, start: str) -> list[str]:
        ids = hw.route_nodes(self.plan, start)
        return [*ids, *(k for k, (own, _t) in self.tries.items() if own in ids),
                *(f"route:{n}:{t}" for n in ids for t in hw.TRIES)]

    # Returns: The start of step ``node``'s ``visit``. Errors: GoBackError when it was not kept.
    def _start(self, node: str, visit: int) -> dict:
        got = step_starts.read(self.dir, node, visit)
        if got is None:
            raise GoBackError("Haskap did not keep this project as it was before that step, so it cannot "
                              "go back there. It keeps this for every step of a run started from now on.",
                              kind="not_kept")
        if got.get("why"):
            raise GoBackError("Haskap could not keep this project as it was before that step, so it cannot "
                              "go back there: {why}", kind="not_kept", why=str(got["why"]))
        return got

    def _json(self, sha: str):
        try:
            return self.kept.get_json(sha)
        except KeptError as exc:
            raise GoBackError("What Haskap kept of that step cannot be read, so it cannot go back there.",
                              kind="not_kept") from exc

    # -------------------------------------------------------------- what is kept and what is not

    # Works out how far each step's records are kept: those of what came before, whole, and of the
    #   routes and members beside it as far as each is taken. self.upto: {owner: ({record: bytes})}; one
    #   not in it is kept up to the step itself. self.beside: [{"level", "id", "how" (done | redo | live
    #   | fresh), ...}].
    def _limits(self) -> None:
        self.upto: dict[str, dict] = {}
        self.beside: list[dict] = []
        for k, (w, start) in enumerate(self.levels):
            node = self.plan.node(w["node"])
            if node is None:
                raise GoBackError("The plan this run had then cannot be put together again.", kind="plan")
            (self._team if w["member"] else self._routes)(k, w, start, node)

    # The routes beside the one the step is in.
    def _routes(self, k: int, w: dict, start: dict, node) -> None:
        folder = self.host / routes.FOLDER / f"{w['node']}-{w['visit']}"
        for r in node.routes:
            if r.id == w["id"]:
                continue
            how = {"level": k, "id": r.id, "route": r, "folder": folder / r.id}
            stand = _stand(folder / r.id, f"{w['node']}-{w['visit']}-{r.id}")
            end = step_starts.read_end(self.dir, w["node"], w["visit"], r.id)
            owners = [*self._steps_from(r.start), f"route:{w['node']}:{r.id}"]
            if stand is None:
                how.update(how="fresh", files=start["files"])
                upto = start["logs"]
            elif stand["status"] == "live":
                if not (folder / r.id / "workspace").is_dir() and start["files"]:
                    raise self._gone(r)
                how["how"], upto = "live", None
            elif stand["done"]:
                if end is None or end.get("why"):
                    raise self._gone(r)
                how.update(how="done", files=end["files"])
                upto = end["logs"]
            else:
                # Failed: it goes on from where it failed, or the work could never come together.
                at, visits = stand["failed"], stand["values"].get("visits") or {}
                again = step_starts.read(self.dir, at, int(visits.get(at, 0)) + 1) if at else None
                again = again or self._start(at, int(visits.get(at) or 1))
                how.update(how="redo", files=again["files"], start=again)
                upto = again["logs"]
            self.beside.append(how)
            for o in owners:
                self.upto[o] = upto if upto is not None else dict.fromkeys(self._records(), _LAST)

    # The members started before the one the step is of; what was started after it is not taken.
    def _team(self, k: int, w: dict, start: dict, node) -> None:
        folder = self.host / lead.FOLDER / f"{w['node']}-{w['visit']}"
        starts = (run_files.read_json(folder / routes.STATE) or {}).get("starts") or []
        n = next((i for i, s in enumerate(starts) if s.get("name") == w["id"]), None)
        first = next((r for r in self._starts() if r["within"] and len(r["within"]) == k + 1
                      and r["within"][-1]["id"] == w["id"] and r["within"][-1]["node"] == w["node"]
                      and not (self._json(r["state"]).get("trail"))), None)
        if n is None or first is None:
            raise GoBackError("Haskap did not keep how that team stood then, so it cannot go back to that "
                              "step. Go back to the step that leads the team instead.", kind="not_kept")
        mine, after = starts[n], set(starts[n].get("after") or ())
        kept = []
        for s in starts[:n]:
            live = s.get("status") == "working"
            end = step_starts.read_end(self.dir, w["node"], w["visit"], s["name"])
            kept.append({**s, "merged": s["name"] in after,
                         "conflicts": s.get("conflicts") or [] if s["name"] in after else []})
            upto = dict.fromkeys(self._records(), _LAST) if live or end is None else end["logs"]
            for o in self._owners(node, w, s["member"]):
                self.upto[o] = upto
        # A member started later, too: nothing of that time.
        for s in starts[n + 1:]:
            if s["member"] != mine["member"] and not any(x["member"] == s["member"] for x in kept):
                for o in self._owners(node, w, s["member"]):
                    self.upto[o] = {}
        trail = self._json((self.levels[k + 1][1] if k + 1 < len(self.levels) else self.at)["state"]).get(
            "trail") or []
        self.beside.append({"level": k, "id": w["id"], "how": "team", "folder": folder, "files": first["files"],
                            "starts": [*kept, {
                                "name": mine["name"], "member": mine["member"], "task": mine["task"],
                                "status": "working", "detail": "", "files": [], "merged": False,
                                "said": {x: t for x, t in (mine.get("said") or {}).items() if x in trail},
                                "conflicts": [], "after": sorted(after), "base": mine.get("base", "")}],
                            "tip": mine.get("base", "")})

    def _owners(self, node, w: dict, member: str) -> list[str]:
        m = next((m for m in node.team if m.id == member), None)
        return [*(self._steps_from(m.start) if m else ()), f"route:{w['node']}:{member}"]

    def _gone(self, r) -> GoBackError:
        return GoBackError("“{name}” ran beside that step, and what it made is not kept, so the two could "
                           "not be brought together again. Go back to the step before the routes instead.",
                           kind="not_kept", name=r.title or r.id)

    def _records(self) -> list[str]:
        return list(step_starts._logs(self.dir))

    # Returns: Every step's start the run kept.
    def _starts(self) -> list[dict]:
        return [got for n, vs in step_starts.kept(self.dir).items() for v in vs
                if (got := step_starts.read(self.dir, n, v)) is not None]

    # Returns: Up to where the records of ``owner`` in file ``name`` are kept, in bytes.
    def _limit(self, owner: str, name: str) -> float:
        logs = self.upto.get(owner)
        return (self.at["logs"] if logs is None else logs).get(name, 0)

    # Returns: The lines of record ``name`` that are kept, as data.
    def lines(self, name: str) -> list[dict]:
        if name == PROXY or name not in self._records():
            return self._requests() if name == PROXY else []
        out = []
        for at, row in _rows(self.dir / name):
            owner = _owner(row)
            limit = self.at["logs"].get(name, 0) if row.get("event") == "host_route" \
                and row.get("status") in _TOGETHER else self._limit(owner, name)
            if at < limit:
                out.append(row)
        return out

    # The requests are recorded by the grant they were sent on, and the call it is of.
    def _requests(self) -> list[dict]:
        whose: dict[str, str] = {}
        for r in self.rows:
            for g in [r.get("grant_id"), *(c.get("grant_id") for c in r.get("connections") or ()
                                           if isinstance(c, dict))]:
                if g and _owner(r):
                    whose.setdefault(str(g), _owner(r))
        got = _rows(self.dir / PROXY) if (self.dir / PROXY).is_file() else []
        calls: dict[str, str] = {}
        for _at, r in got:
            if str(r.get("grant_id") or "") in whose and r.get("call_id"):
                calls.setdefault(str(r["call_id"]), whose[str(r["grant_id"])])
        return [r for at, r in got if at < self._limit(
            whose.get(str(r.get("grant_id") or "")) or calls.get(str(r.get("call_id") or ""), ""), PROXY)]

    # Returns: Whether the start ``rec`` of a step came before where the run goes back to.
    def before(self, rec: dict) -> bool:
        return rec["logs"].get(AUDIT, 0) < self._limit(rec["node"], AUDIT)

    # Returns: ([(step, visit)] that are kept, [step] that are done again: the step itself first), each in
    #   the order they ended. With an attempt taken instead the step is not done again: what follows is.
    def steps(self) -> tuple[list[tuple[str, int]], list[str]]:
        kept, again = [], [] if self.take else [self.node]
        for at, r in _rows(self.dir / AUDIT, "host_step"):
            if r.get("node_type") == "end":
                continue
            nid, visit = str(r.get("node")), int(r.get("visit") or 0)
            if nid in self.tries:       # (An attempt: its step is what is counted.)
                continue
            if at < self._limit(nid, AUDIT) or self.take and (nid, visit) == (self.node, self.visit):
                kept.append((nid, visit))
            elif nid not in again:
                again.append(nid)
        return kept, again

    # Returns: What had been spent when the step began, with what the routes and members beside it spent
    #   after it, as a ledger's summary (harness.record.budget).
    def spent(self) -> dict:
        if not self.levels and not self.take:
            return dict(self.at.get("ledger") or {})
        from harness.host import estimate

        # (Before the routes nothing was under way: from there on, each request is counted by itself.)
        first = self.levels[0][1] if self.levels else self.at
        out, base = dict(first.get("ledger") or {}), self._offsets(first)
        rows = [r for r in self.lines(PROXY) if r.get("_at", 0) >= base]
        more = estimate.spent(rows) or 0.0
        stages = dict(out.get("usd_by_stage") or {})
        stages["build"] = round(float(stages.get("build") or 0) + more, 6)
        out.update(usd=round(float(out.get("usd") or 0) + more, 6), usd_by_stage=stages,
                   tokens=int(out.get("tokens") or 0) + sum(int(r.get("tokens") or 0) for r in rows))
        return out

    @staticmethod
    def _offsets(rec: dict) -> int:
        return int(rec["logs"].get(PROXY, 0))

    # -------------------------------------------------------------- the plan

    # Returns: The run's plan as it was when the step began, each route beside it with its part as it had
    #   become when that ended.
    def _plan(self) -> hw.HostWorkflow:
        plan = self._json(self.at["plan"])
        for w, _start in self.levels:
            if w["member"]:
                continue
            node = next((n for n in plan["nodes"] if n["id"] == w["node"]), None)
            for r in (node or {}).get("routes") or ():
                end = step_starts.read_end(self.dir, w["node"], w["visit"], r["id"])
                if r["id"] != w["id"] and end is not None:
                    _graft(plan, self._json(end["plan"]), w["node"], r["id"])
        try:
            return hw.parse(plan)
        except hw.HostWorkflowError as exc:
            raise GoBackError("The plan this run had then cannot be used now: {why}", kind="plan",
                              why="; ".join(exc.problems)) from None

    # Returns: Whether the step takes a note, and whether it takes another model.
    def takes(self) -> tuple[bool, bool]:
        if self.take:
            return False, False
        n = self.plan.node(self.node)
        return n is not None and (n.type in WORK or n.type == "routes"), n is not None and n.type in WORK

    # Errors: GoBackError when the step takes no ``note`` or no ``model`` of its own.
    def check(self, note: str, model: str) -> None:
        takes_note, takes_model = self.takes()
        if note and not takes_note:
            raise GoBackError("That step takes no note: nobody works on it but Haskap or you.", kind="note")
        if model and not takes_model:
            raise GoBackError("That step works on no model of its own.", kind="model")
        if len(note) > MAX_NOTE:
            raise GoBackError("Say it in at most {n} characters.", kind="note", n=MAX_NOTE)

    # Returns: The plan, as data, with ``note`` told to the step (to the first of each route, for routes)
    #   and ``model`` given to it.
    def changed(self, note: str, model: str) -> dict:
        out = self.plan.dump()
        nodes = {n["id"]: n for n in out["nodes"]}

        # Returns: The steps that start the work of node ``nid``.
        def first(nid: str) -> list[dict]:
            n = nodes[nid]
            return [x for r in n["routes"] for x in first(r["start"])] if n["type"] == "routes" else [n]

        if note:
            for n in first(self.node):
                n["task"] = subcycle.with_note(str(n.get("task") or ""), note)
        if model:
            nodes[self.node]["model"] = model
        return out

    # -------------------------------------------------------------- its working copy

    # Returns: The copies of the project the run still has, where a file only listed may be read.
    def _sources(self) -> list[Path]:
        out = [self.host / "workspace", *_beside(self.host, "workspace")]
        # (A link a run left under that name is no copy of the project.)
        return [p for p in out if p.is_dir() and not p.is_symlink()]

    # Returns: Every list of files a new run needs, each once.
    def _lists(self) -> list[str]:
        return list(dict.fromkeys(x for x in [
            self.at["files"], *(s["files"] for _w, s in self.levels),
            *(b["files"] for b in self.beside if b.get("files"))] if x))

    # Returns: The folders that cannot be put back as they were (installed packages and the like, too large to
    #   keep and changed since). Errors: GoBackError when a file of the project itself cannot.
    def left_out(self) -> list[str]:
        folders: list[str] = []
        try:
            for sha in self._lists():
                lost = self.kept.missing(sha, self._sources())
                if lost["files"]:
                    raise GoBackError("Haskap no longer has {files} as it was before that step, so it cannot "
                                      "go back there.", kind="not_kept",
                                      files=", ".join(sorted(lost["files"])[:3]))
                folders += lost["folders"]
        except KeptError as exc:
            raise GoBackError("What Haskap kept of that step cannot be read, so it cannot go back there.",
                              kind="not_kept") from exc
        return sorted(set(folders))


# Returns: The lines of record ``path`` as data (``events``: only those of these events), each with where it starts, in
#   bytes ("_at" in it too).
def _rows(path: Path, *events: str) -> list[tuple[int, dict]]:
    return native.part("estimate").placed(path, events)


# Returns: Where the route kept in ``folder`` stands ({"status": ended | live, "done", "failed" (the step
#   it failed at), "values"}), read from its checkpoint alone; None when it has not started.
def _stand(folder: Path, thread: str) -> dict | None:
    path = Path(folder) / run_files.CHECKPOINT
    if not path.is_file():
        return None
    from langgraph.graph import END as GRAPH_END

    from harness.host.checkpoint import FileSaver

    saver = FileSaver(path)
    got = saver.get_tuple({"configurable": {"thread_id": thread}})
    if got is None:
        return None
    values = dict(got.checkpoint.get("channel_values") or {})
    if values.get("route") != GRAPH_END or got.pending_writes and any(
            w[1] == "__interrupt__" for w in got.pending_writes):
        return {"status": "live", "done": False, "failed": "", "values": values}
    halt = values.get("halt") or {"kind": "completed"}
    trail = values.get("trail") or [""]
    done = halt.get("kind") == "completed"
    # (An end node after a failure is no step: the one before it is what failed.)
    at = str(halt.get("at") or "")
    return {"status": "ended", "done": done, "values": values,
            "failed": "" if done else at if at in (values.get("results") or {}) and at in trail[-1:]
            and (values["results"][at] or {}).get("halted") is None and not _is_end(values, at)
            else next((n for n in reversed(trail) if not _is_end(values, n)), "")}


# Returns: Whether node ``nid`` of a route's ``values`` is an end: it did no work.
def _is_end(values: dict, nid: str) -> bool:
    r = (values.get("results") or {}).get(nid) or {}
    return "entry" not in r and "routes" not in r and "declared" not in r and "problems" not in r


# Puts route ``rid`` of node ``nid`` as plan ``now`` has it into ``plan`` (both as data).
def _graft(plan: dict, now: dict, nid: str, rid: str) -> None:
    def steps(wf: dict) -> tuple[dict | None, set[str]]:
        node = next((n for n in wf["nodes"] if n["id"] == nid), None)
        r = next((r for r in (node or {}).get("routes") or () if r["id"] == rid), None)
        return r, set(hw.route_nodes(hw.HostWorkflow.model_validate(wf), r["start"])) if r else set()

    (was, old), (new, mine) = steps(plan), steps(now)
    if was is None or new is None or new == was and [n for n in plan["nodes"] if n["id"] in old] == [
            n for n in now["nodes"] if n["id"] in mine] and old == mine:
        return
    was.update(copy.deepcopy(new))
    have = {n["id"] for n in plan["nodes"]} - old
    plan["nodes"] = [n for n in plan["nodes"] if n["id"] not in old] + [
        copy.deepcopy(n) for n in now["nodes"] if n["id"] in mine]
    edges = [copy.deepcopy(e) for e in now["edges"] if e["from"] in mine]
    plan["edges"] = [e for e in plan["edges"] if e["from"] not in old] + edges
    # (An end a step put in since goes to when it fails.)
    plan["nodes"] += [copy.deepcopy(n) for n in now["nodes"] if n["type"] == "end" and n["id"] not in have
                      and any(e["to"] == n["id"] for e in edges)]
    for n in plan["nodes"]:
        was_of = next((x.get("of") or [] for x in now["nodes"] if x["id"] == n["id"]), [])
        if n["type"] in ("check", "person"):
            n["of"] = [i for i in n.get("of") or [] if i not in old or i in mine] + [
                i for i in was_of if i in mine and i not in (n.get("of") or [])]


# ------------------------------------------------------------------ the new run

# Makes run ``new`` of run folder ``run_dir``, standing where step ``node`` of it began (its ``visit``; 0: the
#   last time), told ``note`` and on ``model`` when given, or with attempt ``take`` of it taken. Nothing of the old run is changed.
# Returns: (its folder, its settings, the folders left out of its working copy). It is paused before
#   that step: `harness host resume` goes on with it.
# Errors: GoBackError; the new folder is removed.
def prepare(run_dir: Path, new: str, node: str, visit: int = 0, *, note: str = "", model: str = "",
            take: str = "") -> tuple[Path, dict, list[str]]:
    back = Back(run_dir, node, visit, take)
    back.check(note, model)
    dest = back.dir.parent / new
    if dest.exists():
        raise GoBackError("There is a run of that name already.")
    try:
        return (dest, *_Copy(back, dest, note, model).make())
    except (OSError, KeptError, route_copies.CopiesError, hw.HostWorkflowError) as exc:
        file_lock.rmtree(dest, ignore_errors=True)
        raise GoBackError("The run could not be made again from there: {why}",
                          why=f"{type(exc).__name__}: {exc}"[:400]) from exc
    except BaseException:
        file_lock.rmtree(dest, ignore_errors=True)
        raise


# One new run being made of ``back`` in ``dest``.
class _Copy:

    def __init__(self, back: Back, dest: Path, note: str, model: str) -> None:
        self.back, self.dest, self.note, self.model = back, dest, note, model
        self.host = dest / run_files.HOST_DIR
        self.kept = step_starts.contents(dest)
        # The working copies made whole of others (route_copies.copy_tree's answers).
        self.copied: list[tuple] = []
        # {record: (where each line kept was, where it is now and the end)}.
        self.offsets: dict[str, tuple[list[int], list[int]]] = {}
        # The run's folder, as its records name it, and the new one's.
        places = sorted({str(back.dir), str(back.dir.resolve())}, key=len, reverse=True)
        self._from = re.compile("|".join(re.escape(json.dumps(p)[1:-1]) for p in places) + r"(?=[/\\\"])")
        self._to = json.dumps(str(dest))[1:-1]
        self.starts = [r for r in back._starts() if back.before(r)]

    # Returns: ``doc`` with every path in the old run's folder, and in what the window keeps for it, in the
    #   new one's.
    def moved(self, doc):
        text = re.sub(f"(?:{self._from.pattern})", lambda _m: self._to, json.dumps(doc))
        for d in OURS:
            text = text.replace(f"/.ui/{self.back.dir.name}/{d}", f"/.ui/{self.dest.name}/{d}")
        return json.loads(text)

    # Returns: (its settings, the folders left out).
    def make(self) -> tuple[dict, list[str]]:
        back, old = self.back, self.back.settings
        plan = hw.parse(self.moved(back.changed(self.note, self.model)))
        self.host.mkdir(parents=True)
        left = self._workspaces()
        self._folders()
        plain_copy.settle_indexes(self.copied)
        self._records()
        self._step_starts()
        for n in (run_files.BASELINE,):
            if (back.host / n).is_file():
                shutil.copyfile(back.host / n, self.host / n)
        ws = self.host / "workspace" if back.at["files"] or old.get("workspace") else None
        settings = {**self.moved(old), "run_id": self.dest.name, "started": run_files._now(),
                    "workspace": str(ws) if ws else "", "modifiers": self._modifiers(old),
                    "allowance": [{"usd": old.get("max_usd"), "at": run_files._now()}],
                    "went_back": {"run_id": back.dir.name, "step": back.node, "visit": back.visit,
                                  "note": self.note, "model": self.model, "take": back.taken[0], "left_out": left,
                                  "spent_usd": back.spent().get("usd"), "at": time.time(),
                                  "records": {n: now[-1] for n, (_was, now) in self.offsets.items()}}}
        if follow := self._follow_up(old):
            settings["follow_up"] = follow
        if ws and old.get("run_keys"):
            from harness.host import run_key_files

            run_key_files.write(ws, self.host, old["run_keys"])
            base = run_files.read_json(self.host / run_files.BASELINE) or {}
            if (ws / run_key_files.ENV).is_file():
                base[run_key_files.ENV] = run_files._sha256(ws / run_key_files.ENV)
                run_files.write_json(self.host / run_files.BASELINE, base)
        if ws:
            from harness.host import own_view

            own_view.begin(self.host, ws, back.host)
        run_files.write_json(self.host / "ledger.json", back.spent())
        self._checkpoints(settings, plan)
        kept, again = back.steps()
        row = events.HostWentBack(
            from_run=back.dir.name, node=back.node, visit=back.visit, note=self.note, model=self.model,
            take=back.take, kept=[f"{n}-{v}" for n, v in kept], again=again, left_out=left,
            spent_usd=float(back.spent().get("usd") or 0))
        append_text(self.dest / AUDIT, json.dumps(row.to_record(self.dest.name), ensure_ascii=False))
        run_files.write_json(self.host / run_files.WORKFLOW, plan.dump())
        run_files.write_json(self.host / run_files.STATUS, {
            "status": "paused", "run_id": self.dest.name, "thread_id": "main", "node": self._next(),
            "trail": self._state(self._main()).get("trail") or [], "detail": "gone back to a step"})
        run_files.write_json(self.host / RUN_FILE, settings)
        return settings, left

    # Returns: The start of the run's own flow it goes on from.
    def _main(self) -> dict:
        return self.back.levels[0][1] if self.back.levels else self.back.at

    def _next(self) -> str:
        return self._main()["node"]

    # Returns: The state kept with start ``rec``, in the new run's words. (A change that was put on a branch
    #   is the old run's to publish: the new one makes its own.)
    def _state(self, rec: dict) -> dict:
        state = self.moved(self.back._json(rec["state"]))
        for r in (state.get("results") or {}).values():
            r.pop("applied", None)
        return state

    # Returns: The pull request a round that fixes one goes on with, or None. When the old run pushed its
    #   fix there, the new one's change goes on top of it, as one more commit: a pushed branch is never
    #   rewritten.
    def _follow_up(self, old: dict) -> dict | None:
        from harness.host import publish

        fu = publish.follow_up_of(old)
        if fu is None:
            return None
        pushed = next((r for r in reversed(publish.journal(self.back.dir)) if r.get("event") == "pushed"), None)
        if pushed is None:
            return fu
        return {**fu, "run_id": self.back.dir.name, "head_sha": pushed["final_commit"], "merge_base": "",
                "began": fu.get("began") or fu["head_sha"]}

    # Returns: The run's modifiers, without a model set for the step when it is given another, and with a
    #   branch of its own when the old run has, or may still take, the one named.
    def _modifiers(self, old: dict) -> list:
        out = []
        for x in old.get("modifiers") or []:
            if self.model and x.get("kind") == "model" and x.get("step") == self.back.node:
                continue
            s = x.get("settings") or {}
            status = run_files.read_json(self.back.host / run_files.STATUS) or {}
            if x.get("kind") == "deliverables_to" and s.get("branch") and (
                    (self.back.host / "applied.json").is_file() or status.get("status") != "ended"):
                x = {**x, "settings": {**s, "branch": f"{s['branch'][:90]}-{self.dest.name[-6:]}"}}
            out.append(x)
        return out

    # Puts every working copy the run needs back as it was. Returns: the folders left out.
    def _workspaces(self) -> list[str]:
        back, sources, left = self.back, self.back._sources(), []

        def put(files: str, to: Path) -> None:
            if files:
                left.extend(back.kept.restore(files, to, sources))

        # The run's own: as its flow stood; under a team, the agent's as its member started.
        main = self._main()
        own = {b["level"]: b for b in back.beside if b["how"] == "team"}
        put(own[0]["files"] if 0 in own else main["files"], self.host / "workspace")
        for k, (w, _start) in enumerate(back.levels):
            folder = self._folder(w)
            inner = back.levels[k + 1][1] if k + 1 < len(back.levels) else back.at
            files = own[k + 1]["files"] if k + 1 in own else inner["files"]
            put(files, self._route_folder(w) / "workspace")
            for b in back.beside:
                if b["level"] != k or b["how"] == "team":
                    continue
                to = folder / b["id"] / "workspace"
                if b["how"] == "live":
                    if (b["folder"] / "workspace").is_dir():
                        self.copied.append(route_copies.copy_tree(b["folder"] / "workspace", to))
                else:
                    put(b["files"], to)
                if b["how"] in ("live", "done"):
                    to.parent.mkdir(parents=True, exist_ok=True)
                    self._checkpoint_file(b["folder"] / run_files.CHECKPOINT, to.parent / run_files.CHECKPOINT)
        return sorted(set(left))

    # Returns: Where the new run keeps the routes or the team ``w`` names.
    def _folder(self, w: dict) -> Path:
        return self.host / (lead.FOLDER if w["member"] else routes.FOLDER) / f"{w['node']}-{w['visit']}"

    # Returns: Where it keeps the route, or the start of a member, ``w`` names.
    def _route_folder(self, w: dict) -> Path:
        return self._folder(w) / w["id"] / w["member"] if w["member"] else self._folder(w) / w["id"]

    # Copies the checkpoint of a route as it is, its paths the new run's.
    def _checkpoint_file(self, src: Path, dest: Path) -> None:
        if src != dest:
            shutil.copyfile(src, dest)
        from harness.host.checkpoint import FileSaver

        saver = FileSaver(dest)
        saver.blobs = {k: self._blob(saver, v) for k, v in saver.blobs.items()}
        saver.writes = type(saver.writes)(dict, {o: {i: (w[0], w[1], self._blob(saver, w[2]), w[3])
                                                     for i, w in by.items()} for o, by in saver.writes.items()})
        saver._save()

    def _blob(self, saver, v: tuple[str, bytes]) -> tuple[str, bytes]:
        if v[0] != "msgpack" and v[0] != "json":        # (Nothing, or bytes: no path is in it.)
            return v
        try:
            doc = saver.serde.loads_typed(v)
            now = self.moved(doc) if isinstance(doc, dict | list) else doc
        except (TypeError, ValueError):
            return v
        return v if now == doc else saver.serde.dumps_typed(now)

    # Copies what the kept steps left in the run's folder: each step's own files, checked candidates, the web
    #   pages built, the files beside them.
    def _folders(self) -> None:
        back, held = self.back, self.back.at["held"]
        mine = {f"{r['node']}-{r['visit']}" for r in self.starts}
        gone = {f"{n}-{v}" for n, vs in step_starts.kept(back.dir).items() for v in vs} - mine
        under = {f"{w['node']}-{w['visit']}" for w, _s in back.levels}
        both = f"{back.node}-{back.visit}" if back.take else ""
        for d in step_starts.HELD:
            src = back.host / d
            for p in sorted(src.iterdir()) if src.is_dir() else ():
                step = re.sub(r"-moved\d*$", "", p.name)
                owner = next((o for o in sorted(back.upto, key=len, reverse=True)
                              if p.name == o or p.name.startswith(o + "-")), "")
                if d in ("routes", "teams") and p.name in under or step in gone or not (
                        step in mine or p.name in held.get(d, ()) or owner and back.upto[owner]):
                    continue
                if d == race.FOLDER and p.name == both:
                    continue
                if d == "sites" and p.stat().st_mtime > back.at["at"] and not owner:
                    continue            # (Built again by a later time of the same step.)
                self._bring(p, self.host / d / p.name)
        if both:
            self._attempts(both)
        for rel in back.at["loose"]:
            src = back.dir / rel
            parts = Path(rel).parts
            way = [back.dir.joinpath(*parts[:n]) for n in range(1, len(parts) + 1)]
            if src.is_file() and not any(p.is_symlink() for p in way) and not {
                    "pending", "pending.json", "answers", "answer.json"} & set(parts):
                (self.dest / rel).parent.mkdir(parents=True, exist_ok=True)
                self._bring(src, self.dest / rel)
        for b in back.beside:
            if b["how"] == "team":
                self._team(b)
        for name, sha in back.at["texts"].items():
            run_files.write_json(self.host / name, self.moved(back._json(sha)))
        # (What the run was given from the Library, and the documents it works on.)
        for d in OURS:
            given = back.dir.parent / ".ui" / back.dir.name / d
            there = back.dir.parent / ".ui" / self.dest.name / d
            if given.is_dir() and not there.exists():
                route_copies.copy_tree(given, there)

    # Copies both attempts at the step, kept as ``name``, with the one to take instead: harness.host.race goes
    #   on from there without either trying it again.
    def _attempts(self, name: str) -> None:
        there = self.host / race.FOLDER / name
        self._bring(self.back.host / race.FOLDER / name, there)
        held = self.moved(run_files.read_json(there / routes.STATE) or {})
        for k in ("decided", "merged", "pending", "told", "asks"):
            held.pop(k, None)
        run_files.write_json(there / routes.STATE, {**held, "take": self.back.take})

    # Copies ``src`` (a folder, or a file) to ``dest``, links as links; a repository of Haskap's own that reads
    #   another's objects reads the new run's. Nothing is read or written through a link the run left in it.
    def _bring(self, src: Path, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.is_file():
            shutil.copy2(src, dest)
            return
        route_copies.copy_tree(src, dest)
        # (Only Haskap's own: a project may have a checkpoint.json or a repository of its own.)
        for p in [p for d in BESIDE for p in (self.host / d).glob("*/*.git/objects/info/alternates")]:
            if p.is_relative_to(dest) and p.is_file() and not any(x.is_symlink() for x in (p, p.parent, p.parent.parent)):
                p.write_bytes(os.fsencode(re.sub(self._from.pattern.replace(r"(?=[/\\\"])", r"(?=/)"),
                                                 lambda _m: str(self.dest), os.fsdecode(p.read_bytes()))))
        for p in _beside(self.host, run_files.CHECKPOINT):
            if p.is_relative_to(dest) and p.is_file() and not p.is_symlink():
                self._checkpoint_file(p, p)

    # The team as it stood: Haskap's snapshots of it, the checkpoints and copies of members still at work, and
    #   where each stands.
    def _team(self, b: dict) -> None:
        w = self.back.levels[b["level"]][0]
        folder, starts = self._folder(w), self.moved(b["starts"])
        folder.mkdir(parents=True, exist_ok=True)
        names = {s["name"]: s for s in starts[:-1]}
        for p in sorted(b["folder"].iterdir()):
            if p.name == "run.git" or p.name.removesuffix(".git") in names and p.is_dir():
                self._bring(p, folder / p.name)
        run_files.write_json(folder / routes.STATE, {"starts": starts, "tip": b["tip"], "pending": {}})

    # Writes the records of what is kept: every one with its lines up to the step, and of the steps beside it.
    def _records(self) -> None:
        for name in self.back._records():
            rows = self.back.lines(name)
            if not rows:
                continue
            path = self.dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            was, now, size = [], [0], 0
            with open(path, "wb") as f:
                for r in rows:
                    was.append(r["_at"])
                    r = {**r, **{k: self.dest.name for k in ("run_id", "ticket_id")
                                 if r.get(k) == self.back.dir.name}}
                    r.pop("_at", None)
                    line = (json.dumps(self.moved(r), ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace")
                    f.write(line)
                    size += len(line)
                    now.append(size)
            self.offsets[name] = (was, now)

    # Returns: {record: how long it was} of ``logs``, the old run's, in the new one's records.
    def _then(self, logs: dict) -> dict:
        out = {}
        for name, at in logs.items():
            was, now = self.offsets.get(name, ([], [0]))
            out[name] = now[bisect.bisect_left(was, at)]
        return out

    # Takes over the kept steps' own starts, so the new run can go back to them as well.
    def _step_starts(self) -> None:
        back, folder = self.back, step_starts._dir(self.dest)
        folder.mkdir(parents=True, exist_ok=True)
        lists = []
        ends = [p for p in step_starts._dir(back.dir).glob("*.*.json")]
        for rec in self.starts:
            rec = {**rec, "state": self.kept.put_json(self.moved(back._json(rec["state"]))),
                   "texts": {n: self.kept.put_json(self.moved(back._json(s))) for n, s in rec["texts"].items()},
                   "logs": self._then(rec["logs"])}
            back.kept.link(self.kept, rec["plan"])
            lists.append(rec["files"])
            run_files.write_json(folder / f"{rec['node']}-{rec['visit']}.json", rec)
        for p in ends:
            head, _, rid = p.stem.partition(".")
            node, _, visit = head.rpartition("-")
            got = run_files.read_json(p) or {}
            owner = f"route:{node}:{rid}"
            beside = any(b["how"] == "done" and b["id"] == rid and self.back.levels[b["level"]][0]["node"] == node
                         and str(self.back.levels[b["level"]][0]["visit"]) == visit for b in back.beside)
            if got and (beside or got.get("at", 0) < back.at["at"] and owner not in back.upto):
                back.kept.link(self.kept, got["plan"])
                lists.append(got["files"])
                run_files.write_json(folder / p.name, {**got, "logs": self._then(got["logs"])})
        back.kept.share(self.kept, lists)

    # Writes the checkpoint of the run, and of the route or member the step is in, standing before it.
    def _checkpoints(self, settings: dict, plan) -> None:
        from harness.host import cli, graph

        back = self.back
        run = cli._host(self.dest, settings, plan, None, _Silent()).run
        g = graph.build(run, graph.FileSaver(self.host / run_files.CHECKPOINT))
        main = self._main()
        _stand_before(g, {"configurable": {"thread_id": run.thread_id}}, self._state(main), main["node"])
        for k, (w, _start) in enumerate(back.levels):
            node, folder = plan.node(w["node"]), self._folder(w)
            if not w["member"]:
                base = ""
                if run.workspace is not None:
                    copies = route_copies.Copies(folder, leave_out=(".env",) if run.run_keys else ())
                    base = copies.snapshot(route_copies.RUN, run.workspace)
                run_files.write_json(folder / routes.STATE, {"base": base})
                for b in back.beside:
                    if b["level"] == k and b["how"] == "redo":
                        r = routes.RouteRun(run, node, w["visit"], b["route"], folder, {}, plan.max_steps)
                        self._before(r, b["start"])
            part = next(r for r in hw.parts_of(node) if r.id == (w["member"] or w["id"]))
            r = routes.RouteRun(run, node, w["visit"], part, folder / w["id"] if w["member"] else folder, {},
                                plan.max_steps, start_id=w["id"] if w["member"] else "")
            self._before(r, back.levels[k + 1][1] if k + 1 < len(back.levels) else back.at)
            run = r.run

    # Has route ``r`` stand before the step ``rec`` is the start of. (Its first step needs no checkpoint: a
    #   route that has none starts there.)
    def _before(self, r: routes.RouteRun, rec: dict) -> None:
        state = self._state(rec)
        if state.get("trail"):
            _stand_before(r.graph, r.config, state, rec["node"])


# Writes a checkpoint of graph ``g`` holding ``state``, whose next step is ``node``.
def _stand_before(g, config: dict, state: dict, node: str) -> None:
    from langgraph.graph import START

    trail = state.get("trail") or []
    g.update_state(config, {**state, "route": node}, as_node=trail[-1] if trail else START)


# An audit log that keeps nothing: making a run ready is no part of its records.
class _Silent:
    def record(self, _event) -> None:
        return


# Returns: What going back to step ``node`` of run ``run_dir`` (its ``visit``; 0: the last time; ``take``: with that
#   attempt at it taken instead) would do: {"node",
#   "visit", "visits" (each time it ran), "kept" ([[step, visit]]), "again" ([step], it first), "left_out" (folders
#   that start empty), "spent_usd", "max_usd", "note" and "model" (whether it takes them), "beside" ({"redo",
#   "live": [route name]}), "lead" (the step whose agent starts its turn again, "" for none), "changed_plan"
#   (the plan changed after it)}.
# Errors: GoBackError.
def look(run_dir: Path, node: str, visit: int = 0, take: str = "") -> dict:
    back = Back(run_dir, node, visit, take)
    kept, again = back.steps()
    takes_note, takes_model = back.takes()
    now = run_files.read_json(back.host / run_files.WORKFLOW)
    return {"node": back.node, "visit": back.visit, "visits": back.visits, "kept": [list(x) for x in kept],
            "again": again, "left_out": back.left_out(), "spent_usd": back.spent().get("usd"),
            "max_usd": back.settings.get("max_usd"), "note": takes_note, "model": takes_model,
            "beside": {how: [b["route"].title or b["id"] for b in back.beside if b["how"] == how]
                       for how in ("redo", "live")},
            "lead": next((w["node"] for w, _s in back.levels if w["member"]), ""),
            "changed_plan": isinstance(now, dict) and back.plan.dump() != hw.HostWorkflow.model_validate(now).dump()}


__all__ = ("GoBackError", "look", "prepare")
