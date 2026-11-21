# harness/runtime/agent_profiles.py
# Purpose: Each agent profile's saved model chain (a primary and up to five backups), its catalogue definition and its validation.
# Used by: harness.agents.chain, harness.agents.roles, harness.providers.availability, harness.ui.server,
#   harness.workflow.definition, harness.runtime.dispatch_gate (interactive), and 20 other
#   modules.
# Every model-driven agent role has one profile, derived from the catalogue
# (harness/catalog/profiles: name, purpose, engine role, needed capabilities, page section),
# plus lead variants, the person's custom agents (harness.catalog.custom, section "My
# agents"), and lead helpers declared here. A profile's saved
# chain is a primary selection and up to five ordered backups. A profile has no selection
# until one is saved: by the person (save), by applying the recommended setup
# (profile_defaults.apply), or by profile_defaults.fill_new_connections filling a
# still-empty profile. A saved selection is kept as it is when the model later
# becomes unavailable; harness.providers.availability reports its state.
# A selection is {"route": <adapter id>, "model": <model reference>}. The route says which
# connection pays and serves it (openai API or chatgpt plan for openai/... models, anthropic
# or claude-code for anthropic/..., kimi or kimi-code, glm or glm-coding; the glm API is
# unsupported, so a new choice of it is refused), so it is part of the choice. Saving records
# the chain in <config dir>/agent-profiles.json (0600, atomic) and who chose it
# (profile_defaults.note_owner); it approves no spending and stores no credential. Whether
# a paid API entry may be used is decided outside this module, at dispatch and Start.

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import tempfile
import time
from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness.paths import config_dir
from harness.runtime import private_json

# The positions of every agent's chain: a primary and up to five ordered
# backups. The one limit: the pages, the recommendation, a run's definition
# and the chains a run resolves all read it from here.
POSITIONS = 6
MAX_BACKUPS = POSITIONS - 1
# Unavailable kinds a choice already saved keeps through a later save: the
# provider's rules or its published retirement and runtime versions changed
# after the person chose it, or the account's plan does not include the model
# (``not_in_plan``), or Haskap does not support the connection
# (``unsupported``), or the plan's context window for the model is smaller
# than the choice needs (``context_limited``), or the agent now needs what the model
# lacks (``capability``: a custom agent given See images; the model is skipped when the
# agent runs). A new choice of that kind is refused.
KEPT_WHEN_SAVED = frozenset({"capability", "restricted", "retired", "runtime_version",
                             "not_in_plan", "unsupported", "context_limited"})


# One agent profile as the catalogue (or this module, for helpers)
# declares it. Immutable. needs are the model capabilities the role requires; mode is
# "interactive" (runs in the conversation with Haskap) or "unattended" (runs in a run).
@dataclass(frozen=True)
class ProfileDef:
    id: str
    name: str
    purpose: str                     # one short sentence
    role: str                        # the engine role (harness.models.Role value)
    needs: tuple[str, ...] = ("tool_calls",)
    lead: bool = False               # may delegate to children
    helper: bool = False             # a delegated child
    # What this profile's children may be (profile ids), for a lead.
    children: tuple[str, ...] = ()
    # The profile this one is a leadership variant of, if any.
    variant_of: str = ""
    group: str = "Agents"
    # How it runs: ``interactive``: each of its turns answers a person's
    # message (the conversation); ``unattended``: in a run, without a
    # person (harness.providers.route_policy's execution modes).
    mode: str = "unattended"
    # A person's custom agent, and whether it is turned on (a disabled one is not offered
    # for new runs). Its variant_of is its home profile (custom.home_of: the built-in whose
    # tables rank it; it grants nothing), and in a team slot it plays the slot's role
    # (harness.agents.chain.role_of).
    custom: bool = False
    enabled: bool = True
    # For a custom agent, the model order it is ranked by (custom.WORK_KINDS), its side of
    # the work ("writer", "reviewer", "reader" or "other", from its home), its capabilities
    # (enforcement.CAPABILITIES_SELECTABLE ids) and the built-in it was copied from; empty
    # for every other profile, whose own id the ranking tables key.
    work_kind: str = ""
    side: str = ""
    capabilities: tuple[str, ...] = ()
    template: str = ""
    # The one line agent lists and pickers show for it (a custom or capability agent's Short
    # description); the purpose when it has none. The purpose is what Haskap
    # reads.
    description: str = ""
    # Interactive and helper profiles declare these here; catalogue profiles use their YAML.
    downloads: str = "open"
    communication: str = "handoffs"
    interrupts: str = "silent"

    # Returns the definition for the page (every field except variant_of).
    def view(self) -> dict:
        return {"id": self.id, "name": self.name, "purpose": self.purpose,
                "description": self.description or self.purpose, "role": self.role,
                "needs": list(self.needs), "lead": self.lead,
                "helper": self.helper, "children": list(self.children), "group": self.group,
                "mode": self.mode, "custom": self.custom, "enabled": self.enabled,
                "work_kind": self.work_kind, "side": self.side,
                "capabilities": list(self.capabilities), "template": self.template,
                "template_name": (BY_ID[self.template].name
                                  if self.template and self.template in BY_ID else "")}


