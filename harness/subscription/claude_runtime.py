# harness/subscription/claude_runtime.py
# Purpose: Runs a role's turns through the pinned Claude Code (``claude -p`` per turn) on the Claude subscription or the GLM Coding Plan.
# Used by: harness.subscription.broker (``ClaudeRuntime`` sessions, ``failure_of``), harness.providers.availability
#   (``credit_billed``).
# One ``claude -p`` process per turn, in Claude Code's own sandbox
# (``claude_code.jail_argv``), driven through its documented stream-json input and
# output (code.claude.com/docs/en/headless, /cli-reference). Every turn gets the same
# documented flags (``flags``), with its partial messages printed for a reply shown as it is
# written (``--include-partial-messages``): Haskap's tools only (``--tools ""`` removes the
# built-in tools, ``--disallowedTools Agent`` and
# ``CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS`` keep its delegation out,
# ``--strict-mcp-config`` connects Haskap's MCP server and no other, ``--permission-mode
# dontAsk`` with ``--allowedTools mcp__haskap__*`` approves only Haskap's tools; a
# session granted web search asks Haskap before each search through
# ``--permission-prompt-tool stdio``); no settings files, hooks, skills or project
# files; the role's instructions as the system prompt; a structured answer
# (``--json-schema``) where the role has a schema; and the turn's request bound as
# ``--max-turns``. Billing is checked, not assumed: before a Claude subscription
# session ``claude auth status`` must report a Claude sign-in with no API key, and each
# turn's ``system/init`` must report no API key source, Haskap's tools and no other
# server, or the turn is stopped and refused. The GLM Coding Plan profile
# (``claude_code.GLM_CODING``) gets the Z.ai key in the one process's environment
# (granted by name), and its sandbox's only way out is the allow-list gate
# (``zai_gate``). The session is Claude Code's own (``--session-id`` on the first turn,
# ``--resume`` after), kept in its configuration directory, so a paused role resumes
# its own conversation after a restart. A turn is ended by Claude Code's interrupt
# request, then SIGINT; only a turn that will not end is killed. What each printed line
# is and does to the turn, the ended turn's result and what a failed one was are Rust
# (harness/platform/shared/native/src/subscription/claude_runtime.rs).

from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import secrets
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from harness.catalog import capabilities
from harness.platform import native
from harness.runtime import run_control
from harness.runtime.run_env import subprocess_env
from harness.subscription import classify, draft_text
from harness.subscription import claude_code as cc
from harness.subscription.codex_runtime import (
    BRIDGE,
    RpcError,
    RuntimeUnavailable,
    TurnResult,
)

_RULES = native.part("claude_runtime")

PROVIDER = "claude-code"
MCP_SERVER = "haskap"
TOOL_PREFIX = f"mcp__{MCP_SERVER}__"
STOP_GRACE_SECONDS = 10
# How long, once Claude Code has exited, its output has to reach its end.
OUTPUT_AFTER_EXIT_SECONDS = 10
# Fable models: on a plan whose usage does not include them, Claude Code in
# non-interactive mode bills them to usage credits without asking
# (https://code.claude.com/docs/en/model-config). Anthropic includes them in the plan's
# usage on Max and Ultra and on Team and Enterprise premium seats ("Fable models are
# included as a standard part of your plan"); Pro and standard seats pay with usage
# credits (https://support.claude.com/en/articles/15424964, read 2026-11-18).
CREDIT_BILLED = ("fable",)
FABLE_INCLUDED = ("max", "ultra", "premium")


# The Claude plan's tier as Claude Code reported it ("" when not read yet).
def _claude_tier() -> str:
    try:
        from harness.providers import accounts
        return str(accounts.plan_tier("claude-code").get("name") or "")
    except Exception:  # noqa: BLE001 - an unreadable record names no plan
        return ""


# Whether ``model`` would be billed to usage credits without asking on the Claude plan of
# tier ``tier`` (read from the account when None): a Fable model on a plan whose usage does
# not include Fable, or on a plan not read yet. Max, Ultra and premium seats include it.
def credit_billed(model: str, tier: str | None = None) -> bool:
    if not any(m in (model or "").lower() for m in CREDIT_BILLED):
        return False
    t = (_claude_tier() if tier is None else tier).lower()
    return not any(w in t for w in FABLE_INCLUDED)


# The levels the pinned Claude Code's ``--effort`` takes (``claude --help``,
# 2.1.296: "low, medium, high, xhigh, max"; the capability registry's).
EFFORTS = capabilities.route("claude-code").effort_levels


# Web search, for a session granted it (harness.providers.search.routes), and nothing
# else of Claude Code's own: on the Claude subscription its built-in
# ``WebSearch`` (a server tool Anthropic runs inside a Messages request on the
# sign-in; it lists titles and URLs and fetches no page), with ``WebFetch``
# kept off (CLAUDE_CODE_DISABLE_WEB_FETCH: it would fetch from this computer
# outside Haskap's fetch rules) and the session's searches capped
# (CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION; https://code.claude.com/docs/en/
# tools-reference, read 2026-10-14). On the GLM Coding Plan, Z.ai's
# ``web-search-prime`` remote MCP server, which Z.ai documents for Claude Code
# on the plan (https://docs.z.ai/devpack/mcp/search-mcp-server); its key is
# Claude Code's own ``ANTHROPIC_AUTH_TOKEN``, named in the configuration as
# ``${ANTHROPIC_AUTH_TOKEN}`` for Claude Code to expand, never written out.
# Its tool is the name Z.ai's live server lists (``web_search_prime``; server
# mcp-web-search-prime 0.0.1, seen 2026-10-14); its page names it
# ``webSearchPrime`` (read 2026-12-15). Either is that one search and is allowed, so
# the server taking its page's name does not turn search off; any other tool is refused.
SEARCH_TOOL = "WebSearch"
GLM_SEARCH_SERVER = "web-search-prime"
GLM_SEARCH_TOOL = f"mcp__{GLM_SEARCH_SERVER}__web_search_prime"
GLM_SEARCH_TOOLS = (GLM_SEARCH_TOOL, f"mcp__{GLM_SEARCH_SERVER}__webSearchPrime")
GLM_SEARCH_PATH = "/api/mcp/web_search_prime/mcp"
NO_WEB_FETCH = {"CLAUDE_CODE_DISABLE_WEB_FETCH": "1"}
SEARCH_CAP_ENV = "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION"
# The variable the GLM plan's key is given to Claude Code under for its search
# server's header (the key's own name, ``glm_coding``'s): Claude Code expands
# ``${...}`` in ``--mcp-config`` from its own environment, where
# ``ANTHROPIC_AUTH_TOKEN`` is no longer readable by the time it connects
# (found with the pinned 2.1.296: it expanded to nothing).
GLM_SEARCH_KEY_ENV = "ZAI_CODING_API_KEY"
# Where a session granted search asks before each call of a tool it was not
# given up front (the search tool): Haskap, over the turn's stream-json
# control channel, as Claude Code's Agent SDK does for its ``canUseTool``.
PERMISSION_PROMPT = "stdio"
# Instructions longer than this many bytes are given in a file: Linux takes at most 128 KiB in one
# argument, and Windows 32,767 characters in the whole command line.
MAX_ARGUMENT = 8_000 if sys.platform == "win32" else 100_000


