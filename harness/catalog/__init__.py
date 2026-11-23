# harness/catalog/__init__.py
# Purpose: The agent library: versioned agent profiles and variants, loaded from YAML.
# Used by: harness.agents.prompts, harness.agents.roles, harness.agents.spec, harness.config,
#   harness.context.observe, and 32 other modules.
#
# One registry, read by the workflow validator (harness.workflow.definition),
# the engine (through the definition it validates), the Agent profiles page
# (harness.runtime.agent_profiles derives its profiles from it) and the setup
# page, so what the page offers, what validation accepts and what a run
# executes come from the same files.
#   * A profile (profiles/<id>.yaml) says what an agent is for: its class,
#     inputs and outputs, tools, model capabilities, environment, requested
#     permissions, budget stage, retry and stop behaviour, and authority. It
#     names an executor (harness.catalog.enforcement.EXECUTORS), the engine
#     path that runs it, and may ask for no more than that path provides
#     (Profile.problems()).
#   * A variant (profiles/<id>.yaml with variant_of) runs as one of its base
#     profiles, chosen per run in the team's variants parameter
#     (harness.workflow.v4). It takes everything from the base and may set only
#     VARIANT_FIELDS (its name and descriptions, instructions added after the
#     base role's, and that it needs delegation); load() refuses a variant file
#     that sets anything else, so a variant cannot widen what its base may do.
#   * A team is a stack of workflow blueprints (blueprints/<id>.yaml,
#     harness.workflow.blueprints), compiled into a WorkflowTeam.
#   * A custom agent (harness.catalog.custom) is a person's own agent saved
#     from the Agent profiles page. Like a variant it runs as one base profile
#     and may only narrow it; catalog() adds the usable ones (Catalog.custom),
#     or a run's snapshot of them, to the YAML library that load() reads.
# A profile names no model (each agent's model chain is the person's saved
# agent profile), and nothing in a profile can grant a permission, change an
# executor's restrictions or change the decision policy, which live in code.
#
# More profiles and blueprints can be added without code in a directory listed
# in HASKAP_CATALOG_PATH (profiles/ and blueprints/ beneath it).
# No model, network or SDK imports.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from harness.catalog.enforcement import (
    AUTHORITY,
    CAPABILITIES,
    EXECUTORS,
    PERMISSIONS,
    TOOLS,
    Executor,
    restrictions,
    web_access,
)
from harness.paths import env

BUILTIN = Path(__file__).resolve().parent
PATH_ENV = "HASKAP_CATALOG_PATH"
CLASSES = ("Plan", "Build", "Inspect", "Test", "Decide")
_ID = re.compile(r"^[a-z][a-z0-9-]{1,40}$")


# A profile or workflow team that cannot be used; the message names the file.
class CatalogError(ValueError):
    pass