# The order the page lists the agents in (display only; what each agent is
# comes from its catalogue file). An agent not listed here (one added as
# catalogue files) follows, by its section (``group``). A lead sits right
# after the base role it leads, and right before that lead's own helper, so
# the three (or four, for review) read as one group: builder, lead-builder,
# builder-helper; research, lead-researcher, research-helper; reviewer-security,
# reviewer-architecture, lead-reviewer, reviewer-helper.
ORDER = ("spec", "planner", "research", "lead-researcher", "research-helper",
         "builder", "lead-builder", "builder-helper", "documentation", "author", "illustrator",
         "reviewer-security",
         "reviewer-architecture", "lead-reviewer", "reviewer-helper", "evaluator", "coordinator",
         "dependency-check", "escalation", "test-engineer", "browser-acceptance",
         "visual-inspector",
         "cad-builder", "cad-reviewer", "attacker")
GROUPS = ("Planning", "Building", "Review", "Checks", "Agents", "My agents")

# The model-driven agents the catalogue does not hold as team roles, each
# declared here once: a lead's helpers (a helper serves the lead named, and
# is that lead's child).
_HELPERS = (
    ("research-helper", "Research helper", "Answers one assigned question for a lead; reads only.",
     "lead-researcher", "Planning"),
    ("builder-helper", "Builder helper",
     "Builds one assigned part for a lead, in its own working copy.", "lead-builder", "Building"),
    ("reviewer-helper", "Review helper",
     "Inspects one part of a candidate for a lead reviewer; its findings carry no veto.",
     "lead-reviewer", "Review"),
)
# Haskap's own helpers, by profile id: (the profile of the agent each works for, its
# definition, the model requests one of its calls may make). No person configures one and no
# list shows one (neither PROFILES nor BY_ID has them; definition finds them): each runs on the
# chain of the agent it works for, in that agent's conversation
# (harness.agents.repository_reader).
SYSTEM_HELPERS: dict[str, tuple[str, ProfileDef, int]] = {
    "repository-reader": ("spec", ProfileDef(
        "repository-reader", "repository reader", "Reads the repository for Haskap "
        "and returns findings with file and line references.", "helper", helper=True,
        group="Planning", mode="interactive"), 12),
}


