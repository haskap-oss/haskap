# harness/ui/workflow_schedules.py
# Purpose: Runs saved workflows at the times the person set (harness.record.workflow_schedules: "every
#   weekday at 8, check my dependencies"). When a time comes, the workflow starts as a run of the
#   person's, without a chat: on the inputs, project, model and spending limit the schedule has, with
#   its page, Stop, approvals and result, in the approval mode in force. A time that passed while
#   Haskap was not running runs once when it is back, however many were missed (or is only noted, when
#   the person chose so); one that comes while the last run is still going is skipped. A run that
#   cannot start (its workflow deleted, the project folder gone, the model signed out, an entry not
#   installed) says what to fix, and the schedule goes on. What an entry has the person confirm before
#   it runs, they confirm once for the schedule, as they save it or on its row; its runs then start by
#   themselves until the schedule, the workflow's steps or those words change. Only their own press
#   confirms it, in every approval mode.
# Used by: harness.ui.server (tick, in the run-control loop), harness.ui.entries_routes (its routes),
#   harness.ui.notifications_routes (troubles), harness.haskap_agents.schedule_workflow (form, save,
#   next_of), page/workflow_schedules.js, tests/ui/test_workflow_schedules.py,
#   tests/ui/test_workflow_schedules_ui.py.
#
# A scheduled run's started.json has "schedule": {"id", "due", "late", "confirmed_at" (when the person
#   confirmed what "confirmed" has, {<entry>: <its words>})}.
#
# Routes: GET /api/workflow-schedules  {"schedules": [(view)], "zone"}
#         GET /api/workflow-schedules/form?workflow=<id>  what a schedule of it can be given (form)
#         POST /api/workflow-schedules  {workflow, when, inputs, project, model, spread, max_usd,
#                run_keys, protected, catch_up, confirmed, id?} (save)  {"ok", "schedule"}
#              | {press: look, project, protected} (look)  {"unmatched"}
#              | {id, press: confirm {confirmed} | run {confirmed} | pause | resume | delete
#                | restore}  (press)

from __future__ import annotations

import re
import sys
import threading
import time
from pathlib import Path

from harness.record import schedule_times
from harness.record import workflow_schedules as store
from harness.ui.words import tr

# How long after its time a run may start and still be on time, in seconds; later, Haskap was not
# running (or the computer slept) at that time.
ON_TIME = 120.0
# How many past times a schedule's view shows.
SHOWN = 10
# One start at a time, so no two of one schedule overlap.
_STARTS = threading.RLock()
_PATH = "/api/workflow-schedules"


# ------------------------------------------------------------------ how a run of it goes

# Returns: How run ``rid`` goes: {"state": running (with "waiting": it waits for the person, or
#   "paused") | done | failed | stopped | rejected, "said" (why, for one that failed)}; None when
#   nothing is kept of it.
def how(state, rid: str) -> dict | None:
    from harness.host import needs_you
    from harness.ui import before_merge, host_runs, run_finish

    folder = host_runs.run_dir(state, rid)
    if folder is None:
        at = float(before_merge._started(state, rid).get("at") or 0)
        if host_runs._busy(rid) or time.time() - at < 60:
            return {"state": "running", "waiting": False}
        return {"state": "failed", "said": host_runs._refused(state, rid)
                or tr("It did not start.")} if at else None
    d = host_runs._describe(folder) or {}
    st, status = d.get("state"), d.get("status") or {}
    if st in ("running", "waiting", "paused") and host_runs._stopped_by_you(state, rid, folder):
        return {"state": "stopped"}
    # (One that goes on by itself when a plan's limit resets has not ended.)
    if host_runs._read(host_runs._ui_dir(state, rid) / run_finish.SCHEDULED):
        return {"state": "running", "waiting": False}
    if st in ("running", "starting"):
        return {"state": "running", "waiting": bool(host_runs.asking_of(folder))}
    if st in ("waiting", "paused"):
        return {"state": "running", "waiting": True, "paused": st == "paused"}
    if host_runs._stopped_by_you(state, rid, folder):
        return {"state": "stopped"}
    if st != "ended":
        return {"state": "failed", "said": tr("It stopped before it finished.")}
    if run_finish._last_decision(folder) == "reject":
        why = run_finish._approval_not_applied(folder)
        return {"state": "failed", "said": why} if why else {"state": "rejected"}
    if status.get("outcome") == "completed":
        return {"state": "done"}
    why = needs_you.reasons(folder) or [str(status.get("detail") or "")]
    return {"state": "failed", "said": str(why[0])[:300]}


