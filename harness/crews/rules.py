# harness/crews/rules.py
# Purpose: A crew's group rules: who must say yes to a new plan version, who may pause or stop
#   everything, who may bring in more people, whether a step moves to a teammate when its
#   owner runs out of usage, the most automatic Crew work anyone's chip can go to in the
#   crew, what happens to a step given to someone whose Haskap doesn't have its entry (an
#   entry like it, or where it's installed; or they are asked to install it), and how long a
#   step waits for its owner to start it (to accept it, sign in, or install its entry) before
#   it runs on the host's Haskap, moves, or ends.
#   Your defaults (Settings, Crews: "New crews start with") are kept here; a crew you
#   start copies them when it starts, and its lead changes them for that crew alone.
# Used by: harness.crews.crew (a crew's rules), harness.ui.crews_routes (Settings, Crews and
#   a crew's Crew settings), tests/crews.
#
# Kept in <settings>/crews/defaults.json: {"version": 1, "rules": {<rule>: <choice>},
# "saved_at": <time>}. A saved value Haskap does not know is replaced by the rule's own
# default and said (problems), never guessed. Nothing here sends anything.

from __future__ import annotations

import json
import time
from pathlib import Path

from harness.runtime import private_json

# Each rule: its key, its name and line as Settings shows them, its choices (key, words) and
# the choice a new install starts with.
RULES: tuple[dict, ...] = (
    {"key": "plan_change", "name": "Changing the plan",
     "line": "Who must say yes to a new version.",
     "choices": (("affected", "People it affects"), ("everyone", "Everyone"),
                 ("lead", "Only the lead")),
     "default": "affected"},
    {"key": "pause_all", "name": "Pause or stop everything",
     "line": "Anyone can always pause their own steps.",
     "choices": (("lead", "Only the lead"), ("anyone", "Anyone")),
     "default": "lead"},
    {"key": "add_people", "name": "Bring in more people", "line": "",
     "choices": (("lead", "Only the lead"), ("anyone", "Anyone")),
     "default": "anyone"},
    {"key": "move_steps", "name": "Move a step when someone runs out",
     "line": "To a teammate whose Haskap can run it.",
     "choices": (("on", "On"), ("off", "Off")),
     "default": "on"},
    {"key": "max_auto", "name": "Most automatic Crew work",
     "line": "The furthest anyone's chip can go in the crew.",
     "choices": (("ask", "Ask"), ("auto_checks", "Checks pass"), ("full_auto", "Full auto")),
     "default": "auto_checks"},
    {"key": "missing_entry", "name": "When someone's Haskap doesn't have a step's entry",
     "line": "Use one like it that theirs has, or run it where it's installed: nobody waits.",
     "choices": (("use", "Use what's installed"), ("install", "Ask them to install it")),
     "default": "use"},
    {"key": "wait_start", "name": "How long a step waits for its owner",
     "line": "To accept it or sign in (or install what it needs, when the crew asks).",
     "choices": (("15m", "15 minutes"), ("1h", "1 hour"), ("4h", "4 hours"), ("1d", "1 day")),
     "default": "1h"},
    {"key": "after_wait", "name": "When a step has waited that long", "line": "",
     "choices": (("here", "Run it on the host's Haskap"),
                 ("move", "Give it to someone who can run it"), ("end", "End it")),
     "default": "here"},
)
# How long each "How long a step waits for its owner" choice is, in seconds.
WAIT_SECONDS = {"15m": 900.0, "1h": 3600.0, "4h": 14400.0, "1d": 86400.0}
BY_KEY = {r["key"]: r for r in RULES}
# Crew work modes, least automatic first (the same three as the approval modes:
# harness.runtime.approval_settings.MODES).
MODES = ("ask", "auto_checks", "full_auto")
NAME = "defaults.json"


# Returns: The rules every rule's own default gives.
def factory() -> dict[str, str]:
    return {r["key"]: r["default"] for r in RULES}