# Builds every model-driven agent's ProfileDef from a loaded catalogue.
# Returns: A tuple of each catalogue profile (mode "interactive" when its availability is
#   "before", else "unattended"), each variant (engine role and needs of its first base, lead
#   when it requires "delegation", its helper as child when one is declared for it), each
#   custom agent in cat.custom (its home profile's engine role, its own needs, variant_of
#   its home, group "My agents"), Haskap's own agents in that format (custom.builtin_agents:
#   built-in, in Building or Review) and the helpers (role "helper"). Sorted by ORDER; ids not in ORDER follow, by GROUPS rank, in catalogue order
#   (custom agents: creation order) within a group.
# Errors: KeyError when a variant names a base profile the catalogue does not have.
def _derive(cat) -> tuple[ProfileDef, ...]:
    out: list[ProfileDef] = []
    for p in cat.profiles.values():
        out.append(ProfileDef(p.id, p.name, p.purpose, p.role, needs=tuple(p.model.needs),
                              group=p.group, downloads=p.downloads,
                              communication=p.communication, interrupts=p.interrupts,
                              mode="interactive" if p.availability == "before" else "unattended"))
    helpers_of = {lead: hid for hid, _n, _p, lead, _g in _HELPERS}
    for v in cat.variants.values():
        base = cat.profiles[v.variant_of[0]]
        out.append(ProfileDef(v.id, v.name, v.purpose, base.role, needs=tuple(base.model.needs),
                              lead="delegation" in v.requires,
                              children=(helpers_of[v.id],) if v.id in helpers_of else (),
                              variant_of=base.id, group=base.group))
    for c in getattr(cat, "custom", {}).values():
        home = cat.profiles[c.home]
        out.append(ProfileDef(c.id, c.name, c.purpose or c.description or home.purpose,
                              home.role, needs=tuple(c.needs), variant_of=home.id,
                              group="My agents", custom=True, enabled=c.enabled,
                              work_kind=c.work_kind, side=c.side,
                              capabilities=tuple(c.capabilities), template=c.template,
                              description=c.description))
    from harness.catalog import custom as custom_mod

    for c in custom_mod.builtin_agents().values():
        # Haskap's own agents in the capability format (the CAD Builder and Reviewer): built-in,
        # in the section of the side they work on, ranked by their home's tables.
        home = cat.profiles.get(c.home)
        if home is None:
            continue
        out.append(ProfileDef(c.id, c.name, c.description or c.purpose, home.role,
                              needs=tuple(c.needs), variant_of=home.id,
                              group="Building" if c.side == "writer" else "Review",
                              work_kind=c.work_kind, side=c.side,
                              capabilities=tuple(c.capabilities), template=c.template,
                              description=c.description))
    out += [ProfileDef(hid, name, purpose, "helper", helper=True, group=group, variant_of=lead)
            for hid, name, purpose, lead, group in _HELPERS]
    rank = {g: i for i, g in enumerate(GROUPS)}
    return tuple(sorted(out, key=lambda d: (ORDER.index(d.id) if d.id in ORDER else len(ORDER),
                                            rank.get(d.group, len(GROUPS)))))


_DERIVED: dict[int, tuple[tuple[ProfileDef, ...], dict[str, ProfileDef]]] = {}


# Returns (profiles in page order, id -> ProfileDef) for the catalogue harness.catalog.catalog()
# returns now. The result is cached for that catalogue object (checked by identity, not only
# id()) and derived again when the catalogue object changes.
# Side effects: Replaces the module cache _DERIVED.
def _current() -> tuple[tuple[ProfileDef, ...], dict[str, ProfileDef]]:
    from harness import catalog as cat_mod

    cat = cat_mod.catalog()
    hit = _DERIVED.get(id(cat))
    if hit is None or hit[2] is not cat:
        defs = _derive(cat)
        hit = (defs, {d.id: d for d in defs}, cat)
        _DERIVED.clear()
        _DERIVED[id(cat)] = hit
    return hit[0], hit[1]


# PROFILES: a read-only sequence of every agent, read from the catalogue on each access.
class _Profiles(Sequence):
    # Returns the profile at index i (or a tuple for a slice).
    def __getitem__(self, i):
        return _current()[0][i]

    # Returns the number of profiles now.
    def __len__(self) -> int:
        return len(_current()[0])


# BY_ID: profile id -> ProfileDef, read from the catalogue on each access. Values set on it
# (for example a test's stand-in) are kept in an override dict and win over the derived ones;
# deleting removes only an override.
class _ById(MutableMapping):
    # Starts with no overrides.
    def __init__(self) -> None:
        self._set: dict[str, ProfileDef] = {}

    # Returns the override for k, else the derived profile.
    # Errors: KeyError for an unknown id.
    def __getitem__(self, k: str) -> ProfileDef:
        return self._set[k] if k in self._set else _current()[1][k]

    # Sets an override for k.
    def __setitem__(self, k: str, v: ProfileDef) -> None:
        self._set[k] = v

    # Removes the override for k. Errors: KeyError when k has no override.
    def __delitem__(self, k: str) -> None:
        del self._set[k]

    # Iterates the derived ids, then override-only ids, each once.
    def __iter__(self):
        return iter(dict.fromkeys([*_current()[1], *self._set]))

    # Returns the number of distinct derived and override ids.
    def __len__(self) -> int:
        return len(set(_current()[1]) | set(self._set))