# Returns: The run of schedule ``row`` that is still going, as how gives it with its "run_id", or None.
def going(state, row: dict) -> dict | None:
    for h in row.get("history") or []:
        if h.get("what") != "run" or not h.get("run_id"):
            continue
        got = how(state, h["run_id"])
        if got and got["state"] == "running":
            return {**got, "run_id": h["run_id"]}
        if h.get("state"):
            return None         # one that ended, with the older ones before it
    return None


# Keeps how each run of schedule ``row`` ended, once it has.
def _settle(state, row: dict) -> None:
    for h in row.get("history") or []:
        if h.get("what") != "run" or h.get("state"):
            continue
        got = how(state, h["run_id"])
        if got is None or got["state"] != "running":
            store.ended(row["id"], h["run_id"], (got or {"state": "stopped"})["state"],
                        (got or {}).get("said") or "")


# ------------------------------------------------------------------ starting one

# Returns: What the model ``ref`` ("route/model") is called, "" for none.
def model_name(ref: str) -> str:
    from harness.ui import step_details

    return step_details.model_name(ref) if ref else ""


# Returns: Why the model ``ref`` cannot run every step of a workflow now, for its schedule to say;
#   ``offered`` is before_merge._can_start's "connections".
def _model_why(ref: str, offered: list[dict]) -> str:
    from harness import providers

    if not ref:
        return tr("It has no model. Choose one in the schedule.")
    name = model_name(ref)
    mine = next((c for c in offered if c["ref"] == ref), None)
    why = str((mine or {}).get("why") or "")
    if mine is None:
        try:
            from harness.providers import accounts, availability

            route = accounts.routes().get(providers.split(ref)[0])
            got = availability.connection_status(route) if route is not None else {}
            why = "" if got.get("available") else str(got.get("reason") or "")
        except Exception:  # noqa: BLE001 - unreadable settings: said without a reason
            why = ""
    if why:
        return tr("{model} cannot run it now: {why} Fix that in Settings, Models, or choose another "
                  "model in the schedule.", model=name, why=why.rstrip(". ") + ".")
    return tr("{model} is not one of your models now. Connect it in Settings, Models, or choose "
              "another model in the schedule.", model=name)


# Returns: What every step of saved workflow ``rec`` is told of the work, beside its own step.
def _goal(rec: dict) -> str:
    return (str(rec.get("description") or rec["name"]).strip()
            + "\n\nThis runs by itself at a time the person set, and they may not be there while you "
            "work. If there is nothing to do this time, say so plainly and change nothing.")


# Returns: What the person has to confirm for all runs of schedule ``row`` of workflow ``rec`` before it
#   runs, as its entries ask now ([{"entry", "name", "text"}]; ``asks``: known already): nothing when
#   they did, and the schedule, the workflow's steps and those words are as they were then.
def _to_confirm(row: dict, rec: dict, asks: list[dict] | None = None) -> list[dict]:
    asks = asks_of(rec, row.get("inputs")) if asks is None else asks
    return [] if not asks or store.confirmed(row, rec, _words(asks)) else asks


