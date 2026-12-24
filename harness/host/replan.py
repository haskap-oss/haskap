# harness/host/replan.py
# Purpose: Changes a run's plan part way: from its workflow (haskap-host/1, as data), the step that
#   just ended and what was to come next, a new workflow and the step the run now goes to. A step can
#   be put in, left out, done again, split into routes that run at the same time, or told to do
#   something else. What has run is never changed: a
#   finished step's results stay, and only a step still to run is left out or changed (doing one
#   again runs it once more, with why added to its task).
# Used by: harness.ui.run_changes (a change Haskap proposes while it drives a run, applied by the
#   approval mode or the person), tests/host/test_replan.py.
#
# A change: {"kind": "add", "node" (a host workflow node, as data), "after" (a step still to run;
# "" or one that has run: right now)} | {"kind": "drop", "step"} | {"kind": "redo", "step" (one that has run),
# "note"} | {"kind": "change", "step", "does"?, "model"?} | {"kind": "split", "step" (one still to
# run), "routes": [{"title", "nodes" (its steps, in order)}]}. The goal, the checks at the end and the
# person's decision are no step's, so no change reaches them. After a step of a route whose others
# still run (``path``), only that route's own steps can change.

from __future__ import annotations

import copy
import re

from harness.host import workflow as hw

KINDS = ("add", "drop", "redo", "change", "split")
# The nodes that do the plan's work (a check, a decision and an end are not the plan's steps).
WORK = ("entry", "agent", "extracted")
_WELL = {"completed", "accept", "passed"}
# A plan step's task says what it does after this (harness.haskap_agents.planner.plan_to_workflow).
_DOES = re.compile(r"(This step: )(.*?)(?=\n\n|\Z)", re.DOTALL)


class ReplanError(ValueError):
    """A change that cannot be made, in plain words."""


def _node(wf: dict, nid: str) -> dict | None:
    return next((n for n in wf["nodes"] if n.get("id") == nid), None)


def _work(wf: dict, nid: str, what: str) -> dict:
    n = _node(wf, nid)
    if n is None or n.get("type") not in WORK:
        raise ReplanError(f"{nid or 'nothing'} is not a step of this plan, so it cannot be {what}")
    return n


# Returns: (the edges taken from step ``nid`` when it went well, those taken otherwise).
def _ways(wf: dict, nid: str) -> tuple[list[dict], list[dict]]:
    mine = [e for e in wf["edges"] if e.get("from") == nid]
    well = [e for e in mine if set(e.get("when") or ()) & _WELL] or [
        e for e in mine if not e.get("when")]
    return well, [e for e in mine if not any(e is w for w in well)]


# Returns: The step (or end) workflow ``wf`` goes on to from ``nid`` when it went well.
def onward(wf: dict, nid: str) -> str:
    well, _ = _ways(wf, nid)
    return str(well[0]["to"]) if well else hw.END


# Returns: The separate parts of the flow node ``n`` (as data) holds: its routes, or the members of its
#   team (harness.host.workflow.parts_of).
def _parts(n: dict) -> list[dict]:
    return list(n.get("routes") or n.get("team") or ())


# Returns: The ids of ``wf``'s steps that are in a route of a routes node, or on an agent's team.
def _in_routes(wf: dict) -> set[str]:
    try:
        return set(hw.routes_of(hw.HostWorkflow.model_validate(wf)))
    except ValueError:
        return set()


# Returns: Whether steps ``a`` and ``b`` are in the same routes and teams.
def _together(wf: dict, a: str, b: str) -> bool:
    where = hw.routes_of(hw.HostWorkflow.model_validate(wf))
    return where.get(a) == where.get(b)


# Returns: ``wf``'s steps still to run after ``trail`` (the nodes that have run), in the order they
#   would run from ``nxt``: their ids.
def remaining(wf: dict, nxt: str) -> list[str]:
    out, at = [], nxt
    while at and at != hw.END and at not in out:
        n = _node(wf, at)
        if n is None:
            break
        # (A routes node's own steps, route after route, are still to run as well; so are those of
        # the team an agent leads, after it.)
        inner = [i for r in _parts(n) for i in remaining(wf, r["start"])]
        out += [i for i in ([at, *inner] if n.get("team") else [*inner, at]) if i not in out]
        at = onward(wf, at)
    return [i for i in out if _node(wf, i)["type"] in WORK]


