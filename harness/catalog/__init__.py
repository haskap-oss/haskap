# harness/catalog/__init__.py
# Purpose: The agent library: versioned agent profiles and variants, loaded from YAML.
# Used by: harness.catalog.agent_settings, harness.catalog.capabilities, harness.catalog.custom,
#   harness.catalog.protocols, harness.local_llm.catalogue, and 6 other modules; tests.
#
# One registry, read by the Agent profiles page (harness.runtime.agent_profiles derives its
# profiles from it), the person's own agents (harness.catalog.custom) and what checks and runs
# an agent's capabilities (harness.catalog.protocols, enforcement), so what the page offers and
# what runs come from the same files.
#   * A profile (profiles/<id>.yaml) says what an agent is for: its class,
#     inputs and outputs, tools, model capabilities, environment, requested
#     permissions, budget stage, retry and stop behaviour, and authority. It
#     names an executor (harness.catalog.enforcement.EXECUTORS) and may ask for
#     no more than that executor provides (Profile.problems()).
#   * A variant (profiles/<id>.yaml with variant_of) runs as one of its base
#     profiles. It takes everything from the base and may set only
#     VARIANT_FIELDS (its name and descriptions, instructions added after the
#     base role's, and that it needs delegation); load() refuses a variant file
#     that sets anything else, so a variant cannot widen what its base may do.
#   * A custom agent (harness.catalog.custom) is a person's own agent saved
#     from the Agent profiles page. Like a variant it runs as one base profile
#     and may only narrow it; catalog() adds the usable ones (Catalog.custom)
#     to the YAML library that load() reads.
# A profile names no model (each agent's model chain is the person's saved
# agent profile), and nothing in a profile can grant a permission, change an
# executor's restrictions or change the decision policy, which live in code.
#
# More profiles can be added without code in a directory listed in HASKAP_CATALOG_PATH
# (profiles/ beneath it).
# No model, network or SDK imports.

from __future__ import annotations

import contextlib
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
                from harness.catalog.enforcement import HELPER_PERMISSIONS

                if not HELPER_PERMISSIONS.get(base.role):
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


# Returns: The library (library()) with the usable custom agents saved now
#   (harness.catalog.custom.overlay). The same inputs give the same object.
# Errors: CatalogError through load().
def catalog() -> Catalog:
    from harness.catalog import custom

    memo = getattr(_PINNED, "memo", None)
    if memo is None:
        return custom.overlay(library())
    # Inside pinned(): the catalogue read first in this block.
    if "hit" not in memo:
        memo["hit"] = custom.overlay(library())
    return memo["hit"]


# Returns: This thread's pinned() memo (a dict a computation inside the block may keep
#   its own answers in, gone with the block), or None outside one.
def pin_memo() -> dict | None:
    return getattr(_PINNED, "memo", None)


# This thread's pinned() block: {"hit": Catalog} or {} once
# entered; no attribute outside one.
_PINNED = threading.local()


# Within the block, catalog() on this thread reads the profile files and the
# custom-agent store once and returns that same catalogue for the rest of the block
# (one consistent view for a computation that asks for it many times, such as every
# model on every connection for the pickers), instead of statting them on each call.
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
