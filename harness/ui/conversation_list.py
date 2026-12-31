# harness/ui/conversation_list.py
# Purpose: Builds the sidebar's light list of conversations and Projects: titles, project membership, repository, relations, with automatic grouping on strong signals.
# Used by: harness.ui.server, harness.ui.run_naming (run_facts, ticket_headline),
#   harness.ui.conversation_care.
# Light by design: a conversation with Haskap is read from its record's project alone (never
# its messages), a run from the few audit records that say what it is (its start, its working
# copy's origin, a revision's parent), read once per run and then only as the run's log grows.
# A run's title is harness.ui.run_naming's. The strong signals for automatic grouping
# (harness.record.conversations.group): the GitHub repository of the checkout a
# conversation or run worked in (two clones of one repository are one project), else that
# explicitly chosen local folder; a revision or resumed run goes with the run it came from. A
# path whose repository cannot be told (gone, not a Haskap clone) is no signal: the
# conversation stays Ungrouped.

from __future__ import annotations

import json
import threading
from pathlib import Path

from harness.record import conversations as conv
from harness.ui.words import tr

# run dir -> (bytes read, facts, state): the audit log is read on from where the last read
# ended, so a growing log costs only its new lines.
_RUN_FACTS: dict[str, tuple[int, dict, dict]] = {}
# ticket path -> ((mtime_ns, size), headline).
_HEADLINES: dict[str, tuple[tuple[int, int], str]] = {}
_LOCK = threading.Lock()
_WANTED = ('"run_start"', '"working_copy"', '"revision_started"', '"control_reattached"',
           '"run_failed"', '"role_started"')


# Returns: What a run's audit log says it is: {"start" (bool), "objective", "ticket_path",
#   "resumed_from", "origin", "revision_of", "revision" (the
#   stored revision number, 0 when it revises nothing), "started", "copied" (its working copy
#   was recorded: the start checks before it passed), "reattached" (another
#   window took its running process over: control_reattached), "refused" (it refused to
#   start: a run_failed with outcome "refused" before any role started), "unsupported" (its run_start records another
#   schema_version: an unsupported development version made it)}, read once and then only as the log
#   grows; {} when there is no log.
def run_facts(run_dir: Path) -> dict:
    audit = Path(run_dir) / "audit.jsonl"
    try:
        size = audit.stat().st_size
    except OSError:
        return {}
    key = str(audit)
    with _LOCK:
        hit = _RUN_FACTS.get(key)
    if hit and hit[0] == size:
        return hit[1]
    if hit and hit[0] < size:
        offset, facts, seen = hit[0], dict(hit[1]), dict(hit[2])
    else:
        offset, seen = 0, {"failed_refused": False, "worked": False}
        facts = {"start": False, "objective": "",
                 "ticket_path": "", "resumed_from": "", "origin": "", "revision_of": "",
                 "revision": 0, "started": "", "copied": False, "reattached": False,
                 "refused": False, "unsupported": False}
    try:
        with open(audit, "rb") as fh:
            fh.seek(offset)
            data = fh.read(max(size - offset, 0))
    except OSError:
        return {}
    # Only whole lines: a line still being written is read next time.
    end = data.rfind(b"\n") + 1
    for raw in data[:end].splitlines():
        line = raw.decode("utf-8", errors="replace")
        if not any(w in line for w in _WANTED):
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        ev = e.get("event")
        if ev == "run_start" and not facts["start"]:
            from harness.record.events import SCHEMA

            facts.update(start=True, objective=str(e.get("objective") or ""),
                         unsupported="schema_version" in e
                         and e["schema_version"] != SCHEMA,
                         ticket_path=str(e.get("ticket_path") or ""),
                         resumed_from=str(e.get("resumed_from") or ""),
                         started=str(e.get("ts") or ""))
        elif ev == "working_copy" and not facts["copied"]:
            from harness.runtime.own_data import followed

            facts.update(copied=True, origin=followed(e.get("origin")) or "")
        elif ev == "revision_started" and not facts["revision_of"]:
            facts["revision_of"] = str(e.get("parent_run_id") or "")
            try:
                facts["revision"] = int(e.get("revision") or 0)
            except (TypeError, ValueError):
                facts["revision"] = 0
        elif ev == "control_reattached":
            facts["reattached"] = True
        elif ev == "run_failed":
            seen["failed_refused"] = e.get("outcome") == "refused"
        elif ev == "role_started":
            seen["worked"] = True
    facts["refused"] = seen["failed_refused"] and not seen["worked"]
    with _LOCK:
        _RUN_FACTS[key] = (offset + end, facts, seen)
    return facts


