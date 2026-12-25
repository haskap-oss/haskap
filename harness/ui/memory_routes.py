# harness/ui/memory_routes.py
# Purpose: The API of project memory (harness.memory) for Settings, Memory: the settings
#   (Remember between runs, the projects left out, which kinds Haskap keeps and which of those
#   agents you invite get); every project Haskap knows (not only the window's: the projects
#   memory holds facts for, the ones left out, the window's own and the folders conversations
#   were started on), searched, sorted and given a page at a time, with the notes for every
#   project ("Everywhere"); one project's memory as its facts and as the files Settings shows
#   (facts.md, decisions.md, notes.md, built from the facts, read again from finished runs
#   first); and the person's own changes: add a note (to a project or for every project), edit,
#   delete, say an out-of-date fact still holds, forget a project or everything; and a
#   conversation with Haskap's "don't use memory" switch.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/memory.js and page/new_planner.js;
#   tests/memory, tests/ui/test_memory_ui.py, tests/ui/test_memory_page_ui.py.
#
# A project is named by its folder. Only a project Haskap knows (above) can be viewed or
# changed, so this API never reads an arbitrary folder.
#
# GET  /api/memory[?project=<path>|*]        settings and that project's facts and files
# GET  /api/memory/projects?q=&sort=&offset=&limit=   the projects, a page at a time
# POST /api/memory/settings {on, project + left_out, kinds, share, share_choice}   saves them
#      (share_choice "facts" or "all": a ready-made choice of what agents you invite get)
# POST /api/memory/facts {project, text, files}       adds a note of yours ("*": every project)
# POST /api/memory/facts/<id> {text}                                     edits a fact
# POST /api/memory/facts/<id>/delete                                     deletes it
# POST /api/memory/facts/<id>/confirm                                    "Still true"
# POST /api/memory/forget {project?, confirm: true}       forgets a project, or everything
# POST /api/memory/refused/forget {project, entry, model}  forgets that a model did not do an entry's
#      work in that project (harness.host.refusals), so planning no longer warns of it
# POST /api/agents/c/<planner id>/memory {use}           memory on or off in that conversation

from __future__ import annotations

import re
import time
from pathlib import Path

from harness.ui.words import tr

_FACT = re.compile(r"^/api/memory/facts/([0-9]{1,12})(?:/(delete|confirm))?$")
_CONV = re.compile(r"^/api/agents/c/(planner-[0-9a-f]{16})/memory$")
# A page of projects: 25 unless asked otherwise, never more than 200.
PAGE, MAX_PAGE = 25, 200
SORTS = ("recent", "name", "largest")
# How many names of the projects the notes for every project go to Settings shows.
GIVEN_NAMES = 6


# Returns: Every project Haskap knows, by key: {"project", "name", "used" (when it was last
#   used, a Unix time, 0 when not known)}: harness.memory.known_projects (the projects memory
#   has facts for, Everywhere among them, and the folders conversations were started on), the
#   ones left out, and the window's own.
def known(state) -> dict[str, dict]:
    from harness import memory
    from harness.memory import settings as ms
    from harness.ui import host_runs

    out = memory.known_projects()
    for key in ms.current()["left_out"]:
        out.setdefault(key, {"project": key, "name": memory.project_name(key), "used": 0.0})
    mine = host_runs._project(state)
    if mine:
        key = memory.project_key(mine["path"])
        row = out.setdefault(key, {"project": key, "name": "", "used": 0.0})
        row["name"] = str(mine["name"] or memory.project_name(key))[:120]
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