# Returns: The ids of the steps of the route ``path`` names ([its routes node, its id]) in ``wf``.
def route_steps(wf: dict, path) -> list[str]:
    parsed = hw.HostWorkflow.model_validate(wf)
    node = parsed.node(path[0])
    route = next((r for r in hw.parts_of(node) if r.id == path[1]), None) if node else None
    return hw.route_nodes(parsed, route.start) if route is not None else []


# Makes ``changes`` (in order) to workflow ``wf`` after step ``at`` ended, ``trail`` the nodes that
#   have run and ``nxt`` the one the run was going to; ``path`` names the route it is a step of,
#   when the others of that route's node still run (``trail``: this route's own).
# Returns: (the new workflow, as data, checked; the node the run goes to now).
# Errors: ReplanError for a change that cannot be made, naming why.
def replan(wf: dict, *, at: str, nxt: str, trail: list[str], changes: list[dict], path=()
           ) -> tuple[dict, str]:
    out, route = copy.deepcopy(wf), nxt
    own = route_steps(wf, path) if path else None
    if own is not None and at not in own:
        raise ReplanError(f"{at} is no longer in that route")
    # The step last put in after each one: the next put in after the same one follows it, so they
    # run in the order given.
    last: dict[str, str] = {}
    if not changes:
        raise ReplanError("say what changes")
    if sum(c.get("kind") == "redo" for c in changes) > 1:
        raise ReplanError("do one step again at a time")
    for c in changes:
        kind = c.get("kind")
        on = str(c.get("after" if kind == "add" else "step") or at)
        if own is not None and on not in own:
            raise ReplanError(f"{on} is not in this route, and the routes beside it are still at work: "
                              "change this route's own steps, or leave a note")
        if kind == "add":
            route = _add(out, c, at, route, last)
        elif kind == "drop":
            route = _drop(out, str(c.get("step") or ""), trail, route)
        elif kind == "redo":
            route = _redo(out, c, at, trail, own or ())
        elif kind == "change":
            _change(out, c, trail)
        elif kind == "split":
            route = _split(out, c, trail, route)
        else:
            raise ReplanError(f"{kind!r} is not a change; one of: {', '.join(KINDS)}")
    try:
        return hw.parse(out).dump(), route
    except hw.HostWorkflowError as exc:
        raise ReplanError("; ".join(exc.problems)) from None


# Puts ``c``'s node in after its step, or right after ``at`` when that one is not to come any more
#   (behind it, the run would never get there); behind the ones put in there before it (``last``: the
#   newest by step, kept here). Returns: where the run goes now.
def _add(wf: dict, c: dict, at: str, route: str, last: dict[str, str]) -> str:
    node = copy.deepcopy(c.get("node") or {})
    if node.get("type") not in WORK or not node.get("id"):
        raise ReplanError("a step put in needs an entry or an agent")
    taken = {n["id"] for n in wf["nodes"]}
    base, k = str(node["id"])[:44], 2
    while node["id"] in taken:
        node["id"], k = f"{base}-{k}", k + 1
    nid, asked = node["id"], str(c.get("after") or at)
    if _node(wf, asked) is None:
        raise ReplanError(f"{asked} is not a step of this plan, so nothing is put in after it")
    later = asked in remaining(wf, route)
    if not later and _node(wf, asked)["type"] in WORK:
        asked = at
    after = last.get(asked, asked)
    here = _node(wf, after)
    if here["type"] == "check":
        # After Haskap's checks did not pass: it mends the work, and they run once more.
        target, bad = after, _failure(wf, after)
    elif here["type"] in (*WORK, "routes"):
        # (After routes that ran at the same time: once their work is together.)
        target, bad = onward(wf, after), _failure(wf, after)
        for e in _ways(wf, after)[0]:
            e["to"] = nid
    else:
        raise ReplanError(f"nothing is put in after {after}")
    node["inputs"] = list(dict.fromkeys([*(node.get("inputs") or []), asked, after]))
    node["inputs"] = [i for i in node["inputs"] if i == nid or i in taken]
    wf["nodes"].append(node)
    well = ["passed"] if node.get("check") else ["completed"]
    wf["edges"] += [{"from": nid, "to": target, "when": well}, {"from": nid, "to": bad}]
    if here["type"] == "check":
        # (Its way in, taken now by the run's new route; if the checks fail again, once more.)
        first = next(i for i, e in enumerate(wf["edges"]) if e.get("from") == after)
        wf["edges"].insert(first, {"from": after, "to": nid, "when": ["failed"], "max": 1})
    # Haskap's checks and the person's decision look at what it made too.
    for n in wf["nodes"]:
        if n["type"] == "person" or (n["type"] == "check" and not node.get("check")):
            n["of"] = [*(n.get("of") or []), nid]
    wf["max_steps"] = min(int(wf.get("max_steps") or hw.DEFAULT_MAX_STEPS) + 2, hw.HARD_MAX_STEPS)
    last[asked] = nid
    return nid if after == at and not later else route


