# harness/runtime/request_settings.py
# Purpose: Reads and saves the model request limits per run and per Task Planner conversation (Settings, Execution).
# Used by: harness.cli, harness.runtime.token_settings, harness.subscription.request_budget,
#   harness.subscription.planning_requests, harness.ui.server.
# Settings > Execution, kept in <config dir>/run-requests.json:
#     {"version": 1, "ceiling": 500, "margin_pct": 50, "fallback": 100,
#      "ask_above_pct": 100, "planning": 100, "revisions": 5, "saved_at": <time>,
#      "tokens": {...}}
# ("tokens" belongs to harness.runtime.token_settings.) This module only stores the numbers;
# the readers apply them:
# - ceiling: the most model requests one run or resume can be given, all agents together.
#   harness.cli refuses a larger limit even with the person's approval.
# - A new run's initial allowance (harness.subscription.request_budget.for_new_run): the
#   workflow's expected requests plus margin_pct, at least MINIMUM, or fallback when the
#   workflow's calls cannot be listed; held to the ceiling.
# - A limit above the allowance plus ask_above_pct (request_budget.approve_above, held to the
#   ceiling) needs explicit approval (--approve-larger-budget), recorded with the run. Saving
#   these settings approves nothing.
# - planning: model requests per Task Planner conversation before Start
#   (harness.subscription.planning_requests).
# - revisions: the most revisions one task may have after Request changes
#   (harness.record.revision.cap_refusal), so a task is never restarted without end.
# Reading or saving sends nothing to any provider.

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

from harness.runtime import private_json

NAME = "run-requests.json"
LOCK = "run-requests.lock"
# Defaults from recorded live runs: the largest single run used 286 requests and its lineage
# of six runs 371, so 500 lets each finish and stops a runaway at a known number. Against the
# expected figure, recorded runs used at most about a third more (margin 50%). The fallback of
# 100 is about two real rounds. Asking above +100% means twice the allowance, three times the
# expected use, more than any recorded run needed.
CEILING_DEFAULT = 500
CEILING_MIN, CEILING_MAX = 10, 10000
MARGIN_DEFAULT, FALLBACK_DEFAULT, ASK_ABOVE_DEFAULT = 50, 100, 100
PCT_MAX = 1000
# Model requests per Task Planner conversation (before Start), every turn,
# retry, search and picture reading of it (harness.subscription.
# planning_requests says why 100).
PLANNING_DEFAULT, PLANNING_MIN, PLANNING_MAX = 100, 5, 1000
# Revisions per task after Request changes: enough for a few rounds of feedback, and a
# stop to a loop of restarts.
REVISIONS_DEFAULT, REVISIONS_MIN, REVISIONS_MAX = 5, 1, 50
# No initial allowance below this: one real call has used up to 20 requests
# (a recorded Documentation call), and the stand-in journey's whole path 30.
MINIMUM = 30
# The settings handed to a sandboxed run by its supervisor (harness.cli, through handoff):
# the sandbox hides the configuration folder (as harness.runtime.search_settings.ENV). Any
# process that sets this variable changes what current() returns.
ENV = "HASKAP_RUN_REQUESTS_SETTINGS"


# The request settings as read, immutable. saved is True when at least one field was in the
# file or ENV; each field not there keeps its default. problems names each saved value that
# could not be used, with the value used instead (_of); source is "env" when read from ENV,
# else "file". Neither is saved.
@dataclass(frozen=True)
class Settings:
    ceiling: int = CEILING_DEFAULT
    saved: bool = False
    saved_at: float = 0.0
    margin_pct: int = MARGIN_DEFAULT
    fallback: int = FALLBACK_DEFAULT
    ask_above_pct: int = ASK_ABOVE_DEFAULT
    planning: int = PLANNING_DEFAULT
    revisions: int = REVISIONS_DEFAULT
    problems: tuple = ()
    source: str = "file"

    # Returns the settings for the page: every value, MINIMUM, whether saved, the defaults,
    # the allowed ranges and "notice" (saved values that could not be used, ENV; "" if none).
    def view(self) -> dict:
        notice = " ".join(x for x in (
            private_json.problems_note(NAME, self.problems),
            private_json.env_note(ENV)) if x)
        return {"ceiling": self.ceiling, "margin_pct": self.margin_pct,
                "fallback": self.fallback, "ask_above_pct": self.ask_above_pct,
                "planning": self.planning, "revisions": self.revisions,
                "minimum": MINIMUM, "saved": self.saved, "default": CEILING_DEFAULT,
                "defaults": {k: v[2] for k, v in FIELDS.items()},
                "limits": {"min": CEILING_MIN, "max": CEILING_MAX, "pct_max": PCT_MAX,
                           "planning": {"min": PLANNING_MIN, "max": PLANNING_MAX}},
                "notice": notice}


