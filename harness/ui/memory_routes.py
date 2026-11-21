# harness/ui/memory_routes.py
# Purpose: The API of project memory (harness.memory) for Settings, Memory: the settings (on or
#   off per project and for new projects, what guests are given, which kinds of fact are kept),
#   every project Haskap knows (not only the window's: the projects memory holds facts for, the
#   ones a memory setting names, the window's own and the folders conversations were started
#   on), searched, sorted and given a page at a time, with "Everywhere" (what is remembered for
#   every project); one project's memory as its facts and as the files Settings shows (facts.md,
#   decisions.md, notes.md, built from the facts, read again from finished runs first); and the
#   person's own changes: add a note (to a project or everywhere), edit, delete, say an
#   out-of-date fact still holds, forget a project or everything; and a conversation with
#   Haskap's "don't use memory" switch.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/memory.js and page/new_planner.js;
#   tests/memory, tests/ui/test_memory_ui.py.
#
# A project is named by its folder. Only a project Haskap knows (above) can be viewed or
# changed, so this API never reads an arbitrary folder.
#
# GET  /api/memory[?project=<path>|*]        settings and that project's facts and files
# GET  /api/memory/projects?q=&sort=&offset=&limit=   the projects, a page at a time
# POST /api/memory/settings {default_on, guests, kinds, project, on}       saves what is given
#      (default_on is the setting for new projects: every project listed now keeps its own)
# POST /api/memory/facts {project, text, files}            adds a note of yours ("*": everywhere)
# POST /api/memory/facts/<id> {text}                                     edits a fact
# POST /api/memory/facts/<id>/delete                                     deletes it
# POST /api/memory/facts/<id>/confirm                                    "Still true"
# POST /api/memory/forget {project?, confirm: true}       forgets a project, or everything
# POST /api/agents/c/<planner id>/memory {use}           memory on or off in that conversation

from __future__ import annotations

import contextlib
import json
import re
import time
from datetime import datetime
from pathlib import Path

_FACT = re.compile(r"^/api/memory/facts/([0-9]{1,12})(?:/(delete|confirm))?$")
_CONV = re.compile(r"^/api/agents/c/(planner-[0-9a-f]{16})/memory$")
# A page of projects: 25 unless asked otherwise, never more than 200.
PAGE, MAX_PAGE = 25, 200
SORTS = ("recent", "name", "largest")