# Returns: What the entries of workflow ``rec`` have the person confirm now with its inputs as ``inputs``
#   says them (before_merge.to_confirm).
def asks_of(rec: dict, inputs: dict | None = None) -> list[dict]:
    from harness.haskap_agents import workflow_recipes
    from harness.ui import before_merge

    steps = rec["steps"] or workflow_recipes.steps_of(rec["workflow"])
    return before_merge.to_confirm(steps, before_merge.apps_of(rec, steps, store.filled(rec, inputs)[0]))


# Returns: ``asks`` as {entry: its words}.
def _words(asks: list[dict]) -> dict[str, str]:
    return {c["entry"]: c["text"] for c in asks}


# Starts a run of schedule ``row`` for its time ``due`` (0: Run now; ``late``: after it was missed).
# Returns: What its history says of it: {"what": "run", "run_id"} or {"what": "blocked", "why",
#   "confirm"}.
def _start(state, row: dict, *, due: float = 0, late: bool = False) -> dict:
    from harness.haskap_agents import planner, spread
    from harness.host import asked
    from harness.record import saved_workflows
    from harness.runtime import greenfield
    from harness.ui import before_merge, host_runs

    # (Why it cannot run, as its history has it.)
    def blocked(why: str, confirm: list[dict] = ()) -> dict:
        return {"what": "blocked", "why": why, "confirm": list(confirm)}

    rec = before_merge._workflow(row)
    if rec is None:
        return blocked(tr("Its workflow is in Trash. Restore it, or delete this schedule.")
                       if saved_workflows.in_trash(row["workflow"])
                       else tr("Its workflow was deleted. Delete this schedule too."))
    values, missing = store.filled(rec, row.get("inputs"))
    if missing:
        return blocked(tr("It asks for {names}. Fill it in on the schedule.",
                          names=", ".join(missing)))
    path = str(row.get("project") or "")
    if path and not Path(path).is_dir():
        return blocked(tr("The project folder {path} is not there. Put it back, or choose another "
                          "project in the schedule.", path=path))
    model = str(row.get("model") or "")
    can = before_merge._can_start(rec, path, model, "", "local", exact=True,
                                  inputs=row.get("inputs"))
    whys = [can["why"]] if can["why"] else []
    if can["needs_model"] and not can["model"]:
        whys.append(_model_why(model, can["connections"]))
    if whys:
        return blocked(" ".join(whys))
    asks = _to_confirm(row, rec, can["confirm"])
    if asks:
        return blocked("", asks)
    works = "project" if path and can["files"] else "empty" if can["code"] else "nothing"
    wf, why = before_merge._workflow_of(rec, _goal(rec), values, can["steps"],
                                        shared=works != "nothing")
    if wf is None:
        return blocked(tr("The workflow cannot run: {problems}", problems=why))
    keys = [str(k) for k in row.get("run_keys") or []] if works != "nothing" else []
    said = _keys_why(can["steps"], keys, can["compute"])
    if said:
        return blocked(said)
    model = can["model"]
    # (Each step's model: Spread models only when the schedule has it on, as a plan's switch does.)
    doc = {"plan": [dict(s) for s in can["steps"]], "connection": model,
           "plan_spread": bool(row.get("spread")) and bool(model)}
    spread.assign_steps(doc)
    modifiers = planner.modifiers_of(doc, wf, run_model=model)
    usd = float(row.get("max_usd") or 0) or host_runs.DEFAULT_USD
    new = host_runs.new_run_id()
    ui = host_runs._ui_dir(state, new)
    record = {"run_id": new, "entry": can["steps"][0]["entry"],
              "request_id": f"{row['id']}-{due:.0f}" if due else "",
              "works_on": works, "model": model, "second_model": "", "compute": can["compute"],
              "max_usd": usd, "memory": False, "modifiers": modifiers, "run_keys": keys,
              "spends": host_runs.may_spend([model, *host_runs.step_models(modifiers)], can["bills"]),
              "plan": {"workflow": "schedule", "title": rec["name"]},
              "schedule": {"id": row["id"], "due": due, "late": late}}
    if can["confirm"]:
        # What the person confirmed for the schedule's runs, in the words they were shown, and when.
        record["confirmed"] = dict(row["confirmed"]["words"])
        record["schedule"]["confirmed_at"] = row["confirmed"]["at"]
    repo = path if works == "project" else ""
    try:
        host_runs._write(ui / "started.json", {**record, "at": time.time(), "prepared": False})
        if works == "empty":
            repo = str(greenfield.fresh(objective=rec["name"],
                                        root=state.config.resolved_project_root))
        host_runs._write(ui / "workflow.json", wf)
    except OSError as exc:
        return blocked(tr("The run could not be prepared: {error}.", error=type(exc).__name__))
    tests = host_runs.project_test_command(state, repo) if works == "project" else ""
    if tests:
        record["test_command"] = tests
    if repo and works == "project" and can["code"]:
        record.update(host_runs.may_not_change(repo, ("schedule", row.get("protected"))))
    code, out = host_runs.launch(
        state, new, record, model=model or host_runs.NO_MODEL, usd=usd, goal=rec["name"][:200],
        repo=repo, machine="" if can["compute"] in ("local", "this_pc") else can["compute"],
        modifiers=modifiers, test_command=tests, asked=asked.of(wf),
        extra=("--may-change-nothing", *((f"--run-keys={','.join(keys)}",) if keys else ())))
    if code != 202:
        return blocked(str(out.get("error") or tr("It did not start.")))
    saved_workflows.mark_used(row["workflow"], out["run_id"])
    return {"what": "run", "run_id": out["run_id"]}


