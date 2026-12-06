# harness/runtime/terminal_net.py
# Purpose: Enforces each terminal's effective Downloads mode and records public connections.
# Used by: harness.agents.roles, harness.agents.sdk_stages, harness.agents.confined_tools,
#   harness.runtime.untrusted, harness.specialists.documentation, harness.cli.
# Offline (none) refuses internet sockets. Package registries (registries) reaches only the
# declared registry hosts through the allow-listing proxy. Open downloads (open) reaches only
# public addresses through a per-call recording proxy: private, LAN, loopback and cloud-metadata
# addresses and internet UDP are refused, with only the narrow configured loopback and local
# Unix allowances. Open records host, port, TLS server name, time and bytes in network.jsonl;
# HTTPS URLs and contents are not intercepted. Connection time and per-run bytes are bounded.
# Approve everything adds durable first-host and package-install pauses. A helper never gets
# more than its lead (stricter). The app mode stays capability-bound and outside Downloads.
# Legacy decide/network_of/network_refusal readers below exist only for older run records.
# Model API egress and subscription runtimes do not pass through this module.

from __future__ import annotations

import contextlib
import ipaddress
import re
import select
import shlex
import socket
import threading
import time
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

NONE, REGISTRIES, OPEN, APP = "none", "registries", "open", "app"
# app: an agent whose commands reach only the copy of the application Haskap started on
# this computer (capability attack_app, which no agent is offered in this build: a
# fail-closed foundation, reaching nothing without TARGETS). confine_net allows exactly the
# started endpoints (TARGETS) and refuses every other address, including another loopback
# port, a LAN address, a public host and the system resolver. Narrower than registries:
# no package registry and no internet.
_ORDER = {NONE: 0, APP: 1, REGISTRIES: 2, OPEN: 3}
# Roles whose agents have a terminal (harness.agents.roles.build_agent); a
# reader helper has none, which its call's record says.
TERMINAL_ROLES = frozenset({"builder", "security_reviewer", "architecture_reviewer",
                            "test_engineer", "documentation", "helper"})

# The public registries, by host and port.
PUBLIC = (("pypi.org", 443), ("files.pythonhosted.org", 443), ("registry.npmjs.org", 443))
# Bound abandoned or endless connections; the previous idle-only timeout did not bound a busy one.
CONNECTION_SECONDS = 900
# A shared ceiling prevents concurrent Open terminals from downloading without bound.
RUN_DOWNLOAD_BYTES = 2 * 1024**3
_BYTE_USED: dict[str, int] = {}
_BYTE_LOCK = threading.Lock()


def charge_bytes(run_dir, amount: int) -> bool:
    """Charges bytes to one run's shared Open-download ceiling, returning whether they fit."""
    if not run_dir or amount <= 0:
        return True
    key = str(run_dir)
    with _BYTE_LOCK:
        used = _BYTE_USED.get(key, 0)
        if used + amount > RUN_DOWNLOAD_BYTES:
            return False
        _BYTE_USED[key] = used + amount
        return True


# This call's mode (set by harness.agents.sdk_stages.run_traced_role for each role
# call; a helper's call starts with its lead's).
MODE: ContextVar[str | None] = ContextVar("haskap_terminal_net", default=None)

# The endpoints of the application Haskap started, as "host:port" strings, for the app
# mode's allow-list (set by the run once the application is up; an app-scoped terminal
# reaches only these). Empty means no started application, so app mode reaches nothing.
TARGETS: ContextVar[tuple[str, ...]] = ContextVar("haskap_app_targets", default=())

# The kept sealed target's id the Attacker's live terminal joins (set by the run's engine for an
# attacker call, together with TARGETS). "" when there is none: the app-scoped terminal is then
# fail-closed (a local confined shell with no address to reach), so the feature degrades to
# code-reading rather than to an uncontained terminal.
SEALED: ContextVar[str] = ContextVar("haskap_sealed_id", default="")

# The scope of one agent call's commands: its run, agent, configuration and assignment, which
# the terminal's risky-command check (download_scope.check_command) and approve everything
# read. Every terminal command is made inside one (harness.agents.confined_terminal refuses a
# command without one): a run's call sets it around the call (recording, from
# harness.agents.sdk_stages); a call that belongs to no run gets the named OUTSIDE_RUN scope
# (its commands are checked all the same, with nothing recorded to a run). A thread that
# serves the call's tools (harness.subscription.tool_server) is given it explicitly (captured,
# carried). Approve everything belongs to one agent call, never to the process-wide registry
# proxy.
APPROVAL: ContextVar[dict | None] = ContextVar("haskap_terminal_approval", default=None)
# A scope with no run: its "scope" names it, its "run_dir" is None.
RUN, OUTSIDE_RUN = "run", "outside_run"


# The per-call proxy of one approval scope: one holder, made where the scope begins and stopped
# where it ends, shared by every context copied from the scope (the SDK readies an agent's tools
# and runs each tool call in copies of the call's context) and by every thread its scope is
# carried to. A proxy started in any of them is the scope's, so it is stopped with the scope and
# its pause is raised wherever the call's commands run. After the scope ends no proxy starts.
class CallProxies:
    def __init__(self) -> None:
        self.proxy: AllowListProxy | None = None
        self.closed = False
        self.lock = threading.Lock()

    # Stops the proxy and refuses any later one.
    def close(self) -> None:
        with self.lock:
            self.closed = True
            current, self.proxy = self.proxy, None
        if current is not None:
            current.stop()


_CALL_PROXY: ContextVar[CallProxies | None] = ContextVar("haskap_terminal_call_proxy",
                                                          default=None)


