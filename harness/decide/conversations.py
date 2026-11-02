# harness/decide/conversations.py
# Purpose: Keeps each conversation's own metadata (title, project, pin, trash, last activity, relations) and the Projects that group conversations.
# Used by: harness.ui.server, harness.ui.conversation_list, harness.ui.conversation_care,
#   harness.decide.conversation_trash, harness.context.project_context.
# A conversation is a Task Planner conversation (its id is the session id, kind "session") or
# a run started with no conversation (its id is the run id, kind "run"). Their own records
# (the session file, the run's audit log) stay as they are: this store only adds what a
# person decides about them and how the sidebar groups them. One JSON document,
# <tickets>/conversations.json, beside the sessions folder:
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
import fcntl
import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from harness import paths as _paths
from harness.runtime import private_json

STORE_NAME = "conversations.json"
_LOCK_NAME = ".conversations.lock"
FORMAT_VERSION = 1
KINDS = ("session", "run")
RELATIONS = ("clarification", "revision", "resumed")
# The longest automatic title, and the longest name a person may give.
TITLE_MAX = 60
NAME_MAX = 80
DEFAULT_SETTINGS = {"auto_group": True}

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PID = re.compile(r"^prj-[0-9a-f]{10}$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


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
    with open(lock, "a") as fh:
        os.chmod(lock, 0o600)
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# Returns: An empty document.
def _blank() -> dict:
    return {"v": FORMAT_VERSION, "settings": dict(DEFAULT_SETTINGS), "projects": {},
            "conversations": {}, "declined": []}


# Returns: v when it is a "YYYY-MM-DDTHH:MM:SSZ" time, else "".
def _stamp(v: object) -> str:
    return v if isinstance(v, str) and _STAMP.match(v) else ""


# Returns: The conversation record for cid with every field present: raw's usable values,
#   the defaults for the rest.
def _conversation(cid: str, raw: object, kind: str = "session") -> dict:
    raw = raw if isinstance(raw, dict) else {}
    rels = []
    for r in raw.get("relations") or []:
        of = r.get("of") if isinstance(r, dict) else None
        if isinstance(of, dict) and r.get("kind") in RELATIONS and of.get("kind") in KINDS \
                and isinstance(of.get("id"), str) and _ID.match(of["id"]):
            rels.append({"kind": r["kind"], "of": {"kind": of["kind"], "id": of["id"]},
                         "at": _stamp(r.get("at"))})
    title = raw.get("title") if isinstance(raw.get("title"), str) else ""
    pid = raw.get("project_id") if isinstance(raw.get("project_id"), str) else ""
    return {
        "id": cid,
        "kind": raw.get("kind") if raw.get("kind") in KINDS else kind,
        "title": title[:NAME_MAX],
        "title_source": "user" if raw.get("title_source") == "user" and title else "",
        "project_id": pid if _PID.match(pid) else "",
        "project_source": raw.get("project_source") if raw.get("project_source") in (
            "manual", "auto") else "",
        "pinned": raw.get("pinned") is True,
        "trashed_at": _stamp(raw.get("trashed_at")),
        "last_activity": _stamp(raw.get("last_activity")),
        "relations": rels,
        "signal": raw.get("signal") if isinstance(raw.get("signal"), str) else "",
        "use_context": raw.get("use_context") is not False,
    }


# Returns: The project record for pid with every field present.
def _project(pid: str, raw: object) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    repo = raw.get("repo") if isinstance(raw.get("repo"), str) else ""
    ws = raw.get("workspace") if isinstance(raw.get("workspace"), str) else ""
    return {"id": pid, "name": name[:NAME_MAX] or "Project",
            "source": "auto" if raw.get("source") == "auto" else "manual",
            "repo": repo.lower() if _REPO.match(repo) else "",
            "workspace": ws if ws.startswith("/") else "",
            "collapsed": raw.get("collapsed") is True,
            "share_context": raw.get("share_context") is not False,
            "created": _stamp(raw.get("created")), "updated": _stamp(raw.get("updated"))}


# Reads and normalises the store; a missing file is an empty store.
# Returns: The document with every record normalised; a project_id naming no project reads
#   as Ungrouped.
# Errors: ConversationError for a file that exists but cannot be read, is not JSON or is not
#   a version-1 document.
def _load(tickets_root: Path | str) -> dict:
    path = store_path(tickets_root)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _blank()
    except OSError as exc:
        raise ConversationError(f"{STORE_NAME} cannot be read: {exc}") from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ConversationError(f"{STORE_NAME} is not JSON") from exc
    if not isinstance(raw, dict) or raw.get("v") != FORMAT_VERSION:
        raise ConversationError(f"{STORE_NAME} is not a version {FORMAT_VERSION} store")
    doc = _blank()
    settings = raw.get("settings") if isinstance(raw.get("settings"), dict) else {}
    doc["settings"].update(settings)
    doc["settings"]["auto_group"] = settings.get("auto_group", True) is not False
    for pid, p in (raw.get("projects") or {}).items():
        if isinstance(pid, str) and _PID.match(pid):
            doc["projects"][pid] = _project(pid, p)
    # Grouping keys of projects a person deleted ("repo:<owner/name>", "workspace:<path>"):
    # automatic grouping leaves their conversations Ungrouped.
    doc["declined"] = sorted({k for k in raw.get("declined") or []
                              if isinstance(k, str) and k.startswith(("repo:", "workspace:"))})
    for cid, c in (raw.get("conversations") or {}).items():
        if isinstance(cid, str) and _ID.match(cid):
            rec = _conversation(cid, c)
            if rec["project_id"] and rec["project_id"] not in doc["projects"]:
                rec["project_id"] = ""
            doc["conversations"][cid] = rec
    return doc


# Returns: The whole store for a reader: {"settings", "projects" {pid: record},
#   "conversations" {cid: record}, "problem"}; a damaged file reads as empty with its
#   problem said, never as an error. Reads one small file, no session or run.
def read_all(tickets_root: Path | str) -> dict:
    try:
        doc = _load(tickets_root)
        problem = ""
    except ConversationError as exc:
        doc, problem = _blank(), str(exc)
    return {"settings": doc["settings"], "projects": doc["projects"],
            "conversations": doc["conversations"], "declined": doc["declined"],
            "problem": problem}


# Runs fn on the document under the lock and writes the result whole, atomically.
# Inputs: fn(doc) changes doc in place and returns the caller's result.
# Returns: fn's result.
# Errors: ConversationError from fn (nothing is written); OSError from the write (the
#   earlier document stays as it was).
# Side effects: A damaged store is kept beside it as conversations.json.damaged-<time>
#   before a new one is written, so nothing a person decided is overwritten unseen.
def _change(tickets_root: Path | str, fn):
    path = store_path(tickets_root)
    with locked(tickets_root):
        try:
            doc = _load(tickets_root)
        except ConversationError:
            os.replace(path, path.with_name(f"{STORE_NAME}.damaged-{now().replace(':', '')}"))
            doc = _blank()
        out = fn(doc)
        _prune(doc)
        private_json.write_json(path, doc)
        return out


# Removes from doc every automatic project that no conversation record names any more (its
#   conversations moved out or deleted permanently; one in the Trash still counts). Its key is
#   not declined: a later conversation of that repository or folder may make it again.
#   Projects a person made stay, even when empty.
def _prune(doc: dict) -> None:
    used = {r["project_id"] for r in doc["conversations"].values() if r["project_id"]}
    for pid in [pid for pid, p in doc["projects"].items()
                if p["source"] == "auto" and pid not in used]:
        del doc["projects"][pid]


# Returns: cid when it is a usable conversation id.
# Errors: ConversationError otherwise.
def _cid(cid: str) -> str:
    if not isinstance(cid, str) or not _ID.match(cid):
        raise ConversationError(f"not a conversation id: {cid!r}")
    return cid


# Returns: The record for cid in doc, added with the defaults when absent.
def _entry(doc: dict, cid: str, kind: str) -> dict:
    if kind not in KINDS:
        raise ConversationError(f"not a conversation kind: {kind!r}")
    rec = doc["conversations"].get(cid)
    if rec is None:
        rec = doc["conversations"][cid] = _conversation(cid, {}, kind)
    return rec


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
    return read_all(tickets_root)["conversations"].get(_cid(cid)) or _conversation(cid, {})


# Sets fields on cid's record and keeps the others.
# Inputs: fields among pinned (bool), trashed_at and last_activity ("YYYY-MM-DDTHH:MM:SSZ" or
#   ""), title and title_source ("" or "user").
# Returns: The record as written.
# Errors: ConversationError for an unknown field or a value of the wrong shape.
def update(tickets_root: Path | str, cid: str, *, kind: str = "session", **fields) -> dict:
    _cid(cid)
    for k, v in fields.items():
        if k == "pinned" and not isinstance(v, bool):
            raise ConversationError("pinned is true or false")
        if k in ("trashed_at", "last_activity") and v != "" and not _stamp(v):
            raise ConversationError(f"{k} is a UTC time YYYY-MM-DDTHH:MM:SSZ or empty")
        if k == "title" and not isinstance(v, str):
            raise ConversationError("title is text")
        if k == "title_source" and v not in ("", "user"):
            raise ConversationError("title_source is '' or 'user'")
        if k not in ("pinned", "trashed_at", "last_activity", "title", "title_source"):
            raise ConversationError(f"not a field this store sets: {k}")

    def change(doc):
        rec = _entry(doc, cid, kind)
        rec.update(fields)
        doc["conversations"][cid] = _conversation(cid, rec, kind)
        return doc["conversations"][cid]
    return _change(tickets_root, change)


# Drops cid's record (its permanent deletion).
# Returns: True when there was one.
def forget(tickets_root: Path | str, cid: str) -> bool:
    _cid(cid)
    return _change(tickets_root, lambda doc: doc["conversations"].pop(cid, None) is not None)


# Gives cid the title a person typed; it is never replaced automatically. An empty title
#   puts the automatic one back.
# Returns: The record as written.
# Errors: ConversationError for a title longer than NAME_MAX.
def set_title(tickets_root: Path | str, cid: str, title: str, *, kind: str = "session") -> dict:
    _cid(cid)
    flat = " ".join(str(title or "").split())
    if len(flat) > NAME_MAX:
        raise ConversationError(f"Use at most {NAME_MAX} characters.")

    def change(doc):
        rec = _entry(doc, cid, kind)
        rec.update(title=flat, title_source="user" if flat else "")
        return dict(rec)
    return _change(tickets_root, change)


# Clears cid's stored automatic title when it was made from was (the earlier opening request:
#   as relate stores it, or its title_of or request_title), so the title is made from the
#   conversation again. A title a person gave is kept. Compared and changed in one locked change,
#   so a rename made meanwhile is never undone.
# Returns: Whether the title was cleared.
def clear_automatic_title(tickets_root: Path | str, cid: str, was: str) -> bool:
    _cid(cid)
    made = {" ".join(str(was or "").split())[:NAME_MAX], title_of(was), request_title(was)} - {""}

    def change(doc):
        rec = doc["conversations"].get(cid)
        if not rec or rec.get("title_source") == "user" or rec.get("title") not in made:
            return False
        rec["title"] = ""
        return True
    return _change(tickets_root, change)


# Puts cid in project_id ("" for Ungrouped) as a person's decision: automatic grouping never
#   changes it again. When the project has no key and no other project a person made holds
#   cid's repository or folder, the project takes that key (from an automatic project, or out
#   of "declined") and later conversations of it are grouped there.
# Returns: The record as written.
# Errors: ConversationError for a project that does not exist.
def set_project(tickets_root: Path | str, cid: str, project_id: str, *, kind: str = "session") -> dict:
    _cid(cid)

    def change(doc):
        if project_id and project_id not in doc["projects"]:
            raise ConversationError("That project does not exist any more.")
        rec = _entry(doc, cid, kind)
        rec.update(project_id=project_id or "", project_source="manual")
        if project_id:
            p = doc["projects"][project_id]
            p["updated"] = now()
            # A conversation of a repository or folder moved into a project with no key of its
            # own: that project takes the key when no other project a person made holds it (an
            # automatic one gives it up and, once empty, is removed), so later conversations of
            # it are grouped there; a declined key is accepted again.
            kind_, _, key = rec["signal"].partition(":")
            field_ = "repo" if kind_ == "repo" else "workspace"
            holders = [h for h in doc["projects"].values() if key and h[field_] == key]
            if key and not p["repo"] and not p["workspace"] \
                    and all(h["source"] == "auto" for h in holders):
                for h in holders:
                    h[field_] = ""
                p[field_] = key
                if rec["signal"] in doc["declined"]:
                    doc["declined"].remove(rec["signal"])
        return dict(rec)
    return _change(tickets_root, change)


# Returns: A new project record in doc (not yet written).
def _new_project(doc: dict, name: str, *, source: str, repo: str = "",
                 workspace: str = "") -> dict:
    pid = f"prj-{uuid.uuid4().hex[:10]}"
    stamp = now()
    doc["projects"][pid] = _project(pid, {"name": name, "source": source, "repo": repo,
                                          "workspace": workspace, "created": stamp,
                                          "updated": stamp})
    return doc["projects"][pid]


# Creates a project a person named.
# Returns: The project record.
# Errors: ConversationError for an empty or too long name.
def create_project(tickets_root: Path | str, name: str) -> dict:
    flat = _name(name)
    return _change(tickets_root, lambda doc: dict(_new_project(doc, flat, source="manual")))


# Renames a project.
# Returns: The project record.
# Errors: ConversationError for an unknown project or an unusable name.
def rename_project(tickets_root: Path | str, project_id: str, name: str) -> dict:
    flat = _name(name)

    def change(doc):
        p = doc["projects"].get(project_id)
        if p is None:
            raise ConversationError("That project does not exist any more.")
        p.update(name=flat, updated=now())
        return dict(p)
    return _change(tickets_root, change)


# Deletes a project, never its conversations: each member goes to Ungrouped as a manual
#   decision, in the same write that removes the project. A project of a repository or folder
#   adds that key to "declined": automatic grouping then leaves its conversations Ungrouped
#   until a person moves one of them into a project without a key (set_project).
# Returns: {"deleted": project record, "moved": [cid, ...]}.
# Errors: ConversationError for an unknown project.
def delete_project(tickets_root: Path | str, project_id: str) -> dict:
    def change(doc):
        p = doc["projects"].pop(project_id, None)
        if p is None:
            raise ConversationError("That project does not exist any more.")
        moved = []
        for cid, rec in doc["conversations"].items():
            if rec["project_id"] == project_id:
                rec.update(project_id="", project_source="manual")
                moved.append(cid)
        # The person's decision: no project is made again for its repository or folder.
        key = signal_of(p["repo"], p["workspace"])
        if key and key not in doc["declined"]:
            doc["declined"].append(key)
        return {"deleted": p, "moved": moved}
    return _change(tickets_root, change)


# Remembers whether a project is shown collapsed in the sidebar.
# Returns: The project record.
# Errors: ConversationError for an unknown project.
def set_collapsed(tickets_root: Path | str, project_id: str, collapsed: bool) -> dict:
    def change(doc):
        p = doc["projects"].get(project_id)
        if p is None:
            raise ConversationError("That project does not exist any more.")
        p["collapsed"] = bool(collapsed)
        return dict(p)
    return _change(tickets_root, change)


# Turns "Share context between conversations" on or off for a project. Off stops automatic
#   retrieval for its conversations at once; nothing is deleted (the derived index and the
#   person's knowledge overrides stay).
# Returns: The project record.
# Errors: ConversationError for an unknown project or a value that is not true or false.
def set_sharing(tickets_root: Path | str, project_id: str, on: bool) -> dict:
    if not isinstance(on, bool):
        raise ConversationError("share_context is true or false")

    def change(doc):
        p = doc["projects"].get(project_id)
        if p is None:
            raise ConversationError("That project does not exist any more.")
        p.update(share_context=on, updated=now())
        return dict(p)
    return _change(tickets_root, change)


# Turns "Use project context" on or off for one conversation. It cannot turn on what its
#   project's setting turned off (harness.context.project_context reads both).
# Returns: The conversation record.
# Errors: ConversationError for an unusable id or kind, or a value that is not true or false.
def set_use_context(tickets_root: Path | str, cid: str, on: bool, *, kind: str = "session") -> dict:
    _cid(cid)
    if not isinstance(on, bool):
        raise ConversationError("use_context is true or false")

    def change(doc):
        rec = _entry(doc, cid, kind)
        rec["use_context"] = on
        return dict(rec)
    return _change(tickets_root, change)


# Records that cid is a clarification, revision or resumed run of another conversation's work
#   (of_kind, of_id: the run or conversation it is about) and, unless a person placed cid,
#   puts it in the project of origin (the original conversation's id; of_id when ""). When the
#   relation is new, cid takes the origin's "use_context".
# Inputs: title, when given, is cid's automatic title (a person's title is kept).
# Returns: The record as written.
# Errors: ConversationError for an unknown relation, kind or id.
def relate(tickets_root: Path | str, cid: str, *, kind: str = "session", relation: str,
           of_kind: str, of_id: str, origin: str = "", title: str = "") -> dict:
    _cid(cid)
    _cid(of_id)
    if relation not in RELATIONS or of_kind not in KINDS:
        raise ConversationError(f"not a relation: {relation!r} of {of_kind!r}")
    origin = _cid(origin) if origin else of_id

    def change(doc):
        rec = _entry(doc, cid, kind)
        link = {"kind": relation, "of": {"kind": of_kind, "id": of_id}, "at": now()}
        src = doc["conversations"].get(origin) or {}
        if not any(r["kind"] == relation and r["of"] == link["of"] for r in rec["relations"]):
            rec["relations"].append(link)
            # A new relation: the record follows its origin's "Use project context" choice.
            if src:
                rec["use_context"] = src.get("use_context") is not False
        if title and rec["title_source"] != "user":
            rec["title"] = " ".join(title.split())[:NAME_MAX]
        if rec["project_source"] != "manual" and src.get("project_id") \
                and doc["settings"].get("auto_group", True):
            rec.update(project_id=src["project_id"], project_source="auto")
        return dict(rec)
    return _change(tickets_root, change)


# Returns: The conversation settings ({"auto_group": bool, ...}).
def settings(tickets_root: Path | str) -> dict:
    return dict(read_all(tickets_root)["settings"])


# Saves conversation settings and keeps the others.
# Inputs: auto_group (bool); the deletion and cleanup settings of
#   harness.decide.conversation_trash (ask_before_delete, auto_cleanup, auto_cleanup_days),
#   checked by its validate_changes.
# Returns: The settings as written.
# Errors: ConversationError for an unknown setting or a value of the wrong shape.
def save_settings(tickets_root: Path | str, **changes) -> dict:
    from harness.decide import conversation_trash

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

    def change(doc):
        doc["settings"].update(changes)
        return dict(doc["settings"])
    return _change(tickets_root, change)


# Returns: A concise title from text (a ticket headline or a request): its first line and
#   sentence, whitespace collapsed, a ticket id prefix ("T-001: ") and trailing full stop
#   removed, cut at a word boundary to at most TITLE_MAX characters ("..." added when cut);
#   "" for empty text.
def title_of(text: str) -> str:
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    flat = " ".join((lines[0] if lines else "").split()).lstrip("# ").strip()
    flat = re.sub(r"^[A-Za-z]+-\d+:\s*", "", flat)
    flat = re.split(r"(?<=[.?!])\s", flat, maxsplit=1)[0].rstrip(".").strip()
    if len(flat) <= TITLE_MAX:
        return flat
    cut = flat[:TITLE_MAX - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or flat[:TITLE_MAX - 3]) + "..."


# The most characters of an automatic conversation title (an ellipsis added when it is cut within
# a clause); the sidebar shortens it further on screen. A clause end before _CLAUSE_MIN is too
# early to say enough.
REQUEST_TITLE_MAX = 64
_CLAUSE_MIN = 32
_CLOSE = {"(": ")", "[": "]", "{": "}"}
# A sentence that only sets the scene ("The repository is empty.", "Currently ..."), a greeting
# or thanks: never a title while the request says more.
_BACKGROUND = re.compile(
    r"^(?:(?:the|this|our|my) (?:repository|repo|project|code ?base|app|application|folder|"
    r"directory|checkout|site|package)\b[^.?!]*\b(?:is|are|has|have|was|contains|uses|already)\b"
    r"|there (?:is|are)\b|currently\b|right now\b|at the moment\b|for context\b|context:|"
    r"background:|note:|fyi\b|(?:hi|hello|hey|thanks|thank you)\b[\s,!.]*(?:there\b)?[\s,!.]*$)",
    re.IGNORECASE)
# Words a request often opens with that a title leaves out.
_ASKING = re.compile(r"^(?:(?:hi|hello|hey)\b[\s,!]*)?(?:please\s+|(?:can|could|would) you\s+"
                     r"(?:please\s+)?|i(?:'d| would) like (?:you )?to\s+|i want (?:you )?to\s+|"
                     r"help me\s+)", re.IGNORECASE)


# Returns: text as plain words: fenced code left out, inline code, emphasis, link targets,
#   headings, quotes and list markers removed, each line's whitespace collapsed.
def _plain_words(text: str) -> list[str]:
    text = re.sub(r"```.*?(?:```|$)", " ", str(text or ""), flags=re.DOTALL)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.replace("`", "")
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", text)
    lines = []
    for ln in text.splitlines():
        ln = re.sub(r"^\s*(?:#+|>+|[-*+]|\d+[.)])\s+", "", ln)
        ln = " ".join(ln.split())
        if ln:
            lines.append(ln)
    return lines


# Returns: A concise automatic title for a conversation from the person's request (or, when
#   there is none, a ticket headline), made without a model: plain words (_plain_words), a
#   ticket id prefix left out, the first sentence that is more than background (_BACKGROUND),
#   its opening request words left out (_ASKING), shortened when longer than REQUEST_TITLE_MAX
#   (_shortened: at a clause end, else at a word with an ellipsis), without trailing punctuation; ""
#   for text with no words or only background.
def request_title(text: str) -> str:
    sentences: list[str] = []
    for ln in _plain_words(text):
        ln = re.sub(r"^[A-Za-z]+-\d+:\s*", "", ln)
        sentences += [s.strip() for s in re.split(r"(?<=[.?!])\s+", ln) if s.strip()]
    if not sentences:
        return ""
    told = [s for s in sentences if not _BACKGROUND.match(s)]
    if not told:
        return ""
    flat = _ASKING.sub("", told[0]).strip()
    if re.match(r"[a-z]+(?:\s|$)", flat):
        flat = flat[:1].upper() + flat[1:]
    if len(flat) > REQUEST_TITLE_MAX:
        flat = _shortened(flat)
    # An ellipsis (and the brackets closed after it) stays; other trailing punctuation goes.
    return flat if "…" in flat[-3:] else flat.rstrip(" .,;:!?-").strip()


# Returns: flat (longer than REQUEST_TITLE_MAX) shortened: to its last clause end (a comma,
#   semicolon or colon followed by a space, or " - ") at or after _CLAUSE_MIN within
#   REQUEST_TITLE_MAX characters, outside brackets and quotes; else to its last whole word that
#   fits, with an ellipsis and the brackets and quotes still open closed after it.
def _shortened(flat: str) -> str:
    head = flat[:REQUEST_TITLE_MAX + 1]
    opened: list[str] = []
    ends: list[int] = []
    for i, ch in enumerate(head[:REQUEST_TITLE_MAX]):
        if ch in _CLOSE:
            opened.append(ch)
        elif opened and ch == _CLOSE[opened[-1]]:
            opened.pop()
        elif ch == '"':
            if opened and opened[-1] == '"':
                opened.pop()
            else:
                opened.append('"')
        if opened or i < _CLAUSE_MIN:
            continue
        if (ch in ",;:" and flat[i + 1:i + 2] == " ") or flat[i:i + 3] == " - ":
            ends.append(i)
    if ends:
        return flat[:ends[-1]].rstrip()
    cut = head[:REQUEST_TITLE_MAX - 1].rsplit(" ", 1)[0] or head[:REQUEST_TITLE_MAX - 1]
    cut = cut.rstrip(" .,;:!?-(")
    still: list[str] = []
    for ch in cut:
        if ch in _CLOSE:
            still.append(_CLOSE[ch])
        elif still and ch == still[-1]:
            still.pop()
        elif ch == '"':
            if still and still[-1] == '"':
                still.pop()
            else:
                still.append('"')
    return cut + "…" + "".join(reversed(still))


# Returns: The grouping key of a conversation's strong signal: "repo:<owner/name>" (lower
#   case) for a GitHub repository, else "workspace:<path>" for an explicitly chosen local
#   folder, else "".
def signal_of(repo: str | None, workspace: str | None) -> str:
    if repo and _REPO.match(repo):
        return "repo:" + repo.lower()
    if workspace and str(workspace).startswith("/"):
        return "workspace:" + str(workspace)
    return ""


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
    cur = read_all(tickets_root)
    if not cur["settings"].get("auto_group", True):
        return []
    convs = cur["conversations"]

    # True when f could change something: never decided, with a signal not yet acted on (an
    # origin counts when it is in a project, is placed in this pass, or the relation is new).
    def open_(f, placing=()):
        rec = convs.get(f["id"]) or {}
        if rec.get("project_source"):
            return False
        if f.get("origin"):
            of = f.get("of") or {}
            known = any(r["of"] == {"kind": of.get("kind"), "id": of.get("id")}
                        for r in rec.get("relations") or [])
            return bool((convs.get(f["origin"]) or {}).get("project_id")) \
                or f["origin"] in placing or (bool(of) and not known)
        sig = "designer" if f.get("designer") else signal_of(f.get("repo"), f.get("workspace"))
        return bool(sig) and rec.get("signal") != sig
    usable = [f for f in found if _ID.match(str(f.get("id") or ""))]
    placing = {f["id"] for f in usable if not f.get("origin") and open_(f)}
    # Migration: a workflow draft (a conversation with Designer) that an earlier
    # turn-time placement filed under a repository's or a folder's project — before
    # drafts stopped carrying a repository — moves to the Workflow drafts folder in
    # this same write. A person's own placement is never moved.
    def stray_draft(f):
        if not f.get("designer"):
            return False
        rec = convs.get(f["id"]) or {}
        sig = str(rec.get("signal") or "")
        return rec.get("project_source") == "auto" and sig.startswith(("repo:", "workspace:"))
    # A chain (a resumed run of a revision of a run) is followed to its end.
    while True:
        more = {f["id"] for f in usable if f.get("origin") and f["id"] not in placing
                and open_(f, placing)}
        if not more:
            break
        placing |= more
    todo = [f for f in usable if f["id"] in placing or stray_draft(f)]
    if not todo:
        return []

    def change(doc):
        if not doc["settings"].get("auto_group", True):
            return []
        placed = []
        by_repo = {p["repo"]: pid for pid, p in doc["projects"].items() if p["repo"]}
        by_ws = {p["workspace"]: pid for pid, p in doc["projects"].items() if p["workspace"]}
        names = {p["name"].lower() for p in doc["projects"].values()}
        # The Designer folder is the one automatic project with no repo and no workspace: every
        # other automatic project comes from a repo or workspace signal, so only this one can have
        # both empty. Conversations with Designer go here instead of a repository's project.
        by_designer = next((pid for pid, p in doc["projects"].items()
                            if p["source"] == "auto" and not p["repo"] and not p["workspace"]), None)
        # Conversations with a signal of their own first, then the ones that follow another,
        # again until none is left to place, so an origin is placed before what follows it.
        own = [f for f in todo if not f.get("origin")]
        rest = [f for f in todo if f.get("origin")]
        order = list(own)
        while rest:
            ready = [f for f in rest if f["origin"] not in {x["id"] for x in rest}]
            ready = ready or rest
            order += ready
            rest = [f for f in rest if f not in ready]
        for f in order:
            rec = _entry(doc, f["id"], f.get("kind") or "session")
            if f.get("designer") and rec.get("project_source") == "auto" \
                    and str(rec.get("signal") or "").startswith(("repo:", "workspace:")):
                # The migration above: the draft keeps its record, only its placement
                # moves, to the folder every conversation with Designer belongs to.
                rec["signal"] = "designer"
                if by_designer is None:
                    by_designer = _new_project(doc, "Workflow drafts", source="auto")["id"]
                rec.update(project_id=by_designer, project_source="auto")
                placed.append(f["id"])
                continue
            if rec["project_source"]:
                continue
            if f.get("origin"):
                of = f.get("of") or {}
                if f.get("relation") in RELATIONS and of.get("kind") in KINDS \
                        and _ID.match(str(of.get("id") or "")) \
                        and not any(r["of"] == {"kind": of["kind"], "id": of["id"]}
                                    for r in rec["relations"]):
                    rec["relations"].append({"kind": f["relation"], "of": {
                        "kind": of["kind"], "id": of["id"]}, "at": now()})
                src = doc["conversations"].get(f["origin"]) or {}
                if src.get("project_id"):
                    rec.update(project_id=src["project_id"], project_source="auto")
                    placed.append(f["id"])
                continue
            if f.get("designer"):
                rec["signal"] = "designer"
                if by_designer is None:
                    by_designer = _new_project(doc, "Workflow drafts", source="auto")["id"]
                rec.update(project_id=by_designer, project_source="auto")
                placed.append(f["id"])
                continue
            sig = signal_of(f.get("repo"), f.get("workspace"))
            if not sig:
                continue
            rec["signal"] = sig
            if sig in doc["declined"]:
                continue
            kind, _, key = sig.partition(":")
            pid = (by_repo if kind == "repo" else by_ws).get(key)
            if pid is None:
                label = (f.get("repo") or "").split("/")[-1] if kind == "repo" \
                    else Path(key).name or key
                if label.lower() in names and kind == "repo":
                    label = f.get("repo") or label
                p = _new_project(doc, label[:NAME_MAX] or "Project", source="auto",
                                 repo=key if kind == "repo" else "",
                                 workspace=key if kind == "workspace" else "")
                pid = p["id"]
                (by_repo if kind == "repo" else by_ws)[key] = pid
                names.add(p["name"].lower())
            rec.update(project_id=pid, project_source="auto")
            placed.append(f["id"])
        return placed
    return _change(tickets_root, change)