# The failure a ``WebSearch`` result of Claude Code 2.1.296 reports in place of
# results, or "": a structured result with no links that holds Anthropic's "Web search
# error: <code>", or Claude Code's own "Web search was not performed" refusal.
def search_error(structured) -> str:
    return _RULES.search_error(structured)


# The ``web-search-prime`` entry of ``--mcp-config`` for the plan's host; its
# Authorization header names the key's variable, which Claude Code expands.
def glm_search_server(endpoint: str) -> dict:
    from urllib.parse import urlsplit

    host = urlsplit(endpoint).hostname or ""
    return {"type": "http", "url": f"https://{host}{GLM_SEARCH_PATH}",
            "headers": {"Authorization": "Bearer ${" + GLM_SEARCH_KEY_ENV + "}"}}


# The command line of one turn, after ``claude``.
# Inputs: ``debug_file`` is Claude Code's debug log (the only place it prints a refused
#   request's body, ``refused_body``); ``effort`` the role's reasoning setting (only a
#   level in ``EFFORTS``); ``search`` the one search tool the session was granted
#   (``SEARCH_TOOL`` or ``GLM_SEARCH_TOOL``, whose server is in ``mcp``), "" for none.
#   A search tool is not approved up front: Claude Code asks Haskap before each call
#   (``ClaudeRuntime._permission``); without one nothing asks (``dontAsk``);
#   ``instructions_file`` a file that holds the instructions, for ones too long for an argument.
# Returns: The argument list.
def flags(*, model: str, instructions: str, mcp: dict | None, session: str, resume: bool,
          output_schema: dict | None, max_requests: int | None,
          debug_file: Path | None = None, effort: str | None = None,
          search: str = "", instructions_file: Path | None = None) -> list[str]:
    builtin = SEARCH_TOOL if search == SEARCH_TOOL else ""
    gated = search in (SEARCH_TOOL, GLM_SEARCH_TOOL)
    # ``--include-partial-messages`` (documented: only with --print and
    # --output-format=stream-json) adds Claude Code's partial messages to what it prints, so a
    # reply can be shown as it is written (``ClaudeRuntime._partial``). It changes what Claude
    # Code prints, nothing of what it sends.
    args = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages",
            "--model", model,
            *(("--system-prompt-file", str(instructions_file)) if instructions_file is not None else
              ("--system-prompt", instructions or "Follow the instructions in the message.")),
            "--tools", builtin, "--disallowedTools", "Agent",
            "--setting-sources", "", "--settings", json.dumps({"disableAllHooks": True}),
            "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": mcp or {}}),
            *(("--permission-mode", "default", "--permission-prompt-tool", PERMISSION_PROMPT)
              if gated else ("--permission-mode", "dontAsk")),
            "--allowedTools", TOOL_PREFIX + "*",
            "--disable-slash-commands", "--no-chrome"]
    args += ["--resume", session] if resume else ["--session-id", session]
    if output_schema:
        args += ["--json-schema", json.dumps(output_schema, separators=(",", ":"))]
    if max_requests is not None:
        args += ["--max-turns", str(max(1, int(max_requests)))]
    if debug_file is not None:
        args += ["--debug-file", str(debug_file)]
    if effort in EFFORTS:
        args += ["--effort", effort]
    return args


# The last refusal Claude Code logged, as ``"<status> <body>"``, or "". Claude Code's
# result drops the body's ``code``, which is where Z.ai says what the refusal was; its
# debug log keeps the body. Only the last ``tail`` bytes are read.
def refused_body(path: Path, tail: int = 262144) -> str:
    return _RULES.refused_body(path, tail)


# Claude Code's transcript of ``session`` in the profile's configuration directory, or
# None.
def session_file(session: str, profile: cc.Profile = cc.CLAUDE) -> Path | None:
    found = sorted(cc.config_dir(profile).glob(f"projects/*/{session}.jsonl"))
    return found[0] if found else None