# Returns: Where the run goes when ``nid`` fails: its own such edge's, else a blocked end's.
def _failure(wf: dict, nid: str) -> str:
    _well, other = _ways(wf, nid)
    if other:
        return str(other[-1]["to"])
    end = next((n["id"] for n in wf["nodes"] if n["type"] == "end"
                and n.get("outcome") == "external_blocker"), None)
    if end is None:
        end = "blocked"
        wf["nodes"].append({"id": end, "type": "end", "outcome": "external_blocker",
                            "detail": "A step of the plan could not finish: it failed or was "
                                      "stopped."})
    return end


# Leaves step ``nid`` out. Returns: where the run goes now.
def _drop(wf: dict, nid: str, trail: list[str], route: str) -> str:
    _work(wf, nid, "left out")
    if nid in trail:
        raise ReplanError(f"{nid} has run already, so it is not left out")
    if _node(wf, nid).get("team"):
        raise ReplanError(f"{nid} leads a team: change what it does instead")
    left = [n for n in wf["nodes"] if n["type"] in WORK and n["id"] != nid]
    if not left:
        raise ReplanError("it is the plan's only step")
    to = onward(wf, nid)
    starts = [r for n in wf["nodes"] for r in _parts(n) if r["start"] == nid]
    if starts and to == hw.JOIN:
        raise ReplanError(f"{nid} is the only step of its route or of its member of a team: change "
                          "what it does instead")
    for r in starts:
        r["start"] = to
    wf["edges"] = [e for e in wf["edges"] if e.get("from") != nid]
    for e in wf["edges"]:
        if e.get("to") == nid:
            e["to"] = to
    if wf.get("start") == nid:
        wf["start"] = to
    wf["nodes"] = [n for n in wf["nodes"] if n["id"] != nid]
    for n in wf["nodes"]:
        for key in ("inputs", "of"):
            if nid in (n.get(key) or []):
                n[key] = [i for i in n[key] if i != nid]
        if isinstance(n.get("check"), dict) and nid in (n["check"].get("of") or []):
            n["check"]["of"] = [i for i in n["check"]["of"] if i != nid]
        if n["type"] in ("check", "person") and not n.get("of"):
            n["of"] = [left[-1]["id"]]
    return to if route == nid else route


# Has step ``c["step"]`` done again, told why (one in a route only while that runs: ``own``, its
#   steps). Returns: it, where the run goes now.
def _redo(wf: dict, c: dict, at: str, trail: list[str], own) -> str:
    nid, note = str(c.get("step") or at), str(c.get("note") or "").strip()
    node = _work(wf, nid, "done again")
    if nid not in trail:
        raise ReplanError(f"{nid} has not run yet: change it instead")
    if nid in _in_routes(wf) and not (nid in own and _together(wf, nid, at)):
        raise ReplanError(f"{nid} ran in a route beside others or on a team, whose work is together "
                          "now: put a step in after them that does what is missing, or have the "
                          "step that led the team done again")
    if not note:
        raise ReplanError("say what the step should do differently this time")
    node["task"] = f"{node.get('task') or ''}\n\nThis step is done again: {note}".strip()
    if at != nid and at not in (node.get("inputs") or []) and _node(wf, at)["type"] != "end":
        node["inputs"] = [*(node.get("inputs") or []), at]
    more = 1 + len(remaining(wf, nid))
    wf["max_steps"] = min(int(wf.get("max_steps") or hw.DEFAULT_MAX_STEPS) + more,
                          hw.HARD_MAX_STEPS)
    return nid