# Returns: The headline of the ticket at path (its H1, whole), cached by the
#   file's mtime and size; "" when it cannot be read.
def ticket_headline(path: str) -> str:
    from harness import paths as _paths

    if not path:
        return ""
    p = Path(_paths.recorded_file(path))
    try:
        st = p.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        with _LOCK:
            hit = _HEADLINES.get(str(p))
        if hit and hit[0] == stamp:
            return hit[1]
        with open(p, encoding="utf-8", errors="replace") as fh:
            first = fh.readline(400)
    except OSError:
        return ""
    # Whole: the title made from it (harness.ui.run_naming) is the one that is shortened.
    head = " ".join(first.lstrip("#").split()) if first.startswith("#") else ""
    with _LOCK:
        _HEADLINES[str(p)] = (stamp, head)
    return head


# Returns: The GitHub repository ("owner/name") of the checkout at path, or "": asked of git
#   once per path (state._origin), or read from a Haskap clone's place
#   (<clones>/<owner>/<name>) when the folder is gone.
def repo_of_path(state, path: str) -> str:
    if not path:
        return ""
    p = Path(path)
    if p.is_dir():
        return state._origin(str(p)).get("repo") or ""
    try:
        rel = p.relative_to(Path(state.clones_root))
    except ValueError:
        return ""
    return "/".join(rel.parts) if len(rel.parts) == 2 else ""


# Returns: The workspace grouping key for path: the resolved folder when it exists, else "".
def workspace_of(path: str) -> str:
    if not path:
        return ""
    p = Path(path)
    return str(p.resolve()) if p.is_dir() else ""


# Returns: The files listing reads, as (folder, which files under it): the store of titles and
#   projects with the journal of what was deleted, each run's log and each conversation's record.
def places(state) -> list[tuple[Path, str]]:
    from harness.haskap_agents import conversation
    from harness.record import conversation_trash

    root = Path(state.tickets_root)
    journal = conversation_trash.journal_path(root)
    return [(root, conv.STORE_NAME), (journal.parent, journal.name),
            (conversation.store(), "planner-*"),
            *((Path(d), "*/audit.jsonl") for _source, d in state.roots)]


# Builds the light conversation list and applies automatic grouping first.
# Returns: {"conversations": [{"id", "kind", "title", "auto_title", "title_source",
#   "project_id", "project_source", "pinned", "trashed_at", "last_activity", "activity",
#   "repo", "relations": [{"kind", "of", "title", "conversation"}], "related": [{"kind",
#   "id", "title", "relation"}]}], "projects": [project + {"members"}], "settings",
#   "problem"}.
# A run deleted permanently belongs to no list entry.
def listing(state) -> dict:
    from harness.record import conversation_trash, run_dirs
    from harness.ui import run_naming

    root = state.tickets_root
    runs: dict[str, dict] = {}
    for _source, d in run_dirs.run_dirs(state.roots):
        f = run_facts(d)
        if f.get("start"):
            runs[d.name] = f
    # Every run is its own entry (a run started from a terminal); one deleted permanently is
    # left out, never resurrected.
    gone = conversation_trash.deleted_ids(root)
    owner = {rid: rid for rid in runs if rid not in gone}

    found: list[dict] = []
    for rid, f in runs.items():
        if owner.get(rid) != rid:
            continue
        item = {"id": rid, "kind": "run", "repo": repo_of_path(state, f["origin"]),
                "workspace": workspace_of(f["origin"])}
        parent = f["revision_of"] or f["resumed_from"]
        if parent and owner.get(parent) and owner[parent] != rid:
            item.update(origin=owner[parent], relation="revision" if f["revision_of"]
                        else "resumed", of={"kind": "run", "id": parent})
        found.append(item)
    # A relation recorded earlier (harness.record.conversations.relate) whose original had no
    # project then: it follows the original once the original has one.
    before = conv.read_all(root)["conversations"]
    for item in found:
        rel = next(iter((before.get(item["id"]) or {}).get("relations") or []), None)
        if rel and not item.get("origin"):
            target = owner.get(rel["of"]["id"], "") if rel["of"]["kind"] == "run" \
                else rel["of"]["id"]
            if target and target != item["id"]:
                item.update(origin=target, relation=rel["kind"], of=rel["of"])
    # Conversations with Haskap are grouped by their project's folder too (each records the
    # repository it was started on); they are only placed here, the sidebar lists them itself.
    planners = _planner_found(state)
    try:
        conv.group(root, found + planners)
    except (conv.ConversationError, OSError):
        pass
    store = conv.read_all(root)
    recs = store["conversations"]

    autos = {rid: run_naming.task_title(f) for rid, f in runs.items() if owner.get(rid) == rid}
    title = run_naming.make_titler(recs, lambda cid: autos.get(cid, ""))

    rows = []
    incoming: dict[str, list] = {}
    for item in found:
        cid = item["id"]
        r = recs.get(cid) or conv._conversation(cid, {}, item["kind"])
        rels = []
        for x in r["relations"]:
            target = owner.get(x["of"]["id"], x["of"]["id"]) if x["of"]["kind"] == "run" \
                else x["of"]["id"]
            rels.append({**x, "conversation": target, "title": title(target)})
            incoming.setdefault(target, []).append({"kind": item["kind"], "id": cid,
                                                     "relation": x["kind"]})
        rows.append({**{k: v for k, v in r.items() if k != "signal"}, "kind": item["kind"],
                     "title": title(cid), "auto_title": autos.get(cid) or "",
                     "repo": item["repo"], "relations": rels,
                     "activity": max(r["last_activity"], runs[cid]["started"])})
    # Conversations with Haskap: their place (project, pin, Trash) for the sidebar, which lists
    # and titles them itself (a title here is only the person's own rename).
    for item in planners:
        cid = item["id"]
        r = recs.get(cid) or conv._conversation(cid, {}, "planner")
        rows.append({**{k: v for k, v in r.items() if k != "signal"}, "kind": "planner",
                     "title": r.get("title") or "", "auto_title": "", "repo": item["repo"],
                     "relations": [], "activity": r.get("last_activity") or ""})
    for row in rows:
        row["related"] = [{**x, "title": title(x["id"])} for x in incoming.get(row["id"], [])]
    members: dict[str, int] = {}
    for row in rows:
        if row["project_id"] and not row["trashed_at"]:
            members[row["project_id"]] = members.get(row["project_id"], 0) + 1
    projects = sorted(({**p, "members": members.get(pid, 0)}
                       for pid, p in store["projects"].items()),
                      key=lambda p: p["name"].lower())
    return {"conversations": rows, "projects": projects, "settings": store["settings"],
            "problem": store["problem"]}


