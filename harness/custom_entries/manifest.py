# harness/custom_entries/manifest.py
# Purpose: The short manifest of a custom entry (adapter/manifest.yaml): the few fields one may
#   have, their checks, and the full manifest Haskap completes from it, so a custom entry goes
#   through the same code as a built-in one.
# Used by: harness.custom_entries (registry, checking, making's kit, store's approval).
#
# It is an allow-list. A field that is not here is refused with the reason: a custom entry has no
# code outside the sandbox, no accounts, no images, containers, browser or public web, no machine
# of its own to run on, and no field that would give it one. Haskap writes the rest itself: every
# control, every connection, the pin (the hash of its folder) and a risk tier no lower than what
# it can reach. Its text is another person's: read as data, never as an instruction.

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from harness.custom_entries import folder
from harness.custom_entries.refusals import CustomRefused
from harness.entries import manifest as built_in

PREFIX = "custom-"
# What stands for a licence nobody gave (never shown as one).
NO_LICENCE = "LicenseRef-not-stated"
MAX_MANIFEST = 64 << 10
MAX_HOSTS = 8
MAX_MEMORY_MB = 8192
MAX_TIMEOUT_S = 4 * 3600
# Why a built-in entry's field is not one a custom entry may have.
FORBIDDEN = {
    "accounts": "a custom entry is never given an account or a key",
    "account_use": "a custom entry is never given an account or a key",
    "pack": "a custom entry is a tool of its own, not a pack of skills for an agent",
    "agents": "a custom entry may not start Haskap's coding agents",
    "cache": "a custom entry keeps nothing between its runs",
    "nonfree_parts": "a custom entry fetches nothing but its Python packages",
    "optional_tools": "a custom entry may not use programs of this computer",
    "controls": "Haskap writes every control itself, the same for every entry",
    "exceptions": "Haskap decides where a custom entry runs",
    "modifiers": "Haskap decides which run settings apply",
    "injection": "hooks into a run are for built-in entries",
    "signals": "hooks into a run are for built-in entries",
    "upstream": "Haskap pins a custom entry by the hash of its folder",
    "source": "Haskap pins a custom entry by the hash of its folder",
    "id": "Haskap makes the id from the folder's name, so no entry can take another's",
    "kind": "a custom entry is always a tool of its own",
    "shelf": "custom entries have a section of their own in the Catalog",
    "group": "custom entries have a section of their own in the Catalog",
    "usage": "Haskap measures runs itself",
    "tests": "its tests are the files in its tests folder",
    "notices": "say it in the readme",
    "sandbox.needs": "a custom entry gets no container, browser, display or GPU",
    "sandbox.signin": "a custom entry is never given a sign-in",
    "sandbox.home": "a custom entry keeps nothing between its runs",
    "sandbox.preview": "a custom entry serves nothing to this computer",
    "sandbox.images": "a custom entry gets no container, browser, display or GPU",
    "network.web": "a custom entry reaches only the hosts it names",
    "network.search": "a custom entry gets no web search",
    "network.inbound": "nothing may connect to a custom entry",
    "network.local_ports": "a custom entry may not reach this computer's own servers",
    "compute.machine": "a custom entry runs on this computer only",
    "compute.gpu": "a custom entry gets no container, browser, display or GPU",
    "install.method": "a custom entry installs hash-pinned Python packages and nothing else",
    "install.data": "a custom entry installs hash-pinned Python packages and nothing else",
    "install.release": "a custom entry installs hash-pinned Python packages and nothing else",
    "install.extra": "a custom entry installs hash-pinned Python packages and nothing else",
    "install.upgrade": "a custom entry is updated by a new version you approve",
    "models.tool_routes": "a custom entry calls one model, through Haskap",
    "models.intercept": "a custom entry calls one model, through Haskap",
    "models.connections": "Haskap writes how each connection reaches a model",
    "models.local_inference": "a custom entry calls one model, through Haskap",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=False)


# Returns: ``v`` as one plain line. Errors: ValueError for a control character or bidi mark.
def _line(v: str) -> str:
    v = " ".join(str(v).split())
    if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") for c in v):
        raise ValueError("a text may not hold control or invisible characters")
    return v


# Returns: Whether an entry's environment may not hold ``name``: what decides which programs,
#   libraries or settings a program loads, a way out, or one of Haskap's own.
def env_refused(name: str) -> bool:
    return name in built_in._TOOL_ENV_REFUSED - {"PATH", "HOME", "TMPDIR", "PYTHONPATH"} \
        or name.upper().startswith(("LD_", "DYLD_", "HASKAP_", "SSL_", "GIT_")) \
        or name.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "BASH_ENV",
                            "ENV", "PYTHONSTARTUP", "PYTHONHOME", "CURL_CA_BUNDLE",
                            "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")


