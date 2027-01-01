# harness/ui/entry_setup_routes.py
# Purpose: The API of an installed catalog entry's Setup (harness.entries.setup) for its page, the
#   one generic row Settings shows (the installed entries with something to set up, each linking
#   to its Setup), and Settings > Memory's entries' memory: its accounts (the Connect pop-up uses
#   harness.ui.entry_accounts_routes), its long-lived services (Haskap runs each on its own while
#   what it needs is there: harness.entries.services; the page shows where it is and what it
#   spent, with one Turn off or Turn on and its spending limit, and never starts a run itself),
#   what the home Haskap keeps for it holds (each thing by kind with a readable name, its text
#   for the page's viewer, Forget one at a time, and deleting the whole home), its Python extras
#   (an install shown inline: Haskap runs the setup step under every control of a run, never
#   shown as a run). No recent activity is kept or shown. An entry that is not installed has no Setup:
#   everything here answers 404 for it, and its stored data stays until the person deletes it.
# Used by: harness.ui.agents_routes (hands these paths here, after the owner's session and the
#   same-site rule were checked); harness/ui/page/entry_setup.js, page/catalog.js,
#   page/memory.js, index.html (the corner notifications); tests/entries/test_entry_setup.py,
#   tests/entries/test_entry_services.py, tests/ui/test_entry_setup_ui.py,
#   tests/ui/test_entry_service_ui.py, tests/ui/test_memory_ui.py.
#
# GET  /api/entry-setup                    {"entries": setup.installed_with_setup()}
# GET  /api/entry-memory[?entry=<id>]      {"entries": setup.memories()} (or that one entry's)
# GET  /api/entry-services?after=<time>    the services' notices since then (the notifications
#                                          record them: harness.ui.notifications_routes; services.notices)
# GET  /api/entries/<id>/setup             (every entry, installed or not)
#                                          {"setup": setup.setup_of(e), "services": [status],
#                                          "jobs": schedules.jobs_view (an entry with scheduled
#                                          jobs)}
# GET  /api/entries/<id>/home-file?path=   {"path", "text"}: one memory or skill file
# GET  /api/entries/<id>/kept-item?item=   {"item", "name", "text"}: one thing it keeps, as
#                                          Markdown
# GET  /api/entries/<id>/extras/<job>      where adding a Python extra stands (setup.extra_job)
# POST /api/entries/<id>/services/<point> {on} | {max_usd}   Turn off or on; its spending limit
# POST /api/entries/<id>/kept/forget {item}                  forgets one thing it keeps
# POST /api/entries/<id>/kept/use {item}                     lets it use one that waited for the
#                                          person's yes (its "use": setup.kept)
# POST /api/entries/<id>/jobs/<job> {on}                     one scheduled job off or on
# POST /api/entries/<id>/schedule-limit {max_usd}   its scheduled jobs' spending limit (across
#      their runs: harness.entries.schedules)
# POST /api/entries/<id>/licence/accept {sha256}  records that the person accepted the licence it
#      asks for before it is installed (the text the Setup showed, by its sha256; served before
#      it is installed too, as GET .../setup is for such an entry): 200 {"licence": status}, or
#      400 {"error"} for another text (harness.entries.licence_accept)
# POST /api/entries/<id>/optional/<set> {on, sha256}  turns on or off an optional download that
#      waits for the person's yes (its terms or its size, for the text the Setup showed, by its
#      sha256): 200 {"optional": its downloads after}, or 400 {"error"}
#      (harness.entries.optional_terms)
# GET  /api/entries/<id>/browser-signins  {"chosen", "profiles"}: the sign-ins chosen from a
#      browser on this computer for an entry that reads them (pack.browser_signins), and the
#      profiles of the browsers here; GET .../browser-signins/sites?browser=&profile= their
#      sites and cookie counts (never a cookie); POST .../browser-signins {browser, profile,
#      sites} or {forget: true} keeps or forgets the choice
# GET  /api/entries/<id>/desktop  {"desktop": what it offers on the person's own desktop and how that
#      stands (harness.entries.desktop_helpers.view), null for an entry without}; POST .../desktop
#      {row, on | choice | many | button} changes one: the same answer, or 400 {"error"}
# POST /api/entries/<id>/version {back: true} | {retry: true}  goes back to the version Haskap
#      ships, or installs a failed upgrade again (harness.entries.local_pins)
# POST /api/entries/<id>/home/delete {confirm: true}       deletes everything its home holds
# POST /api/entries/<id>/cache/clear {confirm: true}       empties the model cache it keeps
#      between runs (harness.entries.entry_cache): 200 {"cache": its view after, with "freed"},
#      409 {"error"} while a run of it uses it
# POST /api/entries/<id>/extras {request, model?}  checks a Python extra against its own lock,
#      then Haskap runs its extras step, which installs it in its jail (202 {"job", "packages",
#      "source"}, or 400 {"error": why it was refused})