# Returns: Why the keys for runs ``keys`` cannot be given to a run of ``steps`` on machine ``compute``,
#   or "" (none asked for: "").
def _keys_why(steps: list[dict], keys: list[str], compute: str) -> str:
    from harness.ui import plan_runs

    if not keys:
        return ""
    saved = {k["name"] for k in plan_runs.run_keys_offered()}
    gone = [k for k in keys if k not in saved]
    if gone:
        return tr("There is no key for runs named {name}.", name=gone[0])
    if compute not in ("local", "this_pc"):
        return tr("Keys for runs are given only to runs on this computer. "
                  "Run it here, or untick the keys.")
    return plan_runs.run_keys_refusal({"plan": steps})


# ------------------------------------------------------------------ what is due

# Deals with every schedule whose time has come by ``now`` (the run-control loop calls it every few
#   seconds); the computer's time zone is read again each time.
def tick(state, now: float | None = None, zone=None) -> None:
    for row in store.every():
        try:
            _settle(state, row)
            if not row.get("paused"):
                _due(state, row, time.time() if now is None else now, zone)
        except Exception as exc:  # noqa: BLE001 - one schedule never stops the others
            print(f"schedule {row['id']}: {type(exc).__name__}: {exc}", file=sys.stderr)


# Starts, skips or notes what schedule ``row`` has due by ``now``.
def _due(state, row: dict, now: float, zone) -> None:
    seen = float(row.get("seen") or 0)
    due, times = schedule_times.due(row["rule"], seen, now, zone)
    if due is None:
        return
    with _STARTS:
        if not store.claim(row["id"], seen, due):
            return
        row = store.get(row["id"]) or row
        late = now - due > ON_TIME
        note = {"at": now, "due": due, "times": times}
        if late and not row.get("catch_up", True):
            store.note(row["id"], {**note, "what": "missed"})
            return
        on = going(state, row)
        if on:
            store.note(row["id"], {**note, "what": "skipped", "run_id": on["run_id"]})
            return
        got = _start(state, row, due=due, late=late)
        store.note(row["id"], {**note, "late": late, **got})


# ------------------------------------------------------------------ as the page and the notices have it