class PortIn(_Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    kind: str = Field(max_length=40)
    required: bool = True


class PortOut(PortIn):
    glob: str = Field(default="", max_length=120)

    @field_validator("glob")
    @classmethod
    def _glob(cls, v: str) -> str:
        if v and (built_in._escapes(v) or "\\" in v or v.startswith(".haskap")):
            raise ValueError("an output's glob is a path inside the outputs folder")
        return v


class Point(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    summary: str = Field(min_length=10, max_length=240)
    # What it runs, as a person would write it (the runner gives the real command).
    argv: tuple[str, ...] = Field(min_length=1, max_length=40)
    inputs: tuple[PortIn, ...] = Field(default=(), max_length=12)
    outputs: tuple[PortOut, ...] = Field(min_length=1, max_length=12)
    workspace: Literal["rw", "ro", "none", ""] = ""
    model: bool | None = None
    timeout_s: int = Field(default=1800, ge=10, le=MAX_TIMEOUT_S)

    _one_line = field_validator("summary")(classmethod(lambda cls, v: _line(v)))

    @model_validator(mode="after")
    def _names(self) -> Point:
        for rows in (self.inputs, self.outputs):
            if len({p.name for p in rows}) != len(rows):
                raise ValueError(f"entry point {self.id!r} names two of its files the same")
        return self


class Env(_Strict):
    base_url: str = Field(default="", pattern=r"^([A-Z][A-Z0-9_]{0,63})?$")
    key: str = Field(default="", pattern=r"^([A-Z][A-Z0-9_]{0,63})?$")
    model: str = Field(default="", pattern=r"^([A-Z][A-Z0-9_]{0,63})?$")


class Models(_Strict):
    protocol: Literal["none", "openai-chat", "openai-responses", "anthropic-messages",
                      "litellm"] = "none"
    env: Env = Env()

    @model_validator(mode="after")
    def _named(self) -> Models:
        if self.protocol != "none" and not (self.env.base_url and self.env.key):
            raise ValueError("an entry that calls a model names the variables its client reads "
                             "the address and the key from (models.env base_url and key)")
        for n in (self.env.base_url, self.env.key, self.env.model):
            if env_refused(n):
                raise ValueError(f"models.env may not name {n!r}")
        return self


class Network(_Strict):
    hosts: tuple[str, ...] = Field(default=(), max_length=MAX_HOSTS)

    @field_validator("hosts")
    @classmethod
    def _hosts(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        # (The built-in manifest's own checks too: plain host names, no model provider's.)
        built_in.Network(hosts=v)
        local = [h for h in v if h.endswith((".local", ".internal", ".lan", ".home", ".arpa",
                                             ".localhost", ".onion", ".corp", ".intranet"))]
        if local:
            raise ValueError(f"network.hosts may name only public hosts: {local}")
        return v


class Sandbox(_Strict):
    workspace: Literal["rw", "ro", "none"] = "ro"


class Compute(_Strict):
    memory_mb: int = Field(default=1024, ge=128, le=MAX_MEMORY_MB)


class Install(_Strict):
    python: Literal["3.12"] = "3.12"


class Risk(_Strict):
    tier: Literal["R1", "R2", "R3"] = "R1"
    reasons: tuple[str, ...] = Field(default=(), max_length=6)

    _lines = field_validator("reasons")(
        classmethod(lambda cls, v: tuple(_line(x)[:300] for x in v)))


class Limits(_Strict):
    requests: int = Field(ge=1, le=2000)


class Instead(_Strict):
    entry: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    when: str = Field(min_length=10, max_length=200)

    _one_line = field_validator("when")(classmethod(lambda cls, v: _line(v)))


class Choose(_Strict):
    needs: tuple[str, ...] = Field(alias="for", min_length=1, max_length=4)
    best_at: str = Field(min_length=30, max_length=280)
    instead: tuple[Instead, ...] = Field(min_length=1, max_length=4)

    _one_line = field_validator("best_at")(classmethod(lambda cls, v: _line(v)))


# What adapter/manifest.yaml holds.
class Authored(_Strict):
    schema_: Literal[1] = Field(alias="schema")
    name: str = Field(min_length=2, max_length=48)
    summary: str = Field(min_length=20, max_length=400)
    outcome: str = Field(min_length=5, max_length=90)
    made_by: str = Field(default="", max_length=60)
    licence: str = Field(default="", max_length=60)
    entry_points: tuple[Point, ...] = Field(min_length=1, max_length=8)
    models: Models = Models()
    network: Network = Network()
    sandbox: Sandbox = Sandbox()
    compute: Compute = Compute()
    install: Install = Install()
    risk: Risk = Risk()
    limits: Limits | None = None
    choose: Choose | None = None

    _one_line = field_validator("name", "summary", "outcome", "made_by", "licence")(
        classmethod(lambda cls, v: _line(v)))

    @field_validator("made_by")
    @classmethod
    def _no_address(cls, v: str) -> str:
        if "@" in v:
            raise ValueError("made_by is a name, not an e-mail address")
        return v

    @model_validator(mode="after")
    def _points(self) -> Authored:
        if len({p.id for p in self.entry_points}) != len(self.entry_points):
            raise ValueError("two entry points have the same id")
        return self


# The full manifest of a custom entry (completed), a class of its own so every place that is
# given one can tell it is custom.
class CustomManifest(built_in.EntryManifest):
    @property
    def custom(self) -> bool:
        return True


# Returns: The authored manifest in folder ``where``.
# Errors: CustomRefused saying what is wrong with it: not there, too long, not YAML, a field a
#   custom entry may not have, or a value that is not allowed.
def authored(where: Path) -> Authored:
    raw = folder.read(where, f"{folder.ADAPTER}/{folder.MANIFEST}")
    if len(raw) > MAX_MANIFEST:
        raise CustomRefused("Its manifest cannot be used: {why}.", why="it is too long")
    try:
        text = raw.decode("utf-8")
        # (An alias repeats what it names: a small file could stand for a huge one.)
        if any(isinstance(t, yaml.AliasToken) for t in yaml.scan(text)):
            raise CustomRefused("Its manifest cannot be used: {why}.",
                                why="it has a YAML alias (*name)")
        data = yaml.safe_load(text)
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError) as exc:
        raise CustomRefused("Its manifest cannot be used: {why}.", why="it is not plain YAML"
                            ) from exc
    return parsed(data)


# Returns: ``data`` (a mapping) as an authored manifest.
# Errors: CustomRefused, as authored().
def parsed(data) -> Authored:
    if not isinstance(data, dict):
        raise CustomRefused("Its manifest cannot be used: {why}.", why="it is not a mapping")
    for key, why in FORBIDDEN.items():
        top, _, sub = key.partition(".")
        held = data.get(top)
        if (top in data and not sub) or (sub and isinstance(held, dict) and sub in held):
            raise CustomRefused("Its manifest asks for “{field}”, which a custom entry cannot "
                                "have: {why}.", field=key, why=why)
    try:
        return Authored.model_validate(data)
    except (ValidationError, RecursionError) as exc:
        raise CustomRefused("Its manifest cannot be used: {why}.", why=_said(exc)) from exc


# Returns: The first problems of a manifest that did not validate, each with where it is.
def _said(exc) -> str:
    if not isinstance(exc, ValidationError):
        return "it is not a usable mapping"
    rows = []
    for e in exc.errors(include_input=False, include_url=False, include_context=False)[:3]:
        at = ".".join(str(x) for x in e.get("loc") or ()) or "the manifest"
        rows.append(f"{at}: {str(e.get('msg') or '').removeprefix('Value error, ')}")
    return "; ".join(rows)


# Returns: A requirements.lock's packages as [(name, version)].
# Errors: CustomRefused for a line that is anything but "name==version", its sha256 hashes and an
#   environment marker: an option, a URL, a path or an unpinned package could fetch from
#   anywhere or run a build.
def locked(where: Path) -> list[tuple[str, str]]:
    raw = folder.read(where, f"{folder.ADAPTER}/{folder.LOCK}")
    text = raw.decode("utf-8", errors="replace").replace("\\\r\n", " ").replace("\\\n", " ")
    out = []
    for line in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if not line:
            continue
        got = _LOCKED.match(line)
        if got is None:
            raise CustomRefused("Its requirements.lock may hold only pinned packages with their "
                                "sha256 hashes, not “{line}”.", line=line[:80])
        out.append((got["name"].lower(), got["version"]))
    if len(out) > 200:
        raise CustomRefused("Its manifest cannot be used: {why}.",
                            why="it needs more than 200 packages")
    return out


_LOCKED = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]{0,99})(\[[A-Za-z0-9,._ -]{1,100}\])?"
    r"==(?P<version>[A-Za-z0-9][A-Za-z0-9.!+_-]{0,60})"
    r"(\s*;\s*[A-Za-z0-9_.\"'<>=!() ,-]{1,300}?)?(\s+--hash=sha256:[0-9a-f]{64})+$")