# Answers POST /api/conversation/<cid>/rename {"title", "kind"}, /api/conversation/<cid>/move
#   {"project_id", "kind"}, /api/projects {"name"}, /api/project/<pid>/rename {"name"},
#   /api/project/<pid>/delete, /api/project/<pid>/collapse {"collapsed"},
#   /api/project/<pid>/context {"share_context"}, /api/conversation/<cid>/context
#   {"use_context", "kind"} and /api/projects/settings {"auto_group"}.
# Returns: (200, {"ok": True, ...the record or project}) ; (422, {"error"}) for a refusal;
#   None for a path that is not one of these.
def post(state, path: str, body: dict):
    root = state.tickets_root
    kind = body.get("kind") if body.get("kind") in conv.KINDS else "planner"
    try:
        if path.startswith("/api/conversation/") and path.endswith("/rename"):
            cid = path[len("/api/conversation/"):-len("/rename")]
            return 200, {"ok": True, "conversation": conv.set_title(
                root, cid, str(body.get("title") or ""), kind=kind)}
        if path.startswith("/api/conversation/") and path.endswith("/move"):
            cid = path[len("/api/conversation/"):-len("/move")]
            return 200, {"ok": True, "conversation": conv.set_project(
                root, cid, str(body.get("project_id") or ""), kind=kind)}
        if path.startswith("/api/conversation/") and path.endswith("/context"):
            cid = path[len("/api/conversation/"):-len("/context")]
            return 200, {"ok": True, "conversation": conv.set_use_context(
                root, cid, body.get("use_context"), kind=kind)}
        if path == "/api/projects":
            return 200, {"ok": True, "project": conv.create_project(root, body.get("name"))}
        if path == "/api/projects/settings":
            return 200, {"ok": True, "settings": conv.save_settings(
                root, auto_group=body.get("auto_group"))}
        if path.startswith("/api/project/"):
            pid, _, act = path[len("/api/project/"):].partition("/")
            if act == "rename":
                return 200, {"ok": True, "project": conv.rename_project(
                    root, pid, body.get("name"))}
            if act == "delete":
                return 200, {"ok": True, **conv.delete_project(root, pid)}
            if act == "collapse":
                return 200, {"ok": True, "project": conv.set_collapsed(
                    root, pid, body.get("collapsed") is True)}
            if act == "context":
                return 200, {"ok": True, "project": conv.set_sharing(
                    root, pid, body.get("share_context"))}
    except conv.ConversationError as exc:
        return 422, {"ok": False, "error": str(exc)}
    except OSError as exc:
        return 500, {"ok": False, "error": tr("The change could not be saved: {error}",
                                              error=exc.strerror or exc)}
    return None



# Returns: Every conversation with Haskap as automatic grouping and the sidebar read them:
#   {"id", "kind": "planner", "repo", "workspace"} from the project each was started on ("" for
#   one started with no project, which is then never placed automatically).
def _planner_found(state) -> list[dict]:
    from harness.haskap_agents import conversation

    out = []
    for f, doc in conversation.heads("planner"):
        path = str((doc.get("project") or {}).get("path") or "")
        out.append({"id": str(doc.get("id") or f.stem), "kind": "planner",
                    "repo": repo_of_path(state, path) if path else "",
                    "workspace": workspace_of(path) if path else ""})
    return out