from __future__ import annotations

import re
from urllib.parse import unquote

from harness.ui.words import said_error_text, tr

_ENTRY = re.compile(r"^/api/entries/([a-z0-9][a-z0-9-]{1,62})/(setup|home-file|kept-item|"
                    r"browser-signins/sites|browser-signins|version|desktop|"
                    r"kept/forget|kept/use|home/delete|cache/clear|extras|licence/accept|schedule-limit|"
                    r"extras/([A-Za-z0-9][A-Za-z0-9_.-]{0,127})|"
                    r"services/([a-z0-9][a-z0-9-]{0,40})()|"  # (an empty group: keeps the numbers)
                    r"jobs/([^/]{1,6000})|"  # (its name as the program gave it, any letters, URL-encoded)
                    r"optional/([a-z0-9][a-z0-9_-]{0,63}))$")
# What an entry's Setup serves before it is installed: the licence it asks to be accepted first.
_BEFORE_INSTALL = ("setup", "licence/accept")
_GETS = ("setup", "home-file", "kept-item", "browser-signins", "browser-signins/sites", "desktop")


def _entry(handler, entry_id: str, part: str = ""):
    from harness.entries import registry, setup

    e = registry.get(entry_id)
    from harness.entries import licence_accept

    # Its Setup is read on every entry, installed or not (what can be said before it is
    # installed: its needs, its size); accepting a licence only where it asks for one.
    if e is not None and part == "setup":
        return e
    if e is not None and part in _BEFORE_INSTALL \
            and licence_accept.holder(e).manifest.install.accept is not None:
        return e
    if e is None or not setup._installed(e):
        handler._json(404, {"error": tr("It is not installed here.")})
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


def _point(e, point: str):
    return next((p for p in e.manifest.entry_points if p.id == point
                 and getattr(p, "service", False)), None)


