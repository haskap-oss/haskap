# harness/runtime/request_limit.py
# Purpose: How many model requests one run of a catalog entry may make, as the person chose it:
#   Recommended, a number, or No limit. One choice for every entry (Settings, Models) and one
#   for a single entry (Catalog, View workflow), which wins over it; a step's own cap
#   (harness.host.modifiers, spending_cap) wins over both. Recommended is the number the entry's
#   manifest gives (limits.requests), or no limit of requests when it gives none. An adapter only
#   supplies that number: it never caps what the person chose. A run's time limits and spending
#   limits hold whatever is chosen here.
# Used by: harness.entries.run (which limit a run has), harness.cli (the hand-off to a sandboxed
#   command), harness.host.modifiers, harness.haskap_agents.planner (a plan's chip),
#   harness.ui.server and harness.ui.entries_routes.
#
# Kept beside the request settings in <config dir>/run-requests.json:
#     {..., "request_limit": {"all": "recommended" | "none" | 120, "entries": {"goose": 200},
#                             "saved_at": <time>}}
# A saved value that cannot be used reads as Recommended, never as no limit, and is named in the
# page's notice. Reading or saving sends nothing to any provider.

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

from harness.runtime import private_json, request_settings

KEY = "request_limit"
RECOMMENDED = "recommended"
NONE = "none"
MIN, MAX = 1, 1_000_000
# What an entry's own client is given for "no limit" where it needs a number, and the bound of
# Haskap's meter then (which goes on counting).
NO_LIMIT = 1_000_000_000
LABEL = "Model requests per run"
# The setting handed to a sandboxed command by its supervisor (harness.cli, through handoff):
# the sandbox hides the configuration folder.
ENV = "HASKAP_RUN_REQUEST_LIMIT"
_ENTRY = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
# Where the person changes it, in the words of the page.
WHERE_ALL = "Settings > Models"


def where_entry(name: str) -> str:
    return f"Catalog > {name} > View workflow"


# Returns: ``v`` as a choice (RECOMMENDED, NONE or a whole number from MIN to MAX), or None.
def choice(v):
    if v in (RECOMMENDED, NONE):
        return v
    return private_json.whole(v, MIN, MAX)


# The choices as read. ``problems`` names a saved value that could not be used.
@dataclass(frozen=True)
class Settings:
    all: str | int = RECOMMENDED
    entries: dict = field(default_factory=dict)
    saved_at: float = 0.0
    problems: tuple = ()

    # Returns the setting for the page.
    def view(self) -> dict:
        notice = " ".join(x for x in (
            private_json.problems_note(request_settings.NAME, self.problems),
            private_json.env_note(ENV)) if x)
        return {"all": self.all, "entries": dict(self.entries), "min": MIN, "max": MAX,
                "notice": notice}


# One run's limit: ``value`` is RECOMMENDED, NONE or a number; ``source`` who chose it: "step",
# "entry" (its own choice in the Catalog, of ``entry_id``) or "all".
@dataclass(frozen=True)
class Limit:
    value: str | int = RECOMMENDED
    source: str = "all"
    entry_id: str = ""

    @property
    def number(self) -> int | None:
        return self.value if isinstance(self.value, int) else None

    # Returns: Where the person changes this limit, in words, for an entry named ``name``.
    def where(self, name: str) -> str:
        if self.source == "step":
            return "Raise it, or choose No limit, in this step's spending cap."
        return (f"Raise it, or choose No limit, in {where_entry(name)}, or for every "
                f"project in {WHERE_ALL}.")


def _path():
    return private_json.config_dir() / request_settings.NAME


