# harness/ui/run_changes.py
# Purpose: Changes to a run's plan while it runs, each proposed as a card the person applies or
#   not: put an agent in after a step (a reviewer that passes the work on or sends it back at
#   most twice), move a step that has not run yet to another machine, or give it another model;
#   and, while Haskap drives a run live (harness.haskap_agents.driving), change what is left of its
#   plan (a step put in, left out, done again or told to do something else) or stop it there.
#   Proposed by Haskap in the conversation (harness.haskap_agents.planner's propose_change) or by
#   an @mention on a run started from an entry's page (harness.ui.host_runs.propose); applied only
#   to the run's saved workflow (host/workflow.json), only while the run is not running and only
#   to a step that has not run yet, so nothing already decided changes.
# Used by: harness.ui.host_runs (POST /api/entry-runs/<id>/propose and .../proposal, GET of
#   them), harness.haskap_agents.planner (Haskap's tool), tests/ui/test_run_changes.py.
#
# Stored as <run>/host/proposals.json: [{"id", "kind" (agent | machine | model), "step" (the
#   node it changes, or the one an agent goes after), "step_name", "status" (open | approved |
#   not_now | refused), "why", "text", "by" (haskap | person), "at", "decided_at", and by kind:
#   agent: "handle", "name", "agent", "does", "after", "after_name", "node" once applied;
#   machine: "machine", "machine_name"; model: "model"; plan and stop: "look" (the step that had
#   just ended and what was to come: {"at", "next", "trail"}, and for a step of a route that runs
#   beside others "route", its title, "path" and "n": harness.host.live_driving) and, for plan, "changes"
#   (harness.host.replan's, each with "name", the step's as the person reads it)}]. An applied one
#   has "made": which change of the run's plan it was (1, 2 ...), and the workflow it replaced is
#   kept as host/workflow-v<made>.json (versions, workflow_of).

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path

from harness.ui.words import Said, saying, saying_text

PROPOSALS = "proposals.json"
KINDS = ("agent", "machine", "model")
# Haskap's own while it drives a run (propose_plan).
DRIVING = ("plan", "stop")
# The steps a change may touch: a catalog entry's, an extracted agent's or a host agent's turn.
STEP_TYPES = ("entry", "agent", "extracted")
MAX_TEXT = 4000
_ANSWERING = threading.Lock()


# A change that cannot be proposed or applied: its English for Haskap's model (str), and in the
#   person's language for the page (harness.ui.words.said_error_text).
class ChangeRefused(Said, ValueError):
    def __init__(self, why="", /, status: int = 400, **values):
        super().__init__(why, **values)
        self.status = status


# (The name every caller catches.)
Refused = ChangeRefused


# Returns: A proposal's refusal fields for ``why`` (a saying): "why" its English (what Haskap's
#   model reads), "why_say" the saying (proposals_shown says it in the person's language).
def _why(why: dict) -> dict:
    return {"why": saying_text(why, english=True)[:400], "why_say": why}


# Returns: proposals(folder) as the page shows them: each refusal in the person's language.
def proposals_shown(folder: Path) -> list[dict]:
    return [{**p, "why": saying_text(p["why_say"])} if isinstance(p.get("why_say"), dict) else p
            for p in proposals(folder)]


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data) -> None:
    from harness.host import run_files

    run_files.write_json(Path(path), data)


# Returns: The run's proposals, oldest first.
def proposals(folder: Path) -> list[dict]:
    got = _read(Path(folder) / "host" / PROPOSALS)
    return [p for p in got if isinstance(p, dict)] if isinstance(got, list) else []


def _workflow(folder: Path) -> dict:
    got = _read(Path(folder) / "host" / "workflow.json")
    return got if isinstance(got, dict) else {}


def _steps(wf: dict) -> list[dict]:
    return [n for n in wf.get("nodes") or [] if isinstance(n, dict)
            and n.get("type") in STEP_TYPES]


# Returns: How a step is named to the person: its label, else its entry, else its id.
def step_name(n: dict) -> str:
    return str(n.get("label") or n.get("entry") or n.get("agent") or n.get("id") or "")