# Returns: Error ``exc`` as the page shows it: one kept as a saying (harness.entries.setup
#   .SetupRefused) in the person's language as it is; any other as a sentence (its first letter
#   capital, one full stop).
def _sentence(exc: Exception) -> str:
    if isinstance(getattr(exc, "say", None), dict):
        return said_error_text(exc)
    text = str(exc).strip()
    return (text[:1].upper() + text[1:]).rstrip(".") + "."


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    from harness.entries import services, setup

    if path == "/api/entry-setup":
        from harness.runtime import once

        # (Every entry asks the same of this computer: it is asked once for this answer.)
        with once.answer():
            entries = setup.installed_with_setup()
        handler._json(200, {"entries": entries})
        return True
    if path == "/api/entry-memory":
        one = (query.get("entry") or [""])[0]
        if one:
            from harness.entries import registry

            e = registry.get(one)
            if e is None or not e.manifest.sandbox.home or not setup._installed(e):
                handler._json(404, {"error": tr("It is not installed here.")})
                return True
            handler._json(200, {"entries": [setup.kept(e)]})
            return True
        handler._json(200, {"entries": setup.memories()})
        return True
    if path == "/api/entry-services":
        try:
            after = float((query.get("after") or ["0"])[0] or 0)
        except ValueError:
            after = 0.0
        handler._json(200, services.notices(after))
        return True
    m = _ENTRY.match(path)
    if not m:
        return False
    part = m.group(2)
    if not (part in _GETS or m.group(3)):
        return False
    e = _entry(handler, m.group(1), part)
    if e is None:
        return True
    if part == "setup":
        from harness.entries import schedules

        s = setup.setup_of(e)
        out = {"setup": s, "services": []}
        if s and s.get("installed"):
            out["services"] = [services.status(handler.state, e, p)
                               for p in e.manifest.entry_points if getattr(p, "service", False)]
            if any(getattr(p, "scheduled", False) for p in e.manifest.entry_points):
                out["jobs"] = schedules.jobs_view(handler.state, e)
        handler._json(200, out)
        return True
    if part == "desktop":
        from harness.entries import desktop_helpers

        handler._json(200, {"desktop": desktop_helpers.view(e)})
        return True
    if part.startswith("browser-signins"):
        return _signins_get(handler, e, part, query)
    if part == "kept-item":
        item = (query.get("item") or [""])[0]
        try:
            name, text = setup.item_text(e, item)
        except (ValueError, OSError) as exc:
            handler._json(404, {"error": _sentence(exc)})
            return True
        handler._json(200, {"item": item, "name": name, "text": text})
        return True
    if m.group(3):
        try:
            handler._json(200, setup.extra_job(handler.state, e, m.group(3)))
        except ValueError as exc:
            handler._json(404, {"error": _sentence(exc)})
        return True
    rel = (query.get("path") or [""])[0]
    try:
        handler._json(200, {"path": rel, "text": setup.home_file(e, rel)})
    except ValueError as exc:
        handler._json(404, {"error": said_error_text(exc)})
    return True


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    m = _ENTRY.match(path)
    if m and m.group(2) == "version":
        e = _entry(handler, m.group(1), m.group(2))
        if e is not None:
            _version_post(handler, e, body if isinstance(body, dict) else {})
        return True
    if m and m.group(2) == "browser-signins":
        e = _entry(handler, m.group(1), m.group(2))
        if e is not None:
            _signins_post(handler, e, body if isinstance(body, dict) else {})
        return True
    if m and m.group(2) == "desktop":
        from harness.entries import desktop_helpers

        e = _entry(handler, m.group(1), m.group(2))
        if e is not None:
            try:
                handler._json(200, {"desktop": desktop_helpers.take(
                    handler.state, e, body if isinstance(body, dict) else {})})
            except (ValueError, OSError) as exc:
                handler._json(400, {"error": _sentence(exc)})
        return True
    if not m or m.group(2) in _GETS or m.group(3):
        return False
    if m.group(6) is not None or m.group(2) == "schedule-limit":
        return _post_jobs(handler, m, body if isinstance(body, dict) else {})
    from harness.entries import schedules, services, setup
    from harness.ui import host_runs

    body = body if isinstance(body, dict) else {}
    e = _entry(handler, m.group(1), m.group(2))
    if e is None:
        return True
    part = m.group(2)
    if m.group(7) is not None:
        # The person's Turn on or Turn off of an optional download that waits for their yes,
        # for the text the Setup showed them (its sha256).
        try:
            got = setup.answer_optional(e, m.group(7), body.get("on") is True,
                                        str(body.get("sha256") or ""))
        except ValueError as exc:
            handler._json(400, {"error": said_error_text(exc)})
            return True
        handler._json(200, {"optional": got})
        return True
    if part == "licence/accept":
        # The person's Accept: only the text the Setup showed them (its sha256), and only the
        # one pinned now.
        try:
            got = setup.accept_licence(e, str(body.get("sha256") or ""))
        except ValueError as exc:
            handler._json(400, {"error": said_error_text(exc)})
            return True
        handler._json(200, {"licence": got})
        return True
    running = part in ("home/delete", "kept/forget", "kept/use", "cache/clear") \
        and _any_running(handler.state, e.id)
    if part == "cache/clear":
        # Its model cache emptied (harness.entries.entry_cache), never while a run of it uses it.
        if body.get("confirm") is not True:
            handler._json(400, {"error": tr("Confirm clearing its model cache.")})
            return True
        try:
            handler._json(200, {"cache": setup.clear_cache(e, running=running)})
        except ValueError as exc:
            handler._json(409, {"error": _sentence(exc)})
        return True
    if part == "home/delete":
        if body.get("confirm") is not True:
            handler._json(400, {"error": tr("Confirm deleting what it keeps.")})
            return True
        try:
            handler._json(200, {"deleted": setup.delete_home(e, running=running)})
        except ValueError as exc:
            handler._json(409, {"error": _sentence(exc)})
        return True
    if part == "kept/forget":
        try:
            name = setup.forget_item(e, str(body.get("item") or ""), running=running)
        except (ValueError, OSError) as exc:
            handler._json(409, {"error": _sentence(exc)})
            return True
        handler._json(200, {"ok": True, "name": name})
        return True
    if part == "kept/use":
        try:
            name = setup.use_item(e, str(body.get("item") or ""), running=running)
        except (ValueError, OSError) as exc:
            handler._json(409, {"error": _sentence(exc)})
            return True
        handler._json(200, {"ok": True, "name": name})
        return True
    if part == "extras":
        request = str(body.get("request") or "")
        try:
            plan = setup.add_extra(e, request)
        except ValueError as exc:
            handler._json(400, {"error": said_error_text(exc)})
            return True
        model = str(body.get("model") or "") or schedules._model_for(handler.state, e.id)
        if not model:
            handler._json(409, {"error": tr("None of your connections can run it now: connect "
                                            "one in Settings, Models.")})
            return True
        status, got = host_runs.start(handler.state, e.id, {
            "entry_point": setup.EXTRAS_POINT, "task": request, "model": model,
            "works_on": "nothing", "purpose": "setup",
            "request_id": str(body.get("request_id") or "")})
        if status >= 300:
            handler._json(status, got)
            return True
        handler._json(202, {"job": got["run_id"], **plan})
        return True
    p = _point(e, m.group(4) or "")
    if p is None:
        handler._json(404, {"error": tr("{name} has no service called {service}.",
                                        name=e.manifest.name, service=repr(m.group(4)))})
        return True
    if "on" in body and not isinstance(body["on"], bool):
        handler._json(400, {"error": tr("Say whether it is on or off.")})
        return True
    if "on" not in body and "max_usd" not in body:
        handler._json(400, {"error": tr("Say what to change: on, or the spending limit.")})
        return True
    try:
        if "on" in body:
            st = services.turn(handler.state, e, p, body["on"])
        else:
            st = services.set_limit(handler.state, e, p, body["max_usd"])
    except ValueError as exc:
        handler._json(400, {"error": _sentence(exc)})
        return True
    handler._json(200, {"service": st})
    return True