# Returns: What the person has to know of schedule ``row`` now: {"kind": confirm (it waits for what they
#   confirm for its runs; "again": they did, and something changed since) | failed (its last run that
#   ended did not finish) | blocked (it could not start), "why", "confirm", "run_id"}, or None when its
#   last run went well. One that failed is still said while the next one runs; what kept it from
#   starting is not once one did.
def trouble(state, row: dict) -> dict | None:
    from harness.ui import before_merge

    rec = before_merge._workflow(row)
    asks = _to_confirm(row, rec) if rec is not None and next_of(row) is not None else []
    if asks:
        return {"kind": "confirm", "why": "", "confirm": asks, "run_id": "",
                "again": bool(row.get("confirmed"))}
    started = False
    for h in row.get("history") or []:
        if h.get("what") == "blocked":
            # (One that waited for their confirmation has it now, or has no times any more.)
            if started or h.get("confirm"):
                return None
            return {"kind": "blocked", "why": str(h.get("why") or ""), "confirm": [], "run_id": ""}
        if h.get("what") != "run":
            continue
        got = _row_state(state, h)
        if got["state"] == "running":
            started = True
            continue
        return {"kind": "failed", "why": got["said"], "confirm": [], "run_id": h["run_id"]} \
            if got["state"] == "failed" else None
    return None


# Returns: How the run of history row ``h`` goes or ended: {"state", "said", "waiting"}.
def _row_state(state, h: dict) -> dict:
    got = {"state": h["state"], "said": h.get("said") or ""} if h.get("state") else \
        how(state, str(h.get("run_id") or "")) or {"state": "stopped"}
    return {"said": "", "waiting": False, **got}


# Returns: The next time of schedule ``row`` after ``now`` (epoch), or None when it is paused or has
#   none any more.
def next_of(row: dict, now: float | None = None, zone=None) -> float | None:
    if row.get("paused"):
        return None
    now = time.time() if now is None else now
    return schedule_times.following(row["rule"], max(now, float(row.get("seen") or 0)), zone)


# Returns: Schedule ``row`` as the page shows it: what it keeps, with "gone" (its workflow is deleted),
#   "project_name", "model_name", "next", "going" (going's), "trouble" and its last times ("history":
#   [{"at", "due", "times", "what", "run_id", "late", "state", "said", "why"}]).
def view(state, row: dict, now: float | None = None, zone=None) -> dict:
    from harness.ui import before_merge

    rec = before_merge._workflow(row)
    return {**{k: row.get(k) for k in ("id", "workflow", "inputs", "project", "model", "spread",
                                       "max_usd", "run_keys", "protected", "catch_up", "paused")},
            "rule": schedule_times.shown(row["rule"], zone), "name": str((rec or row).get("name") or ""), "gone": rec is None,
            "project_name": Path(row["project"]).name if row.get("project") else "",
            "model_name": model_name(row.get("model") or ""),
            "next": next_of(row, now, zone), "going": going(state, row),
            "trouble": trouble(state, row),
            "history": [{**{k: h.get(k) for k in ("at", "due", "times", "what", "run_id", "late",
                                                  "why")},
                         **(_row_state(state, h) if h.get("what") == "run" else {})}
                        for h in (row.get("history") or [])[:SHOWN]]}


# Returns: What the notices say of the schedules now: {schedule id: {"name", "trouble" (trouble's),
#   "what" (its kind and why, the same while the reason is: numbers do not count), "late" and "skipped"
#   (the time of the newest run that started late, and the run that kept a time from starting; "" for
#   none)}}, with the words' times ("due").
def signals(state) -> dict[str, dict]:
    out = {}
    for row in store.every():
        t = trouble(state, row)
        newest = (row.get("history") or [{}])[0]
        what = f"{t['kind']}: {t['why'] or _words(t['confirm'])}" if t else ""
        out[row["id"]] = {
            "name": str(row.get("name") or ""), "workflow": row["workflow"], "trouble": t,
            "what": re.sub(r"\d+", "0", what)[:400], "due": newest.get("due") or 0,
            "run_id": str(newest.get("run_id") or ""), "times": int(newest.get("times") or 1),
            "late": f"{newest['due']:.0f}" if newest.get("late") and newest["what"] == "run" else "",
            "skipped": str(newest.get("run_id") or "") if newest.get("what") == "skipped" else ""}
    return out


