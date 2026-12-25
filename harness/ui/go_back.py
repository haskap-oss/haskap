# harness/ui/go_back.py
# Purpose: "Go back to here" on a finished step of a run: what going back to it would keep and do again,
#   said in the person's words before anything starts, and starting it as the conversation's next run
#   (harness.host.go_back does the work, in the new run's own process). The old run is left as it is, and
#   each says where the other is.
# Used by: harness.ui.host_runs (its view, its graph and its paths below), harness.ui.run_finish (a pull
#   request a gone-back round pushed to), page/go_back.js, tests/ui/test_go_back_server.py.
#
# GET  /api/entry-runs/<id>/back?step=&visit=&take=   what it would do: {"step": {"id", "name"}, "visit",
#        "visits": [{"n", "at"}], "kept": [name], "again": [name], "good" ([sentence]: its spending, its
#        pull request, its plan, its machine, what starts empty), "wider": [{"step", "name", "words"}] (the
#        routes or the team it is in, to go back to as a whole), "note" and "model" (whether it takes
#        them), "take"? (with take, one of the two attempts at a step two agents tried: {"name", "other"}, whose work
#        would go on instead of whose), "model_now", "models": [{"ref", "name", "on"}]}, or (409, {"error"}) with why it cannot
# POST /api/entry-runs/<id>/back {step, visit, note, model, take, request_id}   starts it: (202, {"run_id"})
#
# Kept in the window's folder of the old run: attempts.json, [{"run_id", "step", "name", "visit", "note",
#   "model", "at", "request_id"}], oldest first; in the new one's started.json: "went_back", the same of
#   where it came from.

from __future__ import annotations

import contextlib
import time
from pathlib import Path

from harness.ui.words import said_error_text, tr

ATTEMPTS = "attempts.json"
# The most characters of a step's instructions that name it.
MAX_NAME = 70
# The states of a run that can be gone back in.
STILL = ("ended", "stopped", "interrupted", "paused", "waiting")


# Returns: What step ``n`` (a node of plan ``wf``, as data) is called: its title, else the first words of what
#   it does, else who does it.
def name_of(n: dict, wf: dict) -> str:
    from harness.ui import host_runs, run_finish

    kind = n.get("type")
    if kind == "person":
        return tr("Your decision")
    if kind == "check":
        return tr("Haskap's checks")
    if kind == "routes":
        return tr("the routes {names}", names=run_finish._and(
            [str(r.get("title") or r.get("id")) for r in n.get("routes") or ()]))
    if n.get("title"):
        return str(n["title"])
    label = " ".join(str(n.get("label") or "").split())
    first = label.split(". ")[0].rstrip(".")
    if len(first) > MAX_NAME:
        first = first[:MAX_NAME].rsplit(" ", 1)[0] + "…"
    return first or host_runs._does(n) or str(n.get("id") or "")


def _names(wf: dict) -> dict[str, str]:
    return {str(n.get("id")): name_of(n, wf) for n in wf.get("nodes") or () if isinstance(n, dict)}


# Returns: The steps of a run that finished, with each time they did: {step: [visit]}, from its records
#   ``rows``; {} while the run, now in ``state``, is at work. An attempt at a step two agents try (of its
#   workflow ``wf``) is no step of its own.
def offered(rows: list[dict], state: str, wf: dict | None = None) -> dict[str, list[int]]:
    from harness.host import workflow as hw

    out: dict[str, list[int]] = {}
    tries = hw.attempts(wf or {})
    if state not in STILL:
        return out
    for r in rows:
        if r.get("event") == "host_step" and r.get("node_type") != "end" and r.get("node") not in tries:
            seen = out.setdefault(str(r.get("node")), [])
            if int(r.get("visit") or 0) not in seen:
                seen.append(int(r.get("visit") or 0))
    return out