# Returns: The steps of the run that have run (or are running), by node id: the host's trail,
#   every host_step it recorded and every step its entry started.
def ran(folder: Path) -> set[str]:
    from harness.host import runs

    folder = Path(folder)
    done = set(((runs.describe(folder) or {}).get("status") or {}).get("trail") or [])
    try:
        from harness.record.jsonl import read_steps

        for r in read_steps(folder / "audit.jsonl"):
            if not isinstance(r, dict):
                continue
            if r.get("event") == "host_step":
                done.add(str(r.get("node") or ""))
            elif r.get("event") == "adapter_started":
                done.add(str(r.get("state") or r.get("node") or ""))
            elif r.get("event") == "host_route" and r.get("race"):      # (Two agents try it.)
                done.add(str(r.get("node") or ""))
    except (OSError, ValueError):
        pass
    return done


# The person gave ``steps`` of run ``folder`` a model of their own: a model its plan had set for one of them
#   ("A model per step", harness.host.modifiers) no longer counts, in the run and in one started again from it.
def drop_set_models(folder: Path, steps) -> None:
    from harness.ui import host_runs

    folder = Path(folder)
    for path in (folder / "host" / "run.json",
                 folder.parent / host_runs.UI_DIR / folder.name / "started.json"):
        doc = _read(path)
        if not isinstance(doc, dict) or not isinstance(doc.get("modifiers"), list):
            continue
        left = [x for x in doc["modifiers"] if not (
            isinstance(x, dict) and x.get("kind") == "model" and x.get("step") in steps)]
        if left != doc["modifiers"]:
            _write(path, {**doc, "modifiers": left})


# Returns: The step of the run's workflow ``step`` names (its node id, its label or its entry,
#   any case), or None.
def find_step(wf: dict, step: str) -> dict | None:
    want = str(step or "").strip().lower().strip("\"'“”")
    if not want:
        return None
    nodes = _steps(wf)
    for key in ("id", "label", "entry", "agent"):
        hit = next((n for n in nodes if str(n.get(key) or "").lower() == want), None)
        if hit is not None:
            return hit
    return next((n for n in nodes if want in str(n.get("label") or "").lower()), None)


# Returns: The machine ``machine`` names (its id or its label, any case; "local" or "this pc"
#   for this computer) as {"id", "label"}, or None when no machine is so named.
def find_machine(machine: str) -> dict | None:
    want = str(machine or "").strip().lower()
    if want in ("local", "this pc", "this computer"):
        return {"id": "local", "label": "This PC"}
    from harness.host import cli

    for m in cli.machines():
        if want in (str(m.get("id") or "").lower(), str(m.get("label") or "").lower()):
            return {"id": str(m["id"]), "label": str(m.get("label") or m["id"]),
                    "ready": m.get("ready", True), "why": str(m.get("why") or "")}
    return None


# Returns: Why ``model`` ("route/model") cannot be a step's model: it is not one the person
#   has connected; "" when it can (or the connections cannot be read).
def model_refusal(model: str) -> str:
    if "/" not in str(model or "") or not str(model).split("/", 1)[1]:
        return saying("Name the model as route/model, one of the person's connections.")
    try:
        from harness.haskap_agents import hosting

        offered = hosting.offered_refs()
    except Exception:  # noqa: BLE001 - connections that cannot be read are not checked
        return ""
    if offered and model not in offered:
        return saying("{model} is not a model the person has connected. One of: {models}.",
                      model=model, models=", ".join(offered))
    return ""


