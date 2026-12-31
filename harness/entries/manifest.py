# harness/entries/manifest.py
# Purpose: The manifest every catalog entry's adapter ships (adapters/<id>_adapter/
#   manifest.yaml) and its checks: what the upstream project is and where its pinned
#   source lives, how it is installed, what it takes and produces, how its model traffic
#   reaches each kind of connection, and how the adapter delivers each of Haskap's
#   controls.
# Used by: harness.entries.registry (loads every listed manifest), harness.entries.support,
#   harness.entries.install, tests/entries.
#
# What a manifest holds and what it is refused for are Rust: harness/platform/shared/native/src/entries/
# manifest.rs (every part, each field with what it means: a new field is added there), manifest_checks.rs (the
# checks) and src/model/ (what reads a document into them). This module is how the rest of Haskap, and every
# adapter, uses them. A read manifest is held in Rust, small, and once: a part of it (m.install.release) is a
# Python object only while something looks at it, made each time it is asked for, so what goes over many of them
# keeps the part it needs. They are used as pydantic's models are (model_validate, model_dump, model_copy,
# model_fields, isinstance), and a manifest that is not sound raises pydantic's own ValidationError.
#
# The controls are the same for every entry (CONTROLS): a manifest that does not say how
# it delivers one of them is refused, so no entry can be listed with a control missing.
# Adapters differ only in the mechanism (DELIVERY), never in what is delivered.
#
# Model calls an entry's own tools make beside its model client (a skill's script that calls
# OpenRouter for Perplexity or an image model, a library with its own vendor client), declared
# so they reach the provider only through Haskap's proxy, on the run's grant, metered under the
# run's spending cap and recorded; never with a vendor key in the jail:
# * ``tool_routes`` (ToolRoute: {provider, base_url_env, key_env}): for a tool that honours a
#   base-URL variable. Haskap sets ``base_url_env`` to the run's proxy address for that
#   provider and ``key_env`` to a grant token of the run on that provider (minted for the run,
#   on the same admitted call, so the same budget and bounds), as ``models.env`` does for the
#   entry's own client. ``provider`` is a key connection the proxy serves (TOOL_PROVIDERS).
# * ``intercept`` (hosts, each one of MODEL_HOSTS that INTERCEPT_HOSTS maps to a connection):
#   for a tool that hard-codes the vendor's address. In the jail those names resolve to the
#   in-jail forwarder (the jail's network made transparent, harness.platform.linux.netjail), which
#   presents a certificate from a per-run Haskap certificate authority, trusted only inside
#   that jail (SSL_CERT_FILE, REQUESTS_CA_BUNDLE, CURL_CA_BUNDLE, NODE_EXTRA_CA_CERTS,
#   GRPC_DEFAULT_SSL_ROOTS_FILE_PATH) and never installed on the computer; it ends TLS and
#   hands the request to the proxy with the run's grant token for that provider in place of
#   whatever key the tool sent; the proxy adds the vendor's key. The authority's private key
#   lives only in Haskap's supervisor while the run starts and is dropped once the hosts'
#   certificates are signed (harness.entries.intercept). A request the proxy cannot attribute
#   to a grant of the run is refused.
# An own-client entry declares them under ``models``; a skill pack, which has no ``models`` of
# its own (its host's are its), under ``pack``, and they apply to its host's jail.

from __future__ import annotations

import re
import sys
import threading
from pathlib import Path

from harness.platform import native

_RULES = native.part("manifest")

