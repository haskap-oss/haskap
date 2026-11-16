# harness/haskap_agents/gateway.py
# Purpose: Haskap's own agents (the Task Planner, the Designer, a group chat's guests) on a
#   connection that is not a plan: an API key, OpenRouter, or Kimi Code reached by its
#   membership key. The agent's host is the pinned, unmodified Claude Code (the catalog's
#   claude-code entry) as an LLM-gateway client of Haskap's model proxy, the setup Claude Code
#   documents for gateways (ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN): the proxy holds the
#   key, admits, prices and records every request on the conversation's own spending ledger,
#   applies the provider's rules (a restricted connection is refused unsent), and translates
#   Claude Code's Messages requests for a connection that speaks only Chat Completions
#   (OpenRouter, an OpenAI key), as it does for the Claude Code entry on OpenRouter.
# Used by: harness.haskap_agents.hosting (open_session, refusal), tests/haskap_agents.
#
# Why this route (ROADMAP M4): it is the same session runtime the plans use
# (harness.subscription.claude_runtime: one thread per conversation, Stop, the built-in tools
# off and checked off at every start, Haskap's MCP tools through the same bridge as the only
# tools, the same bubblewrap sandbox), so the agent behaves the same on every connection; only
# where its requests go changes. The connection's key never reaches it: its sandbox holds a
# grant token for this one conversation, and its only way out is one Unix socket relaying plain
# HTTP to the proxy (harness.entries.way_out.HostsGate with no hosts of its own: every CONNECT
# is refused). OpenCode, which speaks every provider natively, has no session runtime here, so
# using it would mean a second runtime to verify for the same job.
#
# Spending: the conversation's requests are billed to the connection's key, within a spending
# limit of its own (the planning stage's ceiling, config/pipeline.yaml budget.stage_usd.spec,
# or the larger one the person approved). It is kept with the conversation (``ledger.json`` in
# its place), so a restart, a new session or a guest's turn spends from the same limit.

from __future__ import annotations

import contextlib
import json
import re
import secrets
import time
from pathlib import Path

from harness import providers
from harness.subscription import classify
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as crt

# What an opener is told it opens (hosting.open_session hands tests' openers the same call).
PROVIDER = "haskap-gateway"
# The catalog entry whose pinned program hosts the agent (and holds the grant).
HOST_ENTRY = "claude-code"
RUNTIME_NAME = "Claude Code (through Haskap's proxy)"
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
    try:
        import yaml

        doc = yaml.safe_load((Path(__file__).resolve().parents[2] / "config"
                              / "pipeline.yaml").read_text(encoding="utf-8"))
        usd = float(((doc.get("budget") or {}).get("stage_usd") or {}).get("spec") or 0)
        return usd if usd > 0 else DEFAULT_USD
    except Exception:  # noqa: BLE001 - an unreadable configuration gives the default
        return DEFAULT_USD


# Returns: Whether requests on ``route`` are translated (its provider does not speak Anthropic
#   Messages, which Claude Code sends).
def translated(route: str) -> bool:
    a = providers.adapter(route)
    return a is None or a.protocol_for("/v1/messages") is None


# Returns: Why ``route`` cannot host Haskap's agents through the proxy, or "": not a provider
#   Haskap has, restricted by the provider's rules for Haskap's own client, speaking neither
#   protocol, or the pinned Claude Code not installed.
def refusal(route: str) -> str:
    a = providers.adapter(route)
    if a is None or not a.protocols:
        return f"{route} is not a model connection Haskap has"
    from harness.providers import route_policy

    why = route_policy.reason(route, "client")
    if why:
        return f"{a.name}: {why}"
    if translated(route) and a.protocol_for("/chat/completions") is None:
        return (f"{a.name} speaks neither Anthropic Messages nor Chat Completions, so Claude "
                "Code cannot be its client")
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
        if not bridge.is_file() or bridge.read_text() != crt.BRIDGE.read_text():
            bridge.write_text(crt.BRIDGE.read_text())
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
    # it starts its own whole environment, which here holds the grant token.
    def _haskap_server(self, args: list[str]) -> dict:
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


