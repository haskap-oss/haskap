# harness/memory/settings.py
# Purpose: The owner's choices for project memory (Settings, Memory): whether Haskap remembers
#   between runs at all (one switch, "Remember between runs"), which projects are left out,
#   which kinds of fact Haskap keeps, and which of those agents you invite into a conversation
#   (by @ or on a call) are given.
# Used by: harness.memory (what is kept and given), harness.ui.memory_routes (the Settings
#   page), harness.haskap_agents.planner and harness.ui.agents_routes (is_on), tests/memory.
#
# Kept in <config dir>/memory-settings.json:
#     {"version": 2, "on": true, "left_out": ["<project path>", ...],
#      "kinds": {"decision": false, ...}, "share": {"test_command": true, ...}}
# "on" off: nothing is kept or given anywhere (no run, conversation or agent you invite is
# given memory, and no finished run is read into it). A project in "left_out" is neither given
# nor added to; what is kept for it stays. The notes for every project ("Everywhere") are given
# to every project that is not left out while "on" is on. "share" says which kinds agents you
# invite get; a kind Haskap does not keep is never given, whatever "share" says.
#
# Memory is on by default: what it keeps is only what Haskap verified from its own run records
# and what the person decided or asked to keep, it stays on this computer, and it is given only
# to the person's own connection inside the tasks Haskap writes. A value that cannot be read
# reads as the default and says so.

from __future__ import annotations

import json
import time

from harness.memory.store import FACT_KINDS, KINDS
from harness.runtime import private_json

NAME = "memory-settings.json"
LOCK = "memory-settings.lock"
VERSION = 2
DEFAULT_ON = True
# What agents you invite get by default: the facts Haskap verified (they start cold).
DEFAULT_SHARE = {k: k in FACT_KINDS for k in KINDS}
# The ready-made choices of what agents you invite get (Settings shows them by these ids):
# "facts", the kinds of FACT_KINDS that are kept; "all", every kind that is kept.
SHARE_CHOICES = ("facts", "all")
EVERYWHERE = "*"


def _read() -> dict:
    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The settings file ``doc`` read as the settings now (see current()).
def _view(doc: dict) -> dict:
    problems = []
    on = doc.get("on", DEFAULT_ON)
    if not isinstance(on, bool):
        problems.append("whether memory is on")
        on = DEFAULT_ON
    left = doc.get("left_out", [])
    if not isinstance(left, list):
        problems.append("the projects left out")
        left = []
    saved = doc.get("kinds") if isinstance(doc.get("kinds"), dict) else {}
    kinds = {k: saved.get(k) if isinstance(saved.get(k), bool) else True for k in KINDS}
    asked = doc.get("share") if isinstance(doc.get("share"), dict) else {}
    # A kind not kept is never given, whatever the file says.
    share = {k: kinds[k] and (asked.get(k) if isinstance(asked.get(k), bool) else DEFAULT_SHARE[k])
             for k in KINDS}
    return {"on": on, "left_out": frozenset(str(x) for x in left if isinstance(x, str) and x),
            "kinds": kinds, "share": share,
            "problem": ("Some saved memory settings could not be read (" + ", ".join(problems)
                        + "), so their defaults apply." if problems else "")}


def _doc(now: dict) -> dict:
    return {"version": VERSION, "on": now["on"], "left_out": sorted(now["left_out"]),
            "kinds": dict(now["kinds"]), "share": dict(now["share"]), "saved_at": time.time()}


# Returns: The settings now: {"on", "left_out" (frozenset of project keys), "kinds" ({kind:
#   bool}, every kind), "share" ({kind: bool}: given to agents you invite; never a kind not
#   kept), "problem" (a saved value that could not be used, or "")}.
def current() -> dict:
    return _view(_read())


# Returns: Whether memory is given to and kept for ``project`` (its resolved path; "" is no
#   project: no): memory is on and the project is not left out. EVERYWHERE: memory is on.
def is_on(project: str, now: dict | None = None) -> bool:
    if not project:
        return False
    now = now or current()
    return bool(now["on"]) and project not in now["left_out"]


# Returns: Whether ``project`` is left out.
def left_out(project: str, now: dict | None = None) -> bool:
    now = now or current()
    return project in now["left_out"]


# Returns: The kinds kept now.
def kinds_on(now: dict | None = None) -> tuple[str, ...]:
    now = now or current()
    return tuple(k for k, on in now["kinds"].items() if on)


# Returns: The kinds agents you invite are given now: each both kept and shared.
def shares_on(now: dict | None = None) -> tuple[str, ...]:
    now = now or current()
    return tuple(k for k in KINDS if now["kinds"][k] and now["share"][k])


# Returns: The share flags ready-made choice ``choice`` ("facts" or "all") gives, with ``kinds``
#   (what is kept).
def share_of(choice: str, kinds: dict) -> dict:
    return {k: bool(kinds[k]) and (choice == "all" or k in FACT_KINDS) for k in KINDS}


# Returns: The ready-made choice the share flags now match ("facts" first, then "all"), or
#   "custom" when they match neither.
def share_choice(now: dict | None = None) -> str:
    now = now or current()
    mine = {k: now["kinds"][k] and now["share"][k] for k in KINDS}
    for choice in SHARE_CHOICES:
        if share_of(choice, now["kinds"]) == mine:
            return choice
    return "custom"


# Saves the choices given (each optional): ``on`` (Remember between runs), ``project`` with
#   ``left_out`` (leave it out, or remember it again), ``kinds`` ({kind: bool}: a kind no
#   longer kept is no longer given either), ``share`` ({kind: bool}: what agents you invite
#   get; a kind not kept cannot be given).
# Returns: {"ok": True, "settings": current()} or {"ok": False, "error"} with nothing written.
def save(*, on=None, project: str = "", left_out=None, kinds=None, share=None) -> dict:
    if on is not None and not isinstance(on, bool):
        return {"ok": False, "error": "Say whether Haskap remembers between runs."}
    if project and not isinstance(left_out, bool):
        return {"ok": False, "error": "Say whether the project is left out."}
    if project == EVERYWHERE:
        return {"ok": False, "error": "Notes for every project cannot be left out."}
    for what, value, why in ((kinds, kinds, "Choose which kinds Haskap keeps."),
                             (share, share, "Choose which kinds agents you invite get.")):
        if what is not None and (not isinstance(value, dict) or any(
                k not in KINDS or not isinstance(v, bool) for k, v in value.items())):
            return {"ok": False, "error": why}
    with private_json.locked(LOCK):
        now = _view(_read())
        kept = {**now["kinds"], **(kinds or {})}
        if share is not None:
            refused = [KINDS[k][0].lower() for k, v in share.items() if v and not kept[k]]
            if refused:
                return {"ok": False, "error": "Haskap doesn’t keep " + ", ".join(refused)
                        + ", so agents you invite can’t be given it."}
        out = {**now, "kinds": kept}
        if on is not None:
            out["on"] = on
        if project:
            out["left_out"] = (now["left_out"] | {project}) if left_out \
                else (now["left_out"] - {project})
        out["share"] = {k: kept[k] and bool({**now["share"], **(share or {})}[k]) for k in KINDS}
        private_json.write_json(private_json.config_dir() / NAME, _doc(out))
    return {"ok": True, "settings": current()}


__all__ = ("DEFAULT_ON", "DEFAULT_SHARE", "SHARE_CHOICES", "current", "is_on", "kinds_on",
           "left_out", "save", "share_choice", "share_of", "shares_on")