# Returns: What the run's page says of going back: {"steps" (offered), "from" (where this run went back
#   from: {"run_id", "name", "note", "model", "at"}, or None), "attempts" ([{"run_id", "name", "at"}],
#   the runs that went back in this one), "why" (why the attempt could not be made, "" for none)}.
def view_part(state, rid: str, folder: Path, now: str) -> dict:
    from harness.host import cli, graph
    from harness.record.jsonl import read_jsonl
    from harness.ui import host_runs

    try:
        rows = [r for r in read_jsonl(Path(folder) / "audit.jsonl") if isinstance(r, dict)]
    except (OSError, ValueError):
        rows = []
    ui = host_runs._ui_dir(state, rid)
    started = host_runs._read(ui / "started.json") or {}
    wf = host_runs._read(Path(folder) / "host" / "workflow.json") or {}
    back = started.get("went_back")
    settings = graph.read_json(Path(folder) / graph.HOST_DIR / cli.RUN_FILE)
    mine = settings.get("went_back") if isinstance(settings, dict) else None
    if not isinstance(back, dict) and isinstance(mine, dict):
        # (Gone back in with `harness host back`.)
        back = {**mine, "name": _names(wf).get(str(mine.get("step")), str(mine.get("step")))}
    return {"steps": offered(rows, now, wf),
            "from": {**{k: back.get(k) for k in ("run_id", "step", "name", "visit", "note", "model", "at")},
                     **({"take": back["take"]} if back.get("take") else {}),
                     # (When it took over: what its records say before that was the old run's.)
                     "at": (mine or {}).get("at") or back.get("at"),
                     "left_out": list((mine or {}).get("left_out") or [])} if isinstance(back, dict) else None,
            "attempts": [{**{k: a.get(k) for k in ("run_id", "name", "note", "at")},
                          **({"take": a["take"]} if a.get("take") else {})} for a in _attempts(ui)]}


def _attempts(ui: Path) -> list[dict]:
    from harness.ui import host_runs

    got = host_runs._read(ui / ATTEMPTS)
    return [a for a in got if isinstance(a, dict) and a.get("run_id")] if isinstance(got, list) else []


# Returns: "Write the API", or "Write the API, time 2" for one that ran more than once or is among ``too``,
#   for each of ``steps`` [(step, visit)].
def _said(steps, names: dict[str, str], too=()) -> list[str]:
    often = {n for n, v in steps if v > 1} | set(too)
    return list(dict.fromkeys(
        tr("{step}, time {n}", step=names.get(n, n), n=v) if n in often else names.get(n, n)
        for n, v in steps))


# Returns: (status, GET /api/entry-runs/<id>/back) (see the header).
def look(state, rid: str, step: str, visit: int = 0, take: str = "") -> tuple[int, dict]:
    from harness.haskap_agents import hosting
    from harness.host import go_back
    from harness.ui import host_runs, step_details

    folder = host_runs.run_dir(state, rid)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    if _running(state, rid, folder):
        return 409, {"error": tr("This run is still working. Pause or stop it, then go back to a step.")}
    try:
        back = go_back.Back(folder, step, visit, take)
        left = back.left_out()
    except go_back.GoBackError as exc:
        return 409, {"error": said_error_text(exc), "kind": exc.kind}
    wf, step = back.plan.dump(), back.node
    names, (kept, again) = _names(wf), back.steps()
    ends = {(str(r.get("node")), int(r.get("visit") or 0)): str(r.get("ts") or "") for r in back.rows
            if r.get("event") == "host_step"}
    note, model = back.takes()
    node = next(n for n in wf["nodes"] if n["id"] == step)
    calls = model and host_runs._step_calls(node)
    now = str(_model_of(back, node))
    refs = hosting.offered_refs() if calls else []
    return 200, {
        "step": {"id": step, "name": names[step]}, "visit": back.visit,
        "visits": [{"n": v, "at": ends.get((step, v), "")} for v in back.visits],
        "kept": _said(kept, names, again), "again": _said([(n, 1) for n in again], names),
        "good": _good(state, rid, folder, back, left, names),
        "wider": [{"step": w["node"], "visit": int(w["visit"]), "name": names[w["node"]],
                   "words": tr("Go back to “{name}”, with its whole team", name=names[w["node"]]) if w["member"]
                   else tr("Go back to before {routes}, and do all of them again", routes=names[w["node"]])}
                  for w, _s in reversed(back.levels) if (w["node"], int(w["visit"])) in ends],
        **({"take": {"name": back.taken[0], "other": back.taken[1]}} if take else {}),
        "note": note, "model": bool(calls), "model_now": step_details.model_name(now) if calls and now else "",
        "models": [{"ref": r, "name": step_details.model_name(r),
                    "on": step_details.connection_name(r.split("/", 1)[0])} for r in refs]}


