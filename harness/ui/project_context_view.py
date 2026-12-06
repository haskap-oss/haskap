# harness/ui/project_context_view.py
# Purpose: Serves a project's shared context to the UI (its sharing switch, the index's readiness and the project knowledge with the person's corrections) and builds the "Used context from N project conversations." view of each Haskap reply.
# Used by: harness.ui.server (do_GET, do_POST, session_view).
# Routes (every one needs the owner's session, Handler._locked; answered by answer_get and
# answer_post; the sharing switches themselves are harness.ui.conversation_list.post):
#   GET  /api/project/<pid>/context?group=<name>&offset=<n>&removed=1
#        {"ok", "project" {id, name}, "share_context", "index" (Index.state), "readiness"
#        {"state": ready|building|unavailable, "text"}, "knowledge"
#        (harness.context.project_context.knowledge)}; 404 for an unknown project.
#   POST /api/project/<pid>/knowledge {"key", "action": correct|exclude|outdated|remove|restore,
#        "text"}: the person's override of one item, kept in harness.decide.project_knowledge
#        (never a change to a conversation or a run); 400 for bad input, 404 for an item of
#        another project.
# The reply view (context_views) is computed from what the turn's record says was
# supplied to the provider (spec_session.Turn.context) and the conversation store as it is
# now: it never reads the index, never lists an item that was retrieved but not supplied, and
# hides the excerpt and the title of a source conversation deleted permanently. Nothing here
# asks a model provider anything.

from __future__ import annotations

import re

ACTIONS = ("correct", "exclude", "outdated", "remove", "restore")
GROUPS = ("goals", "confirmed_decisions", "requirements", "completed_work", "research",
          "known_issues", "open_questions", "current_direction")
TEXT_MAX = 1600
KEY_MAX = 300
_CONTEXT_PATH = re.compile(r"^/api/project/([A-Za-z0-9_-]{1,64})/context$")
_KNOWLEDGE_PATH = re.compile(r"^/api/project/([A-Za-z0-9_-]{1,64})/knowledge$")


# Returns: index_state as one line for the page: {"state": "ready"|"building"|"unavailable",
#   "text"}: "Ready", "Indexing 340 of 1,000 sources" or "Not available: <problem>".
def readiness(index_state: dict | None) -> dict:
    from harness.ui.words import tr

    s = index_state if isinstance(index_state, dict) else {}
    if s.get("problem"):
        return {"state": "unavailable",
                "text": tr("Not available: {problem}", problem=s["problem"])}
    if s.get("building") or not s.get("ready"):
        done, known = int(s.get("indexed") or 0), int(s.get("known") or 0)
        if known:
            return {"state": "building",
                    "text": tr("Indexing {done} of {n} sources",
                               done=f"{min(done, known):,}", n=f"{known:,}")}
        return {"state": "building", "text": tr("Indexing")}
    return {"state": "ready", "text": tr("Ready")}


# Returns: the index's state, from the server's Indexer when it runs, else from the index file.
#   A failure to open the index is said as its problem, never raised.
def _index_state(state) -> dict:
    indexer = getattr(state, "context_indexer", None)
    try:
        if indexer is not None:
            return indexer.status()
        from harness.context.project_index import Index

        idx = Index.open(state.tickets_root)
        try:
            return idx.state()
        finally:
            idx.close()
    except Exception as exc:  # noqa: BLE001 - the page says it is not available
        from harness.ui.words import tr

        return {"ready": False, "indexed": 0, "known": 0, "building": False,
                "problem": tr("the index could not be read ({error})",
                              error=type(exc).__name__)}


# Answers GET /api/project/<pid>/context; any other path gives None.
# Returns: (status, body) or None.
def answer_get(state, path: str, query: dict):
    m = _CONTEXT_PATH.match(path)
    if not m:
        return None
    from harness.decide import conversations
    from harness.ui.words import tr

    pid = m.group(1)
    data = conversations.read_all(state.tickets_root)
    project = (data.get("projects") or {}).get(pid)
    if not project:
        return 404, {"error": tr("There is no such project."), "kind": "not_found"}
    group = (query.get("group") or [""])[0]
    group = group if group in GROUPS else None
    try:
        offset = max(0, int((query.get("offset") or ["0"])[0] or 0))
    except ValueError:
        return 400, {"error": tr("offset is a whole number"), "kind": "input"}
    removed = (query.get("removed") or [""])[0] in ("1", "true")
    index_state = _index_state(state)
    from harness.context import project_context
    from harness.context.project_index import Index

    try:
        idx = Index.open(state.tickets_root)
        try:
            knowledge = project_context.knowledge(state.tickets_root, state.roots, pid,
                                                  group=group, offset=offset, removed=removed,
                                                  index=idx)
        finally:
            idx.close()
    except Exception as exc:  # noqa: BLE001 - the sheet says what is missing
        knowledge = {"project_id": pid, "project_name": project.get("name", ""), "groups": {},
                     "problem": tr("The project knowledge could not be read ({error}).",
                                   error=type(exc).__name__)}
    return 200, {"ok": True, "project": {"id": pid, "name": project.get("name", "")},
                 "share_context": project.get("share_context", True) is not False,
                 "index": index_state, "readiness": readiness(index_state),
                 "knowledge": knowledge}


