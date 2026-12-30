# harness/ui/custom_entries_routes.py
# Purpose: The paths of the person's custom entries (harness.custom_entries): the Catalog's own
#   section, the one card of a conversation, making, checking, approving, sharing and removing one,
#   and opening its folder on this computer.
# Used by: harness.ui.server (GET and POST, after the owner's session and the same-site rule were
#   checked), harness/ui/page/custom_entries.js, tests/custom_entries/test_custom_entry_routes.py.
#
# An entry is always named by its folder's name (slug) or a received one's id: no request gives a
# path of an entry, and the folder that is opened is only ever Haskap's own answer to that name.
#
# GET  /api/custom-entries                      {"entries", "received", "place", "local"}
# GET  /api/custom-entries/chat/<conversation>  {"card": shown.card, or null}
# GET  /api/custom-entries/who                  who can make one, and on which connections
# GET  /api/custom-entries/trash                {"items"}
# GET  /api/custom-entries/e/<slug>/changes     {"text": what changed since it was approved}
# GET  /api/custom-entries/e/<slug>/outgoing    what sending it would send, and the crews to send to
# GET  /api/custom-entries/e/<slug>/file        the entry as one file
# POST /api/custom-entries/make                 starts the run that changes one, or that makes what a
#                                               conversation offers (harness.haskap_agents.saving.make)
# POST /api/custom-entries/chat/<conversation>/save  saves what the card offers, as the person chose
#                                               (harness.haskap_agents.saving.save)
# POST /api/custom-entries/not-now {offer}      the offer is not made again
# POST /api/custom-entries/import {data}        a file somebody sent (base64): kept, nothing of it run
# POST /api/custom-entries/open                 opens the folder that holds them, here only
# POST /api/custom-entries/received/<id>/approve {seen} | discard
# POST /api/custom-entries/trash/<slug>/restore | purge
# POST /api/custom-entries/e/<slug>/approve {seen}  the version shown; checked next when it was not
# POST /api/custom-entries/e/<slug>/check | open | remove {keep_folder} | share {crew}

from __future__ import annotations

import base64
import binascii
import re
import threading

from harness.ui.words import said_error_text, tr

ROOT = "/api/custom-entries"
_CONV = re.compile(r"^planner-[0-9a-f]{16}$")


# Returns: Whether ``path`` is one of these.
def ours(path: str) -> bool:
    return path == ROOT or path.startswith(ROOT + "/")


# Returns: The most a request to ``path`` may hold, in bytes (an import carries the file).
def limit_of(path: str, usual: int) -> int:
    from harness.custom_entries import archive

    return archive.MAX_ARCHIVE * 4 // 3 + 4096 if path == ROOT + "/import" else usual


# Returns: (status, payload) of a refusal ``exc`` in the person's language.
def _no(exc, status: int = 409) -> tuple[int, dict]:
    return status, {"error": said_error_text(exc)}


# Answers GET ``path``. Returns: whether it was one of these.
def get(handler, path: str) -> bool:
    if not ours(path):
        return False
    from harness.custom_entries.refusals import CustomRefused

    parts = path[len(ROOT):].strip("/").split("/")
    try:
        if len(parts) == 3 and parts[0] == "e" and parts[2] == "file":
            from harness.custom_entries import sharing

            data, name = sharing.packed(parts[1])
            handler._download(data, name, "application/octet-stream")
            return True
        status, out = _read(handler, parts)
    except CustomRefused as exc:
        status, out = _no(exc)
    handler._json(status, out)
    return True


# Returns: (status, payload) of the read that ``parts`` (the path below ROOT) names.
def _read(handler, parts: list[str]) -> tuple[int, dict]:
    from harness.custom_entries import folder, making, sharing, shown, store

    state = handler.state
    if parts == [""]:
        _keep_current(state)
        return 200, {"entries": shown.rows(state), "received": shown.all_received(),
                     "place": str(folder.root()), "local": handler._is_local()}
    if parts == ["who"]:
        from harness.ui import host_runs

        agents = making.agents()
        return 200, {"agents": [{**a, "models": [
            {**m, "spends": host_runs.may_spend([m["ref"]])} for m in making.models_for(a["id"])]}
            for a in agents], "usual": making.usual(""), "max_usd": making.usual_usd(state)}
    if parts == ["trash"]:
        return 200, {"items": store.trashed()}
    if len(parts) == 2 and parts[0] == "chat":
        from harness.haskap_agents import conversation, planner

        if not _CONV.match(parts[1]):
            return 404, {"error": tr("There is no such conversation with Haskap.")}
        try:
            v = planner.get(parts[1])
        except conversation.AgentError:
            return 404, {"error": tr("There is no such conversation with Haskap.")}
        _keep_current(state)
        got = shown.card(state, v)
        if got is not None and got["kind"] in ("offer", "save", "make", "failed"):
            # (On the conversation's own model, unless they choose another.)
            got["model"] = str(v.get("connection") or "")
        return 200, {"card": got, "local": handler._is_local()}
    if len(parts) == 3 and parts[0] == "e" and parts[2] == "changes":
        return 200, {"text": store.diff_text(parts[1]),
                     "changes": store.difference(store.view(parts[1]))}
    if len(parts) == 3 and parts[0] == "e" and parts[2] == "outgoing":
        return 200, {**sharing.outgoing(parts[1]), "crews": _crews()}
    return 404, {"error": "no such endpoint"}


# Has every entry the person edited or whose accounts were connected since checked by itself
#   (making.keep_current), beside the answer.
def _keep_current(state) -> None:
    from harness.custom_entries import folder, making

    if folder.slugs():
        threading.Thread(target=making.keep_current, args=(state,), daemon=True,
                         name="custom-entries-current").start()