# What an agent's answer is worth: a kind from enforcement.AUTHORITY and a
# sentence.
class Authority(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: str
    detail: str


# What a profile produces: its output schema name (YAML key "schema"), a
# description, and artifact names.
class Outputs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    schema_name: str = Field(alias="schema")
    produces: str
    artifacts: tuple[str, ...] = ()


# The model capabilities a profile needs and the slots its model is chosen in.
class ModelNeeds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    # Where the model is chosen. Absent: the spending plan sets it, or (for
    # reviewers) it is routed per candidate.
    slots: tuple[str, ...] = ()
    needs: tuple[str, ...] = ("tool_calls",)
    routed: bool = False


# A profile's budget stage and bounds (timeout, iterations, a specialist's
# share of the run threshold, a browser role's requests per call).
class Limits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    # The budget stage this profile spends from.
    stage: str
    # How agents running at the same time share it.
    shared: str = ""
    # A specialist's stage threshold, as a share of the run threshold. Unused
    # for stages the spending plan sets.
    share_of_run: float | None = Field(default=None, gt=0, le=0.5)
    timeout_seconds: int | None = Field(default=None, ge=30)
    iterations: int | None = Field(default=None, ge=1)
    # A browser role's model requests per call (each page action is one):
    # unset, the run's ``browser_requests_per_call`` applies; never above
    # harness.subscription.request_bounds.BROWSER_REQUESTS_CAP.
    requests_per_call: int | None = Field(default=None, ge=1, le=400)


# One agent profile as loaded from YAML (frozen, unknown keys refused). Its
# executor, tools, permissions, authority and limits are checked against
# enforcement.EXECUTORS by problems().
class Profile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    id: str
    version: int = Field(ge=1)
    name: str
    agent_class: Literal["Plan", "Build", "Inspect", "Test", "Decide"] = Field(alias="class")
    executor: str
    purpose: str
    useful_when: str
    runs: str
    reads: tuple[str, ...]
    changes: str
    outputs: Outputs
    tools: tuple[str, ...]
    model: ModelNeeds
    permissions: tuple[str, ...]
    limits: Limits
    retry: str
    stops: tuple[str, ...]
    authority: Authority
    instances: dict[str, int] = Field(default_factory=lambda: {"min": 1, "max": 1})
    # Inputs this profile can be given from another role when a team shares
    # them explicitly. Anything else reaches it only through the coordinator.
    accepts: tuple[str, ...] = ()
    instructions: str = ""
    # Where the Agent profiles page lists it (harness.runtime.agent_profiles).
    group: str = "Agents"
    # The agent's own defaults; a workflow may override each for one step.
    web_search: str = "auto"
    downloads: str = "open"
    communication: str = "handoffs"
    interrupts: str = "silent"

    # Errors: Raises ValueError unless the id is lowercase letters, digits and
    #   hyphens (2 to 41 characters, starting with a letter).
    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("must be lowercase letters, digits and hyphens")
        return v

    # Returns: "<id>@<version>".
    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    # Returns: The profile's Executor (KeyError for an unknown executor).
    @property
    def exec(self) -> Executor:
        return EXECUTORS[self.executor]

    # Returns: The executor's engine role.
    @property
    def role(self) -> str:
        return self.exec.role

    # Returns: The executor's availability ("team" for roles that take part in
    #   runs).
    @property
    def availability(self) -> str:
        return self.exec.availability

    # Returns: The executor's restrictions for this profile's tools, as records.
    def restrictions(self) -> list[dict]:
        return [r.record() for r in restrictions(self.exec, frozenset(self.tools))]

    # Returns: What this profile asks for that its executor does not provide
    #   (unknown or unprovided tools and permissions, an authority the executor
    #   does not allow, unknown model capabilities, the wrong budget stage,
    #   share_of_run missing for a specialist or set for a non-specialist,
    #   instances outside 1..4, no finish tool, a specialist without
    #   instructions); [] when none.
    def problems(self) -> list[str]:
        out: list[str] = []
        ex = EXECUTORS.get(self.executor)
        if ex is None:
            return [(f"executor {self.executor!r} does not exist "
                     f"(one of: {', '.join(sorted(EXECUTORS))})")]
        for t in self.tools:
            if t not in TOOLS:
                out.append(f"tool {t!r} is not a known tool")
            elif t not in ex.tools:
                out.append(f"tool {t!r} is not provided by the {self.executor} executor")
        if "finish" not in self.tools:
            out.append("tools must include 'finish': every agent returns a structured answer")
        for p in self.permissions:
            if p not in PERMISSIONS:
                out.append(f"permission {p!r} is not a known permission")
            elif p not in ex.permissions:
                out.append(f"permission {p!r} is not implemented by the {self.executor} executor")
        if self.authority.kind not in AUTHORITY:
            out.append(f"authority {self.authority.kind!r} is not a known kind")
        elif self.authority.kind not in ex.authority:
            out.append(f"authority {self.authority.kind!r} is not available on the "
                       f"{self.executor} executor (it allows {', '.join(sorted(ex.authority))})")
        for c in self.model.needs:
            if c not in CAPABILITIES:
                out.append(f"model capability {c!r} is not a known capability")
        if self.limits.stage != ex.stage:
            out.append(f"limits.stage must be {ex.stage!r}, the stage the {self.executor} "
                       "executor spends from")
        if ex.specialist and self.limits.share_of_run is None:
            out.append("limits.share_of_run is required: a specialist's threshold is a share of "
                       "the run threshold, which adding it does not raise")
        if not ex.specialist and self.limits.share_of_run is not None:
            out.append("limits.share_of_run is only for specialists; the spending plan sets "
                       "this stage's threshold")
        lo, hi = self.instances.get("min", 1), self.instances.get("max", 1)
        if not (1 <= lo <= hi <= 4):
            out.append("instances must satisfy 1 <= min <= max <= 4")
        if ex.specialist and not self.instructions.strip():
            out.append("instructions are required for a specialist")
        from harness.catalog.agent_settings import TRAITS

        for key in ("web_search", "downloads", "communication", "interrupts"):
            value = getattr(self, key)
            if value not in TRAITS[key].values:
                out.append(f"{key} {value!r} is not a known value "
                           f"(one of: {', '.join(TRAITS[key].values)})")
        return out

    # Returns: Everything the library page shows about the profile; the
    #   restrictions and web access are computed in code from the executor.
    def describe(self) -> dict[str, Any]:
        ex = self.exec
        return {
            "id": self.id, "version": self.version, "ref": self.ref, "name": self.name,
            "class": self.agent_class, "role": ex.role, "executor": self.executor,
            "purpose": self.purpose, "useful_when": self.useful_when, "when": self.runs,
            "reads": list(self.reads), "changes": self.changes,
            "output": self.outputs.produces, "schema": self.outputs.schema_name,
            "artifacts": list(self.outputs.artifacts),
            "tools": [TOOLS[t] for t in self.tools], "tool_ids": list(self.tools),
            "web": web_access(ex, frozenset(self.tools)),
            "environment": {"kind": ex.environment, "text": _env_text(ex.environment)},
            "host_needs": sorted(ex.host_needs),
            "permissions": [{"id": p, "text": PERMISSIONS[p]} for p in self.permissions],
            "restrictions": self.restrictions(),
            "model_needs": list(self.model.needs),
            "stage": self.limits.stage, "shared": self.limits.shared,
            "share_of_run": self.limits.share_of_run,
            "timeout_seconds": self.limits.timeout_seconds,
            "iterations": self.limits.iterations,
            "retry": self.retry, "stops": list(self.stops),
            "authority": self.authority.detail, "authority_kind": self.authority.kind,
            "authority_text": AUTHORITY[self.authority.kind],
            "instances": dict(self.instances), "accepts": list(self.accepts),
            "specialist": ex.specialist, "availability": ex.availability,
            "downloads": self.downloads,
            "communication": self.communication, "interrupts": self.interrupts,
        }


# Returns: The sentence for an environment kind (enforcement.ENVIRONMENTS),
#   else the kind itself.
def _env_text(kind: str) -> str:
    from harness.catalog.enforcement import ENVIRONMENTS
    return ENVIRONMENTS.get(kind, kind)


# What a variant file may set. Everything else a profile has is its base's.
VARIANT_FIELDS = frozenset({"id", "version", "name", "variant_of", "purpose", "useful_when",
                            "runs", "requires", "authority_note", "instructions"})


# A profile that runs as its base with instructions added. The docstring is
# the pydantic schema description and is kept as it is.
class Variant(BaseModel):
    """A profile that runs as its base with instructions added (see the
    module's header comment). One variant may serve several bases that share a
    class, an output and an authority, such as both reviewers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    version: int = Field(ge=1)
    name: str
    variant_of: tuple[str, ...] = Field(min_length=1)
    purpose: str
    useful_when: str
    runs: str
    # What the run it is chosen for must allow. "delegation": it works
    # through helpers, so the run's delegation must be on.
    requires: tuple[Literal["delegation"], ...] = ()
    # A sentence added to the base's authority, for a person reading it: what
    # the variant's way of working means for what its answer is worth.
    authority_note: str = ""
    # Added after the base role's instructions; the base's are unchanged.
    instructions: str

    # Errors: Raises ValueError unless the id is lowercase letters, digits and
    #   hyphens.
    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("must be lowercase letters, digits and hyphens")
        return v

    # Returns: "<id>@<version>".
    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    # Returns: What stops this variant from running as each of its bases: an id
    #   taken by a profile, a base listed twice, no instructions, a base that is
    #   not a team profile, a delegation requirement on a base that cannot ask for
    #   helpers, or bases that differ in class, output schema or authority.
    def problems(self, profiles: dict[str, Profile]) -> list[str]:
        out: list[str] = []
        if self.id in profiles:
            out.append(f"variant {self.id!r} has the id of a profile")
        if len(set(self.variant_of)) != len(self.variant_of):
            out.append("variant_of lists a profile twice")
        if not self.instructions.strip():
            out.append("instructions are required: a variant adds instructions to its base's")
        bases = []
        for pid in self.variant_of:
            base = profiles.get(pid)
            if base is None:
                out.append(f"variant_of names {pid!r}, which is not a profile")
                continue
            if base.availability != "team":
                out.append(f"variant_of names {pid!r}, which does not take part in runs")
                continue
            if "delegation" in self.requires:
                from harness.delegation import PERMISSIONS

                if not PERMISSIONS.get(base.role):
                    out.append(f"{pid!r} cannot ask for helpers, so a variant that requires "
                               "delegation cannot run as it")
            bases.append(base)
        if len({(b.agent_class, b.outputs.schema_name, b.authority.kind) for b in bases}) > 1:
            out.append("the profiles in variant_of must share a class, an output schema and an "
                       "authority, so the variant means one thing in place of each")
        return out

    # Returns: Its name in place of base; for a variant of several profiles, with
    #   the base's area ("Lead Reviewer (architecture)").
    def name_for(self, base: Profile) -> str:
        if len(self.variant_of) == 1:
            return self.name
        area = base.name
        if area.lower().endswith(" reviewer"):
            area = area[: -len(" reviewer")]
        return f"{self.name} ({area.lower()})"

    # Returns: The Profile this variant runs as in place of base: the base's
    #   executor, tools, permissions, model needs, limits and output, under the
    #   variant's id, name and descriptions, the authority detail with
    #   authority_note added, and the variant's instructions (added to the base
    #   role's by the caller).
    def as_base(self, base: Profile) -> Profile:
        detail = " ".join(x for x in (base.authority.detail, self.authority_note) if x)
        return base.model_copy(update={
            "id": self.id, "version": self.version, "name": self.name_for(base),
            "purpose": self.purpose, "useful_when": self.useful_when, "runs": self.runs,
            "authority": base.authority.model_copy(update={"detail": detail}),
            "instructions": self.instructions})


# A team member: a profile id, whether it is always present or joins only in
# the case its profile's runs names, and why.
class Member(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    profile: str
    # required: always in the team; conditional: joins only in the case the
    # profile's `runs` names (the dependency check, the escalation summary).
    part: Literal["required", "conditional"] = "required"
    why: str = ""
    # Agent-setting parameters this workflow sets for the member; absent keys inherit.
    parameters: dict[str, str] = Field(default_factory=dict)


# The team a stack of blueprints compiles to; the docstring is the pydantic
# schema description and is kept as it is.
class WorkflowTeam(BaseModel):
    """The team a stack of workflow blueprints compiles to
    (``harness.workflow.blueprints.compose``): what the engine's generation
    reads. Never a file: teams are stacks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    version: int = Field(ge=1)
    name: str
    summary: str
    useful_when: str
    workflow: Literal["build", "investigate", "loop"]
    members: tuple[Member, ...]
    builders: dict[str, int] = Field(default_factory=lambda: {"default": 1, "min": 1, "max": 1})
    # Explicit sharing this team allows: [from-profile, to-profile].
    sharing: tuple[tuple[str, str], ...] = ()
    meta: str = ""
    order: int = 100
    # The leads its blueprints name (base profile id -> variant id, as a
    # team's ``variants``).
    variants: dict[str, str] = Field(default_factory=dict)
    # What a loop stack produces (artifact names, harness.workflow.blueprints):
    # a candidate brings Haskap's final checks and your approval, anything
    # else a report.
    outputs: tuple[str, ...] = ()

    # Errors: Raises ValueError unless the id is lowercase letters, digits and
    #   hyphens.
    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("must be lowercase letters, digits and hyphens")
        return v

    # Returns: "<id>@<version>".
    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    # Returns: The member profile ids, in order.
    def member_ids(self) -> list[str]:
        return [m.profile for m in self.members]


# Wording a person reads and nothing executes: left out of a team's digest,
# so correcting a description does not stop a saved run from resuming. What
# an agent is told (its instructions) and everything the engine reads stay in.
_TEAM_DISPLAY = {"name", "summary", "useful_when", "meta", "order",
                     # A run records its own variants.
                     "variants"}
_PROFILE_DISPLAY = {"name", "purpose", "useful_when", "runs", "reads", "changes", "retry",
                    "stops", "group"}
_VARIANT_DISPLAY = {"name", "purpose", "useful_when", "runs"}


# The loaded library: profiles and variants by id, and the file each came from
# (sources, keyed "profile:<id>" and "variant:<id>"), and the usable custom agents
# (harness.catalog.custom.CustomAgent by id; catalog() adds them, load() never does).
@dataclass(frozen=True)
class Catalog:
    profiles: dict[str, Profile]
    sources: dict[str, str]
    variants: dict[str, Variant] = field(default_factory=dict)
    custom: dict[str, Any] = field(default_factory=dict)

    # Returns: The profile pid.
    # Errors: Raises CatalogError when there is none.
    def profile(self, pid: str) -> Profile:
        try:
            return self.profiles[pid]
        except KeyError:
            raise CatalogError(f"no profile {pid!r}") from None

    # Returns: The variant vid.
    # Errors: Raises CatalogError when there is none.
    def variant(self, vid: str) -> Variant:
        try:
            return self.variants[vid]
        except KeyError:
            raise CatalogError(f"no variant {vid!r}") from None

    # Returns: The custom agent cid.
    # Errors: Raises CatalogError when there is none.
    def custom_agent(self, cid: str):
        try:
            return self.custom[cid]
        except KeyError:
            raise CatalogError(f"no custom agent {cid!r}") from None

    # Returns: The sha256 of what a run's team is made from: the team, every
    #   profile in it and every variant or custom agent it uses, as loaded,
    #   without the display wording (_TEAM_DISPLAY and the like). A saved
    #   definition records it, so a profile edited after a run started is
    #   refused on resume.
    def digest(self, team: WorkflowTeam, profile_ids: list[str],
               variant_ids: list[str] = ()) -> str:
        from harness.catalog import custom as custom_mod

        body = {"workflow": team.model_dump(mode="json", exclude=_TEAM_DISPLAY),
                "profiles": {p: self.profiles[p].model_dump(mode="json", by_alias=True,
                                                             exclude=_PROFILE_DISPLAY)
                             for p in sorted(set(profile_ids))}}
        mine = sorted({v for v in variant_ids if v in self.custom and v not in self.variants})
        lead = sorted(set(variant_ids) - set(mine))
        if lead:
            body["variants"] = {v: self.variants[v].model_dump(mode="json",
                                                               exclude=_VARIANT_DISPLAY)
                                for v in lead}
        if mine:
            body["custom"] = {c: custom_mod.digest_record(self.custom[c]) for c in mine}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"))
                              .encode()).hexdigest()


