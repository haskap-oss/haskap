# harness/entries/manifest.py
# Purpose: The manifest every catalog entry's adapter ships (adapters/<id>_adapter/
#   manifest.yaml) and its checks: what the upstream project is and where its pinned
#   source lives, how it is installed, what it takes and produces, how its model traffic
#   reaches each kind of connection, and how the adapter delivers each of Haskap's
#   controls.
# Used by: harness.entries.registry (loads every listed manifest), harness.entries.support,
#   harness.entries.install, tests/entries.
#
# The controls are the same for every entry (CONTROLS): a manifest that does not say how
# it delivers one of them is refused, so no entry can be listed with a control missing.
# Adapters differ only in the mechanism (DELIVERY), never in what is delivered.

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA = 1

# Every control each entry must deliver, and the mechanisms an adapter may deliver it by.
DELIVERY: dict[str, frozenset[str]] = {
    # Hold the entry's model requests at the proxy and stop its process group.
    "pause": frozenset({"proxy-hold-and-stop"}),
    # After a stop: start again from a clean copy of the workspace, or continue the
    # entry's own session.
    "resume": frozenset({"restart", "session"}),
    # Web search: blocked entirely (no search hosts, provider-hosted search refused), or
    # through Haskap's search gate and its per-run cap.
    "search_cap": frozenset({"blocked", "haskap-gate"}),
    # A command's check before it runs: the entry's own pre-tool hooks, a shell or
    # environment class the entry is configured to use, or kernel-level execve audit;
    # "no-commands" for an entry that runs none.
    "risky_commands": frozenset({"hooks", "environment-shim", "execve-audit",
                                 "no-commands"}),
    # Results are checked by their output kind (harness.workflow.artifacts), the same
    # for every entry.
    "result_checks": frozenset({"by-output-kind"}),
    # The approval mode chosen in Settings decides; real-world actions always ask.
    "approval": frozenset({"settings-mode"}),
    # Repository link, licence and pinned version on the run graph.
    "credit": frozenset({"graph-node"}),
}
CONTROLS: tuple[str, ...] = tuple(DELIVERY)

# The kinds of connection an entry's model traffic must work on, and how it does: a
# provider's API key, OpenRouter, a local model, and each plan Haskap signs in to (Claude
# through Claude Code, ChatGPT through Codex, Kimi Code through its CLI, the GLM Coding
# Plan through Claude Code).
CONNECTIONS = ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub",
               "glm_sub")
Route = Literal["proxy", "native", "rehost", "unsupported"]

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Upstream(_Strict):
    repo: str
    commit: str
    tag: str = ""
    licence: str
    licence_files: tuple[str, ...] = ("LICENSE",)
    authors: str = ""

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("upstream.repo must be an https URL")
        return v

    @field_validator("commit")
    @classmethod
    def _commit(cls, v: str) -> str:
        if not _COMMIT.match(v):
            raise ValueError("upstream.commit must be a full 40-character commit id")
        return v


class Source(_Strict):
    path: str

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        p = Path(v)
        if p.is_absolute() or ".." in p.parts or not v.startswith("oss/"):
            raise ValueError("source.path must be oss/<name> inside the checkout")
        return v


class Install(_Strict):
    method: Literal["pip-venv", "npm-ci", "binary"]
    # pip-venv and npm-ci: the hash-locked lockfile, relative to the adapter folder.
    lockfile: str = ""
    python: str = ""
    node: str = ""
    # binary: the config/toolchains.yaml entry whose pinned, hash-checked binary runs.
    toolchain: str = ""
    # pip-venv: how the upstream source itself is used. "package": installed into the
    #   environment (its build backend must be in the lockfile; nothing is fetched to
    #   build it). "path": run from the read-only upstream folder on PYTHONPATH.
    source_use: Literal["package", "path"] = "package"

    @model_validator(mode="after")
    def _complete(self) -> Install:
        if self.method in ("pip-venv", "npm-ci") and not self.lockfile:
            raise ValueError(f"install.method {self.method} needs a lockfile")
        if self.method == "pip-venv" and not self.python:
            raise ValueError("install.method pip-venv needs a pinned python version")
        if self.method == "binary" and not self.toolchain:
            raise ValueError("install.method binary needs the toolchain it is pinned in")
        return self


class Port(_Strict):
    name: str
    kind: str
    required: bool = True
    glob: str = ""

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        from harness.workflow import artifacts

        if artifacts.get(v) is None:
            raise ValueError(f"unknown artifact kind {v!r}")
        return v


