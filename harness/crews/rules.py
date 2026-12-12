# harness/crews/rules.py
# Purpose: A crew's group rules: who must say yes to a new plan version, who may pause or stop
#   everything, who may bring in more people, whether a step moves to a teammate when its
#   owner runs out of usage, the most automatic Crew work anyone's chip can go to in the
#   crew, what happens to a step given to someone whose Haskap doesn't have its entry (an
#   entry like it, or where it's installed; or they are asked to install it), and how long a
#   step waits for its owner to start it (to accept it, sign in, or install its entry) before
#   it runs on the host's Haskap, moves, or ends, and how long the crew stays open with no
#   activity before it ends on its own (harness.crews.node: everyone told a day before).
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

from harness.crews import store
from harness.runtime import file_lock, private_json
from harness.ui.words import N_, known_saying, saying, tr_known, translator

# Each rule: its key, its name as Settings shows it, its choices (key, words on the button, and
# what that choice does: the line under the rule says the chosen one's), the choice a new
# install starts with, and a note said after the chosen choice's line ("" for none).
RULES: tuple[dict, ...] = (
    {"key": "plan_change", "name": N_("Approving a new plan"), "note": "",
     "choices": (("affected", N_("People it affects"),
                  N_("Only people whose steps change must say yes before the new plan starts.")),
                 ("everyone", N_("Everyone"),
                  N_("Everyone in the crew must say yes before the new plan starts.")),
                 ("lead", N_("Only the lead"), N_("The lead's yes is enough to start the new plan."))),
     "default": "affected"},
    {"key": "pause_all", "name": N_("Pausing the whole crew"), "note": "",
     "choices": (("lead", N_("Only the lead"),
                  N_("Only the lead can pause or stop everyone's steps. Anyone can still pause "
                     "their own.")),
                 ("anyone", N_("Anyone"), N_("Anyone in the crew can pause or stop everyone's steps."))),
     "default": "lead"},
    {"key": "add_people", "name": N_("Adding people"), "note": "",
     "choices": (("lead", N_("Only the lead"), N_("Only the lead can bring someone new into the crew.")),
                 ("anyone", N_("Anyone"),
                  N_("Anyone in the crew can bring in people they've added on their Haskap."))),
     "default": "anyone"},
    {"key": "move_steps", "name": N_("When someone runs out of usage"), "note": "",
     "choices": (("on", N_("Move their step"),
                  N_("Their step goes to a teammate whose Haskap can run it.")),
                 ("off", N_("Wait for them"), N_("Their step waits until they have usage again."))),
     "default": "on"},
    {"key": "max_auto", "name": N_("How much runs without asking"),
     "note": N_("The most anyone can choose. Each person can still choose to be asked more."),
     "choices": (("ask", N_("Ask"),
                  N_("Everyone accepts each step before it starts, and approves what it made.")),
                 ("auto_checks", N_("Checks pass"),
                  N_("Steps can start on their own. Results are kept when Haskap's checks pass; "
                     "if not, the person is asked.")),
                 ("full_auto", N_("Full auto"),
                  N_("Steps can start on their own and every result is kept."))),
     "default": "auto_checks"},
    {"key": "missing_entry", "name": N_("When someone doesn't have the agent a step needs"),
     "note": "",
     "choices": (("use", N_("Use what's installed"),
                  N_("A similar agent they have does it, or it runs on a Haskap that has the "
                     "right one. Nobody waits.")),
                 ("install", N_("Ask them to install it"),
                  N_("They are asked to install it, and the step waits for them (up to the time "
                     "below)."))),
     "default": "use"},
    {"key": "wait_start", "name": N_("Time to start a step"), "note": "",
     "choices": (("15m", N_("15 minutes"),
                  N_("Someone has 15 minutes to accept their step (and sign in or install, if "
                     "needed).")),
                 ("1h", N_("1 hour"),
                  N_("Someone has 1 hour to accept their step (and sign in or install, if "
                     "needed).")),
                 ("4h", N_("4 hours"),
                  N_("Someone has 4 hours to accept their step (and sign in or install, if "
                     "needed).")),
                 ("1d", N_("1 day"),
                  N_("Someone has 1 day to accept their step (and sign in or install, if "
                     "needed)."))),
     "default": "1h"},
    {"key": "after_wait", "name": N_("If they don't start it in time"), "note": "",
     "choices": (("here", N_("Host runs it"),
                  N_("It runs on the host's Haskap instead, or a teammate's if the host can't.")),
                 ("move", N_("Give it to a teammate"),
                  N_("It goes to a teammate whose Haskap can run it, or the host's if no one "
                     "can.")),
                 ("end", N_("End it"), N_("The step ends without running."))),
     "default": "here"},
    {"key": "end_idle", "name": N_("When the crew is inactive"),
     "note": N_("A day before, everyone is told. Any message, step or change keeps it open."),
     "choices": (("off", N_("Stays open"), N_("The crew stays open until someone ends it.")),
                 ("7d", N_("7 days"), N_("The crew ends after 7 days with no activity.")),
                 ("30d", N_("30 days"), N_("The crew ends after 30 days with no activity.")),
                 ("90d", N_("90 days"), N_("The crew ends after 90 days with no activity."))),
     "default": "30d"},
)
# What each Crew work mode does on your Haskap (Crew settings, Your Crew work).
MODE_SAYS = {
    "ask": N_("You accept each step offered to you before it starts, and approve what it made."),
    "auto_checks": N_("Steps offered to you start on their own. Results are kept when Haskap's "
                      "checks pass; if not, you're asked."),
    "full_auto": N_("Steps offered to you start on their own and every result is kept."),
}
# How long each "Time to start a step" choice is, in seconds.
WAIT_SECONDS = {"15m": 900.0, "1h": 3600.0, "4h": 14400.0, "1d": 86400.0}
# How long each "When the crew is inactive" choice lets a crew sit with no activity, in seconds
#   ("off": no limit).
IDLE_SECONDS = {"7d": 7 * 86400.0, "30d": 30 * 86400.0, "90d": 90 * 86400.0}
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
        if value not in _keys(rule):
            problems.append(f"{rule['name']}: {str(value)[:40]!r} is not a choice, "
                            f"so it is {words(key, rule['default'])}")
            continue
        out[key] = value
    return out, problems


