# harness/haskap_agents/gateway.py
# Purpose: Haskap's own agents (Haskap's planner, a group chat's guests) on a
#   connection that is not a plan: an API key, OpenRouter, a local model's server, or Kimi
#   Code reached by its membership key. The agent's host is a pinned, unmodified program of
#   the catalog as a client of Haskap's model proxy: the proxy holds the key, admits, prices
#   and records every request on the conversation's own spending ledger, applies the
#   provider's rules (a restricted connection is refused unsent), and translates a request
#   for a connection that does not speak the program's protocol to Chat Completions and back
#   (harness.entries.rehost), as it does for the catalog's entries.
#   * Codex (Apache-2.0, the catalog's codex entry) by default (``host_entry``): its
#     app-server, the ChatGPT plan's own runtime (harness.subscription.codex_runtime), with a
#     model provider whose base_url is the proxy (Codex's documented model_providers
#     settings, as the Codex adapter runs it for entries) and the grant token as its key. An
#     OpenAI key speaks its Responses API; OpenRouter, a local model's server and the Kimi
#     Platform are translated.
#   * Claude Code (proprietary: non-free, harness.entries.areas) only on an Anthropic key,
#     a declared exception (docs/guides/entries.md, "Free and non-free entries"): Anthropic's API
#     speaks only Messages, and the proxy translates to Chat Completions only, so Codex's
#     Responses requests have no way to it. Claude Code is its LLM-gateway client, the setup
#     Claude Code documents for gateways (ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN).
# Used by: harness.haskap_agents.hosting (open_session, refusal, host_entry), tests/haskap_agents.
#
# Why this route: each is the same session runtime a plan uses (one thread per
# conversation, Stop, the program's own tools off and checked off at every start, Haskap's MCP
# tools through the same bridge as the only tools, the same bubblewrap sandbox), so the agent
# behaves the same on every connection; only where its requests go changes. The connection's
# key never reaches it: its sandbox holds a grant token for this one conversation, and its only
# way out is one Unix socket relaying plain HTTP to the proxy (harness.entries.way_out.HostsGate
# with no hosts of its own: every CONNECT is refused). Neither has web search here. OpenCode,
# which speaks every provider natively, has no session runtime here, so using it would mean a
# third runtime to verify for the same job.
#
# Spending: the conversation's requests are billed to the connection's key, within a spending
# limit of its own (the planning stage's ceiling, config/pipeline.yaml budget.stage_usd.spec,
# or the larger one the person approved). It is kept with the conversation (``ledger.json`` in
# its place), so a restart, a new session or a guest's turn spends from the same limit.

from __future__ import annotations

import contextlib
import functools
import json
import re
import secrets
import shutil
import time
from pathlib import Path

from harness import providers
from harness.runtime import file_lock
from harness.subscription import classify, codex_runtime
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as crt

# What an opener is told it opens (hosting.open_session hands tests' openers the same call).
PROVIDER = "haskap-gateway"
# The catalog entries whose pinned programs host the agent (and hold the grant).
CODEX, CLAUDE_CODE = "codex", "claude-code"
# The declared exception: the connections whose agent runs on Claude Code (non-free), and why.
CLAUDE_CODE_ROUTES = {"anthropic": ("Anthropic's API speaks only its Messages API, and "
                                    "Haskap's proxy does not translate Codex's Responses "
                                    "requests to it")}
RUNTIME_NAMES = {CODEX: "Codex (through Haskap's proxy)",
                 CLAUDE_CODE: "Claude Code (through Haskap's proxy)"}
# Inside the sandbox: the forwarder's loopback port, which is its one way out.
PORT = cc.STANDIN_PORT
# The spending limit of a conversation when the configuration cannot be read.
DEFAULT_USD = 2.0
LEDGER = "ledger.json"
# The failure code a turn stopped at its spending limit carries (conversation._stop_of).
SPEND_CODE = "haskapPlanningSpend"


# Returns: The planning stage's spending ceiling (config/pipeline.yaml budget.stage_usd.spec),
#   the limit a conversation on an API key starts with; DEFAULT_USD when it cannot be read.
def planning_usd() -> float:
    path = Path(__file__).resolve().parents[2] / "config" / "pipeline.yaml"
    try:
        about = path.stat()
        return _planning_usd(path, about.st_mtime_ns, about.st_size)
    except Exception:  # noqa: BLE001 - an unreadable configuration gives the default
        return DEFAULT_USD


