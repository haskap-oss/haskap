# harness/catalog/__init__.py
# Purpose: The agent library: the built-in agent profiles, loaded from YAML, and the person's own
#   agents laid over them.
# Used by: harness.catalog.agent_settings, harness.catalog.capabilities, harness.catalog.custom,
#   harness.catalog.protocols, harness.local_llm.catalogue, and 6 other modules; tests.
#
# One registry, read by the Agents page's model chains (harness.runtime.agent_profiles derives
# its profiles from it) and the person's own agents (harness.catalog.custom).
#   * A profile (profiles/<id>.yaml) is Haskap's own agent (spec), the Safety checker's model
#     chain (risk-checker), or a built-in profile a person's saved agent may start from and is
#     ranked by: its name, purpose, page section, tools, the model capabilities it needs, its
#     limits and its default settings. It names a base (harness.catalog.enforcement.BASES) and
#     may list no more tools than that base allows (Profile.problems()).
#   * A custom agent (harness.catalog.custom) is a person's own agent saved from the Agents
#     page; catalog() adds the usable ones (Catalog.custom) to the YAML library that load() reads.
# A profile names no model (each agent's model chain is the person's saved agent profile).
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
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from harness.catalog.enforcement import BASES, CAPABILITIES, TOOLS, Executor
from harness.paths import env

BUILTIN = Path(__file__).resolve().parent
PATH_ENV = "HASKAP_CATALOG_PATH"
_ID = re.compile(r"^[a-z][a-z0-9-]{1,40}$")


# A profile that cannot be used; the message names the file.
class CatalogError(ValueError):
    pass


# The model capabilities a profile needs.
class ModelNeeds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    needs: tuple[str, ...] = ("tool_calls",)


# A profile's bounds on one call: its timeout and, for a browser role, its model requests per
# call (each page action is one): unset, the run's defaults apply; never above
# harness.subscription.request_bounds.BROWSER_REQUESTS_CAP.
class Limits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    timeout_seconds: int | None = Field(default=None, ge=30)
    requests_per_call: int | None = Field(default=None, ge=1, le=400)


# One agent profile as loaded from YAML (frozen, unknown keys refused). Its base and tools are
# checked against enforcement.BASES by problems().
class Profile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    id: str
    name: str
    executor: str
    purpose: str
    tools: tuple[str, ...]
    model: ModelNeeds = Field(default_factory=ModelNeeds)
    limits: Limits = Field(default_factory=Limits)
    # Where the Agents page lists it (harness.runtime.agent_profiles).
    group: str = "Agents"
    # The agent's own defaults; a workflow may override each for one step.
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

    # Returns: The profile's base (KeyError for an unknown one).
    @property
    def exec(self) -> Executor:
        return BASES[self.executor]

    # Returns: The base's role.
    @property
    def role(self) -> str:
        return self.exec.role

    # Returns: The base's availability ("team" for a profile a saved agent may start from).
    @property
    def availability(self) -> str:
        return self.exec.availability

    # Returns: What this profile asks for that its base does not allow (unknown or unallowed
    #   tools, no finish tool, unknown model capabilities, unknown setting values); [] when none.
    def problems(self) -> list[str]:
        out: list[str] = []
        ex = BASES.get(self.executor)
        if ex is None:
            return [(f"executor {self.executor!r} does not exist "
                     f"(one of: {', '.join(sorted(BASES))})")]
        for t in self.tools:
            if t not in TOOLS:
                out.append(f"tool {t!r} is not a known tool")
            elif t not in ex.tools:
                out.append(f"tool {t!r} is not allowed on the {self.executor} executor")
        if "finish" not in self.tools:
            out.append("tools must include 'finish': every agent returns a structured answer")
        for c in self.model.needs:
            if c not in CAPABILITIES:
                out.append(f"model capability {c!r} is not a known capability")
        from harness.catalog.agent_settings import TRAITS

        for key in ("downloads", "communication", "interrupts"):
            value = getattr(self, key)
            if value not in TRAITS[key].values:
                out.append(f"{key} {value!r} is not a known value "
                           f"(one of: {', '.join(TRAITS[key].values)})")
        return out


# The loaded library: profiles by id, the file each came from (sources, keyed
# "profile:<id>"), and the usable custom agents (harness.catalog.custom.CustomAgent by id;
# catalog() adds them, load() never does).
@dataclass(frozen=True)
class Catalog:
    profiles: dict[str, Profile]
    sources: dict[str, str]
    custom: dict[str, Any] = field(default_factory=dict)

    # Returns: The profile pid.
    # Errors: Raises CatalogError when there is none.
    def profile(self, pid: str) -> Profile:
        try:
            return self.profiles[pid]
        except KeyError:
            raise CatalogError(f"no profile {pid!r}") from None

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


# Loads and validates every profile on the search path together (the file id must match its
# name; ids must be unique).
# Returns: The Catalog.
# Errors: Raises CatalogError naming every file and problem, so a library never
#   loads partly.
def load(paths: list[Path] | None = None) -> Catalog:
    profiles: dict[str, Profile] = {}
    sources: dict[str, str] = {}
    problems: list[str] = []
    for root in paths or search_path():
        for f in sorted((root / "profiles").glob("*.yaml")):
            try:
                p = Profile.model_validate(_read(f))
            except ValidationError as exc:
                problems.append(f"{f}: {_errors(exc)}")
                continue
            except CatalogError as exc:
                problems.append(str(exc))
                continue
            if p.id != f.stem:
                problems.append(f"{f}: id {p.id!r} must match the file name")
            if p.id in profiles:
                problems.append(f"{f}: profile {p.id!r} is already defined in "
                                f"{sources['profile:' + p.id]}")
                continue
            problems += [f"{f}: {x}" for x in p.problems()]
            if p.executor not in BASES:
                continue        # reported above; nothing can be said about its use
            profiles[p.id] = p
            sources["profile:" + p.id] = str(f)
    if problems:
        raise CatalogError("the agent library cannot be used:\n  " + "\n  ".join(problems))
    return Catalog(profiles=profiles, sources=sources)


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