def _running(state, rid: str, folder: Path) -> bool:
    from harness.ui import host_runs

    return host_runs._busy(rid) or (host_runs._describe(folder) or {}).get("state") in ("running", "starting")


# Returns: The model step ``node`` of ``back``'s plan works on.
def _model_of(back, node: dict) -> str:
    mods = [m for m in back.settings.get("modifiers") or () if isinstance(m, dict)]
    own = next((m for m in mods if m.get("kind") == "model" and m.get("step") == node["id"]), None)
    return ((own or {}).get("settings") or {}).get("model") or node.get("model") or back.settings.get(
        "model") or ""


# Returns: What is good to know before it starts, each a sentence.
def _good(state, rid: str, folder: Path, back, left: list[str], names: dict[str, str]) -> list[str]:
    from harness.host import cli
    from harness.host import workflow as hw
    from harness.ui import host_runs, step_details

    out = []
    started = host_runs._read(host_runs._ui_dir(state, rid) / "started.json") or {}
    # Its spending: said when it can spend any.
    limit, spent = back.settings.get("max_usd"), float(back.spent().get("usd") or 0)
    if limit and (started.get("spends") is not False or spent):
        most = f"${float(limit):.2f}"
        out.append(tr("It keeps this run’s spending limit of {limit}. {spent} of it was spent before this step, "
                      "and counts. What was spent after it does not.", limit=most, spent=f"${spent:.2f}")
                   if round(spent, 2) else
                   tr("It keeps this run’s spending limit of {limit}. What this run spent from this step on does "
                      "not count.", limit=most))
        if spent >= float(limit):
            out.append(tr("That limit is used up already, so it pauses at once and asks you for a higher one."))
    # What goes on beside it.
    for b in back.beside:
        if b["how"] == "redo":
            out.append(tr("“{route}” ran beside it and failed. It goes on from the step that failed, so the two "
                          "can be brought together.", route=b["route"].title or b["id"]))
        elif b["how"] == "live":
            out.append(tr("“{route}” ran beside it and was not done. It goes on from where it was.",
                          route=b["route"].title or b["id"]))
        elif b["how"] == "fresh":
            out.append(tr("“{route}” runs beside it and had not started. It starts now.",
                          route=b["route"].title or b["id"]))
    lead = next((w["node"] for w, _s in back.levels if w["member"]), "")
    if lead:
        out.append(tr("“{leader}” leads the team this step is in. It starts its turn again, told where its team "
                      "stands, and that costs its requests again.", leader=names.get(lead, lead)))
    if left:
        out.append(tr("These folders start empty, because what was in them then was too large to keep and has "
                      "changed since: {folders}. A step that needs them makes them again.",
                      folders=", ".join(left[:5])))
    out += _plan_said(folder, back, started)
    out += _published(state, rid, folder, back)
    where = str(back.settings.get("machine") or "")
    away = {str(x.get("settings", {}).get("machine") or "") for x in back.settings.get("modifiers") or ()
            if x.get("kind") == "machine"} | {where} | {str(n.machine or "") for n in back.plan.nodes
                                                       if isinstance(n, hw.EntryNode | hw.AgentNode)}
    for mid in sorted(away - {"", "local"}):
        why, name = cli.machine_refusal(mid), step_details.machine_name(mid)
        out.append(tr("{machine} cannot take its steps now. The new attempt waits, and you can choose where it "
                      "runs instead.", machine=name) if why
                   else tr("Its steps run on {machine} again.", machine=name))
    if (host_runs._describe(folder) or {}).get("state") == "waiting":
        out.append(tr("This run still waits for your decision, and you can still give it."))
    return out


# Returns: Which plan it follows, when that is not the one the person sees now.
def _plan_said(folder: Path, back, started: dict) -> list[str]:
    from harness.host import graph
    from harness.host import workflow as hw

    now, out = graph.read_json(back.host / graph.WORKFLOW), []
    if isinstance(now, dict):
        with contextlib.suppress(Exception):        # (A plan that cannot be read says nothing.)
            if hw.HostWorkflow.model_validate(now).dump() != back.plan.dump():
                out.append(tr("The plan was changed after this step. The new attempt follows the plan as it was "
                              "then."))
    plan = started.get("plan") if isinstance(started.get("plan"), dict) else {}
    with contextlib.suppress(Exception):
        from harness.haskap_agents import plan_versions, planner

        doc = planner._load(planner.Planner, str(plan["conversation"]), None).doc
        newest, mine = plan_versions.version_of(doc), int(plan.get("task_version") or 0)
        if mine and newest > mine:
            out.append(tr("This run follows version {n} of the plan, and so does the new attempt. Your newest plan "
                          "is version {newest}: start that one to use it.", n=mine, newest=newest))
    return out