# Returns: planning_usd of the configuration ``path`` as it was written at ``_at`` with ``_size``
#   bytes: read once (an open chat on a key asks every few seconds).
@functools.lru_cache(maxsize=2)
def _planning_usd(path: Path, _at: int, _size: int) -> float:
    from harness.platform import native

    doc = native.yaml(path.read_text(encoding="utf-8"))
    usd = float(((doc.get("budget") or {}).get("stage_usd") or {}).get("spec") or 0)
    return usd if usd > 0 else DEFAULT_USD


# Returns: The catalog entry whose program hosts Haskap's agents on ``route``: Codex, or
#   Claude Code on a connection of the declared exception (CLAUDE_CODE_ROUTES).
def host_entry(route: str) -> str:
    return CLAUDE_CODE if route in CLAUDE_CODE_ROUTES else CODEX


# Returns: The name of the runtime that hosts Haskap's agents on ``route``, for people.
def runtime_name(route: str) -> str:
    return RUNTIME_NAMES[host_entry(route)]


# The path each host's requests are sent on: Codex's Responses API, Claude Code's Messages.
_PATHS = {CODEX: "/responses", CLAUDE_CODE: "/v1/messages"}
_PROTOCOL_NAMES = {CODEX: "OpenAI's Responses API", CLAUDE_CODE: "Anthropic Messages"}


# Returns: Whether requests on ``route`` are translated (its provider does not speak the
#   protocol its host sends).
def translated(route: str) -> bool:
    a = providers.adapter(route)
    return a is None or a.protocol_for(_PATHS[host_entry(route)]) is None


# Returns: Why ``route`` cannot host Haskap's agents through the proxy, or "": not a provider
#   Haskap has, restricted by the provider's rules for Haskap's own client, speaking neither
#   its host's protocol nor Chat Completions, or its host's pinned program not installed.
def refusal(route: str) -> str:
    a = providers.adapter(route)
    if a is None or not a.protocols:
        return f"{route} is not a model connection Haskap has"
    from harness.providers import route_policy

    why = route_policy.reason(route, "client")
    if why:
        return f"{a.name}: {why}"
    host = host_entry(route)
    name = "Codex" if host == CODEX else "Claude Code"
    if translated(route) and a.protocol_for("/chat/completions") is None:
        return (f"{a.name} speaks neither {_PROTOCOL_NAMES[host]} nor Chat Completions, so "
                f"{name} cannot be its client")
    if host == CODEX:
        from harness.runtime import toolchains
        from harness.subscription import native_codex

        if native_codex.enabled():
            # As CodexGatewayRuntime._jail refuses it, said before anything starts.
            return (f"Haskap's agents run on {a.name} through Codex and Haskap's proxy, which "
                    "is not ported to the Mac's native Codex runtime yet")
        try:
            found = toolchains.codex()
        except Exception:  # noqa: BLE001 - an unreadable installation is not one
            found = None
        if found is None:
            return (f"Haskap's agents run on {a.name} through Codex, and the pinned Codex is "
                    "not installed: run ./setup.sh install codex")
        return ""
    try:
        found = cc.installed()
    except Exception:  # noqa: BLE001 - an unreadable installation is not one
        found = None
    if found is None:
        return (f"Haskap's agents run on {a.name} through Claude Code, and Claude Code "
                f"{cc.pinned_version()} is not installed: run ./setup.sh install claude-code")
    return ""


# Returns: The Claude Code profile of one gateway session: its own directory (``home``), no
#   sign-in, its base URL the forwarder's port inside its sandbox, a confined network.
def profile(home: Path) -> cc.Profile:
    home = Path(home)
    return cc.Profile(route="claude-code-gateway", home_fn=lambda: home,
                      endpoint=f"http://127.0.0.1:{PORT}", confined_network=True)