# Answers POST .../jobs/<job> {on} (one scheduled job off or on) and .../schedule-limit
# {max_usd} (its scheduled jobs' spending limit, across their runs). Returns: True.
def _post_jobs(handler, m, body: dict) -> bool:
    from harness.entries import schedules, services

    e = _entry(handler, m.group(1), m.group(2))
    if e is None:
        return True
    point = next((p for p in e.manifest.entry_points if getattr(p, "scheduled", False)), None)
    if point is None:
        handler._json(404, {"error": tr("{name} keeps no scheduled jobs.",
                                        name=e.manifest.name)})
        return True
    if m.group(6) is not None and not isinstance(body.get("on"), bool):
        handler._json(404, {"error": tr("Say whether the job is on or off.")})
        return True
    try:
        if m.group(6) is not None:
            schedules.turn_job(e, unquote(m.group(6)), body["on"], str(body.get("seen") or "")[:200])
        else:
            services.save_choice(e.id, point.id, max_usd=body.get("max_usd"))
    except ValueError as exc:
        # (With the jobs as they are now: one that changed again is read again.)
        handler._json(400 if m.group(6) is None else 404, {
            "error": _sentence(exc), **({} if m.group(6) is None else {"jobs": schedules.jobs_view(handler.state, e)})})
        return True
    handler._json(200, {"jobs": schedules.jobs_view(handler.state, e)})
    return True


