# harness/ui/run_help.py
# Purpose: The UI's side of two helps around a host run: cost estimates before Start (the
#   entry start form, a plan's Start run) and estimated against actual on the run's page
#   (harness.host.estimate); the "needs you" card of a run that stopped and needs the person,
#   and "Explain this" (harness.host.needs_you, run by `harness host explain` on the run's
#   connection and budget); and their Settings (harness.runtime.run_help_settings).
# Used by: harness.ui.entries_routes (the paths below, after the owner's session and the
#   same-site rule were checked), harness.ui.host_runs (launch keeps a run's estimate; view
#   adds card, explanations and estimate), harness/ui/page/run_help.js, tests/host and
#   tests/ui.
#
# GET  /api/run-help                         Settings: the estimates and Explain this
# POST /api/run-help {estimates?, explain?}  saves them
# POST /api/estimate {entry, entry_point, model, second_model}
#                  | {planner, workflow ("plan" | "haskap"), model, second_model}
#                                            the estimate a start form shows
# POST /api/entry-runs/<id>/explain {level}  starts `harness host explain` for a stopped run

from __future__ import annotations

import re

from harness.ui.words import tr

_EXPLAIN = re.compile(r"^/api/entry-runs/([^/]+)/explain$")
ESTIMATE_FILE = "estimate.json"


# Returns: The estimate a start form shows for ``body``: harness.host.estimate.workflow's result
#   with "shown": True and "plan_window" when a key pays for some of the run (an API connection);
#   {"shown": False} when only plans do (a plan's use is not counted in dollars, nor capped by
#   Haskap); (400, error) for a request it cannot read.
def estimate_for(state, body) -> tuple[int, dict]:
    from harness.host import estimate
    from harness.runtime import run_help_settings
    from harness.ui import host_runs

    chosen = run_help_settings.current()["estimates"]
    if not isinstance(body, dict):
        return 400, {"error": tr("The request could not be read.")}
    model = str(body.get("model") or "")
    wf = None
    if body.get("entry"):
        e, err = host_runs._entry(str(body["entry"]))
        if err:
            return err
        point = next((p for p in e.manifest.entry_points
                      if p.id == str(body.get("entry_point") or "")), None) \
            or e.manifest.entry_points[0]
        wf = host_runs.workflow_of(e.manifest, point, "", shared=True, model="")
    elif body.get("planner"):
        wf = _plan_workflow(state, str(body["planner"]), str(body.get("workflow") or "plan"))
        if wf is None:
            return 404, {"error": tr("There is no such plan.")}
    else:
        return 400, {"error": tr("Say which entry or plan.")}
    got = estimate.workflow(wf, model, roots=[host_runs.root_of(state)],
                            basis=chosen["basis"],
                            second_model=str(body.get("second_model") or ""))
    if ((got.get("total") or {}).get("billing") or "") not in ("api", "mixed"):
        return 200, {"shown": False}
    return 200, {"shown": True, **got}


# Returns: The host workflow a plan's Start run would run (harness.ui.plan_runs), or None.
def _plan_workflow(state, cid: str, which: str) -> dict | None:
    from harness.haskap_agents import conversation, planner
    from harness.ui import plan_runs

    try:
        p = planner.get(cid)
    except (conversation.AgentError, ValueError, OSError):
        return None
    if which and which != "plan":
        # Haskap's own workflow for the plan, when it made one.
        return plan_runs.own_workflow(p) if which == "haskap" else None
    task, plan = p.get("task") or {}, p.get("plan") or []
    if not task or not plan:
        return None
    return plan_runs.workflow_of_plan(task, plan, shared=True, code=False)