# Records a proposal on run ``folder``: put agent ``agent`` ({"id", "handle", "name", "does"})
#   in after ``step`` (else after the step working now, else the last still to run); move
#   ``step`` to ``machine``; or give ``step`` the model ``model``.
# Returns: The proposal.  Errors: Refused (with its status) when it cannot be proposed: no such
#   step or machine or model, or the step has run already (it can be redone in a second round).
def propose(folder: Path, kind: str, *, step: str = "", agent: dict | None = None,
            machine: str = "", model: str = "", text: str = "", why: str = "",
            by: str = "haskap", working: list[str] | None = None) -> dict:
    folder = Path(folder)
    if kind not in KINDS:
        raise ChangeRefused("A change adds an agent, moves a step to a machine, or changes its "
                            "model.")
    wf = _workflow(folder)
    steps = _steps(wf)
    if not steps:
        raise ChangeRefused("This run has no step to change.", 409)
    done = ran(folder)
    rec = {"id": "prop-" + secrets.token_hex(4), "kind": kind, "status": "open",
           "why": str(why or "")[:400], "text": str(text or "")[:MAX_TEXT], "by": by,
           "at": time.time(), "decided_at": None}
    if kind == "agent":
        if not agent:
            raise ChangeRefused("Say which agent to put in.")
        after = find_step(wf, step) if step else None
        if step and after is None:
            raise ChangeRefused("This run has no step “{step}”.", step=step)
        if after is None:
            after = next((n for n in steps if n["id"] in (working or [])), None) or next(
                (n for n in reversed(steps) if n["id"] not in done), steps[-1])
        rec.update(handle=str(agent.get("handle") or ""), name=str(agent.get("name") or ""),
                   agent=str(agent.get("id") or ""), does=str(agent.get("does") or ""),
                   after=after["id"], after_name=step_name(after), step=after["id"],
                   step_name=step_name(after))
    else:
        node = find_step(wf, step)
        if node is None:
            if step:
                raise ChangeRefused("This run has no step “{step}”.", step=step)
            raise ChangeRefused("Say which step.")
        if node["id"] in done:
            raise ChangeRefused("{step} has run already, so it cannot change now. It can be "
                                "done again in a second round.", 409, step=step_name(node))
        rec.update(step=node["id"], step_name=step_name(node))
        if kind == "machine":
            m = find_machine(machine)
            if m is None:
                raise ChangeRefused("There is no machine “{machine}”. The machines are in "
                                    "Settings, Machines.", machine=machine)
            if m.get("ready") is False:
                raise ChangeRefused("{machine} cannot take steps now: {why}.", 409,
                                    machine=m["label"],
                                    why=m.get("why") or saying("not ready"))
            if str(node.get("machine") or "local") == m["id"]:
                raise ChangeRefused("{step} already runs on {machine}.", step=step_name(node),
                                    machine=m["label"])
            rec.update(machine=m["id"], machine_name=m["label"])
        else:
            why_not = model_refusal(model)
            if why_not:
                raise ChangeRefused(why_not)
            if str(node.get("model") or "") == model:
                raise ChangeRefused("{step} already runs on {model}.", step=step_name(node),
                                    model=model)
            rec.update(model=str(model))
    _write(folder / "host" / PROPOSALS, [*proposals(folder), rec])
    return rec


# Records that Haskap, driving run ``folder``, would change what is left of its plan by ``changes``
#   (harness.host.replan's, checked by harness.haskap_agents.driving) after the look ``ask``, or
#   ``stop`` it there, and ``why``.
# Returns: The proposal.
def propose_plan(folder: Path, ask: dict, changes: list[dict], why: str, *, stop: bool = False
                 ) -> dict:
    rec = {"id": "prop-" + secrets.token_hex(4), "kind": "stop" if stop else "plan",
           "status": "open", "why": str(why or "")[:400], "text": "", "by": "haskap",
           "at": time.time(), "decided_at": None,
           "look": {"at": str(ask["at"]), "next": str(ask.get("next") or ""),
                    "trail": list(ask.get("trail") or []),
                    **{k: ask[k] for k in ("route", "path", "n") if ask.get("route")}},
           **({} if stop else {"changes": list(changes)})}
    with _ANSWERING:
        _write(Path(folder) / "host" / PROPOSALS, [*proposals(folder), rec])
    return rec


# The person's answer (``by``; Haskap's own in Full auto, for a change to the plan it drives) to
#   proposal ``pid`` of run ``folder`` (``decision``: approve | not_now):
#   Not now closes it; approve changes the run's saved workflow, only while the run is not
#   running (the host then reads it when it goes on) and only for a step that has not run, else
#   the proposal is closed as refused with why.
# Returns: The proposal as it is now.  Errors: Refused when there is no such open proposal, the
#   decision is not one, or the run is running (409: pause it first; nothing changes).
def answer(folder: Path, pid: str, decision: str, by: str = "person") -> dict:
    # (One at a time: routes side by side may each have a change of their own.)
    with _ANSWERING:
        return _answer(Path(folder), pid, decision, by)


