# harness/catalog/custom.py
# Purpose: Custom agents: the record, its store with version history, the catalogue overlay, effective tools, export and import.
# Used by: harness.catalog (catalog() overlay), harness.catalog.protocols, harness.runtime.agent_profiles,
#   harness.workflow, harness.ui (custom agent routes).
#
# A custom agent is a person's own agent: a name, a purpose, instructions, the skills it
# carries from installed skill packs (skills: [{entry, skill}], only skills a pack's manifest
# offers, harness.haskap_agents.catalog_view.skill_problem; given to it when it runs as a
# guest's skill is, harness.workflow.v4.custom_addition, and as a host workflow's step,
# harness.host.saved_agents, which pins its version from history) and the capabilities it may use (harness.catalog.enforcement.CAPABILITIES_SELECTABLE: read
# files, edit files, run commands, web access, project context, run records, see images, use the
# app in a browser, and the like). It has no fixed role: the slot or step it
# fills chooses the executor (environment, sandbox, permissions, authority, output), and
# harness.catalog.protocols decides from its capabilities whether it may fill it. A run
# gives it the tools of that executor that its capabilities name and nothing more
# (harness.agents.roles.capability_mask); a capability never adds a tool the executor
# does not build. Capabilities are read from a closed vocabulary, never from text, so a
# name, instructions or an imported file cannot grant anything. A built-in agent may be
# its template: copied once (its capabilities, purpose, model order), it grants nothing
# afterwards. The model chain, Web search mode and Context management stay in their own
# stores, keyed by the custom id (harness.runtime.agent_profiles and the others).
#
# Store: <config dir>/custom-agents/<id>.json, one file per agent, 0600, atomic, one writer
# at a time (private_json.locked). One schema (SCHEMA); a file of another schema is listed
# as unsupported and never used, a file that cannot be read is kept aside as
# <id>.json.damaged-<local time> and never used. Every save raises the version and keeps
# the previous record in "history" (the last HISTORY_KEEP).
#
# Catalogue overlay: harness.catalog.catalog() returns the YAML library with the usable
# custom agents (Catalog.custom). Inside using(params), or after install(definition) in a
# run's process, the custom agents are the run's snapshot (parameters.custom_agents) and
# never the store, so editing, disabling or deleting an agent never changes a started run.

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from harness.catalog.enforcement import (
    CAPABILITIES_SELECTABLE,
    WEB_WHEN_ALLOWED,
    restrictions,
    tools_of_capabilities,
    web_access,
)

SCHEMA = 2
DIR = "custom-agents"
LOCK = "custom-agents.lock"
GROUP = "My agents"
HISTORY_KEEP = 20
ID_RE = re.compile(r"^ca-[0-9a-f]{10}$")
# Haskap's own agents in this record format (built-in agents, shipped in harness/catalog/agents
# as <id>.json): listed with the built-in agents, never stored, edited or deleted; a person
# duplicates one into My agents. Their ids are not "ca-" ids.
BUILTIN_IDS = ("cad-builder", "cad-reviewer", "attacker")
# Built-in agents Haskap no longer has, by id, with the name a person knew each by. Nothing maps
# one to another agent: a saved workflow or setup that names one is refused with
# removed_sentence. A current built-in (BUILTIN_IDS) is never treated as removed, even if its
# id appears here: callers check BUILTIN_IDS first.
REMOVED = {"fact-investigator": "Investigator", "data-analyst": "Data analyst",
           "simulated-user": "Simulated user"}
BUILTIN_DIR = Path(__file__).resolve().parent / "agents"
# The built-in team profiles a custom agent may start from (its template): copied once,
# granting nothing afterwards. Haskap's infrastructure roles, the lead variants and the
# helpers are not templates.
TEMPLATES = ("research", "builder", "documentation", "reviewer-security",
             "reviewer-architecture", "coordinator", "evaluator", "test-engineer",
             "browser-acceptance", "visual-inspector")
# The capabilities a new agent has when none are chosen.
DEFAULT_CAPABILITIES = tuple(c for c, v in CAPABILITIES_SELECTABLE.items() if v.default)
# The model orders a custom agent may be ranked by (harness.runtime.profile_defaults.ORDERS
# keys used by team roles).
WORK_KINDS = ("deep", "code", "split", "light", "vision")
# Text fields: (least, most) characters.
LENGTHS = {"name": (2, 60), "description": (0, 160), "purpose": (0, 600),
           "instructions": (0, 8000), "inputs_note": (0, 400), "outputs_note": (0, 400)}
# The fields a person sets; everything else in a record is Haskap's (needs are derived
# from the capabilities).
EDITABLE = ("name", "description", "purpose", "template", "instructions", "capabilities",
            "inputs", "inputs_note", "outputs", "outputs_note", "work_kind", "limits",
            "downloads", "communication", "interrupts", "skills")
