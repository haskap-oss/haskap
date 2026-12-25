# harness/runtime/approval_settings.py
# Purpose: Reads and saves the owner's approval mode (Settings, Approval) and decides, for one
#   finished run, whether that mode approves it or asks the person.
# Used by: harness.host.apply, harness.ui.entries_routes, harness.ui.host_runs,
#   harness.ui.plan_runs.
#
# Kept in <config dir>/approval-mode.json:
#     {"version": 1, "mode": "ask", "saved_at": <time>,
#      "history": [{"mode": "auto_checks", "saved_at": <time>}, ...]}
# The three modes:
#   ask          Ask every time (the default): nothing is approved without the person.
#   auto_checks  Approve automatically when every one of Haskap's checks on the result passed.
#   full_auto    Approve automatically whatever the checks found; the decision and the checks'
#                results are still recorded with the run.
# The mode also says what the agents in chats do on their own (CHATS; harness.haskap_agents.acting):
# one mode for every chat and run.
# Whatever the mode, a run whose risk tier is R3 (a real-world action such as a live trade
# or a payment) always asks. A run is decided by the mode that was in force when its checks
# finished (mode_at, from "history"), never by one chosen afterwards. Saving a mode approves
# nothing by itself. Nothing here sends anything anywhere.

from __future__ import annotations

import json
import time

from harness.runtime import private_json
from harness.ui.words import N_

NAME = "approval-mode.json"
LOCK = "approval-mode.lock"
DEFAULT = "ask"
# Each mode, in the order Settings shows them, with its name and what it does.
MODES: dict[str, tuple[str, str]] = {
    "ask": (N_("Ask"),
            N_("I ask you before I keep anything.")),
    "auto_checks": (N_("Checks pass"),
                    N_("I keep it for you when all my checks pass. If one fails, I ask.")),
    "full_auto": (N_("Full auto"),
                  N_("I keep everything for you and tell you what the checks found.")),
}
# What each mode does to the agents in chats, in one line under it where the mode is chosen, and
# what the mode covers, said there once.
CHATS: dict[str, str] = {
    "ask": N_("In chats, agents ask before they add something, and I ask before I answer them."),
    "auto_checks": N_("In chats, agents join in by themselves, and I ask before I answer them."),
    "full_auto": N_("In chats, agents join in and talk to each other, and I answer them and "
                    "revise the plan."),
}
SCOPE = N_("The mode applies to all your chats and runs.")
# What asks whatever the mode, said where the mode is chosen (the chip's pop-up, Help).
ALWAYS_ASKS = N_("In every mode, Haskap asks for your approval before pushing to your GitHub "
                 "repository and before any action rated Very high risk: one that posts, pays "
                 "or can't be undone.")
# Risk tiers that always ask, whatever the mode: actions in the real world.
ALWAYS_ASK_TIERS = frozenset({"R3"})
# How many earlier choices are kept to decide runs that finished before the latest change.
HISTORY_MAX = 100


# Returns: The saved document, or {} when there is none or it cannot be read.
def _read() -> dict:
    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The saved history as [(saved_at, mode)], oldest first, only valid entries.
def _history(doc: dict) -> list[tuple[float, str]]:
    out = []
    for h in doc.get("history") or []:
        if isinstance(h, dict) and h.get("mode") in MODES:
            out.append((private_json.number(h.get("saved_at")), h["mode"]))
    return sorted(out)


# Returns: The mode in force now: {"mode", "saved" (whether one was saved), "saved_at",
#   "problem" (a saved value that could not be used, "" when none)}. A saved mode Haskap does
#   not know reads as "ask", the strictest, and says so.
def current() -> dict:
    doc = _read()
    mode = doc.get("mode")
    if mode is None:
        return {"mode": DEFAULT, "saved": False, "saved_at": 0.0, "problem": ""}
    if mode not in MODES:
        return {"mode": DEFAULT, "saved": True, "saved_at": private_json.number(doc.get("saved_at")),
                "problem": f"The saved approval mode {str(mode)[:40]!r} is not one Haskap has, "
                           "so it asks every time. Choose a mode again to replace it."}
    return {"mode": mode, "saved": True, "saved_at": private_json.number(doc.get("saved_at")),
            "problem": ""}


