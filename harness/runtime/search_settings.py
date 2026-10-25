# harness/runtime/search_settings.py
# Purpose: Reads and saves the web search settings (global switch, fallback, per-run limit, paid search, strict limits, per profile) and each built-in profile's Network in commands.
# Used by: harness.runtime.dispatch_gate, harness.runtime.terminal_net,
#   harness.research.search_policy, harness.research.routes, harness.ui.search_settings_view,
#   harness.cli, and 4 other modules.
# Settings > Web search and each agent profile's Web search, kept in <config dir>/web-search.json,
# apart from the profiles' models (agent-profiles.json), so a model change never changes an
# agent's web search. The file:
#     {"version": 1,
#      "enabled": false,             # the global switch; off (the default, also when unset)
#                                    # blocks every agent and run
#      "fallback": "",               # preferred fallback search connection; "" = Automatic
#      "limit_per_run": 20,          # searches one run may make
#      "paid": {"enabled": false},   # paid search may be chosen for a run (still per run,
#                                    # with that run's API spending approval and cap)
#      "strict": true,               # Strict search limits: no search route or model that
#                                    # keeps the run's limit only after a search is sent
#      "profiles": {"<profile id>": "auto" | "on" | "off"},
#      "network": {"<profile id>": true | false},   # a built-in profile's Network in commands
#      "saved_at": <time>}
# Only the profiles the person set are in "profiles"; an unset profile reads as its role's
# default (role_default), so a later change of defaults never rewrites a choice.
# "network" holds each built-in profile's Network in commands (off when unset); a run keeps the
# team's at Start in its search permissions (harness.research.search_policy.compute), which
# harness.runtime.terminal_net reads; terminal_net.network_refusal decides which profiles may
# have it. A custom agent's is its own capability, never here.
# This module only stores and reads values. It does not enforce them: enforcement happens
# where the readers apply them (harness.runtime.dispatch_gate, harness.research.search_policy).
# Reading or saving sends nothing to any provider and starts no search.

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from harness.runtime import private_json

NAME = "web-search.json"
LOCK = "web-search.lock"
AUTO, ON, OFF = "auto", "on", "off"
MODES = (AUTO, ON, OFF)
# Roles whose agents judge others' work: Off unless the person chooses
# otherwise (the same ids as harness.agents.chain.REVIEWER_PROFILES).
OFF_BY_DEFAULT = frozenset({"evaluator", "reviewer-security", "reviewer-architecture",
                            "lead-reviewer", "reviewer-helper"})
LIMIT_MIN, LIMIT_MAX = 1, 100


# Returns the Web search mode of a profile the person has not set: "off" for the Evaluator
# and the reviewer profiles (OFF_BY_DEFAULT) and for a custom agent that works as one
# (agent_profiles.base_of), "auto" for every other id.
def role_default(profile_id: str) -> str:
    from harness.runtime import agent_profiles as ap

    return OFF if ap.base_of(profile_id) in OFF_BY_DEFAULT else AUTO


# Returns the default per-run search limit (harness.research.routes.MAX_SEARCHES_PER_RUN).
def _default_limit() -> int:
    from harness.research import routes

    return routes.MAX_SEARCHES_PER_RUN


# The web search settings as read, immutable. _of fills every missing value with its default
# and every saved value it cannot use with its restricted value (_of says which); a Settings
# built directly keeps the class defaults, where limit_per_run is 0 (not a valid limit).
# profiles holds only the profiles the person set (an unusable mode reads as "off"); mode_of
# applies role defaults. problems names each saved value that could not be used, with the value
# used instead; source is "env" when the values came from ENV, else "file". Neither is saved.
@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    fallback: str = ""
    limit_per_run: int = 0
    paid_enabled: bool = False
    # Strict search limits (harness.research.routes.strict_of): on unless turned off. A run
    # keeps the value it started with (its kept permissions, search_policy.compute).
    strict: bool = True
    profiles: dict = field(default_factory=dict)
    network: dict = field(default_factory=dict)
    saved_at: float = 0.0
    problems: tuple = ()
    source: str = "file"

    # Returns the profile's saved mode when it is valid, else its role default.
    def mode_of(self, profile_id: str) -> str:
        m = self.profiles.get(profile_id)
        return m if m in MODES else role_default(profile_id)

    # Returns the settings for the page: the global values, the limit bounds, for every agent
    # profile in agent_profiles.PROFILES its mode, whether it was saved, and its default, and
    # "notice": the line about saved values that could not be used and about ENV ("" if none).
    def view(self) -> dict:
        from harness.runtime import agent_profiles as ap

        notice = " ".join(x for x in (
            private_json.problems_note(NAME, self.problems),
            private_json.env_note(ENV)) if x)
        return {"enabled": self.enabled, "fallback": self.fallback,
                "limit_per_run": self.limit_per_run, "paid_enabled": self.paid_enabled,
                "strict": self.strict,
                "profiles": {p.id: {"mode": self.mode_of(p.id), "saved": p.id in self.profiles,
                                    "default": role_default(p.id)} for p in ap.PROFILES},
                "limits": {"min": LIMIT_MIN, "max": LIMIT_MAX}, "notice": notice}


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