# What Z.ai documents for Claude Code on the GLM Coding Plan
# (https://docs.z.ai/devpack/tool/claude, /devpack/latest-model): every model
# slot Claude Code maps (opus, sonnet, haiku) points at the one GLM model the
# role was given, the ``[1m]`` suffix and the compaction window turn on the
# 1M-token context where the model has one, and a long request timeout
# (reasoning at maximum effort is slow). Retries are bounded here, not left at
# Claude Code's default of ten: Haskap assumes a refused request uses no
# quota, and a limit that persists is for Haskap's own bounded retry and
# pause to handle.
GLM_TIMEOUT_MS = "3000000"
GLM_MAX_RETRIES = "2"
# And no pre-release Anthropic betas on the plan: Claude Code documents
# CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS as stripping pre-release ``anthropic-beta``
# headers, their body fields and beta tool-schema fields such as ``defer_loading``
# (https://code.claude.com/docs/en/env-vars, read 2026-11-18). Without it, 2.1.328
# (seen then; not re-run on 2.1.332) answers a 400 by re-sending without its newer betas
# one at a time, outside
# CLAUDE_CODE_MAX_RETRIES: an unknown model (Z.ai's 1211) was asked six times, past
# Haskap's bound of two. Z.ai's endpoint is not Anthropic's and takes none of them;
# with it set the request carries only claude-code, interleaved-thinking and effort,
# reasoning stays on, and Claude Code adds no tool of its own (claude_placeholder).
NO_BETAS_ENV = "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS"
# Every Haskap-launched Claude Code (the Claude subscription too): Claude Code
# documents CLAUDE_CODE_MAX_RETRIES ("Number of retry attempts", default 10,
# "Lower it to surface failures faster in scripts":
# https://code.claude.com/docs/en/errors#tune-retry-behavior, read 2026-10-10;
# Claude Code 2.1.285 reads it). At ten, a stream that keeps breaking is
# re-sent for minutes, each on the plan's usage; bounded here, the turn fails
# soon and Haskap's own bounded retry and pause handle what persists.
MAX_RETRIES = "2"
# And no non-streamed re-send after the stream retries run out: Claude Code
# documents CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK as "useful when a proxy
# or gateway causes the fallback to produce duplicate tool execution"
# (https://code.claude.com/docs/en/env-vars, read 2026-10-10; Claude Code
# 2.1.285 reads it). A broken stream fails the turn, so Haskap's own resume,
# which never repeats a finished tool call, handles it.
#
# And its stream watchdog on, whatever a remote flag says: a stream that sends
# nothing for its idle bound (180 s from Anthropic, whose stream sends pings) is
# aborted instead of waiting on a silent provider (harness.subscription.
# idle_bound: Haskap's own bound covers Codex and the Kimi Code CLI, not Claude
# Code, which prints nothing while the model thinks). The pinned 2.1.296 reads
# CLAUDE_ENABLE_BYTE_WATCHDOG first and only otherwise its remote flag
# ``tengu_stream_watchdog_default_on``; the watchdog then ends the turn with
# its API-error notice ("Stream idle timeout ...", no HTTP status), or, when
# the answer's content had all arrived, with its cut-response notice
# (tests/subscriptions/test_claude_watchdog.py).
WATCHDOG_ENV = "CLAUDE_ENABLE_BYTE_WATCHDOG"
NO_FALLBACK = {"CLAUDE_CODE_MAX_RETRIES": MAX_RETRIES,
               "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
               WATCHDOG_ENV: "1"}
# The configured output bound (``HASKAP_MAX_OUTPUT_TOKENS``), given to Claude Code as
# the variable it documents: CLAUDE_CODE_MAX_OUTPUT_TOKENS "Set the maximum number of
# output tokens for most requests" (https://code.claude.com/docs/en/env-vars, read
# 2026-10-11; Claude Code 2.1.285 reads it). "Most": requests Claude Code makes for
# itself (its background jobs) may not take it.
MAX_OUTPUT_ENV = "CLAUDE_CODE_MAX_OUTPUT_TOKENS"


# ``CLAUDE_CODE_MAX_OUTPUT_TOKENS`` set to the configured output bound
# (``prices.owner_output_bound``), or {} when none is set.
def output_env() -> dict[str, str]:
    from harness.record.prices import owner_output_bound

    bound = owner_output_bound()
    return {MAX_OUTPUT_ENV: str(bound)} if bound is not None else {}


# The model name Claude Code is given for a GLM Coding Plan role: the plan's model id
# with the registry's larger-window suffix (Z.ai's ``[1m]``) when the call's context
# strategy asks for it; without a strategy, as the registry records it.
def glm_model_name(model: str, context=None) -> str:
    if context is not None:
        return f"{model}{context.large_window}"
    from harness.catalog import capabilities

    c = capabilities.capability("glm-coding", model)
    return f"{model}{c.large_window}" if c is not None and c.large_window else model


# The context window a GLM Coding Plan model has through Claude Code with its larger
# window asked for (the registry's), or None.
def glm_window(model: str) -> int | None:
    from harness.catalog import capabilities

    c = capabilities.capability("glm-coding", model)
    return c.context if c is not None and c.large_window else None