# Returns: What becomes of what the run already gave the person's project or GitHub.
def _published(state, rid: str, folder: Path, back) -> list[str]:
    from harness.host import publish
    from harness.ui import run_finish

    fu = publish.follow_up_of(back.settings)
    pr, watch = run_finish._pr_rec(folder), publish.watched(folder)
    pushed = any(r.get("event") == "pushed" for r in publish.journal(folder))
    phase = str(watch.get("phase") or "")
    if any(r.get("event") == "merged" for r in publish.journal(folder)):
        phase = "merged"
    n = {"n": int((pr or fu or {}).get("number") or 0)}
    if fu:
        if not pushed:
            return [tr("When you approve it, its change goes to pull request #{n}, as this run’s would have.", **n)]
        if phase in ("merged", "closed"):
            return [tr("Pull request #{n} is merged, so nothing more can be added to it. When you approve the new "
                       "attempt, its change stays on a branch in your project.", **n) if phase == "merged"
                    else tr("Pull request #{n} is closed, so nothing more can be added to it. When you approve the "
                            "new attempt, its change stays on a branch in your project.", **n)]
        return [tr("This run’s change is on pull request #{n} already, and stays in its history. When you approve "
                   "the new attempt, its change is added there as one more commit.", **n)]
    if pr:
        if phase == "merged":
            return [tr("Pull request #{n} is merged, and what it brought stays. The new attempt starts from your "
                       "project as it was before it, and opens a pull request of its own, which may conflict with "
                       "what was merged.", **n)]
        if phase == "closed":
            return [tr("Pull request #{n} was closed and is left as it is. When you approve the new attempt, it "
                       "opens a pull request of its own.", **n)]
        return [tr("Pull request #{n} stays open as it is: nothing is pushed over it. When you approve the new "
                   "attempt, it opens a pull request of its own, and you merge the one you want.", **n)]
    applied = (run_finish._read(folder / "host" / "applied.json") or {})
    if applied.get("ok") and applied.get("branch"):
        return [tr("The change you approved stays on branch {branch}. The new attempt gets a branch of its own.",
                   branch=applied["branch"])]
    return []