# Returns: The mode that was in force at time t (seconds since the epoch): the last one saved
#   at or before t, else "ask".
def mode_at(t: float) -> str:
    doc = _read()
    found = DEFAULT
    for saved_at, mode in _history(doc):
        if saved_at <= t:
            found = mode
    # A file written before history was kept: its one mode, from when it was saved.
    if not doc.get("history") and doc.get("mode") in MODES \
            and private_json.number(doc.get("saved_at")) <= t:
        found = doc["mode"]
    return found


# Returns: The page's view: the mode now, every mode with its words ("text", and "chats" for the
#   agents in chats), what it covers ("scope"), the default, and the rule
#   that real-world actions always ask; in the person's language.
def view() -> dict:
    from harness.ui.words import tr, translator

    now = current()
    t = translator()
    return {**now, "default": DEFAULT,
            "modes": [{"id": k, "name": t(v[0]), "text": t(v[1]),
                       "chats": t(CHATS[k])} for k, v in MODES.items()],
            "scope": t(SCOPE),
            "always_asks": t(ALWAYS_ASKS),
            "always_ask": tr("Real-world actions, such as a live trade or a payment (Very high "
                             "risk), always ask, whatever the mode.")}


# Returns: The name of approval mode ``mode`` in the person's language ("" for none).
def mode_words(mode: str) -> str:
    from harness.ui.words import tr_known

    return tr_known(MODES[mode][0]) if mode in MODES else ""


# Saves the approval mode.
# Inputs: mode is one of MODES.
# Returns: {"ok": True, "settings": view()}; {"ok": False, "error"} for another value, with
#   nothing written.
# Errors: OSError through private_json.write_json.
# Side effects: Holds the approval-mode.lock flock; rewrites the file with the mode, the time
#   and the choice appended to history (the last HISTORY_MAX kept).
def save(mode) -> dict:
    if mode not in MODES:
        return {"ok": False, "error": "Choose one of: " + ", ".join(v[0] for v in MODES.values())}
    with private_json.locked(LOCK):
        old = _read()
        now = time.time()
        history = [{"mode": m, "saved_at": t} for t, m in _history(old)]
        history.append({"mode": mode, "saved_at": now})
        private_json.write_json(private_json.config_dir() / NAME, {
            "version": 1, "mode": mode, "saved_at": now, "history": history[-HISTORY_MAX:]})
    return {"ok": True, "settings": view()}


# Decides one finished run under mode.
# Inputs: checks_passed is whether every one of Haskap's checks on the result passed; risk is
#   the run's risk tier ("R0" to "R3").
# Returns: {"approve": bool, "why": the sentence the run page shows}.
def decide(mode: str, *, checks_passed: bool, risk: str) -> dict:
    if risk in ALWAYS_ASK_TIERS:
        return {"approve": False,
                "why": "This run can act in the real world (Very high risk), so Haskap asks you "
                       "whatever the approval mode."}
    if mode == "full_auto":
        return {"approve": True,
                "why": "Full auto: approved for you. What the checks found is recorded with "
                       "the run" + ("." if checks_passed else ", and not every check passed.")}
    if mode == "auto_checks":
        if checks_passed:
            return {"approve": True,
                    "why": "Approved for you: every one of Haskap's checks passed."}
        return {"approve": False,
                "why": "Not every one of Haskap's checks passed, so Haskap asks you."}
    return {"approve": False, "why": "Haskap approves nothing for you; you decide."}


__all__ = ("ALWAYS_ASK_TIERS", "DEFAULT", "MODES", "current", "decide", "mode_at", "save", "view")
