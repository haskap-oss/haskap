# harness/runtime/ui_target.py
# Purpose: Keeps the repository chosen last on the start page, so the next UI start can choose it again.
# Used by: harness.ui.server.
# The file is <state dir>/ui-target.json. harness.ui.server.UIState.restore_target reads it
# at start and chooses the repository again only if it passes the same checks as a new
# choice. It holds the repository path, the test command chosen with it and, for a
# repository chosen from GitHub, its owner/name and branch. It never holds a token.

from __future__ import annotations

import json
import time
from pathlib import Path

NAME = "ui-target.json"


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
    private_json.write_json(path(), doc)


# Deletes the kept choice (used on a GitHub Disconnect); a missing file is not an error.
# Errors: OSError when the file exists and cannot be removed.
def forget() -> None:
    path().unlink(missing_ok=True)


# Reads the kept choice.
# Returns: The stored dict ({"path", "test_command", "chosen_at", "github"?}, not otherwise
#   validated), or None when the file is missing, unreadable, not a JSON object, or has no
#   non-empty string "path".
def read() -> dict | None:
    try:
        doc = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("path"), str) or not doc["path"]:
        return None
    return doc