# Returns: The projects a schedule can run on: [{"path", "name"}], the window's first, then those of
#   the person's conversations and of their other schedules.
def projects(state) -> list[dict]:
    from harness.ui import conversation_list, host_runs

    mine = host_runs._project(state)
    paths = [mine["path"]] if mine else []
    try:
        paths += [c["workspace"] for c in conversation_list._planner_found(state)]
    except Exception:  # noqa: BLE001,S110 - conversations that cannot be read offer nothing
        pass
    paths += [str(r.get("project") or "") for r in store.every()]
    return [{"path": p, "name": Path(p).name} for p in dict.fromkeys(paths)
            if p and Path(p).is_dir()]


# Returns: (200, what a schedule of saved workflow ``wid`` can be given: {"workflow", "name", "inputs"
#   ([{name, hint, default}]), "needs_model", "models" ([{"ref", "name", "route_name", "works",
#   "why"}]), "model" (Haskap's own when it can run every step, else the first that can), "files"
#   (a step works on files: a project can be chosen), "code", "projects", "project", "max_usd",
#   "run_keys", "run_keys_why", "protected" ({project: the files its runs may not change, as given last}; None when it
#   changes no code), "why" (why it could not start now), "confirm" ([{"entry", "name",
#   "text"}]: what saving it confirms for all its runs), "zone"}) or (404, {"error"}).
def form(state, wid: str) -> tuple[int, dict]:
    from harness.record import saved_workflows
    from harness.runtime import ui_target
    from harness.ui import (
        before_merge,
        help_chat_routes,
        host_runs,
        plan_runs,
    )

    rec = saved_workflows.find(str(wid or ""))
    if rec is None:
        return 404, {"error": tr("That workflow is not there any more.")}
    offered = projects(state)
    project = host_runs._project(state)
    can = before_merge._can_start(rec, (project or {}).get("path") or "",
                                  help_chat_routes.connection(state), "", "local")
    return 200, {
        "workflow": rec["id"], "name": rec["name"], "inputs": list(rec.get("inputs") or []),
        "needs_model": can["needs_model"],
        "models": [{**{k: c[k] for k in ("ref", "route_name", "works", "why")},
                    "name": model_name(c["ref"])} for c in can["connections"]],
        "model": can["model"], "files": can["files"], "code": can["code"], "projects": offered,
        "project": (project or {}).get("path") or "", "max_usd": host_runs.DEFAULT_USD,
        "run_keys": plan_runs.run_keys_offered() if can["files"] else [],
        # (What the box begins with, by project: the files the person gave last as the ones a run may not change.)
        "protected": {p["path"]: ui_target.protected(p["path"]) for p in offered} if can["code"] else None,
        "run_keys_why": plan_runs.run_keys_refusal({"plan": can["steps"]}),
        "why": can["why"], "confirm": can["confirm"], "zone": str(schedule_times.local_zone())}


# ------------------------------------------------------------------ the person's choices

# Returns: The words for what is wrong with a time (schedule_times.ScheduleTimeError ``exc``) of a
#   schedule set on the page as ``rule``.
def _time_why(rule, exc: Exception) -> str:
    every = rule.get("every") if isinstance(rule, dict) else ""
    if every == "week" and not rule.get("days"):
        return tr("Choose at least one day.")
    if every in ("hours", "minutes") and "whole number" in str(exc):
        return tr("Give a whole number, 1 or more.")
    if every == "cron":
        return tr("That cron line cannot be used: {why}.", why=str(exc))
    if every == "once" and "date" in str(exc):
        return tr("Choose the date.")
    return tr("Choose the time of day.")


