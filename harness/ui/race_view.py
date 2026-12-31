# harness/ui/race_view.py
# Purpose: What is shown of a step two agents try at the same time (harness.host.race): on its plan's card
#   and graph who the two are, and in a run where each attempt stands, what Haskap's checks said of it,
#   what it changed, whose work went on and why. To the rest of the page the step stays one step.
# Used by: harness.ui.plan_runs, harness.ui.plan_graph, harness.ui.host_runs, tests/ui/test_race_ui.py.

from __future__ import annotations

import json
import time
from pathlib import Path

from harness.host import workflow as hw
from harness.ui.words import saying_text, tr

# The most files of an attempt that are named.
MAX_FILES = 40
# How long the names of two agents that have not started are kept: a run's page asks for them often.
NAMES_S = 60.0
_NAMES: dict[str, tuple[float, list[dict]]] = {}


# Returns: What the two agents that would try node ``n`` (of a workflow, as data) on ``model`` are called:
#   [{"name" (the agent with its model), "agent", "model" (its name)}], as far as is known before it starts.
#   With no model known, by their agents alone.
def planned(n: dict, model: str = "") -> list[dict]:
    from harness.host import race
    from harness.ui import step_details

    key = json.dumps([n, model], sort_keys=True, default=str)
    hit = _NAMES.get(key)
    if hit is not None and time.monotonic() - hit[0] < NAMES_S:
        return hit[1]
    try:
        kinds = {"entry": hw.EntryNode, "agent": hw.AgentNode, "extracted": hw.ExtractedNode}
        node = kinds[str(n.get("type"))].model_validate(n)
        pair = hw.attempt_nodes(node)
        names, refs = race.planned(node, model)
    except Exception:  # noqa: BLE001 - names that cannot be told are said as the two agents
        return [{"name": tr("Agent {n}", n=k), "agent": tr("Agent {n}", n=k), "model": ""} for k in (1, 2)]
    out = [{"name": name, "agent": race.agent_name(x), "model": step_details.model_name(ref) if ref else ""}
           for name, x, ref in zip(names, pair, refs, strict=True)]
    if len(_NAMES) > 200:
        _NAMES.clear()
    _NAMES[key] = (time.monotonic(), out)
    return out


# Returns: Records ``rows`` of a run of workflow ``wf`` with those of an attempt said as its step's: the step
#   works while either does, and it ends when it is decided, not when one of them ends.
def folded(rows: list[dict], wf) -> list[dict]:
    tries = hw.attempts(wf if isinstance(wf, dict) else {})
    if not tries:
        return rows
    out = []
    for r in rows:
        nid = str(r.get("state") or r.get("node") or "")
        if nid in tries:
            if r.get("event") in ("adapter_finished", "host_step"):
                continue
            key = "state" if r.get("state") else "node"
            r = {**r, key: hw.step_of(tries, nid)}
        out.append(r)
    return out