# Raised for a terminal command whose scope cannot be used: none is in effect, or the call it
# belongs to has ended. Never a reason to run the command unchecked.
class ScopeMissing(RuntimeError):
    pass


def approve_everything(run_dir, agent: str):
    """Sets this call's durable host-approval scope and restores it on exit."""
    return recording(run_dir, agent, approve_all=True)


def recording(run_dir, agent: str, *, approve_all: bool = False, config=None,
              assignment: str = ""):
    """Sets this call's network-recording scope and cleans up its proxy on exit. Without a
    run_dir the scope is the named OUTSIDE_RUN one: commands are checked, nothing is recorded,
    and what approve everything would ask is refused (there is no run to ask in)."""
    return _approval_scope(Path(run_dir) if run_dir else None, agent, approve_all=approve_all,
                           config=config, assignment=assignment)


@contextlib.contextmanager
def _approval_scope(run_dir, agent: str, *, approve_all: bool = True, config=None,
                    assignment: str = ""):
    token = APPROVAL.set({"scope": RUN if run_dir else OUTSIDE_RUN,
                          "run_dir": str(run_dir) if run_dir else None, "agent": agent,
                          "approve_all": approve_all, "config": config,
                          "assignment": assignment})
    proxies = CallProxies()
    held = _CALL_PROXY.set(proxies)
    try:
        yield
    finally:
        proxies.close()
        _CALL_PROXY.reset(held)
        APPROVAL.reset(token)


# Returns: The scope a terminal command is made in now.
# Errors: ScopeMissing when there is none, or when the call it belongs to has ended.
def command_scope() -> dict:
    scope = APPROVAL.get()
    if not scope:
        raise ScopeMissing(
            "Haskap internal error: this terminal command has no call scope, so Haskap's "
            "command check cannot be made. The command was not run.")
    proxies = _CALL_PROXY.get()
    if proxies is not None and proxies.closed:
        raise ScopeMissing(
            "Haskap internal error: the agent call this terminal belongs to has ended, so "
            "Haskap's command check cannot be made for it. The command was not run.")
    return scope


# The terminal state of one agent call, as one value: what its commands are checked and
# recorded against (APPROVAL and its proxy holder), its terminal mode (MODE) and the started
# application it may reach (TARGETS, SEALED). Taken where the call runs (captured) and set on a
# thread that serves the call's tools (carried), nothing else of the context with it.
@dataclass(frozen=True)
class CallScope:
    approval: dict | None
    proxies: CallProxies | None
    mode: str | None
    targets: tuple[str, ...]
    sealed: str


# Returns: This context's call scope.
def captured() -> CallScope:
    return CallScope(APPROVAL.get(), _CALL_PROXY.get(), MODE.get(), TARGETS.get(), SEALED.get())


# Sets scope (from captured) for the block and restores what was set before on exit. The proxy
# holder is the call's own: the block neither stops it nor makes another.
@contextlib.contextmanager
def carried(scope: CallScope):
    tokens = [(APPROVAL, APPROVAL.set(scope.approval)),
              (_CALL_PROXY, _CALL_PROXY.set(scope.proxies)),
              (MODE, MODE.set(scope.mode)), (TARGETS, TARGETS.set(scope.targets)),
              (SEALED, SEALED.set(scope.sealed))]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def _call_proxy() -> AllowListProxy | None:
    proxies = _CALL_PROXY.get()
    return proxies.proxy if proxies is not None else None


def raise_if_paused() -> None:
    current = _call_proxy()
    paused = getattr(current, "paused", None) if current is not None else None
    if paused is not None:
        current.paused = None
        raise paused


def observed_hosts() -> list[str]:
    current = _call_proxy()
    if current is None:
        return []
    with current._lock:
        return sorted({str(row["host"]) for row in current.requests if row.get("host")})


def _package_install(words: list[str]) -> bool:
    if not words:
        return False
    while words and (re.match(r"^[A-Za-z_]\w*=", words[0]) or words[0] in {"env", "command"}):
        words = words[1:]
    if not words:
        return False
    name = Path(words[0]).name
    rest = words[1:]
    if name.startswith("python") and rest[:2] == ["-m", "pip"]:
        name, rest = "pip", rest[2:]
    if name == "uv" and rest[:1] == ["pip"]:
        name, rest = "pip", rest[1:]
    return ((name.startswith("pip") and rest[:1] == ["install"])
            or (name == "npm" and rest[:1] in (["install"], ["i"]))
            or (name in {"pnpm", "yarn"} and rest[:1] in (["add"], ["install"])))


def require_command_approval(command: str) -> None:
    scope = APPROVAL.get()
    if not scope or not scope.get("approve_all"):
        return
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        words = list(lexer)
    except ValueError:
        return
    separators = {";", ";;", "&", "&&", "|", "||"}
    segments, current = [], []
    for word in words:
        if word in separators:
            segments.append(current)
            current = []
        else:
            current.append(word)
    segments.append(current)
    if not any(_package_install(segment) for segment in segments):
        return
    if not scope.get("run_dir"):
        # Approve everything asks the person in the run; a call of no run cannot ask.
        raise ScopeMissing("Approve everything asks before a package installation, and this "
                           "call belongs to no run that could ask. The command was not run.")
    from harness.record import interruptions

    interruptions.require_approval(
        Path(scope["run_dir"]), kind="install", key=command,
        agent=str(scope.get("agent") or "agent"),
        question="Approve this package installation command?",
        details={"command": command})


# Returns: the kept sealed target's id for this call's live terminal, or "" when there is none.
def sealed_id() -> str:
    return SEALED.get()