# Keeps the estimate shown before a run started in its window folder ``ui`` (beside its
# workflow.json), for "estimated against actual" on its page. Words only: a failure here
# never stops a start.
def remember(state, ui, model: str, second_model: str = "") -> None:
    import contextlib
    from pathlib import Path

    from harness.host import estimate, run_files
    from harness.runtime import run_help_settings
    from harness.ui import host_runs

    with contextlib.suppress(Exception):
        wf = run_files.read_json(Path(ui) / "workflow.json")
        if isinstance(wf, dict):
            got = estimate.workflow(wf, model, roots=[host_runs.root_of(state)],
                                    basis=run_help_settings.current()["estimates"]["basis"],
                                    second_model=second_model)
            if ((got.get("total") or {}).get("billing") or "") not in ("api", "mixed"):
                return          # shown only when a key pays: nothing to compare with after
            run_files.write_json(Path(ui) / ESTIMATE_FILE, {
                "words": got["words"], "total": got["total"], "basis": got["basis"],
                "steps": [{k: s[k] for k in ("node", "entry", "requests", "basis", "runs")}
                          for s in got["steps"]],
                "checks": got["checks"]})


# Returns: What the run page adds for run ``run_id`` (its folder ``folder``): "needs_you"
#   (harness.host.needs_you.card, or None), "explanations", "explain" (whether Explain this
#   is on, and its default level), "estimate" ({"before": what was shown at Start, or None;
#   "actual": its usage so far}).
def view_parts(state, run_id: str, folder) -> dict:
    from pathlib import Path

    from harness.host import estimate, needs_you, run_files
    from harness.runtime import run_help_settings
    from harness.ui import host_runs

    chosen = run_help_settings.current()
    before = run_files.read_json(host_runs._ui_dir(state, run_id) / ESTIMATE_FILE)
    try:
        card = needs_you.card(Path(folder))
    except Exception:  # noqa: BLE001 - records that cannot be read: no card, never a crash
        card = None
    return {"needs_you": card, "explanations": needs_you.explanations(Path(folder))[-5:],
            # Explain this is always offered on the card, its level chosen there.
            "explain": {"enabled": True,
                        "level": chosen["explain"]["level"],
                        "levels": [{"id": k, "name": v}
                                   for k, v in run_help_settings.LEVELS.items()]},
            "estimate": {"before": before if isinstance(before, dict) else None,
                         "actual": estimate.actual(Path(folder)),
                         "shown": True}}


# Starts `harness host explain` for run ``run_id`` at ``body``'s level.
# Returns: (202, {"words"}) or (4xx, {"error"}).
def explain(state, run_id: str, body) -> tuple[int, dict]:
    from harness.runtime import run_help_settings
    from harness.ui import host_runs

    folder = host_runs.run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    chosen = run_help_settings.current()["explain"]
    level =str((body or {}).get("level") or chosen["level"]) if isinstance(body, dict) \
        else chosen["level"]
    if level not in run_help_settings.LEVELS:
        return 400, {"error": tr("Choose short, detailed or for a beginner.")}
    if host_runs._busy(run_id):
        return 409, {"error": tr("Haskap is still acting on this run; ask again in a moment.")}
    from harness.host import needs_you

    if needs_you.card(folder) is None:
        return 409, {"error": tr("This run does not need you now.")}
    argv = host_runs._host_argv(state, "explain", run_id, "--level", level)
    try:
        host_runs._spawn(state, run_id, argv, "explain")
    except host_runs.AlreadyRunning:
        return 409, {"error": tr("Haskap is still acting on this run; ask again in a moment.")}
    except OSError as exc:
        return 500, {"error": tr("It could not be asked: {error}", error=exc)}
    return 202, {"words": tr("Asking for an explanation…")}


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path == "/api/run-help":
        from harness.runtime import run_help_settings

        handler._json(200, run_help_settings.view())
        return True
    return False


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    if path == "/api/run-help":
        from harness.runtime import run_help_settings

        out = run_help_settings.save(body)
        handler._json(200 if out.get("ok") else 400, out)
        return True
    if path == "/api/estimate":
        handler._json(*estimate_for(handler.state, body))
        return True
    m = _EXPLAIN.match(path)
    if m:
        handler._json(*explain(handler.state, m.group(1), body))
        return True
    return False