# Returns: The time ``value`` names (a Unix time or an ISO 8601 text) as a Unix time, or 0.
def _when(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return 0.0


# Returns: Every project Haskap knows, by key: {"project", "name", "used" (when it was last
#   used, a Unix time, 0 when not known)}. The projects memory has facts for (Everywhere among
#   them), the ones a memory setting names, the window's own, and the folders conversations
#   with Haskap and earlier conversations were started on (a folder that is gone is left out).
def known(state) -> dict[str, dict]:
    from harness import memory
    from harness.memory import settings as ms
    from harness.ui import host_runs

    out: dict[str, dict] = {}

    def add(key: str, name: str = "", at=0.0, *, must_exist: bool = False) -> None:
        if not key or (must_exist and key != memory.EVERYWHERE and not Path(key).is_dir()):
            return
        row = out.setdefault(key, {"project": key, "name": memory.project_name(key), "used": 0.0})
        if name and key != memory.EVERYWHERE:
            row["name"] = str(name)[:120]
        row["used"] = max(row["used"], _when(at))

    for row in memory.store().overview():
        add(row["project"], at=row["updated"])
    for key in ms.current()["projects"]:
        add(key)
    mine = host_runs._project(state)
    if mine:
        add(memory.project_key(mine["path"]), mine["name"])
    with contextlib.suppress(Exception):   # the list still has the other projects
        from harness.haskap_agents import conversation

        folder = conversation.store()
        for f in folder.glob("planner-*.json") if folder.is_dir() else ():
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            p = doc.get("project") if isinstance(doc, dict) else None
            if isinstance(p, dict) and p.get("path"):
                add(memory.project_key(p["path"]), str(p.get("name") or ""),
                    doc.get("updated") or doc.get("created"), must_exist=True)
    with contextlib.suppress(Exception):   # the list still has the other projects
        from harness.ui import conversation_list

        for h in conversation_list.session_heads(Path(state.tickets_root)).values():
            path = str(h.get("repo_path") or "")
            if path:
                add(memory.project_key(path), at=h.get("updated") or h.get("created"),
                    must_exist=True)
    return out


# Returns: The project the request may view or change: ``asked`` (a path, or "*" for
#   Everywhere) when Haskap knows it (known()), else the window's project; "" for none.
def _project(state, asked: str = "") -> str:
    from harness import memory
    from harness.ui import host_runs

    mine = host_runs._project(state)
    mine_key = memory.project_key(mine["path"]) if mine else ""
    if asked:
        key = memory.project_key(asked)
        if key == memory.EVERYWHERE or (key and (key == mine_key or key in known(state))):
            return key
        return ""
    return mine_key


# Returns: The settings Settings, Memory shows.
def _settings() -> dict:
    from harness.memory import settings as ms
    from harness.memory.store import KINDS

    now = ms.current()
    return {"default_on": now["default_on"], "guests": now["guests"],
            "guest_options": [{"id": k, "name": v} for k, v in ms.GUESTS.items()],
            "kinds": [{"id": k, "name": v[0], "group": v[1], "on": now["kinds"][k]}
                      for k, v in KINDS.items()],
            "problem": now["problem"]}


# Returns: A folder as a person reads it: under their home folder with "~".
def _shown(path: str) -> str:
    try:
        home = str(Path.home())
    except RuntimeError:
        return path
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


# Returns: Settings, Memory's view for ``project``: {"settings", "project" (harness.memory.view:
#   its facts and files), "projects": [{"project", "name", "count", "on"}]} (the projects memory
#   holds facts for, as before).
def page(state, project: str) -> dict:
    from harness import memory
    from harness.memory import settings as ms
    from harness.ui import host_runs

    if project and project != memory.EVERYWHERE:
        memory.sync(project, host_runs.root_of(state))
    now = ms.current()
    return {"settings": _settings(),
            "project": memory.view(project),
            "projects": [{"project": p["project"], "name": memory.project_name(p["project"]),
                          "count": p["count"], "on": ms.is_on(p["project"], now)}
                         for p in memory.store().projects()]}


# Returns: One project's row: {"project", "name", "path" (as shown; "" for Everywhere), "count",
#   "files": [{"name", "count"}], "used", "on", "own" (it has a setting of its own; else it
#   follows the setting for new projects), "everywhere"}.
def _row(info: dict, kinds: dict, now: dict) -> dict:
    from harness import memory
    from harness.memory import settings as ms
    from harness.memory.store import KINDS

    key = info["project"]
    groups: dict[str, int] = {}
    for kind, n in kinds.items():
        g = KINDS.get(kind, ("", "fact", ()))[1]
        groups[g] = groups.get(g, 0) + int(n)
    files = [{"name": name, "count": groups[group]} for name, group, _t, _l in memory.FILES
             if groups.get(group)]
    return {"project": key, "name": info["name"], "everywhere": key == memory.EVERYWHERE,
            "path": "" if key == memory.EVERYWHERE else _shown(key),
            "count": sum(groups.values()), "files": files, "used": info["used"] or None,
            "on": ms.is_on(key, now), "own": key in now["projects"]}


# Returns: A page of the projects: {"total" (matching), "offset", "limit", "sort", "query",
#   "everywhere" (its row, always given), "projects": [rows]}. ``q`` matches a project's name,
#   its folder or any of its facts' text; ``sort`` is "recent" (last used first), "name" or
#   "largest" (most facts first).
def projects_page(state, q: str = "", sort: str = "recent", offset: int = 0,
                  limit: int = PAGE) -> dict:
    from harness import memory
    from harness.memory import settings as ms

    sort = sort if sort in SORTS else "recent"
    offset, limit = max(0, int(offset)), max(1, min(MAX_PAGE, int(limit)))
    every = known(state)
    every.setdefault(memory.EVERYWHERE, {"project": memory.EVERYWHERE, "name": "Everywhere",
                                         "used": 0.0})
    kinds = {r["project"]: r["kinds"] for r in memory.store().overview()}
    now = ms.current()
    rows = [_row(info, kinds.get(key, {}), now) for key, info in every.items()]
    everywhere = next(r for r in rows if r["everywhere"])
    rows = [r for r in rows if not r["everywhere"]]
    query = " ".join(str(q or "").split())[:200]
    if query:
        low, hits = query.lower(), memory.store().matching(query)
        rows = [r for r in rows if low in r["name"].lower() or low in r["path"].lower()
                or r["project"] in hits]
    if sort == "name":
        rows.sort(key=lambda r: (r["name"].lower(), r["path"]))
    elif sort == "largest":
        rows.sort(key=lambda r: (-r["count"], r["name"].lower()))
    else:
        rows.sort(key=lambda r: (-(r["used"] or 0), r["name"].lower()))
    return {"total": len(rows), "offset": offset, "limit": limit, "sort": sort, "query": query,
            "everywhere": everywhere, "projects": rows[offset:offset + limit]}


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    q = query if isinstance(query, dict) else {}
    arg = lambda k, d="": str((q.get(k) or [d])[0] or d)
    if path == "/api/memory/projects":
        try:
            off, lim = int(arg("offset", "0")), int(arg("limit", str(PAGE)))
        except ValueError:
            handler._json(400, {"error": "Give the page as whole numbers."})
            return True
        handler._json(200, projects_page(handler.state, arg("q"), arg("sort", "recent"), off, lim))
        return True
    if path != "/api/memory":
        return False
    asked = arg("project")
    key = _project(handler.state, asked)
    if asked and not key:
        handler._json(404, {"error": "Haskap knows no such project."})
        return True
    handler._json(200, page(handler.state, key))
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
        # The setting for new projects never changes a project already listed: each keeps
        # the one it has (Everywhere too).
        keep = ([*known(handler.state), memory.EVERYWHERE]
                if isinstance(body.get("default_on"), bool) else ())
        out = ms.save(default_on=body.get("default_on"), project=project, on=body.get("on"),
                      guests=body.get("guests"), kinds=body.get("kinds"), keep=keep)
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
    if path == "/api/memory/forget":
        if body.get("confirm") is not True:
            handler._json(400, {"error": "Confirm that memory is to be forgotten."})
            return True
        project = None
        if body.get("project"):
            project = _project(handler.state, str(body["project"]))
            if not project:
                handler._json(404, {"error": "Haskap knows no such project."})
                return True
        n = memory.forget(project)
        handler._json(200, {"ok": True, "forgotten": n, "at": time.time()})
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


__all__ = ("get", "known", "page", "post", "projects_page")