# Returns: The narrower of two modes. A None or unknown mode narrows nothing; when
#   neither is a known mode, REGISTRIES (no decision opens nothing).
def stricter(a: str | None, b: str | None) -> str:
    known = [m for m in (a, b) if m in _ORDER]
    return min(known, key=_ORDER.__getitem__) if known else REGISTRIES


# Decides the terminal network of role's call.
# Inputs: network is whether the calling agent has Network in commands (network_of);
#   profile is the agent profile the call runs as.
# Returns: NONE for documentation; else OPEN with network; without, NONE for an agent
#   that builds CAD models (cad_terminal) and REGISTRIES for any other. The run's web search
#   permissions and the agent's Web access never enter.
def decide(role: str, network: bool = False, profile: str | None = None) -> str:
    if role == "documentation":
        return NONE
    if app_terminal(profile):
        # Before the network check: an app-scoped agent never opens the internet,
        # whatever else it declares.
        return APP
    if network is True:
        return OPEN
    return NONE if cad_terminal(profile) else REGISTRIES


# Tells whether profile tests a running application (its capabilities name attack_app; no
# agent is offered it in this build): its terminal reaches only the copy of
# the application Haskap started, nothing else. False when the capabilities cannot be read.
def app_terminal(profile: str | None) -> bool:
    if not profile:
        return False
    from harness.catalog import custom, protocols

    try:
        caps = custom.capabilities_of(profile)
        if caps is None:
            caps = protocols.capabilities_of(profile)
        return "attack_app" in (caps or ())
    except Exception:  # noqa: BLE001 - unreadable capabilities: the other agents' mode
        return False


# Tells whether profile builds CAD models (its capabilities name cad_modeling: a custom
# agent's, or a built-in agent's by its protocol): its terminal has no package registry,
# so no other CAD package can be installed beside Haskap's pinned CAD library. False when
# the capabilities cannot be read.
def cad_terminal(profile: str | None) -> bool:
    if not profile:
        return False
    from harness.catalog import custom, protocols

    try:
        caps = custom.capabilities_of(profile)
        if caps is None:
            caps = protocols.capabilities_of(profile)
        return "cad_modeling" in (caps or ())
    except Exception:  # noqa: BLE001 - unreadable capabilities: the other agents' mode
        return False


# Returns: Whether profile (the agent profile a call runs as) has Network in commands: a
#   custom agent's, or one of Haskap's own agents in that format, by its capability
#   (harness.catalog.custom.capabilities_of, a run's snapshot first); a built-in profile's
#   only when kept (the run's kept search permissions,
#   harness.research.search_policy.Persisted.network, set at Start from its profile's own
#   setting) names it and network_refusal accepts it. False for any other profile, without a
#   kept record and when either cannot be read (fails closed).
def network_of(profile: str | None, kept=None) -> bool:
    if not profile:
        return False
    from harness.catalog import custom

    try:
        caps = custom.capabilities_of(profile)
        if caps is not None:
            return "network_commands" in caps
        return profile in (getattr(kept, "network", None) or ()) and not network_refusal(profile)
    except Exception:  # noqa: BLE001 - unreadable capabilities open nothing
        return False


# Returns: Why a built-in profile cannot have its own Network in commands setting, one
#   sentence; "" when it can: a built-in profile whose agent runs commands (its tools give Run
#   commands; a lead variant's and a helper's by their base), except Documentation, whose
#   terminal never has a network. A custom agent's is its capability, chosen in My agents.
def network_refusal(profile_id: str) -> str:
    from harness.catalog import custom, protocols
    from harness.runtime import agent_profiles as ap

    d = ap.BY_ID.get(profile_id) if isinstance(profile_id, str) else None
    if d is None:
        return f"There is no agent profile {profile_id!r}."
    if custom.ID_RE.match(profile_id) or profile_id in custom.BUILTIN_IDS:
        return (f"{d.name}'s Network in commands is one of its tools: duplicate it into My "
                "agents to change it." if profile_id in custom.BUILTIN_IDS else
                f"{d.name}'s Network in commands is one of its tools: change it in My agents.")
    if "documentation" in (profile_id, d.variant_of):
        return "Documentation's commands never have a network."
    if "run_commands" not in (protocols.capabilities_of(profile_id) or ()):
        return f"{d.name} runs no commands."
    return ""


# Returns: The mode role's terminal is built with: NONE for documentation, else MODE
#   when it holds a known mode, else REGISTRIES (a terminal built outside a decided call
#   gets no more than the package registries).
def mode_for(role: str) -> str:
    current = MODE.get()
    if role == "documentation":
        return NONE
    return current if current in _ORDER else REGISTRIES


# The note a call's record carries when no decided call set its registry-only terminal
# (started).
UNDECIDED = "registries only: no decided call set this terminal"


# Returns: Whether the terminal of a call now was built outside a decided call (MODE holds
#   no known mode).
def _undecided() -> bool:
    return MODE.get() not in _ORDER


# Builds the terminal fields a RoleStarted record carries.
# Inputs: role is a Role or its value; permissions is the helper's permission kind.
# Returns: {} for a role without a terminal (not in TERMINAL_ROLES, or a "reader"
#   helper); else terminal_network (mode_for), terminal_hosts and
#   terminal_private_hosts ("host:port", only for REGISTRIES, else empty lists) and
#   terminal_notes (NOTES for the mode, then UNDECIDED for a registry-only terminal that
#   no decided call set).
def started(role, permissions: str | None = None) -> dict:
    name = getattr(role, "value", role)
    if name not in TERMINAL_ROLES or (name == "helper" and permissions == "reader"):
        return {}
    mode = mode_for(name)
    registries = mode == REGISTRIES
    return {"terminal_network": mode,
            "terminal_hosts": hosts() if registries
            else sorted(TARGETS.get()) if mode == APP else [],
            "terminal_private_hosts": sorted(f"{h}:{p}" for h, p in private()) if registries
            else [],
            "terminal_notes": list(NOTES[mode]) + ([UNDECIDED] if registries
                                                    and _undecided() else [])}