# Each setting, the whole numbers it may be, and its default.
FIELDS = {"ceiling": (CEILING_MIN, CEILING_MAX, CEILING_DEFAULT),
          "margin_pct": (0, PCT_MAX, MARGIN_DEFAULT),
          "fallback": (CEILING_MIN, CEILING_MAX, FALLBACK_DEFAULT),
          "ask_above_pct": (0, PCT_MAX, ASK_ABOVE_DEFAULT),
          "planning": (PLANNING_MIN, PLANNING_MAX, PLANNING_DEFAULT),
          "revisions": (REVISIONS_MIN, REVISIONS_MAX, REVISIONS_DEFAULT)}


# Returns the settings file path: <config dir>/run-requests.json.
def _path():
    return private_json.config_dir() / NAME


# Returns whether v is an int (not a bool) inside the range FIELDS gives for name.
# Errors: KeyError for a name not in FIELDS.
def _valid(v, name: str = "ceiling") -> bool:
    lo, hi, _ = FIELDS[name]
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


# Each field's label on Settings > Execution, as a problem names it.
WORDS = {"ceiling": "Most a run can be given",
         "margin_pct": "Safety margin over the expected use (%)",
         "fallback": "Allowance when there is no reliable estimate",
         "ask_above_pct": "Ask before more than the allowance plus (%)",
         "planning": "Model requests per conversation (Task Planner)",
         "revisions": "Revisions per task (Request changes)"}


# Converts a settings dict to Settings. A missing field reads as its default. A field that is
# there but is not a whole number in its range (a string, null, a float, NaN, an infinity, a
# negative or too large number) reads as the lowest value FIELDS allows, the strictest limit,
# never the default or a larger one, and is named in problems. No cross-field check is made
# (fallback may exceed ceiling).
# Returns: Settings(saved=True, ...) when at least one field is there, else Settings() (all
#   defaults, saved False).
# A saved_at that is not a number reads as 0.
def _of(doc: dict, source: str = "file") -> Settings:
    got: dict = {}
    problems: list[str] = []
    for k, (lo, hi, _d) in FIELDS.items():
        if k not in doc:
            continue
        v = private_json.whole(doc[k], lo, hi)
        if v is None:
            v = lo
            problems.append(f"\"{WORDS[k]}\" is not a whole number from {lo} to {hi}, so {lo} "
                            "is used")
        got[k] = v
    if not got:
        return Settings(source=source)
    return Settings(saved=True, saved_at=private_json.number(doc.get("saved_at")),
                    problems=tuple(problems), source=source, **got)


# Returns the settings in effect for this process.
# Returns: Settings from the JSON in ENV when it is set and parses to an object; otherwise
#   from the file; Settings() when the file is missing, unreadable or not an object. ENV that
#   does not parse to an object is ignored and the file is read.
def current() -> Settings:
    handed = os.environ.get(ENV)
    if handed:
        try:
            doc = json.loads(handed)
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            return _of(doc, "env")
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return Settings()
    return _of(doc) if isinstance(doc, dict) else Settings()


# Returns the current settings as the JSON string for ENV: every field and saved_at, or "{}"
# when nothing valid was saved (current() then reads defaults inside the sandbox).
def handoff() -> str:
    s = current()
    return json.dumps({**{k: getattr(s, k) for k in FIELDS}, "saved_at": s.saved_at}
                      if s.saved else {}, sort_keys=True)


# Saves Settings > Execution "Model requests per run".
# Inputs: changes is a dict with at least one of ceiling and fallback (10 to 10000),
#   margin_pct and ask_above_pct (0 to 1000), planning (5 to 1000), revisions (1 to 50). Other
#   keys are ignored.
# Returns: {"ok": True, "settings": current().view()}; {"ok": False, "error"} when changes is
#   not a dict or has none of the fields; {"ok": False, "errors": {field: reason}, "error"}
#   when any given value is out of range. Nothing is written on a refusal.
# Errors: OSError through private_json.write_json.
# Side effects: Holds the run-requests.lock flock; rewrites the file from the file as saved
#   (never from ENV or current()) with version 1, the given fields and saved_at now. Every
#   other key (the fields not given, an unusable one included, and tokens) is written back as
#   it was. With ENV set, the saved values apply once ENV is removed.
def save(changes) -> dict:
    if not isinstance(changes, dict) or not any(k in changes for k in FIELDS):
        return {"ok": False, "error": "send the setting as an object with "
                                      + ", ".join(FIELDS)}
    errors = {k: f"must be a whole number from {FIELDS[k][0]} to {FIELDS[k][1]}"
              for k in FIELDS if k in changes and not _valid(changes[k], k)}
    if errors:
        return {"ok": False, "errors": errors,
                "error": "; ".join(f"{k}: {v}" for k, v in errors.items())}
    with private_json.locked(LOCK):
        try:
            old = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            old = {}
        doc = {**(old if isinstance(old, dict) else {}), "version": 1,
               **{k: changes[k] for k in FIELDS if k in changes}, "saved_at": time.time()}
        private_json.write_json(_path(), doc)
    return {"ok": True, "settings": current().view()}


__all__ = ("CEILING_DEFAULT", "ENV", "FIELDS", "MINIMUM", "PLANNING_DEFAULT", "Settings",
           "current", "handoff", "save")