# Changes what step ``c["step"]``, still to run, does or the model it runs on.
def _change(wf: dict, c: dict, trail: list[str]) -> None:
    nid = str(c.get("step") or "")
    node = _work(wf, nid, "changed")
    if nid in trail:
        raise ReplanError(f"{nid} has run already: have it done again instead")
    does, model = str(c.get("does") or "").strip(), str(c.get("model") or "").strip()
    if not does and not model:
        raise ReplanError("say what the step does now, or the model it runs on")
    if does:
        task = str(node.get("task") or "")
        node["task"] = _DOES.sub(lambda m: m.group(1) + does, task, count=1) \
            if _DOES.search(task) else f"{task}\n\nThis step: {does}".strip()
        node["label"] = does
        node.pop("title", None)
        node.pop("minutes", None)
    if model:
        node["model"] = model


# Puts routes that run at the same time in the place of step ``c["step"]``, still to run: each its
#   own steps in order, given what that step was given; what took its result takes all of theirs.
# Returns: where the run goes now.
def _split(wf: dict, c: dict, trail: list[str], route: str) -> str:
    nid = str(c.get("step") or "")
    old = _work(wf, nid, "split")
    if nid in trail:
        raise ReplanError(f"{nid} has run already, so it is not split")
    if old.get("team"):
        raise ReplanError(f"{nid} leads a team, which splits the work already")
    ways = [r for r in c.get("routes") or [] if isinstance(r, dict) and r.get("nodes")]
    if not 2 <= len(ways) <= hw.MAX_ROUTES:
        raise ReplanError(f"split a step into 2 to {hw.MAX_ROUTES} routes, each with a step")
    to, bad = onward(wf, nid), _failure(wf, nid)
    taken = {n["id"] for n in wf["nodes"]}

    # Returns: ``base``, or it with a number, as no node is called yet.
    def fresh(base: str) -> str:
        out, k = base[:44], 2
        while out in taken:
            out, k = f"{base[:40]}-{k}", k + 1
        taken.add(out)
        return out

    fork = {"id": fresh(f"routes-{nid}"), "type": "routes", "routes": []}
    new: list[str] = []
    for k, way in enumerate(ways, 1):
        before = ""
        for x in way["nodes"]:
            node = copy.deepcopy(x)
            if node.get("type") not in WORK:
                raise ReplanError("a route's step needs an entry or an agent")
            node["id"] = fresh(f"{nid}-{k}")
            node["workspace"] = old.get("workspace") or "shared"
            node["inputs"] = [*(old.get("inputs") or []), *([before] if before else [])]
            if before:
                wf["edges"].append({"from": before, "to": node["id"], "when": ["completed"]})
                wf["edges"].append({"from": before, "to": bad})
            else:
                fork["routes"].append({"id": f"r{k}", "title": str(way.get("title") or "")[:80],
                                       "start": node["id"]})
            wf["nodes"].append(node)
            new.append(node["id"])
            before = node["id"]
        wf["edges"] += [{"from": before, "to": hw.JOIN, "when": ["completed"]},
                        {"from": before, "to": bad}]
    # What led to the step, or took its result, has the routes in its place.
    wf["edges"] = [e for e in wf["edges"] if e.get("from") != nid]
    for e in wf["edges"]:
        if e.get("to") == nid:
            e["to"] = fork["id"]
    for r in (r for n in wf["nodes"] for r in _parts(n)):
        if r["start"] == nid:
            r["start"] = fork["id"]
    if wf.get("start") == nid:
        wf["start"] = fork["id"]
    wf["nodes"] = [n for n in wf["nodes"] if n["id"] != nid] + [fork]
    for n in wf["nodes"]:
        for held in (n, n.get("check") if isinstance(n.get("check"), dict) else {}):
            for key in ("inputs", "of"):
                if nid in (held.get(key) or []):
                    held[key] = [i for x in held[key] for i in (new if x == nid else [x])]
    wf["edges"] += [{"from": fork["id"], "to": to, "when": ["completed"]},
                    {"from": fork["id"], "to": bad}]
    wf["max_steps"] = min(int(wf.get("max_steps") or hw.DEFAULT_MAX_STEPS) + len(new) + 1,
                          hw.HARD_MAX_STEPS)
    return fork["id"] if route == nid else route


__all__ = ("KINDS", "WORK", "ReplanError", "onward", "remaining", "replan", "route_steps")
