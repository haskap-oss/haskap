# harness/ui/conversation_list.py
# Purpose: Builds the sidebar's light list of conversations and Projects: titles, project membership, repository, relations, with automatic grouping on strong signals.
# Used by: harness.ui.server, harness.ui.run_naming (run_facts, ticket_headline, session_heads).
# Light by design: a conversation is read from its session file's header line alone (never
# its messages), a run from the few audit records that say what it is (its start, its
# conversation, its working copy's origin, a revision's parent), read once per run and then
# only as the run's log grows. Titles and a run's conversation are harness.ui.run_naming's. The strong signals for automatic grouping
# (harness.decide.conversations.group): the GitHub repository of the checkout a
# conversation or run worked in (two clones of one repository are one project), else that
# explicitly chosen local folder; a revision, resumed run or clarification goes with the
# conversation it came from. A path whose repository cannot be told (gone, not a Haskap
# clone) is no signal: the conversation stays Ungrouped.

from __future__ import annotations

import json
import threading
from pathlib import Path

from harness.decide import conversations as conv
from harness.ui.words import tr

# run dir -> (bytes read, facts, state): the audit log is read on from where the last read
# ended, so a growing log costs only its new lines.
_RUN_FACTS: dict[str, tuple[int, dict, dict]] = {}
# ticket path -> ((mtime_ns, size), headline).
_HEADLINES: dict[str, tuple[tuple[int, int], str]] = {}
_LOCK = threading.Lock()
_WANTED = ('"run_start"', '"spec_start"', '"spec_session_linked"', '"working_copy"',
           '"revision_started"', '"control_reattached"', '"run_failed"', '"role_started"')