# Returns: {step id: what came of its race} of run ``folder`` of workflow ``wf`` from its records ``rows``
#   (``on``: whether it is at work; ``model`` its model): {"visit", "state" (working | deciding | asking | decided), "winner" ("try1",
#   "try2" or ""), "by", "words" (why, in the person's language), "said" (one line: what goes on now, or whose
#   work went on), "attempts": [{"id", "node", "name", "agent", "model", "state", "line", "detail", "files",
#   "more_files", "checks" ([{"name", "status", "words"}]), "won", "take" (whether it can be taken instead),
#   "patch" (whether there is a change to show), "team"? ({node: the step it does} of the team it leads)}]}; a step that has not started is not in it.
def of_run(folder: Path, wf: dict, rows: list[dict], on: bool, model: str = "") -> dict[str, dict]:
    from harness.entries import ask_person
    from harness.host import race, refusals, routes
    from harness.host.run_files import read_json
    from harness.ui import step_details

    out: dict[str, dict] = {}
    waiting = ask_person.pending(folder) if on else []
    asked = {str(q.get("step")) for q in waiting if not q.get("entry_id")}
    # (The attempts whose own agent, or whose limit, asks the person something.)
    needs = {str(q.get("step")) for q in waiting}
    tries = hw.attempts(wf)
    given = refusals.models_now(rows)
    stands = read_json(Path(folder) / "host" / "status.json")
    if isinstance(stands, dict) and stands.get("status") == "waiting":
        needs.add(str(stands.get("node") or ""))
    for n in wf.get("nodes") or []:
        if not isinstance(n, dict) or n.get("race") is None:
            continue
        nid = str(n.get("id"))
        told = [r for r in rows if r.get("event") == "host_route" and r.get("race") and r.get("node") == nid]
        ended = [r for r in rows if r.get("event") == "host_race" and r.get("node") == nid]
        visit = max((int(r.get("visit") or 0) for r in [*told, *ended]), default=0)
        if not visit:
            continue
        told = [r for r in told if int(r.get("visit") or 0) == visit]
        end = next((r for r in reversed(ended) if int(r.get("visit") or 0) == visit), None)
        there = Path(folder) / "host" / race.FOLDER / f"{nid}-{visit}"
        held = read_json(there / routes.STATE)
        kept = (held.get("attempts") if isinstance(held, dict) else None) or {}
        if end is not None:
            kept = {**kept, **{str(a.get("id")): a for a in end.get("attempts") or () if isinstance(a, dict)}}
        winner = str((end or {}).get("winner") or "")
        pair = planned(n, model) if len(kept) < len(hw.TRIES) else [{"name": "", "agent": ""}] * 2
        attempts, team = [], _team(wf, nid)
        for k, t in enumerate(hw.TRIES):
            a = kept.get(t) or {}
            mine = [r for r in told if r.get("route") == t]
            how = str(a.get("status") or "")
            state = {"completed": "completed", "skipped": "skipped"}.get(how, "failed") if how else (
                "waiting" if mine and (hw.attempt_id(nid, t) in needs or on and mine[-1].get("status") == "waiting")
                else "working" if on and mine else "stopped" if mine else "planned")
            name = str(a.get("name") or (mine[-1].get("title") if mine else "") or pair[k]["name"])
            agent = str(a.get("agent") or pair[k]["agent"])
            ref = str(a.get("model") or given.get(hw.attempt_id(nid, t)) or "")
            files = [str(f) for f in a.get("files") or ()]
            attempts.append({
                "id": t, "node": hw.attempt_id(nid, t), "name": _called(name, agent), "agent": agent,
                "model": step_details.model_name(ref) if ref else name[len(agent) + 2:-1] if name.startswith(agent + " (") else "",
                "state": state, "won": bool(end) and t == winner, "detail": str(a.get("detail") or "")
                if state == "failed" else "", "files": files[:MAX_FILES],
                "more_files": max(0, len(files) - MAX_FILES), "checks": [_check(c) for c in a.get("checks") or ()],
                "line": tr("Waiting for you") if hw.attempt_id(nid, t) in needs and state == "waiting"
                else _line(a, state, end, winner == t),
                "take": bool(winner) and t != winner and how == "completed",
                "patch": bool(files) and (there / f"{t}.patch").is_file(),
                **({"team": {x: k for x, (k, which) in tries.items() if which == t and k != nid and k in team}}
                   if team else {})})
        done = all(kept.get(t) for t in hw.TRIES)
        state = "decided" if end is not None else "asking" if nid in asked and done else "deciding" if done \
            else "working"
        out[nid] = {"visit": visit, "state": state, "winner": winner, "by": str((end or {}).get("by") or ""),
                    "words": " ".join(filter(None, (saying_text(x) for x in (end or {}).get("say") or ()))),
                    "said": _said(state, attempts), "attempts": attempts}
    return out


# Returns: What attempt ``name`` of ``agent`` is called: its number alone where the two are told apart by one
#   ("Claude Code 1"), as on its card. (Runs recorded before kept the model in it: "Claude Code (Haiku) 1".)
def _called(name: str, agent: str) -> str:
    head, tail = name[:len(agent) + 2], name[-3:]
    return f"{agent} {tail[-1]}" if agent and head == f"{agent} (" and tail in (") 1", ") 2") else name