# What each mode's record says besides (``RoleStarted.terminal_notes``).
NOTES = {OPEN: ["udp: allowed", "listen: loopback only"],
         REGISTRIES: ["udp: refused", "listen: loopback only", "tls: server name checked"],
         APP: ["udp: refused", "only the started application reachable", "no internet"],
         NONE: ["udp: refused", "no internet sockets"]}


# ------------------------------------------------------------------ the allow-list

# Port the public registries are reached on: HTTPS only. A configured index
# is reached on the port its URL names.
PUBLIC_PORT = 443
# The configured indexes the operator lets resolve to a private, loopback or other
# non-public address (a company mirror): host or host:port, separated by commas or
# spaces, read as HASKAP_PRIVATE_INDEXES. Recorded with each registry-only call
# (RoleStarted.terminal_private_hosts).
PRIVATE_ENV = "PRIVATE_INDEXES"
# What a host name is made of once in its ASCII form.
_NAME = re.compile(r"[a-z0-9._-]+")


# Normalizes a host to the form the allow-list holds.
# Returns: For a name: lower case, one trailing dot removed, ASCII (IDNA) form; None
#   when it is not a usable name or is an IPv4 address in any numeric form (_numeric).
#   For an address literal (brackets allowed): its canonical text only when raw is
#   already canonical; None for a non-canonical form, an IPv4-mapped IPv6 address or a
#   scoped IPv6 address. A literal therefore matches only an index configured by that
#   literal, never a name.
def normalize_host(raw: str) -> str | None:
    h = raw.strip()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    with contextlib.suppress(ValueError):
        ip = ipaddress.ip_address(h)
        if ip.version == 6 and (ip.ipv4_mapped or "%" in h):
            return None
        return str(ip) if str(ip) == h.lower() else None
    try:
        # The request line arrives decoded as Latin-1; a UTF-8 name is
        # recovered from it first.
        h = h.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    h = h.removesuffix(".")
    try:
        h = h.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None
    if not _NAME.fullmatch(h) or any(not label for label in h.split(".")):
        return None
    if _numeric(h):
        return None
    return h


# Whether host would be read as an IPv4 address: its last label is all digits or 0x
# hex (as browsers read a name ending in a number), or inet_aton accepts it (decimal,
# octal, hex and short forms).
def _numeric(host: str) -> bool:
    last = host.rsplit(".", 1)[-1]
    if last.isdigit() or (last.startswith("0x") and all(c in "0123456789abcdef"
                                                          for c in last[2:])):
        return True
    try:
        socket.inet_aton(host)
        return True
    except (OSError, ValueError):
        return False


# Returns: A URL's (normalize_host host, port), the port defaulting to 443 for https
#   and 80 for http; None for an unparsable URL, another scheme without a port, or a
#   host normalize_host rejects.
def _host_port(url: str) -> tuple[str, int] | None:
    try:
        u = urlsplit(url.strip())
        port = u.port or (443 if u.scheme == "https" else 80 if u.scheme == "http" else None)
    except ValueError:
        return None
    host = normalize_host(u.hostname) if u.hostname else None
    return (host, port) if host and port else None


# Returns: The (host, port) of the indexes this instance is configured with:
#   HASKAP_PYTHON_INDEX, HASKAP_PYTHON_EXTRA_INDEX (space separated),
#   HASKAP_NPM_UPSTREAM, and UV_DEFAULT_INDEX. Unusable URLs are left out.
# Inputs: env replaces os.environ for UV_DEFAULT_INDEX only; the HASKAP_ variables are
#   always read from os.environ (harness.paths.env).
def _configured(env: Mapping[str, str] | None = None) -> list[tuple[str, int]]:
    import os

    from harness.paths import env as haskap_env

    e = os.environ if env is None else env
    urls = [haskap_env("PYTHON_INDEX") or "", *(haskap_env("PYTHON_EXTRA_INDEX") or "").split(),
            haskap_env("NPM_UPSTREAM") or "", e.get("UV_DEFAULT_INDEX", "")]
    return [hp for hp in (_host_port(u) for u in urls if u) if hp]


# Returns: The (host, port) pairs a registry-only terminal reaches through the proxy:
#   PUBLIC plus the configured indexes.
def allowed(env: Mapping[str, str] | None = None) -> frozenset[tuple[str, int]]:
    return frozenset({*PUBLIC, *_configured(env)})


# Returns: The configured indexes (never a PUBLIC entry) named in
#   HASKAP_PRIVATE_INDEXES, by host or by host:port. The proxy skips the public-address
#   check for these. An item with more than one colon (an IPv6 literal with a port) is
#   taken whole as a host and normally matches nothing.
def private(env: Mapping[str, str] | None = None) -> frozenset[tuple[str, int]]:
    from harness.paths import env as haskap_env

    named = set()
    for item in (haskap_env(PRIVATE_ENV) or "").replace(",", " ").split():
        host, _, port = item.rpartition(":") if item.count(":") == 1 else (item, "", "")
        name = normalize_host(host)
        if name:
            named.add((name, int(port)) if port.isdigit() else name)
    return frozenset(hp for hp in _configured(env)
                     if hp not in PUBLIC and (hp in named or hp[0] in named))