# The most skills an agent carries, and the fields of one (SkillRef).
MAX_SKILLS = 12
SKILL_KEYS = ("entry", "skill")
# What an export carries (EDITABLE): no ids, versions, history, times, enabled state,
# model chain, Web search, Context management or authorization. An import never gains
# project context or Web access; legacy Network in commands is filtered and a missing
# Downloads field stays Registries only (IMPORT_NEVER; import_agent). Its skills are kept only
# from skill packs this catalog lists and this computer has installed (importable_skills).
EXPORTED = EDITABLE
IMPORT_NEVER = frozenset({"project_context", "web_access", "network_commands"})
EXPORT_FORMAT = "haskap-agent"
EXPORT_VERSION = 2
# The fields of an expected input or output (ArtifactRef).
REF_KEYS = ("kind", "name", "required", "format")
# Record fields a run's snapshot leaves out: they do not change what the agent does.
_NOT_SNAPSHOT = {"history", "created", "saved_at", "enabled", "mention"}
# Record fields a catalogue digest leaves out (wording a person reads).
_DISPLAY = {"name", "description"}
_TEXT_OK = re.compile(r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$")


# A custom agent that cannot be saved: problems are [{"field", "message"}].
class AgentRefused(ValueError):
    # Keeps problems; the message joins them.
    def __init__(self, problems: list[dict]):
        super().__init__("; ".join(f"{p['field']}: {p['message']}" for p in problems))
        self.problems = problems


# A custom agent that a saved workflow uses, so it cannot be deleted: names are the
# workflows' names.
class AgentInUse(ValueError):
    # Keeps names; the message says what to do.
    def __init__(self, names: list[str]):
        super().__init__(f"Used by {', '.join(names)}. Remove it there first, or disable it.")
        self.names = names


# Lower-only limits of a custom agent: model requests per call and minutes per call.
class AgentLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    requests_per_call: int | None = Field(default=None, ge=1, le=400)
    timeout_minutes: int | None = Field(default=None, ge=1, le=600)


# One earlier version of a record, kept in its history.
class HistoryEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    version: int = Field(ge=1)
    saved_at: float
    sha256: str
    record: dict[str, Any]


# An input an agent expects or an output it makes: an artifact kind
# (harness.workflow.artifacts.KINDS), an optional name, whether it is required, and an
# optional format (a file extension or media type). Frozen.
class ArtifactRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: str
    name: str = ""
    required: bool = True
    format: str = ""


# A skill an agent carries: a skill pack's entry id and the name of one of the skills its
# manifest offers (pack.skills). Frozen.
class SkillRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    entry: str
    skill: str


# A custom agent record (frozen, unknown keys refused). The docstring is the pydantic
# schema description and is kept as it is.
class CustomAgent(BaseModel):
    """A person's own agent: its name, purpose, instructions and the capabilities it may
    use; the slot or step it fills decides how it runs."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_version: Literal[2] = Field(alias="schema")
    id: str
    version: int = Field(ge=1)
    enabled: bool = True
    # Whether it may be @mentioned in a conversation and join it as a guest does
    # (harness.haskap_agents.groupchat); on by default. Saved with the agent by set_mention,
    # which does not raise its version; not in a run's snapshot or an export.
    mention: bool = True
    name: str
    description: str = ""
    purpose: str = ""
    template: str = ""
    instructions: str = ""
    capabilities: tuple[str, ...] = ()
    inputs: tuple[ArtifactRef, ...] = ()
    inputs_note: str = ""
    outputs: tuple[ArtifactRef, ...] = ()
    outputs_note: str = ""
    work_kind: str
    limits: AgentLimits = Field(default_factory=AgentLimits)
    # Empty inherits the template/home profile's declared default. Web search stays in the
    # separate per-profile settings store; built-in JSON may declare its home defaults.
    web_search: str = Field(default="", exclude=True)
    downloads: str = ""
    communication: str = ""
    interrupts: str = ""
    skills: tuple[SkillRef, ...] = ()
    created: float = 0.0
    saved_at: float = 0.0
    history: tuple[HistoryEntry, ...] = ()

    # Errors: ValueError unless the id is "ca-" and ten lowercase hex digits, or one of
    #   Haskap's own (BUILTIN_IDS).
    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v) and v not in BUILTIN_IDS:
            raise ValueError("must be ca- and ten hex digits")
        return v

    # Returns: The model capabilities its capabilities need (harness.catalog.enforcement
    #   CAPABILITIES): tool_calls, and vision with See images.
    @property
    def needs(self) -> tuple[str, ...]:
        extra = [n for c in self.capabilities if c in CAPABILITIES_SELECTABLE
                 for n in CAPABILITIES_SELECTABLE[c].needs_model]
        return tuple(dict.fromkeys(["tool_calls", *extra]))

    # Returns: Whether it may be given the task's project context (its project_context
    #   capability).
    @property
    def project_context(self) -> bool:
        return "project_context" in self.capabilities

    # Returns: The built-in profile its tables are read by (home_of).
    @property
    def home(self) -> str:
        return home_of(self.template, self.capabilities)

    # Returns: The side of the work the agent is on (harness.runtime.recommend.side_of of
    #   its home): "writer", "reviewer", "reader" or "other".
    @property
    def side(self) -> str:
        from harness.runtime import recommend

        return recommend.side_of(self.home)

    # Returns: The record as JSON data, "schema" first-class.
    def record(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)

    # Returns: What a run's snapshot holds: the record without history, times and the
    #   enabled state.
    def engine(self) -> dict:
        return {k: v for k, v in self.record().items() if k not in _NOT_SNAPSHOT}

    # Returns: The tool ids (enforcement.TOOLS) of base its capabilities name, finish kept.
    def tool_ids(self, base) -> tuple[str, ...]:
        mine = tools_of_capabilities(self.capabilities)
        return tuple(t for t in base.tools if t in mine)

    # Returns: The Profile this agent runs as in the slot of base (harness.catalog.Profile,
    #   the slot's built-in profile or lead variant's base): the slot's executor,
    #   permissions, authority, output and model slots, under this agent's id, version,
    #   name and purpose, with its instructions (added after the role's by the caller),
    #   the slot's tools its capabilities name (tool_ids), the slot's model needs and its
    #   own, and the slot's limits lowered by its own.
    def as_base(self, base):
        lim = base.limits
        upd: dict[str, Any] = {}
        if self.limits.timeout_minutes:
            mine = self.limits.timeout_minutes * 60
            upd["timeout_seconds"] = min(mine, lim.timeout_seconds or mine)
        if self.limits.requests_per_call:
            mine = self.limits.requests_per_call
            upd["requests_per_call"] = min(mine, lim.requests_per_call or mine)
        needs = tuple(dict.fromkeys([*base.model.needs, *self.needs]))
        return base.model_copy(update={
            "id": self.id, "version": self.version, "name": self.name,
            "purpose": self.purpose or self.description or base.purpose,
            "useful_when": self.description or base.useful_when,
            "instructions": self.instructions, "tools": self.tool_ids(base),
            "model": base.model.model_copy(update={"needs": needs}),
            "limits": lim.model_copy(update=upd), "group": GROUP,
            "web_search": self.web_search or base.web_search,
            "downloads": self.downloads or base.downloads,
            "communication": self.communication or base.communication,
            "interrupts": self.interrupts or base.interrupts})


# Returns: The built-in profile a custom agent's tables (model order, demand, Web search
#   default, side) are read by: its template when it has one, else from its capabilities:
#   browser-acceptance with the browser, builder with Edit files, visual-inspector with See
#   images only, reviewer-architecture with Run commands, research with Read files,
#   coordinator otherwise. Grants nothing.
def home_of(template: str, capabilities) -> str:
    if template in TEMPLATES:
        return template
    if template in BUILTIN_IDS and builtin_agent(template) is not None:
        # Copied from one of Haskap's own capability agents: ranked as that agent is.
        return builtin_agent(template).home
    caps = set(capabilities or ())
    if "browser" in caps:
        return "browser-acceptance"
    if "edit_files" in caps:
        return "builder"
    if "run_commands" in caps:
        return "reviewer-architecture"
    if "read_files" in caps:
        return "research"
    if "see_images" in caps:
        return "visual-inspector"
    return "coordinator"


# ------------------------------------------------------------------ checks


# Returns: The most each limit may be for a base profile: {"requests_per_call",
#   "timeout_minutes"}; the base's own bound, else the run's default.
def limits_max(base) -> dict[str, int]:
    from harness.config import PipelineConfig
    from harness.subscription import request_bounds as rb

    fields = PipelineConfig.model_fields
    if base.role in rb.BROWSER_ROLES:
        req = min(int(base.limits.requests_per_call or rb.BROWSER_REQUESTS_DEFAULT),
                  rb.BROWSER_REQUESTS_CAP)
    else:
        req = int(fields["max_iterations_per_agent"].default)
    secs = int(base.limits.timeout_seconds or fields["role_timeout_seconds"].default)
    return {"requests_per_call": req, "timeout_minutes": max(1, secs // 60)}


# Returns: The default model order for a base (profile_defaults.ROLE_ORDER), "code" when it
#   is not one of WORK_KINDS.
def default_work_kind(base_id: str) -> str:
    from harness.runtime import profile_defaults

    k = profile_defaults.ROLE_ORDER.get(base_id, "code")
    return k if k in WORK_KINDS else "code"


# Returns: The artifact kinds an agent may name as inputs and outputs
#   (harness.workflow.artifacts.KINDS).
def _kinds() -> dict:
    from harness.workflow import artifacts

    return artifacts.KINDS


# Returns: A problem sentence for a list of expected inputs or outputs (ArtifactRef
#   fields), "" when they are sound: known kinds, each kind once, text fields of at most 60
#   characters, and for outputs no kind only Haskap makes (artifacts.agent_output_problem).
def _refs_problem(v, *, outputs: bool) -> str:
    from harness.workflow import artifacts

    if not isinstance(v, list | tuple):
        return "Must be a list."
    kinds = _kinds()
    seen = set()
    for ref in v:
        if not isinstance(ref, dict) or set(ref) - set(REF_KEYS) or "kind" not in ref:
            return f"Each one is {{{', '.join(REF_KEYS)}}} with a kind."
        k = ref.get("kind")
        if not isinstance(k, str) or k not in kinds:
            return f"Haskap does not know the kind {k!r}. Choose from the list."
        if k in seen:
            return f"{artifacts.words(k)} is listed twice."
        seen.add(k)
        for f in ("name", "format"):
            x = ref.get(f, "")
            if not isinstance(x, str) or len(x) > 60 or not _TEXT_OK.match(x):
                return f"A {f} is plain text of at most 60 characters."
        if not isinstance(ref.get("required", True), bool):
            return "Required is on or off."
        if outputs:
            why = artifacts.agent_output_problem(k)
            if why:
                return why
    return ""


# Returns: A problem sentence for the skills an agent carries, "" when they are sound: a list of
#   at most MAX_SKILLS {entry, skill}, each once, each a skill its skill pack's manifest offers
#   from a pack this catalog lists and this computer has installed
#   (harness.haskap_agents.catalog_view.skill_problem).
def _skills_problem(v) -> str:
    from harness.haskap_agents import catalog_view

    if not isinstance(v, list | tuple):
        return "Must be a list of skills."
    if len(v) > MAX_SKILLS:
        return f"An agent carries at most {MAX_SKILLS} skills."
    seen = set()
    for ref in v:
        if isinstance(ref, SkillRef):
            ref = ref.model_dump()
        if not isinstance(ref, dict) or set(ref) != set(SKILL_KEYS) \
                or not all(isinstance(ref[k], str) for k in SKILL_KEYS):
            return "Each skill is {entry, skill}: a skill pack and one of its skills."
        key = (ref["entry"], ref["skill"])
        if key in seen:
            return f"The skill {ref['skill']} is listed twice."
        seen.add(key)
        why = catalog_view.skill_problem(ref["entry"], ref["skill"])
        if why:
            return f"{ref['skill']}: {why}"
    return ""


# Checks the fields of a custom agent against the library cat (a harness.catalog.Catalog).
# Inputs: data holds the EDITABLE fields (missing ones read as empty); names are the other
#   custom agents' names, lower case (the agent being saved left out); check_names False
#   skips the name clash check (a stored record).
# Returns: [{"field", "message"}], one actionable sentence per field at most; [] when it may
#   be saved. A capability whose host program is missing (Chrome for the browser) is not a
#   problem here: it is said as missing (missing()) and Start refuses it.
def problems(data: dict, cat, *, names: frozenset[str] = frozenset(),
             check_names: bool = True) -> list[dict]:
    from harness.catalog import protocols

    out: list[dict] = []

    def bad(f: str, m: str) -> None:
        if not any(p["field"] == f for p in out):
            out.append({"field": f, "message": m})

    for f in data:
        if f not in EDITABLE:
            bad(f, f"Haskap does not know the field {f!r}.")
    for f, (lo, hi) in LENGTHS.items():
        v = data.get(f, "")
        if not isinstance(v, str):
            bad(f, "Must be text.")
            continue
        n = len(v.strip())
        if n < lo or n > hi:
            bad(f, f"Use {lo} to {hi} characters." if lo else f"Use at most {hi} characters.")
        elif not _TEXT_OK.match(v):
            bad(f, "Use plain text only.")
    name = str(data.get("name") or "").strip().lower()
    builtin = {p.name.lower() for p in cat.profiles.values()}
    if check_names and name and (name in names or name in builtin):
        bad("name", "An agent with this name exists. Choose another name.")
    tpl = data.get("template", "")
    # A current built-in is checked before the removed list, so an id in both is still usable.
    if isinstance(tpl, str) and tpl in BUILTIN_IDS:
        pass
    elif isinstance(tpl, str) and tpl in REMOVED:
        bad("template", f"Haskap no longer has {REMOVED[tpl]}. Start from a built-in agent in "
                        "the list, or from blank.")
    elif not isinstance(tpl, str) or (tpl and (tpl not in TEMPLATES or tpl not in cat.profiles)):
        bad("template", "Start from a built-in agent in the list, or from blank.")
    caps = data.get("capabilities", ())
    if not isinstance(caps, list | tuple) or not all(isinstance(c, str) for c in caps):
        bad("capabilities", "Must be a list of tools.")
    else:
        unknown = [c for c in caps if c not in CAPABILITIES_SELECTABLE or c == "network_commands"]
        if unknown:
            bad("capabilities", f"Haskap does not know {', '.join(map(repr, unknown))}. "
                                "Choose its tools from the list again.")
        elif len(set(caps)) != len(caps):
            bad("capabilities", "A tool is listed twice.")
        else:
            for c in caps:
                lacking = [r for r in CAPABILITIES_SELECTABLE[c].requires if r not in caps]
                if lacking:
                    bad("capabilities", f"{CAPABILITIES_SELECTABLE[c].label} needs "
                                        f"{protocols.labels(lacking)}. Turn "
                                        f"{'it' if len(lacking) == 1 else 'them'} on too.")
                    break
    for f in ("inputs", "outputs"):
        why = _refs_problem(data.get(f, ()), outputs=f == "outputs")
        if why:
            bad(f, why)
    why = _skills_problem(data.get("skills", ()))
    if why:
        bad("skills", why)
    if not isinstance(data.get("work_kind"), str) or data["work_kind"] not in WORK_KINDS:
        bad("work_kind", f"Choose one of: {', '.join(WORK_KINDS)}.")
    from harness.catalog.agent_settings import TRAITS

    for key in ("downloads", "communication", "interrupts"):
        value = data.get(key, "")
        if not isinstance(value, str) or value and value not in TRAITS[key].values:
            bad(key, f"Choose {TRAITS[key].label}, or inherit the agent profile default.")
    lim = data.get("limits", {})
    home = cat.profiles.get(home_of(tpl if isinstance(tpl, str) else "",
                                    caps if isinstance(caps, list | tuple) else ()))
    if not isinstance(lim, dict):
        bad("limits", "Must be requests per call and minutes per call.")
    else:
        top = limits_max(home) if home is not None else {}
        for k, words in (("requests_per_call", "Requests per call"),
                         ("timeout_minutes", "Minutes per call")):
            v = lim.get(k)
            if v is None:
                continue
            hi = top.get(k, 0)
            if not (isinstance(v, int) and not isinstance(v, bool) and v >= 1) or v > hi:
                bad("limits", f"{words} can be from 1 to {hi}.")
        if set(lim) - {"requests_per_call", "timeout_minutes"}:
            bad("limits", "Only requests per call and minutes per call can be set.")
    return out


# Returns: What makes a loaded record unusable in cat (a capability or kind this build does
#   not know, a template it no longer has, and the like), as sentences; [] when usable.
def unusable(agent: CustomAgent, cat) -> list[str]:
    data = {k: v for k, v in agent.record().items() if k in EDITABLE}
    return [p["message"] for p in problems(data, cat, check_names=False)]


# Returns: The host programs the agent's capabilities need that host (the names this
#   computer has, as the hosts check reports them) lacks: [{"capability", "message"}], one
#   per capability; [] when host is None (not judged).
def missing(agent: CustomAgent, host: set[str] | None) -> list[dict]:
    if host is None:
        return []
    words = {"chrome": "Chrome", "playwright": "Playwright", "bubblewrap": "bubblewrap",
             "cad": "the CAD tools", "documents": "the document readers"}
    out = []
    for c in agent.capabilities:
        cap = CAPABILITIES_SELECTABLE.get(c)
        need = [n for n in (cap.host_needs if cap is not None else ()) if n not in host]
        lacking = [words.get(n, n) for n in need]
        if lacking:
            # Each is part of the installation (the CAD tools too, harness.cad.runtime):
            # ./setup.sh installs or repairs it.
            out.append({"capability": c, "message": f"{cap.label} needs "
                        f"{' and '.join(lacking)} on this computer. Run ./setup.sh."})
    return out


# ------------------------------------------------------------------ store


# Returns: The store directory: <config dir>/custom-agents (not created).
def store_dir() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / DIR


# Returns: A new id, "ca-" and ten hex digits, not used in the store.
def new_id() -> str:
    while True:
        cid = "ca-" + secrets.token_hex(5)
        if not (store_dir() / f"{cid}.json").exists():
            return cid


# Returns: (file name, mtime_ns, size) of every file in the store: the overlay's cache key.
def stamp() -> tuple:
    try:
        entries = sorted(os.scandir(store_dir()), key=lambda e: e.name)
    except OSError:
        return ()
    out = []
    for e in entries:
        try:
            st = e.stat()
        except OSError:
            continue
        out.append((e.name, st.st_mtime_ns, st.st_size))
    return tuple(out)


# Converts a pre-Downloads record without consulting the old capability's narrowed runtime view.
# A present Downloads value wins; otherwise Network in commands On becomes Open and everything
# else becomes Registries only. New records always carry Downloads, possibly empty for inheritance.
def _migrate_doc(doc: dict) -> tuple[dict, bool]:
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return doc, False
    caps = doc.get("capabilities")
    if not isinstance(caps, list):
        return doc, False
    out = dict(doc)
    changed = False
    if "downloads" not in out:
        from harness.catalog.agent_settings import OPEN, REGISTRIES

        out["downloads"] = OPEN if "network_commands" in caps else REGISTRIES
        changed = True
    kept = [c for c in caps if c != "network_commands"]
    if kept != caps:
        out["capabilities"] = kept
        changed = True
    return out, changed


# Persists a legacy store record's conversion. The caller holds LOCK; write_json is atomic.
def _migrate_store_file(path: Path) -> None:
    from harness.runtime import private_json

    try:
        doc = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return
    if not isinstance(doc, dict):
        return
    out, changed = _migrate_doc(doc)
    if changed:
        private_json.write_json(path, out)


# Reads one store file, applying the legacy conversion in memory even before listing persists it.
# Returns: ("ok", CustomAgent), ("unsupported", raw dict) for another schema, or
#   ("damaged", message) for a file that is not a readable record of this schema with an id
#   matching its file name.
def _read_file(path: Path) -> tuple[str, Any]:
    try:
        doc = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        return "damaged", f"cannot be read ({type(exc).__name__})"
    if not isinstance(doc, dict):
        return "damaged", "is not a record"
    if doc.get("schema") != SCHEMA:
        if isinstance(doc.get("schema"), int) and not isinstance(doc.get("schema"), bool):
            return "unsupported", doc
        return "damaged", "has no schema"
    doc, _ = _migrate_doc(doc)
    try:
        agent = CustomAgent.model_validate(doc)
    except ValidationError as exc:
        return "damaged", "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}"
                                    for e in exc.errors()[:3])
    if agent.id != path.stem:
        return "damaged", "its id does not match its file name"
    return "ok", agent


# Returns: Every readable record of this schema in the store, by id, in creation order.
#   Damaged, unsupported and unreadable files are left out. Changes nothing.
def _records() -> dict[str, CustomAgent]:
    d = store_dir()
    try:
        files = sorted(d.glob("ca-*.json"))
    except OSError:
        return {}
    got = [a for kind, a in (_read_file(f) for f in files) if kind == "ok"]
    return {a.id: a for a in sorted(got, key=lambda a: (a.created, a.id))}


# Lists the store for the Agents page.
# Returns: {"agents": {id: CustomAgent} (every readable record of this schema, usable or
#   not), "unusable": [{"id", "file", "kind", "name", "message"}]} where kind is "damaged"
#   (kept aside, never read again), "unsupported" (another schema: Delete only) or
#   "unusable" (this build no longer knows a capability, kind or template it names; the
#   reason is in message).
# Side effects: Atomically converts legacy Downloads fields and moves each damaged file to
#   <file>.damaged-<local time>, under the store lock.
def listing() -> dict:
    from harness.runtime import private_json

    d = store_dir()
    out: dict = {"agents": {}, "unusable": []}
    if not d.is_dir():
        return out
    with private_json.locked(LOCK):
        for f in sorted(d.glob("ca-*.json")):
            _migrate_store_file(f)
            kind, got = _read_file(f)
            if kind == "damaged":
                kept = f.with_name(f"{f.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
                with contextlib.suppress(OSError):
                    os.replace(f, kept)
            elif kind == "unsupported":
                out["unusable"].append({
                    "id": f.stem, "file": f.name, "kind": "unsupported",
                    "name": str(got.get("name") or f.stem)[:60],
                    "message": "Made by an unsupported version of Haskap. It is not used."})
    for f in sorted(d.glob("*.damaged-*")):
        out["unusable"].append({"id": f.name, "file": f.name, "kind": "damaged", "name": "",
                                "message": "A saved agent could not be read and was kept aside."})
    base = _library()
    for cid, a in _records().items():
        out["agents"][cid] = a
        why = unusable(a, base)
        if why:
            out["unusable"].append({"id": cid, "file": f"{cid}.json", "kind": "unusable",
                                    "name": a.name, "message": why[0]})
    return out


# Returns: The YAML library without custom agents (harness.catalog's cached load).
def _library():
    from harness import catalog as cat_mod

    return cat_mod.library()


# Returns: The stored record cid (usable or not), or None.
def get(cid: str) -> CustomAgent | None:
    if not isinstance(cid, str) or not ID_RE.match(cid):
        return None
    kind, got = _read_file(store_dir() / f"{cid}.json")
    return got if kind == "ok" else None


# Writes a record to the store. Errors: OSError, RealDataRefused through write_json.
def _write(agent: CustomAgent) -> None:
    from harness.runtime import private_json

    private_json.write_json(store_dir() / f"{agent.id}.json", agent.record())


# Returns: The sha256 of a record dict, as canonical JSON.
def _sha(rec: dict) -> str:
    return hashlib.sha256(json.dumps(rec, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


# Returns: fields with text stripped and lists as lists, for checking and saving; keys are
#   kept as given (unknown ones are refused by problems()).
def _clean(fields: dict) -> dict:
    out = dict(fields)
    for f in LENGTHS:
        if isinstance(out.get(f), str):
            out[f] = out[f].strip()
    for f in ("inputs", "outputs", "capabilities", "skills"):
        if isinstance(out.get(f), tuple):
            out[f] = list(out[f])
    for f in ("inputs", "outputs", "skills"):
        if isinstance(out.get(f), list):
            out[f] = [dict(r) if isinstance(r, dict) else r for r in out[f]]
    if isinstance(out.get("limits"), dict):
        out["limits"] = {k: v for k, v in out["limits"].items() if v is not None}
    return out


# Returns: What a copy of a built-in team profile starts with, in catalogue order: the
#   capabilities it has (protocols.capabilities_of: its tools, See images when it needs
#   vision, project context when its role is given it), without Web access, which every
#   agent starts without, and without the retired Network capability.
def template_capabilities(p) -> list[str]:
    from harness.catalog import protocols

    got = (protocols.capabilities_of(p.id) or frozenset()) - protocols.WEB - {"network_commands"}
    return [c for c in CAPABILITIES_SELECTABLE if c in got]


# Returns: The other stored agents' names, lower case (a record's own excluded).
def _names(own: str = "") -> frozenset[str]:
    return frozenset(a.name.lower() for a in _records().values() if a.id != own)


# Creates a custom agent.
# Inputs: fields holds EDITABLE fields; name is required. Missing fields read as: template
#   "" (blank); capabilities the template's (template_capabilities), else
#   DEFAULT_CAPABILITIES (Read files, Project context); work_kind its home profile's order
#   (default_work_kind of home_of); no limits.
# Returns: The saved CustomAgent (new id, version 1, enabled).
# Errors: AgentRefused with problems() (nothing written); OSError from the store.
# Side effects: Writes <id>.json under the store lock.
def create(fields: dict) -> CustomAgent:
    from harness.runtime import private_json

    lib = _library()
    data = _new_data(fields, lib)
    with private_json.locked(LOCK):
        bad = problems(data, lib, names=_names())
        if bad:
            raise AgentRefused(bad)
        now = time.time()
        agent = CustomAgent.model_validate({**data, "schema": SCHEMA, "id": new_id(),
                                            "version": 1, "enabled": True,
                                            "created": now, "saved_at": now})
        _write(agent)
    return agent


# Returns: The data a new agent is made from (create's): fields cleaned, the template's or the
#   default capabilities when none are given, and its home profile's work kind.
# Errors: AgentRefused when fields is not an object.
def _new_data(fields, lib) -> dict:
    if not isinstance(fields, dict):
        raise AgentRefused([{"field": "agent", "message": "Send the agent as an object."}])
    data = _clean(fields)
    tpl = data.get("template") if isinstance(data.get("template"), str) else ""
    p = lib.profiles.get(tpl) if tpl in TEMPLATES else None
    if "capabilities" not in data:
        data["capabilities"] = (template_capabilities(p) if p is not None
                                else list(DEFAULT_CAPABILITIES))
    if isinstance(data.get("capabilities"), list):
        data.setdefault("work_kind", default_work_kind(home_of(tpl, data["capabilities"])))
    return data


# Returns: What would stop a new agent made from ``fields`` (create's checks: problems()),
#   [] when create would make it. Nothing is written (Haskap's propose_agent checks a
#   proposal with it before the person sees it).
def check_new(fields) -> list[dict]:
    lib = _library()
    try:
        data = _new_data(fields, lib)
    except AgentRefused as exc:
        return list(exc.problems)
    return problems(data, lib, names=_names())


# Returns: What would stop agent ``cid`` saved with ``fields`` changed (update's checks:
#   problems(), its own name allowed), [] when update would save it; a refusal when there is no
#   such agent. Nothing is written (Haskap's propose_agent checks an edit with it).
def check_edit(cid: str, fields) -> list[dict]:
    if not isinstance(fields, dict):
        return [{"field": "agent", "message": "Send the changes as an object."}]
    prev = get(cid)
    if prev is None:
        return [{"field": "agent", "message": "There is no such agent of yours."}]
    data = {k: v for k, v in prev.record().items() if k in EDITABLE}
    data.update(_clean(fields))
    return problems(data, _library(), names=_names(cid))


# Saves changes to a custom agent.
# Inputs: fields holds the EDITABLE fields to change; the others keep their saved value.
#   template cannot change (where it was copied from).
# Returns: The saved CustomAgent; the same record when nothing changed. A change raises the
#   version by one, sets saved_at and keeps the previous record (without its history) as
#   the newest history entry; history keeps the last HISTORY_KEEP.
# Errors: KeyError for an unknown or unreadable id; AgentRefused with problems() (nothing
#   written); OSError from the store.
def update(cid: str, fields: dict) -> CustomAgent:
    from harness.runtime import private_json

    if not isinstance(fields, dict):
        raise AgentRefused([{"field": "agent", "message": "Send the changes as an object."}])
    lib = _library()
    with private_json.locked(LOCK):
        prev = get(cid)
        if prev is None:
            raise KeyError(cid)
        data = {k: v for k, v in prev.record().items() if k in EDITABLE}
        changes = _clean(fields)
        if "template" in changes and changes["template"] != prev.template:
            raise AgentRefused([{"field": "template", "message": (
                "Where an agent was copied from cannot change. Create a new agent.")}])
        data.update(changes)
        bad = problems(data, lib, names=_names(cid))
        if bad:
            raise AgentRefused(bad)
        before = {k: v for k, v in prev.record().items() if k != "history"}
        merged = CustomAgent.model_validate({**before, **data})
        if {k: v for k, v in merged.record().items() if k != "history"} == before:
            return prev
        entry = HistoryEntry(version=prev.version, saved_at=prev.saved_at, sha256=_sha(before),
                             record=before)
        agent = merged.model_copy(update={
            "version": prev.version + 1, "saved_at": time.time(),
            "history": (entry, *prev.history)[:HISTORY_KEEP]})
        _write(agent)
    return agent


# Renames a custom agent; its id stays. Returns and errors as update().
def rename_agent(cid: str, name: str) -> CustomAgent:
    return update(cid, {"name": name})


# Turns a custom agent on or off. A disabled agent is not offered for new workflows or
# runs; runs already started keep their snapshot. The version does not change (a run's
# snapshot leaves the enabled state out).
# Returns: The saved CustomAgent. Errors: KeyError for an unknown id; OSError.
def set_enabled(cid: str, enabled: bool) -> CustomAgent:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        prev = get(cid)
        if prev is None:
            raise KeyError(cid)
        if prev.enabled is bool(enabled):
            return prev
        agent = prev.model_copy(update={"enabled": bool(enabled), "saved_at": time.time()})
        _write(agent)
    return agent


# Turns "Available to @mention in chats" on or off for a custom agent (its View agent on Agents
# and workflows). Off, it cannot be @mentioned in a conversation; a workflow still uses it. The
# version does not change (a run's snapshot leaves it out).
# Returns: The saved CustomAgent. Errors: KeyError for an unknown id; OSError.
def set_mention(cid: str, on: bool) -> CustomAgent:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        prev = get(cid)
        if prev is None:
            raise KeyError(cid)
        if prev.mention is bool(on):
            return prev
        agent = prev.model_copy(update={"mention": bool(on), "saved_at": time.time()})
        _write(agent)
    return agent


# Returns: The person's agents that can be @mentioned in a conversation now: stored, turned on,
#   usable in this build and with "Available to @mention in chats" on, in creation order.
def mentionable() -> list[CustomAgent]:
    lib = _library()
    return [a for a in _records().values() if a.enabled and a.mention and not unusable(a, lib)]


# Returns: A name not used by another agent: name, else "name 2", "name 3" and so on,
#   cut to fit LENGTHS["name"].
def _free_name(name: str, lib) -> str:
    taken = _names() | {p.name.lower() for p in lib.profiles.values()}
    hi = LENGTHS["name"][1]
    if name.lower() not in taken:
        return name[:hi]
    for n in range(2, 1000):
        cand = f"{name[:hi - len(str(n)) - 1]} {n}"
        if cand.lower() not in taken:
            return cand
    raise AgentRefused([{"field": "name", "message": "Choose another name."}])


# Duplicates a custom agent or one of Haskap's own agents (builtin_agents), or copies a
# built-in team profile (TEMPLATES) as a new custom agent. The source is never changed: a built-in profile, its catalogue definition and its
# saved chain stay as they are.
# Inputs: source is a custom id or a TEMPLATES id; rts is the connection routes map
#   agent_profiles.save judges the chain with (None: read now).
# Returns: The new CustomAgent (named "<name> copy", enabled): a custom source's fields; a
#   built-in's name, purpose and capabilities (template_capabilities) with template set to
#   it. Its model chain is a copy of the source's saved chain when that chain may be saved
#   for it (agent_profiles.save); otherwise it has none.
# Errors: KeyError for an unknown source; AgentRefused; OSError.
def duplicate(source: str, rts=None) -> CustomAgent:
    from harness.runtime import agent_profiles as ap

    lib = _library()
    mine = get(source) or builtin_agent(source)
    if mine is not None:
        fields = {k: v for k, v in mine.record().items() if k in EDITABLE}
        fields["name"] = _free_name(f"{mine.name} copy", lib)
        if mine.id in BUILTIN_IDS:
            # Its copy names the built-in agent it was copied from (a template grants nothing).
            fields["template"] = mine.id
    elif source in TEMPLATES and source in lib.profiles:
        p = lib.profiles[source]
        fields = {"template": p.id, "name": _free_name(f"{p.name} copy", lib),
                  "description": p.purpose[:LENGTHS["description"][1]],
                  "purpose": p.purpose[:LENGTHS["purpose"][1]],
                  "capabilities": template_capabilities(p)}
    else:
        raise KeyError(source)
    agent = create(fields)
    cfg = ap.get(source)
    if cfg is not None:
        with contextlib.suppress(ap.SelectionRefused, OSError):
            ap.save(agent.id, cfg.primary, cfg.backups, rts=rts)
    return agent


# Returns: The names of the saved custom workflows that use agent cid
#   (harness.workflow.custom_workflows.users_of).
def _workflow_users(cid: str) -> list[str]:
    from harness.workflow import custom_workflows

    return list(custom_workflows.users_of(cid))


# Deletes a custom agent (usable, unusable or of an unsupported schema) and its saved model
# chain.
# Errors: KeyError when there is no <cid>.json; AgentInUse when a saved workflow uses it
#   (nothing deleted); OSError.
# Side effects: Removes the file under the store lock; clears its agent_profiles chain.
def delete(cid: str) -> None:
    from harness.runtime import agent_profiles as ap
    from harness.runtime import private_json

    if not isinstance(cid, str) or not ID_RE.match(cid):
        raise KeyError(cid)
    path = store_dir() / f"{cid}.json"
    if not path.exists():
        raise KeyError(cid)
    users = _workflow_users(cid)
    if users:
        raise AgentInUse(users)
    with private_json.locked(LOCK):
        path.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        ap.clear(cid)


# Removes a kept-aside damaged file (its listing() id, the file name).
# Errors: KeyError when it is not a damaged file of the store.
def remove_damaged(name: str) -> None:
    from harness.runtime import private_json

    if not isinstance(name, str) or "/" in name or ".damaged-" not in name \
            or not name.startswith("ca-"):
        raise KeyError(name)
    path = store_dir() / name
    if not path.is_file():
        raise KeyError(name)
    with private_json.locked(LOCK):
        path.unlink(missing_ok=True)


# ------------------------------------------------------------------ catalogue overlay


# The run's snapshot in this context (using()); None outside one.
_SNAPSHOT: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "haskap_custom_agents_snapshot", default=None)
# The snapshot installed for this whole process (install()); None when none is.
_INSTALLED: dict | None = None
_OVERLAYS: dict[tuple, Any] = {}


# Returns: params["custom_agents"] as a dict ({} when absent or not an object).
def _snapshot_of(params: dict | None) -> dict:
    snap = (params or {}).get("custom_agents") if isinstance(params, dict) else None
    return dict(snap) if isinstance(snap, dict) else {}


# Within the block, catalog() holds the custom agents of params' snapshot
# (parameters.custom_agents) and none from the store.
@contextlib.contextmanager
def using(params: dict | None):
    token = _SNAPSHOT.set(_snapshot_of(params))
    try:
        yield
    finally:
        _SNAPSHOT.reset(token)


# Makes catalog() hold the custom agents of the definition's snapshot, and none from the
# store, for the rest of this process (a run's process; the store is hidden from it).
# Side effects: Sets the module global _INSTALLED.
def install(definition: dict | None) -> None:
    global _INSTALLED
    _INSTALLED = _snapshot_of((definition or {}).get("parameters"))


# Returns: {id: CustomAgent} for the records of a snapshot that parse and are usable in lib;
#   the others are left out (check_snapshot names them).
def _from_snapshot(snap: dict, lib) -> dict[str, CustomAgent]:
    out = {}
    for cid, rec in snap.items():
        if cid in BUILTIN_IDS:
            # Haskap's own agents come from this build, never from a snapshot.
            continue
        try:
            migrated, _ = _migrate_doc(rec) if isinstance(rec, dict) else (rec, False)
            a = CustomAgent.model_validate(migrated)
        except (ValidationError, TypeError, ValueError):
            continue
        if a.id == cid and not unusable(a, lib):
            out[cid] = a
    return out


# Returns: lib (the YAML library) with its custom agents: the snapshot in force (using(),
#   install()) when there is one, else the usable records in the store. The result is
#   cached (a snapshot by its object, the store by its files' stamp), so the same inputs
#   give the same object.
def overlay(lib):
    snap = _SNAPSHOT.get()
    if snap is None:
        snap = _INSTALLED
    if snap is not None:
        key = (id(lib), "snapshot", id(snap))
    else:
        key = (id(lib), "store", str(store_dir()), stamp())
    hit = _OVERLAYS.get(key)
    if hit is not None and hit[0] is lib and hit[2] is snap:
        return hit[1]
    if snap is not None:
        custom = _from_snapshot(snap, lib)
    else:
        custom = {cid: a for cid, a in _records().items() if not unusable(a, lib)}
    cat = dataclasses.replace(lib, custom=custom)
    if len(_OVERLAYS) > 16:
        _OVERLAYS.clear()
    _OVERLAYS[key] = (lib, cat, snap)
    return cat


# Returns: What a catalogue digest (harness.catalog.Catalog.digest) holds for an agent: its
#   snapshot record without the wording a person reads (_DISPLAY).
def digest_record(agent: CustomAgent) -> dict:
    return {k: v for k, v in agent.engine().items() if k not in _DISPLAY}


# Returns: The snapshot for a run's parameters.custom_agents: {id: engine record} for each
#   id, from the store.
# Errors: KeyError for an id that is not a usable stored agent.
def snapshot(ids) -> dict[str, dict]:
    lib = _library()
    out = {}
    for cid in ids:
        a = get(cid)
        if a is None or unusable(a, lib):
            raise KeyError(cid)
        out[cid] = a.engine()
    return out


# Returns: What is wrong with params' snapshot (parameters.custom_agents), as sentences;
#   [] when there is none or it is sound: each record parses as this schema with its own
#   id, is usable in the library, every custom id params' agents use is in it, and each
#   custom agent a slot runs as (parameters.variants) may fill that slot's protocol
#   (harness.catalog.protocols.eligible).
def check_snapshot(params: dict) -> list[str]:
    from harness.catalog import protocols

    raw = params.get("custom_agents") if isinstance(params, dict) else None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return ["custom_agents must be an object"]
    lib = _library()
    out: list[str] = []
    good: dict[str, CustomAgent] = {}
    for cid, rec in raw.items():
        if not isinstance(rec, dict) or rec.get("schema") != SCHEMA:
            out.append(f"custom agent {cid!r} is not of schema {SCHEMA}")
            continue
        if set(rec) & _NOT_SNAPSHOT:
            out.append(f"custom agent {cid!r} holds {', '.join(sorted(set(rec) & _NOT_SNAPSHOT))}")
            continue
        try:
            migrated, _ = _migrate_doc(rec)
            a = CustomAgent.model_validate(migrated)
        except ValidationError as exc:
            out.append(f"custom agent {cid!r} cannot be read: {exc.errors()[0]['msg']}")
            continue
        if a.id != cid:
            out.append(f"custom agent {cid!r} holds the id {a.id!r}")
            continue
        out += [f"custom agent {cid!r}: {m}" for m in unusable(a, lib)]
        good[cid] = a
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    used = {str(v.get("profile")) for v in agents.values() if isinstance(v, dict)}
    for cid in sorted(u for u in used if ID_RE.match(u)):
        if cid not in raw:
            out.append(f"custom agent {cid!r} is used but not in custom_agents")
    variants = params.get("variants") if isinstance(params.get("variants"), dict) else {}
    for base, vid in variants.items():
        if isinstance(vid, str) and vid in good:
            bad = [x["message"] for x in protocols.eligible(
                good[vid], protocols.for_slot(base)) if x["blocks"] == "save"]
            out += [f"custom agent {vid!r}: {m}" for m in bad]
    return out


# Returns: The ids of the enabled, usable custom agents (in the catalogue now) that may fill
#   a team slot of slot_profile (harness.catalog.protocols.options of its protocol; its lead
#   protocol when lead).
def custom_options(slot_profile: str, lead: bool = False) -> list[str]:
    from harness.catalog import protocols

    pid = protocols.for_slot(slot_profile, lead)
    return protocols.options(pid) if pid else []


# Returns: The custom agent profile_id in the catalogue now, or Haskap's own agent of that id
#   (builtin_agent); None for any other id.
def _agent(profile_id: str) -> CustomAgent | None:
    from harness import catalog as cat_mod

    if not isinstance(profile_id, str):
        return None
    if profile_id in BUILTIN_IDS:
        return builtin_agent(profile_id)
    return cat_mod.catalog().custom.get(profile_id)


_BUILTIN: dict[str, CustomAgent] | None = None


# Returns: Haskap's own agents in this record format ({id: CustomAgent}, BUILTIN_IDS order),
#   read once from BUILTIN_DIR; a file that cannot be read or does not hold its own id is left
#   out (tests/planning/test_cad_agents.py reads every one).
def builtin_agents() -> dict[str, CustomAgent]:
    global _BUILTIN
    if _BUILTIN is None:
        got: dict[str, CustomAgent] = {}
        for bid in BUILTIN_IDS:
            try:
                a = CustomAgent.model_validate(json.loads((BUILTIN_DIR / f"{bid}.json").read_text()))
            except (OSError, ValueError):
                continue
            if a.id == bid:
                got[bid] = a
        _BUILTIN = got
    return _BUILTIN


# Returns: Haskap's own agent bid (builtin_agents), or None.
def builtin_agent(bid: str) -> CustomAgent | None:
    return builtin_agents().get(bid) if isinstance(bid, str) else None


# Returns: The sentence a workflow or setup that uses a removed built-in agent (REMOVED) is
#   refused with; "" for any other value.
def removed_sentence(agent_id) -> str:
    name = REMOVED.get(agent_id) if isinstance(agent_id, str) else None
    return (f"This workflow uses an agent Haskap no longer has: {name}. Recreate it with "
            "Designer.") if name else ""


# Returns: The record of custom agent profile_id in the catalogue now (a run's snapshot first,
#   else the store's usable records) as JSON data, or None for any other id.
def record_of(profile_id: str) -> dict | None:
    a = _agent(profile_id)
    return a.record() if a is not None else None


# Returns: The version of custom agent cid in the store now; None when it is deleted,
#   unreadable or unusable. Never reads a run's snapshot.
def current_version(cid: str) -> int | None:
    a = get(cid)
    return a.version if a is not None and not unusable(a, _library()) else None


# Returns: The capabilities of custom agent profile_id in the catalogue now (a run's
#   snapshot first); None for any other id (no narrowing).
def capabilities_of(profile_id: str) -> frozenset[str] | None:
    a = _agent(profile_id)
    return frozenset(a.capabilities) if a is not None else None


# Returns: The tools a custom agent may be given, as catalogue tool ids (enforcement.TOOLS:
#   those its capabilities name, finish included), for the enforcers to intersect with
#   what a role builds; None for any other id (no narrowing).
def tool_mask(profile_id: str) -> frozenset[str] | None:
    caps = capabilities_of(profile_id)
    return tools_of_capabilities(caps) if caps is not None else None


# Returns: A custom agent's own lower limits {"requests_per_call": int|None,
#   "timeout_seconds": int|None}; {} for any other id.
def limits_of(profile_id: str) -> dict:
    a = _agent(profile_id)
    if a is None:
        return {}
    t = a.limits.timeout_minutes
    return {"requests_per_call": a.limits.requests_per_call,
            "timeout_seconds": t * 60 if t else None}


# Returns: Whether the agent may be given the task's project context: its project_context
#   capability for a custom agent, True for any other id (the role rules decide).
def project_context_allowed(profile_id: str) -> bool:
    a = _agent(profile_id)
    return True if a is None else a.project_context


# Returns: The name a run's definition (or parameters) gives custom agent cid: its snapshot
#   name, else the store's, else cid.
def name_of(definition_or_params: dict | None, cid: str) -> str:
    d = definition_or_params or {}
    params = d.get("parameters") if isinstance(d.get("parameters"), dict) else d
    rec = _snapshot_of(params).get(cid)
    if isinstance(rec, dict) and isinstance(rec.get("name"), str):
        return rec["name"]
    a = get(cid)
    return a.name if a is not None else cid


# Computes what an agent can do: its capabilities intersected with the slot it fills, the
# workflow, the run, the project and the sandbox. Display and enforcement read the same
# answer; nothing here is read from text.
# Inputs: profile_id is a custom id or a catalogue profile id; protocol a protocol id
#   (harness.catalog.protocols) whose executor it runs on ("": its home profile's);
#   workflow a custom workflow record ({"settings": {"web_research", "project_context"}});
#   params a run's parameters ("search_mode", "project_context"); project
#   {"share_context": bool}.
# Returns: {"tools": [{"id", "label", "group", "on", "why": [str]}] (one per capability),
#   "web": str, "context": str, "limits": {"requests_per_call", "timeout_minutes", "max"},
#   "restrictions": [restriction records for the tools it has there]}.
# Errors: KeyError for an unknown id.
def effective(profile_id: str, *, protocol: str = "", workflow: dict | None = None,
              params: dict | None = None, project: dict | None = None) -> dict:
    from harness import catalog as cat_mod
    from harness.catalog import protocols as proto
    from harness.runtime import search_settings

    cat = cat_mod.catalog()
    a = builtin_agent(profile_id) or cat.custom.get(profile_id)
    p = cat.profiles.get(a.home if a is not None else profile_id)
    if p is None:
        raise KeyError(profile_id)
    pr = proto.PROTOCOLS.get(protocol)
    if pr is not None and pr.profile in cat.profiles:
        p = cat.profiles[pr.profile]
    caps = frozenset(a.capabilities) if a is not None else proto.capabilities_of(profile_id) \
        or frozenset()
    ex = p.exec
    offers = pr.offers | proto.WEB if pr is not None else None
    have = frozenset(t for t in tools_of_capabilities(caps) if t in p.tools)
    web_now = search_settings.current()
    network = (web_now.trait_of(profile_id, "downloads") == search_settings.OPEN
               and "terminal" in have and ex.environment != "docs_copy")
    tools = []
    for cid, c in CAPABILITIES_SELECTABLE.items():
        if cid == "network_commands":
            continue
        on = cid in caps
        why = []
        if not on:
            why.append("Off for this agent.")
        elif offers is not None and cid not in offers:
            on = False
            why.append(f"Not given in this step ({pr.label}).")
        elif cid in proto.WEB:
            why.append("Only when Settings and the run let it search.")
        tools.append({"id": cid, "label": c.label, "group": c.group, "on": on, "why": why})
    web_caps = caps & proto.WEB
    wf = (workflow or {}).get("settings") if isinstance(workflow, dict) else None
    wf = wf if isinstance(wf, dict) else {}
    run = params if isinstance(params, dict) else {}
    mode = web_now.mode_of(profile_id)
    if not web_caps or not (ex.web_when_allowed or have & WEB_WHEN_ALLOWED):
        web = "None."
    elif wf.get("web_research") == "off":
        web = "Off in this workflow."
    elif run.get("search_mode") in ("off", "disable"):
        web = "Off for this run."
    elif mode == search_settings.OFF:
        web = "Off in its Web search setting."
    else:
        web = web_access(ex, have | {t for c in web_caps
                                     for t in CAPABILITIES_SELECTABLE[c].tools})
    if "project_context" not in caps:
        context = "Off for this agent."
    elif wf.get("project_context") == "off":
        context = "Off in this workflow."
    elif run.get("project_context") is False:
        context = "Off for this run."
    elif isinstance(project, dict) and not project.get("share_context"):
        context = "Off: the project does not share context."
    else:
        context = ("Items the task gives it from the project's other conversations, when the "
                   "project shares context.")
    lim = a.limits if a is not None else AgentLimits()
    return {"tools": tools, "web": web, "context": context,
            "limits": {"requests_per_call": lim.requests_per_call,
                       "timeout_minutes": lim.timeout_minutes, "max": limits_max(p)},
            "restrictions": [r.record() for r in restrictions(ex, have, network=network)]}


# ------------------------------------------------------------------ page data


# Returns: The built-in agents Create and Duplicate may start from: [{"id", "name",
#   "purpose", "capabilities", "work_kind"}], in TEMPLATES order, then Haskap's own capability
#   agents (builtin_agents) with their own capabilities.
def templates() -> list[dict]:
    lib = _library()
    return [{"id": t, "name": lib.profiles[t].name, "purpose": lib.profiles[t].purpose,
             "capabilities": template_capabilities(lib.profiles[t]),
             "work_kind": default_work_kind(t), "downloads": lib.profiles[t].downloads,
             "communication": lib.profiles[t].communication,
             "interrupts": lib.profiles[t].interrupts}
            for t in TEMPLATES if t in lib.profiles and lib.profiles[t].availability == "team"] \
        + [{"id": a.id, "name": a.name, "purpose": a.purpose, "capabilities": list(a.capabilities),
            "work_kind": a.work_kind, "downloads": a.downloads, "communication": a.communication,
            "interrupts": a.interrupts} for a in builtin_agents().values()]


# Returns: The artifact kinds an agent may name as inputs and outputs
#   (harness.workflow.artifacts.view()).
def artifacts() -> list[dict]:
    from harness.workflow import artifacts as arts

    return arts.view()


# Returns: What the agent's saved model chain cannot do for it, one sentence each: every model
#   that lacks a model capability its capabilities need (it is skipped when the agent runs),
#   then, when none has them, that it cannot run (harness.workflow.agents.no_model_sentence).
#   [] without a saved chain.
def chain_notes(agent: CustomAgent) -> list[str]:
    from harness.catalog.enforcement import model_info
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents as wf_agents

    cfg = ap.get(agent.id)
    if cfg is None:
        return []
    out, any_ok, missed = [], False, set()
    for e in cfg.chain():
        caps = set(model_info(e.get("model", "")).get("caps") or ())
        lacking = [n for n in agent.needs if n not in caps]
        if not lacking:
            any_ok = True
            continue
        missed |= set(lacking)
        what = "read images" if "vision" in lacking else "call tools"
        name = wf_agents.model_name(e.get("model", ""))
        out.append(f"{name} cannot {what}; it is skipped when {agent.name} runs.")
    if out and not any_ok:
        out.append(wf_agents.no_model_sentence(agent.name, missed))
    return out


# Returns: One stored agent for the page: its EDITABLE fields, "id", "needs" (derived),
#   "side", "enabled", "version", "created", "saved_at", "history" [{"version",
#   "saved_at"}], "usable", "problems", "reason" (the first problem, "" when usable),
#   "effective" (None when not usable), "eligible_for" (protocols.eligible_for),
#   "missing" (missing() for host, the host programs this computer has; None: not judged)
#   and "chain_notes" (chain_notes()).
#   Which workflows use it is the routes' to add.
# Errors: KeyError for an unknown id.
def view(cid: str, host: set[str] | None = None) -> dict:
    a = get(cid)
    if a is None:
        raise KeyError(cid)
    return _view(a, _library(), host)


# Returns: view() for an agent a, with lib the YAML library.
def _view(a: CustomAgent, lib, host: set[str] | None = None) -> dict:
    from harness.catalog import agent_settings, protocols

    why = unusable(a, lib)
    rec = a.record()
    out = {k: rec[k] for k in EDITABLE}
    out.update({"id": a.id, "needs": list(a.needs), "side": a.side, "enabled": a.enabled,
                "version": a.version, "created": a.created, "saved_at": a.saved_at,
                "history": [{"version": h.version, "saved_at": h.saved_at} for h in a.history],
                "usable": not why, "problems": why, "reason": why[0] if why else "",
                "effective": None, "eligible_for": [], "missing": missing(a, host),
                "chain_notes": chain_notes(a),
                "agent_settings": agent_settings.profile_view(a.id)})
    if not why:
        with contextlib.suppress(KeyError):
            out["effective"] = effective(a.id)
        out["eligible_for"] = protocols.eligible_for(a)
    return out


# Returns: {"agents": [view of every stored agent], "unusable": listing()'s unusable,
#   "capabilities": the capability catalogue, "templates": templates(), "protocols": the
#   fillable protocols}.
# Side effects: listing() keeps damaged files aside.
def views(host: set[str] | None = None) -> dict:
    from harness.catalog import agent_settings, protocols
    from harness.catalog.enforcement import capability_catalogue

    got = listing()
    lib = _library()
    capabilities = [c for c in capability_catalogue() if c["id"] != "network_commands"]
    return {"agents": [_view(a, lib, host) for a in got["agents"].values()],
            "unusable": got["unusable"], "capabilities": capabilities,
            "templates": templates(), "protocols": protocols.fillable(),
            "setting_choices": agent_settings.declarations()}


# ------------------------------------------------------------------ export and import


# Returns: The fields of an agent an export carries (EXPORTED), as JSON data.
def export_fields(agent: CustomAgent) -> dict:
    rec = agent.record()
    return {k: rec[k] for k in EXPORTED}


# Returns: The export file of a stored agent: {"format": "haskap-agent", "version": 2,
#   "agent": export_fields}. No id, version, history, times, enabled state, model chain,
#   Web search, Context management or authorization.
# Errors: KeyError for an unknown id.
def export_agent(cid: str) -> dict:
    a = get(cid)
    if a is None:
        raise KeyError(cid)
    return {"format": EXPORT_FORMAT, "version": EXPORT_VERSION, "agent": export_fields(a)}


# Checks the agent part of an import and returns the fields to create it with, with what
# an import never gains: no project context or Web access (IMPORT_NEVER, the capabilities
# removed; legacy Network in commands is filtered too). Other things it never gains have no
# field: no chain, no Web search setting, no authorization. Missing Downloads stays Registries only.
# Returns: (fields, problems); problems as problems() plus unknown or missing fields.
def agent_from_export(fields: Any, *, names: frozenset[str] = frozenset(),
                      left_out: list | None = None) -> tuple[dict, list]:
    if not isinstance(fields, dict):
        return {}, [{"field": "agent", "message": "The agent must be an object."}]
    unknown = [k for k in fields if k not in EXPORTED]
    if unknown:
        return {}, [{"field": k, "message": f"An agent file cannot hold {k!r}."} for k in unknown]
    missing_ = [k for k in ("name", "capabilities", "work_kind") if k not in fields]
    if missing_:
        return {}, [{"field": k, "message": f"The file has no {k}."} for k in missing_]
    data = _clean(fields)
    if "downloads" not in data:
        from harness.catalog.agent_settings import REGISTRIES

        data["downloads"] = REGISTRIES
    if isinstance(data.get("capabilities"), list):
        data["capabilities"] = [c for c in data["capabilities"] if c not in IMPORT_NEVER]
    if isinstance(data.get("skills"), list):
        data["skills"], gone = importable_skills(data["skills"])
        if left_out is not None:
            left_out.extend(gone)
    return data, problems(data, _library(), names=names)


# Returns: (the skills of an imported agent it keeps, a sentence for each it leaves out): an
#   import never gains a skill from a skill pack this catalog does not list or this computer has
#   not installed, nor one its pack does not offer (catalog_view.skill_problem). A skill that is
#   not {entry, skill} is kept for problems() to refuse the file.
def importable_skills(skills: list) -> tuple[list, list[str]]:
    from harness.haskap_agents import catalog_view

    kept, gone = [], []
    for ref in skills:
        if not (isinstance(ref, dict) and set(ref) == set(SKILL_KEYS)
                and all(isinstance(ref[k], str) for k in SKILL_KEYS)):
            kept.append(ref)
            continue
        why = catalog_view.skill_problem(ref["entry"], ref["skill"])
        if why:
            gone.append(f"Left out the skill {ref['skill']} from {ref['entry']}: {why}")
        else:
            kept.append(ref)
    return kept, gone


# Checks an agent export file without writing anything.
# Returns: {"ok": bool, "problems": [{"field", "message"}] (each message names its field),
#   "agent": fields to create it with ({} when refused), "left_out": a sentence for each skill
#   it does not keep (importable_skills)}. Refused: another format or version, a key the format does not
#   have, a field over its limit, an unknown capability, template or artifact kind. A file
#   over 256 KB is the caller's to refuse before parsing.
def parse_import(doc: Any) -> dict:
    if not isinstance(doc, dict) or doc.get("format") != EXPORT_FORMAT:
        return {"ok": False, "agent": {}, "problems": [
            {"field": "format", "message": "This is not a Haskap agent file."}]}
    if doc.get("version") != EXPORT_VERSION:
        return {"ok": False, "agent": {}, "problems": [
            {"field": "version", "message": "Made by an unsupported version of Haskap."}]}
    extra = sorted(set(doc) - {"format", "version", "agent"})
    if extra:
        return {"ok": False, "agent": {}, "problems": [
            {"field": k, "message": f"An agent file cannot hold {k!r}."} for k in extra]}
    gone: list[str] = []
    data, bad = agent_from_export(doc.get("agent"), names=_names(), left_out=gone)
    if bad:
        return {"ok": False, "agent": {}, "problems": [_field_named(b) for b in bad],
                "left_out": gone}
    return {"ok": True, "agent": data, "problems": [], "left_out": gone}


# The fields of an agent as the agent editor names them (page/myagents.js), for import refusals.
FIELD_WORDS = {"name": "Name", "description": "Short description", "purpose": "Purpose",
               "template": "Start from", "instructions": "Instructions", "capabilities": "Tools",
               "inputs": "Expected inputs", "inputs_note": "About its inputs",
               "outputs": "Expected outputs", "outputs_note": "About its outputs",
               "work_kind": "Kind of work", "limits": "Limits", "downloads": "Downloads",
               "communication": "Communication", "interrupts": "Interrupts", "skills": "Skills"}


# Returns: Import problem p ({"field", "message"}) with a message that names its field: an import
#   file's refusal is read without the editor beside it. A message that names it already is kept.
def _field_named(p: dict) -> dict:
    field, msg = str(p.get("field") or ""), str(p.get("message") or "")
    word = FIELD_WORDS.get(field, "")
    if not word or field in msg or word.lower() in msg.lower():
        return p
    return {**p, "message": f"{word}: {msg[:1].lower()}{msg[1:]}"}


# Imports an agent export file as a new custom agent: new id, version 1, enabled, no project
# context or Web access (IMPORT_NEVER), no model chain, Web search saved Off. A legacy file's
# Network capability is filtered and missing Downloads stays Registries only. Its capabilities
# are what the file lists less those,
# shown before the import, and each run still gives it only what the step it fills offers
# and the run allows.
# Returns: The new CustomAgent.
# Errors: AgentRefused with parse_import()'s problems (nothing written); OSError.
# Side effects: Writes the record. It searches only once given Web access (its tools).
def import_agent(doc: Any) -> CustomAgent:
    got = parse_import(doc)
    if not got["ok"]:
        raise AgentRefused(got["problems"])
    return create(got["agent"])