# Returns: Whether any run of entry ``entry_id`` is running now.
def _any_running(state, entry_id: str) -> bool:
    from pathlib import Path

    from harness.host import runs
    from harness.ui import host_runs

    try:
        listed = runs.list_runs(host_runs.root_of(state))[:200]
    except Exception:  # noqa: BLE001 - no runs folder yet: nothing runs
        return False
    for r in listed:
        if r.get("state") == "running" and host_runs._entry_node(host_runs._read(
                Path(r["folder"]) / "host" / "workflow.json")).get("entry") == entry_id:
            return True
    return False


# The sign-ins of sites the person chooses from a browser on this computer, for an entry that
# reads them (manifest pack.browser_signins: gstack's setup-browser-cookies; its adapter's
# browser_signins.py). Nothing of a cookie but its site and their count is ever sent to the page.
def _signins_of(handler, e):
    from harness.entries import setup

    if e.manifest.pack is None or not e.manifest.pack.browser_signins:
        handler._json(404, {"error": tr("It takes no sign-ins from your browser.")})
        return None
    return setup.signins_module(e)


# GET .../browser-signins: {"chosen", "profiles": [{"browser", "profile", "label"}]};
# GET .../browser-signins/sites?browser=&profile=: {"sites": [{"site", "cookies"}]}.
def _signins_get(handler, e, part: str, query: dict) -> bool:
    mod = _signins_of(handler, e)
    if mod is None:
        return True
    if part == "browser-signins":
        handler._json(200, {"chosen": mod.chosen(e.id), "profiles": mod.profiles()})
        return True
    try:
        got = mod.sites((query.get("browser") or [""])[0], (query.get("profile") or [""])[0])
    except ValueError:
        handler._json(404, {"error": tr("That browser profile's cookies could not be read.")})
        return True
    handler._json(200, {"sites": got})
    return True


# POST .../browser-signins {browser, profile, sites}: keeps the choice, 200 {"chosen",
# "readable", "cookies", "problem"}; {forget: true}: 200 {"chosen": null}; 400 {"error"}.
def _signins_post(handler, e, body: dict) -> None:
    mod = _signins_of(handler, e)
    if mod is None:
        return
    if body.get("forget") is True:
        mod.forget(e.id)
        handler._json(200, {"chosen": None})
        return
    picked = body.get("sites")
    if not isinstance(picked, list) or not picked:
        handler._json(400, {"error": tr("Choose at least one site.")})
        return
    try:
        got = mod.choose(e.id, str(body.get("browser") or ""), str(body.get("profile") or ""),
                         [str(s) for s in picked])
    except ValueError:
        handler._json(400, {"error": tr("That browser profile does not have cookies for every "
                                        "site chosen.")})
        return
    handler._json(200, {"chosen": {k: got[k] for k in ("browser", "profile", "label", "sites")},
                        "readable": got["readable"], "cookies": got["cookies"],
                        "problem": got["problem"]})


# POST .../version {back: true}: goes back to the version this Haskap ships (an upgrade the
# person approved, harness.entries.local_pins, forgotten); {retry: true}: installs a failed or
# stopped upgrade again. 200 {"version": its view after}; 400/409 {"error"}.
def _version_post(handler, e, body: dict) -> None:
    from harness.entries import local_pins, registry

    if not local_pins.upgradable(e):
        handler._json(400, {"error": tr("It cannot be upgraded here.")})
        return
    try:
        if body.get("back") is True:
            local_pins.forget(e.id)
        elif body.get("retry") is True:
            rec = local_pins.read(e.id)
            if rec is None or rec.get("state") not in ("approved", "failed", "installing"):
                handler._json(400, {"error": tr("It has no upgrade to install.")})
                return
            if not local_pins._locked(e.id):
                local_pins.write(e.id, {**rec, "state": "approved", "error": ""})
                local_pins.start(e.id)
        else:
            handler._json(400, {"error": tr("It cannot be upgraded here.")})
            return
    except ValueError:
        handler._json(409, {"error": tr("Its upgrade is being installed; wait until it finishes.")})
        return
    handler._json(200, {"version": local_pins.view(registry.get(e.id) or e)})