# The non-secret environment Z.ai documents for Claude Code for one role's model: all
# model slots mapped to it, a long request timeout, bounded retries, no non-streamed
# fallback, no pre-release betas (``NO_BETAS_ENV``), and the compaction settings of the call's strategy (else the registry's
# window). The key is granted separately, to the process alone.
def glm_env(model: str, context=None) -> dict[str, str]:
    name = glm_model_name(model, context)
    out = {f"ANTHROPIC_DEFAULT_{slot}_MODEL": name for slot in ("OPUS", "SONNET", "HAIKU")}
    out["API_TIMEOUT_MS"] = GLM_TIMEOUT_MS
    out["CLAUDE_CODE_MAX_RETRIES"] = GLM_MAX_RETRIES
    out["CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK"] = "1"
    out[NO_BETAS_ENV] = "1"
    if context is not None:
        out.update(context.settings)
    elif (window := glm_window(model)) is not None:
        out["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(window)
    return out


# Checks that Claude Code is signed in with a Claude subscription and no API key in
# use.
# Returns: The evidence kept for the session: auth method, subscription, organisation
#   hash.
# Errors: RuntimeUnavailable otherwise; cc.Unavailable through ``auth_status``.
def check_signed_in() -> dict:
    st = cc.auth_status()
    if not st.get("loggedIn"):
        raise RuntimeUnavailable("Claude Code is not signed in: choose Sign in with Claude")
    if st.get("authMethod") != cc.SUBSCRIPTION_METHOD or st.get("apiKeySource"):
        raise RuntimeUnavailable(
            f"Claude Code would use {st.get('apiKeySource') or st.get('authMethod')}, not the "
            "Claude subscription; nothing was sent")
    from harness.subscription.claude_signin import org_hash

    return {"auth_method": st.get("authMethod"), "subscription": st.get("subscriptionType") or "",
            "org": org_hash(str(st.get("orgId") or "")) if st.get("orgId") else ""}


# Claude Code sessions for one role: ``start``, sessions and turns, ``close``; the
# same calls as ``codex_runtime.AppServer``. Each turn is its own process. Holds the
# profile, the GLM key in memory only, the allow-list gate, the session id, the
# session's search allowance across turns, the boundary record and the
# ``on_item``/``on_started`` callbacks. ``cut`` makes it unable to start a turn again.
class ClaudeRuntime:
    # Sets up the runtime; nothing starts until ``start``.
    # Inputs: ``credential`` is the GLM Coding Plan's key (held in memory only, never
    #   written); ``stop_on_credits`` stops a turn once Claude reports usage credits in
    #   use; ``workspace`` is the path the session's empty working directory takes;
    #   ``search``, ``search_cap``, ``search_budget`` the session's web search grant;
    #   ``context`` the call's context strategy.
    def __init__(self, *, instructions: str, tools_socket: Path | None = None, on_item=None,
                 stop_on_credits: bool = True, profile: cc.Profile = cc.CLAUDE,
                 credential: str = "", workspace: Path | None = None, search: bool = False,
                 search_cap: int | None = None, search_budget=None, context=None):
        self.profile = profile
        # How the conversation is kept inside the model's window
        # (harness.runtime.context_strategy.Strategy; None: Claude Code's own
        # defaults): the documented settings each turn's process is given.
        self.context = context
        # Web search granted to this session (``flags``): the one tool it may
        # be offered and run beside Haskap's, and how many searches it may make.
        self.search = bool(search)
        self.search_cap = search_cap
        # The searches the session may start, counted across its turns (each
        # turn is a process of its own, and Claude Code's cap is per turn):
        # each turn's cap is what is left, a turn with none left is offered
        # no search tool, and each search is asked about before it runs and
        # refused past it (``_permission``), on the GLM plan's search server
        # too, which Claude Code does not cap. ``search_budget``: the run's
        # searches left, shared with its other sessions
        # (``harness.subscription.search_cap``).
        from harness.subscription import search_cap as _cap

        self.allowance = _cap.Allowance(search_cap if search else None,
                                        search_budget if search else None)
        # The search tool this turn was offered (None: between turns).
        self._turn_tool: str | None = None
        # Where the role's tools work: the session runs in an empty directory
        # at that path, so the environment Claude Code tells the model names
        # the repository, not a private directory (``cc.placeholder_dir``).
        self.workspace = workspace
        # The GLM Coding Plan's Z.ai key. Held here and given to the Claude
        # Code process's environment only; never written, logged or recorded.
        self._credential = credential
        self.gate = None
        self.net: dict | None = None
        # True when the GLM session runs under the Mac's Seatbelt Z.ai gate
        # (``glm_macos``) instead of the Linux bubblewrap sandbox.
        self.mac_glm = False
        self.instructions = instructions
        self.tools_socket, self.on_item = tools_socket, on_item
        # Called with each tool call as the model asks for it, before its result.
        self.on_started = None
        self.stop_on_credits = stop_on_credits
        self.proc: subprocess.Popen | None = None
        self.model = ""
        self.session = ""
        self.resumable = False
        self.stderr_tail: list[str] = []
        self.declined: list[str] = []
        self.mcp_servers: dict[str, str] = {}
        self.boundary: dict = {}
        self.auth: dict = {}
        self.inits: list[dict] = []
        self._wlock = threading.Lock()
        # Turned off (``cut``): the process is killed and no other starts.
        self._cut = False
        self._plock = threading.Lock()

    # The connection was turned off: kills the running Claude Code process tree (its
    # forwarder too) and returns once none is left; no turn starts after this. A request
    # already sent is not recalled.
    def cut(self) -> None:
        from harness.runtime import switchgate

        with self._plock:
            self._cut = True
            p = self.proc
        if p is not None:
            switchgate.kill_tree(p)

    # After ``cut`` on a Disconnect: drops the GLM key held for the process and closes the
    # allow-list gate. The Claude sign-in is removed by Claude Code's own sign-out.
    def purge(self) -> None:
        self._credential = ""
        g, self.gate = self.gate, None
        if g is not None:
            g.close()

    # ---- process

    # Whether this is the GLM Coding Plan profile.
    @property
    def glm(self) -> bool:
        return self.profile.route == "glm-coding"

    # Whether a model Claude Code bills to usage credits is refused before a turn starts: on
    # the Claude subscription only (harness.haskap_agents.gateway, on Haskap's model proxy,
    # turns it off: there every request is billed to the connection's key, within its limit).
    @property
    def credit_check(self) -> bool:
        return not self.glm

    # The search tool this session (this turn, during one) may be offered and run, or "".
    @property
    def search_tool(self) -> str:
        from harness.subscription import native_claude
        if native_claude.enabled():
            return ""  # Native provider search needs its own verified approval gate.
        if not self.search:
            return ""
        if self._turn_tool is not None:
            return self._turn_tool
        return GLM_SEARCH_TOOL if self.glm else SEARCH_TOOL

    # The search variables of a Claude subscription turn granted search: web fetch off and
    # Claude Code's per-turn search cap at what the session has left ({} otherwise).
    def _search_env(self) -> dict[str, str]:
        if not self.search or self.glm:
            return {}
        # Claude Code's cap is per turn ("0" is no cap at all): this turn's
        # is what the session has left (a turn with none left has no tool).
        left = self.allowance.left()
        cap = {SEARCH_CAP_ENV: str(max(1, left))} if left is not None else {}
        return {**NO_WEB_FETCH, **cap}

    # Checks what a session needs before any turn: Claude Code installed, stand-ins where
    # required, the Claude sign-in (or for GLM the key and the allow-list gate,
    # ``_glm_start``). Writes the MCP bridge into Claude Code's directory and records the
    # session's ``boundary``. Sends no model request.
    # Returns: {"version"}.
    # Errors: RuntimeUnavailable.
    def start(self) -> dict:
        found = cc.installed()
        if found is None:
            raise RuntimeUnavailable(f"Claude Code {cc.pinned_version()} is not installed: run "
                                     "./setup.sh install claude-code")
        try:
            cc.refuse_outside_standins()
            cc.prepare(self.profile)
            if self.glm:
                self.auth = self._glm_start()
            else:
                self.auth = check_signed_in()
        except cc.Unavailable as exc:
            raise RuntimeUnavailable(str(exc)) from exc
        bridge = cc.home(self.profile) / "mcp_bridge.py"
        if not bridge.is_file() or bridge.read_text(encoding="utf-8") != BRIDGE.read_text(encoding="utf-8"):
            bridge.write_text(BRIDGE.read_text(encoding="utf-8"), encoding="utf-8")
        self._bridge = bridge
        if self.mac_glm:
            from harness.subscription import glm_macos
            glm_macos.prepare(self.profile)
        self.boundary = {"runtime": self.profile.route, "cli_version": found["version"],
                         "sandbox": "bwrap", "writable": str(cc.home(self.profile)),
                         "sockets": [str(self.tools_socket)] if self.tools_socket else [],
                         "standin": cc.standin() is not None,
                         "auth_method": self.auth.get("auth_method"),
                         "account": self.auth.get("org", ""),
                         "subscription": self.auth.get("subscription", ""),
                         "mcp_command": ["python3", "-I", "mcp_bridge.py"] if self.tools_socket else []}
        from harness.subscription import native_claude
        if self.mac_glm:
            # The GLM plan's key is Haskap's, granted to the one process; the CLI
            # runs under a Seatbelt policy whose only network is the Z.ai gate.
            self.boundary.update(sandbox="seatbelt", credential_owner="haskap-glm-key",
                                 native_tools=False, gate=self.gate.url,
                                 executable_sha256=cc.toolchains.file_sha256(Path(found["binary"])))
        elif native_claude.enabled():
            self.boundary.update(sandbox="native-model-runtime", credential_owner="official-cli-keychain",
                                 native_tools=False, writable=None,
                                 executable_sha256=cc.toolchains.file_sha256(Path(found["binary"])))
        # The one search tool it may use beside Haskap's ("" for none).
        self.boundary["search_tool"] = self.search_tool
        # The directory the model is told it works in (an empty one at that path).
        shown = self._shown()
        self.boundary["working_dir"] = str(shown or cc.work_dir(self.profile))
        self.boundary["working_dir_empty"] = True
        # The configured output bound as given to Claude Code (None: not set).
        self.boundary["max_output_tokens"] = int(output_env().get(MAX_OUTPUT_ENV) or 0) or None
        # How it keeps the conversation inside the window: the call's context
        # strategy, its documented settings (none: Claude Code compacts near
        # the model's own window).
        if self.context is not None:
            self.boundary["context"] = {"behaviour": self.context.behaviour,
                                        "working": self.context.working,
                                        "settings": dict(self.context.settings)}
        if self.glm:
            self.boundary.update(
                endpoint=self.profile.endpoint, network="allow-list",
                allowed_hosts=list(self.profile.allowed_hosts),
                anthropic_credential_in_use=False,
                config_dir=str(cc.config_dir(self.profile)))
        return {"version": found["version"]}

    # What the GLM Coding Plan needs before a turn: the plan's key, and the sandbox's one
    # way out (an allow-list gate for Z.ai's host that admits only while the connection is
    # on, or a local-only instance's stand-in). On a Mac with native workflows the gate is
    # ``macos_net.ZaiGate`` and the sandbox Seatbelt (``glm_macos``), started only when the
    # native workflow sandbox is ready and the session's policy grants the gate alone.
    # Nothing is sent.
    # Returns: The session's evidence (method, plan, key fingerprint).
    # Errors: RuntimeUnavailable without a key, or on a Mac that is not ready or whose
    #   policy would grant more than the gate.
    def _glm_start(self) -> dict:
        from harness.runtime import provider_keys
        from harness.subscription import glm_macos, zai_gate

        if not self._credential:
            raise RuntimeUnavailable("no GLM Coding Plan key is saved: add it in Settings, Model "
                                     "providers")
        stand = cc.standin()
        if glm_macos.applies():
            from harness.subscription import native_claude

            ok, why = glm_macos.readiness()
            if not ok:
                raise RuntimeUnavailable(why)
            found = native_claude.verified()
            gate = glm_macos.gate(self.profile)
            sockets = [self.tools_socket] if self.tools_socket is not None else []
            problems = glm_macos.problems(self.profile, gate, found, sockets)
            if problems:
                gate.close()
                raise RuntimeUnavailable("the GLM Coding Plan's Seatbelt policy grants more than "
                                         "the Z.ai gate, so it is not started: "
                                         + "; ".join(problems))
            self.gate, self.net, self.mac_glm = gate, None, True
        elif stand is not None:
            self.net = stand
        else:
            from harness.runtime import switchgate

            self.gate = zai_gate.Gate(self.profile.allowed_hosts,
                                      admit=lambda: switchgate.local().is_on(self.profile.route))
            self.net = {"socket": self.gate.path, "ca": None}
        return {"auth_method": "zai_api_key", "subscription": "glm-coding",
                "org": provider_keys.fingerprint(self._credential)}

    # The ``mcpServers`` of ``--mcp-config``: Haskap's bridge, and Z.ai's search server for
    # a GLM session granted search.
    def _mcp(self) -> dict:
        if self.tools_socket is None:
            return ({GLM_SEARCH_SERVER: glm_search_server(self.profile.endpoint)}
                    if self.search_tool and self.glm else {})
        args = ["-I", str(self._bridge), str(self.tools_socket)]
        servers = self._haskap_server(args)
        if self.search_tool and self.glm:
            servers[GLM_SEARCH_SERVER] = glm_search_server(self.profile.endpoint)
        return servers

    # Haskap's MCP server entry. On the GLM plan the bridge starts through ``env -i``:
    # Claude Code gives a server it starts its whole environment, which holds the Z.ai key.
    def _haskap_server(self, args: list[str]) -> dict:
        from harness.subscription import native_claude
        if self.glm or native_claude.enabled():
            # Claude Code gives an MCP server it starts its own whole environment,
            # which here holds the Z.ai key (``ANTHROPIC_AUTH_TOKEN``). The bridge
            # only copies bytes and needs none of it, so it is started with an
            # empty environment: the key is in Claude Code's process alone. Windows
            # has no ``env -i``: the bridge replaces its environment itself at start.
            if sys.platform == "win32":
                from harness.subscription import mcp_bridge

                return {MCP_SERVER: {"type": "stdio", "command": cc.system_python(),
                                     "args": [*args[:2], mcp_bridge.FORGET, *args[2:]]}}
            return {MCP_SERVER: {"type": "stdio", "command": "/usr/bin/env",
                                 "args": ["-i", cc.system_python(), *args]}}
        return {MCP_SERVER: {"type": "stdio", "command": cc.system_python(), "args": args}}

    # Ends any running turn's process and closes the allow-list gate.
    def close(self) -> None:
        self._stop_proc()
        if self.gate is not None:
            self.gate.close()
            self.gate = None

    # Always True: each turn starts a process of its own.
    def alive(self) -> bool:
        return True

    # Closes the process's input, waits up to ``grace`` seconds, then kills its process
    # group.
    def _stop_proc(self, grace: float = 5) -> None:
        p, self.proc = self.proc, None
        if p is None:
            return
        with contextlib.suppress(OSError):
            if p.stdin is not None:
                p.stdin.close()
        try:
            p.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                run_control.signal_popen_group(p, run_control.KILL)
            p.wait(timeout=5)

    # Returns: The workspace's path when the session runs in an empty directory there (the
    #   working directory Claude Code tells the model), or None.
    def _shown(self) -> Path | None:
        from harness.subscription import native_claude

        if not self.workspace or self.mac_glm or native_claude.enabled():
            return None
        return cc.placeholder_dir(self.workspace, self.profile)

    # ---- sessions

    # A new session (a fresh id, sent as ``--session-id`` on its first turn). Nothing is
    # started.
    # Returns: {"id"}.
    def start_thread(self, *, model: str, instructions: str) -> dict:
        self.model, self.session, self.resumable = model, str(uuid.uuid4()), False
        self.instructions = instructions
        return {"id": self.session}

    # Continues Claude Code's own session ``thread_id``.
    # Returns: {"id"}.
    # Errors: RpcError when Claude Code has no transcript of it.
    def resume_thread(self, thread_id: str, *, model: str, instructions: str) -> dict:
        if session_file(thread_id, self.profile) is None:
            raise RpcError("resume", {"message": f"Claude Code has no session {thread_id}"})
        self.model, self.session, self.resumable = model, thread_id, True
        self.instructions = instructions
        return {"id": thread_id}

    # Sends Claude Code's interrupt control request, as its Agent SDK does: the turn ends
    # with a result.
    def interrupt(self, thread_id: str = "", turn_id: str = "") -> None:
        self._send({"type": "control_request", "request_id": "haskap-interrupt-"
                    + uuid.uuid4().hex[:8], "request": {"subtype": "interrupt"}})

    # Writes one stream-json line to the running process; a missing or closed pipe is
    # ignored.
    def _send(self, msg: dict) -> None:
        p = self.proc
        if p is None or p.stdin is None:
            return
        with self._wlock, contextlib.suppress(OSError, ValueError):
            p.stdin.write((json.dumps(msg) + "\n").encode())
            p.stdin.flush()

    # ---- turns

    # The turn's stream-json user message: text, and each local image read and sent as a
    # base64 image block.
    # Errors: OSError reading an image.
    def _message(self, inputs: list[dict]) -> dict:
        content: list[dict] = []
        for item in inputs:
            if item.get("type") == "text":
                content.append({"type": "text", "text": item["text"]})
            elif item.get("type") == "localImage":
                p = Path(item["path"])
                mime = "image/jpeg" if p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
                content.append({"type": "image", "source": {
                    "type": "base64", "media_type": mime,
                    "data": base64.b64encode(p.read_bytes()).decode()}})
        return {"type": "user", "message": {"role": "user", "content": content}}

    # Runs one turn as a ``claude -p`` process in Claude Code's sandbox. A credit-billed
    # model on the subscription is refused before anything starts. The turn stops
    # (interrupt, then SIGINT, then SIGKILL, ``STOP_GRACE_SECONDS`` apart) on
    # ``cancelled()``, at ``timeout``, at the request bound shared with its web searches,
    # when Claude Code leaves Haskap's boundary, or when usage credits are reported and
    # ``stop_on_credits``. ``on_text``, when given, gets the reply so far from the
    # ``stream_event`` lines Claude Code prints with ``--include-partial-messages`` (``_partial``);
    # a Claude Code that prints none never calls it, and the turn is read as without it.
    # Returns: The TurnResult; refusals, sandbox and process failures are in it.
    # Errors: OSError through starting the process or reading an image.
    # Side effects: Grants the GLM key to the process only; writes and removes the GLM
    #   debug log.
    def run_turn(self, thread_id: str, inputs: list[dict], *, output_schema: dict | None,
                 effort: str | None = None, timeout: float = 5400,
                 cancelled=lambda: False, max_requests: int | None = None,
                 on_text=None) -> TurnResult:
        out = TurnResult(turn_id=f"{thread_id}:{time.time_ns()}", status="inProgress")
        if self.credit_check and credit_billed(self.model):
            out.status, out.error = "failed", {
                "code": "claude_credit_billed", "message":
                f"Claude Code bills {self.model} in non-interactive mode to usage credits "
                "without asking, so Haskap does not run it on the subscription"}
            return out
        model = glm_model_name(self.model, self.context) if self.glm else self.model
        # The search tool of this turn: none once the session's allowance is
        # used up.
        self._turn_tool = None
        self._turn_tool = "" if self.allowance.left() == 0 else self.search_tool
        # Where the GLM Coding Plan's Claude Code logs a refused request's body
        # (in its own directory, emptied before every turn and after it is read).
        debug = cc.home(self.profile) / "api-errors.log" if self.glm else None
        if debug is not None:
            debug.unlink(missing_ok=True)
        # What the session had used before this turn (its transcript's last
        # ``cost-state``): Claude Code's ``modelUsage`` and cost are the whole
        # session's on a resumed one, so this turn's are the difference.
        prior = last_cost_state(thread_id, self.profile)
        # Where the empty directory cannot be shown at the workspace's path, Claude Code
        # names its own private one: the instructions say which is the work's.
        from harness.subscription import shown_folder

        said = "" if self._shown() else shown_folder.note(self.workspace)
        told = self.instructions + said
        # (A project's own agent can have instructions longer than the system takes as one argument.)
        kept = None
        if len(told.encode()) > MAX_ARGUMENT:
            kept = cc.home(self.profile) / f"instructions-{secrets.token_hex(8)}.md"
            with os.fdopen(os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                           encoding="utf-8") as f:
                f.write(told)
        try:
            return self._run_turn(thread_id, inputs, out, model, told, kept, debug, prior, output_schema,
                                  effort, timeout, cancelled, max_requests, on_text)
        finally:
            if kept is not None:
                kept.unlink(missing_ok=True)

    # Runs the turn of ``run_turn`` with the instructions ``told``, in the file ``kept`` when that is not
    # None. Returns: The TurnResult (``out``).
    def _run_turn(self, thread_id, inputs, out, model, told, kept, debug, prior, output_schema, effort,
                  timeout, cancelled, max_requests, on_text) -> TurnResult:
        argv = flags(model=model, instructions=told, instructions_file=kept, mcp=self._mcp(),
                     session=thread_id,
                     resume=self.resumable or session_file(thread_id, self.profile) is not None,
                     output_schema=output_schema, max_requests=max_requests, debug_file=debug,
                     # GLM models are not in Claude Code's effort table: their own default.
                     effort=None if self.glm else effort, search=self.search_tool)
        try:
            jailed, env = self._command(argv)
        except cc.Unavailable as exc:
            out.status, out.error = "failed", {"code": "haskapRuntimeUnavailable", "message": str(exc)}
            return out
        events: queue.Queue = queue.Queue()
        # The account's sign-in is this process's until it is first answered: it may renew it
        # (claude_code.SignInHold), and another start of the account waits meanwhile.
        hold = cc.SignInHold(self.profile)
        try:
            with self._plock:
                if self._cut:
                    out.status, out.error = "failed", {
                        "code": "haskapTurnedOff", "message": "the connection was turned off"}
                    hold.release()
                    return out
                self.proc = subprocess.Popen(
                    jailed, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env=env, cwd=str(cc.work_dir(self.profile)), start_new_session=True)
                proc = self.proc
        except BaseException:
            hold.release()
            raise
        try:
            return self._drive(proc, events, out, inputs, prior, max_requests, timeout,
                               cancelled, debug, hold, on_text)
        finally:
            hold.release()

    # Runs the turn of ``run_turn`` on its started process ``proc`` to its end, letting the
    # account's sign-in (``hold``) go once Claude Code is first answered (any event but its own
    # ``system`` ones), its process has ended, or it has held it its longest.
    # Returns: The TurnResult.
    def _drive(self, proc, events, out, inputs, prior, max_requests, timeout, cancelled,
               debug, hold, on_text=None) -> TurnResult:
        threading.Thread(target=self._read, args=(proc, events), daemon=True).start()
        threading.Thread(target=self._read_err, args=(proc,), daemon=True).start()
        self._send(self._message(inputs))
        state = _Turn()
        state.draft = draft_text.Draft(on_text)
        # On the Claude subscription each ``WebSearch`` is a model request of
        # its own (Anthropic runs the search inside a Messages request Claude
        # Code sends beside its loop): counted with the turn's requests and,
        # where the turn has a request bound (its own, or what the run's
        # request limit left it), held within it with the loop's (``_event``,
        # ``_permission``).
        state.prior = prior
        state.bound = None if self.glm or max_requests is None else int(max_requests)
        deadline = time.monotonic() + timeout
        stop_at: float | None = None
        exited_at: float | None = None
        while True:
            if state.stop is None and cancelled():
                state.stop = "cancelled"
            if state.stop is None and time.monotonic() > deadline:
                state.stop = "timeout"
            if state.stop is not None and stop_at is None:
                self.interrupt()
                stop_at = time.monotonic()
            if stop_at is not None:
                waited = time.monotonic() - stop_at
                if waited > STOP_GRACE_SECONDS and not state.sigint:
                    state.sigint = True
                    with contextlib.suppress(ProcessLookupError):
                        run_control.signal_popen_group(proc, signal.SIGINT)
                if waited > 2 * STOP_GRACE_SECONDS:
                    state.killed = True
                    with contextlib.suppress(ProcessLookupError):
                        run_control.signal_popen_group(proc, run_control.KILL)
                    break
            if hold.due():
                hold.release()
            # The last piece of a burst, passed on once its quarter second is up.
            state.draft.tick()
            try:
                ev = events.get(timeout=0.2)
            except queue.Empty:
                # Its exit is not the end of what it printed: the reader may
                # not have queued the last lines yet (the result, a limit
                # event). The end is the reader's end of output (``None``),
                # waited for a bounded time after the exit in case something
                # it started still holds the pipe.
                if proc.poll() is not None:
                    hold.release()
                    exited_at = exited_at if exited_at is not None else time.monotonic()
                    if time.monotonic() - exited_at > OUTPUT_AFTER_EXIT_SECONDS:
                        break
                continue
            if ev is None:
                state.eof = True
                break
            if isinstance(ev, dict) and ev.get("type") not in ("system", "stream_event"):
                # Answered: whatever renewal it needed is done and stored. (A partial message
                # lets nothing go: the sign-in is held exactly as without them.)
                hold.release()
            self._event(ev, state, out)
            state.after(ev, self.stop_on_credits)
            if state.result is not None:
                break
        self._stop_proc(grace=5)
        try:
            return self._finish(out, state, proc, debug)
        finally:
            if debug is not None:
                debug.unlink(missing_ok=True)

    # One turn's command line and environment: Claude Code in its sandbox (bubblewrap on
    # Linux, ``claude_code.jail_argv``; on a Mac's GLM session the Seatbelt policy whose
    # only network is the Z.ai gate, ``glm_macos.command``), with the GLM key granted by
    # name to that process alone.
    # Returns: (argv, env).
    # Errors: cc.Unavailable when the sandbox cannot be made or is refused.
    def _command(self, argv: list[str]) -> tuple[list[str], dict[str, str]]:
        sockets = [self.tools_socket] if self.tools_socket is not None else []
        # Z.ai documents the key as ANTHROPIC_AUTH_TOKEN. It is granted by name
        # to this one process (whose sandbox has no tools and one way out), after
        # the environment has been through the credential filter.
        grant = {"ANTHROPIC_AUTH_TOKEN": self._credential} if self.glm else None
        if grant is not None and self.search_tool:
            # The same key, for the search server's header only (``glm_search_server``).
            grant[GLM_SEARCH_KEY_ENV] = self._credential
        extra = {**NO_FALLBACK, **output_env(), **self._search_env(),
                 # The GLM Coding Plan's documented setup, its window as the
                 # call's context strategy asks; on the Claude subscription
                 # that strategy's documented settings (the 200K hold).
                 **(glm_env(self.model, self.context) if self.glm else
                    dict(self.context.settings) if self.context is not None else {})}
        if self.mac_glm:
            from harness.subscription import glm_macos
            # The gate as every proxy and the CLI's temp directory in its own.
            extra.update(glm_macos.environment(self.profile, self.gate))
        env = subprocess_env(cc.env(self.profile, net=self.net, **extra),
                             harness_tools=False, grant=grant)
        if self.mac_glm:
            from harness.subscription import glm_macos
            return glm_macos.command(argv, profile=self.profile, the_gate=self.gate,
                                     sockets=sockets, env=env), env
        return cc.jail_argv(argv, sockets=sockets, profile=self.profile, net=self.net,
                            workspace=self.workspace), env

    # Queues each event of the process's output that the turn reads (a partial message with
    # nothing for the reply is passed over); None at its end.
    def _read(self, proc: subprocess.Popen, events: queue.Queue) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            msg = _RULES.read(line)
            if msg is not None:
                events.put(msg)
        events.put(None)

    # Keeps the last 40 lines of the process's stderr.
    def _read_err(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.decode("utf-8", "replace").rstrip()[:400]])[-40:]

    # Takes one stream-json event into the turn: ``system/init`` checked against Haskap's
    # boundary, each model response's usage and text (Claude Code's own notices not
    # counted; a cut-response notice remembered), tool results as items (searches as
    # ``webSearch`` items; a search not asked about, or a foreign tool that ran, breaks
    # the boundary), rate-limit and usage-credit reports, compactions, retries,
    # permission requests and the final ``result``.
    def _event(self, ev: dict, st: _Turn, out: TurnResult) -> None:
        _RULES.event(st, self, ev, out)

    # Completes ``out`` from the ended turn: request count (the loop's plus allowed
    # searches'), the turn's usage (the session's ``modelUsage`` less what it held
    # before), the answer text and how it was collected, the boundary record, and the
    # status and error, with the GLM refusal body from ``debug`` when there is one. An
    # answer Claude Code marked as cut is not taken; sub-agents of its own fail the turn.
    # Returns: ``out``.
    def _finish(self, out: TurnResult, st: _Turn, proc: subprocess.Popen,
                debug: Path | None = None) -> TurnResult:
        _RULES.finish(st, self, out, proc.returncode, debug)
        return out

    # Notes whether the session's transcript is there, so that its next turn resumes it.
    def _note_session(self) -> None:
        self.resumable = session_file(self.session, self.profile) is not None


