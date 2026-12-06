# harness/ui/project_context_view.py
# Purpose: Serves a project's shared context to the UI (its sharing switch, the index's readiness and the project knowledge with the person's corrections).
# Used by: harness.ui.server (do_GET, do_POST).
# Routes (every one needs the owner's session, Handler._locked; answered by answer_get and
# answer_post; the sharing switches themselves are harness.ui.conversation_list.post):
#   GET  /api/project/<pid>/context?group=<name>&offset=<n>&removed=1
#        {"ok", "project" {id, name}, "share_context", "index" (Index.state), "readiness"
#        {"state": ready|building|unavailable, "text"}, "knowledge"
#        (harness.context.project_context.knowledge)}; 404 for an unknown project.
#   POST /api/project/<pid>/knowledge {"key", "action": correct|exclude|outdated|remove|restore,
#        "text"}: the person's override of one item, kept in harness.context.project_knowledge
#        (never a change to a conversation or a run); 400 for bad input, 404 for an item of
#        another project.
# Nothing here asks a model provider anything.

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
    from harness.record import conversations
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
# Side effects: writes or clears one override in harness.context.project_knowledge and wakes
#   nothing else: retrieval reads the overrides at each turn.
def answer_post(state, path: str, body: dict):
    m = _KNOWLEDGE_PATH.match(path)
    if not m:
        return None
    from harness.context import project_knowledge
    from harness.record import conversations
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