# Returns: The open crews this Haskap is in with someone else: [{"id", "name", "people"}].
def _crews() -> list[dict]:
    from harness.crews import node as node_mod
    from harness.crews import store

    ok, _why = store.available()
    node = node_mod.current() if ok else None
    if node is None:
        return []
    out = []
    for c in node.crews():
        others = [m["name"] for m in c.get("members") or [] if m.get("id") != c.get("you")]
        if c.get("state") == "open" and others:
            out.append({"id": c["id"], "name": c.get("name") or "", "people": others})
    return out


# Answers POST ``path`` with ``body``. Returns: whether it was one of these.
def post(handler, path: str, body: dict) -> bool:
    if not ours(path):
        return False
    from harness.crews.store import CrewsError
    from harness.crews.store import shown as crew_shown
    from harness.custom_entries.refusals import CustomRefused

    parts = path[len(ROOT):].strip("/").split("/")
    try:
        status, out = _write(handler, parts, body if isinstance(body, dict) else {})
    except CustomRefused as exc:
        status, out = _no(exc)
    except CrewsError as exc:
        status, out = 409, {"error": crew_shown(exc)}
    except OSError as exc:
        status, out = 500, {"error": tr("Its folder could not be written: {error}.",
                                        error=exc.strerror or type(exc).__name__)}
    handler._json(status, out)
    return True


# Returns: (status, payload) of the change that ``parts`` (the path below ROOT) names.
def _write(handler, parts: list[str], body: dict) -> tuple[int, dict]:
    from harness.custom_entries import folder, making, sharing, store

    state = handler.state
    if parts == ["make"]:
        cid = str(body.get("conversation") or "")
        if not body.get("offer"):
            return making.start(state, body)
        from harness.haskap_agents import conversation, saving

        try:
            return saving.make(state, cid if _CONV.match(cid) else "", body)
        except conversation.AgentError:
            return 404, {"error": tr("There is no such conversation with Haskap.")}
    if len(parts) == 3 and parts[0] == "chat" and parts[2] == "save":
        from harness.haskap_agents import conversation, saving

        if not _CONV.match(parts[1]):
            return 404, {"error": tr("There is no such conversation with Haskap.")}
        try:
            return saving.save(state, parts[1], body)
        except conversation.AgentError:
            return 404, {"error": tr("There is no such conversation with Haskap.")}
    if parts == ["not-now"]:
        store.decline(str(body.get("offer") or ""))
        return 200, {"ok": True}
    if parts == ["import"]:
        try:
            data = base64.b64decode(str(body.get("data") or ""), validate=True)
        except (binascii.Error, ValueError):
            return 400, {"error": tr("That file is not a custom entry.")}
        return 200, {"received": sharing.Received().take(data, "file")}
    if parts == ["open"]:
        return _open(handler, "")
    if len(parts) == 3 and parts[0] == "received":
        box = sharing.Received()
        if parts[2] == "discard":
            box.discard(parts[1])
            return 200, {"ok": True}
        if parts[2] == "approve":
            v = box.approve(parts[1], str(body.get("seen") or ""))
            return _checked_next(state, v.slug, body)
    if len(parts) == 3 and parts[0] == "trash":
        if parts[2] == "restore":
            return 200, {"ok": True, "slug": store.restore(parts[1])}
        if parts[2] == "purge":
            store.purge(parts[1])
            return 200, {"ok": True}
    if len(parts) != 3 or parts[0] != "e" or not folder.SLUG.match(parts[1]):
        return 404, {"error": "no such endpoint"}
    _e, slug, action = parts
    if action == "approve":
        ran = store.run_of(slug)
        v = store.approve(slug, str(body.get("seen") or ""))
        why = ""
        if ran.get("offer"):
            from harness.haskap_agents import saving

            why = saving.added(str(ran.get("conversation") or ""), ran["offer"], slug)
            store.decline(ran["offer"])            # (Made: not offered again.)
        return (200, {"ok": True, "slug": slug, "why": why}) if v.state == "ready" \
            else _checked_next(state, slug, body)
    if action == "check":
        return making.check(state, slug, body)
    if action == "open":
        return _open(handler, slug)
    if action == "remove":
        if making.live_run(state, slug):
            return 409, {"error": tr("It is being made or checked now. Stop that run first.")}
        return 200, {"ok": True, **store.remove(slug, body.get("keep_folder") is True)}
    if action == "share":
        from harness.crews import node as node_mod
        from harness.crews.store import CrewsError

        node = node_mod.current()
        if node is None:
            raise CrewsError("Crews is off on this Haskap.")
        return 200, {"ok": True, **node.entries.share(str(body.get("crew") or ""), slug)}
    return 404, {"error": "no such endpoint"}


# Starts the checks of entry ``slug``, just approved: it can be used once they pass.
# Returns: (status, payload): approved all the same when they could not start, with why.
def _checked_next(state, slug: str, body: dict) -> tuple[int, dict]:
    from harness.custom_entries import making

    _status, out = making.check(state, slug, body)
    return 200, {"ok": True, "slug": slug, "run_id": out.get("run_id") or "",
                 "why": out.get("error") or ""}


# Opens entry ``slug``'s folder ("" the folder that holds them all) in the file manager, for a
#   browser on this computer alone.
def _open(handler, slug: str) -> tuple[int, dict]:
    from harness.custom_entries import folder

    if not handler._is_local():
        return 403, {"error": tr("A folder can be opened only from the computer Haskap runs on.")}
    return 200, {"ok": True, "path": str(folder.open_in_file_manager(slug))}