# Returns: ``name`` as names are compared: its letters and digits, whatever their form or case.
def plain_name(name: str) -> str:
    folded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", name).casefold())
    return "".join(c for c in folded if c.isalnum())


# Returns: Why ``name`` cannot be a custom entry's, or "": one that a built-in entry or another
#   custom entry has (``others``), or that mixes alphabets so it could look like one.
def name_refusal(name: str, others: dict[str, str]) -> str:
    alphabets = {unicodedata.name(c, "?").split()[0] for c in name if c.isalpha()}
    if len(alphabets & {"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "FULLWIDTH",
                        "MATHEMATICAL"}) > 1 or alphabets & {"MATHEMATICAL", "FULLWIDTH"}:
        return name
    plain = plain_name(name)
    if not plain or plain in ("haskap", "claude", "claudecode", "codex", "openai", "anthropic"):
        return name
    return next((n for n in others.values() if plain_name(n) == plain), "")


# Returns: The risk tier Haskap gives it: Medium at least (code Haskap's makers never saw), High
#   when it can both read the working copy and reach a host; higher when it says so itself.
def tier(a: Authored) -> str:
    reads = any((p.workspace or a.sandbox.workspace) != "none" or p.inputs
                for p in a.entry_points)
    floor = "R2" if a.network.hosts and reads else "R1"
    return max(floor, a.risk.tier)