class EntryPoint(_Strict):
    id: str
    summary: str = ""
    argv: tuple[str, ...] = ()
    shim: str = ""
    inputs: tuple[Port, ...] = ()
    outputs: tuple[Port, ...]
    timeout_s: int = Field(default=3600, ge=10, le=7 * 24 * 3600)

    @model_validator(mode="after")
    def _one_way_to_start(self) -> EntryPoint:
        if bool(self.argv) == bool(self.shim):
            raise ValueError(f"entry point {self.id!r} needs exactly one of argv or shim")
        if not self.outputs:
            raise ValueError(f"entry point {self.id!r} produces nothing")
        return self


class ModelEnv(_Strict):
    base_url: str = ""
    key: str = ""
    model: str = ""


class Models(_Strict):
    protocol: Literal["openai-chat", "openai-responses", "anthropic-messages", "litellm",
                      "none"]
    env: ModelEnv = ModelEnv()
    connections: dict[str, Route]

    @field_validator("connections")
    @classmethod
    def _every_connection(cls, v: dict[str, str]) -> dict[str, str]:
        missing = [c for c in CONNECTIONS if c not in v]
        extra = [c for c in v if c not in CONNECTIONS]
        if missing or extra:
            raise ValueError("models.connections must name exactly "
                             f"{', '.join(CONNECTIONS)} (missing {missing}, unknown {extra})")
        return v


class Network(_Strict):
    models: Literal["proxy-only", "native"] = "proxy-only"
    search: Literal["none", "haskap-gate"] = "none"
    hosts: tuple[str, ...] = ()

    @field_validator("hosts")
    @classmethod
    def _hosts(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        bad = [h for h in v if not _HOST.match(h)]
        if bad:
            raise ValueError(f"network.hosts must be plain host names: {bad}")
        return v


class Sandbox(_Strict):
    workspace: Literal["rw", "ro", "none"] = "rw"
    needs: tuple[Literal["display", "container", "gpu"], ...] = ()


class Compute(_Strict):
    local: bool = True
    remote: bool = False
    gpu: Literal["none", "optional", "required"] = "none"
    memory_mb: int = Field(default=2048, ge=128)


class Risk(_Strict):
    tier: Literal["R0", "R1", "R2", "R3"] = "R0"
    reasons: tuple[str, ...] = ()


class Tests(_Strict):
    offline: tuple[str, ...] = ()
    live: tuple[str, ...] = ()


class EntryManifest(_Strict):
    schema_: int = Field(alias="schema")
    id: str
    name: str
    summary: str
    outcome: str
    kind: Literal["host-agent", "own-client"]
    upstream: Upstream
    source: Source
    install: Install
    entry_points: tuple[EntryPoint, ...]
    models: Models
    network: Network = Network()
    sandbox: Sandbox = Sandbox()
    compute: Compute = Compute()
    controls: dict[str, str]
    risk: Risk = Risk()
    tests: Tests = Tests()

    @field_validator("schema_")
    @classmethod
    def _schema(cls, v: int) -> int:
        if v != SCHEMA:
            raise ValueError(f"manifest schema {v} is not {SCHEMA}")
        return v

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError("id must be lower-case letters, digits and dashes")
        return v

    @field_validator("controls")
    @classmethod
    def _controls(cls, v: dict[str, str]) -> dict[str, str]:
        missing = [c for c in CONTROLS if c not in v]
        if missing:
            raise ValueError("every control must be delivered; missing: " + ", ".join(missing))
        unknown = [c for c in v if c not in DELIVERY]
        if unknown:
            raise ValueError("unknown controls: " + ", ".join(unknown))
        bad = [f"{c}={m}" for c, m in v.items() if m not in DELIVERY[c]]
        if bad:
            raise ValueError("no such delivery mechanism: " + ", ".join(bad))
        return v

    @model_validator(mode="after")
    def _coherent(self) -> EntryManifest:
        if self.source.path != f"oss/{self.id}":
            raise ValueError(f"source.path must be oss/{self.id}")
        ids = [e.id for e in self.entry_points]
        if len(ids) != len(set(ids)):
            raise ValueError("entry point ids must be unique")
        if self.network.search == "haskap-gate" and self.controls["search_cap"] != "haskap-gate":
            raise ValueError("an entry that searches through the gate delivers search_cap by it")
        if self.network.search == "none" and self.controls["search_cap"] != "blocked":
            raise ValueError("an entry without search delivers search_cap as blocked")
        if self.models.protocol == "none" and any(
                r != "unsupported" for r in self.models.connections.values()):
            raise ValueError("an entry that calls no model routes no connection")
        return self


# Returns: The manifest in ``path``, checked.
# Errors: ValueError naming the file and every problem (a pydantic ValidationError is a
#   ValueError), or for a file that is not a YAML mapping.
def load(path: Path) -> EntryManifest:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a manifest (a YAML mapping)")  # noqa: TRY004
    try:
        return EntryManifest.model_validate(data)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
