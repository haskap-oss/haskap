# harness/ui/memory_routes.py
# Purpose: The API of project memory (harness.memory) for Settings, Memory: the settings (on or
#   off per project and for new projects, what guests are given, which kinds of fact are kept),
#   a project's memory view (every fact with its source, its code version and whether it is
#   out of date, read again from finished runs first), and the person's own changes: add a note,
#   edit, delete, or say an out-of-date fact still holds; and a Task Planner conversation's
#   "don't use memory" switch.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/memory.js and page/new_planner.js;
#   tests/memory.
#
# A project is named by its folder. Only the UI's current project or one memory already holds
# facts for can be viewed, so this API never reads an arbitrary folder.
#
# GET  /api/memory[?project=<path>]          settings and the project's facts
# POST /api/memory/settings {default_on, guests, kinds, project, on}       saves what is given
# POST /api/memory/facts {project, text, files}                          adds a note of yours
# POST /api/memory/facts/<id> {text}                                     edits a fact
# POST /api/memory/facts/<id>/delete                                     deletes it
# POST /api/memory/facts/<id>/confirm                                    "Still true"
# POST /api/agents/c/<planner id>/memory {use}           memory on or off in that conversation

from __future__ import annotations

import re
from pathlib import Path

_FACT = re.compile(r"^/api/memory/facts/([0-9]{1,12})(?:/(delete|confirm))?$")
_CONV = re.compile(r"^/api/agents/c/(planner-[0-9a-f]{16})/memory$")


# Returns: The project the request may view: ``asked`` when it is the UI's project or one
#   memory has facts for, else the UI's project; "" for none.
def _project(state, asked: str = "") -> str:
    from harness import memory
    from harness.ui import host_runs

    mine = host_runs._project(state)
    mine_key = memory.project_key(mine["path"]) if mine else ""
    if asked:
        key = memory.project_key(asked)
        if key and (key == mine_key or any(p["project"] == key
                                           for p in memory.store().projects())):
            return key
    return mine_key


# Returns: Settings, Memory's view for ``project``: {"settings": {"default_on", "guests",
#   "guest_options": [{id, name}], "kinds": [{id, name, group, on}], "problem"}, "project"
#   (harness.memory.view: its facts), "projects": [{"project", "name", "count", "on"}]}.
def page(state, project: str) -> dict:
    from harness import memory
    from harness.memory import settings as ms
    from harness.memory.store import KINDS
    from harness.ui import host_runs

    if project:
        memory.sync(project, host_runs.root_of(state))
    now = ms.current()
    return {"settings": {"default_on": now["default_on"], "guests": now["guests"],
                         "guest_options": [{"id": k, "name": v} for k, v in ms.GUESTS.items()],
                         "kinds": [{"id": k, "name": v[0], "group": v[1], "on": now["kinds"][k]}
                                   for k, v in KINDS.items()],
                         "problem": now["problem"]},
            "project": memory.view(project),
            "projects": [{"project": p["project"], "name": Path(p["project"]).name,
                          "count": p["count"], "on": ms.is_on(p["project"], now)}
                         for p in memory.store().projects()]}


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != "/api/memory":
        return False
    asked = (query.get("project") or [""])[0] if isinstance(query, dict) else ""
    handler._json(200, page(handler.state, _project(handler.state, str(asked or ""))))
    return True


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    from harness import memory
    from harness.memory import settings as ms

    body = body if isinstance(body, dict) else {}
    m = _CONV.match(path)
    if m:
        from harness.haskap_agents import conversation, planner

        if not isinstance(body.get("use"), bool):
            handler._json(400, {"error": "Say whether to use memory."})
            return True
        try:
            v = planner.set_memory(m.group(1), body["use"])
        except conversation.AgentError as exc:
            handler._json(404, {"error": str(exc)})
            return True
        handler._json(200, {"ok": True, "memory": v.get("memory") is not False})
        return True
    if path == "/api/memory/settings":
        project = ""
        if body.get("project"):
            project = _project(handler.state, str(body["project"]))
            if not project:
                handler._json(400, {"error": "Choose a project first."})
                return True
        out = ms.save(default_on=body.get("default_on"), project=project, on=body.get("on"),
                      guests=body.get("guests"), kinds=body.get("kinds"))
        handler._json(200 if out["ok"] else 400, out)
        return True
    if path == "/api/memory/facts":
        project = _project(handler.state, str(body.get("project") or ""))
        try:
            f = memory.add_note(project, str(body.get("text") or ""), body.get("files") or [])
        except ValueError as exc:
            handler._json(400, {"error": _sentence(exc)})
            return True
        handler._json(200, {"ok": True, "fact": f.view()})
        return True
    m = _FACT.match(path)
    if not m:
        return False
    fid, action = int(m.group(1)), m.group(2)
    try:
        if action == "delete":
            if not memory.delete(fid):
                handler._json(404, {"error": "There is no such fact."})
                return True
            handler._json(200, {"ok": True})
            return True
        f = memory.confirm(fid) if action == "confirm" else memory.edit(
            fid, str(body.get("text") or ""))
    except ValueError as exc:
        handler._json(400, {"error": _sentence(exc)})
        return True
    handler._json(200, {"ok": True, "fact": f.view()})
    return True


def _sentence(exc: Exception) -> str:
    text = str(exc).strip()
    return (text[:1].upper() + text[1:]).rstrip(".") + "."


__all__ = ("get", "page", "post")