# Returns: allowed() as sorted "host:port" strings.
def hosts() -> list[str]:
    return sorted(f"{h}:{p}" for h, p in allowed())


# Returns: Why the proxy may not connect to the IP address text (cloud metadata,
#   unspecified, loopback, link-local, multicast, CGNAT, reserved, private or otherwise
#   not global, including an IPv4 address in an IPv4-mapped, 6to4 or NAT64 form), or ""
#   when it is public. Text that is not an IP address is refused too. Delegates to
#   harness.research.fetch.address_refusal.
def address_refusal(address: str) -> str:
    from harness.providers.search.fetch import address_refusal as why

    return why(address)


# ------------------------------------------------------------------ the proxy

# Raised by AllowListProxy.connect when an allowed name resolves to a non-public
# address and the name is not in its private set.
class Refused(Exception):
    pass


# HTTP proxy on 127.0.0.1 (an ephemeral port) that forwards only to its allow-list
# and records every request in requests (method, target, forwarded, and why, address
# or error). Started in __init__ in a daemon thread; stop() ends it. Runs in the
# orchestrator, on the host's network.
# Enforcement:
# - The target is matched by normalized name and port against allow, never by an
#   address the client gives. An address literal matches only an entry with that
#   literal.
# - connect() resolves the name once, refuses it (403) when any resolved address is not
#   public unless the (host, port) is in private, and connects only to the addresses it
#   checked, so DNS rebinding between check and connect gains nothing.
# - CONNECT host:port: the upstream connection is opened, 200 is sent, then the
#   client's TLS ClientHello is read before anything is passed on. It must name the
#   tunnel's host once in SNI (or no name for an address-literal host) and carry no ECH
#   or ESNI extension; otherwise a TLS alert is sent, the upstream socket is closed
#   unused and the entry is marked not forwarded. After the ClientHello the tunnel is
#   relayed unchecked: the HTTP Host inside TLS is not visible.
# - Absolute http:// GET and HEAD: sent with the matched host as Host, hop-by-hop,
#   proxy and body-length headers dropped, no request body, and only the answer relayed
#   back. A redirect goes back to the client as is.
# - POST, PUT, DELETE, PATCH and OPTIONS are refused with 403 and recorded; any other
#   method gets BaseHTTPRequestHandler's 501 and is not recorded.
class AllowListProxy:

    # Starts the proxy.
    # Inputs: allow defaults to allowed(); private_ok defaults to private().
    # Side effects: Binds 127.0.0.1 on an ephemeral port and starts a daemon thread
    #   serving it; url is the proxy's http:// URL.
    def __init__(self, allow: frozenset[tuple[str, int]] | None = None,
                 private_ok: frozenset[tuple[str, int]] | None = None,
                 approval: dict | None = None, public: bool = False) -> None:
        self.allow = allow if allow is not None else allowed()
        self.private = private_ok if private_ok is not None else private()
        self.public = public
        self.approval = dict(approval) if approval else None
        self.run_id = str((self.approval or {}).get("run_dir") or "")
        self.paused = None
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        proxy = self

        # One client connection's request; HTTP/1.1, but every forwarded or refused
        # request closes the connection.
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            # Unbuffered: what the client sends after its request's head is
            # read off the connection itself (a tunnel's ClientHello), never
            # left behind in a buffer.
            rbufsize = 0

            # Silences BaseHTTPRequestHandler's per-request log to stderr.
            def log_message(self, *a):
                pass

            # Records the request as refused and answers 403 with a plain-text reason.
            # Side effects: Appends to proxy.requests; writes the response; closes the
            #   connection after it.
            def _refuse(self, target: str, why: str = "") -> None:
                proxy._note(self.command, target, False, why=why)
                rule = ("a public address this process may reach. It reaches public downloads "
                        "through Haskap's recording proxy only" if proxy.public else
                        "a package registry this process may reach. It reaches the package "
                        "registries only")
                body = (f"Haskap: {target} is not {rule}"
                        f"{f' ({why})' if why else ''}: see docs/reference/security.md, "
                        "\"Network by process\".\n").encode()
                self.send_response(403)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            # Opens the upstream connection for an allowed target.
            # Returns: The connected socket, or None after answering the client: 403
            #   when proxy.connect raises Refused, 502 on any other OSError.
            # Side effects: Records the request; a 502 is recorded as forwarded with
            #   its error. On success sets self.entry to the recorded entry.
            def _open(self, host: str, port: int, target: str) -> socket.socket | None:
                from harness.record import interruptions

                try:
                    up, address = proxy.connect(host, port)
                except Refused as exc:
                    self._refuse(target, str(exc))
                    return None
                except interruptions.PersonPaused as exc:
                    proxy.paused = exc
                    self._refuse(target, "approval is required; the run is paused for your decision")
                    return None
                except OSError as exc:
                    proxy._note(self.command, target, True, error=str(exc))
                    self.send_error(502)
                    self.close_connection = True
                    return None
                self.entry = proxy._note(self.command, target, True, address=address,
                                         host=host, port=port)
                return up

            # Handles CONNECT host:port: refuses a target not in allow, opens the
            # upstream, checks the ClientHello (read_client_hello, hello_refusal),
            # then relays both ways.
            # Returns: None.
            # Side effects: Network I/O; records the request; a ClientHello refusal
            #   sends a TLS access_denied alert, closes upstream without sending to it,
            #   and marks the entry not forwarded (_unforward).
            def do_CONNECT(self):
                host, _, port = self.path.rpartition(":")
                name = normalize_host(host) if port.isdigit() else None
                if name is None or not proxy.permits(name, int(port)):
                    return self._refuse(self.path)
                up = self._open(name, int(port), self.path)
                if up is None:
                    return None
                self.send_response(200, "Connection established")
                self.end_headers()
                self.close_connection = True
                # The tunnel carries TLS to the very name it was opened for:
                # the client's first message names its server (SNI) in the
                # clear, and nothing is passed on before it is read.
                hello, why = read_client_hello(self.connection)
                if not why:
                    why = hello_refusal(hello, name)
                if why:
                    proxy._unforward(self.entry, why)
                    with contextlib.suppress(OSError):
                        self.connection.sendall(_ALERT)
                    up.close()
                    return None
                self.entry["tls_server_name"] = name
                try:
                    up.sendall(hello.raw)
                except OSError:
                    up.close()
                    return None
                sent, received = _relay(self.connection, up, run_dir=proxy.run_id)
                proxy._finish(self.entry, sent=sent, received=received)
                return None

            # Handles an absolute http:// GET or HEAD to an allowed (host, port):
            # rebuilds the request head and relays only the answer back.
            # Returns: None.
            # Side effects: Network I/O; records the request. A target that is not an
            #   absolute http:// URL in allow gets 403.
            def _forward(self):
                hp = _host_port(self.path) if self.path.lower().startswith("http://") else None
                if hp is None or not proxy.permits(*hp):
                    return self._refuse(self.path)
                u = urlsplit(self.path)
                up = self._open(*hp, self.path)
                if up is None:
                    return None
                target = (u.path or "/") + ("?" + u.query if u.query else "")
                host = hp[0] if hp[1] == 80 else f"{hp[0]}:{hp[1]}"
                head = [f"{self.command} {target} HTTP/1.1", f"Host: {host}"]
                head += [f"{k}: {v}" for k, v in self.headers.items()
                         if k.lower() not in ("host", "proxy-connection", "proxy-authorization",
                                              "connection", "keep-alive", "content-length",
                                              "transfer-encoding", "upgrade")]
                head.append("Connection: close")
                self.close_connection = True
                try:
                    up.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
                except OSError:
                    up.close()
                    return None
                # The answer only: nothing more the client sends reaches it.
                received = _relay_back(up, self.connection, run_dir=proxy.run_id)
                proxy._finish(self.entry, received=received)
                return None

            do_GET = do_HEAD = _forward

            # Refuses POST, PUT, DELETE, PATCH and OPTIONS with 403.
            def do_POST(self):
                self._refuse(self.path)

            do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_POST

        import os
        import sys
        native_port = 0
        if sys.platform == "darwin" and os.environ.get("HASKAP_MACOS_OUTER_PROOF"):
            native_port = int(os.environ.get("HASKAP_NATIVE_REGISTRY_PROXY_PORT", "0"))
            if not 1 <= native_port <= 65535:
                raise ValueError("the native registry proxy has no exact listener grant")
        self.server = ThreadingHTTPServer(("127.0.0.1", native_port), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True,
                         name="haskap-terminal-registries").start()

    # Returns whether this proxy may consider a host, before its public-address check.
    def permits(self, host: str, port: int) -> bool:
        return self.public or (host, port) in self.allow

    # Connects to an allowed host and port at an address its single resolution gave.
    # Returns: (connected socket with a 30 s timeout, the address text connected to).
    #   The addresses are tried in resolution order.
    # Errors: Raises Refused when any resolved address is not public and (host, port)
    #   is not in private; OSError when the name does not resolve, resolves to no IPv4
    #   or IPv6 address, or no address accepts the connection (the last connect error).
    # Side effects: DNS lookup; network connection.
    def connect(self, host: str, port: int) -> tuple[socket.socket, str]:
        if self.approval and self.approval.get("approve_all"):
            from harness.record import interruptions

            if not self.approval.get("run_dir"):
                raise Refused("approval is required, and this call belongs to no run that "
                              "could ask")
            key = f"{host}:{port}"
            interruptions.require_approval(
                Path(self.approval["run_dir"]), kind="host", key=key,
                agent=str(self.approval.get("agent") or "agent"),
                question=f"Approve the first connection to {key} in this run?",
                details={"host": host, "port": port}, run_scope="key")
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError) as exc:
            raise OSError(f"{host} could not be resolved") from exc
        found = [(fam, addr) for fam, _t, _p, _c, addr in infos
                 if fam in (socket.AF_INET, socket.AF_INET6)]
        if not found:
            raise OSError(f"{host} resolved to no IP address")
        # Every address is checked before any is tried: one non-public answer
        # refuses the name.
        if (host, port) not in self.private:
            for _fam, addr in found:
                why = address_refusal(str(addr[0]))
                if why:
                    raise Refused(f"{host} resolves to {why}")
        last: OSError | None = None
        for fam, addr in found:
            s = socket.socket(fam, socket.SOCK_STREAM)
            s.settimeout(30)
            try:
                s.connect(addr)
                return s, str(addr[0])
            except OSError as exc:
                s.close()
                last = exc
        raise last or OSError(f"{host} could not be reached")

    # Appends one entry to requests (empty extras left out) under the lock.
    # Returns: The appended entry (the same dict, so it can be updated later).
    def _note(self, method: str, target: str, forwarded: bool, **more: str) -> dict:
        entry = {"method": method, "target": target, "forwarded": forwarded,
                 "started_at": time.time(), **{k: v for k, v in more.items() if v}}
        with self._lock:
            self.requests.append(entry)
        return entry

    # Marks a recorded entry as refused after all (a tunnel whose ClientHello was
    # refused), with why.
    def _unforward(self, entry: dict, why: str) -> None:
        with self._lock:
            entry.update(forwarded=False, why=why)

    # Records a connection once, without URL contents or credentials.
    def _finish(self, entry: dict, *, sent: int = 0, received: int = 0) -> None:
        with self._lock:
            if entry.get("recorded"):
                return
            entry["recorded"] = True
            entry.update(bytes_sent=sent, bytes_received=received, ended_at=time.time())
            row = {k: v for k, v in entry.items()
                   if k in {"method", "host", "port", "address", "tls_server_name", "forwarded",
                            "started_at", "ended_at", "bytes_sent", "bytes_received", "why", "error"}}
        if self.run_id and entry.get("host"):
            from harness.record import jsonl

            jsonl.append(Path(self.run_id) / "network.jsonl", {
                "event": "network_connection", "agent": (self.approval or {}).get("agent", ""),
                "url": "unknown" if entry.get("method") == "CONNECT" else "not intercepted",
                **row})

    # Stops serving and closes the listening socket. Tunnels already relaying in
    # their own threads are not interrupted.
    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        for entry in list(self.requests):
            self._finish(entry)