# Returns: Whether proposal ``rec`` changes the plan of one route, which goes on while the routes
#   beside it run.
def of_a_route(rec: dict) -> bool:
    return rec.get("kind") == "plan" and bool((rec.get("look") or {}).get("route"))


# answer's work.
def _answer(folder: Path, pid: str, decision: str, by: str) -> dict:
    from harness.host import live_driving, runs

    props = proposals(folder)
    rec = next((p for p in props if p.get("id") == str(pid or "")), None)
    if rec is None or rec.get("status") != "open":
        raise ChangeRefused("There is no such proposal waiting.")
    if decision not in ("approve", "not_now"):
        raise ChangeRefused("Apply it, or not now.")
    kind = rec.get("kind") or "agent"
    rec["decided_by"] = by
    if decision == "not_now":
        rec.update(status="not_now", decided_at=time.time())
    else:
        if (runs.describe(folder) or {}).get("state") == "running" and not of_a_route(rec):
            raise ChangeRefused("It changes the run while it is paused or waiting for you: "
                                "pause it first, then apply.", 409)
        step = rec.get("after") if kind == "agent" else rec.get("step")
        if step in ran(folder) and kind != "agent":
            rec.update(status="refused", decided_at=time.time(),
                       **_why(saying("{step} has run already, so it was not changed",
                                     step=rec.get("step_name") or "")))
        elif kind == "agent" and step in set(((runs.describe(folder) or {}).get("status")
                                              or {}).get("trail") or []):
            rec.update(status="refused", decided_at=time.time(),
                       **_why(saying("{step} has run already, so nothing is put in after it",
                                     step=rec.get("after_name") or "")))
        else:
            try:
                wf = _apply(folder, rec) if kind != "stop" else None
            except (ValueError, KeyError) as exc:
                rec.update(status="refused", decided_at=time.time(),
                           **(_why(exc.say) if isinstance(getattr(exc, "say", None), dict)
                              else {"why": str(exc)[:400]}))
            else:
                if wf is not None:
                    rec["made"] = _keep(folder)
                    _write(folder / "host" / "workflow.json", wf)
                if by == "person":
                    drop_set_models(folder, {rec.get("step")} if kind == "model" else {
                        c.get("step") for c in rec.get("changes") or () if c.get("model")})
                rec.update(status="approved", decided_at=time.time())
    _write(folder / "host" / PROPOSALS, props)
    if of_a_route(rec):
        live_driving.answer(folder, rec["look"]["n"],
                            "change" if rec["status"] == "approved" else "on")
    return rec


# Keeps run ``folder``'s workflow as it is now, before its plan changes (host/workflow-v<n>.json).
# Returns: Which change of the plan this is, from 1.
def _keep(folder: Path) -> int:
    host = Path(folder) / "host"
    n = 1 + sum(1 for _ in host.glob("workflow-v*.json"))
    _write(host / f"workflow-v{n}.json", _workflow(folder))
    return n


# Returns: The versions of run ``folder``'s plan, oldest first: [{"n" (0: as it was started), "version"
#   ("2" for version ``first`` of the conversation's plan, then "2.1", "2.2" ... for each change made
#   to it while it ran), "change" (the applied proposal, None for the first)}].
def versions(folder: Path, first: int = 1) -> list[dict]:
    made = sorted((p for p in proposals_shown(folder) if p.get("made")), key=lambda p: p["made"])
    return [{"n": 0, "version": str(first), "change": None},
            *({"n": p["made"], "version": f"{first}.{p['made']}", "change": p} for p in made)]


# Returns: Run ``folder``'s workflow as it was in version ``n`` of its plan (versions), or None when
#   there is none kept.
def workflow_of(folder: Path, n: int) -> dict | None:
    if n < 0 or n >= len(versions(folder)):
        return None
    if n == len(versions(folder)) - 1:
        return _workflow(folder)
    got = _read(Path(folder) / "host" / f"workflow-v{n + 1}.json")
    return got if isinstance(got, dict) else None


