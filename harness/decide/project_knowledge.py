# harness/decide/project_knowledge.py
# Purpose: Keeps a person's corrections and choices about a project's knowledge items (correct, exclude, mark outdated, remove), apart from every conversation and run record.
# Used by: harness.context.project_context, harness.ui.conversation_care, harness.ui.project_context_view.
# The project knowledge view and the Task Planner's project context are computed from the
# derived index (harness.context.project_index); what a person decides about one of its items
# is kept here, keyed by the item's stable key ("s:<session id>:..." or "r:<run id>:..."),
# so a rebuilt index keeps it. One JSON document, <tickets>/project_knowledge.json:
#   {"v": 1, "overrides": {<item key>: {"action": "correct" | "exclude" | "outdated" |
#    "remove", "text" (the correction, only for correct), "project_id", "at", "by"}}}
# Nothing here changes a session file or a run record: a correction is supplied in place of
# the original text, the original stays where it was said. Every change is one locked read,
# change and atomic replace; a damaged file is kept beside it and reads as no overrides.

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
from pathlib import Path

from harness import paths as _paths
from harness.runtime import private_json

STORE_NAME = "project_knowledge.json"
_LOCK_NAME = ".project_knowledge.lock"
FORMAT_VERSION = 1
ACTIONS = ("correct", "exclude", "outdated", "remove")
TEXT_MAX = 1600
KEY_MAX = 300
_KEY = re.compile(r"^[sr]:[A-Za-z0-9_-]{1,64}:[^\s]{1,230}$")
_PID = re.compile(r"^prj-[0-9a-f]{10}$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


# A key, action or correction this store cannot use.
class KnowledgeError(ValueError):
    pass


# Returns: The store's path, <tickets_root>/project_knowledge.json.
def store_path(tickets_root: Path | str) -> Path:
    return Path(tickets_root) / STORE_NAME


# Holds an exclusive flock on <tickets_root>/.project_knowledge.lock for the with block.
# Errors: harness.paths.RealDataRefused under a test for a root outside the test's own;
#   OSError through mkdir, open or flock.
@contextlib.contextmanager
def _locked(tickets_root: Path | str):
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


# Returns: key when it is an item key this store accepts.
# Errors: KnowledgeError otherwise.
def _key(key: object) -> str:
    if not isinstance(key, str) or len(key) > KEY_MAX or not _KEY.match(key):
        raise KnowledgeError(f"not a knowledge item key: {str(key)[:80]!r}")
    return key


# Returns: The usable override in raw, or None.
def _override(raw: object) -> dict | None:
    if not isinstance(raw, dict) or raw.get("action") not in ACTIONS:
        return None
    text = raw.get("text") if isinstance(raw.get("text"), str) else ""
    if raw["action"] == "correct" and not text.strip():
        return None
    pid = raw.get("project_id") if isinstance(raw.get("project_id"), str) else ""
    at = raw.get("at") if isinstance(raw.get("at"), str) and _STAMP.match(raw["at"]) else ""
    return {"action": raw["action"],
            "text": text[:TEXT_MAX] if raw["action"] == "correct" else "",
            "project_id": pid if _PID.match(pid) else "", "at": at, "by": "you"}


# Reads and normalises the store; a missing file has no overrides.
# Returns: {"v", "overrides"}.
# Errors: KnowledgeError for a file that exists but cannot be read, is not JSON or is not a
#   version-1 document.
def _load(tickets_root: Path | str) -> dict:
    try:
        text = store_path(tickets_root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"v": FORMAT_VERSION, "overrides": {}}
    except OSError as exc:
        raise KnowledgeError(f"{STORE_NAME} cannot be read: {exc}") from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise KnowledgeError(f"{STORE_NAME} is not JSON") from exc
    if not isinstance(raw, dict) or raw.get("v") != FORMAT_VERSION \
            or not isinstance(raw.get("overrides"), dict):
        raise KnowledgeError(f"{STORE_NAME} is not a version {FORMAT_VERSION} store")
    out = {}
    for k, v in raw["overrides"].items():
        o = _override(v)
        if o is not None and isinstance(k, str) and _KEY.match(k):
            out[k] = o
    return {"v": FORMAT_VERSION, "overrides": out}


# Returns: {"overrides": {key: override}, "problem"}; a damaged file reads as no overrides
#   with its problem said, never as an error.
def read(tickets_root: Path | str) -> dict:
    try:
        return {"overrides": _load(tickets_root)["overrides"], "problem": ""}
    except KnowledgeError as exc:
        return {"overrides": {}, "problem": str(exc)}


# Runs fn on the document under the lock and writes it whole, atomically.
# Returns: fn's result.
# Errors: KnowledgeError from fn (nothing written); OSError from the write.
# Side effects: A damaged store is kept beside it as project_knowledge.json.damaged-<time>.
def _change(tickets_root: Path | str, fn):
    from harness.decide.conversations import now

    path = store_path(tickets_root)
    with _locked(tickets_root):
        try:
            doc = _load(tickets_root)
        except KnowledgeError:
            os.replace(path, path.with_name(f"{STORE_NAME}.damaged-{now().replace(':', '')}"))
            doc = {"v": FORMAT_VERSION, "overrides": {}}
        out = fn(doc)
        private_json.write_json(path, doc)
        return out


# Records a person's decision about item key.
# Inputs: action among ACTIONS; text, for "correct", the corrected words (at most TEXT_MAX
#   characters); project_id, the project the item was shown in.
# Returns: The override as written.
# Errors: KnowledgeError for an unusable key, action or correction.
def set_override(tickets_root: Path | str, key: str, action: str, *, text: str = "",
                 project_id: str = "") -> dict:
    from harness.decide.conversations import now

    _key(key)
    if action not in ACTIONS:
        raise KnowledgeError(f"not a knowledge action: {action!r}")
    flat = " ".join(str(text or "").split()) if action == "correct" else ""
    if action == "correct" and not flat:
        raise KnowledgeError("Type the correction first.")
    if len(flat) > TEXT_MAX:
        raise KnowledgeError(f"Use at most {TEXT_MAX} characters.")
    o = _override({"action": action, "text": flat, "project_id": project_id, "at": now()})

    def change(doc):
        doc["overrides"][key] = o
        return dict(o)
    return _change(tickets_root, change)


# Removes the person's decision about item key ("Restore").
# Returns: True when there was one.
# Errors: KnowledgeError for an unusable key.
def clear(tickets_root: Path | str, key: str) -> bool:
    _key(key)
    return _change(tickets_root, lambda doc: doc["overrides"].pop(key, None) is not None)


# Drops the overrides of a conversation deleted permanently: every key starting with one of
#   prefixes ("s:<session id>:", "r:<run id>:").
# Returns: The number dropped. Writes nothing when none matches.
def forget_conversation(tickets_root: Path | str, keys_prefixes: list[str]) -> int:
    prefixes = tuple(p for p in keys_prefixes if isinstance(p, str) and p)
    if not prefixes:
        return 0
    if not any(k.startswith(prefixes) for k in read(tickets_root)["overrides"]):
        return 0

    def change(doc):
        gone = [k for k in doc["overrides"] if k.startswith(prefixes)]
        for k in gone:
            del doc["overrides"][k]
        return len(gone)
    return _change(tickets_root, change)