# The session's last ``cost-state`` line in its transcript (written at the end of each
# turn with the session's ``modelUsage`` and ``totalCostUSD``; observed with 2.1.285
# and 2.1.296), or None for a session with no turn yet.
def last_cost_state(session: str, profile: cc.Profile = cc.CLAUDE,
                    tail: int = 1 << 20) -> dict | None:
    path = session_file(session, profile) if session else None
    if path is None:
        return None
    return _RULES.cost_state(path, tail)


# Whether the turn stops at its request bound at this event: the loop asks for a tool
# other than the answer, at least one search was allowed, and the loop's requests plus
# its searches' reach the bound they share. Claude Code's ``--max-turns`` counts only
# the loop's, and holds the bound alone when no search was made.
def _at_bound(st: _Turn, ev: dict) -> bool:
    return st.at_bound(ev)


# What one turn has seen so far (``ClaudeRuntime._event``).
_Turn = _RULES.Turn


# What a failed GLM Coding Plan turn was, from the Z.ai business code in the error
# texts (Claude Code prints the refusal's body), classified by ``zai.classify``; None
# when the turn carries no known code.
def glm_failure(result: TurnResult) -> classify.Failure | None:
    found = _RULES.glm_failure(result)
    return None if found is None else classify.Failure(*found)


# What a failed turn was, from what Claude Code reported: Haskap's own stop codes
# first; for the GLM plan its Z.ai code; then the ``rate_limit_event`` (``rejected``
# or ``credits_required`` is a subscription limit with ``resetsAt``), the assistant
# error category, the result's ``api_error_status`` and ``stop_reason``. Message text
# is shown, never read for a decision here. None for a completed turn.
def failure_of(result: TurnResult, route: str = "claude-code") -> classify.Failure | None:
    found = _RULES.failure_of(result, route)
    return None if found is None else classify.Failure(*found)
