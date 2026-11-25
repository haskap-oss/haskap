# harness/runtime/search_settings.py
# Purpose: Reads and saves the search connection settings and each profile's Downloads,
#   Communication and Interrupts. Web search itself has no setting: it is on for every agent
#   that can search, with no search limit (the owner's decision, 2026-11-20).
# Used by: harness.runtime.dispatch_gate, harness.runtime.terminal_net,
#   harness.research.search_policy, harness.research.routes, harness.ui.search_settings_view,
#   harness.cli, and 4 other modules.
# Settings > Web search and each agent profile's settings, kept in <config dir>/web-search.json,
# apart from the profiles' models (agent-profiles.json), so a model change never changes an
# agent's settings. The file:
#     {"version": 1,
#      "enabled": false,             # retired global switch: preserved on read, ignored
#      "fallback": "",               # preferred fallback search connection; "" = Automatic
#      "limit_per_run": 20,          # retired (no search limit): preserved on read, ignored
#      "paid": {"enabled": false,    # searches may be sent on an API key (Paid web search in
#                                    # Settings, Models: off until the person turns it on)
#               "confirmed": true,   # the person was told it bills the key and turned it on
#                                    # there; an "enabled" saved before that setting existed
#                                    # allows only a run's own choice of Kimi Platform search
#               "connection": ""},   # the key it uses; "" = Automatic (routes.PAID_ROUTES)
#      "strict": true,               # retired Strict search limits: preserved, ignored
#      "profiles": {"<profile id>": "auto" | "on" | "off"},   # retired: preserved, ignored
#      "profile_settings": {"<profile id>": {"downloads": "offline" | "registries" | "open",
#                                            "communication": "blind" | "handoffs" | "board",
#                                            "interrupts": "silent" | "notifies" | "asks" | "approval"}},
#      "saved_at": <time>}
# Only the profiles the person set are in "profiles" and "profile_settings"; an unset value reads
# as its home catalogue declaration, so a later choice never rewrites a saved one. Overrides use
# the exact profile id: a variant never inherits another profile's saved trait. A custom agent's
# traits live in its own record instead. The retired raw "network" map migrates once under LOCK:
# true becomes Open, false becomes Registries only, and an absent profile stays at its declaration.
# This module only stores and reads values. It does not enforce them: enforcement happens
# where the readers apply them (harness.runtime.dispatch_gate, harness.research.search_policy).
# Reading or saving sends nothing to any provider and starts no search.

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from harness.catalog.agent_settings import (  # noqa: F401 - compatibility export
    AUTO,
    OFF,
    OFFLINE,
    ON,
    OPEN,
    REGISTRIES,
    TRAITS,
)
from harness.runtime import private_json

NAME = "web-search.json"
LOCK = "web-search.lock"
MODES = TRAITS["web_search"].values
PROFILE_TRAITS = ("downloads", "communication", "interrupts")
RESTRICTED = {"downloads": OFFLINE, "communication": "blind", "interrupts": "silent"}


# Returns the Web search mode a profile's home catalogue entry declares. A saved per-profile
# choice overrides it; variants and custom agents read their home profile's declaration.
def role_default(profile_id: str) -> str:
    from harness.catalog import agent_settings

    return agent_settings.declared_web_search(profile_id)


# Returns the Downloads, Communication or Interrupts value the profile's catalogue entry declares.
def declared_trait(profile_id: str, key: str) -> str:
    from harness.catalog import agent_settings

    if key not in PROFILE_TRAITS:
        raise KeyError(key)
    return agent_settings.declared_values(profile_id)[key]


# Returns the declared values a person may choose now (an unavailable declaration is not one).
def available_values(key: str) -> tuple[str, ...]:
    return tuple(c.value for c in TRAITS[key].choices if c.available)


# Returns the default per-run search limit (harness.research.routes.MAX_SEARCHES_PER_RUN:
# None, no limit).
def _default_limit() -> int | None:
    from harness.providers.search import routes

    return routes.MAX_SEARCHES_PER_RUN