# Returns: The ids of the steps the agent of step ``nid`` of workflow ``wf`` leads, as a team; none for most.
def _team(wf: dict, nid: str) -> set[str]:
    one = {**wf, "nodes": [{**n, "race": {}} if n.get("id") == nid else {k: x for k, x in n.items() if k != "race"}
                           for n in wf.get("nodes") or [] if isinstance(n, dict)]}
    return {k for k, _t in hw.attempts(one).values()} - {nid}


# Returns: What is said of a race on one line, by its ``state`` and ``attempts`` (of_run).
def _said(state: str, attempts: list[dict]) -> str:
    if state == "decided":
        won = next((a for a in attempts if a["won"]), None)
        return tr("{name}'s work went on", name=won["name"]) if won else tr("Neither attempt finished")
    return {"asking": tr("You pick whose work goes on"), "deciding": tr("Haskap compares the two")}.get(
        state, tr("Two agents are trying it"))


# Returns: What is said on the card of attempt ``a`` (as it was kept, {} before it ended), in a few words.
def _line(a: dict, state: str, end, won: bool) -> str:
    if state not in ("completed", "skipped"):
        return ""
    if end is not None and end.get("winner"):
        return tr("Its work went on") if won else tr("Kept, not used")
    return tr("Passed the checks") if a.get("passed") else tr("Did not pass the checks")


# Returns: Check ``c`` of an attempt (harness.host.race.judge) as the page says it: {"name", "status",
#   "words" (how it ended, with why when it did not pass)}.
def _check(c: dict) -> dict:
    name = {"outputs": tr("What it made"), "change": tr("Its change"), "protected": tr("Files it may not change"),
            "secrets": tr("Passwords and keys"), "tests": tr("The project's tests"),
            "named_tests": tr("The tests the plan names")}.get(str(c.get("check")), str(c.get("check")))
    status = str(c.get("status") or "")
    words = {"passed": tr("passed"), "failed": tr("did not pass")}.get(status, tr("could not be told"))
    detail = " ".join(str(c.get("detail") or "").split())[:300]
    return {"name": name, "status": status,
            "words": f"{words}: {detail}" if detail and status != "passed" else words}


# Returns: Where a step whose race stands as ``race`` (of_run) is until one attempt is picked: "working",
#   "waiting" (the person is to pick, or all that is left waits), "paused", or "" once it is decided.
def step_state(race: dict) -> str:
    if race["state"] == "decided":
        return ""
    stand = {a["state"] for a in race["attempts"]}
    return "waiting" if race["state"] == "asking" else "working" if "working" in stand \
        or race["state"] == "deciding" else "waiting" if "waiting" in stand else "paused"


# Returns: {attempt's node: its state} of ``races`` (of_run), for a run's graph.
def states(races: dict[str, dict]) -> dict[str, str]:
    return {a["node"]: a["state"] for r in races.values() for a in r["attempts"]}


# Returns: What attempt ``which`` ("try1") at step ``nid`` of run ``folder`` changed, as the page's Changes
#   shows a change (harness.host.deliverables.change_of); None when it kept none. ``visit``: 0 for the last.
def change(folder: Path, nid: str, which: str, visit: int = 0) -> dict | None:
    from harness.host import deliverables, race

    if which not in hw.TRIES or not nid or "/" in nid or nid.startswith("."):
        return None
    root = Path(folder) / "host" / race.FOLDER
    visits = sorted(int(v) for p in root.glob(f"{nid}-*") if (v := p.name.rpartition("-")[2]).isdigit()
                    and p.name == f"{nid}-{v}") if root.is_dir() else []
    if not visits or visit and visit not in visits:
        return None
    return deliverables.patch_change(folder, root / f"{nid}-{visit or visits[-1]}" / f"{which}.patch")


__all__ = ("change", "folded", "of_run", "planned", "states", "step_state")
