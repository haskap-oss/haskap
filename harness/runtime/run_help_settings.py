# harness/runtime/run_help_settings.py
# Purpose: The owner's settings for two helps around a run (Settings, Approval: "Before and
#   after a run"): cost estimates before Start (shown or not, and their basis: your own runs
#   first, or Haskap's tests only), and the "needs you" card's "Explain this" (on or off, and
#   the level it asks for by default). The card itself is always shown.
# Used by: harness.host.estimate (the basis), harness.ui.run_help (the start forms, the run
#   page and the Settings card), harness.host.needs_you (the default level).
#
# Kept in <config dir>/run-help.json:
#     {"version": 1, "estimates": {"show": true, "basis": "runs"},
#      "explain": {"enabled": true, "level": "short"}, "saved_at": <time>}
# A missing or unreadable file, or a value Haskap does not know, reads as the default and says
# so. Nothing here sends anything anywhere.

from __future__ import annotations

import json
import time

from harness.runtime import private_json
from harness.ui.words import N_, tr, translator

NAME = "run-help.json"
LOCK = "run-help.lock"
# The basis of an estimate: your own runs first (then Haskap's tests), or Haskap's tests only.
# (Each name is said in the person's language where it is shown: view, harness.ui.run_help.)
BASES = {"runs": N_("Your runs first, then Haskap's tests"),
         "tests": N_("Haskap's tests only")}
# The levels "Explain this" can ask for, in the order Settings shows them.
LEVELS = {"short": N_("Short"),
          "detailed": N_("Detailed"),
          "beginner": N_("For a beginner")}
DEFAULTS = {"estimates": {"show": True, "basis": "runs"},
            "explain": {"enabled": True, "level": "short"}}


def _read() -> dict:
    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The settings in force: {"estimates": {"show", "basis"}, "explain": {"enabled",
#   "level"}, "problems" (saved values that could not be used)}.
def current() -> dict:
    doc = _read()
    problems = []
    est = doc.get("estimates") if isinstance(doc.get("estimates"), dict) else {}
    exp = doc.get("explain") if isinstance(doc.get("explain"), dict) else {}
    show = est.get("show", DEFAULTS["estimates"]["show"])
    basis = est.get("basis", DEFAULTS["estimates"]["basis"])
    enabled = exp.get("enabled", DEFAULTS["explain"]["enabled"])
    level = exp.get("level", DEFAULTS["explain"]["level"])
    # (Said to the person: in their language.)
    if not isinstance(show, bool):
        problems.append(tr("the saved estimates switch could not be read, so its default is "
                           "used"))
        show = DEFAULTS["estimates"]["show"]
    if basis not in BASES:
        problems.append(tr("the saved estimate basis could not be read, so its default is used"))
        basis = DEFAULTS["estimates"]["basis"]
    if not isinstance(enabled, bool):
        problems.append(tr("the saved Explain this switch could not be read, so its default is "
                           "used"))
        enabled = DEFAULTS["explain"]["enabled"]
    if level not in LEVELS:
        problems.append(tr("the saved explanation level could not be read, so its default is "
                           "used"))
        level = DEFAULTS["explain"]["level"]
    return {"estimates": {"show": show, "basis": basis},
            "explain": {"enabled": enabled, "level": level},
            "problems": problems}


# Returns: The Settings card's view: current() with the choices and their words, in the
#   person's language.
def view() -> dict:
    say = translator()
    return {**current(), "bases": [{"id": k, "name": say(v)} for k, v in BASES.items()],
            "levels": [{"id": k, "name": say(v)} for k, v in LEVELS.items()],
            "card_always": tr("When a run stops and needs you, Haskap always shows a short card "
                              "of what happened, written from the run's own records.")}


# Saves the settings given in ``changes`` ({"estimates": {...}, "explain": {...}}, any part).
# Returns: {"ok": True, "settings": view()}; {"ok": False, "error"} for a value it does not
#   take, with nothing written.
# Side effects: Holds run-help.lock; rewrites the file.
def save(changes) -> dict:
    if not isinstance(changes, dict):
        return {"ok": False, "error": tr("Nothing to save.")}
    est = changes.get("estimates") or {}
    exp = changes.get("explain") or {}
    if not isinstance(est, dict) or not isinstance(exp, dict):
        return {"ok": False, "error": tr("Nothing to save.")}
    say = translator()
    if "show" in est and not isinstance(est["show"], bool):
        return {"ok": False, "error": tr("Estimates are either shown or not.")}
    if "basis" in est and est["basis"] not in BASES:
        return {"ok": False, "error": tr("Choose one of: {choices}",
                                         choices=", ".join(map(say, BASES.values())))}
    if "enabled" in exp and not isinstance(exp["enabled"], bool):
        return {"ok": False, "error": tr("Explain this is either on or off.")}
    if "level" in exp and exp["level"] not in LEVELS:
        return {"ok": False, "error": tr("Choose one of: {choices}",
                                         choices=", ".join(map(say, LEVELS.values())))}
    with private_json.locked(LOCK):
        now = current()
        doc = {"version": 1,
               "estimates": {**now["estimates"], **{k: est[k] for k in ("show", "basis")
                                                    if k in est}},
               "explain": {**now["explain"], **{k: exp[k] for k in ("enabled", "level")
                                                if k in exp}},
               "saved_at": time.time()}
        private_json.write_json(private_json.config_dir() / NAME, doc)
    return {"ok": True, "settings": view()}