# The web search settings as read, immutable. _of fills every missing value with its default
# and every saved value it cannot use with its restricted value (_of says which); a Settings
# built directly keeps the class defaults, where limit_per_run is 0 (not a valid limit).
# profiles holds only the profiles the person set (an unusable mode reads as "off"); mode_of
# applies role defaults. problems names each saved value that could not be used, with the value
# used instead; source is "env" when the values came from ENV, else "file". Neither is saved.
@dataclass(frozen=True)
class Settings:
    fallback: str = ""
    # No search limit: retired with Strict search limits (None and False, whatever was saved).
    limit_per_run: int | None = None
    paid_enabled: bool = False
    # Paid web search (Settings, Models) is on: turned on there, the person told it bills a key;
    # and the key it uses ("" Automatic).
    paid_on: bool = False
    paid_connection: str = ""
    strict: bool = False
    profiles: dict = field(default_factory=dict)
    profile_settings: dict = field(default_factory=dict)
    saved_at: float = 0.0
    problems: tuple = ()
    source: str = "file"

    # Returns the profile's Web search: On for every profile. The Auto, On and Off choice is
    # retired (web search is on, with no search limit); a saved choice is kept in the file and
    # ignored. Whether an agent can search at all is its tools' (a custom agent's Web access).
    def mode_of(self, profile_id: str) -> str:
        return ON

    # Returns this exact profile's saved Downloads, Communication or Interrupts, else its declaration.
    # profile_values supplies the declaration it already found; direct readers let us find it here.
    def trait_of(self, profile_id: str, key: str, declared: str = "") -> str:
        if key == "web_search":
            return self.mode_of(profile_id)
        if key not in PROFILE_TRAITS:
            raise KeyError(key)
        from harness.runtime import agent_profiles as ap

        definition = ap.BY_ID.get(profile_id)
        value = None if definition is not None and definition.custom else \
            (self.profile_settings.get(profile_id) or {}).get(key)
        return value if value in available_values(key) else declared or declared_trait(profile_id, key)

    # Returns the settings for the page: the global values, the limit bounds, for every agent
    # profile in agent_profiles.PROFILES its mode, whether it was saved, and its default, and
    # "notice": the line about saved values that could not be used and about ENV ("" if none).
    def view(self) -> dict:
        from harness.runtime import agent_profiles as ap

        notice = " ".join(x for x in (
            private_json.problems_note(NAME, self.problems),
            private_json.env_note(ENV)) if x)
        return {"fallback": self.fallback, "paid_enabled": self.paid_enabled,
                "agent_line": ("Web search is on for every agent that can search, with no "
                               "search limit; each search is recorded in the run's Activity."),
                "profiles": {p.id: {"mode": self.mode_of(p.id)} for p in ap.PROFILES},
                "notice": notice}


# Returns the settings file path: <config dir>/web-search.json.
def _path():
    return private_json.config_dir() / NAME


# Returns the settings file as a dict; {} when it is missing, unreadable or not a JSON object.
def _read() -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Converts the retired raw Network in commands map before Settings drops false values. A present
# Downloads override wins. Profiles absent from the old map stay sparse and inherit the catalogue.
def _migrate_doc(doc: dict) -> tuple[dict, bool]:
    if "network" not in doc:
        return doc, False
    out = dict(doc)
    raw = out.pop("network")
    if not isinstance(raw, dict) or ("profile_settings" in out
                                    and not isinstance(out["profile_settings"], dict)):
        return out, True
    all_profiles = dict(out.get("profile_settings") or {})
    for profile_id, on in raw.items():
        if not isinstance(profile_id, str) or not isinstance(on, bool):
            continue
        previous = all_profiles.get(profile_id)
        mine = dict(previous) if isinstance(previous, dict) else {}
        mine.setdefault("downloads", OPEN if on else REGISTRIES)
        all_profiles[profile_id] = mine
    out["profile_settings"] = all_profiles
    return out, True


# Reads and, when needed, atomically persists the one-time legacy conversion under LOCK.
def _read_migrated() -> dict:
    doc = _read()
    if "network" not in doc:
        return doc
    with private_json.locked(LOCK):
        doc, changed = _migrate_doc(_read())
        if changed:
            _write(doc)
        return doc