# Returns: (what a schedule of saved workflow ``rec`` is given by ``body`` (POST
#   /api/workflow-schedules'), with what it leaves out: the project ``project``, the model ``model``
#   when it can run every step, else the first that can, and the usual limit; why it cannot be kept, "").
#   The model picked is kept even when it cannot run now: each time says so, and no other runs.
def filled_in(rec: dict, body: dict, project: str, model: str) -> tuple[dict, str]:
    from harness.runtime import language
    from harness.ui import before_merge, host_runs, plan_runs

    inputs = body.get("inputs") if isinstance(body.get("inputs"), dict) else {}
    _values, missing = store.filled(rec, inputs)
    if missing:
        return {}, tr("Fill in {names}.", names=", ".join(missing))
    usd, why = host_runs._usd(body.get("max_usd"))
    if usd is None:
        return {}, language.kept(why)
    path = str(body["project"] or "") if "project" in body else project
    if path and not Path(path).is_dir():
        return {}, tr("The folder {path} is not there.", path=path)
    can = before_merge._can_start(rec, path, model, "", "local")
    ref = (str(body.get("model") or "") or can["model"]) if can["needs_model"] else ""
    if can["needs_model"] and not ref:
        return {}, can["why"] or tr("Choose a model.")
    kept, bad = body.get("protected"), ""
    if kept is not None:
        kept, bad = plan_runs.protected_given(kept)
    if bad:
        return {}, bad
    keys = [str(k) for k in body["run_keys"]] if isinstance(body.get("run_keys"), list) else []
    said = _keys_why(can["steps"], keys, "local")
    if said:
        return {}, said
    return {**body, "inputs": inputs, "max_usd": usd, "project": path if can["files"] else "",
            "model": ref, "run_keys": keys,
            # (A schedule that changes no project of theirs has none.)
            "protected": kept if path and can["code"] else None}, ""


# Keeps a schedule as POST /api/workflow-schedules gives it ("when": schedule_times' rule; "id": the one
#   it changes), what it leaves out as filled_in has it. ``body``'s "confirmed" is what the person read
#   and confirmed for all its runs as they pressed ({entry: its words}); only their own press gives it.
# Returns: (200, {"row" (as kept)}) or (400 | 404 | 409, {"error", "confirm"? (what they have to read
#   and confirm, when that is not what its entries ask now)}).
def keep(body: dict, project: str, model: str, now: float | None = None) -> tuple[int, dict]:
    from harness.record import saved_workflows

    sid = str(body.get("id") or "")
    old = store.get(sid) if sid else None
    if sid and old is None:
        return 404, {"error": tr("That schedule is not there any more.")}
    rec = saved_workflows.find(str(body.get("workflow") or (old or {}).get("workflow") or ""))
    if rec is None:
        return 409, {"error": tr("That workflow is not there any more.")}
    body, why = filled_in(rec, body, project, model)
    if why:
        return 400, {"error": why}
    rule, asks = body.get("when"), asks_of(rec, body.get("inputs"))
    if asks and body.get("confirmed") != _words(asks):
        return 409, {"error": tr("What it asks you to confirm has changed. Read it, then try again.")
                     if body.get("confirmed") else tr("Confirm it first."), "confirm": asks}
    try:
        row = store.save(rec, rule, sid=sid, inputs=body["inputs"], project=body["project"],
                         model=body["model"], spread=body.get("spread") is True,
                         max_usd=body["max_usd"], run_keys=body["run_keys"],
                         protected=body["protected"],
                         catch_up=body.get("catch_up") is not False, words=_words(asks), now=now)
    except schedule_times.ScheduleTimeError as exc:
        return 400, {"error": _time_why(rule, exc)}
    except store.ScheduleError as exc:
        return 400, {"error": tr("That time has passed. Choose a later one.")
                     if "passed" in str(exc) else tr("That schedule is not there any more.")}
    return 200, {"row": row}


