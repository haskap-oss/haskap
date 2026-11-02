# harness/ui/custom_routes.py
# Purpose: Answers the routes of custom agents and custom workflows: list, create and edit agents, duplicate, disable, rename, delete, Designer's agent text draft, import and export.
# Used by: harness.ui.server (Handler: GET, POST, PUT and DELETE under /api/custom/, and POST
#   /api/agent-profiles/<id>/duplicate).
#
# The Agent profiles and Workflows pages call these; the server has already checked the
# loopback Host, the same-site rule and the owner's session. Each write is made by the
# module that owns it: custom agents by harness.catalog.custom, custom workflows by
# harness.workflow.custom_workflows (saved only when its validator finds nothing that
# blocks saving), Designer's draft of an agent's text by harness.workflow.drafting through
# the window's sandboxed drafting child (UIState.run_designer_draft). A workflow is
# created and changed in a conversation with Designer (harness.workflow.designer), not
# here. Nothing here starts a run, authorizes spending or chooses a model; a model chain
# is saved only through the Agent profiles routes.
#
#   GET    /api/custom/agents                 {"agents", "unusable", "capabilities", "templates",
#                                              "protocols", "artifacts", "problems"}
#   POST   /api/custom/agents                 create  -> {"ok", "agent"} | 422 {"ok", "problems"}
#   POST   /api/custom/agents/draft           Designer's text for an agent: drafting.page_answer
#   PUT    /api/custom/agents/<id>            edit
#   DELETE /api/custom/agents/<id>            delete (409 while a workflow uses it)
#   POST   /api/custom/agents/<id>/<action>   duplicate | disable | enable | rename
#   POST   /api/agent-profiles/<id>/duplicate a built-in profile copied as a new custom agent
#   GET    /api/custom/workflows              {"workflows", "set_aside", "categories",
#                                              "uncategorized", "category_problem"}
#   GET    /api/custom/workflows/<id>         {"workflow"}
#   DELETE /api/custom/workflows/<id>         delete
#   POST   /api/custom/workflows/<id>/<action> duplicate | disable | enable | rename | parameters |
#                                            move | reorder
#   POST   /api/custom/workflow-categories    create
#   POST   /api/custom/workflow-category/<id>/<action> rename | delete | collapse
#   POST   /api/custom/export                 {"ok", "name", "file"}
#   POST   /api/custom/import                 a preview, or with "confirm" the import

from __future__ import annotations

import json

# The largest request body read: an import file of custom_workflows.MAX_FILE_BYTES and its
# envelope.
MAX_READ = 320 * 1024
_TOO_LARGE = "__too_large__"


# Returns: The request's JSON object; {} when there is none or it is not an object;
#   {_TOO_LARGE: True} when it is over MAX_READ (not read).
def read_body(headers, rfile) -> dict:
    length = int(headers.get("Content-Length") or 0)
    if length > MAX_READ:
        return {_TOO_LARGE: True}
    if length <= 0:
        return {}
    try:
        obj = json.loads(rfile.read(length))
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


# Returns: (status, payload) for one request under /api/custom/ (or a built-in profile's
#   duplicate); (404, error) for any other path or method.
def answer(state, method: str, path: str, body: dict) -> tuple[int, dict]:
    if body.get(_TOO_LARGE):
        return 413, {"ok": False, "error": "The request is too large.",
                     "problems": ["The file is larger than 256 KB."]}
    parts = [p for p in path.split("/") if p]
    try:
        if parts[:2] == ["api", "agent-profiles"] and len(parts) == 4 \
                and parts[3] == "duplicate" and method == "POST":
            return _agent_duplicate(state, parts[2])
        if parts[:2] != ["api", "custom"] or len(parts) < 3:
            return 404, {"error": "no such endpoint"}
        kind, rest = parts[2], parts[3:]
        if kind == "agents":
            return _agents(state, method, rest, body)
        if kind == "workflow-categories":
            return _workflow_categories(method, rest, body)
        if kind == "workflow-category":
            return _workflow_category(method, rest, body)
        if kind == "workflows":
            return _workflows(state, method, rest, body)
        if kind == "export" and method == "POST" and not rest:
            return _export(body)
        if kind == "import" and method == "POST" and not rest:
            return _import(state, body)
    except KeyError:
        return 404, {"ok": False, "error": "not found"}
    return 404, {"error": "no such endpoint"}


# Returns: (config, config_path) of this window, as a run it starts loads them.
def _config(state):
    return state._workflow_config(), state.config_path


# Returns: The host capabilities of this computer (as /api/library reads them); None when
#   they cannot be read.
def _capabilities(state):
    try:
        return set((state.hosts([])["hosts"] or [{}])[0].get("capabilities") or [])
    except Exception:  # noqa: BLE001 - then the hosts are not judged here; Start judges them
        return None