# The pinned Claude Code as the gateway's client: the plan runtime's session, turn and
# boundary checks (claude_runtime.ClaudeRuntime), with no sign-in, the grant token as
# ANTHROPIC_AUTH_TOKEN in its process alone, every model slot pointed at the conversation's
# model, and its one way out the given socket (``net``).
class GatewayRuntime(crt.ClaudeRuntime):

    # Inputs: ``home`` its profile's directory; ``token`` the grant token; ``net`` {"socket"}
    #   the way out; the rest as ClaudeRuntime's.
    def __init__(self, *, home: Path, token: str, net: dict, model: str, **kw):
        super().__init__(profile=profile(home), credential=token, **kw)
        self.net = dict(net)
        self.model = model

    # Every request is billed to the connection's key within the conversation's limit, never
    # to a plan's usage credits.
    @property
    def credit_check(self) -> bool:
        return False

    # Checks what a session needs before any turn (Claude Code installed as pinned, its
    # directories, Haskap's MCP bridge) and records the session's boundary; sends nothing.
    # Returns: {"version"}.  Errors: crt.RuntimeUnavailable.
    def start(self) -> dict:
        found = cc.installed()
        if found is None:
            raise crt.RuntimeUnavailable(f"Claude Code {cc.pinned_version()} is not installed: "
                                         "run ./setup.sh install claude-code")
        if not self._credential or not self.net.get("socket"):
            raise crt.RuntimeUnavailable("the session has no grant or no way out, so Claude "
                                         "Code is not started")
        try:
            cc.refuse_outside_standins()
            cc.prepare(self.profile)
        except cc.Unavailable as exc:
            raise crt.RuntimeUnavailable(str(exc)) from exc
        bridge = cc.home(self.profile) / "mcp_bridge.py"
        if not bridge.is_file() or bridge.read_text(encoding="utf-8") != crt.BRIDGE.read_text(encoding="utf-8"):
            bridge.write_text(crt.BRIDGE.read_text(encoding="utf-8"), encoding="utf-8")
        self._bridge = bridge
        self.auth = {"auth_method": "haskap_grant", "subscription": "", "org": ""}
        self.boundary = {"runtime": self.profile.route, "cli_version": found["version"],
                         "sandbox": "bwrap", "writable": str(cc.home(self.profile)),
                         "sockets": [str(self.tools_socket)] if self.tools_socket else [],
                         "auth_method": "haskap_grant", "network": "haskap-proxy-only",
                         "endpoint": self.profile.endpoint, "search_tool": "",
                         "working_dir": str(cc.work_dir(self.profile)),
                         "working_dir_empty": True,
                         "mcp_command": ["python3", "-I", "mcp_bridge.py"]
                         if self.tools_socket else []}
        return {"version": found["version"]}

    # Haskap's MCP server entry, started with an empty environment: Claude Code gives a server
    # it starts its own whole environment, which here holds the grant token. Windows has no
    # ``env -i``: there the bridge replaces its environment itself at start.
    def _haskap_server(self, args: list[str]) -> dict:
        import sys

        if sys.platform == "win32":
            from harness.subscription import mcp_bridge

            return {crt.MCP_SERVER: {"type": "stdio", "command": cc.system_python(),
                                     "args": [*args[:2], mcp_bridge.FORGET, *args[2:]]}}
        return {crt.MCP_SERVER: {"type": "stdio", "command": "/usr/bin/env",
                                 "args": ["-i", cc.system_python(), *args]}}

    # One turn's command line and environment: Claude Code in its sandbox, its base URL the
    # forwarder's port (loopback never through the proxy variables), the grant token granted by
    # name to this process alone, every model slot on the conversation's model.
    # Returns: (argv, env).  Errors: cc.Unavailable.
    def _command(self, argv: list[str]) -> tuple[list[str], dict[str, str]]:
        from harness.runtime.run_env import subprocess_env

        sockets = [self.tools_socket] if self.tools_socket is not None else []
        slots = {k: self.model for k in ("ANTHROPIC_SMALL_FAST_MODEL",
                                         "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                         "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                         "ANTHROPIC_DEFAULT_OPUS_MODEL")}
        extra = {**crt.NO_FALLBACK, **crt.output_env(), **slots,
                 "NO_PROXY": "127.0.0.1,localhost"}
        env = subprocess_env(cc.env(self.profile, net=self.net, **extra), harness_tools=False,
                             grant={"ANTHROPIC_AUTH_TOKEN": self._credential})
        return cc.jail_argv(argv, sockets=sockets, profile=self.profile, net=self.net), env