# Converts a settings dict to Settings. Missing values read as their defaults. A saved value
# that cannot be used reads as its restricted value, never as a wider one, and is named in
# problems. The retired enabled key is ignored without a problem:
# - paid or paid.enabled not an object or not true or false: paid search off;
# - fallback not a subscription search route (routes.SUBSCRIPTION_ROUTES): Automatic ("");
# - the retired strict, limit_per_run and profiles (Web search choices) are ignored;
# - profile_settings not an object: every profile Offline, Blind and Silent; an invalid trait value
#   or profile entry: that trait's restricted value. Custom agents read their own store instead.
# A saved_at that is not a number reads as 0. Keys the reader does not know are ignored.
def _of(doc: dict, source: str = "file") -> Settings:
    from harness.providers.search import routes

    doc, _ = _migrate_doc(doc)
    problems: list[str] = []

    # The retired global "enabled", "strict" and "limit_per_run" values are deliberately
    # ignored, valid or not: web search has no search limit.
    paid, confirmed, key = False, False, ""
    if "paid" in doc:
        raw = doc["paid"]
        if isinstance(raw, dict) and isinstance(raw.get("enabled", False), bool):
            paid = raw.get("enabled", False)
            confirmed = raw.get("confirmed") is True
            key = raw.get("connection", "")
        else:
            problems.append("\"Allow paid search\" is not on or off, so off is used")
        if not (isinstance(key, str) and (key == "" or key in routes.PAID_ROUTES)):
            # Never another key than the one the person chose.
            problems.append("The key chosen for paid web search is not one Haskap can search "
                            "with, so paid web search is off")
            key, confirmed = "", False
    lim = _default_limit()
    fallback = doc.get("fallback", "")
    if not (isinstance(fallback, str) and (fallback == "" or fallback in
                                           routes.SUBSCRIPTION_ROUTES)):
        problems.append("The fallback search connection is not one Haskap can use, so "
                        "Automatic is used")
        fallback = ""
    # The retired per-profile Web search choices, kept as saved and never applied (mode_of).
    raw = doc.get("profiles", {})
    profiles = {k: v for k, v in raw.items() if isinstance(k, str)} \
        if isinstance(raw, dict) else {}
    profile_settings: dict = {}
    raw = doc.get("profile_settings", {})
    if isinstance(raw, dict):
        bad: list[str] = []
        for pid, values in raw.items():
            if not isinstance(pid, str):
                continue
            if not isinstance(values, dict):
                profile_settings[pid] = dict(RESTRICTED)
                bad.append(pid)
                continue
            mine: dict[str, str] = {}
            for key in PROFILE_TRAITS:
                if key not in values:
                    continue
                value = values[key]
                if value in available_values(key):
                    mine[key] = value
                else:
                    mine[key] = RESTRICTED[key]
                    bad.append(f"{pid}.{key}")
            if mine:
                profile_settings[pid] = mine
        if bad:
            problems.append(f"The Downloads, Communication or Interrupts of {', '.join(sorted(bad))} "
                            "cannot be used, so Offline, Blind or Silent is used")
    elif "profile_settings" in doc:
        from harness.runtime import agent_profiles as ap

        profile_settings = {p.id: dict(RESTRICTED) for p in ap.PROFILES}
        problems.append("The agent profiles' Downloads, Communication and Interrupts cannot be read, "
                        "so every agent's are Offline, Blind and Silent")
    return Settings(fallback=fallback, limit_per_run=lim, paid_enabled=paid,
                    paid_on=bool(paid and confirmed), paid_connection=key,
                    strict=False, profiles=profiles, profile_settings=profile_settings,
                    saved_at=private_json.number(doc.get("saved_at")),
                    problems=tuple(problems), source=source)


# The settings handed to a sandboxed run by its supervisor (handoff): the sandbox hides the
# configuration folder (sandbox.hide_haskap_places), and the defaults are not the person's.
# Any process that sets this variable changes what current() returns; checks that must not
# trust the run read saved() instead.
ENV = "HASKAP_WEB_SEARCH_SETTINGS"


# Returns the settings in effect for this process.
# Returns: Settings from the JSON in ENV when it is set and parses to an object; otherwise
#   from the settings file (each unset value its default). ENV that does not parse to an
#   object is ignored and the file is read.
def current() -> Settings:
    import os

    handed = os.environ.get(ENV)
    if handed:
        try:
            doc = json.loads(handed)
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            return _of(doc, "env")
    return _of(_read_migrated())


# Returns the settings from the file only, ignoring ENV. Used where a request is decided
# outside every run's sandbox (harness.runtime.dispatch_gate, the paid search checks), so a
# run's environment cannot change the result.
def saved() -> Settings:
    return _of(_read_migrated())


# Returns the current settings as the JSON string that current() reads back from ENV
# (without saved_at). harness.cli puts it in a sandboxed turn's environment.
def handoff() -> str:
    s = current()
    return json.dumps({"fallback": s.fallback,
                       "paid": {"enabled": s.paid_enabled, "confirmed": s.paid_on,
                                "connection": s.paid_connection},
                       "profiles": s.profiles,
                       "profile_settings": s.profile_settings}, sort_keys=True)


