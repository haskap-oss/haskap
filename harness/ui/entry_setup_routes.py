# harness/ui/entry_setup_routes.py
# Purpose: The API of an installed catalog entry's Setup (harness.entries.setup) for its page, the
#   one generic row Settings shows (the installed entries with something to set up, each linking
#   to its Setup), and Settings > Memory's entries' memory: its accounts (the Connect pop-up uses
#   harness.ui.entry_accounts_routes), its long-lived services with Start and Stop (a run of the
#   service entry point, under every control of a run; Stop is the run's own), what the home
#   Haskap keeps for it holds (memory and skill files shown as Markdown, scheduled jobs, packages)
#   and deleting that home. An entry that is not installed has no Setup: everything here answers
#   404 for it, and its stored data stays until the person deletes it here.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/entry_accounts.js, page/catalog.js,
#   page/memory.js; tests/entries/test_entry_setup.py.
#
# GET  /api/entry-setup                    {"entries": setup.installed_with_setup()}
# GET  /api/entry-memory                   {"entries": setup.memories()}
# GET  /api/entries/<id>/setup             {"setup": setup.setup_of(e), "running": {service: run}}
# GET  /api/entries/<id>/home-file?path=   {"path", "text"}: one memory or skill file
# POST /api/entries/<id>/services/<point>/start {model?}   starts the service (202 {"run_id"})
# POST /api/entries/<id>/licence/accept {sha256}  records that the person accepted the licence it
#      asks for before it is installed (the text the Setup showed, by its sha256; served before
#      it is installed too, as GET .../setup is for such an entry): 200 {"licence": status}, or
#      400 {"error"} for another text (harness.entries.licence_accept)
# POST /api/entries/<id>/home/delete {confirm: true}       deletes everything its home holds
# POST /api/entries/<id>/extras {request, model?}  checks a Python extra against its own lock,
#      then starts the run of its extras entry point that installs it in its jail (202
#      {"run_id", "packages", "source"}, or 400 {"error": why it was refused})

from __future__ import annotations

import re

_ENTRY = re.compile(r"^/api/entries/([a-z0-9][a-z0-9-]{1,62})/(setup|home-file|home/delete|"
                    r"extras|licence/accept|services/([a-z0-9][a-z0-9-]{0,40})/start)$")
# What an entry's Setup serves before it is installed: the licence it asks to be accepted first.
_BEFORE_INSTALL = ("setup", "licence/accept")


def _entry(handler, entry_id: str, part: str = ""):
    from harness.entries import registry, setup

    e = registry.get(entry_id)
    if e is not None and part in _BEFORE_INSTALL and e.manifest.install.accept is not None:
        return e
    if e is None or not setup._installed(e):
        handler._json(404, {"error": "It is not installed here."})
        return None
    return e


# Returns: {service entry point id: its running run's id} for entry ``entry_id``.
def running_services(state, entry_id: str) -> dict[str, str]:
    from pathlib import Path

    from harness.host import runs
    from harness.ui import host_runs

    out: dict[str, str] = {}
    try:
        listed = runs.list_runs(host_runs.root_of(state))[:200]
    except Exception:  # noqa: BLE001 - no runs folder yet: nothing runs
        return out
    for r in listed:
        if r.get("state") != "running":
            continue
        node = host_runs._entry_node(host_runs._read(Path(r["folder"]) / "host" / "workflow.json"))
        if node.get("entry") == entry_id and node.get("entry_point"):
            out.setdefault(str(node["entry_point"]), str(r["run_id"]))
    return out


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    from harness.entries import setup

    if path == "/api/entry-setup":
        handler._json(200, {"entries": setup.installed_with_setup()})
        return True
    if path == "/api/entry-memory":
        handler._json(200, {"entries": setup.memories()})
        return True
    m = _ENTRY.match(path)
    if not m or m.group(2) not in ("setup", "home-file"):
        return False
    e = _entry(handler, m.group(1), m.group(2))
    if e is None:
        return True
    if m.group(2) == "setup":
        handler._json(200, {"setup": setup.setup_of(e),
                            "running": running_services(handler.state, e.id)})
        return True
    rel = (query.get("path") or [""])[0]
    try:
        handler._json(200, {"path": rel, "text": setup.home_file(e, rel)})
    except ValueError as exc:
        handler._json(404, {"error": str(exc)})
    return True


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    m = _ENTRY.match(path)
    if not m or m.group(2) in ("setup", "home-file"):
        return False
    from harness.entries import schedules, setup
    from harness.ui import host_runs

    e = _entry(handler, m.group(1), m.group(2))
    if e is None:
        return True
    if m.group(2) == "licence/accept":
        # The person's Accept: only the text the Setup showed them (its sha256), and only the
        # one pinned now.
        try:
            got = setup.accept_licence(e, str((body or {}).get("sha256") or "")
                                       if isinstance(body, dict) else "")
        except ValueError as exc:
            handler._json(400, {"error": str(exc)})
            return True
        handler._json(200, {"licence": got})
        return True
    if m.group(2) == "home/delete":
        if not (isinstance(body, dict) and body.get("confirm") is True):
            handler._json(400, {"error": "Confirm deleting what it keeps."})
            return True
        handler._json(200, {"deleted": setup.delete_home(e)})
        return True
    if m.group(2) == "extras":
        request = str((body or {}).get("request") or "") if isinstance(body, dict) else ""
        try:
            plan = setup.add_extra(e, request)
        except ValueError as exc:
            handler._json(400, {"error": str(exc)})
            return True
        model = str((body or {}).get("model") or "") or schedules._model_for(handler.state, e.id)
        if not model:
            handler._json(409, {"error": "None of your connections can run it now: connect one "
                                         "in Settings, Models."})
            return True
        status, got = host_runs.start(handler.state, e.id, {
            "entry_point": setup.EXTRAS_POINT, "task": request, "model": model,
            "works_on": "nothing", "request_id": str((body or {}).get("request_id") or "")})
        handler._json(status, {**got, **plan} if status < 300 else got)
        return True
    point = m.group(3)
    if not any(p.id == point and getattr(p, "service", False) for p in e.manifest.entry_points):
        handler._json(404, {"error": f"{e.manifest.name} has no service called {point!r}."})
        return True
    if point in running_services(handler.state, e.id):
        handler._json(409, {"error": "It is running already."})
        return True
    model = str((body or {}).get("model") or "") or schedules._model_for(handler.state, e.id)
    if not model:
        handler._json(409, {"error": "None of your connections can run it now: connect one in "
                                     "Settings, Models."})
        return True
    status, got = host_runs.start(handler.state, e.id, {
        "entry_point": point, "model": model, "works_on": "nothing",
        "request_id": str((body or {}).get("request_id") or "")})
    handler._json(status, got)
    return True