# The pinned Codex as the gateway's client: the ChatGPT plan runtime's app-server session,
# turns and checks (codex_runtime.AppServer: its own tools off, approvals declined, no web
# search, Haskap's MCP bridge the only tools, an empty working directory), with a model
# provider of its own whose base_url is the forwarder's port and whose key is the grant token
# (in its process alone), and its sandbox's one way out the given socket (``net``): no network
# of its own (bubblewrap's --unshare-net), the forwarder to the gate the only route out.
class CodexGatewayRuntime(codex_runtime.AppServer):

    PROVIDER = "haskap_proxy"
    PROVIDER_NAME = "Haskap"

    # Inputs: ``home`` its home; ``token`` the grant token; ``net`` {"socket"} the way out;
    #   ``tools_socket`` Haskap's MCP tools.
    def __init__(self, *, home: Path, token: str, net: dict, tools_socket=None):
        home = Path(home)
        home.mkdir(parents=True, exist_ok=True)
        super().__init__(token=token, base_url=f"http://127.0.0.1:{PORT}", home=home,
                         workdir=codex_runtime.fresh_workdir(home), together=True,
                         tools_socket=Path(tools_socket) if tools_socket else None)
        self.net = dict(net)

    # Checks the grant and the way out, starts the app-server (codex_runtime.AppServer.start)
    # and records the session's boundary. Sends nothing.
    # Returns: The ``initialize`` answer.  Errors: codex_runtime.RuntimeUnavailable.
    def start(self) -> dict:
        if not self._token or not self.net.get("socket"):
            raise codex_runtime.RuntimeUnavailable("the session has no grant or no way out, "
                                                   "so Codex is not started")
        info = super().start()
        self.boundary.update(runtime="codex-gateway", cli_version=codex_runtime.version(),
                             auth_method="haskap_grant", network="haskap-proxy-only",
                             endpoint=self._base_url, provider=self.PROVIDER,
                             working_dir=str(self.workdir))
        return info

    # Returns: ``argv`` in its sandbox (codex_runtime.jail_argv's places) with no network of its
    #   own: its only way out is the forwarder on PORT to the gate's socket.
    # Errors: codex_runtime.RuntimeUnavailable without bubblewrap, or on a Mac's native runtime
    #   (whose sandbox has no such way out here).
    def _jail(self, argv: list[str], *, binary_dir: Path) -> list[str]:
        from harness.runtime import jail
        from harness.subscription import native_codex

        if native_codex.enabled():
            raise codex_runtime.RuntimeUnavailable(
                "Haskap's agents on a connection through Haskap's proxy are not ported to the "
                "Mac's native Codex runtime")
        mounts = [jail.ro(binary_dir), jail.rw(self.home)]
        if self.home not in self.workdir.parents:
            mounts.append(jail.rw(self.workdir))
        if self.tools_socket is not None:
            mounts.append(jail.rw(self.tools_socket))
        forward = jail.Forward(socket=Path(self.net["socket"]), forwarder=cc.FORWARD, port=PORT,
                               python=codex_runtime.system_python())
        return jail.argv(
            jail.JailSpec(chdir=self.workdir, mounts=tuple(mounts), forward=forward), argv,
            missing=codex_runtime.RuntimeUnavailable(
                "bubblewrap (bwrap) is not installed, so Codex cannot be kept in a sandbox of "
                "its own; not starting it"))