# ------------------------------------------------------------------ TLS server name

# A TLS alert (fatal, access_denied) for a tunnel refused after it opened.
_ALERT = b"\x15\x03\x03\x00\x02\x02\x31"
# Extensions that hide the server name: ECH (RFC 9849, 0xfe0d, and the drafts
# before it, 0xfe08-0xfe0c and 0xff02) and the older ESNI (0xffce); the whole
# 0xfe00-0xfe0f range is refused. A client with no ECH configuration may send ECH as
# "GREASE" (random), and is refused as well.
_HIDDEN_NAME = frozenset({*range(0xFE00, 0xFE10), 0xFF02, 0xFFCE})
_HELLO_MAX = 1 << 16


# A TLS ClientHello as read from the client: raw holds its records byte for byte (passed
# on unchanged), names the server_name host names, extensions every extension type in
# order.
class ClientHello:

    # Stores the three fields as given.
    def __init__(self, raw: bytes, names: list[bytes], extensions: list[int]) -> None:
        self.raw, self.names, self.extensions = raw, names, extensions


# Reads the client's first TLS handshake message off conn, across as many handshake
# records as it spans.
# Inputs: timeout is set on conn for every read.
# Returns: (ClientHello, "") or (None, the reason): a record that is not a TLS
#   handshake record, a record length outside 1..16384, a first message that is not a
#   ClientHello, a message over 64 KiB, a closed connection, a read error or timeout,
#   or a ClientHello that cannot be parsed.
# Side effects: Reads from conn and changes its timeout.
def read_client_hello(conn: socket.socket, timeout: float = 30) -> tuple[ClientHello | None, str]:
    raw, body = b"", b""
    conn.settimeout(timeout)
    try:
        while True:
            head = _read(conn, 5)
            if head[0] != 22 or head[1] != 3:
                return None, "not TLS: the tunnel carries TLS to a registry only"
            length = int.from_bytes(head[3:5], "big")
            if not 0 < length <= 1 << 14:
                return None, "not a TLS record"
            raw += head + _read(conn, length)
            body += raw[-length:]
            if len(body) >= 4:
                if body[0] != 1:
                    return None, "the first TLS message is not a ClientHello"
                need = 4 + int.from_bytes(body[1:4], "big")
                if need > _HELLO_MAX:
                    return None, "the ClientHello is too large"
                if len(body) >= need:
                    break
    except (OSError, IndexError):
        return None, "no TLS ClientHello arrived"
    try:
        names, extensions = _parse_hello(body[4:need])
    except (IndexError, ValueError):
        return None, "the ClientHello cannot be read"
    return ClientHello(raw, names, extensions), ""


