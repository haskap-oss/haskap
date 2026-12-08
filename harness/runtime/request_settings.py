# harness/runtime/request_settings.py
# Purpose: Reads the number of model requests one conversation with Haskap may make.
# Used by: harness.haskap_agents.conversation (Conversation.request_allowance),
#   harness.runtime.request_limit and harness.runtime.token_settings (the file's name and lock).
# Kept in <config dir>/run-requests.json, beside the other request settings:
#     {"version": 1, "planning": 100, "request_limit": ..., "tokens": {...}}
# ("request_limit" belongs to harness.runtime.request_limit, "tokens" to
# harness.runtime.token_settings.) Nothing on the page sets "planning": it is read from the file
# as it was written by hand, else its default.
# Reading sends nothing to any provider.

from __future__ import annotations

import json
from dataclasses import dataclass

from harness.runtime import private_json

NAME = "run-requests.json"
LOCK = "run-requests.lock"
# Model requests per conversation with Haskap: every turn, retry, search and picture reading
# of it (harness.haskap_agents.conversation).
PLANNING_DEFAULT, PLANNING_MIN, PLANNING_MAX = 100, 5, 1000


# The request settings as read, immutable.
@dataclass(frozen=True)
class Settings:
    planning: int = PLANNING_DEFAULT


# Returns the settings file path: <config dir>/run-requests.json.
def _path():
    return private_json.config_dir() / NAME


# Converts a settings dict to Settings. A missing "planning" reads as its default; one that is
# there but is not a whole number from PLANNING_MIN to PLANNING_MAX (a string, null, a float,
# NaN, an infinity, a negative or too large number) reads as PLANNING_MIN, the strictest limit,
# never the default or a larger one.
def _of(doc: dict) -> Settings:
    if "planning" not in doc:
        return Settings()
    v = private_json.whole(doc["planning"], PLANNING_MIN, PLANNING_MAX)
    return Settings(planning=PLANNING_MIN if v is None else v)


# Returns the settings in effect: from the file; Settings() when the file is missing,
#   unreadable or not an object.
def current() -> Settings:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return Settings()
    return _of(doc) if isinstance(doc, dict) else Settings()


__all__ = ("LOCK", "NAME", "PLANNING_DEFAULT", "Settings", "current")
