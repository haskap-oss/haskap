# harness/record/conversations.py
# Purpose: Keeps each conversation's own metadata (title, project, pin, trash, last activity, relations) and the Projects that group conversations.
# Used by: harness.ui.server, harness.ui.conversation_list, harness.ui.conversation_care,
#   harness.ui.agents_routes, harness.record.conversation_trash,
#   harness.context.project_context, harness.haskap_agents.workspace_tools (whether a
#   conversation is in Trash), harness.ui.run_naming, harness.ui.workspace_routes,
#   harness.ui.project_context_view.
# A conversation is a conversation with Haskap (its id is "planner-<id>", kind "planner") or
# a run started with no conversation (its id is the run id, kind "run"). Their own records
# (the conversation's file, the run's audit log) stay as they are: this store only adds what
# a person decides about them and how the sidebar groups them. One JSON document,
# <tickets>/conversations.json:
#   {"v": 1, "settings": {"auto_group": true, ...},
#    "projects": {pid: {"id", "name", "source" (manual|auto), "repo" (owner/name, lower
#                 case, or ""), "workspace" (a resolved path, or ""), "collapsed",
#                 "share_context" (default true), "created", "updated"}},
#    "conversations": {cid: {"id", "kind", "title", "title_source" ("" automatic, "user"),
#                 "project_id", "project_source" ("" never decided, "manual", "auto"),
#                 "pinned", "trashed_at", "last_activity", "relations": [{"kind",
#                 "of": {"kind", "id"}, "at"}], "signal", "use_context" (default true)}},
#    "declined": ["repo:<owner/name>" | "workspace:<path>", ...]}
# Every change is one locked read, change and atomic replace of the whole document, so a
# failed write leaves the earlier document and a project's members are always the
# conversations whose one project_id names it: a conversation is never in two projects.
# Manual decisions win: automatic grouping changes only a conversation never decided
# ("" project_source) and never one a person moved, removed or renamed, and a project a
# person deleted is not made again for its repository or folder ("declined"). Projects are
# organisation and a context scope: nothing here grants a permission, and no model reads this
# store. harness.context.project_context reads membership, "share_context" (a project's
# conversations may use relevant information from each other) and "use_context" (this
# conversation uses it) at each retrieval, so a change acts at once.

from __future__ import annotations

import contextlib
import os
from datetime import UTC, datetime
from pathlib import Path

from harness import paths as _paths
from harness.platform import native
from harness.runtime import file_lock

# The store, held in memory while its file stays the same, every change to it, and the titles
#   (harness/platform/shared/native/src/record/conversations.rs).
_native = native.part("conversations")

STORE_NAME = "conversations.json"
_LOCK_NAME = ".conversations.lock"
FORMAT_VERSION = 1
KINDS = ("planner", "run")
RELATIONS = ("clarification", "revision", "resumed")
# The longest automatic title, and the longest name a person may give.
TITLE_MAX = 60
NAME_MAX = 80
# The most characters of an automatic conversation title (an ellipsis added when it is cut within
# a clause); the sidebar shortens it further on screen.
REQUEST_TITLE_MAX = 64
DEFAULT_SETTINGS = {"auto_group": True}


# A conversation or project id, a name, a field or a project that this store cannot use.
class ConversationError(ValueError):
    pass


# Returns: The current UTC time as "YYYY-MM-DDTHH:MM:SSZ".
def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# Returns: The store's path, <tickets_root>/conversations.json.
def store_path(tickets_root: Path | str) -> Path:
    return Path(tickets_root) / STORE_NAME