# Returns: Exactly n bytes read from conn.
# Errors: Raises OSError("closed") when the peer closes first; through recv, OSError
#   and timeouts.
def _read(conn: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = conn.recv(n - len(out))
        if not chunk:
            raise OSError("closed")
        out += chunk
    return out


# Parses a ClientHello body (after the 4-byte handshake header).
# Returns: (host names of type host_name in the server_name extension, every
#   extension type in order); ([], []) for a ClientHello with no extensions block.
# Errors: Raises ValueError or IndexError for a malformed or truncated body.
def _parse_hello(m: bytes) -> tuple[list[bytes], list[int]]:
    at = 2 + 32                                         # version, random
    at += 1 + m[at]                                     # session id
    at += 2 + int.from_bytes(m[at:at + 2], "big")       # cipher suites
    at += 1 + m[at]                                     # compression
    if at == len(m):
        return [], []
    end = at + 2 + int.from_bytes(m[at:at + 2], "big")
    if end != len(m):
        raise ValueError("extensions")
    at += 2
    names: list[bytes] = []
    kinds: list[int] = []
    while at < end:
        kind, size = int.from_bytes(m[at:at + 2], "big"), int.from_bytes(m[at + 2:at + 4], "big")
        data = m[at + 4:at + 4 + size]
        if len(data) != size:
            raise ValueError("extension")
        at += 4 + size
        kinds.append(kind)
        if kind == 0 and data:
            listed = int.from_bytes(data[:2], "big")
            if listed != len(data) - 2:
                raise ValueError("server_name")
            i = 2
            while i < len(data):
                ntype, nlen = data[i], int.from_bytes(data[i + 1:i + 3], "big")
                name = data[i + 3:i + 3 + nlen]
                if len(name) != nlen:
                    raise ValueError("server_name")
                if ntype == 0:
                    names.append(name)
                i += 3 + nlen
    return names, kinds


# Decides whether the tunnel opened for host may carry this ClientHello.
# Inputs: host is the tunnel's normalized host.
# Returns: "" when the hello carries no _HIDDEN_NAME extension, at most one
#   server_name extension and name, and that name normalizes to host (or there is no
#   name and host is an address literal, as clients send no SNI for one); else the
#   reason it is refused.
def hello_refusal(hello: ClientHello, host: str) -> str:
    if any(k in _HIDDEN_NAME for k in hello.extensions):
        return "the TLS ClientHello hides its server name (encrypted ClientHello)"
    if hello.extensions.count(0) > 1 or len(hello.names) > 1:
        return "the TLS ClientHello names more than one server"
    if not hello.names:
        return "" if _is_literal(host) else "the TLS ClientHello names no server (SNI)"
    try:
        sni = normalize_host(hello.names[0].decode("ascii"))
    except UnicodeDecodeError:
        sni = None
    if sni != host:
        return f"the TLS server name is not {host}"
    return ""


# Whether host parses as an IP address.
def _is_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# Copies bytes both ways, with idle and total deadlines and a shared per-run byte ceiling.
# Returns (client-to-host, host-to-client) byte counts; closes b, never a.
def _relay(a: socket.socket, b: socket.socket, *, run_dir: str = "") -> tuple[int, int]:
    counts = [0, 0]
    try:
        a.settimeout(None)
        b.settimeout(None)
        socks = {a.fileno(): a, b.fileno(): b}
        poller = select.poll()
        for fd in socks:
            poller.register(fd, select.POLLIN)
        deadline = time.monotonic() + CONNECTION_SECONDS
        while time.monotonic() < deadline:
            ready = poller.poll(min(300_000, max(1, int((deadline - time.monotonic()) * 1000))))
            if not ready:
                break
            for fd, _ev in ready:
                s = socks[fd]
                data = s.recv(65536)
                if not data or not charge_bytes(run_dir, len(data)):
                    return tuple(counts)
                counts[0 if s is a else 1] += len(data)
                (b if s is a else a).sendall(data)
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            b.close()
    return tuple(counts)


# Copies up's answer to client under the same total deadline and run byte ceiling.
def _relay_back(up: socket.socket, client: socket.socket, *, run_dir: str = "") -> int:
    count = 0
    try:
        deadline = time.monotonic() + CONNECTION_SECONDS
        while time.monotonic() < deadline:
            up.settimeout(min(300, max(1, deadline - time.monotonic())))
            data = up.recv(65536)
            if not data or not charge_bytes(run_dir, len(data)):
                break
            count += len(data)
            client.sendall(data)
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            up.close()
    return count


_PROXY: AllowListProxy | None = None
_PROXY_LOCK = threading.Lock()


# Returns: This process's AllowListProxy, started on first use with allowed() and
#   private() as they are then; later environment changes do not reach it. Inside a call's
#   scope (or for an open terminal) the call's own proxy instead, kept in the scope's
#   CallProxies, so whichever copy of the call's context starts it, the scope stops it.
# Errors: ScopeMissing inside a scope that has ended (no proxy starts for it).
# Side effects: The first call binds a loopback port and starts the proxy thread.
def proxy(mode: str | None = None) -> AllowListProxy:
    global _PROXY
    approval = APPROVAL.get()
    public = (mode or MODE.get()) == OPEN
    if approval or public:
        proxies = _CALL_PROXY.get()
        if proxies is None:
            # An open terminal outside any scope: this context's own holder.
            proxies = CallProxies()
            _CALL_PROXY.set(proxies)
        with proxies.lock:
            if proxies.closed:
                raise ScopeMissing("the agent call this proxy was for has ended")
            current = proxies.proxy
            if current is None or current.approval != approval or current.public != public:
                if current is not None:
                    current.stop()
                current = AllowListProxy(approval=approval, public=public,
                                         private_ok=frozenset() if public else None)
                proxies.proxy = current
        return current
    with _PROXY_LOCK:
        if _PROXY is None:
            _PROXY = AllowListProxy()
        return _PROXY


# Returns: The configured indexes on this computer's loopback (a loopback address
#   literal, or localhost as both 127.0.0.1 and ::1), sorted, as "address:port" or
#   "[v6]:port". confine_net lets open and registry-only processes connect to them
#   directly, though they hold no listener there.
def loopback_indexes(env: Mapping[str, str] | None = None) -> list[str]:
    out = set()
    for host, port in _configured(env):
        for name in (("127.0.0.1", "::1") if host == "localhost" else (host,)):
            with contextlib.suppress(ValueError):
                ip = ipaddress.ip_address(name)
                if ip.is_loopback:
                    out.add(f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}")
    return sorted(out)


# Returns: HASKAP_CONFINE_NET for a terminal of mode: "none", "app=<targets>", or
#   "registries=<proxy URL>[|<loopback indexes>]". Open always uses the public proxy.
# Side effects: For REGISTRIES and OPEN, starts the appropriate per-call or shared proxy.
def confine_env(mode: str) -> str:
    if mode == NONE:
        return "none"
    if mode == APP:
        # Only the started application's endpoints; none means no started application,
        # so the terminal reaches nothing (fail closed).
        targets = [t for t in TARGETS.get() if t]
        return "app=" + ",".join(targets) if targets else "none"
    if mode == REGISTRIES:
        return "registries=" + proxy(mode).url
    if mode == OPEN:
        local = loopback_indexes()
        return "public=" + proxy(mode).url + ("|" + ",".join(local) if local else "")
    return "none"
