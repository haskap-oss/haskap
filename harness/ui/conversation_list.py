# harness/ui/conversation_list.py
# Purpose: Builds the sidebar's light list of conversations and Projects: titles, project membership, repository, relations, with automatic grouping on strong signals.
# Used by: harness.ui.server, harness.ui.run_naming (run_facts),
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

from pathlib import Path

from harness.platform import native
from harness.record import conversations as conv
from harness.ui.words import tr

_LIST = native.part("conversation_list")


# Returns: What a run's audit log says it is: {"start" (bool), "title" (its request made concise), "ticket_path",
#   "resumed_from", "origin", "revision_of", "revision" (the
#   stored revision number, 0 when it revises nothing), "started", "copied" (its working copy
#   was recorded: the start checks before it passed), "reattached" (another
#   window took its running process over: control_reattached), "refused" (it refused to
#   start: a run_failed with outcome "refused" before any role started), "unsupported" (its run_start records another
#   schema_version: an unsupported development version made it)}, read once and then only as the log
#   grows; {} when there is no log.
def run_facts(run_dir: Path) -> dict:
    from harness.record.events import SCHEMA

    return _LIST.run_facts(run_dir, SCHEMA)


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
    from harness.haskap_agents import conversation
    from harness.record import conversation_trash
    from harness.record.events import SCHEMA

    root = state.tickets_root
    return _LIST.listing(state.roots, root, conversation_trash.journal_path(root),
                         conversation.store(), *_repos(state), SCHEMA, tr("Untitled conversation"))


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

    return _LIST.planners(conversation.store(), *_repos(state))


# Returns: What git said of each folder it was asked about, and repo_of_path for the others.
def _repos(state) -> tuple:
    return getattr(state, "_origins", None), lambda path: repo_of_path(state, path)