# ------------------------------------------------------------------ agents

# Returns: An agent's page view (harness.catalog.custom.view, with what this computer lacks
#   for its capabilities) with the names of the saved workflows that use it.
def _agent_view(state, cid: str) -> dict:
    from harness.catalog import custom
    from harness.workflow import custom_workflows as cw

    return {**custom.view(cid, _capabilities(state)), "used_by": cw.users_of(cid)}


# Returns: (422, the agent's problems) for an AgentRefused.
def _refused(exc) -> tuple[int, dict]:
    return 422, {"ok": False, "problems": list(getattr(exc, "problems", []) or [])}


# Answers the /api/custom/agents routes.
def _agents(state, method: str, rest: list[str], body: dict) -> tuple[int, dict]:
    from harness.catalog import custom

    if not rest and method == "GET":
        got = custom.views(_capabilities(state))
        return 200, {**got, "agents": [{**a, "used_by": _users(a["id"])} for a in got["agents"]],
                     "artifacts": custom.artifacts(),
                     "problems": [u["message"] for u in got.get("unusable") or []]}
    if rest == ["draft"] and method == "POST":
        return _agent_draft(state, body)
    if not rest and method == "POST":
        try:
            a = custom.create(_fields(body))
        except custom.AgentRefused as exc:
            return _refused(exc)
        return 200, {"ok": True, "agent": _agent_view(state, a.id)}
    if len(rest) == 1 and method == "PUT":
        try:
            a = custom.update(rest[0], _fields(body))
        except custom.AgentRefused as exc:
            return _refused(exc)
        return 200, {"ok": True, "agent": _agent_view(state, a.id)}
    if len(rest) == 1 and method == "DELETE":
        cid = rest[0]
        if ".damaged-" in cid:
            custom.remove_damaged(cid)
            return 200, {"ok": True}
        try:
            custom.delete(cid)
        except custom.AgentInUse as exc:
            names = list(getattr(exc, "names", []) or [])
            return 409, {"ok": False, "used_by": names, "error": (
                f"Used by {', '.join(names)}. Remove it there first, or disable it.")}
        return 200, {"ok": True}
    if len(rest) == 2 and method == "POST":
        cid, action = rest
        try:
            if action == "duplicate":
                a = custom.duplicate(cid)
            elif action in ("disable", "enable"):
                a = custom.set_enabled(cid, action == "enable")
            elif action == "rename":
                a = custom.rename_agent(cid, body.get("name"))
            else:
                return 404, {"error": "no such endpoint"}
        except custom.AgentRefused as exc:
            return _refused(exc)
        return 200, {"ok": True, "agent": _agent_view(state, a.id)}
    return 404, {"error": "no such endpoint"}


# Returns: The names of the saved workflows that use agent cid ([] when they cannot be read).
def _users(cid: str) -> list[str]:
    from harness.workflow import custom_workflows as cw

    try:
        return cw.users_of(cid)
    except Exception:  # noqa: BLE001 - the list is a convenience; delete checks again
        return []


# Returns: The fields a page sends for an agent, as given (the custom agents' module checks
#   them; meta keys it never takes from a page are left out).
def _fields(body: dict) -> dict:
    meta = {"id", "schema", "version", "enabled", "created", "saved_at", "history", "usable",
            "problems", "reason", "effective", "used_by", "side", "needs", "eligible_for",
            "missing", "agent_settings"}
    return {k: v for k, v in body.items() if k not in meta}


# Answers POST /api/agent-profiles/<id>/duplicate: a built-in profile copied as a new
# custom agent, its template (the built-in is unchanged).
def _agent_duplicate(state, pid: str) -> tuple[int, dict]:
    from harness.catalog import custom

    try:
        a = custom.duplicate(pid)
    except custom.AgentRefused as exc:
        return _refused(exc)
    return 200, {"ok": True, "agent": _agent_view(state, a.id)}


# ------------------------------------------------------------------ workflows

# Returns: The current supported custom workflow ids, in their existing page order.
def _arrangeable_ids(rows: list[dict]) -> list[str]:
    return [row["id"] for row in rows if row.get("state") != "unsupported"]


# Returns: A 422 response for an arrangement input problem.
def _arrangement_refused(exc) -> tuple[int, dict]:
    return 422, {"ok": False, "error": str(exc)}


# Answers POST /api/custom/workflow-categories.
def _workflow_categories(method: str, rest: list[str], body: dict) -> tuple[int, dict]:
    from harness.workflow import workflow_arrangement as arrangement

    if rest or method != "POST":
        return 404, {"error": "no such endpoint"}
    try:
        category = arrangement.create_category(body.get("name"))
    except arrangement.ArrangementError as exc:
        return _arrangement_refused(exc)
    return 200, {"ok": True, "category": category}