# Answers POST /api/project/<pid>/knowledge; any other path gives None.
# Returns: (status, body) or None.
# Side effects: writes or clears one override in harness.decide.project_knowledge and wakes
#   nothing else: retrieval reads the overrides at each turn.
def answer_post(state, path: str, body: dict):
    m = _KNOWLEDGE_PATH.match(path)
    if not m:
        return None
    from harness.decide import conversations, project_knowledge
    from harness.ui.words import tr

    pid = m.group(1)
    key, action = body.get("key"), body.get("action")
    text = body.get("text") if isinstance(body.get("text"), str) else ""
    if not isinstance(key, str) or not key or len(key) > KEY_MAX:
        return 400, {"error": tr("Say which item to change."), "kind": "input"}
    if action not in ACTIONS:
        return 400, {"error": tr("Choose correct, exclude, outdated, remove or restore."),
                     "kind": "input"}
    text = text.strip()
    if action == "correct" and not text:
        return 400, {"error": tr("Write the corrected text first."), "kind": "input"}
    if len(text) > TEXT_MAX:
        return 400, {"error": tr("Keep the correction under {n} characters.", n=TEXT_MAX),
                     "kind": "input"}
    data = conversations.read_all(state.tickets_root)
    if pid not in (data.get("projects") or {}):
        return 404, {"error": tr("There is no such project."), "kind": "not_found"}
    from harness.context import project_context

    try:
        mine = project_context.key_in_project(state.tickets_root, state.roots, pid, key)
    except Exception:  # noqa: BLE001 - an unreadable index knows no item
        mine = False
    if not mine:
        kept = ((project_knowledge.read(state.tickets_root).get("overrides") or {})
                .get(key) or {})
        if not (action == "restore" and kept.get("project_id") == pid):
            return 404, {"error": tr("This item is not in this project now."),
                         "kind": "not_found"}
    try:
        if action == "restore":
            project_knowledge.clear(state.tickets_root, key)
            return 200, {"ok": True, "key": key, "override": None}
        rec = project_knowledge.set_override(state.tickets_root, key, action,
                                             text=text if action == "correct" else "",
                                             project_id=pid)
    except ValueError as exc:
        return 400, {"error": str(exc), "kind": "input"}
    except OSError as exc:
        return 500, {"error": tr("The change could not be saved: {error}",
                                 error=exc.strerror or exc)}
    return 200, {"ok": True, "key": key, "override": rec if isinstance(rec, dict) else None}


# Returns: "Used context from N project conversations." (1: "conversation").
def used_label(n: int) -> str:
    from harness.ui.words import tr_n

    return tr_n(n, "Used context from {n} project conversation.",
                "Used context from {n} project conversations.")


# Returns: what source conversation cid is now, for a reply that used it while it was in
#   project pid: "deleted", "in Trash", "moved to another project", "no longer shared",
#   "outdated" (every item used from it is outdated) or "current".
def _now(cid: str, pid: str, items: list[dict], records: dict, projects: dict,
         deleted: set[str]) -> str:
    if cid in deleted:
        return "deleted"
    rec = records.get(cid) or {}
    if rec.get("trashed_at"):
        return "in Trash"
    if rec and pid and rec.get("project_id") != pid:
        return "moved to another project"
    if pid and (projects.get(pid) or {}).get("share_context", True) is False:
        return "no longer shared"
    if items and all(i.get("current") is False for i in items):
        return "outdated"
    return "current"