# keep for the window: with its project and Haskap's own model where ``body`` names none.
# Returns: (200, {"ok", "schedule" (view)}) or keep's refusal.
def save(state, body: dict, now: float | None = None) -> tuple[int, dict]:
    from harness.ui import help_chat_routes, host_runs

    code, out = keep(body, (host_runs._project(state) or {}).get("path") or "",
                     help_chat_routes.connection(state), now)
    return (200, {"ok": True, "schedule": view(state, out["row"], now)}) if code == 200 else (code, out)


# Carries out a press on schedule ``sid``: confirm (what its entries ask, for all its runs), run (Run now,
#   whether or not it is paused), pause, resume, delete or restore (Undo). ``confirmed``: what the
#   person read and confirms with it ({entry: its words}).
# Returns: (200 | 202, {"ok", "run_id"?}) or (404 | 409, {"error", "confirm"?}).
def press(state, sid: str, what: str, confirmed: dict | None = None) -> tuple[int, dict]:
    from harness.ui import before_merge

    gone = (404, {"error": tr("That schedule is not there any more.")})
    if what in ("pause", "resume"):
        return (200, {"ok": True}) if store.pause(sid, what == "pause") else gone
    if what == "delete":
        return (200, {"ok": True}) if store.delete(sid) else gone
    if what == "restore":
        return (200, {"ok": True}) if store.restore(sid) else gone
    with _STARTS:
        row = store.get(sid)
        if row is None:
            return gone
        if what == "run" and going(state, row):
            return 409, {"error": tr("It is already running.")}
        rec = before_merge._workflow(row)
        asks = _to_confirm(row, rec) if rec is not None else []
        if asks:
            if confirmed == _words(asks):
                row = store.confirm(row, rec, confirmed)
            if confirmed != _words(asks) or row is None:
                return 409, {"error": tr("What it asks you to confirm has changed. Read it, then "
                                         "try again.") if confirmed else tr("Confirm it first."),
                             "confirm": asks}
        if what == "confirm":
            return 200, {"ok": True}
        got = _start(state, row)
        if got["what"] == "blocked":
            # (Said to the person who pressed, not kept: none of its times came.)
            return 409, {"error": got["why"] or tr("Confirm it first."), "confirm": got["confirm"]}
        store.note(sid, {"at": time.time(), "due": 0, "times": 1, **got})
    return 202, {"ok": True, "run_id": got["run_id"]}


# Returns: (200, {"unmatched"}): those of body["protected"] that match no file body["project"] has committed
#   (plan_runs.matching_none); (400, {"error"}) for a project that is none of the offered ones.
def look(state, body: dict) -> tuple[int, dict]:
    from harness.ui import plan_runs

    path, (entries, bad) = str(body.get("project") or ""), plan_runs.protected_given(body.get("protected"))
    if bad or path and not any(p["path"] == path for p in projects(state)):
        return 400, {"error": bad or tr("The request could not be read.")}
    return 200, {"unmatched": plan_runs.matching_none(path, entries)}


# Answers this module's routes. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path == _PATH:
        handler._json(200, {"schedules": [view(handler.state, r) for r in store.every()],
                            "zone": str(schedule_times.local_zone())})
        return True
    if path == _PATH + "/form":
        wid = query.get("workflow") if isinstance(query, dict) else ""
        handler._json(*form(handler.state, wid[0] if isinstance(wid, list) and wid else wid or ""))
        return True
    return False


# Answers this module's routes. Returns: True when it answered.
def post(handler, path: str, body) -> bool:
    if path != _PATH:
        return False
    body = body if isinstance(body, dict) else {}
    if body.get("press") in ("confirm", "run", "pause", "resume", "delete", "restore"):
        handler._json(*press(handler.state, str(body.get("id") or ""), body["press"],
                             body.get("confirmed")))
    elif body.get("press") == "look":
        handler._json(*look(handler.state, body))
    else:
        handler._json(*save(handler.state, body))
    return True


__all__ = ("asks_of", "filled_in", "form", "get", "going", "how", "keep", "look", "model_name", "next_of", "post", "press", "projects", "save", "signals",
           "tick", "trouble", "view")