# Closes what Haskap asked about run ``folder``'s plan and nobody answered, as the plan kept: the run
#   goes on another way (Resume).
def close_open(folder: Path) -> None:
    props = proposals(folder)
    left = [p for p in props if p.get("kind") in DRIVING and p.get("status") == "open"]
    for p in left:
        p.update(status="not_now", decided_at=time.time(), decided_by="person")
    if left:
        _write(Path(folder) / "host" / PROPOSALS, props)


# Returns: The run's workflow with proposal ``rec`` applied (checked as a host workflow).
# Errors: ValueError (harness.host.workflow.HostWorkflowError among them, and a guest agent whose
#   skill cannot be used here) when it cannot be.
def _apply(folder: Path, rec: dict) -> dict:
    from harness.host import workflow as hw

    wf = _workflow(folder)
    kind = rec.get("kind") or "agent"
    if kind == "plan":
        from harness.host import live_driving, replan

        seen = rec["look"]
        out, route = replan.replan(wf, at=seen["at"], nxt=seen["next"], trail=seen["trail"],
                                   changes=rec["changes"], path=seen.get("path") or ())
        live_driving.reroute(folder, seen["at"], route, route=of_a_route(rec))
        return out
    if kind == "agent":
        from harness.entries import injection
        from harness.haskap_agents import groupchat
        from harness.haskap_agents.conversation import AgentError

        g = groupchat.GUESTS.get(rec.get("agent") or "")
        try:
            said = groupchat.instructions(g) if g is not None else ""
        except AgentError as exc:
            # The guest's skill cannot be used here (its pinned source not fetched, say): the
            # proposal is refused with that reason, not left to end the request unanswered.
            raise ValueError(str(exc)) from None
        task = ((said + "\n\n") if g is not None else "") + (
            hw._review_brief({"of": rec["after"]})
            + (f"\n\nThe person asked: {rec['text']}" if rec.get("text") else ""))
        node = {"id": f"{rec.get('agent') or 'agent'}-{rec['id'][5:]}"[:40], "type": "agent",
                "label": rec.get("name") or "Agent", "agent": hw.DEFAULT_HOST_AGENT,
                "task": task, "verdict_file": hw.VERDICT_FILE, "workspace": "shared"}
        out = injection.insert(wf, node, after=rec["after"], send_back=2)
        rec["node"] = node["id"]
    else:
        node = next((n for n in _steps(wf) if n.get("id") == rec.get("step")), None)
        if node is None:
            raise ValueError(f"{rec.get('step_name')} is no longer a step of this run")
        if kind == "machine":
            node["machine"] = rec["machine"]
        else:
            node["model"] = rec["model"]
        out = wf
    try:
        hw.parse(out)
    except hw.HostWorkflowError as exc:
        raise ValueError("; ".join(exc.problems)) from None
    return out


# Returns: A proposal in one sentence, as its card's title says it.
def title(rec: dict) -> str:
    kind = rec.get("kind") or "agent"
    if kind == "stop":
        return "Stop the run here"
    if kind == "plan":
        return "Change the plan: " + "; ".join(
            {"add": "add", "drop": "leave out", "redo": "do again",
             "change": "change", "split": "split"}[c["kind"]] + f" “{c.get('name')}”" for c in rec.get("changes") or [])
    if kind == "agent":
        return f"Add {rec.get('name')} after {rec.get('after_name')}"
    if kind == "machine":
        return f"Run “{rec.get('step_name')}” on {rec.get('machine_name')}"
    return f"Run “{rec.get('step_name')}” on {str(rec.get('model') or '').split('/', 1)[-1]}"


__all__ = ("DRIVING", "KINDS", "PROPOSALS", "ChangeRefused", "Refused", "answer", "close_open",
           "find_machine", "find_step",
           "proposals", "proposals_shown",
           "propose", "propose_plan", "ran", "step_name", "title", "versions", "workflow_of")