# Returns: The full manifest of ``a`` as the entry ``slug`` whose folder's hash is ``digest``.
# Errors: CustomRefused for a value the built-in manifest refuses (an unknown kind of file).
def completed(a: Authored, slug: str, digest: str) -> CustomManifest:
    from harness.entries import areas

    calls = a.models.protocol != "none"
    licence = a.licence or NO_LICENCE
    area = "catalog_upstream" if areas.is_free(licence) else "nonfree_upstream"
    routes = {c: ("unsupported" if not calls else "proxy" if c in ("api_key", "openrouter", "local")
                  else "rehost") for c in built_in.CONNECTIONS}
    data = {
        "schema": 1, "id": PREFIX + slug, "name": a.name, "summary": a.summary,
        "outcome": a.outcome, "kind": "own-client",
        # (Its repository does not exist: this names the folder's hash as the pin.)
        "upstream": {"repo": "https://custom.invalid/" + slug, "commit": digest[:40],
                     "tag": digest[:8], "licence": licence, "licence_files": [],
                     "authors": a.made_by},
        "source": {"path": f"{area}/{PREFIX}{slug}"},
        "install": {"method": "pip-venv", "lockfile": folder.LOCK, "python": a.install.python,
                    "source_use": "path"},
        "entry_points": [p.model_dump() for p in a.entry_points],
        "models": {"protocol": a.models.protocol, "env": a.models.env.model_dump(),
                   "connections": routes},
        "network": {"models": "proxy-only", "search": "none", "hosts": list(a.network.hosts)},
        "sandbox": {"workspace": a.sandbox.workspace},
        "compute": {"local": True, "machine": False, "memory_mb": a.compute.memory_mb,
                    "max_tasks": 256},
        "controls": {"pause": "proxy-hold-and-stop", "resume": "restart", "search": "blocked",
                     "risky_commands": "execve-audit", "result_checks": "by-output-kind",
                     "approval": "settings-mode", "credit": "graph-node"},
        "risk": {"tier": tier(a), "reasons": list(a.risk.reasons)},
        **({"limits": a.limits.model_dump()} if a.limits else {}),
        **({"choose": {**a.choose.model_dump(by_alias=True), "sources": ["manifest.yaml"]}}
           if a.choose else {}),
    }
    try:
        return CustomManifest.model_validate(data)
    except ValidationError as exc:
        raise CustomRefused("Its manifest cannot be used: {why}.", why=_said(exc)) from exc


# Returns: What a custom entry can access, as facts the page says in the person's words (and the
#   planner reads): {"files", "hosts", "model", "packages", "commands", "accounts", "memory_mb",
#   "minutes", "risk", "reasons", "points"}. Every value is from its checked manifest and lock,
#   never from its readme.
def access(a: Authored, packages: list[tuple[str, str]]) -> dict:
    spaces = {p.workspace or a.sandbox.workspace for p in a.entry_points}
    return {
        "files": "rw" if "rw" in spaces else "ro" if "ro" in spaces else "none",
        "hosts": list(a.network.hosts),
        "model": a.models.protocol != "none",
        "requests": a.limits.requests if a.limits else 0,
        "packages": [f"{n} {v}" for n, v in packages],
        "accounts": False,
        "memory_mb": a.compute.memory_mb,
        "minutes": max(p.timeout_s for p in a.entry_points) // 60,
        "risk": tier(a), "reasons": list(a.risk.reasons),
        "points": [{"id": p.id, "summary": p.summary,
                    "inputs": [i.name for i in p.inputs], "outputs": [o.name for o in p.outputs]}
                   for p in a.entry_points],
    }