SCHEMA = 1
# Every control each entry must deliver, and the mechanisms an adapter may deliver it by.
DELIVERY: dict[str, frozenset[str]] = {c: frozenset(ways) for c, ways in _RULES.DELIVERY}
CONTROLS: tuple[str, ...] = tuple(DELIVERY)
# The kinds of connection an entry's model traffic must work on, and how it does.
CONNECTIONS: tuple[str, ...] = tuple(_RULES.CONNECTIONS)
# The computers a release is pinned for: operating system and processor
# (harness.entries.install.platform_key).
PLATFORMS: tuple[str, ...] = tuple(_RULES.PLATFORMS)
# Windows is never assumed: an entry runs there only when it says so (a release pinned for
# Windows, its install.extra or compute.platforms naming it), as its tools, wheels and packages
# must exist for Windows and its adapter must have been run there.
WINDOWS_PLATFORMS = tuple(p for p in PLATFORMS if p.startswith("windows-"))
# The computers an entry installed the same way everywhere runs on when it names none.
DEFAULT_PLATFORMS = tuple(p for p in PLATFORMS if p not in WINDOWS_PLATFORMS)
# What only Windows unpacks (a download's ``unpack``), and what only a Mac does.
WINDOWS_PACKED: tuple[str, ...] = tuple(_RULES.WINDOWS_PACKED)
MAC_PACKED: tuple[str, ...] = tuple(_RULES.MAC_PACKED)
# The input name reserved for files from the person's Library (harness.record.library_inputs).
LIBRARY_INPUT: str = _RULES.LIBRARY_INPUT
# The key connections a tool route or an interception may reach, and what each intercepted host stands for:
# its connection and the part of the path before the proxy's own.
TOOL_PROVIDERS = frozenset(_RULES.TOOL_PROVIDERS)
INTERCEPT_HOSTS: dict[str, tuple[str, str]] = dict(_RULES.INTERCEPT_HOSTS)
# The sign-in plans whose own client answers a tool route's calls of the plan's family
# (ToolRoute.plan), by the plan's connection kind.
PLAN_FAMILY: dict[str, str] = dict(_RULES.PLAN_FAMILY)
# The hosts of the model providers Haskap connects to, which no entry may reach directly, and the most
# hosts one entry may reach besides the model proxy.
MODEL_HOSTS = frozenset(_RULES.MODEL_HOSTS)
MAX_HOSTS: int = _RULES.MAX_HOSTS
_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")
# What a tool route's variables may never be.
_TOOL_ENV_REFUSED = frozenset(_RULES.TOOL_ENV_REFUSED)
# The placeholder in a stack step's setting that Haskap fills with a new random secret for
# each run (a server's master key), the same in every step that names it.
STACK_SECRET = "{secret}"
# The licence names of a program that may not be copied, only run as published.
PROPRIETARY = frozenset(_RULES.PROPRIETARY)
# The host agents a skill pack may run on, and those an orchestrator may start.
PACK_HOSTS: tuple[str, ...] = tuple(_RULES.PACK_HOSTS)
ORCHESTRATOR_AGENTS: tuple[str, ...] = tuple(_RULES.ORCHESTRATOR_AGENTS)
# Whose commits a pack's git makes, where it pushes them with the person's account: the person's.
PACK_PERSON: dict[str, str] = dict(_RULES.PACK_PERSON)
# The variables a model cache (harness.entries.entry_cache) sets in its run, and the host each kind is filled
# from.
CACHE_ENV: tuple[str, ...] = tuple(_RULES.CACHE_ENV)
CACHE_SOURCES: dict[str, str] = dict(_RULES.CACHE_SOURCES)
CACHE_HOLDS = tuple(CACHE_SOURCES)

