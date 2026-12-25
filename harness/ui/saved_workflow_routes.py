# harness/ui/saved_workflow_routes.py
# Purpose: The routes of reusable workflows in a conversation with Haskap (harness.haskap_agents.
#   workflow_recipes): the graph of the workflow Haskap proposed, drawn as a plan's workflow is
#   (harness.ui.plan_graph); its Save workflow; and Save as workflow on the Proposed plan card,
#   which saves the plan's workflow (the one the card shows) as a workflow of the person's, its
#   inputs from the plan's answers, no model called; and Rename, Delete (to Trash), Restore and
#   Delete permanently of a saved or imported workflow on the Workflows tab (harness.record.
#   saved_workflows), as an agent's are.
# Used by: harness.ui.agents_routes (its GET and POST chains), page/new_planner.js
#   (npWorkflowPiece), page/plan.js (hostPlanSaveWorkflow), page/myagents.js (awRenameWorkflow,
#   awDeleteWorkflow), page/trash.js (Trash's workflows).
#
# GET  /api/agents/c/<id>/workflow-piece                 {"version", "graph"} of the proposal
# POST /api/agents/c/<id>/save-workflow {version}        the conversation's view, once saved
# POST /api/agents/c/<id>/save-plan-workflow {task_version, workflow: "plan" | "haskap"}
#                                                       {"ok", "saved": {"id", "name"}}
# GET  /api/agents/workflows/trash                       {"items"}: Trash's workflows
# POST /api/agents/workflows/<id>/rename {name}          {"ok", "workflow": {"id", "name"}}
# POST /api/agents/workflows/<id>/trash | restore        {"ok", "item"}
# POST /api/agents/workflows/<id>/purge {confirm: true}  {"ok", "item"}
#   A refusal is 409 (400 for purge without confirm, 404 for no such workflow) {"ok": False,
#   "error"} in plain words.
# Nothing here starts a run: a saved workflow runs only as a plan Haskap proposes from it.

from __future__ import annotations

import re

from harness.ui.words import tr

_PIECE = re.compile(r"^/api/agents/c/(planner-[0-9a-f]{16})/"
                    r"(workflow-piece|save-workflow|save-plan-workflow)$")
_MANAGE = re.compile(r"^/api/agents/workflows/(w[si]-[0-9a-f]{10})/(rename|trash|restore|purge)$")
_TRASH = "/api/agents/workflows/trash"


# Returns: (status, answer) for an AgentError ``exc``: 404 for no such conversation, else 409.
def _refused(exc: Exception) -> tuple[int, dict]:
    missing = "cannot be read" in str(exc) or "is not a" in str(exc)
    return (404 if missing else 409), {"error": str(exc), "kind": "agent"}


# Returns: (status, {"version", "graph"}) for the workflow Haskap proposed in conversation
#   ``cid``; 404 when it proposed none.
def piece(cid: str) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner
    from harness.ui import plan_graph

    try:
        v = planner.get(cid)
    except conversation.AgentError as exc:
        return _refused(exc)
    r = v.get("recipe") if isinstance(v.get("recipe"), dict) else None
    if not r or not isinstance(r.get("workflow"), dict):
        return 404, {"error": tr("Haskap has not proposed a workflow here.")}
    try:
        graph = plan_graph.of_workflow(r["workflow"])
    except Exception:  # noqa: BLE001 - the words below the graph still say the workflow
        graph = None
    return 200, {"version": r.get("version"), "graph": graph}


# Save as workflow on the Proposed plan card: saves the workflow the card shows (``workflow``:
#   "plan", its steps in order; "haskap", Haskap's own for it, or the saved workflow it came
#   from) of plan version ``task_version``, with the inputs its answers give, named by the plan's title
#   or ``name``.
# Returns: (status, {"ok", "saved": {"id", "name"}} | {"error"}).
def save_plan(state, cid: str, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner, workflow_recipes
    from harness.ui import plan_runs

    status, form = plan_runs.plan_form(state, cid)
    if status != 200:
        return status, form
    version = body.get("task_version")
    if version != form["task_version"]:
        return 409, {"error": tr("The plan changed since you read it. Read the new plan, then "
                                 "save it."), "kind": "stale"}
    # (The save card, harness.haskap_agents.saving, names none: the one the plan's card starts with.)
    which = str(body.get("workflow") or next(
        (w["id"] for w in form["workflows"] if w["current"]), "plan"))
    chosen = next((w for w in form["workflows"] if w["id"] == which), None)
    if chosen is None or not chosen["current"]:
        return 409, {"error": (chosen or {}).get("text")
                     or tr("Choose the workflow the plan shows."), "kind": "stale"}
    works = any(s.get("workspace") not in (None, "none") for s in form["steps"])
    try:
        rec = workflow_recipes.save_plan(
            cid, version, which, chosen["workflow"],
            workflow_recipes.inputs_of_plan(planner.get(cid), works_on_project=works),
            called=str(body.get("name") or ""))
    except conversation.AgentError as exc:
        return _refused(exc)
    return 200, {"ok": True, "saved": {"id": rec["id"], "name": rec["name"]}}


# Returns: ``problems`` (saved_workflows.SavedWorkflowError's) as sentences: "The name is ...".
def _sentences(problems: list[str]) -> str:
    return " ".join(p[:1].upper() + p[1:] + ("" if p.endswith(".") else ".") for p in problems)


# Rename, Delete (to Trash), Restore or Delete permanently (``action``) of workflow ``wid`` with
#   request ``body``. Returns: (status, answer).
def manage(action: str, wid: str, body: dict) -> tuple[int, dict]:
    from harness.record import saved_workflows as store
    from harness.record.saved_workflows import rename as rename_workflow

    if action == "purge" and body.get("confirm") is not True:
        return 400, {"ok": False, "error": tr("Deleting permanently needs your confirmation.")}
    try:
        if action == "rename":
            rec = rename_workflow(wid, str(body.get("name") or ""))
            return 200, {"ok": True, "workflow": {"id": rec["id"], "name": store._name_of(rec)}}
        do = {"trash": store.trash, "restore": store.restore, "purge": store.purge}[action]
        return 200, {"ok": True, "item": do(wid)}
    except store.SavedWorkflowError as exc:
        missing = exc.problems == ["there is no such workflow"]
        return (404 if missing else 409), {"ok": False, "error": _sentences(exc.problems)}


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path == _TRASH:
        from harness.record import saved_workflows

        handler._json(200, {"items": saved_workflows.trashed()})
        return True
    m = _PIECE.match(path)
    if not m or m.group(2) != "workflow-piece":
        return False
    handler._json(*piece(m.group(1)))
    return True


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    from harness.haskap_agents import conversation, workflow_recipes

    body = body if isinstance(body, dict) else {}
    mm = _MANAGE.match(path)
    if mm:
        handler._json(*manage(mm.group(2), mm.group(1), body))
        return True
    m = _PIECE.match(path)
    if not m or m.group(2) == "workflow-piece":
        return False
    cid, action = m.groups()
    if action == "save-plan-workflow":
        handler._json(*save_plan(handler.state, cid, body))
        return True
    version = body.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        handler._json(400, {"error": tr("Say which version of the workflow you read.")})
        return True
    try:
        handler._json(200, workflow_recipes.save(cid, version))
    except conversation.AgentError as exc:
        handler._json(*_refused(exc))
    return True