# Returns: The settings Settings, Memory shows: {"on", "kinds": [{"id", "name", "group",
#   "keep", "share"}], "share_choice" ("facts", "all" or "custom": computed from the ticks),
#   "problem"}.
def _settings() -> dict:
    from harness.memory import settings as ms
    from harness.memory.store import KINDS

    now = ms.current()
    return {"on": now["on"], "share_choice": ms.share_choice(now),
            "kinds": [{"id": k, "name": v[0], "group": v[1], "keep": now["kinds"][k],
                       "share": now["share"][k]} for k, v in KINDS.items()],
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
#   holds facts for, as before). Finished runs are read into the project's memory first.
def page(state, project: str) -> dict:
    from harness import memory
    from harness.memory import settings as ms
    from harness.ui import host_runs

    if project and project != memory.EVERYWHERE:
        memory.sync(project, host_runs.root_of(state))
    now = ms.current()
    v = memory.view(project)
    if v.get("project") and v["project"] != memory.EVERYWHERE:
        v["refused"] = _refused(v["project"])
        v["path"] = _shown(v["project"])
        v["used"] = (known(state).get(v["project"]) or {}).get("used") or None
    return {"settings": _settings(),
            "project": v,
            "projects": [{"project": p["project"], "name": memory.project_name(p["project"]),
                          "count": p["count"], "on": ms.is_on(p["project"], now)}
                         for p in memory.store().projects()]}


# Returns: The models that did not do a step in ``project``, newest first: [{"entry", "model", "words",
#   "at" (a Unix time)}] (harness.host.refusals: the planner warns of them until they are too old).
def _refused(project: str) -> list[dict]:
    from datetime import datetime

    from harness.entries import registry
    from harness.host import refusals
    from harness.ui.words import saying_text

    out = []
    for r in refusals.of_project(project):
        try:
            name = registry.get(r["entry"]).manifest.name
        except (AttributeError, ValueError):
            name = r["entry"]
        out.append({"entry": r["entry"], "model": r["model"],
                    "words": saying_text(refusals.did_say(r["kind"], r["model"], project=name, named=True)),
                    "at": datetime.fromisoformat(r["at"]).timestamp()})
    return out


# Returns: One project's row: {"project", "name", "path" (as shown; "" for Everywhere), "count",
#   "groups" ({"fact", "decision", "note"}: how many of each), "files": [{"name", "count"}],
#   "used", "on" (memory is given to it now), "left_out", "everywhere"}.
def _row(info: dict, kinds: dict, now: dict) -> dict:
    from harness import memory
    from harness.memory import settings as ms
    from harness.memory.store import KINDS

    key = info["project"]
    groups = {"fact": 0, "decision": 0, "note": 0}
    for kind, n in kinds.items():
        g = KINDS.get(kind, ("", "fact", ()))[1]
        groups[g] = groups.get(g, 0) + int(n)
    files = [{"name": name, "count": groups[group]} for name, group, _t, _l in memory.FILES
             if groups.get(group)]
    return {"project": key, "name": info["name"], "everywhere": key == memory.EVERYWHERE,
            "path": "" if key == memory.EVERYWHERE else _shown(key),
            "count": sum(groups.values()), "groups": groups, "files": files,
            "used": info["used"] or None, "on": ms.is_on(key, now),
            "left_out": key in now["left_out"]}


# Returns: A page of the projects: {"total" (matching), "offset", "limit", "sort", "query",
#   "everywhere" (its row, always given), "given" ({"total", "names"}: the projects the notes
#   for every project go to, every one not left out, the most recently used names first),
#   "memory_on", "projects": [rows]}. ``q`` matches a project's name, its folder or any of its
#   facts' text; ``sort`` is "recent" (last used first), "name" or "largest" (most facts first).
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
    rows.sort(key=lambda r: (-(r["used"] or 0), r["name"].lower()))
    given = [r["name"] for r in rows if not r["left_out"]]
    query = " ".join(str(q or "").split())[:200]
    if query:
        low, hits = query.casefold(), memory.store().matching(query)
        rows = [r for r in rows if low in r["name"].casefold() or low in r["path"].casefold()
                or r["project"] in hits]
    if sort == "name":
        rows.sort(key=lambda r: (r["name"].lower(), r["path"]))
    elif sort == "largest":
        rows.sort(key=lambda r: (-r["count"], r["name"].lower()))
    return {"total": len(rows), "offset": offset, "limit": limit, "sort": sort, "query": query,
            "everywhere": everywhere, "memory_on": now["on"],
            "given": {"total": len(given), "names": given[:GIVEN_NAMES]},
            "projects": rows[offset:offset + limit]}


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    q = query if isinstance(query, dict) else {}
    arg = lambda k, d="": str((q.get(k) or [d])[0] or d)
    if path == "/api/memory/projects":
        try:
            off, lim = int(arg("offset", "0")), int(arg("limit", str(PAGE)))
        except ValueError:
            handler._json(400, {"error": tr("Give the page as whole numbers.")})
            return True
        handler._json(200, projects_page(handler.state, arg("q"), arg("sort", "recent"), off, lim))
        return True
    if path != "/api/memory":
        return False
    asked = arg("project")
    key = _project(handler.state, asked)
    if asked and not key:
        handler._json(404, {"error": tr("Haskap knows no such project.")})
        return True
    handler._json(200, page(handler.state, key))
    return True


# Saves POST /api/memory/settings ``body``. Returns: (status, answer).
def _save_settings(state, body: dict) -> tuple[int, dict]:
    from harness.memory import settings as ms

    project = ""
    if body.get("project"):
        project = _project(state, str(body["project"]))
        if not project:
            return 400, {"ok": False, "error": tr("Choose a project first.")}
    share = body.get("share")
    choice = body.get("share_choice")
    if choice is not None:
        if choice not in ms.SHARE_CHOICES:
            return 400, {"ok": False, "error": tr("Choose one of the ready-made choices.")}
        share = ms.share_of(choice, ms.current()["kinds"])
    out = ms.save(on=body.get("on"), project=project, left_out=body.get("left_out"),
                  kinds=body.get("kinds"), share=share)
    if out["ok"]:
        out = {"ok": True, "settings": _settings()}
    return (200 if out["ok"] else 400), out


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    from harness import memory

    body = body if isinstance(body, dict) else {}
    m = _CONV.match(path)
    if m:
        from harness.haskap_agents import conversation, planner

        if not isinstance(body.get("use"), bool):
            handler._json(400, {"error": tr("Say whether to use memory.")})
            return True
        try:
            v = planner.set_memory(m.group(1), body["use"])
        except conversation.AgentError as exc:
            handler._json(404, {"error": str(exc)})
            return True
        handler._json(200, {"ok": True, "memory": v.get("memory") is not False})
        return True
    if path == "/api/memory/settings":
        handler._json(*_save_settings(handler.state, body))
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
            handler._json(400, {"error": tr("Confirm that memory is to be forgotten.")})
            return True
        project = None
        if body.get("project"):
            project = _project(handler.state, str(body["project"]))
            if not project:
                handler._json(404, {"error": tr("Haskap knows no such project.")})
                return True
        from harness.host import refusals

        n = memory.forget(project) + refusals.forget(project)
        handler._json(200, {"ok": True, "forgotten": n, "at": time.time()})
        return True
    if path == "/api/memory/refused/forget":
        from harness.host import refusals

        project = _project(handler.state, str(body.get("project") or ""))
        entry, model = str(body.get("entry") or ""), str(body.get("model") or "")
        if not project or not entry or not model or not refusals.forget(project, entry, model):
            handler._json(404, {"error": tr("Haskap does not remember that any more.")})
            return True
        handler._json(200, {"ok": True})
        return True
    m = _FACT.match(path)
    if not m:
        return False
    fid, action = int(m.group(1)), m.group(2)
    try:
        if action == "delete":
            if not memory.delete(fid):
                handler._json(404, {"error": tr("There is no such fact.")})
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