# Holds an exclusive flock on <tickets_root>/.conversations.lock for the with block: every
#   change is read, made and written under it, across threads and processes.
# Errors: harness.paths.RealDataRefused under a test for a root outside the test's own;
#   OSError through mkdir, open or flock.
@contextlib.contextmanager
def locked(tickets_root: Path | str):
    lock = Path(tickets_root) / _LOCK_NAME
    _paths.guard_write(lock)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as fh:
        os.chmod(lock, 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Returns: The conversation record for cid with every field present: raw's usable values,
#   the defaults for the rest.
def _conversation(cid: str, raw: object, kind: str = "planner") -> dict:
    return _native.conversation(cid, raw, kind)


# Returns: The whole store for a reader: {"settings", "projects" {pid: record},
#   "conversations" {cid: record}, "problem"}; a damaged file reads as empty with its
#   problem said, never as an error. Reads one small file, no conversation or run.
def read_all(tickets_root: Path | str) -> dict:
    return _native.read_all(tickets_root)


# Returns: name with its whitespace collapsed.
# Errors: ConversationError for an empty name or one longer than NAME_MAX.
def _name(name: object) -> str:
    flat = " ".join(str(name or "").split())
    if not flat:
        raise ConversationError("Type a name first.")
    if len(flat) > NAME_MAX:
        raise ConversationError(f"Use at most {NAME_MAX} characters.")
    return flat


# Returns: The record for cid (the defaults when the store has none).
def get(tickets_root: Path | str, cid: str) -> dict:
    return _native.get(tickets_root, cid)


# Sets fields on cid's record and keeps the others.
# Inputs: fields among pinned (bool), trashed_at and last_activity ("YYYY-MM-DDTHH:MM:SSZ" or
#   ""), title and title_source ("" or "user").
# Returns: The record as written.
# Errors: ConversationError for an unknown field or a value of the wrong shape.
def update(tickets_root: Path | str, cid: str, *, kind: str = "planner", **fields) -> dict:
    return _native.update(tickets_root, cid, kind, fields)


# Drops cid's record (its permanent deletion).
# Returns: True when there was one.
def forget(tickets_root: Path | str, cid: str) -> bool:
    return _native.forget(tickets_root, cid)


# Gives cid the title a person typed; it is never replaced automatically. An empty title
#   puts the automatic one back.
# Returns: The record as written.
# Errors: ConversationError for a title longer than NAME_MAX.
def set_title(tickets_root: Path | str, cid: str, title: str, *, kind: str = "planner") -> dict:
    return _native.set_title(tickets_root, cid, title, kind)


# Puts cid in project_id ("" for Ungrouped) as a person's decision: automatic grouping never
#   changes it again. When the project has no key and no other project a person made holds
#   cid's repository or folder, the project takes that key (from an automatic project, or out
#   of "declined") and later conversations of it are grouped there.
# Returns: The record as written.
# Errors: ConversationError for a project that does not exist.
def set_project(tickets_root: Path | str, cid: str, project_id: str, *, kind: str = "planner") -> dict:
    return _native.set_project(tickets_root, cid, project_id, kind)


# Creates a project a person named.
# Returns: The project record.
# Errors: ConversationError for an empty or too long name.
def create_project(tickets_root: Path | str, name: str) -> dict:
    return _native.create_project(tickets_root, _name(name))


# Renames a project.
# Returns: The project record.
# Errors: ConversationError for an unknown project or an unusable name.
def rename_project(tickets_root: Path | str, project_id: str, name: str) -> dict:
    return _native.rename_project(tickets_root, project_id, _name(name))


# Deletes a project, never its conversations: each member goes to Ungrouped as a manual
#   decision, in the same write that removes the project. A project of a repository or folder
#   adds that key to "declined": automatic grouping then leaves its conversations Ungrouped
#   until a person moves one of them into a project without a key (set_project).
# Returns: {"deleted": project record, "moved": [cid, ...]}.
# Errors: ConversationError for an unknown project.
def delete_project(tickets_root: Path | str, project_id: str) -> dict:
    return _native.delete_project(tickets_root, project_id)


# Remembers whether a project is shown collapsed in the sidebar.
# Returns: The project record.
# Errors: ConversationError for an unknown project.
def set_collapsed(tickets_root: Path | str, project_id: str, collapsed: bool) -> dict:
    return _native.set_collapsed(tickets_root, project_id, collapsed)


# Turns "Share context between conversations" on or off for a project. Off stops automatic
#   retrieval for its conversations at once; nothing is deleted (the derived index and the
#   person's knowledge overrides stay).
# Returns: The project record.
# Errors: ConversationError for an unknown project or a value that is not true or false.
def set_sharing(tickets_root: Path | str, project_id: str, on: bool) -> dict:
    if not isinstance(on, bool):
        raise ConversationError("share_context is true or false")
    return _native.set_sharing(tickets_root, project_id, on)


# Turns "Use project context" on or off for one conversation. It cannot turn on what its
#   project's setting turned off (harness.context.project_context reads both).
# Returns: The conversation record.
# Errors: ConversationError for an unusable id or kind, or a value that is not true or false.
def set_use_context(tickets_root: Path | str, cid: str, on: bool, *, kind: str = "planner") -> dict:
    return _native.set_use_context(tickets_root, cid, on, kind)


# Records that cid is a clarification, revision or resumed run of another conversation's work
#   (of_kind, of_id: the run or conversation it is about) and, unless a person placed cid,
#   puts it in the project of origin (the original conversation's id; of_id when ""). When the
#   relation is new, cid takes the origin's "use_context".
# Inputs: title, when given, is cid's automatic title (a person's title is kept).
# Returns: The record as written.
# Errors: ConversationError for an unknown relation, kind or id.
def relate(tickets_root: Path | str, cid: str, *, kind: str = "planner", relation: str,
           of_kind: str, of_id: str, origin: str = "", title: str = "") -> dict:
    return _native.relate(tickets_root, cid, kind, relation, of_kind, of_id, origin, title or "")


# Returns: The conversation settings ({"auto_group": bool, ...}).
def settings(tickets_root: Path | str) -> dict:
    return _native.settings(tickets_root)


# Saves conversation settings and keeps the others.
# Inputs: auto_group (bool); the deletion and cleanup settings of
#   harness.record.conversation_trash (ask_before_delete, auto_cleanup, auto_cleanup_days),
#   checked by its validate_changes.
# Returns: The settings as written.
# Errors: ConversationError for an unknown setting or a value of the wrong shape.
def save_settings(tickets_root: Path | str, **changes) -> dict:
    from harness.record import conversation_trash

    for k, v in changes.items():
        if k == "auto_group":
            if not isinstance(v, bool):
                raise ConversationError("auto_group is true or false")
        elif k in conversation_trash.DEFAULTS:
            try:
                changes[k] = conversation_trash.validate_changes({k: v})[k]
            except conversation_trash.TrashError as exc:
                raise ConversationError(str(exc)) from exc
        else:
            raise ConversationError(f"not a conversation setting: {k}")
    return _native.save_settings(tickets_root, changes)


# Returns: A concise title from text (a ticket headline or a request): its first line and
#   sentence, whitespace collapsed, a ticket id prefix ("T-001: ") and trailing full stop
#   removed, cut at a word boundary to at most TITLE_MAX characters ("..." added when cut);
#   "" for empty text.
def title_of(text: str) -> str:
    return _native.title_of(text)


# Returns: A concise automatic title for a conversation from the person's request (or, when
#   there is none, a ticket headline), made without a model: plain words (no code, emphasis, link target or list marker), a
#   ticket id prefix left out, the first sentence that is more than background,
#   its opening request words left out, shortened when longer than REQUEST_TITLE_MAX
#   (at a clause end, else at a word with an ellipsis), without trailing punctuation; ""
#   for text with no words or only background.
def request_title(text: str) -> str:
    return _native.request_title(text)


# Returns: The grouping key of a conversation's strong signal: "repo:<owner/name>" (lower
#   case) for a GitHub repository, else "workspace:<path>" for an explicitly chosen local
#   folder, else "".
def signal_of(repo: str | None, workspace: str | None) -> str:
    return _native.signal_of(repo, workspace)


# Groups conversations automatically, in one write, on strong signals only.
# Inputs: found is [{"id", "kind", "repo" (owner/name or ""), "workspace" (a resolved path or
#   ""), "origin" (the conversation it is a revision, clarification or resumed run of, or
#   ""), "relation" (its kind, with origin), "of" ({"kind", "id"} the relation is about)}].
#   A conversation with an origin joins the origin's project; otherwise one with a GitHub
#   repository joins the project of that repository (created, named after it, when none
#   has it); otherwise one with a workspace joins that workspace's project. Never a
#   conversation a person placed, one already placed automatically, or one without a signal.
# Returns: The ids placed in a project now.
# Side effects: Writes the store only when something changed; nothing when automatic
#   grouping is off.
def group(tickets_root: Path | str, found: list[dict]) -> list[str]:
    return _native.group(tickets_root, found)
