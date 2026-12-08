# harness/ui/workspace_routes.py
# Purpose: The Workspace panel of a conversation with Haskap: what Haskap keeps in its own
#   workspace (harness.haskap_agents.workspace), each file with its name, kind, size and age,
#   opened in the page's own viewers, downloaded, or deleted by the person.
# Used by: harness.ui.server (Handler.do_GET and _do_post hand these paths here, after the
#   owner's session and the same-site rule were checked); harness/ui/page/workspace_panel.js.
#
# GET  /api/agents/c/<id>/workspace          {exists, files: [{path, name, folder, size,
#                                            modified, type, family, kind, origin, about,
#                                            viewer}], bytes, count, more, summary, in_trash}
# GET  /api/agents/c/<id>/workspace/file?path=<p>[&download=1]
#                                            the file's bytes: for the page's viewers (a fixed
#                                            content type by suffix, a policy under which nothing
#                                            in it runs), or to save (download); at most
#                                            result_view.MAX_BYTES
# GET  /api/agents/c/<id>/workspace/diff?action=<a...>
#                                            the whole diff of one write or edit Haskap made
#                                            there ({"diff": {path, status, added, removed, hunks,
#                                            cut}}: harness.haskap_agents.activity.diff_of); the
#                                            conversation's view carries only its start
# POST /api/agents/c/<id>/workspace/delete {path}
#                                            deleted (a file or a folder; never the workspace
#                                            itself); refused while the conversation is in Trash;
#                                            said as a quiet line in the chat
# A path is always one inside the workspace (harness.haskap_agents.workspace: links resolved and
# refused when they lead out); nothing here runs anything.

from __future__ import annotations

import re

from harness.ui.words import tr

_PATH = re.compile(r"^/api/agents/c/(planner-[0-9a-f]{16})/workspace(/file|/delete|/diff)?$")


def _trashed(handler, cid: str) -> bool:
    from harness.record import conversations

    try:
        return bool(conversations.get(handler.state.tickets_root, cid).get("trashed_at"))
    except Exception:  # noqa: BLE001 - not known: not in Trash
        return False


def _exists(cid: str) -> bool:
    from harness.haskap_agents import conversation

    return (conversation.store() / f"{cid}.json").is_file()


# Returns: The panel's view of conversation ``cid``'s workspace.
def view(handler, cid: str) -> dict:
    from harness.haskap_agents import workspace
    from harness.ui import result_view

    space = workspace.Workspace(cid)
    got = space.listing("", limit=2000)
    files = []
    for r in got["rows"]:
        if r["folder"]:
            continue
        row = dict(r)
        row["viewer"] = _viewer(r["name"])
        row["viewer_name"] = result_view.VIEWER_WORDS.get(row["viewer"], "File")
        files.append(row)
    files.sort(key=lambda r: -float(r.get("modified") or 0))
    return {"exists": space.exists(), "files": files, "bytes": got["bytes"],
            "count": got["files"], "more": got["more"], "summary": space.summary()["lines"],
            "in_trash": _trashed(handler, cid)}


# Returns: The page's viewer for a workspace file by its name (harness.ui.result_view's, with a
#   web page and a slide deck shown as text and a download: they open in a run's frame only).
def _viewer(name: str) -> str:
    from pathlib import Path

    from harness.ui import result_view

    v = result_view.viewer_of(Path(name), "")
    if v == "web":
        return "text"
    if v == "slides":
        return "download"
    if v == "model3d" and not name.lower().endswith((".glb", ".gltf")):
        return "download"
    if v == "download" and name.lower().endswith((".py", ".js", ".ts", ".sh", ".yaml", ".yml",
                                                  ".toml", ".ini", ".cfg", ".xml", ".tsv",
                                                  ".sql", ".tex", ".rst")):
        return "text"
    return v


def get(handler, path: str, query: dict) -> bool:
    m = _PATH.match(path)
    if not m:
        return False
    cid, what = m.group(1), m.group(2) or ""
    if what == "/delete":
        return False
    if not _exists(cid):
        handler._json(404, {"error": tr("There is no such conversation.")})
        return True
    if not what:
        handler._json(200, view(handler, cid))
        return True
    if what == "/diff":
        from harness.haskap_agents import activity

        got = activity.diff_of(cid, (query.get("action") or [""])[0])
        if got is None:
            handler._json(404, {"error": tr("That change is no longer kept.")})
        else:
            handler._json(200, {"diff": got})
        return True
    from harness.haskap_agents import workspace
    from harness.ui import result_view

    space = workspace.Workspace(cid)
    raw = (query.get("path") or [""])[0]
    try:
        rel, p = space.file(raw)
        with space._open(p) as f:
            data = f.read(result_view.MAX_BYTES + 1)
    except workspace.WorkspaceError as exc:
        handler._json(404, {"error": str(exc)})
        return True
    except OSError:
        handler._json(404, {"error": tr("That file could not be read.")})
        return True
    if len(data) > result_view.MAX_BYTES:
        handler._json(413, {"error": tr("This file is larger than Haskap shows on the page; "
                                        "Haskap can read it in parts.")})
        return True
    from pathlib import Path

    suffix = Path(rel).suffix.lower()
    ctype = result_view.SUFFIXES.get(suffix, ("", "application/octet-stream"))[1]
    if (query.get("download") or [""])[0] == "1":
        handler._download(data, Path(rel).name, ctype)
    else:
        handler._send(200, data, ctype, policy=result_view.FILE_POLICY)
    return True


def post(handler, path: str, body: dict) -> bool:
    m = _PATH.match(path)
    if not m or m.group(2) != "/delete":
        return False
    cid = m.group(1)
    if not _exists(cid):
        handler._json(404, {"error": tr("There is no such conversation.")})
        return True
    if _trashed(handler, cid):
        handler._json(409, {"error": tr("This conversation is in Trash. Restore it to change "
                                        "its workspace."), "kind": "trashed"})
        return True
    from harness.haskap_agents import workspace

    space = workspace.Workspace(cid)
    try:
        rel, n, freed = space.delete((body or {}).get("path"))
    except workspace.WorkspaceError as exc:
        handler._json(400, {"error": str(exc)})
        return True
    space.audit("person_delete", {"path": rel}, True, f"The person deleted {rel}.", 0.0)
    workspace.sync_ledger(cid)
    _say(cid, f"You deleted {rel} from Haskap's workspace" + (f" · {n} files" if n > 1 else ""))
    handler._json(200, {"deleted": rel, "files": n, "freed": freed, **view(handler, cid)})
    return True


# Says ``text`` as a quiet line in conversation ``cid`` (who: system, a workspace note).
def _say(cid: str, text: str) -> None:
    import contextlib

    from harness.haskap_agents import planner

    with contextlib.suppress(Exception):
        conv = planner._load(planner.Planner, cid)
        conv.add("system", text, workspace={"tool": "person_delete", "ok": True})
        conv.save()