# Returns: (rules, problems): ``raw`` checked rule by rule; a rule missing or with a choice
#   Haskap does not know takes its default, and each such saved value is named in problems.
def checked(raw) -> tuple[dict[str, str], list[str]]:
    out, problems = factory(), []
    if not isinstance(raw, dict):
        return out, ([] if raw is None else ["the saved rules could not be read"])
    for key, value in raw.items():
        rule = BY_KEY.get(key)
        if rule is None:
            problems.append(f"{str(key)[:40]!r} is not a rule")
            continue
        if value not in {c for c, _w in rule["choices"]}:
            problems.append(f"{rule['name']}: {str(value)[:40]!r} is not a choice, "
                            f"so it is {words(key, rule['default'])}")
            continue
        out[key] = value
    return out, problems


# Returns: The words of ``choice`` for rule ``key`` (the key itself when unknown).
def words(key: str, choice: str) -> str:
    return dict(BY_KEY[key]["choices"]).get(choice, choice) if key in BY_KEY else choice


# Returns: ``changes`` applied over ``rules``, every change checked.
# Errors: ValueError naming the first rule or choice that is not one.
def changed(rules: dict[str, str], changes) -> dict[str, str]:
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Choose a rule to change.")
    out = dict(rules)
    for key, value in changes.items():
        rule = BY_KEY.get(key)
        if rule is None:
            raise ValueError(f"{str(key)[:40]!r} is not a crew rule.")
        if value not in {c for c, _w in rule["choices"]}:
            raise ValueError(f"{rule['name']} has no choice {str(value)[:40]!r}.")
        out[key] = value
    return out


# Returns: The lines a change of ``old`` to ``new`` says in the crew's chat, one per rule
#   that changed ("Changing the plan is now Everyone.").
def change_lines(old: dict[str, str], new: dict[str, str]) -> list[str]:
    return [f"{r['name']} is now {words(r['key'], new[r['key']])}."
            for r in RULES if old.get(r["key"]) != new.get(r["key"])]


# Returns: How long a step of a crew with ``rules`` waits for its owner to start it, in seconds.
def wait_seconds(rules: dict[str, str]) -> float:
    return WAIT_SECONDS.get(rules.get("wait_start", "1h"), WAIT_SECONDS["1h"])


# Returns: Crew work ``mode`` held to the crew's most automatic (``rules["max_auto"]``): the
#   less automatic of the two. A mode Haskap does not know is "ask".
def capped(mode: str, rules: dict[str, str]) -> str:
    top = rules.get("max_auto", "ask")
    m = mode if mode in MODES else "ask"
    t = top if top in MODES else "ask"
    return MODES[min(MODES.index(m), MODES.index(t))]


# Returns: The rules as Settings shows them: [{key, name, line, choices: [{key, words}],
#   value}].
def view(rules: dict[str, str]) -> list[dict]:
    return [{"key": r["key"], "name": r["name"], "line": r["line"],
             "choices": [{"key": c, "words": w} for c, w in r["choices"]],
             "value": rules.get(r["key"], r["default"])} for r in RULES]


# ------------------------------------------------------------------ your defaults

# Returns: {"rules", "saved" (whether any were saved), "problem" (the line saying which
#   saved values could not be used, "" when none)}.
def defaults(root: Path) -> dict:
    try:
        doc = json.loads((root / NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"rules": factory(), "saved": False, "problem": ""}
    except (OSError, ValueError, UnicodeDecodeError):
        return {"rules": factory(), "saved": True,
                "problem": "Your saved crew defaults could not be read, so every rule is its "
                           "own default. Save them again to replace them."}
    rules, problems = checked(doc.get("rules") if isinstance(doc, dict) else None)
    return {"rules": rules, "saved": True,
            "problem": private_json.problems_note("your crew defaults", problems)}


# Saves ``changes`` over your current defaults.
# Returns: The defaults now in force (as defaults()).
# Errors: ValueError for a rule or choice that is not one (nothing is saved).
def save_defaults(root: Path, changes) -> dict:
    rules = changed(defaults(root)["rules"], changes)
    private_json.write_json(root / NAME, {"version": 1, "rules": rules, "saved_at": time.time()})
    return defaults(root)
