# harness/runtime/ui_target.py
# Purpose: Keeps the repository chosen last on the start page, so the next UI start can choose it again.
# Used by: harness.ui.server, harness.ui.plan_runs.
# The file is <state dir>/ui-target.json. harness.ui.server.UIState.restore_target reads it
# at start and chooses the repository again only if it passes the same checks as a new
# choice. It holds the repository path, the test command chosen with it and, for a
# repository chosen from GitHub, its owner/name and branch. It never holds a token.
# Beside that choice it keeps, for each project, the files its runs may not change as the
# person gave them last (protected, keep_protected): another choice, or none, leaves them.

from __future__ import annotations

import json
import os
import time
from pathlib import Path

NAME = "ui-target.json"
# (Held while the file is read and written again: two windows may keep something at once.)
LOCK = "ui-target.lock"


# Returns the path of the kept choice: <state dir>/ui-target.json.
def path() -> Path:
    from harness import paths

    return paths.state_dir() / NAME


# Keeps a repository as the one chosen last.
# Inputs: path_ is the repository path; test_command is the command chosen with it;
#   github, when given, is {"full_name", "branch"} for a repository chosen from GitHub
#   (other keys are dropped, values are converted to str).
# Returns: Nothing.
# Errors: OSError through private_json.write_json when the file cannot be written.
# Side effects: Replaces the file atomically with mode 0600 and records chosen_at (time.time()).
def remember(path_: str, test_command: str = "", github: dict | None = None) -> None:
    from harness.runtime import private_json

    doc = {"path": str(path_), "test_command": str(test_command or ""), "chosen_at": time.time()}
    if github:
        doc["github"] = {k: str(github.get(k) or "") for k in ("full_name", "branch")}
    with private_json.locked(LOCK):
        private_json.write_json(path(), {**doc, **_lists()})


# Deletes the kept choice (used on a GitHub Disconnect); a missing file is not an error.
# Errors: OSError when the file exists and cannot be removed or written.
def forget() -> None:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        if (kept := _lists()):
            private_json.write_json(path(), kept)
        else:
            path().unlink(missing_ok=True)


# Returns: The file as it is, {} when it is missing, unreadable or no JSON object.
def _doc() -> dict:
    try:
        doc = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: {"protected": {project folder: entries}} as the file has it, {} when it has none.
def _lists() -> dict:
    got = _doc().get("protected")
    return {"protected": got} if isinstance(got, dict) and got else {}


# Returns: The names of ``folder`` in ``kept``: its own first, then any other way to write the same folder (by a link).
def _same(kept: dict, folder: str) -> list[str]:
    here = os.path.realpath(folder) if folder else ""
    return [k for k in ([folder] if folder in kept else []) + [
        k for k in kept if here and k != folder and os.path.realpath(k) == here]]


# Returns: The files, folders and patterns a run on project ``folder`` may not change, as the person gave them
#   last; [] for none.
def protected(folder: str) -> list[str]:
    kept = _lists().get("protected", {})
    got = kept.get(next(iter(_same(kept, str(folder))), ""))
    return [x for x in got if isinstance(x, str) and x] if isinstance(got, list) else []


# Keeps ``entries`` as the ones of project ``folder``, in place of those before; none takes them away.
# Errors: OSError when the file cannot be written.
def keep_protected(folder: str, entries: list[str]) -> None:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        kept = _lists().get("protected", {})
        kept = {**{k: v for k, v in kept.items() if k not in _same(kept, str(folder))}, str(folder): list(entries)}
        doc = {**_doc(), "protected": {k: v for k, v in kept.items() if v}}
        if doc != _doc() and (doc["protected"] or len(doc) > 1 or path().exists()):
            private_json.write_json(path(), doc)


# Reads the kept choice.
# Returns: The stored dict ({"path", "test_command", "chosen_at", "github"?}, not otherwise
#   validated), or None when the file is missing, unreadable, not a JSON object, or has no
#   non-empty string "path".
def read() -> dict | None:
    doc = _doc()
    return doc if isinstance(doc.get("path"), str) and doc["path"] else None