# Converts a settings dict to Settings. A missing value reads as its default (web search
# itself is off until the person turns it on). A saved value
# that cannot be used reads as its restricted value, never as a wider one, and is named in
# problems:
# - enabled not true or false: off (no agent or run searches);
# - paid or paid.enabled not an object or not true or false: paid search off;
# - strict not true or false: on;
# - limit_per_run not a whole number from LIMIT_MIN to LIMIT_MAX: LIMIT_MIN;
# - fallback not a subscription search route (routes.SUBSCRIPTION_ROUTES): Automatic ("");
# - profiles not an object: every agent profile off; one profile's mode not auto, on or off:
#   that profile off (an entry with a key that is not a string is left out).
# A saved_at that is not a number reads as 0. Keys the reader does not know are ignored.
def _of(doc: dict, source: str = "file") -> Settings:
    from harness.research import routes

    problems: list[str] = []

    # Returns doc[key] when it is a bool; the default when key is missing; else bad (noted).
    def switch(key: str, default: bool, bad: bool, words: str) -> bool:
        if key not in doc:
            return default
        if isinstance(doc[key], bool):
            return doc[key]
        problems.append(f"\"{words}\" is not on or off, so {'on' if bad else 'off'} is used")
        return bad

    enabled = switch("enabled", False, False, "Allow agents to search the web")
    strict = switch("strict", True, True, "Strict search limits")
    paid = False
    if "paid" in doc:
        raw = doc["paid"]
        if isinstance(raw, dict) and isinstance(raw.get("enabled", False), bool):
            paid = raw.get("enabled", False)
        else:
            problems.append("\"Allow paid search\" is not on or off, so off is used")
    lim = _default_limit()
    if "limit_per_run" in doc:
        got = private_json.whole(doc["limit_per_run"], LIMIT_MIN, LIMIT_MAX)
        if got is None:
            lim = LIMIT_MIN
            problems.append(f"\"Searches per run\" is not a whole number from {LIMIT_MIN} to "
                            f"{LIMIT_MAX}, so {LIMIT_MIN} is used")
        else:
            lim = got
    fallback = doc.get("fallback", "")
    if not (isinstance(fallback, str) and (fallback == "" or fallback in
                                           routes.SUBSCRIPTION_ROUTES)):
        problems.append("The fallback search connection is not one Haskap can use, so "
                        "Automatic is used")
        fallback = ""
    profiles: dict = {}
    if "profiles" in doc:
        raw = doc["profiles"]
        if isinstance(raw, dict):
            profiles = {k: (v if v in MODES else OFF) for k, v in raw.items() if isinstance(k, str)}
            bad = sorted(k for k, v in raw.items() if isinstance(k, str) and v not in MODES)
            if bad:
                problems.append(f"The Web search of {', '.join(bad)} is not auto, on or off, "
                                "so off is used")
        else:
            from harness.runtime import agent_profiles as ap

            profiles = {p.id: OFF for p in ap.PROFILES}
            problems.append("The agent profiles' Web search cannot be read, so every agent's "
                            "is off")
    network: dict = {}
    raw = doc.get("network", {})
    if isinstance(raw, dict):
        network = {k: v for k, v in raw.items() if isinstance(k, str) and v is True}
        bad = sorted(k for k, v in raw.items() if isinstance(k, str) and not isinstance(v, bool))
        if bad:
            problems.append(f"The Network in commands of {', '.join(bad)} is not on or off, so "
                            "off is used")
    else:
        problems.append("The agent profiles' Network in commands cannot be read, so every "
                        "agent's is off")
    return Settings(enabled=enabled, fallback=fallback, limit_per_run=lim, paid_enabled=paid,
                    strict=strict, profiles=profiles, network=network,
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
    return _of(_read())


# Returns the settings from the file only, ignoring ENV. Used where a request is decided
# outside every run's sandbox (harness.runtime.dispatch_gate, the paid search checks), so a
# run's environment cannot change the result.
def saved() -> Settings:
    return _of(_read())


# Returns the current settings as the JSON string that current() reads back from ENV
# (without saved_at). harness.cli puts it in a sandboxed turn's environment.
def handoff() -> str:
    s = current()
    return json.dumps({"enabled": s.enabled, "fallback": s.fallback,
                       "limit_per_run": s.limit_per_run, "paid": {"enabled": s.paid_enabled},
                       "strict": s.strict, "profiles": s.profiles, "network": s.network},
                      sort_keys=True)


# Writes doc to the settings file with version 1 and saved_at set to now.
# Errors: OSError through private_json.write_json.
# Side effects: Replaces the file atomically with mode 0600.
def _write(doc: dict) -> None:
    private_json.write_json(_path(), {**doc, "version": 1, "saved_at": time.time()})


# Saves Settings > Web search values; keys not given keep their saved value.
# Inputs: changes may hold enabled, paid_enabled, strict (bool), limit_per_run (int from
#   LIMIT_MIN to LIMIT_MAX) and fallback ("" for Automatic, or a subscription route; space is
#   stripped). Other keys are ignored. A new fallback must be selectable now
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
    from harness.research import routes

    if not isinstance(changes, dict):
        return {"ok": False, "error": "send the settings as an object"}
    errors: dict[str, str] = {}
    with private_json.locked(LOCK):
        doc = _read()
        before = _of(doc)
        new: dict = {}
        for k in ("enabled", "paid_enabled", "strict"):
            if k in changes:
                if isinstance(changes[k], bool):
                    new[k] = changes[k]
                else:
                    errors[k] = "must be on or off"
        if "limit_per_run" in changes:
            v = changes["limit_per_run"]
            if private_json.whole(v, LIMIT_MIN, LIMIT_MAX) is not None:
                new["limit_per_run"] = v
            else:
                errors["limit_per_run"] = f"must be a whole number from {LIMIT_MIN} to {LIMIT_MAX}"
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


# Saves one agent profile's Web search mode; its models and other profiles are not changed.
# Inputs: profile_id must be in agent_profiles.BY_ID; mode must be "auto", "on" or "off".
# Returns: {"ok": True, "profile", "mode", "settings": current().view()}, or
#   {"ok": False, "error"} for an unknown profile or mode (nothing is written then).
# Errors: OSError through _write.
# Side effects: Holds the web-search.lock flock while reading and writing; rewrites the file
#   from the file as saved (see save), with this profile's mode set. When the saved profiles
#   are not an object (read as every profile off), every other profile is written as off.
def save_profile(profile_id: str, mode: str) -> dict:
    from harness.runtime import agent_profiles as ap

    if profile_id not in ap.BY_ID:
        return {"ok": False, "error": f"no agent profile {profile_id!r}"}
    if mode not in MODES:
        return {"ok": False, "error": "Web search must be auto, on or off"}
    with private_json.locked(LOCK):
        doc = _read()
        raw = doc.get("profiles", {})
        profiles = dict(raw) if isinstance(raw, dict) else dict(_of(doc).profiles)
        profiles[profile_id] = mode
        _write({**doc, "profiles": dict(sorted(profiles.items(), key=lambda kv: str(kv[0])))})
    return {"ok": True, "profile": profile_id, "mode": mode, "settings": current().view()}


# Saves one built-in profile's Network in commands; nothing else is changed.
# Inputs: profile_id must be a profile terminal_net.network_refusal accepts; on is a bool.
# Returns: {"ok": True, "profile", "on"}, or {"ok": False, "error"} (nothing is written then).
# Errors: OSError through _write.
# Side effects: Holds the web-search.lock flock while reading and writing; rewrites the file
#   from the file as saved, with this profile's value set (an unreadable "network" is
#   replaced by this one value).
def save_network(profile_id: str, on) -> dict:
    from harness.runtime import terminal_net

    why = terminal_net.network_refusal(profile_id)
    if why:
        return {"ok": False, "error": why}
    if not isinstance(on, bool):
        return {"ok": False, "error": "Network in commands must be on or off"}
    with private_json.locked(LOCK):
        doc = _read()
        raw = doc.get("network", {})
        network = {k: v for k, v in raw.items() if isinstance(k, str)} \
            if isinstance(raw, dict) else {}
        network[profile_id] = on
        _write({**doc, "network": dict(sorted(network.items()))})
    return {"ok": True, "profile": profile_id, "on": on}