# Every model-driven role, in the order the page lists them in.
PROFILES: Sequence[ProfileDef] = _Profiles()
BY_ID: MutableMapping[str, ProfileDef] = _ById()


# Returns: The definition of profile_id: the profile BY_ID has, else Haskap's own helper of
#   that id (SYSTEM_HELPERS), else None. Read by the code that runs helpers (the delegation
#   roster and the dispatch checks), never by a page or a setting.
def definition(profile_id) -> ProfileDef | None:
    d = BY_ID.get(profile_id)
    if d is None and isinstance(profile_id, str) and profile_id in SYSTEM_HELPERS:
        return SYSTEM_HELPERS[profile_id][1]
    return d


# Returns the built-in profile a custom agent's (or Haskap's own capability agent's) tables are
# read by (its home: its template,
# else one chosen from its capabilities, custom.home_of), for the tables keyed by built-in
# profile id (reviewer sets, search defaults, demand); any other id as it is. A lead variant
# is not mapped: it has rows of its own. What it may do never comes from this.
def base_of(profile_id: str) -> str:
    from harness.catalog import custom

    if not isinstance(profile_id, str) or not (custom.ID_RE.match(profile_id)
                                               or profile_id in custom.BUILTIN_IDS):
        return profile_id
    d = BY_ID.get(profile_id)
    return d.variant_of if d is not None and (d.custom or d.capabilities) and d.variant_of \
        else profile_id


# The profiles that judge work as a reviewer does, the Evaluator's included: held to the same
# independence.
REVIEWER_PROFILES = frozenset({"reviewer-security", "reviewer-architecture", "lead-reviewer",
                               "reviewer-helper", "evaluator"})


# Tells whether a profile judges work as a reviewer does (REVIEWER_PROFILES), a custom
# agent by the profile it runs as (base_of). Moved from harness.agents.chain, which
# re-exports it.
def reviewer_profile(profile: str) -> bool:
    return profile in REVIEWER_PROFILES or base_of(profile) in REVIEWER_PROFILES


# Tells whether an agent's turns answer a person at the conversation (Haskap,
# agent id "spec", or a profile whose mode is interactive) rather than run unattended. The
# entry check (harness.agents.chain.evaluate) and the dispatch gate
# (harness.runtime.dispatch_gate) both ask this. Moved from harness.agents.chain, which
# re-exports it.
def interactive(agent_id: str, profile: str = "") -> bool:
    d = definition(profile)
    return agent_id == "spec" or (d is not None and d.mode == "interactive")


# Raised by save() for a selection that cannot be saved. problems is the validate() list
# [{"slot": "primary"|"backup 1"|...|"backups"|"profile", "message"}]; str() joins them.
class SelectionRefused(ValueError):
    # Keeps problems and builds the message "<slot>: <message>; ...".
    def __init__(self, problems: list[dict]):
        super().__init__("; ".join(f"{p['slot']}: {p['message']}" for p in problems))
        self.problems = problems


# One profile's saved chain as read or about to be written: the primary selection, the
# backups in order (at most MAX_BACKUPS) and the save time.
@dataclass
class Config:
    profile: str
    primary: dict
    backups: list[dict] = field(default_factory=list)
    saved_at: float = 0.0

    # Returns the chain in order: primary first, then the backups.
    def chain(self) -> list[dict]:
        return [self.primary, *self.backups]

    # Returns the chain as a dict for the page.
    def view(self) -> dict:
        return {"profile": self.profile, "primary": self.primary, "backups": self.backups,
                "saved_at": self.saved_at}


# Returns the profiles file path: <config dir>/agent-profiles.json.
def _path() -> Path:
    return config_dir() / "agent-profiles.json"


