# harness/memory/settings.py
# Purpose: The owner's choices for project memory (Settings, Memory): whether memory is on for
#   a project (with the default for projects not chosen yet), whether guests in a planning chat
#   are given facts only or decisions and notes too, and which kinds of fact are kept.
# Used by: harness.memory (what is kept and given), harness.ui.memory_routes (the Settings
#   page), tests/memory.
#
# Kept in <config dir>/memory-settings.json:
#     {"version": 1, "default_on": true, "projects": {"<project path>": false},
#      "guests": "facts" | "facts_and_decisions", "kinds": {"decision": false, ...}}
# "default_on" is the setting a project starts with (Settings, Memory: "Memory for new
# projects"); changing it gives every project Haskap lists its current setting as its own
# first, so the change only ever applies to new ones.
# Memory is on by default: what it keeps is only what Haskap verified from its own run records
# and what the person decided or asked to keep, it stays on this computer, and it is given only
# to the person's own connection inside the tasks Haskap writes; turning it off for a project
# (or one run) is one click. A value that cannot be read reads as the default and says so.

from __future__ import annotations

import json
import time

from harness.memory.store import KINDS
from harness.runtime import private_json

NAME = "memory-settings.json"
LOCK = "memory-settings.lock"
DEFAULT_ON = True
# What guests are given: facts Haskap verified (the default: guests start cold), or those and
# the person's decisions and notes too.
GUESTS = {"facts": "Facts Haskap verified only",
          "facts_and_decisions": "Facts, and your decisions and notes too"}
DEFAULT_GUESTS = "facts"


def _read() -> dict:
    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The settings now: {"default_on", "projects" ({path: bool}), "guests", "kinds"
#   ({kind: bool}, every kind), "problem" (a saved value that could not be used, or "")}.
def current() -> dict:
    doc = _read()
    problems = []
    default_on = doc.get("default_on", DEFAULT_ON)
    if not isinstance(default_on, bool):
        problems.append("the default for new projects")
        default_on = DEFAULT_ON
    projects = {str(k): v for k, v in (doc.get("projects") or {}).items()
                if isinstance(v, bool)} if isinstance(doc.get("projects"), dict) else {}
    guests = doc.get("guests", DEFAULT_GUESTS)
    if guests not in GUESTS:
        problems.append("what guests are given")
        guests = DEFAULT_GUESTS
    saved = doc.get("kinds") if isinstance(doc.get("kinds"), dict) else {}
    kinds = {k: saved.get(k) if isinstance(saved.get(k), bool) else True for k in KINDS}
    return {"default_on": default_on, "projects": projects, "guests": guests, "kinds": kinds,
            "problem": ("Some saved memory settings could not be read (" + ", ".join(problems)
                        + "), so their defaults apply." if problems else "")}


# Returns: Whether memory is on for ``project`` (its resolved path; "" is no project: off).
def is_on(project: str, now: dict | None = None) -> bool:
    if not project:
        return False
    now = now or current()
    return bool(now["projects"].get(project, now["default_on"]))


# Returns: The kinds kept now.
def kinds_on(now: dict | None = None) -> tuple[str, ...]:
    now = now or current()
    return tuple(k for k, on in now["kinds"].items() if on)


# Saves the choices given (each optional): ``default_on``, ``project`` with ``on``, ``guests``,
#   ``kinds`` ({kind: bool}); ``keep`` (project keys): with ``default_on``, each of these that
#   has no setting of its own keeps the one it has now (so changing the setting for new
#   projects changes no project already listed: Settings, Memory says each row is its own).
# Returns: {"ok": True, "settings": current()} or {"ok": False, "error"} with nothing written.
def save(*, default_on=None, project: str = "", on=None, guests=None, kinds=None,
         keep=()) -> dict:
    if default_on is not None and not isinstance(default_on, bool):
        return {"ok": False, "error": "Say on or off for new projects."}
    if project and not isinstance(on, bool):
        return {"ok": False, "error": "Say on or off for the project."}
    if guests is not None and guests not in GUESTS:
        return {"ok": False, "error": "Choose what guests are given."}
    if kinds is not None and (not isinstance(kinds, dict) or any(
            k not in KINDS or not isinstance(v, bool) for k, v in kinds.items())):
        return {"ok": False, "error": "Choose which kinds of fact are kept."}
    with private_json.locked(LOCK):
        now = current()
        out = {"version": 1, "default_on": now["default_on"], "projects": now["projects"],
               "guests": now["guests"], "kinds": now["kinds"], "saved_at": time.time()}
        if default_on is not None:
            # The projects listed now keep what they have: only new ones follow the change.
            out["projects"] = {**{str(k): now["default_on"] for k in keep if k},
                               **out["projects"]}
            out["default_on"] = default_on
        if project:
            out["projects"] = {**out["projects"], project: on}
        if guests is not None:
            out["guests"] = guests
        if kinds is not None:
            out["kinds"] = {**out["kinds"], **kinds}
        private_json.write_json(private_json.config_dir() / NAME, out)
    return {"ok": True, "settings": current()}


__all__ = ("DEFAULT_ON", "GUESTS", "current", "is_on", "kinds_on", "save")