# Returns: What a run's audit log says it is: {"start" (bool), "spec_turn_of", "session_id",
#   "objective", "ticket_path", "resumed_from", "origin", "revision_of", "revision" (the
#   stored revision number, 0 when it revises nothing), "started", "copied" (its working copy
#   was recorded: the start checks before it passed), "reattached" (another
#   window took its running process over: control_reattached), "refused" (it refused to
#   start: harness.record.lineage.refused_to_start), "unsupported" (its run_start records another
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
    if hit and (hit[0] == size or hit[2].get("spec")):
        return hit[1]
    if hit and hit[0] < size:
        offset, facts, seen = hit[0], dict(hit[1]), dict(hit[2])
    else:
        offset, seen = 0, {"failed_refused": False, "worked": False, "spec": False}
        facts = {"start": False, "spec_turn_of": "", "session_id": "", "objective": "",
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
        if ev == "spec_start" and not facts["start"]:
            facts.update(start=True, spec_turn_of=str(e.get("session_id") or "-"))
            seen["spec"] = True
            break
        if ev == "run_start" and not facts["start"]:
            from harness.record.events import SCHEMA

            facts.update(start=True, objective=str(e.get("objective") or ""),
                         unsupported="schema_version" in e
                         and e["schema_version"] != SCHEMA,
                         ticket_path=str(e.get("ticket_path") or ""),
                         resumed_from=str(e.get("resumed_from") or ""),
                         started=str(e.get("ts") or ""))
        elif ev == "spec_session_linked" and not facts["session_id"]:
            facts["session_id"] = str(e.get("session_id") or "")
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
        _RUN_FACTS[key] = (offset + end if not seen["spec"] else size, facts, seen)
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


# Returns: Every session's header line (status and fields, never its messages) by id;
#   one with the earlier Designer, and one that cannot be read, is left out here (the conversation list says it is unreadable).
def session_heads(tickets_root: Path) -> dict[str, dict]:
    from harness.decide import spec_session

    out: dict[str, dict] = {}
    try:
        files = sorted(spec_session.sessions_root(tickets_root).glob("*.jsonl"))
    except OSError:
        return out
    for f in files:
        try:
            head = spec_session.header(tickets_root, f.stem)
        except (spec_session.SessionError, OSError):
            continue
        if head.get("designer"):
            continue        # the earlier Designer's: old records get no viewer
        out[f.stem] = head
    return out


# Builds the light conversation list and applies automatic grouping first.
# Returns: {"conversations": [{"id", "kind", "title", "auto_title", "title_source",
#   "project_id", "project_source", "pinned", "trashed_at", "last_activity", "activity",
#   "repo", "relations": [{"kind", "of", "title", "conversation"}], "nested_in" (for a
#   clarification, the conversation it is about; else ""), "related": [{"kind",
#   "id", "title", "relation"}]}], "projects": [project + {"members"}], "settings",
#   "problem", "hidden_sessions" (conversations in Trash or deleted permanently, whose runs the
#   list does not show: harness.decide.conversation_trash.hidden_sessions), "hidden_runs" (the
#   runs the Trash journal recorded for them: conversation_trash.hidden_runs)}.
# The runs of a conversation deleted permanently belong to no list entry.
def listing(state) -> dict:
    from harness.record import run_dirs

    root = state.tickets_root
    heads = session_heads(root)
    runs: dict[str, dict] = {}
    for _source, d in run_dirs.run_dirs(state.roots):
        f = run_facts(d)
        if f.get("start"):
            runs[d.name] = f
    # The conversation a run belongs to (harness.ui.run_naming: its session, the conversation
    # of the run it revises or continues, or the one whose ticket a run refused at its start
    # names) when that session exists, else itself (a spec turn's record belongs to no list).
    from harness.decide import conversation_trash
    from harness.ui import run_naming

    gone = conversation_trash.deleted_ids(root)
    names = run_naming.name_runs(runs, heads)
    owner: dict[str, str] = {}
    for rid, f in runs.items():
        cid = (names.get(rid) or {}).get("conversation_id") or ""
        if f["spec_turn_of"] or f["session_id"] in gone or (cid and cid in gone):
            continue
        owner[rid] = cid if cid in heads else rid

    found: list[dict] = []
    for sid, h in heads.items():
        path = str(h.get("repo_path") or "")
        item = {"id": sid, "kind": "session", "repo": repo_of_path(state, path),
                "workspace": workspace_of(path)}
        cl = h.get("clarification") if isinstance(h.get("clarification"), dict) else {}
        of_run = str(cl.get("run_id") or "")
        if of_run and of_run in owner and owner[of_run] != sid:
            item.update(origin=owner[of_run], relation="clarification",
                        of={"kind": "run", "id": of_run})
        found.append(item)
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
    # A relation recorded earlier (harness.decide.conversations.relate) whose original had no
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

    autos: dict[str, str] = {sid: run_naming.session_auto(h) for sid, h in heads.items()}
    for rid, f in runs.items():
        if owner.get(rid) == rid:
            autos[rid] = run_naming.task_title(f)
    title = run_naming.make_titler(recs, lambda cid: autos.get(cid, ""),
                                   lambda rid: owner.get(rid, ""))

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
        if item["kind"] == "session":
            h = heads[cid]
            activity = str(h.get("updated") or h.get("created") or "")
        else:
            activity = runs[cid]["started"]
        rows.append({**{k: v for k, v in r.items() if k != "signal"}, "kind": item["kind"],
                     "title": title(cid), "auto_title": autos.get(cid) or "",
                     "repo": item["repo"], "relations": rels,
                     # A clarification is listed under the conversation it is about.
                     "nested_in": next((x["conversation"] for x in rels
                                        if x["kind"] == "clarification"
                                        and x["conversation"] != cid), ""),
                     "activity": max(r["last_activity"], activity)})
    # Conversations with Haskap: their place (project, pin, Trash) for the sidebar, which lists
    # and titles them itself (a title here is only the person's own rename).
    for item in planners:
        cid = item["id"]
        r = recs.get(cid) or conv._conversation(cid, {}, "planner")
        rows.append({**{k: v for k, v in r.items() if k != "signal"}, "kind": "planner",
                     "title": r.get("title") or "", "auto_title": "", "repo": item["repo"],
                     "relations": [], "nested_in": "", "activity": r.get("last_activity") or ""})
    for row in rows:
        row["related"] = [{**x, "title": title(x["id"])} for x in incoming.get(row["id"], [])]
    members: dict[str, int] = {}
    for row in rows:
        if row["project_id"] and not row["trashed_at"]:
            members[row["project_id"]] = members.get(row["project_id"], 0) + 1
    projects = sorted(({**p, "members": members.get(pid, 0)}
                       for pid, p in store["projects"].items()),
                      key=lambda p: p["name"].lower())
    hidden = conversation_trash.hidden_sessions(root, recs)
    return {"conversations": rows, "projects": projects, "settings": store["settings"],
            "problem": store["problem"],
            "hidden_sessions": sorted(hidden),
            "hidden_runs": sorted(conversation_trash.hidden_runs(root, hidden))}


# Answers POST /api/conversation/<cid>/rename {"title", "kind"}, /api/conversation/<cid>/move
#   {"project_id", "kind"}, /api/projects {"name"}, /api/project/<pid>/rename {"name"},
#   /api/project/<pid>/delete, /api/project/<pid>/collapse {"collapsed"},
#   /api/project/<pid>/context {"share_context"}, /api/conversation/<cid>/context
#   {"use_context", "kind"} and /api/projects/settings {"auto_group"}.
# Returns: (200, {"ok": True, ...the record or project}) ; (422, {"error"}) for a refusal;
#   None for a path that is not one of these.
def post(state, path: str, body: dict):
    root = state.tickets_root
    kind = body.get("kind") if body.get("kind") in conv.KINDS else "session"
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
    import json

    from harness.haskap_agents import conversation

    out = []
    folder = conversation.store()
    for f in folder.glob("planner-*.json") if folder.is_dir() else ():
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        path = str((doc.get("project") or {}).get("path") or "")
        out.append({"id": str(doc.get("id") or f.stem), "kind": "planner",
                    "repo": repo_of_path(state, path) if path else "",
                    "workspace": workspace_of(path) if path else ""})
    return out