# Holds an exclusive flock on agent-profiles.lock for the block: one writer at a time across
# threads and processes, because the page saves from several threads and a read-modify-write
# of the whole file would otherwise lose a profile. Readers (get, _read) do not take it.
# Side effects: Creates the config directory and the lock file (0600) if missing.
@contextlib.contextmanager
def _locked():
    lock = _path().with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        os.chmod(lock, 0o600)
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# Returns the profiles file as a dict; {} when it is missing, unreadable, not valid JSON or
# not an object.
def _read() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Returns the profiles file's "profiles" object as a new dict; {} when the file or that value
# is missing, unreadable or not an object. Entries are not checked here (get does).
def profiles_raw() -> dict:
    raw = _read().get("profiles")
    return dict(raw) if isinstance(raw, dict) else {}


# Before a write replaces a file that does not parse as a JSON object, or whose "profiles"
# is there but not an object, copies it to agent-profiles.json.damaged-<local time> (0600):
# the profiles in it are the person's, and an unparseable file is not an empty one.
# Returns: The copy's path, or None when the file cannot be read (including missing) or is a
#   JSON object with no "profiles" or an object there.
# Errors: OSError from the copy or chmod.
def _keep_damaged() -> Path | None:
    p = _path()
    try:
        raw = p.read_bytes()
    except OSError:
        return None
    try:
        # Bytes: json detects UTF-8/16/32; bytes that are no text are a ValueError
        # (UnicodeDecodeError) and the file is kept as damaged.
        doc = json.loads(raw)
        ok = isinstance(doc, dict) and isinstance(doc.get("profiles", {}), dict)
    except ValueError:
        ok = False
    if ok:
        return None
    kept = p.with_name(f"{p.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(p, kept)
    os.chmod(kept, 0o600)
    return kept


# Writes {"version": 1, "profiles": profiles, "settings": settings} to the profiles file. When
# settings is None the file's current settings are preserved, so writing a profile never drops
# the person's global choices (such as spread_reviewers); "settings" is omitted when empty.
# Errors: OSError from the filesystem; the temporary file is removed on any failure.
# Side effects: Writes a 0600 temporary file in the same directory, fsyncs it and replaces
#   the file with os.replace.
def _write(profiles: dict, settings: dict | None = None) -> None:
    if settings is None:
        cur = _read().get("settings")
        settings = dict(cur) if isinstance(cur, dict) else {}
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    doc: dict = {"version": 1, "profiles": profiles}
    if settings:
        doc["settings"] = settings
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=p.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Returns the person's global agent-profile settings object ({} when none). Holds
# spread_reviewers (see spread_reviewers()), each agent's Spread pill (spread_agents,
# spread_agent(); an earlier general switch, spread_models, is dropped: drop_spread_general())
# and the built-in guests' rosters (guest_roster()).
def settings() -> dict:
    s = _read().get("settings")
    return dict(s) if isinstance(s, dict) else {}


# The supervisor's handoff of the person's reviewer-routing choice to a sandboxed run,
# whose configuration folder is hidden. Only this boolean crosses the boundary.
SPREAD_REVIEWERS_ENV = "HASKAP_SPREAD_REVIEWERS"


# Returns whether the person chose to spread reviewers across connections (default False).
def spread_reviewers() -> bool:
    handed = os.environ.get(SPREAD_REVIEWERS_ENV)
    if handed in ("0", "1"):
        return handed == "1"
    return bool(settings().get("spread_reviewers", False))


# Returns the current choice for SPREAD_REVIEWERS_ENV.
def spread_reviewers_handoff() -> str:
    return "1" if spread_reviewers() else "0"


# Sets the spread-reviewers choice, preserving every profile and other setting.
# Errors: OSError through _keep_damaged and _write.
# Side effects: Holds the profiles lock; copies an unparseable file aside first.
def set_spread_reviewers(on: bool) -> None:
    with _locked():
        _keep_damaged()
        s = settings()
        s["spread_reviewers"] = bool(on)
        _write(profiles_raw(), s)


# Drops the general Spread models switch an earlier build kept ("spread_models"; there is none
# now: each agent's pill is the only setting, harness.haskap_agents.spread). Saved off, it first
# turns the pill of every agent in ``agent_ids`` off; saved on, the pills are kept as they are.
# Nothing is written when it is not there. Errors: OSError through _keep_damaged and _write.
def drop_spread_general(agent_ids) -> None:
    with _locked():
        _keep_damaged()
        s = settings()
        if "spread_models" not in s:
            return
        if not s.pop("spread_models"):
            flags = dict(s["spread_agents"]) if isinstance(s.get("spread_agents"), dict) else {}
            flags.update({str(a): False for a in agent_ids})
            s["spread_agents"] = flags
        _write(profiles_raw(), s)


# Returns whether agent ``agent_id`` ("haskap", a guest's or a custom agent's id) takes part in
# Spread models: its own pill (its View agent on Agents and workflows), kept under
# "spread_agents" (default True).
def spread_agent(agent_id: str) -> bool:
    raw = settings().get("spread_agents")
    got = raw.get(agent_id) if isinstance(raw, dict) else None
    return got if isinstance(got, bool) else True


# Returns {agent id: its pill} for every agent whose pill was set (the others are on).
def spread_agents() -> dict[str, bool]:
    raw = settings().get("spread_agents")
    return {str(k): v for k, v in raw.items() if isinstance(v, bool)} if isinstance(raw, dict) \
        else {}


# Saves agent ``agent_id``'s Spread pill, preserving every profile and other setting.
# Errors: OSError through _keep_damaged and _write.
def set_spread_agent(agent_id: str, on: bool) -> None:
    with _locked():
        _keep_damaged()
        s = settings()
        flags = dict(s["spread_agents"]) if isinstance(s.get("spread_agents"), dict) else {}
        flags[str(agent_id)] = bool(on)
        s["spread_agents"] = flags
        _write(profiles_raw(), s)


# Saves several agents' Spread pills at once ({agent id: bool}, merged into the saved ones), as
# the button for all on Agents and workflows sets them; every profile and other setting kept.
# Errors: OSError through _keep_damaged and _write.
def set_spread_agents(flags: dict) -> None:
    with _locked():
        _keep_damaged()
        s = settings()
        saved = dict(s["spread_agents"]) if isinstance(s.get("spread_agents"), dict) else {}
        saved.update({str(k): bool(v) for k, v in flags.items()})
        s["spread_agents"] = saved
        _write(profiles_raw(), s)


# Returns a built-in guest's roster of models as the person saved it (harness.haskap_agents.
# groupchat.GUESTS), in order: [{"route", "model"}]; None when they never changed it (its
# default then follows what is connected: harness.haskap_agents.spread.default_roster). [] is a
# list they emptied themselves. Built-in agents keep theirs with the person's settings, under
# "rosters"; Haskap's and a custom agent's are their profile's chain.
def guest_roster_saved(guest_id: str) -> list[dict] | None:
    raw = settings().get("rosters")
    rows = raw.get(guest_id) if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return None
    return [r for r in (normalise(x) for x in rows) if r][:POSITIONS]


# Returns a built-in guest's saved roster ([] when none is saved: guest_roster_saved).
def guest_roster(guest_id: str) -> list[dict]:
    return guest_roster_saved(guest_id) or []


# Saves a built-in guest's roster (``rows``, normalised, at most POSITIONS; [] is kept as the
# person's own empty list; None forgets it, so its default follows what is connected again),
# preserving every profile and other setting. Errors: OSError through _keep_damaged and _write.
def set_guest_roster(guest_id: str, rows: list[dict] | None) -> list[dict]:
    clean = [r for r in (normalise(x) for x in rows or []) if r][:POSITIONS]
    with _locked():
        _keep_damaged()
        s = settings()
        rosters = dict(s.get("rosters") or {}) if isinstance(s.get("rosters"), dict) else {}
        if rows is None:
            rosters.pop(guest_id, None)
        else:
            rosters[guest_id] = clean
        if rosters:
            s["rosters"] = rosters
        else:
            s.pop("rosters", None)
        _write(profiles_raw(), s)
    return clean


# Returns a selection as {"route", "model"} with surrounding space stripped, or None when sel
# is not a dict or has no model. A missing route defaults to the model reference's prefix
# (providers.split), which for openai/..., anthropic/..., kimi/... and glm/... is the API
# route, not the subscription route. The route is not checked here.
def normalise(sel: dict | None) -> dict | None:
    from harness import providers

    if not isinstance(sel, dict) or not str(sel.get("model") or "").strip():
        return None
    model = str(sel["model"]).strip()
    route = str(sel.get("route") or "").strip() or (providers.split(model)[0])
    return {"route": route, "model": model}


# Returns a profile's saved chain, never a default.
# Returns: Config with the normalised primary and the valid backups (at most MAX_BACKUPS), or
#   None when nothing is saved for the profile or its primary is not a valid selection.
# A saved_at that is not a number reads as 0; backups that are not a list read as none.
def get(profile_id: str) -> Config | None:
    raw = profiles_raw().get(profile_id)
    if not isinstance(raw, dict):
        return None
    primary = normalise(raw.get("primary"))
    if primary is None:
        return None
    listed = raw.get("backups") if isinstance(raw.get("backups"), list) else []
    backups = [b for b in (normalise(x) for x in listed) if b][:MAX_BACKUPS]
    return Config(profile_id, primary, backups, private_json.number(raw.get("saved_at")))


# Returns {profile id: Config} for every current profile with a saved chain; file entries for
# ids not in PROFILES are left out. Such an entry (a built-in agent Haskap removed) is unsupported
# data: never read or used, and kept in the file as it is by every save (never converted).
def saved() -> dict[str, Config]:
    return {p.id: c for p in PROFILES if (c := get(p.id)) is not None}


# Checks whether a chain may be saved for a profile.
# Inputs: primary and backups are selections (normalised here); rts is the connection routes
#   map passed to availability.of (None: read now).
# Returns: A list of {"slot", "message"}; empty when the chain may be saved. An unknown
#   profile or a missing primary returns that one problem at once. Otherwise: more than
#   MAX_BACKUPS backups (only the first MAX_BACKUPS are checked further), an empty backup,
#   and a backup equal to an earlier entry. Each entry availability.of reports unavailable is
#   refused when its kind is in availability.INCOMPATIBLE (except a KEPT_WHEN_SAVED kind on an
#   entry already in the saved chain), or in NEEDS_CONNECTION or NEEDS_TIER and not already
#   saved. Other unavailable kinds, for example "limited" (at a usage limit), are accepted.
def validate(profile_id: str, primary: dict | None, backups: list[dict] | None = (),
             rts=None) -> list[dict]:
    from harness.providers import availability

    d = BY_ID.get(profile_id)
    if d is None:
        return [{"slot": "profile", "message": f"no agent profile {profile_id!r}"}]
    out: list[dict] = []
    p = normalise(primary)
    if p is None:
        return [{"slot": "primary", "message": "Choose a primary model."}]
    backups = list(backups or ())
    if len(backups) > MAX_BACKUPS:
        out.append({"slot": "backups", "message": f"At most {MAX_BACKUPS} backups."})
    # A choice already saved stays, whatever has happened to its connection
    # since: only a choice new to this profile has to be usable to be saved.
    current = get(profile_id)
    kept = {(c["route"], c["model"]) for c in (current.chain() if current else [])}
    seen = {(p["route"], p["model"])}
    for slot, sel in [("primary", p), *((f"backup {i + 1}", normalise(b))
                                        for i, b in enumerate(backups[:MAX_BACKUPS]))]:
        if sel is None:
            out.append({"slot": slot, "message": "Choose a model or remove this backup."})
            continue
        if slot != "primary":
            key = (sel["route"], sel["model"])
            if key in seen:
                out.append({"slot": slot, "message": "Already in this chain."})
                continue
            seen.add(key)
        a = availability.of(sel, d.needs, profile=profile_id, rts=rts)
        if a["available"]:
            continue
        retained = (sel["route"], sel["model"]) in kept
        # A connection the provider's rules keep Haskap from using
        # (route_policy), a model the provider has since retired there or one
        # its pinned runtime no longer runs (availability.catalogue_refusal):
        # a choice already saved on it may stay in the chain, but is never eligible.
        if (a["kind"] in availability.INCOMPATIBLE and not (
                a["kind"] in KEPT_WHEN_SAVED and retained)) or (
                a["kind"] in (availability.NEEDS_CONNECTION | availability.NEEDS_TIER)
                and not retained):
            out.append({"slot": slot, "message": a["reason"]})
    return out


# Saves a profile's chain, replacing the saved one.
# Returns: The saved Config (normalised entries, saved_at now).
# Errors: SelectionRefused with the validate() problems (nothing is written); OSError through
#   _keep_damaged and _write (a file that is not text is kept aside as damaged, not raised).
# Side effects: Holds the profiles lock. Copies an unparseable file aside (_keep_damaged); the
#   new file then holds only this profile, since the unparseable content reads as empty.
#   Rewrites the file. Records the save as the person's own choice
#   (profile_defaults.note_owner); OSError, ValueError and TypeError from that are ignored.
def save(profile_id: str, primary: dict | None, backups: list[dict] | None = (),
         rts=None) -> Config:
    with _locked():
        problems = validate(profile_id, primary, backups, rts=rts)
        if problems:
            raise SelectionRefused(problems)
        cfg = Config(profile_id, normalise(primary),
                     [b for b in (normalise(x) for x in backups or ()) if b][:MAX_BACKUPS],
                     time.time())
        _keep_damaged()
        data = profiles_raw()
        data[profile_id] = {"primary": cfg.primary, "backups": cfg.backups,
                            "saved_at": cfg.saved_at}
        _write(data)
        # Who chose it, for Apply recommended setup: the person's own choice is
        # kept (harness.runtime.profile_defaults.standing). Never fails the save.
        from harness.runtime import profile_defaults

        with contextlib.suppress(OSError, ValueError, TypeError):
            profile_defaults.note_owner(profile_id, cfg.saved_at)
        return cfg


# Removes a profile's saved chain (back to empty); other profiles are not changed.
# Returns: True when an entry was removed and the file rewritten; False when there was none
#   (nothing is written).
# Errors: OSError through _keep_damaged and _write.
# Side effects: Holds the profiles lock; copies an unparseable file aside first.
def clear(profile_id: str) -> bool:
    with _locked():
        _keep_damaged()
        data = profiles_raw()
        if profile_id not in data:
            return False
        del data[profile_id]
        _write(data)
        return True


# Returns a profile as the page shows it, without changing the saved chain.
# Returns: The ProfileDef view plus "saved" (Config view or None), "chain" (one row per saved
#   entry with its availability now, the agent_status entry fields, "billing" and, for an
#   entry not eligible now, "skip"), "status" and "effective" (None when nothing is saved).
# Errors: KeyError for an unknown profile id.
def view(profile_id: str, rts=None) -> dict:
    from harness.catalog import agent_settings
    from harness.providers import availability

    d = BY_ID[profile_id]
    cfg = get(profile_id)
    out = {**d.view(), "saved": cfg.view() if cfg else None, "chain": [],
           "agent_settings": agent_settings.profile_view(profile_id)}
    if cfg:
        for i, sel in enumerate(cfg.chain()):
            a = availability.of(sel, d.needs, profile=profile_id, rts=rts)
            out["chain"].append({"slot": "primary" if i == 0 else f"backup {i}", **sel,
                                 "available": a["available"], "reason": a["reason"],
                                 "kind": a["kind"], **({"limit": a["limit"]} if a.get("limit") else {})})
    # The agent's status (``availability.agent_status``, the one routing
    # decision): Available when an entry of its saved chain is eligible, the
    # first such entry being the one used. The saved order is never rewritten,
    # a turned-off connection is only passed over. No run exists here: a paid
    # API backup counts pending the spending approval asked at Start, and a
    # reviewer's independence is checked at Start.
    st = (availability.agent_status(profile_id, cfg.chain(), availability.Context("profile"),
                                     rts=rts, rows=out["chain"]) if cfg else None)
    for row, e in zip(out["chain"], (st or {}).get("entries") or [], strict=False):
        row.update({k: e[k] for k in ("name", "route_name", "route_kind", "label", "pending")})
        # How the position is billed, and, when the one per-entry check refuses
        # it now, that a run passes over it without a request.
        row["billing"] = "subscription" if e["route_kind"] == "subscription" else "api"
        if not e["available"]:
            row["skip"] = f"Skipped at runtime: {e['reason'] or 'it cannot be used now'}"
    out["status"] = ({k: v for k, v in st.items() if k != "entries"} if st else None)
    out["effective"] = availability.view_of(st) if st else None
    return out


# Returns view() for every profile in page order.
def views(rts=None) -> list[dict]:
    return [view(p.id, rts=rts) for p in PROFILES]