# Returns: The conversation's spending so far ({"usd", "limit"}) as kept in ``place``.
def spending(place: Path) -> dict:
    try:
        doc = json.loads((Path(place) / LEDGER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    return {"usd": float(doc.get("usd") or 0.0), "limit": float(doc.get("limit") or 0.0)}


# One session of one of Haskap's agents on a connection that is not a plan: the proxy, the
# grant, the way out and Claude Code, opened by ``open`` and ended by ``close``. The calls are
# a plan session's (``turn``, ``cut``, ``close``).
class GatewaySession:

    # Inputs: ``route`` and ``model`` the connection; ``instructions`` and ``tools_socket``
    #   the agent's; ``place`` the conversation's folder (the ledger, the proxy's record, and
    #   Claude Code's directory for this agent, ``<place>/<agent>``); ``limit`` the spending
    #   limit (USD); ``proxy`` a started proxy to use instead of Haskap's own (tests);
    #   ``agent`` its name in the records ("planner", "designer", "guest-critic").
    def __init__(self, *, route: str, model: str, instructions: str, tools_socket,
                 place: Path, limit: float, proxy=None, agent: str = "agent"):
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", agent):
            raise ValueError(f"{agent!r} is not an agent's name")
        self.route, self.model, self.instructions = route, model, instructions
        self.tools_socket = Path(tools_socket) if tools_socket else None
        self.place, self.limit, self.agent = Path(place), float(limit), agent
        self._given_proxy = proxy
        self.proxy = self.gate = self.runtime = None
        self.ledger = None
        self.grant_id = ""
        self.thread_id = ""

    # Starts the proxy (with the ledger carrying what the conversation spent), mints the grant,
    # opens the way out and starts Claude Code's session. Sends nothing.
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
            # A translated connection is marked as the proxy marks the Claude Code entry's on
            # OpenRouter; never as a plan's kind, which would re-host it on that plan.
            kind = "openrouter" if support.connection_of(self.route) == "openrouter" \
                else "api_key"
            token, self.grant_id = self.proxy.state.mint(
                role=f"haskap:{self.agent}", entry_id=HOST_ENTRY, adapter=self.route,
                call_id=f"{self.agent}-{secrets.token_hex(4)}",
                rehost=kind if translated(self.route) else "")
            port = int(self.proxy.base_url.rsplit(":", 1)[1])
            self.gate = way_out.HostsGate((), relay_port=port)
            self.runtime = GatewayRuntime(home=self.place / self.agent, token=token,
                                          net={"socket": self.gate.path, "ca": None},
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
    def turn(self, *, text: str, images: list[str], output_schema: dict | None,
             effort: str | None = None, timeout: float = 5400, cancelled=lambda: False,
             max_requests: int | None = None, **_kw) -> dict:
        if self.runtime is None or not self.thread_id:
            return {"status": "failed", "failure": classify.Failure(
                classify.AMBIGUOUS, "no open session").view(), "requests": 0}
        refused_before = len(self.ledger.refusals)
        if self.ledger.spent() >= self.limit:
            return self._spent(0)
        inputs: list[dict] = [{"type": "text", "text": text}]
        inputs += [{"type": "localImage", "path": str(p)} for p in images or []]
        result = self.runtime.run_turn(self.thread_id, inputs, output_schema=output_schema,
                                       effort=None, timeout=timeout, cancelled=cancelled,
                                       max_requests=max_requests)
        self._keep()
        if result.status != "completed" and len(self.ledger.refusals) > refused_before:
            return self._spent(int(result.requests or 0))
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

    # Ends the running turn's Claude Code for good (the person's Stop that it missed, or a
    # connection turned off); no turn starts after this.
    def cut(self) -> None:
        if self.runtime is not None:
            self.runtime.cut()

    # Ends the session: Claude Code, the way out, the grant and the proxy it started; keeps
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