# What every part of a manifest is, and the parts.
Model = _RULES.Model
Upstream = _RULES.Upstream
Source = _RULES.Source
Download = _RULES.Download
HubFile = _RULES.HubFile
OptionalData = _RULES.OptionalData
PyEnvironment = _RULES.PyEnvironment
NodeBuild = _RULES.NodeBuild
BunBuild = _RULES.BunBuild
Build = _RULES.Build
Acceptance = _RULES.Acceptance
Install = _RULES.Install
Port = _RULES.Port
PointCheck = _RULES.PointCheck
EntryPoint = _RULES.EntryPoint
ModelEnv = _RULES.ModelEnv
ToolRoute = _RULES.ToolRoute
Models = _RULES.Models
InboundPort = _RULES.InboundPort
Network = _RULES.Network
Image = _RULES.Image
StackStep = _RULES.StackStep
StackMcp = _RULES.StackMcp
ServiceStack = _RULES.ServiceStack
Appliance = _RULES.Appliance
Sandbox = _RULES.Sandbox
Compute = _RULES.Compute
SupportException = _RULES.SupportException
ModifierException = _RULES.ModifierException
ModifierSupport = _RULES.ModifierSupport
Limits = _RULES.Limits
Risk = _RULES.Risk
AccountUse = _RULES.AccountUse
OptionalTools = _RULES.OptionalTools
Tests = _RULES.Tests
PackSkill = _RULES.PackSkill
NonFreePart = _RULES.NonFreePart
PackRemoteMcp = _RULES.PackRemoteMcp
PackMcpAccount = _RULES.PackMcpAccount
PackMcp = _RULES.PackMcp
PackContainerTool = _RULES.PackContainerTool
PackCheckout = _RULES.PackCheckout
PackWorkdir = _RULES.PackWorkdir
PackPlugin = _RULES.PackPlugin
PackOwnProgram = _RULES.PackOwnProgram
PackAccount = _RULES.PackAccount
Pack = _RULES.Pack
Usage = _RULES.Usage
Instead = _RULES.Instead
Choose = _RULES.Choose
CacheRevision = _RULES.CacheRevision
Cache = _RULES.Cache
EntryManifest = _RULES.EntryManifest
Graph = _RULES.Graph
Injection = _RULES.Injection
Signals = _RULES.Signals
# The schema as it is written, what each field means beside it.
SOURCE: str = _RULES.SOURCE


# Returns: This computer's platform as PLATFORMS names it (harness.entries.install.platform_key,
#   which imports this module).
def _platform_key() -> str:
    import platform

    arch = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(arch, arch)
    return f"{platform.system().lower()}-{arch}"


# Returns: ``v`` when it delivers every control (CONTROLS), each by a mechanism it has
#   (DELIVERY): an entry's controls, or its agent mode's (pack.controls). Errors: ValueError.
def controls_checked(v: dict[str, str]) -> dict[str, str]:
    _RULES.controls_checked(v)
    return v


# Returns: ``routes`` and ``hosts`` when each is sound: no variable set twice, each host one
#   of MODEL_HOSTS that INTERCEPT_HOSTS maps, each once. Errors: ValueError.
def _model_tools(routes: tuple[ToolRoute, ...], hosts: tuple[str, ...]) -> None:
    _RULES.model_tools(routes, hosts)


# Returns: The variable a remote MCP server's Basic credentials are given in, from its password
#   field's name.
def basic_auth_env(token_env: str) -> str:
    return f"{token_env}_BASIC_AUTH"


# Parsed manifests by (path, mtime, size, whether what is used from another device is offered): a manifest is frozen once checked, and the
# catalog asks for the same ones thousands of times a request (every card's hosts, needs
# and requirements look other entries up), so each file is parsed and validated once until
# it changes on disk. A changed file (a newer pin, a test's own manifest) is read again.
_LOADED: dict[tuple[str, int, int, bool], EntryManifest] = {}
_LOADED_LOCK = threading.Lock()


# Returns: Manifest document ``data`` without its entry points that are used from another device
#   (EntryPoint.from_afar), their graphs and signals, and the accounts only they use.
def near(data: dict) -> dict:
    return _RULES.near(data)


# Returns: What _LOADED has the manifest in ``path`` under now, None when it cannot be looked at.
def _key(path: Path, afar: bool) -> tuple[str, int, int, bool] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return str(path), st.st_mtime_ns, st.st_size, afar


def _keep(key: tuple[str, int, int, bool], made: EntryManifest) -> None:
    with _LOADED_LOCK:
        if len(_LOADED) > 512:
            _LOADED.clear()
        _LOADED[key] = made


# Returns: The manifest in ``path``, checked.
# Errors: ValueError naming the file and every problem (a pydantic ValidationError is a
#   ValueError), or for a file that is not a YAML mapping.
def load(path: Path) -> EntryManifest:
    from harness.runtime import remote_access

    path = Path(path)
    afar = remote_access.offered()
    key = _key(path, afar)
    if key is not None:
        with _LOADED_LOCK:
            got = _LOADED.get(key)
        if got is not None:
            return got
    # (A file that cannot be looked at is not read either: this raises as it always has.)
    made = _RULES.read(path.read_text(encoding="utf-8"), str(path), afar)
    if key is not None:
        _keep(key, made)
    return made