# Writes doc to the settings file with version 1 and saved_at set to now.
# Errors: OSError through private_json.write_json.
# Side effects: Replaces the file atomically with mode 0600.
def _write(doc: dict) -> None:
    private_json.write_json(_path(), {**doc, "version": 1, "saved_at": time.time()})


# Saves Settings > Web search values; keys not given keep their saved value.
# Inputs: changes may hold paid_enabled (bool) and fallback ("" for Automatic, or a
#   subscription route; space is stripped). Other keys are ignored, the retired strict and
#   limit_per_run among them (web search has no search limit). A new fallback must be selectable now
#   (routes.route_for(conn, rts)); re-saving the saved fallback skips that check. Kimi
#   Platform (paid) is always refused as a fallback.
# Returns: {"ok": True, "settings": current().view()}; {"ok": False, "error"} when changes is
#   not a dict; {"ok": False, "errors": {key: reason}, "error": <joined>} when any value is
#   refused, and then nothing is written.
# Errors: OSError through _write.
# Side effects: Holds the web-search.lock flock while reading and writing; rewrites the file
#   from the file as saved (never from ENV or current()), with only the given keys changed:
#   every other key, an unusable one included, is written back as it was. With ENV set, the
#   saved value applies once ENV is removed.
def save(changes: dict, rts=None) -> dict:
    from harness.providers.search import routes

    if not isinstance(changes, dict):
        return {"ok": False, "error": "send the settings as an object"}
    errors: dict[str, str] = {}
    with private_json.locked(LOCK):
        doc, _ = _migrate_doc(_read())
        before = _of(doc)
        new: dict = {}
        for k in ("paid_enabled",):
            if k in changes:
                if isinstance(changes[k], bool):
                    new[k] = changes[k]
                else:
                    errors[k] = "must be on or off"
        if "fallback" in changes:
            conn = changes["fallback"]
            conn = conn.strip() if isinstance(conn, str) else None
            if conn is None:
                errors["fallback"] = "must be a connection id, or empty for Automatic"
            elif conn and conn == routes.KIMI_PLATFORM:
                errors["fallback"] = ("Paid Kimi Platform search is never a fallback; it is "
                                      "chosen per run, with that run's API spending cap.")
            elif conn and conn not in routes.SUBSCRIPTION_ROUTES:
                errors["fallback"] = "That connection has no search Haskap can use."
            elif conn and conn != before.fallback and not routes.route_for(conn, rts).selectable:
                r = routes.route_for(conn, rts)
                errors["fallback"] = (f"{r.name} cannot be chosen: "
                                      f"{(r.reason or 'it cannot be used now').rstrip('.')}.")
            else:
                new["fallback"] = conn
        if errors:
            return {"ok": False, "errors": errors,
                    "error": " ".join(f"{k}: {v}" for k, v in errors.items())}
        if "paid_enabled" in new:
            paid = doc.get("paid") if isinstance(doc.get("paid"), dict) else {}
            doc["paid"] = {**paid, "enabled": new.pop("paid_enabled")}
        _write({**doc, **new})
    return {"ok": True, "settings": current().view()}


# Saves Settings, Models, Paid web search.
# Inputs: on (bool; None keeps it) turns it on only with ``confirm`` True, the person having been
#   told it bills the key; connection ("" Automatic, or one of routes.PAID_ROUTES that can search
#   now; None keeps it). Turning it on, or choosing a key, forgets a refusal the provider gave for
#   search on that key, so it is asked again.
# Returns: {"ok": True, "settings": view()} or {"ok": False, "error"} with nothing written.
# Errors: OSError through _write.
# Side effects: Rewrites the file's "paid" under the web-search.lock flock.
def save_paid(on=None, connection=None, confirm: bool = False, rts=None) -> dict:
    from harness.providers.search import refusals, routes

    if on is not None and not isinstance(on, bool):
        return {"ok": False, "error": "Paid web search must be on or off."}
    if connection is not None and (not isinstance(connection, str) or (
            connection and connection not in routes.PAID_ROUTES)):
        return {"ok": False, "error": "That key has no search Haskap can use."}
    with private_json.locked(LOCK):
        doc, _ = _migrate_doc(_read())
        now = _of(doc)
        if on and not now.paid_on and confirm is not True:
            return {"ok": False, "error": "Confirm that it bills your key first."}
        if connection and not routes.route_for(connection, rts, with_refusal=False).available:
            r = routes.route_for(connection, rts, with_refusal=False)
            return {"ok": False, "error": f"{r.name} can't be used: "
                                          f"{(r.reason or 'it cannot search now').rstrip('.')}."}
        paid = doc.get("paid") if isinstance(doc.get("paid"), dict) else {}
        paid = {**paid, "connection": now.paid_connection if connection is None else connection}
        if on is not None:
            paid.update(enabled=on, confirmed=on)
        _write({**doc, "paid": paid})
    if on or connection:
        for c in ([connection] if connection else routes.PAID_ROUTES):
            refusals.clear(c)
    return {"ok": True, "settings": current().view()}


