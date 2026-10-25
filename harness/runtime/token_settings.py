# harness/runtime/token_settings.py
# Purpose: Reads and saves the task token usage limit (Settings, Execution).
# Used by: harness.cli, harness.subscription.token_enforcement, harness.ui.server.
# One number, kept beside the request settings in <config dir>/run-requests.json under "tokens":
#     {..., "tokens": {"task_limit": 8000000, "saved_at": <time>}}
# task_limit is the input tokens all model requests of one task may carry together (each
# request re-sends its conversation): a run and every resume that continues it, a resume
# getting only what is left (tokens_before in its ledger, harness.cli._record_token_lineage).
# This module only stores the number. How each connection holds it, hard or best effort, is
# harness.subscription.token_enforcement (TASK_LIMIT). There is no context or output limit
# here: context use is each agent profile's Context management (harness.runtime.context_strategy).
# Default 8,000,000: the largest recorded run (286 requests) carried 4,045,406 input tokens;
# twice that lets it finish and stops a task that re-sends very large contexts.
# Reading or saving sends nothing to any provider.

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

from harness.runtime import private_json, request_settings

KEY = "tokens"
TASK_DEFAULT = 8_000_000
FIELDS = {"task_limit": (500_000, 200_000_000, TASK_DEFAULT)}
LABEL = "Task token usage limit"
# The setting handed to a sandboxed run by its supervisor (harness.cli, through handoff):
# the sandbox hides the configuration folder (as request_settings.ENV). Any process that
# sets this variable changes what current() returns.
ENV = "HASKAP_RUN_TOKENS_SETTINGS"


# The token setting as read, immutable. saved is True when a "tokens" object with task_limit
# (or a "tokens" value that is not an object) was read. problems names a saved value that could
# not be used, with the value used instead (_of); source is "env" when read from ENV, else
# "file". Neither is saved.
@dataclass(frozen=True)
class Settings:
    task_limit: int = TASK_DEFAULT
    saved: bool = False
    saved_at: float = 0.0
    problems: tuple = ()
    source: str = "file"

    # Returns the setting for the page: the value, whether saved, the default, the range and
    # "notice" (a saved value that could not be used, ENV; "" if none).
    def view(self) -> dict:
        lo, hi, d = FIELDS["task_limit"]
        notice = " ".join(x for x in (
            private_json.problems_note(request_settings.NAME, self.problems),
            private_json.env_note(ENV)) if x)
        return {"task_limit": self.task_limit, "saved": self.saved,
                "defaults": {"task_limit": d}, "limits": {"task_limit": {"min": lo, "max": hi}},
                "notice": notice}


# Returns the shared settings file path: <config dir>/run-requests.json.
def _path():
    return private_json.config_dir() / request_settings.NAME


# Returns whether v is an int (not a bool) inside the range FIELDS gives for name.
def _valid(v, name: str) -> bool:
    lo, hi, _ = FIELDS[name]
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


# Converts the "tokens" object to Settings.
# Returns: Settings() (the default, saved False) when doc is None (missing) or an object
#   without task_limit; Settings(saved=True) with its task_limit when that is a whole number in
#   range. A doc that is not an object, or a task_limit that is not a whole number in range (a
#   string, null, a float, NaN, an infinity, a negative or too large number), reads as the
#   lowest allowed limit, the strictest, never the default, and is named in problems.
# A saved_at that is not a number reads as 0.
def _of(doc, source: str = "file") -> Settings:
    lo, hi, _d = FIELDS["task_limit"]
    if doc is None or (isinstance(doc, dict) and "task_limit" not in doc):
        return Settings(source=source)
    v = private_json.whole(doc.get("task_limit"), lo, hi) if isinstance(doc, dict) else None
    if v is None:
        why = f"\"{LABEL}\" is not a whole number from {lo:,} to {hi:,}, so {lo:,} is used"
        return Settings(task_limit=lo, saved=True, source=source, problems=(why,))
    return Settings(task_limit=v, saved=True, source=source,
                    saved_at=private_json.number(doc.get("saved_at")))


# Returns the whole settings file as a dict; {} when missing, unreadable or not an object.
def _file() -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns the setting in effect for this process.
# Returns: When ENV is set (non-empty), the setting from its JSON as _of reads it, or
#   Settings() (the default) when it does not parse; the file is then not read. Otherwise the
#   file's "tokens" object as _of reads it.
def current() -> Settings:
    handed = os.environ.get(ENV)
    if handed:
        try:
            return _of(json.loads(handed), "env")
        except ValueError:
            return Settings(source="env")
    return _of(_file().get(KEY))


# Returns the current setting as the JSON string for ENV: {"task_limit", "saved_at"}, or "{}"
# when nothing valid was saved (current() then reads the default inside the sandbox).
def handoff() -> str:
    s = current()
    return json.dumps({"task_limit": s.task_limit, "saved_at": s.saved_at} if s.saved else {},
                      sort_keys=True)


# Saves the task token usage limit.
# Inputs: changes is a dict with task_limit, an int from 500,000 to 200,000,000.
# Returns: {"ok": True, "settings": current().view()}; {"ok": False, "error"} when changes is
#   not a dict or has no task_limit; {"ok": False, "errors": {"task_limit": reason}, "error"}
#   when the value is out of range. Nothing is written on a refusal.
# Errors: OSError through private_json.write_json.
# Side effects: Holds request_settings.LOCK (the same file's lock); rewrites the file as saved
#   (never from ENV or current()) with "tokens" replaced and every other key (the request
#   settings) kept; adds version 1 if missing.
def save(changes) -> dict:
    if not isinstance(changes, dict) or "task_limit" not in changes:
        return {"ok": False, "error": "send the setting as an object with task_limit"}
    if not _valid(changes["task_limit"], "task_limit"):
        lo, hi, _ = FIELDS["task_limit"]
        why = f"must be a whole number from {lo:,} to {hi:,}"
        return {"ok": False, "errors": {"task_limit": why}, "error": f"{LABEL}: {why}"}
    with private_json.locked(request_settings.LOCK):
        doc = _file()
        doc[KEY] = {"task_limit": changes["task_limit"], "saved_at": time.time()}
        doc.setdefault("version", 1)
        private_json.write_json(_path(), doc)
    return {"ok": True, "settings": current().view()}


__all__ = ("ENV", "FIELDS", "KEY", "LABEL", "TASK_DEFAULT", "Settings", "current", "handoff",
           "save")