# Answers /api/custom/workflow-category/<cid>/rename|delete|collapse.
def _workflow_category(method: str, rest: list[str], body: dict) -> tuple[int, dict]:
    from harness.workflow import workflow_arrangement as arrangement

    if len(rest) != 2 or method != "POST":
        return 404, {"error": "no such endpoint"}
    cid, action = rest
    try:
        if action == "rename":
            category = arrangement.rename_category(cid, body.get("name"))
            return 200, {"ok": True, "category": category}
        if action == "delete":
            return 200, {"ok": True, **arrangement.delete_category(cid)}
        if action == "collapse":
            category = arrangement.set_collapsed(cid, body.get("collapsed"))
            return 200, {"ok": True, "category": category}
    except arrangement.ArrangementError as exc:
        return _arrangement_refused(exc)
    return 404, {"error": "no such endpoint"}


# Answers the /api/custom/workflows routes.
def _workflows(state, method: str, rest: list[str], body: dict) -> tuple[int, dict]:
    from harness.workflow import custom_workflows as cw
    from harness.workflow import workflow_arrangement as arrangement

    config, config_path = _config(state)
    if not rest and method == "GET":
        got = cw.views(config=config, config_path=config_path)
        arranged = arrangement.read_all(_arrangeable_ids(got["workflows"]))
        return 200, {**got, **arranged}
    if len(rest) == 1 and method == "GET":
        rec = cw.get(rest[0])
        if rec is None:
            raise KeyError(rest[0])
        return 200, {"workflow": cw.view(rec, config=config, config_path=config_path)}
    if len(rest) == 1 and method == "DELETE":
        cw.delete(rest[0])
        arrangement.prune(cw.listing()["workflows"])
        return 200, {"ok": True}
    if len(rest) == 2 and method == "POST":
        wid, action = rest
        if action == "duplicate":
            return _saved(lambda: cw.duplicate(wid), config, config_path)
        if action in ("disable", "enable"):
            return _saved(lambda: cw.set_enabled(wid, action == "enable"), config, config_path)
        if action == "rename":
            return _saved(lambda: cw.rename_workflow(wid, body.get("name")), config, config_path)
        if action == "parameters":
            rec = cw.get(wid)
            if rec is None:
                raise KeyError(wid)
            try:
                return 200, {"ok": True, "parameters": cw.to_parameters(rec, config)}
            except cw.CustomWorkflowError as exc:
                return 422, {"ok": False, "problems": exc.problems}
        if action in ("move", "reorder"):
            if cw.get(wid) is None:
                raise KeyError(wid)
            try:
                if action == "move":
                    category_id = body.get("category_id", body.get("category"))
                    placed = arrangement.move_workflow(wid, category_id)
                    return 200, {"ok": True, "category_id": placed}
                before = body.get("before")
                if before is not None and (not isinstance(before, str) or cw.get(before) is None):
                    if isinstance(before, str):
                        raise KeyError(before)
                    raise arrangement.ArrangementError("before must be a workflow id or null.")
                order = arrangement.reorder_workflow(wid, before)
                return 200, {"ok": True, "workflows": order}
            except arrangement.ArrangementError as exc:
                return _arrangement_refused(exc)
    return 404, {"error": "no such endpoint"}


# Returns: (200, {"ok", "workflow": view}) after save(); (422, {"ok": False, "validation"})
#   when the validator refused it.
def _saved(save, config, config_path) -> tuple[int, dict]:
    from harness.workflow import custom_workflows as cw

    try:
        rec = save()
    except cw.WorkflowRefused as exc:
        return 422, {"ok": False, "validation": exc.validation}
    return 200, {"ok": True, "workflow": cw.view(rec, config=config, config_path=config_path)}