# Converts the saved "request_limit" object to Settings (see the module header).
def _of(doc) -> Settings:
    if doc is None:
        return Settings()
    if not isinstance(doc, dict):
        return Settings(problems=(f"\"{LABEL}\" is not an object, so Recommended is used",))
    problems = []
    every = choice(doc.get("all", RECOMMENDED))
    if every is None:
        problems.append(f"\"{LABEL}\" is not Recommended, No limit or a whole number from "
                        f"{MIN} to {MAX:,}, so Recommended is used")
        every = RECOMMENDED
    given = doc.get("entries")
    own = {}
    if given is not None and not isinstance(given, dict):
        problems.append(f"\"{LABEL}\" of single entries is not an object, so none is used")
        given = {}
    for k, v in (given or {}).items():
        c = choice(v)
        if not isinstance(k, str) or not _ENTRY.match(k):
            continue
        if c is None:
            problems.append(f"\"{LABEL}\" of {k} cannot be used, so Recommended is used")
            c = RECOMMENDED
        own[k] = c
    return Settings(all=every, entries=own, problems=tuple(problems),
                    saved_at=private_json.number(doc.get("saved_at")))


def _file() -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The choices in effect for this process: those handed in ENV when it is set (the
#   default when it cannot be read), else the file's.
def current() -> Settings:
    handed = os.environ.get(ENV)
    if handed:
        try:
            return _of(json.loads(handed))
        except ValueError:
            return Settings(problems=(f"{ENV} cannot be read, so Recommended is used",))
    return _of(_file().get(KEY))


# Returns: The choices in effect as the JSON text for ENV.
def handoff() -> str:
    s = current()
    return json.dumps({"all": s.all, "entries": s.entries, "saved_at": s.saved_at},
                      sort_keys=True)


# Returns: The limit of one run. ``ids`` are the entry ids a choice may be saved under, the most
#   particular first (a skill pack's, then its host agent's); ``step`` is its step's own choice
#   (None for none). Step, then entry, then every entry.
def resolve(ids, step=None, settings: Settings | None = None) -> Limit:
    c = choice(step)
    if c is not None:
        return Limit(c, "step")
    s = settings if settings is not None else current()
    for i in ids:
        # (A choice saved under the id an entry went by before it was replaced is its own.)
        for k in (i, *_formerly(i)) if i else ():
            if k in s.entries:
                return Limit(s.entries[k], "entry", i)
    return Limit(s.all, "all")


def _formerly(entry_id: str) -> tuple[str, ...]:
    from harness.entries import registry

    try:
        return registry.formerly(entry_id)
    except ValueError:
        return ()


# Returns: ``limit`` held to at most ``n`` requests (a saved agent's own limit, which only ever
#   lowers), for an entry whose manifest recommends ``recommended`` requests (None for none).
def lowered(limit: Limit, n: int | None, recommended: int | None) -> Limit:
    if not n:
        return limit
    now = limit.number if limit.value != RECOMMENDED else recommended
    if now is not None and now <= n:
        return limit
    return Limit(int(n), limit.source, limit.entry_id)


# Saves one choice: ``entry`` "" for every entry, else that entry's own. ``value`` RECOMMENDED,
#   NONE, a number, or (an entry's) None, which follows the choice for every entry again.
#   ``confirmed``: the person confirmed No limit, which is not saved without it.
# Returns: {"ok": True, "settings"}; {"ok": False, "error"} (and "confirm": True when No limit
#   waits to be confirmed). Nothing is written on a refusal.
# Side effects: Holds request_settings.LOCK; rewrites the file with every other key kept.
def save(value, *, entry: str = "", confirmed: bool = False) -> dict:
    if entry and not _ENTRY.match(str(entry)):
        return {"ok": False, "error": "There is no such entry in the catalog."}
    c = None
    if value is not None or not entry:
        c = choice(value)
        if c is None:
            return {"ok": False, "error": f"{LABEL}: choose Recommended, No limit, or a whole "
                                          f"number from {MIN} to {MAX:,}"}
    if c == NONE and confirmed is not True:
        return {"ok": False, "confirm": True, "error": f"{LABEL}: confirm No limit first"}
    with private_json.locked(request_settings.LOCK):
        doc = _file()
        s = _of(doc.get(KEY))
        own = dict(s.entries)
        every = s.all
        if not entry:
            every = c
        elif c is None:
            for k in (entry, *_formerly(entry)):
                own.pop(k, None)
        else:
            own[entry] = c
        doc[KEY] = {"all": every, "entries": own, "saved_at": time.time()}
        doc.setdefault("version", 1)
        private_json.write_json(_path(), doc)
    return {"ok": True, "settings": current().view()}