# Builds one reply's context view from the turn records that reply covers.
# Inputs: records: the Turn.context dicts (spec_session) of the reply's turns, in order; store:
#   conversations.read_all; deleted: conversation_trash.deleted_ids.
# Returns: {"label", "count", "project_id", "sources": [{"conversation_id", "title", "link",
#   "now", "items": [{"ref", "kind_label", "status_label", "text", "why", "via", "current"}]}]},
#   or None when nothing was supplied.
def reply_view(records: list[dict], store: dict, deleted: set[str]) -> dict | None:
    from harness.ui.words import tr

    seen: set[tuple[str, str]] = set()
    by_conv: dict[str, dict] = {}
    pid = ""
    for ctx in records:
        if not isinstance(ctx, dict):
            continue
        pid = pid or str(ctx.get("project_id") or "")
        for it in ctx.get("supplied") or []:
            if not isinstance(it, dict) or not it.get("conversation_id"):
                continue
            mark = (str(it.get("ref") or it.get("key") or ""), str(it.get("via") or "prompt"))
            if mark in seen:
                continue
            seen.add(mark)
            why = it.get("why") if isinstance(it.get("why"), dict) else {}
            terms = [str(t) for t in why.get("terms") or []][:6]
            reason = str(why.get("reason") or "")
            # The same words from other conversations, merged into this item
            # (project_context._merged), are sources of it too.
            for one in [it, *(a for a in it.get("also") or []
                              if isinstance(a, dict) and a.get("conversation_id"))]:
                cid = str(one["conversation_id"])
                src = by_conv.setdefault(cid, {
                    "conversation_id": cid, "kind": str(one.get("conversation_kind") or "session"),
                    "title": str(one.get("title") or one.get("conversation_title") or ""),
                    "items": []})
                src["items"].append({
                    "ref": str(it.get("ref") or ""),
                    "kind_label": str(it.get("kind_label") or it.get("kind") or ""),
                    "status_label": str(one.get("status_label") or it.get("status_label")
                                        or it.get("status") or ""),
                    "text": str(it.get("text") or ""),
                    "why": tr("Shares the words {words}.", words=", ".join(terms))
                    if terms else reason,
                    "via": "tool" if it.get("via") == "tool" else "prompt",
                    "current": it.get("current") is not False,
                    "ts": str(one.get("ts") or it.get("ts") or "")})
    if not by_conv:
        return None
    records_now = store.get("conversations") or {}
    projects = store.get("projects") or {}
    sources = []
    for cid, src in by_conv.items():
        now = _now(cid, pid, src["items"], records_now, projects, deleted)
        rec = records_now.get(cid) or {}
        title = rec.get("title") or src["title"] or (tr("A run") if src["kind"] == "run"
                                                      else tr("A conversation"))
        items = src["items"]
        if now == "deleted":
            # Deleted permanently: what was sent stays in this conversation's own file, but the
            # page no longer shows its excerpt or its title (made from the person's words).
            title = tr("A deleted conversation")
            items = [{**i, "text": ""} for i in items]
        sources.append({"conversation_id": cid, "title": title,
                        "link": "" if now == "deleted" else
                        ("#run/" if src["kind"] == "run" else "#session/") + cid,
                        "now": now, "items": items})
    return {"label": used_label(len(sources)), "count": len(sources), "project_id": pid,
            "sources": sources}


# Adds "context_view" to each Haskap reply of a conversation view and removes the raw
# "context" records from every turn (the page gets the view only).
# Inputs: turns: the view's turn dicts (Session.to_json order); tickets_root: the store's root.
# Returns: turns (changed in place). A reply covers the turns since the person's last message
#   (validation feedback the model answered, then its reply).
# A read: it reads the conversation store and the Trash journal and writes nothing (it never
#   opens the index).
def context_views(turns: list[dict], tickets_root) -> list[dict]:
    if not any(isinstance(t, dict) and t.get("context") for t in turns):
        for t in turns:
            if isinstance(t, dict):
                t.pop("context", None)
        return turns
    from harness.decide import conversation_trash, conversations

    store = conversations.read_all(tickets_root)
    try:
        deleted = conversation_trash.deleted_ids(tickets_root)
    except Exception:  # noqa: BLE001 - an unreadable journal hides nothing more
        deleted = set()
    pending: list[dict] = []
    for t in turns:
        if not isinstance(t, dict):
            continue
        ctx = t.pop("context", None)
        if t.get("who") == "human":
            pending = []
            continue
        if isinstance(ctx, dict):
            pending.append(ctx)
        if t.get("who") == "spec":
            view = reply_view(pending, store, deleted) if pending else None
            if view:
                t["context_view"] = view
            pending = []
    return turns