# Answers POST /api/custom/agents/draft {"notes", "name"?, "capabilities"?}: Designer's
# draft of an agent's description, purpose and instructions (one request on its
# subscription models), or why there is none. Nothing is saved; the chosen capabilities
# are context only and grant nothing.
def _agent_draft(state, body: dict) -> tuple[int, dict]:
    from harness.workflow import drafting

    notes = drafting.clean(body.get("notes"))
    if not notes:
        return 422, {"ok": False, "kind": "input", "message": (
            f"Write notes about the agent in 1 to {drafting.NOTES_MAX} characters.")}
    name = body.get("name") if isinstance(body.get("name"), str) else ""
    caps = [c for c in body.get("capabilities") or [] if isinstance(c, str)][:40] \
        if isinstance(body.get("capabilities"), list) else []
    request = drafting.request_for(notes, name=name.strip()[:drafting.NAME_MAX],
                                   capabilities=caps)
    if request.get("refusal"):
        out = drafting.page_answer({"ok": False, "kind": request["refusal"]})
        if out.get("kind") == "no_model":
            # Why each entry of Designer's chain could not draft, in the page's note.
            out["message"] = drafting.no_model_message(request.get("tried"))
        return 200, {**out, "tried": request.get("tried") or []}
    got = state.run_designer_draft(request)
    if got.get("kind") == "busy":
        return 200, {"ok": False, "kind": "busy", "requests": 0,
                     "message": "Designer is drafting another text. Wait for it, then try again."}
    if got.get("kind") == "stopping":
        return 200, {"ok": False, "kind": "stopping", "requests": 0,
                     "message": "Haskap is stopping. Try again after it starts."}
    return 200, drafting.page_answer(got)


# ------------------------------------------------------------------ files

# Answers POST /api/custom/export {"workflow": id} or {"agent": id}: the file's JSON and a
# file name. Nothing secret, no model chain, no authorization.
def _export(body: dict) -> tuple[int, dict]:
    from harness.catalog import custom
    from harness.workflow import custom_workflows as cw

    if isinstance(body.get("workflow"), str):
        rec = cw.get(body["workflow"])
        if rec is None:
            raise KeyError(body["workflow"])
        return 200, {"ok": True, "name": cw.file_name(rec.name, "workflow"),
                     "file": cw.export_workflow(rec.id)}
    if isinstance(body.get("agent"), str):
        a = custom.get(body["agent"])
        if a is None:
            raise KeyError(body["agent"])
        return 200, {"ok": True, "name": cw.file_name(a.name, "agent"),
                     "file": custom.export_agent(a.id)}
    return 400, {"ok": False, "error": "name a workflow or an agent"}


# Returns: An agent file whose agent has a name not used here (custom_workflows.free_name).
def _freely_named(doc: dict) -> dict:
    from harness.workflow import custom_workflows as cw

    agent = doc.get("agent") if isinstance(doc.get("agent"), dict) else None
    if agent is None or not isinstance(agent.get("name"), str):
        return doc
    return {**doc, "agent": {**agent, "name": cw.free_name(agent["name"], cw.taken_names())}}


# Answers POST /api/custom/import {"file", "confirm"}: without confirm, the preview (what
# would be made and what each agent can do; nothing written); with it, the import. A file
# that is refused writes nothing.
def _import(state, body: dict) -> tuple[int, dict]:
    from harness.catalog import custom
    from harness.workflow import custom_workflows as cw

    doc = body.get("file")
    if isinstance(doc, dict) and doc.get("format") == "haskap-agent":
        doc = _freely_named(doc)
    parsed = cw.parse_import(doc)
    if not parsed["ok"]:
        return 422, {"ok": False, "problems": parsed["problems"]
                     or ["The file is not a Haskap workflow or agent."]}
    if parsed["kind"] == "agent":
        if body.get("confirm") is not True:
            from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps

            fields = parsed.get("agent") or {}
            chosen = [c for c in fields.get("capabilities") or () if c in caps]
            return 200, {"ok": True, "preview": {
                "kind": "agent", "name": fields.get("name", ""),
                "agents": [{"name": fields.get("name", ""), "capabilities": chosen,
                            "can": [caps[c].label for c in chosen]}],
                "lines": [("It gets no model, Web search Off, project context Off, and no "
                           "Web access, and Downloads set to Package registries."),
                          "Nothing runs until you use it in a task."]}}
        try:
            a = custom.import_agent(_freely_named(doc))
        except custom.AgentRefused as exc:
            return 422, {"ok": False, "problems": [p.get("message", str(p)) if isinstance(
                p, dict) else str(p) for p in exc.problems]}
        view = _agent_view(state, a.id)
        return 200, {"ok": True, "agent": view, "agents": [view]}
    if body.get("confirm") is not True:
        return 200, {"ok": True, "preview": cw.preview(parsed)}
    config, config_path = _config(state)
    try:
        rec, made = cw.import_workflow(doc, config=config, config_path=config_path)
    except cw.WorkflowRefused as exc:
        return 422, {"ok": False, "validation": exc.validation,
                     "problems": [cw.line_for(p) for p in exc.validation.get("problems") or []]}
    except custom.AgentRefused as exc:
        return 422, {"ok": False, "problems": [p.get("message", str(p)) if isinstance(
            p, dict) else str(p) for p in exc.problems]}
    return 200, {"ok": True, "workflow": cw.view(rec, config=config, config_path=config_path),
                 "agents": [_agent_view(state, c) for c in made]}