# Refuses to save an agent profile's Web search mode: the choice is retired (web search is on
# for every agent that can search, with no search limit). Kept so an older page or script is
# told so plainly; nothing is written.
# Inputs: profile_id must be in agent_profiles.BY_ID; mode must be "auto", "on", "off", or
#   "" to remove the saved choice and inherit the home profile's declared default.
# Returns: {"ok": True, "profile", "mode", "settings": current().view()}, or
#   {"ok": False, "error"} for an unknown profile or mode (nothing is written then).
# Errors: OSError through _write.
# Side effects: Holds the web-search.lock flock while reading and writing; rewrites the file
#   from the file as saved (see save), with this profile's mode set or removed. When the saved
#   profiles are not an object (read as every profile off), every other profile is written as off.
def save_profile(profile_id: str, mode: str) -> dict:
    return {"ok": False, "error": "Web search is on for every agent that can search, with no "
                                  "search limit; there is no per-agent choice to save."}


# Saves a built-in profile's Downloads, Communication and Interrupts; its other settings stay unchanged.
# Inputs: values holds only those traits, each a declared available value or "" to remove that exact
#   profile's override. Custom agents keep these values in their own store.
# Returns: {"ok": True, "profile", "values", "saved", "settings": current().view()}, or
#   {"ok": False, "error", "errors"} for an unknown/custom profile or invalid input, before writing.
# Side effects: Holds web-search.lock around the read and atomic write; only this profile's sparse
#   profile_settings entry changes. Unreadable saved entries keep their restricted values.
def save_profile_settings(profile_id: str, values) -> dict:
    from harness.runtime import agent_profiles as ap

    definition = ap.BY_ID.get(profile_id) if isinstance(profile_id, str) else None
    if definition is None:
        return {"ok": False, "error": f"no agent profile {profile_id!r}"}
    if definition.custom:
        return {"ok": False, "error": "a custom agent saves Downloads, Communication and Interrupts itself"}
    if not isinstance(values, dict):
        return {"ok": False, "error": "send the profile settings as an object"}
    errors: dict[str, str] = {}
    unknown = sorted(str(key) for key in set(values) - set(PROFILE_TRAITS))
    if unknown:
        errors["settings"] = f"only Downloads, Communication and Interrupts may be saved, not {', '.join(unknown)}"
    for key in PROFILE_TRAITS:
        if key in values and values[key] not in (*available_values(key), ""):
            errors[key] = (f"must be {', '.join(available_values(key))}, or empty for the "
                           "profile default")
    if errors:
        return {"ok": False, "errors": errors,
                "error": " ".join(f"{key}: {why}" for key, why in errors.items())}
    with private_json.locked(LOCK):
        doc, _ = _migrate_doc(_read())
        raw = doc.get("profile_settings", {})
        all_profiles = {pid: dict(mine) if isinstance(mine, dict) else mine
                        for pid, mine in raw.items()} if isinstance(raw, dict) \
            else {pid: dict(mine) for pid, mine in _of(doc).profile_settings.items()}
        previous = all_profiles.get(profile_id, {})
        mine = dict(previous) if isinstance(previous, dict) else \
            dict(RESTRICTED) if profile_id in all_profiles else {}
        for key in PROFILE_TRAITS:
            if key not in values:
                continue
            if values[key]:
                mine[key] = values[key]
            else:
                mine.pop(key, None)
        if mine:
            all_profiles[profile_id] = mine
        else:
            all_profiles.pop(profile_id, None)
        ordered = {pid: all_profiles[pid] for pid in sorted(all_profiles, key=str)}
        _write({**doc, "profile_settings": ordered})
    now = current()
    raw_saved = {key: mine.get(key, "") for key in PROFILE_TRAITS}
    return {"ok": True, "profile": profile_id,
            "values": {key: now.trait_of(profile_id, key) for key in PROFILE_TRAITS},
            "saved": raw_saved, "settings": now.view()}