# Returns: The conversation's spending so far ({"usd", "limit"}) as kept in ``place``.
def spending(place: Path) -> dict:
    try:
        doc = json.loads((Path(place) / LEDGER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    return {"usd": float(doc.get("usd") or 0.0), "limit": float(doc.get("limit") or 0.0)}


# One session of one of Haskap's agents on a connection that is not a plan: the proxy, the
# grant, the way out and its host (Codex, or Claude Code on the declared exception), opened by
# ``open`` and ended by ``close``. The calls are a plan session's (``turn``, ``cut``, ``close``).
class GatewaySession:

    # Inputs: ``route`` and ``model`` the connection; ``instructions`` and ``tools_socket``
    #   the agent's; ``place`` the conversation's folder (the ledger, the proxy's record, and
    #   its host's directory for this agent: Codex's ``<place>/<agent>.codex``, Claude Code's
    #   ``<place>/<agent>``); ``limit`` the spending
    #   limit (USD); ``proxy`` a started proxy to use instead of Haskap's own (tests);
    #   ``agent`` its name in the records ("planner", "guest-critic").
    def __init__(self, *, route: str, model: str, instructions: str, tools_socket,
                 place: Path, limit: float, proxy=None, agent: str = "agent"):
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", agent):
            raise ValueError(f"{agent!r} is not an agent's name")
        self.route, self.model, self.instructions = route, model, instructions
        self.tools_socket = Path(tools_socket) if tools_socket else None
        self.place, self.limit, self.agent = Path(place), float(limit), agent
        # The catalog entry whose program hosts it on this connection (host_entry).
        self.host = host_entry(route)
        self._given_proxy = proxy
        self.proxy = self.gate = self.runtime = None
        self.ledger = None
        self.grant_id = ""
        self.thread_id = ""

    # Starts the proxy (with the ledger carrying what the conversation spent), mints the grant,
    # opens the way out and starts its host's session. Sends nothing.
    # Returns: self.  Errors: crt.RuntimeUnavailable, OSError; nothing is left running.
    def open(self) -> GatewaySession:
        from harness.entries import support, way_out
        from harness.record.budget import Ledger
        from harness.runtime import proxy as proxy_mod

        try:
            self.place.mkdir(parents=True, exist_ok=True)
            self.ledger = Ledger(run_usd_ceiling=self.limit)
            self.ledger.carry({"usd": spending(self.place)["usd"]})
            if self._given_proxy is not None:
                self.proxy = self._given_proxy
                self.proxy.state.ledger = self.ledger
            else:
                # The one sanctioned way a proxy with the credentials is started; its log is
                # the conversation's own (place/proxy.jsonl).
                self.proxy = proxy_mod.start_egress(runs_root=self.place.parent,
                                                    run_id=self.place.name, ledger=self.ledger)
            # A translated connection is marked as the proxy marks an entry's on OpenRouter;
            # never as a plan's kind, which would re-host it on that plan.
            kind = "openrouter" if support.connection_of(self.route) == "openrouter" \
                else "api_key"
            token, self.grant_id = self.proxy.state.mint(
                role=f"haskap:{self.agent}", entry_id=self.host, adapter=self.route,
                call_id=f"{self.agent}-{secrets.token_hex(4)}",
                rehost=kind if translated(self.route) else "")
            port = int(self.proxy.base_url.rsplit(":", 1)[1])
            self.gate = way_out.HostsGate((), relay_port=port)
            net = {"socket": self.gate.path, "ca": None}
            if self.host == CODEX:
                # Its own home beside Claude Code's, so neither reads the other's files.
                self.runtime = CodexGatewayRuntime(home=self.place / f"{self.agent}.codex",
                                                   token=token, net=net,
                                                   tools_socket=self.tools_socket)
            else:
                self.runtime = GatewayRuntime(home=self.place / self.agent, token=token, net=net,
                                              model=self.model, instructions=self.instructions,
                                              tools_socket=self.tools_socket)
            self.runtime.start()
            self.thread_id = self.runtime.start_thread(model=self.model,
                                                       instructions=self.instructions)["id"]
        except BaseException:
            self.close()
            raise
        return self

    # One turn on the session's thread, within the spending limit and ``max_requests``.
    # Returns: The turn's result as a plan session gives it (status, text, usage, requests,
    #   failure, thread_id, runtime), with "usd" (what the conversation has spent in all) and
    #   "limit"; a turn the spending limit stopped fails with SPEND_CODE.
    # ``on_text`` gets the reply so far as the host streams it, as on a plan: the same runtimes
    # read it (Codex's agent message deltas, Claude Code's partial messages); a host or a
    # translated provider that streams nothing never calls it, and the turn is as without it.
    def turn(self, *, text: str, images: list[str], output_schema: dict | None,
             effort: str | None = None, timeout: float = 5400, cancelled=lambda: False,
             max_requests: int | None = None, on_text=None, **_kw) -> dict:
        if self.runtime is None or not self.thread_id:
            return {"status": "failed", "failure": classify.Failure(
                classify.AMBIGUOUS, "no open session").view(), "requests": 0}
        refused_before = len(self.ledger.refusals)
        if self.ledger.spent() >= self.limit:
            return self._spent(0)
        inputs: list[dict] = [{"type": "text", "text": text}]
        staged = None
        if self.host == CODEX and images:
            # Codex's sandbox sees its own home only: each picture is copied there for the
            # turn (as a ChatGPT plan session does, harness.subscription.broker).
            staged = self.runtime.home / "inputs" / secrets.token_hex(8)
            staged.mkdir(parents=True)
            for k, p in enumerate(images):
                copy = staged / f"{k + 1}{Path(p).suffix or '.png'}"
                shutil.copyfile(p, copy)
                inputs.append({"type": "localImage", "path": str(copy)})
        else:
            inputs += [{"type": "localImage", "path": str(p)} for p in images or []]
        try:
            result = self.runtime.run_turn(self.thread_id, inputs, output_schema=output_schema,
                                           effort=None, timeout=timeout, cancelled=cancelled,
                                           max_requests=max_requests,
                                           **({"on_text": on_text} if on_text is not None
                                              else {}))
        finally:
            if staged is not None:
                file_lock.rmtree(staged, ignore_errors=True)
        self._keep()
        if result.status != "completed" and len(self.ledger.refusals) > refused_before:
            return self._spent(int(result.requests or 0))
        if self.host == CODEX:
            failure = (classify.classify(result.error, result.rate_limits)
                       if result.status != "completed" else None)
        else:
            failure = crt.failure_of(result, "claude-code")
        return {"status": result.status, "text": result.text, "usage": result.usage,
                "requests": result.requests, "request_usage": result.request_usage,
                "turn_id": result.turn_id, "thread_id": self.thread_id,
                "failure": failure.view() if failure else None,
                "context": dict(result.context or {}),
                "runtime": dict(self.runtime.boundary or {}),
                "usd": round(self.ledger.spent(), 6), "limit": self.limit}

    # Returns: The result of a turn the spending limit stopped (``requests`` sent before).
    def _spent(self, requests: int) -> dict:
        spent = self.ledger.spent()
        why = (f"this conversation spent ${spent:.2f} of its ${self.limit:.2f} spending limit "
               f"on {self._route_name()}")
        return {"status": "failed", "text": "", "usage": {}, "requests": requests,
                "failure": {"kind": "request_bound", "code": SPEND_CODE, "detail": why,
                            "usd": round(spent, 6), "limit": self.limit},
                "usd": round(spent, 6), "limit": self.limit}

    def _route_name(self) -> str:
        a = providers.adapter(self.route)
        return a.name if a is not None else self.route

    # Keeps what the conversation spent in its place (a write that fails keeps the last).
    def _keep(self) -> None:
        if self.ledger is None:
            return
        from harness.runtime import private_json

        with contextlib.suppress(OSError):
            private_json.write_json(self.place / LEDGER,
                                    {"usd": round(self.ledger.spent(), 6), "limit": self.limit,
                                     "at": round(time.time(), 3)})

    # Ends the running turn's host for good (the person's Stop that it missed, or a
    # connection turned off); no turn starts after this.
    def cut(self) -> None:
        if self.runtime is not None:
            self.runtime.cut()

    # Ends the session: its host, the way out, the grant and the proxy it started; keeps
    # what was spent. Never raises.
    def close(self) -> None:
        rt, gate, self.runtime, self.gate = self.runtime, self.gate, None, None
        if rt is not None:
            with contextlib.suppress(Exception):
                rt.close()
        if gate is not None:
            with contextlib.suppress(Exception):
                gate.close()
        self._keep()
        p, self.proxy = self.proxy, None
        if p is not None:
            with contextlib.suppress(Exception):
                if self.grant_id:
                    p.state.revoke(grant_id=self.grant_id)
            if self._given_proxy is None:
                with contextlib.suppress(Exception):
                    p.stop()


# Opens a gateway session of ``model`` on ``route`` for one of Haskap's agents.
# Returns: The open GatewaySession.  Errors: as GatewaySession.open.
def open_session(*, route: str, model: str, instructions: str, tools_socket, place: Path,
                 limit: float | None = None, proxy=None, agent: str = "agent"
                 ) -> GatewaySession:
    return GatewaySession(route=route, model=model, instructions=instructions,
                          tools_socket=tools_socket, place=place,
                          limit=planning_usd() if limit is None else limit, proxy=proxy,
                          agent=agent).open()