# Returns: The directories profiles are loaded from: the built-in one, then
#   each in HASKAP_CATALOG_PATH.
def search_path() -> list[Path]:
    extra = [Path(p) for p in (env(PATH_ENV) or "").split(os.pathsep) if p]
    return [BUILTIN, *extra]


# Returns: A YAML file's mapping.
# Errors: Raises CatalogError when it cannot be read or parsed, or is not a
#   mapping.
def _read(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CatalogError(f"{path}: cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise CatalogError(f"{path}: must be a mapping")
    return data


# Returns: A pydantic ValidationError's errors as "loc: msg" joined by "; ".
def _errors(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors())


# Loads and validates every profile and variant on the search path together
# (the file id must match its name; ids must be unique; variant files may set
# only VARIANT_FIELDS).
# Returns: The Catalog.
# Errors: Raises CatalogError naming every file and problem, so a library never
#   loads partly.
def load(paths: list[Path] | None = None) -> Catalog:
    profiles: dict[str, Profile] = {}
    variants: dict[str, Variant] = {}
    sources: dict[str, str] = {}
    problems: list[str] = []
    for root in paths or search_path():
        for f in sorted((root / "profiles").glob("*.yaml")):
            try:
                data = _read(f)
                if "variant_of" in data:
                    taken = sorted(set(data) - VARIANT_FIELDS)
                    if taken:
                        problems.append(
                            f"{f}: a variant takes {', '.join(taken)} from its base profile and "
                            "may not set it; it may only add instructions and require delegation")
                        continue
                    v = Variant.model_validate(data)
                else:
                    p = Profile.model_validate(data)
            except ValidationError as exc:
                problems.append(f"{f}: {_errors(exc)}")
                continue
            except CatalogError as exc:
                problems.append(str(exc))
                continue
            if "variant_of" in data:
                if v.id != f.stem:
                    problems.append(f"{f}: id {v.id!r} must match the file name")
                if v.id in variants:
                    problems.append(f"{f}: variant {v.id!r} is already defined in "
                                    f"{sources['variant:' + v.id]}")
                    continue
                variants[v.id] = v
                sources["variant:" + v.id] = str(f)
                continue
            if p.id != f.stem:
                problems.append(f"{f}: id {p.id!r} must match the file name")
            if p.id in profiles:
                problems.append(f"{f}: profile {p.id!r} is already defined in "
                                f"{sources['profile:' + p.id]}")
                continue
            problems += [f"{f}: {x}" for x in p.problems()]
            if p.executor not in EXECUTORS:
                continue        # reported above; nothing can be said about its use
            profiles[p.id] = p
            sources["profile:" + p.id] = str(f)
    for v in variants.values():
        problems += [f"{sources['variant:' + v.id]}: {x}" for x in v.problems(profiles)]
    if problems:
        raise CatalogError("the agent library cannot be used:\n  " + "\n  ".join(problems))
    return Catalog(profiles=profiles, sources=sources, variants=variants)


# Returns: What makes a workflow team unusable, as messages ([] when usable):
#   members that are duplicates, variants, unknown or not team profiles;
#   variants that are not of a member; for build, a missing builder,
#   coordinator or either reviewer and builder counts outside 1..the builder's
#   instance cap; for loop, a candidate output without both reviewers; for an
#   investigation, a builder or coordinator, or no research or specialist; and
#   sharing pairs whose receiver does not accept what is shared.
def workflow_team_problems(t: WorkflowTeam, profiles: dict[str, Profile],
                      variants: dict[str, Variant] | None = None) -> list[str]:
    out: list[str] = []
    ids = t.member_ids()
    if len(set(ids)) != len(ids):
        out.append("a profile is listed twice in members")
    for pid in ids:
        if pid in (variants or {}):
            out.append(f"{pid!r} is a variant: a team uses it in place of its base profile, "
                       "through the run's variants, not as a member")
        elif pid not in profiles:
            out.append(f"profile {pid!r} does not exist")
        elif profiles[pid].availability != "team":
            out.append(f"profile {pid!r} does not take part in runs")
    for base, vid in t.variants.items():
        if base not in ids:
            out.append(f"variants names {base!r}, which is not a member of this workflow")
        elif vid not in (variants or {}) or base not in variants[vid].variant_of:
            out.append(f"variants: {vid!r} is not a variant of {base!r}")
    if out:
        return out
    roles = [profiles[p].role for p in ids]
    if t.workflow == "build":
        for need, why in (("builder", "a build workflow needs a builder"),
                          ("synthesizer", "a build workflow needs the coordinator"),
                          ("security_reviewer", "every candidate is reviewed for security"),
                          ("architecture_reviewer", "every candidate is reviewed for design")):
            if need not in roles:
                out.append(why)
        lo, dflt, hi = (t.builders.get(k, 1) for k in ("min", "default", "max"))
        cap = profiles[next(p for p in ids if profiles[p].role == "builder")].instances["max"]
        if not (1 <= lo <= dflt <= hi <= cap):
            out.append(f"builders must satisfy 1 <= min <= default <= max <= {cap}")
    elif t.workflow == "loop":
        # A loop stack (harness.workflow.blueprints): its roles are its
        # blueprints'; a candidate it offers is reviewed like any change's.
        if "candidate" in t.outputs and not {"security_reviewer", "architecture_reviewer"} \
                <= set(roles):
            out.append("a loop that offers a candidate needs both independent reviewers")
    else:
        if any(r in ("builder", "synthesizer") for r in roles):
            out.append("an investigation produces a report; it has no builder or coordinator")
        if not any(profiles[p].exec.specialist or profiles[p].role == "rnd_compare" for p in ids):
            out.append("an investigation needs research or at least one specialist")
    for a, b in t.sharing:
        if a not in ids or b not in ids:
            out.append(f"sharing {a!r} -> {b!r} names a profile not in this workflow")
        elif profiles[a].outputs.schema_name not in profiles[b].accepts:
            out.append(f"sharing {a!r} -> {b!r}: {b!r} does not accept "
                       f"{profiles[a].outputs.schema_name}")
    return out


_CACHE: dict[tuple[str, ...], tuple[tuple, Catalog]] = {}


# Returns: (path, mtime_ns, size) of every profile file on paths: the cache
#   key catalog() compares.
def _stamp(paths: list[Path]) -> tuple:
    out = []
    for root in paths:
        for sub in ("profiles",):
            for f in sorted((root / sub).glob("*.yaml")):
                try:
                    st = f.stat()
                except OSError:
                    continue
                out.append((str(f), st.st_mtime_ns, st.st_size))
    return tuple(out)


# Returns: The library on the current search path without custom agents,
#   loaded again when a profile file is added, removed or changed.
# Errors: CatalogError through load().
def library() -> Catalog:
    paths = search_path()
    key = tuple(str(p) for p in paths)
    stamp = _stamp(paths)
    hit = _CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    loaded = load(paths)
    _CACHE[key] = (stamp, loaded)
    return loaded


# Returns: The library (library()) with its custom agents: a run's snapshot
#   when one is in force, else the usable ones saved now
#   (harness.catalog.custom.overlay). The same inputs give the same object.
# Errors: CatalogError through load().
def catalog() -> Catalog:
    from harness.catalog import custom

    memo = getattr(_PINNED, "memo", None)
    if memo is None:
        return custom.overlay(library())
    # Inside pinned(): the catalogue read first in this block, while the custom-agent
    # snapshot in force (custom.using / custom.install) is still the same object.
    snap = (custom._SNAPSHOT.get(), custom._INSTALLED)
    hit = memo.get("hit")
    if hit is not None and hit[0][0] is snap[0] and hit[0][1] is snap[1]:
        return hit[1]
    cat = custom.overlay(library())
    memo["hit"] = (snap, cat)
    return cat


# Returns: This thread's pinned() memo (a dict a computation inside the block may keep
#   its own answers in, gone with the block), or None outside one.
def pin_memo() -> dict | None:
    return getattr(_PINNED, "memo", None)


# This thread's pinned() block: {"hit": ((snapshot, installed), Catalog)} or {} once
# entered; no attribute outside one.
_PINNED = threading.local()


# Within the block, catalog() on this thread reads the profile files and the
# custom-agent store once and returns that same catalogue for the rest of the block
# (one consistent view for a computation that asks for it many times, such as every
# model on every connection for the pickers), instead of statting them on each call.
# A change to the custom-agent snapshot in force inside the block is still followed.
# Blocks nest; the outermost one ends the pin.
@contextlib.contextmanager
def pinned():
    if getattr(_PINNED, "memo", None) is not None:
        yield
        return
    _PINNED.memo = {}
    try:
        yield
    finally:
        _PINNED.memo = None