# Reads those of the manifests ``paths`` that are not read yet, a few at a time side by side, so that load has
#   each at once. One that is not sound is left to load, which says why.
def read_ahead(paths: list[Path]) -> None:
    from harness.runtime import remote_access

    afar = remote_access.offered()
    keys = [k for p in paths if (k := _key(p, afar)) is not None]
    with _LOADED_LOCK:
        left = [k for k in keys if k not in _LOADED]
    if len(left) > 1:
        for key, made in zip(left, _RULES.read_all([k[0] for k in left], afar), strict=True):
            if made is not None:
                _keep(key, made)


# Returns: Where part ``name`` of manifest ``m`` (its nonfree_parts) keeps its pinned source,
#   relative to the checkout: nonfree_upstream/<its id>/<name>.
def part_path(m, name: str) -> str:
    return f"nonfree_upstream/{m.id}/{name}"


# Returns: Whether entry point ``point`` (an EntryPoint, or its id) of manifest ``m`` runs on one
#   of its pack's hosts: every entry point of a skill pack, and those of an own client's agent
#   mode that use a host's (EntryPoint.uses). Without a point, whether any of its entry points
#   does.
def on_host(m, point=None) -> bool:
    if getattr(m, "pack", None) is None:
        return False
    if point is None:
        return any(p.uses for p in m.entry_points)
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    return point is not None and bool(point.uses)


# Returns: Whether entry point ``point`` (an EntryPoint, or its id) of skill pack ``m`` is one of
#   its own: its project's program, with no host agent and no model (EntryPoint.controls).
def own_point(m, point) -> bool:
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    return m.kind == "skill-pack" and point is not None and not point.uses


# Returns: Whether a host's run with skill pack ``m`` reads public web pages itself: its entry
#   does (network.web: public), or its entry point that runs on a host does (EntryPoint.web:
#   auto-editor's agent mode, its own runs being offline). The second not on macOS, whose jail
#   cannot send every connection to the way out (harness.entries.needs.MAC_NETWORK): there the
#   run goes on without the web.
def agent_web(m) -> bool:
    if getattr(getattr(m, "network", None), "web", "none") == "public":
        return True
    return sys.platform != "darwin" and any(
        getattr(p, "uses", "") and getattr(p, "web", "") == "public"
        for p in getattr(m, "entry_points", ()) or ())


# Returns: The controls entry point ``point`` (an EntryPoint, or its id; its first when None) of
#   manifest ``m`` delivers: its own (a skill pack's own entry point: EntryPoint.controls), its
#   agent mode's (pack.controls) where it runs on a host (on_host), else the entry's own.
def controls_of(m, point=None) -> dict[str, str]:
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    if point is None and m.entry_points:
        point = m.entry_points[0]
    if own := getattr(point, "controls", None):
        return dict(own)
    mode = getattr(getattr(m, "pack", None), "controls", None)
    return dict(mode) if mode and on_host(m, point) else dict(m.controls)


# Returns: Whether entry point ``point`` (its id, or the point) of manifest ``m`` calls the run's
#   model: its entry calls one (models.protocol is not "none") and the point does not say it
#   never does (EntryPoint.model False), or it runs on a host agent (on_host), which does.
#   Without a point, whether the entry does.
def calls_model(m, point=None) -> bool:
    if isinstance(point, str):
        point = next((p for p in getattr(m, "entry_points", ()) if p.id == point), None)
    if point is not None and getattr(m, "kind", "") == "own-client" and on_host(m, point):
        return True
    if getattr(getattr(m, "models", None), "protocol", "") == "none":
        return False
    return getattr(point, "model", None) is not False


# Returns: The working-copy mode of entry point ``point`` (an EntryPoint, or its id) of manifest
#   ``m``: its own (EntryPoint.workspace), else its entry's (sandbox.workspace).
def workspace_of(m, point=None) -> str:
    if isinstance(point, str):
        point = next((p for p in m.entry_points if p.id == point), None)
    own = getattr(point, "workspace", "") if point is not None else ""
    return own or m.sandbox.workspace