# Starts going back (POST /api/entry-runs/<id>/back), as run ``rid``'s conversation's next run. The same
#   request sent twice starts one.
# Returns: (202, {"run_id", "words"}) or (400 | 404 | 409 | 500, {"error"}).
def start(state, rid: str, body) -> tuple[int, dict]:
    from harness.host import go_back
    from harness.ui import host_runs, run_changes, run_finish

    body = body if isinstance(body, dict) else {}
    step, note = str(body.get("step") or ""), str(body.get("note") or "").strip()
    model, asked = str(body.get("model") or ""), str(body.get("request_id") or "")[:80]
    take = str(body.get("take") or "")
    try:
        visit = int(body.get("visit") or 0)
    except (TypeError, ValueError):
        visit = 0
    folder = host_runs.run_dir(state, rid)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    with run_finish._run_lock(rid):
        old = host_runs._ui_dir(state, rid)
        had = next((a for a in _attempts(old) if asked and a.get("request_id") == asked), None)
        if had is not None:
            return 202, {"run_id": had["run_id"], "repeated": True, "words": tr("It has started already.")}
        if _running(state, rid, folder):
            return 409, {"error": tr("This run is still working. Pause or stop it, then go back to a step.")}
        if model and (why := run_changes.model_refusal(model)):
            return host_runs._both(400, why)
        try:
            back = go_back.Back(folder, step, visit, take)
            step = back.node
            back.check(note, model)
            back.left_out()
        except go_back.GoBackError as exc:
            return (400 if exc.kind in ("note", "model") else 409), {"error": said_error_text(exc),
                                                                     "kind": exc.kind}
        wf = back.changed(note, model)
        name = _names(wf)[step]
        taken = back.taken[0]
        new = host_runs.new_run_id()
        rec = host_runs._read(old / "started.json")
        rec = rec if isinstance(rec, dict) else {}
        went = {"run_id": rid, "step": step, "name": name, "visit": back.visit, "note": note, "model": model,
                **({"take": taken} if take else {}), "at": time.time()}
        record = {**{k: v for k, v in rec.items() if k not in (
            "at", "pid", "prepared", "failed", "request_id", "went_back", "again_of", "run_id")},
            "run_id": new, "request_id": "", "again_of": rid, "went_back": went}
        if model:
            record["spends"] = bool(record.get("spends", True)) or host_runs.may_spend([model])
        pushed = _pushed(folder)
        if pushed:
            # (What the workflow before a merge pushed is that round's: this one adds to the pull request.)
            record.pop("before", None)
        ui = host_runs._ui_dir(state, new)
        try:
            host_runs._write(ui / "started.json", {**record, "at": time.time(), "prepared": True})
            host_runs._write(ui / "workflow.json", wf)
            proc = host_runs._spawn(state, new, host_runs._host_argv(
                state, "back", rid, "--step", step, "--visit", str(back.visit), f"--note={note}",
                *(["--model", model] if model else []), *(["--take", take] if take else []), "--run-id", new), "start")
        except OSError as exc:
            run_finish._failed_start(ui)
            return 500, {"error": tr("The run could not be started: {error}", error=str(exc))}
        host_runs._write(ui / "started.json", {**(host_runs._read(ui / "started.json") or {}),
                                               "pid": getattr(proc, "pid", None)})
        host_runs._write(old / ATTEMPTS, [*_attempts(old), {**went, "run_id": new, "request_id": asked}])
    if record.get("before"):
        from harness.ui import before_merge

        before_merge.again(state, rid, new)
    if record.get("schedule"):
        from harness.record import workflow_schedules

        workflow_schedules.again(rid, new)
    _record(state, rid, new, record, back.settings, name)
    if take:
        return 202, {"run_id": new, "words": tr("“{step}” goes on with {name}'s work in a new attempt.",
                                                step=name, name=taken)}
    return 202, {"run_id": new, "words": tr("Going back to “{step}” in a new attempt.", step=name)}


# Returns: Whether run ``folder`` pushed something to GitHub.
def _pushed(folder: Path) -> bool:
    from harness.host import publish

    return any(r.get("event") == "pushed" for r in publish.journal(folder))


# Records run ``new``, gone back in run ``rid``, on the conversation: its next round.
def _record(state, rid: str, new: str, record: dict, settings: dict, name: str) -> None:
    from harness.ui import host_runs

    plan = record.get("plan") if isinstance(record.get("plan"), dict) else None
    if not plan or not plan.get("conversation"):
        return
    with contextlib.suppress(Exception):    # the attempt runs even when it is not recorded
        from harness.haskap_agents import planner

        planner.record_run(str(plan["conversation"]), {
            "run_id": new, "at": time.time(), "folder": str(host_runs.root_of(state) / new),
            "task_version": plan.get("task_version"), "workflow": "",
            "connection": record.get("model") or settings.get("model") or "",
            "max_usd": settings.get("max_usd"), "works_on": str(record.get("works_on") or ""),
            "memory": record.get("memory"), "again_of": rid, "went_back": name,
            **({"fixes": record["follow_up"].get("number")} if record.get("follow_up") else {})})


# Has the pull request a gone-back round (run ``rid``) just pushed to followed in that round, and no more in
#   the one it went back in: two cards of one pull request would each say the other's push was a stranger's.
def handed_on(state, rid: str, folder: Path) -> None:
    from harness.host import cli, graph, publish
    from harness.ui import run_finish

    settings = graph.read_json(Path(folder) / graph.HOST_DIR / cli.RUN_FILE) or {}
    old = str((settings.get("went_back") or {}).get("run_id") or "")
    fu = publish.follow_up_of(settings)
    there = run_finish._folder(state, old) if old and fu and fu.get("run_id") == old else None
    if there is None:
        return
    with run_finish._run_lock(old):
        watch = publish.watched(there)
        if run_finish._pr_rec(there) is not None and watch.get("phase") not in ("merged", "closed"):
            watch.update(phase="fixing", fix_run=rid, went_on=True)
            run_finish._write(there / graph.HOST_DIR / publish.PUBLISH / publish.WATCH, watch)


__all__ = ("handed_on", "look", "name_of", "offered", "start", "view_part")