# Returns: The keys of ``rule``'s choices.
def _keys(rule: dict) -> set[str]:
    return {c[0] for c in rule["choices"]}


# Returns: The words on the button of ``choice`` for rule ``key`` (the key itself when unknown).
def words(key: str, choice: str) -> str:
    for c in BY_KEY.get(key, {}).get("choices", ()):
        if c[0] == choice:
            return c[1]
    return choice


# Returns: What ``choice`` of rule ``key`` does, as the line under the rule says it ("" when
#   unknown).
def says(key: str, choice: str) -> str:
    for c in BY_KEY.get(key, {}).get("choices", ()):
        if c[0] == choice:
            return c[2]
    return ""


# Returns: ``changes`` applied over ``rules``, every change checked.
# Errors: ValueError naming the first rule or choice that is not one.
def changed(rules: dict[str, str], changes) -> dict[str, str]:
    if not isinstance(changes, dict) or not changes:
        raise store.CrewWrong("Choose a rule to change.")
    out = dict(rules)
    for key, value in changes.items():
        rule = BY_KEY.get(key)
        if rule is None:
            raise store.CrewWrong("“{rule}” is not a crew rule.", rule=str(key)[:40])
        if value not in _keys(rule):
            raise store.CrewWrong("{rule} has no choice “{choice}”.", rule=known_saying(rule["name"]),
                              choice=str(value)[:40])
        out[key] = value
    return out


# Returns: The lines a change of ``old`` to ``new`` says in the crew's chat, one per rule
#   that changed ("Approving a new plan is now Everyone.").
def change_lines(old: dict[str, str], new: dict[str, str]) -> list[dict]:
    return [saying("{rule} is now {choice}.", rule=known_saying(r["name"]),
                   choice=known_saying(words(r["key"], new[r["key"]])))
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


# Returns: The rules as Settings shows them: [{key, name, note, choices: [{key, words, says}],
#   value}]; the line under a rule is its chosen choice's ``says``, then its ``note``.
#   Each in the person's language.
def view(rules: dict[str, str]) -> list[dict]:
    t = translator()
    return [{"key": r["key"], "name": t(r["name"]), "note": t(r["note"]) if r["note"] else "",
             "choices": [{"key": c, "words": t(w), "says": t(d)} for c, w, d in r["choices"]],
             "value": rules.get(r["key"], r["default"])} for r in RULES]


# Returns: words(key, choice) and says(key, choice) as the page shows them: in the person's
#   language.
def words_shown(key: str, choice: str) -> str:
    return tr_known(words(key, choice))


def says_shown(key: str, choice: str) -> str:
    got = says(key, choice)
    return tr_known(got) if got else ""


# ------------------------------------------------------------------ your defaults

# Returns: {"rules", "saved" (whether any were saved), "problem" (the line saying which
#   saved values could not be used, "" when none)}.
def defaults(root: Path) -> dict:
    try:
        doc = json.loads(file_lock.read_text(root / NAME, encoding="utf-8"))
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
