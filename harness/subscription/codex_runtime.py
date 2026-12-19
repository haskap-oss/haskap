# harness/subscription/codex_runtime.py
# Purpose: Drives the pinned Codex app-server (JSON-RPC on stdio, in its own sandbox) for ChatGPT plan turns.
# Used by: adapters.codex_adapter.runner, harness.haskap_agents.gateway,
#   harness.providers.availability, harness.providers.client_models, harness.subscription.broker,
#   harness.subscription.claude_runtime and 4 other modules.
# OpenAI's documented setup for ChatGPT plan usage in a locally hosted app
# (developers.openai.com/siwc/token-sharing-open-source/codex-app-server): the
# app-server is started with a model provider whose ``base_url`` is the Responses API
# and whose ``env_key`` is ``ACCESS_TOKEN``, with the user's access token in that
# variable of the child's environment only. Haskap adds only configuration through
# Codex's own settings (``config_args``): no tools of its own (shell, file editing,
# image viewing, code mode, sub-agents, skills, plugins, apps, browser and computer
# use off; web search only in a session granted it; sub-agents off three ways:
# ``agents.enabled``, the features, and the model catalog, ``model_catalog``); Haskap's
# tools served over MCP (``mcp_bridge``) and pre-approved; approval policy ``never``
# with a read-only sandbox, and any approval request declined (``_answer``); an empty
# working directory per session; no retries of its own (``request_max_retries=0``),
# so Haskap decides what follows a 429 (``classify``). The app-server runs in a
# bubblewrap sandbox of its own (``jail_argv``) with an empty home, system files
# read-only, its own home (with a ``config.toml`` Haskap writes at every start), its
# pinned binary and its session's tool socket; where no such sandbox can be made, no
# session starts. Codex's home keeps thread histories, so a paused role can resume
# its own thread after a restart.

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import file_lock, toolchains
from harness.runtime.run_env import subprocess_env

PROVIDER_ID = "haskap_chatgpt_plan"
CLIENT_NAME = "haskap"          # the registration's agent name, as Codex reports it
CLIENT_TITLE = "Haskap OSS"

# Every feature of the pinned version that is on by default and gives the
# model a tool, a remote surface or a background service. Checked against
# `codex features list` for 0.171.0 (tests/subscriptions/test_subscription_codex.py).
# On by default from 0.171.0, so off here (codex-rs/features/src/lib.rs at rust-v0.171.0):
# "api_key_model_discovery" (fetches a model catalogue for an API key; Haskap gives the
# catalogue), "api_key_cyber_access_programs" (forwards access programs with an OpenAI API
# key), "cli_daybreak" (Daybreak's automatic access-program choice), "browser_annotation_api"
# and "in_app_voice" (desktop surfaces), and "incremental_tools" (writes tool lists into the
# model's context: with no tool of Haskap's given, the pinned 0.171.0 sent the role's
# instructions twice).
FEATURES_OFF = (
    "api_key_cyber_access_programs", "api_key_model_discovery", "incremental_tools",
    "apps", "auth_elicitation", "browser_annotation_api", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "cli_daybreak", "code_mode", "code_mode_only",
    "code_mode_host", "computer_use", "daemon_auto_start", "default_mode_request_user_input",
    "goals", "hooks", "image_generation", "in_app_browser", "in_app_chat", "in_app_dictation",
    "in_app_local_automation", "in_app_updates", "in_app_voice", "memories", "multi_agent",
    "multi_agent_v2",
    "plugin_sharing", "plugins", "realtime_conversation", "remote_plugin", "shell_snapshot",
    "shell_tool", "skill_mcp_dependency_install", "skill_search", "sleep_tool",
    "system_proxy_fallback", "tool_call_mcp_elicitation", "tool_suggest", "unified_exec",
    "unified_exec_tty", "unbounded_connection_retries", "workspace_dependencies",
    "worktrees", "write_stdin_approval", "view_image",
)
TOOL_TIMEOUT_SECONDS = 1800
# A turn's items that are not a tool call: any other started item means the
# model asked for a tool, and so for another request after its result. A
# ``contextCompaction`` is the runtime condensing the thread (the pinned
# 0.160.0 sends it as an item; its ``thread/compacted`` notification is
# deprecated and never sent).
_ANSWER_ITEMS = ("userMessage", "agentMessage", "reasoning", "contextCompaction")
COMPACTION_ITEM = "contextCompaction"
MCP_SERVER = "haskap"
BRIDGE = Path(__file__).resolve().with_name("mcp_bridge.py")
# On Windows, Haskap's tools over MCP's HTTP transport in Codex's sandbox (its stdio servers'
# named pipes cannot be made in an AppContainer: the file's header says why).
HTTP_BRIDGE = Path(__file__).resolve().with_name("codex_mcp_http.py")
# The variable that holds the token Codex sends that bridge (codex_mcp_http.TOKEN_ENV).
MCP_TOKEN_ENV = "HASKAP_MCP_TOKEN"
# Files in the runtime's home that would add instructions, hooks, skills,
# plugins or rules to what Haskap gives it. Removed at every start.
OWN_FILES_REMOVED = ("AGENTS.md", "AGENTS.override.md", "hooks.json", "hooks", "skills",
                     "plugins", "rules", "prompts", "instructions.md")
CONFIG_TOML = ("# Written by Haskap at every start. Everything Codex runs with is\n"
               "# given on its command line; nothing here adds to it.\n")


# Haskap's own reasons to end a turn, kept over what the runtime reports of
# the interrupt they caused.
_HASKAP_STOPS = ("haskapRequestBound", "haskapStreamIdle", "haskapSearchLimit")


# The pinned runtime is not installed, would not start, or did not answer.
class RuntimeUnavailable(RuntimeError):
    pass


# How many searches a standalone search call sends: one per query in
# ``search_query`` (one request carries them all, each a search of its own), else one.
def _gate_queries(args: dict) -> int:
    qs = args.get("search_query") if isinstance(args, dict) else None
    return max(1, sum(1 for q in qs if isinstance(q, dict))) if isinstance(qs, list) else 1


# The query a standalone search call names, as one line of at most 400 characters.
def _gate_query(args: dict) -> str:
    qs = args.get("search_query") if isinstance(args, dict) else None
    if isinstance(qs, list):
        return "; ".join(str(q.get("q") or "") for q in qs if isinstance(q, dict))[:400]
    return str((args or {}).get("query") or "")[:400]


# A JSON-RPC error answer to ``method``; ``error`` as the runtime sent it.
class RpcError(RuntimeError):
    # Keeps ``method`` and ``error``; the message names both.
    def __init__(self, method: str, error: dict):
        super().__init__(f"{method}: {error.get('message') or error}")
        self.method, self.error = method, error


# How one turn ended. ``status`` is the runtime's (only ``completed`` is a success);
# ``error`` the turn's error (message, codexErrorInfo, or Haskap's own codes);
# ``usage`` this turn's tokens and ``request_usage`` each request's; ``rate_limits``
# the last snapshot reported; ``requests`` the model requests counted; ``collection``
# how the answer text was collected; ``context`` compactions and window figures
# (never quota). Shared by the Claude Code and Kimi Code runtimes.
@dataclass
class TurnResult:
    turn_id: str = ""
    status: str = "failed"
    text: str = ""
    error: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    rate_limits: dict = field(default_factory=dict)
    items: list = field(default_factory=list)
    requests: int = 0
    request_usage: list = field(default_factory=list)
    # How the answer's text was collected, where the runtime says more than
    # its stream (the Kimi Code CLI: its own record of the turn).
    collection: dict = field(default_factory=dict)
    # What the runtime reported of its context (harness.context.observe):
    # ``compactions`` [{trigger, pre_tokens, post_tokens}], the last request's
    # ``last_input_tokens`` and the ``context_window`` it named. Never quota.
    context: dict = field(default_factory=dict)


# The installed pinned Codex binary.
# Errors: RuntimeUnavailable when it is not installed.
def binary() -> Path:
    from harness.subscription import native_codex
    if native_codex.enabled():
        found = native_codex.installed()
        if found is None:
            raise RuntimeUnavailable("The verified native Codex 0.160.1 runtime is not installed on this Mac.")
        return found["binary"]
    found = toolchains.codex()
    if found is None:
        raise RuntimeUnavailable("the Codex runtime is not installed: run `./setup.sh install codex`")
    return found["binary"]


# The installed Codex version, or "" when not installed.
def version() -> str:
    from harness.subscription import native_codex
    if native_codex.enabled():
        found = native_codex.installed()
        return found["version"] if found else ""
    found = toolchains.codex()
    return found["version"] if found else ""


# A minimal environment for Codex: PATH, HOME and CODEX_HOME, locale, certificates
# and time zone, plus ``extra``; passed through ``subprocess_env``, which strips every
# known credential name (``ACCESS_TOKEN``, the ChatGPT token ``start`` adds, is not one).
def _base_env(home: Path, **extra: str) -> dict[str, str]:
    env = {"PATH": _system_path(), "HOME": str(home), "CODEX_HOME": str(home),
           "LANG": os.environ.get("LANG", "C.UTF-8")}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "TZ"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    from harness.subscription import native_codex
    if native_codex.enabled():
        # Certificates checked in-process against macOS's own bundle, never through the
        # keychain daemons its Seatbelt policy withholds (native_codex.TLS_ENVIRONMENT).
        env = native_codex.tls_environment(env)
    return subprocess_env({**env, **extra}, harness_tools=False)


# Returns: The system's own program folders, the only PATH Codex is given: on Windows its
#   System32 and Windows PowerShell's folder (Codex runs its hooks in PowerShell there), never
#   a person's.
def _system_path() -> str:
    import sys

    if sys.platform != "win32":
        return "/usr/local/bin:/usr/bin:/bin"
    root = os.environ.get("SystemRoot", "C:\\Windows")
    system = os.path.join(root, "System32")
    return os.pathsep.join([system, os.path.join(system, "WindowsPowerShell", "v1.0")])


# The catalog Codex is given: its own bundled one (``codex debug models --bundled``,
# offline), with each model's code mode, sub-agents and tool search off and its
# extra usage instructions dropped. Written once per version into ``home``. ``hosted``: each
# model sent as a standard Responses request (``use_responses_lite`` off), in which Codex offers
# OpenAI's own ``web_search`` tool (``config_args``); Codex leaves it out of a Lite one.
# Returns: The catalog file's path.
# Errors: RuntimeUnavailable when Codex cannot list its models, does not within
#   CATALOG_SECONDS, or lists them as something other than a JSON object whose "models"
#   (when given) is a list of objects; through ``binary``. Nothing is written then.
def model_catalog(home: Path, *, hosted: bool = False) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    out = home / f"haskap-models-{version()}{'-hosted' if hosted else ''}.json"
    if out.is_file():
        return out
    try:
        proc = subprocess.run([str(binary()), "debug", "models", "--bundled"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=subprocess_env(_base_env(home), harness_tools=False),
                              timeout=CATALOG_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise RuntimeUnavailable("the Codex runtime did not list its models within "
                                 f"{CATALOG_SECONDS:g} seconds") from None
    if proc.returncode != 0:
        raise RuntimeUnavailable("the Codex runtime would not list its models: "
                                 + (proc.stderr.strip().splitlines() or ["no detail"])[-1])
    try:
        catalog = json.loads(proc.stdout)
    except ValueError:
        catalog = None
    if not _catalog_shape(catalog):
        raise RuntimeUnavailable("the Codex runtime listed its models in a shape Haskap does not "
                                 "know")
    for m in catalog.get("models") or []:
        m.update(tool_mode=None, multi_agent_version=None, apply_patch_tool_type=None,
                 supports_search_tool=False, include_skills_usage_instructions=False,
                 include_apps_usage_instructions=False, include_plugin_usage_instructions=False,
                 **({"use_responses_lite": False} if hosted else {}))
        messages = m.get("model_messages")
        if isinstance(messages, dict):
            for k in ("multi_agent", "collaboration_modes", "auto_review", "guardian_v2",
                      "token_budget"):
                messages.pop(k, None)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(catalog), encoding="utf-8")
    tmp.replace(out)
    return out


# How long ``codex debug models --bundled`` may take (model_catalog).
CATALOG_SECONDS = 60.0


# Says whether catalog is a JSON object whose "models", when given, is a list of objects.
def _catalog_shape(catalog) -> bool:
    models = catalog.get("models") if isinstance(catalog, dict) else None
    return isinstance(catalog, dict) and (models is None or (
        isinstance(models, list) and all(isinstance(m, dict) for m in models)))


# The models the pinned runtime knows, by slug, with display name, input modalities,
# context window, reasoning levels and visibility; {} when the catalog cannot be read
# (model_catalog raises RuntimeUnavailable, a timeout, a listing of another shape and Codex
# not installed included, or OSError; or the file it names is not of _catalog_shape).
# Errors: none.
def known_models(home: Path) -> dict[str, dict]:
    try:
        catalog = json.loads(model_catalog(home).read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeUnavailable):
        return {}
    if not _catalog_shape(catalog):
        return {}
    return {m["slug"]: {"display_name": m.get("display_name") or m["slug"],
                        "input_modalities": list(m.get("input_modalities") or ["text"]),
                        "context_window": m.get("context_window"),
                        "reasoning": [r.get("effort") for r in m.get("supported_reasoning_levels") or []],
                        "visibility": m.get("visibility", "list")}
            for m in catalog.get("models") or [] if m.get("slug")}


# The ChatGPT plans each model is for, as the pinned Codex's own model catalogue says
# (``available_in_plans`` of codex-rs/models-manager/models.json, which the binary carries as
# it is; `codex debug models --bundled` leaves the field out, and model/list gives no plan):
# {slug: [plan type, ...]}, read once per version from the binary into ``home``. {} when the
# binary carries no such catalogue, or one whose models are not the ones its listing gives
# (``known_models``): nothing is then said of any plan, never a guess.
# Errors: none.
def plan_lists(home: Path) -> dict[str, list[str]]:
    home.mkdir(parents=True, exist_ok=True)
    out = home / f"haskap-plans-{version()}.json"
    with contextlib.suppress(OSError, ValueError):
        got = json.loads(out.read_text(encoding="utf-8"))
        if isinstance(got, dict):
            return got
    try:
        found = _embedded_plans(binary())
    except (OSError, ValueError, RuntimeUnavailable):
        return {}
    if not found or set(found) != set(known_models(home)):
        found = {}
    with contextlib.suppress(OSError):
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(found), encoding="utf-8")
        tmp.replace(out)
    return found


# The model catalogue the Codex binary at ``path`` carries ({"models": [...]}, found by its
# first ``available_in_plans``), as {slug: plans}; {} without one.
# Errors: OSError reading the file.
def _embedded_plans(path: Path) -> dict[str, list[str]]:
    import mmap

    with open(path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        at = mm.find(b'"available_in_plans"')
        head = mm.rfind(b'"models"', 0, at) if at >= 0 else -1
        start = mm.rfind(b"{", 0, head) if head >= 0 else -1
        if start < 0 or at - start > 1_000_000:
            return {}
        text = mm[start:start + 8_000_000].decode("utf-8", "replace")
    try:
        doc, _end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return {}
    if not _catalog_shape(doc):
        return {}
    return {str(m["slug"]): [str(p).lower() for p in m["available_in_plans"]]
            for m in doc.get("models") or []
            if m.get("slug") and isinstance(m.get("available_in_plans"), list)}


# ``value`` as a TOML literal for a ``-c`` override (JSON syntax).
def _toml(value) -> str:
    return json.dumps(value)


# Web search, only for a session it was granted to (harness.providers.search.routes):
# Codex's own search on the ChatGPT plan, run by Codex with the plan's sign-in.
# It is OpenAI's hosted ``web_search`` tool, inside the model's own Responses request:
# what OpenAI documents for an app's Sign in with ChatGPT ("Web search remains subject to
# model and account/workspace policy",
# developers.openai.com/siwc/token-sharing-open-source/preview-limitations, read
# 2026-12-15). Its results are the links OpenAI cites in the answer (``_cited``).
# Codex has a second way, which its catalogue's models use by themselves: a standalone
# endpoint (POST {base_url}/alpha/search), advertised with
# ``supports_standalone_web_search``. OpenAI refuses it to that sign-in (401,
# ``rejected_by_hardened_oauth_boundary``, seen 2026-12-12), so it is used only in a session
# with a search allowance to keep (``search_cap``, ``search_budget``, ``search_strict``):
# it is the only one Codex asks Haskap's hook before. ``cached`` keeps it to OpenAI's index;
# ``live`` lets it reach pages as they are now (``external_web_access``), for
# a run whose research must have current evidence (``routes.CODEX_LIVE``).
# Without a grant it is ``disabled`` and the provider advertises nothing.
SEARCH_MODE = "cached"
SEARCH_MODES = ("cached", "live")
# The thread item a Codex web search is reported as (app-server v2 schema,
# WebSearchThreadItem: query, action, results).
SEARCH_ITEM = "webSearch"
# Haskap's search gate: Codex 0.160 runs a ``PreToolUse`` hook
# before its standalone search tool (the ``web`` namespace's ``run``, which
# the hook is told as ``webrun``), and sends nothing when the hook blocks it
# (exit 2), checked on the pinned binary against a stand-in. In a session
# granted search the hook is Haskap's ``search_gate_hook.py``, which asks the
# session (``AppServer._gate``) and blocks the call unless it is allowed, so a
# search past the allowance is refused before it is sent. The ``hooks``
# feature is on only then, and only that hook is trusted (``_trust_gate``):
# Codex runs no hook it was not told to trust. Codex lets the call run when
# the hook cannot start, times out or is not trusted, and a model given
# OpenAI's hosted ``web_search`` tool (gpt-5.5 in 0.160's bundled catalog;
# no ChatGPT plan model in Haskap's catalogue is given it) never
# asks: such a search is counted as it starts and the turn is interrupted at
# the first one past the allowance (``_allowed``). Codex has no
# setting for how many searches a session or turn may make, and its
# ``web_search`` mode is fixed for a loaded thread (a config write with
# ``reloadUserConfig`` does not change the next turn's tools), so the hook is
# the one control before dispatch.
# A search Codex completed with no results that its record says was refused or failed
# (``AppServer._settle``), and the most of a thread's record read at a time.
SEARCH_FAILED = "haskapSearchFailed"
RECORD_READ_BYTES = 8 * 1024 * 1024


# The reason a refused or failed search's output gives (Codex 0.171: the error text, such as
# "http 401 Unauthorized: Some(\"{...}\")"), as the provider's status and words.
def _search_error(output) -> str:
    from harness.providers.search import refusals

    text = output if isinstance(output, str) else json.dumps(output)[:2000]
    return (refusals.reason_from([text]) or refusals.clean(text)
            or "the search failed and Codex gave no reason")


# The links OpenAI cited in an assistant message's record (its ``url_citation`` annotations),
# [{"title", "url"}], each once, without the ``utm_source=openai`` OpenAI adds.
def _cited(message: dict) -> list[dict]:
    out: dict[str, dict] = {}
    for part in message.get("content") or []:
        for a in (part.get("annotations") if isinstance(part, dict) else None) or []:
            if not isinstance(a, dict) or a.get("type") != "url_citation":
                continue
            url = re.sub(r"([?&])utm_source=openai(&|$)",
                         lambda m: m.group(1) if m.group(2) else "", str(a.get("url") or ""))
            if url.startswith(("http://", "https://")):
                out.setdefault(url, {"title": str(a.get("title") or ""), "url": url})
    return list(out.values())


GATE_TOOL = "webrun"
GATE_HOOK = Path(__file__).resolve().with_name("search_gate_hook.py")
GATE_DIR = "search-gate"
GATE_HOOK_TIMEOUT = 120


# The ``-c`` overrides the app-server is started with: the ChatGPT plan provider, no
# retries, approval ``never``, a read-only sandbox, every feature in ``FEATURES_OFF``
# off, the model catalog, the documented compaction setting when given, and Haskap's
# MCP server when ``mcp`` is given.
# Inputs: ``search`` grants web search in ``search_mode`` (``SEARCH_MODES``; default
#   ``SEARCH_MODE``), else search is disabled; ``gate`` is the search hook's command
#   (only with ``search``: turns the ``hooks`` feature on for that one hook); ``hosted``
#   searches with OpenAI's hosted tool, so the standalone endpoint is not advertised.
# Returns: The argument list (``-c`` pairs).
#   ``provider`` and ``provider_name`` name the model provider (the ChatGPT plan's by default;
#   Haskap's proxy for harness.haskap_agents.gateway).
def config_args(*, base_url: str, catalog: Path, mcp: dict | None,
                search: bool = False, search_mode: str = "", gate: str = "",
                hosted: bool = False, compaction: dict | None = None, provider: str = PROVIDER_ID,
                provider_name: str = "ChatGPT plan") -> list[str]:
    mode = search_mode if search_mode in SEARCH_MODES else SEARCH_MODE
    gate = gate if search else ""
    p = f"model_providers.{provider}"
    over = [f'model_provider="{provider}"', f"{p}.name={_toml(provider_name)}",
            f"{p}.base_url={_toml(base_url)}", f'{p}.env_key="ACCESS_TOKEN"',
            f'{p}.wire_api="responses"', f"{p}.requires_openai_auth=false",
            f"{p}.supports_websockets=false", f"{p}.request_max_retries=0",
            f"{p}.stream_max_retries=0",
            'approval_policy="never"', 'sandbox_mode="read-only"',
            f'web_search="{mode if search else "disabled"}"',
            f"{p}.supports_standalone_web_search={'true' if search and not hosted else 'false'}",
            # Codex's own sub-agents, whatever a feature or the model's
            # catalog entry says.
            "agents.enabled=false",
            "include_apps_instructions=false", "include_collaboration_mode_instructions=false",
            "include_permissions_instructions=false", "include_environment_context=false",
            "project_doc_max_bytes=0", "skills.include_instructions=false",
            "skills.bundled.enabled=false", "tools.experimental_request_user_input.enabled=false",
            "check_for_update_on_startup=false", "analytics.enabled=false",
            'history.persistence="none"', 'shell_environment_policy.inherit="none"',
            f"model_catalog_json={_toml(str(catalog))}"]
    # Where it compacts the thread, when the call's strategy says
    # (``model_auto_compact_token_limit``, documented in Codex's config reference).
    over += [f"{k}={int(v)}" for k, v in sorted((compaction or {}).items())]
    over += [f"features.{f}=false" for f in FEATURES_OFF if not (gate and f == "hooks")]
    if gate:
        hook = (f'{{type="command", command={_toml(gate)}, timeout={GATE_HOOK_TIMEOUT}}}')
        over += ["features.hooks=true",
                 f"hooks.PreToolUse=[{{matcher={_toml('^' + GATE_TOOL + '$')}, hooks=[{hook}]}}]"]
    if mcp:
        s = f"mcp_servers.{MCP_SERVER}"
        if mcp.get("url"):
            # Over HTTP (Windows: codex_mcp_http), with the token in the variable it names.
            over += [f"{s}.url={_toml(mcp['url'])}",
                     f"{s}.bearer_token_env_var={_toml(mcp['bearer_token_env_var'])}"]
        else:
            over += [f"{s}.command={_toml(mcp['command'])}",
                     f"{s}.args={_toml(mcp.get('args', []))}"]
        over += [f"{s}.required=true", f'{s}.default_tools_approval_mode="approve"',
                 f"{s}.startup_timeout_sec=60", f"{s}.tool_timeout_sec={TOOL_TIMEOUT_SECONDS}"]
        if mcp.get("env"):
            over += [f"{s}.env.{k}={_toml(v)}" for k, v in mcp["env"].items()]
    args: list[str] = []
    for o in over:
        args += ["-c", o]
    return args


# A Python for the bridge and hook that the runtime's sandbox can see (the system's).
# Errors: RuntimeUnavailable when there is none.
def system_python() -> str:
    import sys

    from harness.subscription import native_codex

    if native_codex.enabled():
        return str(Path(sys.executable).resolve())
    if sys.platform == "win32":
        # Haskap's own interpreter: the Windows jail grants its folder (and a virtual
        # environment's pyvenv.cfg and base interpreter) read to the container.
        return sys.executable
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise RuntimeUnavailable("no system python3 for the MCP bridge (/usr/bin/python3)")


# ``argv`` inside a bubblewrap sandbox of its own: an empty home, host system places
# read-only, the binary's directory read-only, read-write only its home (and
# ``workdir`` when outside it) and ``sockets``. ``forward``: its way out (a jail.Forward),
# given only on Windows, whose sandbox has no network otherwise (AppServer._windows_way);
# elsewhere it shares the host's network.
# Returns: The command, checked by ``confine_check.jailed``.
# Errors: RuntimeUnavailable without bwrap; through ``jailed``.
def jail_argv(argv: list[str], *, home: Path, workdir: Path, binary_dir: Path,
              sockets: list[Path] = (), forward=None) -> list[str]:
    from harness.subscription import native_codex
    if native_codex.enabled():
        return native_codex.command(argv, home=home, workdir=workdir,
                                    binary_dir=binary_dir, sockets=sockets)
    from harness.runtime import jail

    mounts = [jail.ro(binary_dir), jail.rw(home)]
    if Path(home) not in Path(workdir).parents:
        mounts.append(jail.rw(workdir))
    mounts += [jail.rw(sock) for sock in sockets]
    return jail.argv(
        jail.JailSpec(chdir=Path(workdir), mounts=tuple(mounts), forward=forward), argv,
        missing=RuntimeUnavailable("bubblewrap (bwrap) is not installed, so the runtime "
                                   "cannot be kept in a sandbox of its own; not starting it"))


# One app-server process and its JSON-RPC session: ``start``, threads and turns,
# ``close``. Holds the session's search allowance (``search_cap.Allowance``), its
# search-gate state, the runtime's rate-limit snapshot, the boundary record (sandbox,
# sockets, MCP command, search settings) and ``on_item``/``on_started`` callbacks for
# the role's trace. ``cut`` makes it unable to start again.
class AppServer:
    # The model provider it is started with (``config_args``): the ChatGPT plan's.
    PROVIDER = PROVIDER_ID
    PROVIDER_NAME = "ChatGPT plan"

    # Sets up the session; nothing starts until ``start``.
    # Inputs: ``token`` is the ChatGPT access token (given only to the child's
    #   environment); ``base_url`` the Responses API base; ``home`` Codex's home;
    #   ``workdir`` the thread's empty working directory; ``search``, ``search_cap``,
    #   ``search_budget``, ``search_mode``, ``search_strict`` the session's web search
    #   grant; ``context`` the call's context strategy.
    def __init__(self, *, token: str, base_url: str, home: Path, workdir: Path,
                 tools_socket: Path | None = None, on_item=None, search: bool = False,
                 search_cap: int | None = None, search_budget=None, search_mode: str = "",
                 search_strict: bool = False, context=None):
        self.home, self.workdir = Path(home), Path(workdir)
        # How the thread is kept inside the model's window
        # (harness.runtime.context_strategy.Strategy; None: Codex's own default).
        self.context = context
        # Cached (OpenAI's index) or live pages (``config_args``).
        self.search_mode = search_mode if search_mode in SEARCH_MODES else SEARCH_MODE
        # Granted web search (``config_args``): its ``webSearch`` items are
        # the role's searches; without it none is accepted. Codex takes no
        # cap of its own: the searches this session may start
        # (``search_cap``) are taken here when its search hook asks
        # (``_gate``), before Codex sends them; a search that did not ask is
        # counted as it starts and the turn is stopped at the first one past
        # them (``_allowed``, ``harness.subscription.search_cap``).
        # ``search_budget``: the run's searches left, shared.
        self.search = bool(search)
        # OpenAI's hosted search, unless there is an allowance to keep before a search is sent.
        self.hosted = self.search and search_cap is None and search_budget is None \
            and not search_strict
        # The links OpenAI cited this turn, and the hosted searches they are the results of.
        self._citations: list[dict] = []
        self._hosted_done: list[str] = []
        from harness.subscription import search_cap as _cap

        self.allowance = _cap.Allowance(search_cap if search else None,
                                        search_budget if search else None)
        # Strict search limits (the grant's ``search_strict``):
        # search only once the hook answered a check
        # (``search_gate_check``), and only that hook trusted; not on a model
        # whose search is OpenAI's hosted tool; and turned off for the rest
        # of the session once a search runs without asking the hook, or no
        # search is left (``_withdraw``). ``withdrawn`` says why search was
        # turned off ("" while it is not).
        self.search_strict = bool(search_strict)
        self.withdrawn = ""
        self._gate_failed = ""
        # Each thread's model and instructions, to resume it after a restart.
        self._threads: dict[str, tuple[str, str]] = {}
        self.on_item = on_item
        # Called with each tool item as it starts (its id, before its result):
        # what a stop in the middle of it leaves unanswered.
        self.on_started = None
        # The thread's last reported token total, by thread.
        self._totals: dict[str, int] = {}
        self.proc: subprocess.Popen | None = None
        self._token, self._base_url, self.tools_socket = token, base_url, tools_socket
        # Windows: the session's way out of its sandbox while it runs (``_windows_way``).
        self._way = None
        self._way_port = 0
        self._next = 0
        self._wlock = threading.Lock()
        # Guards request-id allocation against concurrent turns.
        self._tag = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, list]] = {}
        self._events: queue.Queue = queue.Queue()
        self.rate_limits: dict = {}
        self.stderr_tail: list[str] = []
        # How many lines the runtime wrote to stderr in all: a turn reads the
        # ones written since it started (``_search_failures``).
        self.stderr_lines = 0
        # This turn's web searches started and not yet completed, by item id.
        self._searching: dict[str, dict] = {}
        # This turn's web searches completed with no results, whose outcome is read from the
        # thread's record (``_settle``), by item id; and each thread's record (``path``) with
        # how far it was read.
        self._unsettled: dict[str, dict] = {}
        self._records: dict[str, Path] = {}
        self._read_to: dict[str, int] = {}
        self._over: dict[str, dict] = {}
        # This turn's searches as Haskap answered the search hook (``_gate``):
        # allowed (counted then), and refused before they were sent.
        self._permitted: set[str] = set()
        self._refused: dict[str, dict] = {}
        self._gate_lock = threading.Lock()
        # The hook command, once Codex trusts it (``_trust_gate``).
        self.gate = ""
        self.declined: list[str] = []
        # The MCP servers the runtime reported starting, by name: only
        # Haskap's should ever appear.
        self.mcp_servers: dict[str, str] = {}
        # How it was started, for the record: its sandbox, the one directory
        # it may write, the sockets it was given and its MCP command.
        self.boundary: dict = {}
        # Turned off (``cut``): the process is killed and no other starts.
        self._cut = False
        self._plock = threading.Lock()

    # The connection was turned off: kills the app-server's process tree and returns once
    # none is left; no process starts after this. A request already written is not
    # recalled.
    def cut(self) -> None:
        from harness.runtime import switchgate

        with self._plock:
            self._cut = True
            p = self.proc
        if p is not None:
            switchgate.kill_tree(p)

    # After ``cut`` on a Disconnect: drops the access token held for the process and
    # removes the session's working directory and any ``auth.json`` Codex could have
    # written in its home.
    def purge(self) -> None:
        self._token = ""
        file_lock.rmtree(self.workdir, ignore_errors=True)
        (self.home / "auth.json").unlink(missing_ok=True)

    # ---- process

    # Starts the app-server in its sandbox and initialises it: writes Haskap's
    # ``config.toml``, removes instruction and hook files from the home, writes the MCP
    # bridge and (when granted) the search hook, which strict limits check first
    # (``search_gate_check``) and withdraw on failure; then trusts the hook.
    # Returns: The ``initialize`` answer.
    # Errors: RuntimeUnavailable (not installed, no sandbox, turned off, a foreign hook,
    #   no answer, no model listing in time or of the shape Haskap knows); RpcError
    #   through ``request``.
    # Side effects: Starts the process through ``launcher.spawn`` and its reader threads.
    def start(self) -> dict:
        from harness.subscription import native_codex
        if native_codex.enabled():
            # Before anything is written or started: a native workflow session
            # runs only while the Mac's sandbox passes every control
            # (native_codex.readiness); NOT READY refuses, with nothing weaker instead.
            native_codex.require_ready()
        if native_codex.enabled() and self.search:
            self.withdrawn = "Native Codex provider search is unavailable until its hook boundary is verified."
            self.search = self.hosted = False
        self.home.mkdir(parents=True, exist_ok=True)
        self.workdir.mkdir(parents=True, exist_ok=True)
        catalog = model_catalog(self.home, hosted=self.hosted)
        # Haskap's own configuration file, so nothing else in the runtime's
        # home can add a server, a hook or a provider to what it is given.
        (self.home / "config.toml").write_text(CONFIG_TOML, encoding="utf-8")
        # Codex reads instructions from its home whatever project_doc_max_bytes
        # says (found by tests/security/test_subscription_boundary.py); the role's
        # instructions are the only ones it gets.
        for name in OWN_FILES_REMOVED:
            target = self.home / name
            if target.is_dir() and not target.is_symlink():
                file_lock.rmtree(target, ignore_errors=True)
            else:
                target.unlink(missing_ok=True)
        mcp = None
        wrap: list[str] = []
        mcp_env: dict[str, str] = {}
        if self.tools_socket is not None:
            bridge = self.home / "mcp_bridge.py"
            bridge.write_text(BRIDGE.read_text(encoding="utf-8"), encoding="utf-8")
            # Codex hands its own environment to some MCP children; the
            # bridge needs nothing of it, least of all the token.
            mcp = {"command": system_python(), "args": ["-I", str(bridge), str(self.tools_socket)],
                   "env": {"ACCESS_TOKEN": ""}}
            if native_codex.enabled():
                mcp = {"command": "/usr/bin/env", "args": ["-i", system_python(), "-I", str(bridge), str(self.tools_socket)]}
            elif sys.platform == "win32":
                # Codex's stdio servers cannot start in Windows' sandbox: the tools are served
                # over HTTP in it, by the program that starts Codex there (codex_mcp_http).
                import secrets

                from harness.runtime import windows_jail

                http = self.home / HTTP_BRIDGE.name
                http.write_text(HTTP_BRIDGE.read_text(encoding="utf-8"), encoding="utf-8")
                port = windows_jail.free_port()
                mcp = {"url": f"http://127.0.0.1:{port}/mcp",
                       "bearer_token_env_var": MCP_TOKEN_ENV}
                mcp_env = {MCP_TOKEN_ENV: secrets.token_hex(32)}
                wrap = [system_python(), "-I", str(http), str(self.home), str(self.tools_socket),
                        str(port), "--"]
        gate = ""
        if self.search and not self.hosted:
            # Haskap's search hook, in the runtime's home (all it sees of
            # Haskap), asking in its gate directory (``_gate``).
            from harness.subscription import search_gate_check

            hook = self.home / GATE_HOOK.name
            hook.write_text(GATE_HOOK.read_text(encoding="utf-8"), encoding="utf-8")
            gate = search_gate_check.hook_command((system_python(), "-I", str(hook),
                                                   str(self.home / GATE_DIR)),
                                                  windows_shell="powershell")
            if self.search_strict:
                # The hook answers a check, run as Codex runs it, or this
                # session searches not at all (``search_gate_check``).

                exe_dir = binary().parent
                why = search_gate_check.check(
                    gate, self.home / GATE_DIR, tool_name=GATE_TOOL, id_key="tool_use_id",
                    jail=lambda a: jail_argv(a, home=self.home, workdir=self.workdir,
                                             binary_dir=exe_dir))
                if why:
                    self.withdrawn, self.search, gate = why, False, ""
        self.gate = ""
        # The token, in this child's environment and nowhere else.
        exe = binary()
        argv = self._jail([*wrap, str(exe), "app-server", "--listen", "stdio://",
                           *config_args(base_url=self._base_url, catalog=catalog, mcp=mcp,
                                        search=self.search, search_mode=self.search_mode,
                                        gate=gate, hosted=self.hosted,
                                        compaction=(self.context.settings
                                                    if self.context is not None else None),
                                        provider=self.PROVIDER,
                                        provider_name=self.PROVIDER_NAME)],
                          binary_dir=exe.parent)
        # The proxy of its Windows way out, made by ``_jail`` (none elsewhere).
        env = _base_env(self.home, ACCESS_TOKEN=self._token, **self._way_env(), **mcp_env)
        self.boundary = {"sandbox": Path(argv[0]).name, "writable": str(self.home),
                         "sockets": [str(self.tools_socket)] if self.tools_socket else [],
                         "mcp_command": ([Path(wrap[0]).name, *wrap[1:3]] if wrap else
                                         [Path(mcp["command"]).name, *mcp["args"][:2]]
                                         if mcp else []),
                         # Codex documents no setting for the output limit
                         # (learn.chatgpt.com/docs/config-file/config-reference,
                         # read 2026-10-11): ``HASKAP_MAX_OUTPUT_TOKENS`` is not
                         # applied on the ChatGPT plan.
                         "max_output_tokens": None,
                         **({"context": {"behaviour": self.context.behaviour,
                                         "working": self.context.working,
                                         "settings": dict(self.context.settings)}}
                            if self.context is not None else {}),
                         "web_search": self.search_mode if self.search else "disabled",
                         **({"search_strict": True} if self.search_strict else {}),
                         **({"search_withdrawn": self.withdrawn} if self.withdrawn else {})}
        if native_codex.enabled():
            self.boundary.update(native_macos=True, cli_version=version(),
                                 executable_sha256=native_codex.BINARY_SHA256,
                                 credential_owner="haskap-oauth-broker", native_config_verified=False)
        with self._plock:
            if self._cut:
                raise RuntimeUnavailable("the connection was turned off")
            # From the launcher thread: a Codex started again mid-session
            # (``_withdraw``) is started from a turn's thread, which the
            # sandbox would die with (``launcher``).
            from harness.subscription import launcher

            self.proc = launcher.spawn(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE,
                                       base_env=env, cwd=str(self.workdir),
                                       text=True, encoding="utf-8", bufsize=1,
                                       start_new_session=True)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        info = self.request("initialize", {"clientInfo": {
            "name": CLIENT_NAME, "title": CLIENT_TITLE, "version": _haskap_version()}}, timeout=60)
        self._send({"jsonrpc": "2.0", "method": "initialized"})
        if native_codex.enabled():
            try:
                native_codex.verify_configuration(self)
            except Exception as exc:
                self.close()
                raise RuntimeUnavailable("Native Codex could not verify its effective isolated configuration; no model request was sent.") from exc
        if gate:
            self._trust_gate(gate)
            if self.search_strict and not self.gate:
                # Codex would run its search without the hook: started again
                # without search (``_withdraw``).
                self._withdraw(str(self.boundary.get("search_gate") or "no search hook"))
                return self._info
        self._info = info
        return info

    # Returns: ``argv`` in the session's sandbox (``jail_argv``: its home, working directory,
    #   ``binary_dir`` and tools socket). A subclass may confine it further.
    # Errors: RuntimeUnavailable through ``jail_argv``.
    def _jail(self, argv: list[str], *, binary_dir: Path) -> list[str]:
        return jail_argv(argv, home=self.home, workdir=self.workdir, binary_dir=binary_dir,
                         sockets=[self.tools_socket] if self.tools_socket is not None else [],
                         forward=self._windows_way())

    # Windows only (None elsewhere, where the sandbox shares the host's network): the
    # session's one way out of its sandbox, made at its first start and kept until ``close``.
    # To an endpoint on this computer's loopback (a local stand-in) a relay to that port alone
    # (zai_gate.LoopbackRelay), reached at the same address in the sandbox, which the Windows
    # jail rewrites to its forwarder's; to any other an allow-list gate for the endpoint's
    # host alone, on 443 (zai_gate.Gate), reached as the proxy (``_way_env``). Codex is given
    # its token by Haskap and sends every request to that endpoint, so it needs no other host.
    # Returns: The jail.Forward, or None off Windows.
    # Errors: RuntimeUnavailable for an endpoint with no host.
    def _windows_way(self):
        import sys

        if sys.platform != "win32":
            return None
        from urllib.parse import urlsplit

        from harness.runtime import jail
        from harness.subscription import claude_code as cc
        from harness.subscription import zai_gate

        if self._way is None:
            u = urlsplit(self._base_url)
            host = (u.hostname or "").lower()
            if not host:
                raise RuntimeUnavailable(f"Codex's endpoint {self._base_url!r} names no host")
            if host in zai_gate.LOOPBACK:
                port = u.port or (443 if u.scheme == "https" else 80)
                self._way, self._way_port = zai_gate.LoopbackRelay(host, port), port
            else:
                self._way, self._way_port = zai_gate.Gate((host,)), cc.STANDIN_PORT
        return jail.Forward(socket=Path(self._way.path), forwarder=cc.FORWARD,
                            port=self._way_port, python=system_python())

    # Returns: The proxy variables that send Codex's requests to the gate ``_jail`` made on
    #   Windows (``_windows_way``); none for a loopback relay, which Codex reaches at its endpoint's
    #   own address, or off Windows.
    def _way_env(self) -> dict[str, str]:
        from harness.subscription import zai_gate

        if self._way is None or isinstance(self._way, zai_gate.LoopbackRelay):
            return {}
        proxy = f"http://127.0.0.1:{self._way_port}"
        # Haskap's tools over HTTP in its sandbox (Windows: codex_mcp_http) are on loopback,
        # never through the gate.
        local = "127.0.0.1,localhost"
        return {"HTTPS_PROXY": proxy, "HTTP_PROXY": proxy, "NO_PROXY": local, "no_proxy": local}

    # Closes the Windows way out (``_windows_way``), if one was made.
    def _close_way(self) -> None:
        way, self._way = self._way, None
        if way is not None:
            way.close()

    # Turns search off for the rest of this session (strict limits): Codex's search
    # setting is fixed for a running process, so it is closed, started again without
    # search, and ``thread_id`` resumed in it.
    def _withdraw(self, why: str, thread_id: str = "") -> None:
        self.withdrawn, self._gate_failed = why, ""
        self.close()
        self.search, self.gate = False, ""
        self._events = queue.Queue()
        self.start()
        if thread_id in self._threads:
            model, instructions = self._threads[thread_id]
            self.resume_thread(thread_id, model=model, instructions=instructions)

    # Marks Haskap's search hook trusted in Codex's configuration (Codex runs a hook only
    # once its hash is trusted), and nothing else. Sets ``gate`` when trusted; otherwise
    # ``boundary["search_gate"]`` says why.
    # Errors: RuntimeUnavailable (after closing) when Codex would run any other trusted
    #   or managed hook.
    def _trust_gate(self, command: str) -> None:
        # Haskap's hook entries from ``hooks/list``; fails the start on any foreign enabled
        # hook that is trusted or managed.
        def ours() -> list[dict]:
            got = self.request("hooks/list", {}, timeout=60)
            hooks = [h for d in (got or {}).get("data") or () for h in d.get("hooks") or ()]
            foreign = [h for h in hooks if h.get("command") != command and h.get("enabled")
                       and (h.get("isManaged") or h.get("trustStatus") == "trusted")]
            if foreign:
                self.close()
                raise RuntimeUnavailable("Codex would run a hook Haskap did not write ("
                                         + str(foreign[0].get("sourcePath") or "")[:200]
                                         + "); not starting it")
            return [h for h in hooks if h.get("command") == command
                    and h.get("eventName") == "preToolUse" and h.get("key")]

        try:
            mine = ours()
            if mine and any(h.get("trustStatus") != "trusted" for h in mine):
                self.request("config/batchWrite", {"edits": [
                    {"keyPath": f'hooks.state.{_toml(h["key"])}.trusted_hash',
                     "value": h.get("currentHash"), "mergeStrategy": "upsert"} for h in mine],
                    "reloadUserConfig": True}, timeout=60)
                mine = ours()
            trusted = bool(mine) and all(h.get("trustStatus") == "trusted" for h in mine)
            why = "" if trusted else "Codex did not list Haskap's search hook as trusted"
        except RpcError as exc:
            trusted, why = False, str(exc)[:200]
        if trusted:
            self.gate = command
        self.boundary["search_gate"] = "hook" if trusted else f"unavailable: {why}"

    # Closes the app-server's input and waits 5 s for it to end; then kills its process tree
    # and returns once none of it is left (switchgate.kill_tree).
    def close(self) -> None:
        p, self.proc = self.proc, None
        if p is None:
            self._close_way()
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # Not only its process group: the sandbox's own process (pid 1 of its namespace) is
            # in a session of its own (``--new-session``) and would end only after this
            # returned, through its parent-death signal.
            from harness.runtime import switchgate

            switchgate.kill_tree(p)
        self._close_way()

    # Whether the app-server process is running.
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # ---- wire

    # Writes one JSON-RPC line under the write lock.
    # Errors: RuntimeUnavailable when the process is not running.
    def _send(self, msg: dict) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeUnavailable("the Codex runtime is not running")
        with self._wlock:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()

    # Sends a JSON-RPC request and waits for its answer.
    # Returns: Its ``result``.
    # Errors: RpcError for an error answer (also when the runtime exits meanwhile);
    #   RuntimeUnavailable when none comes within ``timeout`` or it is not running.
    def request(self, method: str, params: dict, timeout: float = 120):
        done: tuple[threading.Event, list] = (threading.Event(), [])
        with self._tag:
            self._next += 1
            rid = self._next
            self._pending[rid] = done
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        except BaseException:
            self._pending.pop(rid, None)
            raise
        if not done[0].wait(timeout):
            self._pending.pop(rid, None)
            raise RuntimeUnavailable(f"the Codex runtime did not answer {method}")
        msg = done[1][0]
        if "error" in msg:
            raise RpcError(method, msg["error"])
        return msg.get("result")

    # Reads the app-server's output until it ends: answers its requests (``_answer``),
    # hands responses to waiting requests, keeps MCP server statuses and rate-limit
    # windows (a window reported as null keeps the earlier one), and queues notifications
    # for the turn. At the end queues ``_exit`` and fails every pending request.
    def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        # This process's own queue: one started again (``_withdraw``) reads a new one.
        events = self._events
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "id" in msg and "method" in msg:
                self._answer(msg)
            elif "id" in msg:
                waiting = self._pending.pop(msg["id"], None)
                if waiting is not None:
                    waiting[1].append(msg)
                    waiting[0].set()
            else:
                if msg.get("method") == "mcpServer/startupStatus/updated":
                    prm = msg.get("params") or {}
                    self.mcp_servers[str(prm.get("name"))] = str(prm.get("status"))
                if msg.get("method") == "account/rateLimits/updated":
                    # A response without rate-limit headers reports its
                    # windows as null; the window an earlier response in this
                    # session reported (an absolute reset time) is kept.
                    new = dict((msg.get("params") or {}).get("rateLimits") or {})
                    for k in ("primary", "secondary"):
                        if new.get(k) is None and self.rate_limits.get(k):
                            new[k] = self.rate_limits[k]
                    self.rate_limits = new
                events.put(msg)
        events.put({"method": "_exit"})
        for rid, waiting in list(self._pending.items()):
            waiting[1].append({"error": {"message": "the Codex runtime exited"}})
            waiting[0].set()

    # Keeps the last 40 stderr lines and counts them all.
    def _read_err(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.rstrip()[:1200]])[-40:]
            self.stderr_lines += 1

    # Answers the runtime's own requests: every approval, elicitation, user-input and
    # client tool request is declined; any other method gets error -32601.
    def _answer(self, msg: dict) -> None:
        method = msg.get("method", "")
        self.declined.append(method)
        result: dict | None
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            result = {"decision": "decline"}
        elif method in ("execCommandApproval", "applyPatchApproval"):
            result = {"decision": "denied"}
        elif method == "item/permissions/requestApproval":
            result = {"permissions": {}}
        elif method == "mcpServer/elicitation/request":
            result = {"action": "decline"}
        elif method == "item/tool/requestUserInput":
            result = {"answers": {}}
        elif method == "item/tool/call":
            result = {"success": False, "contentItems": [
                {"type": "inputText", "text": "This tool is not available."}]}
        else:
            self._send({"jsonrpc": "2.0", "id": msg["id"],
                        "error": {"code": -32601, "message": "not supported by Haskap"}})
            return
        self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    # ---- threads and turns

    # Starts a Codex thread (``thread/start``) with the role's instructions.
    # Returns: The thread. Errors: through ``request``.
    def start_thread(self, *, model: str, instructions: str) -> dict:
        from harness.subscription import native_codex
        if native_codex.enabled() and not self.boundary.get("native_config_verified"):
            raise RuntimeUnavailable("Native Codex configuration is not verified; no thread was started.")
        self._hosted_check(model)
        res = self.request("thread/start", {
            "model": model, "cwd": str(self.workdir), "approvalPolicy": "never",
            "sandbox": "read-only", "baseInstructions": instructions, "ephemeral": False})
        self._threads[str(res["thread"]["id"])] = (model, instructions)
        self._note_record(res["thread"])
        return res["thread"]

    # Resumes a kept thread (``thread/resume``) without its earlier turns' items.
    # Returns: The thread. Errors: through ``request``.
    def resume_thread(self, thread_id: str, *, model: str, instructions: str) -> dict:
        from harness.subscription import native_codex
        if native_codex.enabled() and not self.boundary.get("native_config_verified"):
            raise RuntimeUnavailable("Native Codex configuration is not verified; no thread was resumed.")
        self._hosted_check(model)
        params = {"threadId": thread_id, "model": model, "cwd": str(self.workdir),
                  "approvalPolicy": "never", "sandbox": "read-only",
                  "baseInstructions": instructions, "excludeTurns": True}
        if not self.search:
            # Codex 0.171 resumes a thread with the search setting it was started with
            # (tests/subscriptions/test_search_strict.py): a session without search says so
            # for the resumed thread too.
            params["config"] = {"web_search": "disabled"}
        res = self.request("thread/resume", params)
        self._threads[str(thread_id)] = (model, instructions)
        self._note_record(res["thread"])
        return res["thread"]

    # Keeps where Codex records ``thread`` (its ``path``, the thread's rollout), when that lies
    # in this session's own home; a path elsewhere, or none, is not kept.
    def _note_record(self, thread: dict) -> None:
        path, tid = (thread or {}).get("path"), str((thread or {}).get("id") or "")
        if not path or not tid:
            return
        with contextlib.suppress(OSError, ValueError):
            real = Path(str(path)).resolve()
            if self.home.resolve() in real.parents:
                self._records[tid] = real

    # Under strict search limits, withdraws search for a model whose search is OpenAI's
    # hosted tool, which never asks the hook (``routes.strict_refusal``, best effort).
    def _hosted_check(self, model: str) -> None:
        if self.search and self.search_strict:
            from harness.providers.search import routes

            why = routes.strict_refusal(routes.CHATGPT, model)
            if why:
                self._withdraw(why)

    # The directory the search hook asks in for ``thread_id`` (Codex gives the hook the
    # thread id as its ``session_id``), made and emptied for this turn; None without a
    # trusted hook or for an unsafe id.
    def _gate_dir(self, thread_id: str) -> Path | None:
        if not self.gate or not thread_id or "/" in thread_id or thread_id in (".", ".."):
            return None
        here = self.home / GATE_DIR / thread_id
        file_lock.mkdir_private(here, parents=True, exist_ok=True)
        for old in here.iterdir():
            old.unlink(missing_ok=True)
        return here

    # Answers the search hook's questions during a turn until ``stop``: a search is
    # allowed while the session's allowance (and the run's shared searches) has room for
    # all its queries, taken as it is allowed, before Codex sends it; a late, foreign or
    # repeated question, or one past the allowance, gets the refusal text. Answers are
    # written atomically.
    def _gate(self, here: Path, stop: threading.Event) -> None:
        while True:
            for ask in sorted(here.glob("ask-*.json")):
                answer = here / ("answer-" + ask.name[len("ask-"):-len(".json")])
                if answer.exists():
                    continue
                try:
                    q = json.loads(ask.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                cid = str(q.get("tool_call_id") or "")
                args = q.get("tool_input") if isinstance(q.get("tool_input"), dict) else {}
                from harness.subscription import search_gate_check

                n = _gate_queries(args)
                with self._gate_lock:
                    # Too late for the hook to read a yes: refused, nothing taken.
                    ok = (not search_gate_check.late(ask) and q.get("tool_name") == GATE_TOOL
                          and bool(cid)
                          and cid not in self._permitted and cid not in self._refused
                          and self.allowance.start(cid, n))
                    if ok:
                        self._permitted.add(cid)
                    elif cid:
                        self._refused[cid] = {"id": cid, "query": _gate_query(args),
                                              "run": self.allowance.why == "run"}
                    # A call listing more queries than are left: how many it may list.
                    left = self.allowance.left() if not ok and n > 1 else 0
                tmp = answer.with_suffix(".tmp")
                tmp.write_text("allow" if ok else self.allowance.note(left), encoding="utf-8")
                tmp.replace(answer)
            if stop.wait(0.02):
                return

    # Adds each search the hook refused this turn to the turn's items as refused before
    # it was sent (``search_cap.limit_item``, ``sent: false``).
    def _gate_refusals(self, out: TurnResult) -> None:
        from harness.subscription import search_cap

        with self._gate_lock:
            refused, self._refused = dict(self._refused), {}
        for started in refused.values():
            item = search_cap.limit_item(started, int(self.allowance.cap or 0), asked=True,
                                         run=bool(started.get("run")))
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)
        if refused:
            self.boundary["search_allowance"] = {**self.boundary.get("search_allowance", {}),
                                                 **self.allowance.view(), "enforced_by": "hook"}

    # How long a turn ended at the idle bound waits for the runtime to report
    # it ended (its ``turn/completed``), so what it finished is recorded.
    IDLE_SETTLE_SECONDS = 15.0

    # Asks Codex to interrupt the turn; a failure to ask is ignored.
    def interrupt(self, thread_id: str, turn_id: str) -> None:
        try:
            self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=30)
        except (RpcError, RuntimeUnavailable):
            pass

    # Runs one turn: under strict search limits first withdraws search when the hook
    # failed open or none is left; answers the search hook on its own thread for the
    # turn; afterwards adds failed, stopped and refused searches to the items and records
    # how the answer was collected.
    # Returns: The TurnResult; failures during the turn are in it.
    # Errors: RpcError or RuntimeUnavailable through starting the turn or a restart.
    # ``on_text``, when given, gets the reply so far as Codex streams it (``_run_turn``); a turn
    # without it, or an app-server that streams nothing, is exactly as before.
    def run_turn(self, thread_id: str, inputs: list[dict], *, output_schema: dict | None,
                 effort: str | None = None, timeout: float = 5400,
                 cancelled=lambda: False, max_requests: int | None = None,
                 idle_seconds: float | None = None, on_text=None) -> TurnResult:
        from harness.subscription import native_codex
        if native_codex.enabled() and not self.boundary.get("native_config_verified"):
            raise RuntimeUnavailable("Native Codex configuration is not verified; no model request was sent.")
        if self.search and self.search_strict:
            # Strict limits: the hook failed open in an earlier turn, or no
            # search is left for this session: none from now on.
            left = self.allowance.left()
            why = self._gate_failed or ("no search is left for this session"
                                        if left is not None and left <= 0 else "")
            if why:
                self._withdraw(why, thread_id)
        self._seen = {"messages": 0, "foreign_updates": 0}
        self.boundary.pop("idle", None)
        self._searching: dict[str, dict] = {}
        self._unsettled, self._citations, self._hosted_done = {}, [], []
        # Only what this turn adds to the thread's record is read (``_settle``).
        record = self._records.get(str(thread_id))
        if record is not None:
            try:
                self._read_to[str(thread_id)] = record.stat().st_size
            except OSError:
                self._read_to[str(thread_id)] = 0
        # This turn's searches stopped at the allowance, by item id.
        self._over: dict[str, dict] = {}
        err_mark = self.stderr_lines
        with self._gate_lock:
            self._permitted, self._refused = set(), {}
        gate_stop = threading.Event()
        here = self._gate_dir(thread_id)
        if here is not None:
            threading.Thread(target=self._gate, args=(here, gate_stop), daemon=True).start()
        try:
            out = self._run_turn(thread_id, inputs, output_schema=output_schema, effort=effort,
                                 timeout=timeout, cancelled=cancelled,
                                 max_requests=max_requests, idle_seconds=idle_seconds,
                                 on_text=on_text)
        finally:
            gate_stop.set()
        self._settle(str(thread_id), wait=self.SEARCH_REASON_WAIT_SECONDS, final=True)
        self._search_failures(out, err_mark)
        self._stopped_searches(out)
        self._gate_refusals(out)
        # How the answer was collected: the turn's last completed agent
        # message, read up to the turn's own ``turn/completed``.
        out.collection = {"source": "agentMessage" if self._seen["messages"] else "none",
                          "turn": out.turn_id, "messages": self._seen["messages"],
                          "chars": len(out.text),
                          "turn_completed": bool(self._seen.get("completed")),
                          "foreign_updates": self._seen["foreign_updates"]}
        self.boundary["collection"] = out.collection
        return out

    # How long a turn that left a search unfinished waits for the runtime's
    # stderr to say why (it is written beside the turn's events, not in them).
    SEARCH_REASON_WAIT_SECONDS = 1.0

    # Adds each web search the runtime started this turn and never completed as a failed
    # ``webSearch`` item, with the provider's reason from stderr when it appears within
    # ``SEARCH_REASON_WAIT_SECONDS`` (Codex 0.160 failed the call there and never completed
    # the item; 0.171 completes it with no results, which ``_settle`` reads).
    def _search_failures(self, out: TurnResult, err_mark: int) -> None:
        left = [i for i in getattr(self, "_searching", {}).values()]
        self._searching = {}
        if not left:
            return
        from harness.providers.search import refusals

        # The stderr lines written since the turn started.
        def since() -> list[str]:
            n = self.stderr_lines - err_mark
            return list(self.stderr_tail[-n:]) if n > 0 else []

        reason = refusals.reason_from(since())
        deadline = time.monotonic() + self.SEARCH_REASON_WAIT_SECONDS
        while not reason and time.monotonic() < deadline:
            time.sleep(0.1)
            reason = refusals.reason_from(since())
        if not reason:
            err = out.error or {}
            reason = refusals.clean(str(err.get("message") or "")) or (
                "the search never completed and Codex reported no reason")
        for started in left:
            item = {"type": SEARCH_ITEM, "id": started.get("id"),
                    "query": started.get("query") or "", "action": started.get("action"),
                    "results": None, "status": "failed",
                    "error": {"message": reason, "codexErrorInfo": "haskapSearchIncomplete"}}
            self.allowance.stamp(item)
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)

    # How a search Codex completed with no results ended, read from the thread's record.
    # Codex 0.171 completes a standalone search the provider refused, or that failed, as a
    # ``webSearch`` item with ``results`` null, the same as one that ran and returned none: the
    # error goes only to the model, as the call's output (codex-rs ext/web-search/src/tool.rs
    # at rust-v0.171.0). Codex records that output in the thread's rollout (the Thread's
    # ``path``): a ``function_call_output`` whose ``output`` is a list of content items when
    # the search ran, and the error text when it did not (ext/web-search/src/output.rs,
    # protocol FunctionCallOutputBody); a hosted search is a ``web_search_call`` with its
    # ``status``, and Codex drops its results: the links OpenAI cited are in the answer's
    # record (``url_citation`` annotations), so one that ran is settled at the turn's end,
    # with them as its results (the turn's first one's; none is ever read from the answer's
    # text). Each item settled here is passed to ``on_item`` then, once.
    # Inputs: ``wait`` seconds to wait for the record to say; ``final``: what is still not
    #   said after that is recorded as failed, never as a search that ran.
    def _settle(self, thread_id: str, *, wait: float = 0.0, final: bool = False) -> None:
        if not self._unsettled:
            return
        deadline = time.monotonic() + wait
        while True:
            for payload in self._record_lines(thread_id):
                kind = payload.get("type")
                if kind == "function_call_output":
                    cid, output = str(payload.get("call_id") or ""), payload.get("output")
                    if cid in self._unsettled:
                        ran = isinstance(output, list)
                        self._settled(cid, ran, "" if ran else _search_error(output))
                elif kind == "web_search_call":
                    cid, status = str(payload.get("id") or ""), str(payload.get("status") or "")
                    if cid in self._unsettled and status == "completed":
                        if cid not in self._hosted_done:
                            self._hosted_done.append(cid)
                    elif cid in self._unsettled and status:
                        self._settled(cid, False, f"OpenAI's hosted search ended {status}")
                elif kind == "message" and payload.get("role") == "assistant":
                    self._citations += _cited(payload)
            left = set(self._unsettled) - set(self._hosted_done)
            if time.monotonic() >= deadline or (
                    not left and (self._citations or not self._hosted_done)):
                break
            time.sleep(0.05)
        if final:
            from harness.providers.search import native

            # (A page the model opened within the hosted tool is no search: no results of its own.)
            first = next((c for c in self._hosted_done
                          if native.is_search(self._unsettled.get(c) or {})), "")
            if first:
                self._unsettled[first]["results"] = list(self._citations)
            for cid in self._hosted_done:
                self._settled(cid, True, "")
            for cid in list(self._unsettled):
                self._settled(cid, False, "Codex reported this search with no results and "
                                          "recorded no outcome for it")

    # Records how the unsettled search ``cid`` ended: ran (``completed``), or ``failed``
    # with ``reason``; then passes it to ``on_item``.
    def _settled(self, cid: str, ran: bool, reason: str) -> None:
        item = self._unsettled.pop(cid, None)
        if item is None:
            return
        if ran:
            item["status"] = "completed"
        else:
            item.update(status="failed", error={"message": reason,
                                                "codexErrorInfo": SEARCH_FAILED})
        if self.on_item is not None:
            self.on_item(item)

    # The response items this turn added to ``thread_id``'s record since it was last read
    # (whole lines only; at most RECORD_READ_BYTES at a time); none without a record.
    def _record_lines(self, thread_id: str) -> list[dict]:
        path = self._records.get(thread_id)
        if path is None:
            return []
        start = self._read_to.get(thread_id, 0)
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                data = fh.read(RECORD_READ_BYTES)
        except OSError:
            return []
        end = data.rfind(b"\n")
        if end < 0:
            return []
        self._read_to[thread_id] = start + end + 1
        out = []
        for line in data[:end].splitlines():
            with contextlib.suppress(ValueError):
                rec = json.loads(line)
                if isinstance(rec, dict) and rec.get("type") == "response_item" \
                        and isinstance(rec.get("payload"), dict):
                    out.append(rec["payload"])
        return out

    # Whether a web search the runtime started may go on: one the hook already allowed,
    # or one within the allowance (counted here). Past it, or under strict limits one that
    # did not ask the hook, the turn is interrupted once and the search is kept for
    # ``_stopped_searches`` with no results.
    def _allowed(self, started: dict, out: TurnResult, thread_id: str) -> bool:
        from harness.providers.search import native
        from harness.subscription import search_cap

        if not native.is_search(started):
            return True     # a page opened or searched within: not a search
        with self._gate_lock:
            if str(started.get("id") or "") in self._permitted:
                return True     # allowed (and counted) when the hook asked
            if self.gate:
                # Run without asking the hook: OpenAI's hosted search, or a
                # hook Codex could not run. Counted here.
                gate = self.boundary.setdefault("search_gate_unasked", 0)
                self.boundary["search_gate_unasked"] = gate + 1
            if self.gate and self.search_strict:
                # Strict limits, where only a hook-asking model searches: the
                # hook failed open. The turn stops here, its results unused,
                # and the session's search is turned off (``run_turn``).
                self._gate_failed = "a search ran without asking Haskap's search hook"
                self._over[str(started.get("id") or "")] = {**dict(started), "gate": True}
                self.boundary["search_gate"] = "failed: " + self._gate_failed
                if not out.error and out.status == "inProgress":
                    self.interrupt(thread_id, out.turn_id)
                    out.error = {"message": search_cap.GATE_MESSAGE,
                                 "codexErrorInfo": search_cap.CODE}
                return False
            within = self.allowance.start(str(started.get("id") or ""))
        if within:
            return True
        cap = int(self.allowance.cap or 0)
        # On the record when the turn ends (``_stopped_searches``), with the
        # query if the runtime reports it after the stop (a started item
        # names none).
        self._over[str(started.get("id") or "")] = dict(started)
        self.boundary["search_allowance"] = {**self.boundary.get("search_allowance", {}),
                                             **self.allowance.view(), "enforced_by": "interrupt"}
        self._over[str(started.get("id") or "")]["run"] = self.allowance.why == "run"
        if not out.error and out.status == "inProgress":
            self.interrupt(thread_id, out.turn_id)
            out.error = {"message": search_cap.message(cap), "codexErrorInfo": search_cap.CODE}
        return False

    # Adds each search stopped past the allowance this turn to the items
    # (``search_cap.limit_item``), with its query when known.
    def _stopped_searches(self, out: TurnResult) -> None:
        from harness.subscription import search_cap

        over, self._over = getattr(self, "_over", {}), {}
        for started in over.values():
            item = search_cap.limit_item(started, int(self.allowance.cap or 0),
                                         run=bool(started.get("run")),
                                         gate=bool(started.get("gate")))
            out.items.append(item)
            if self.on_item is not None:
                self.on_item(item)

    # The turn itself: ``turn/start``, then this turn's notifications until
    # ``turn/completed``. Counts each model request from token usage updates (a
    # compaction's repeated updates are not requests) and interrupts the turn at the
    # request bound (once the bound request asked for a tool), after ``idle_seconds``
    # without an event (then waits ``IDLE_SETTLE_SECONDS`` for the end), at ``timeout``,
    # on ``cancelled()``, for a search past the allowance, and fails it for a search the
    # session was not granted. Haskap's own stop codes are kept over the runtime's
    # interrupted status.
    # ``on_text`` gets the reply so far from the app-server's ``item/agentMessage/delta``
    # notifications ({threadId, turnId, itemId, delta}: the pinned 0.171.0's schema, codex
    # app-server generate-json-schema), which it sends anyway and the turn used to pass over:
    # each agent message starts the draft again, since the turn's answer is its last one. A
    # delta of another turn, or one without its text, is skipped; with none, it is never called.
    # Returns: The TurnResult.
    # Errors: RpcError or RuntimeUnavailable through ``turn/start``.
    def _run_turn(self, thread_id: str, inputs: list[dict], *, output_schema: dict | None,
                  effort: str | None, timeout: float, cancelled,
                  max_requests: int | None, idle_seconds: float | None = None,
                  on_text=None) -> TurnResult:
        from harness.subscription import draft_text

        draft = draft_text.Draft(on_text)
        params = {"threadId": thread_id, "input": inputs}
        if output_schema is not None:
            params["outputSchema"] = output_schema
        if effort:
            params["effort"] = effort
        before: dict | None = None
        # Inside a compaction the runtime sends three usage updates for its one
        # request: the last one again, the compaction's, and a reset of
        # ``last`` (observed with 0.160.0); only one whose total grew is a request.
        compacting: dict | None = None
        turn = self.request("turn/start", params)["turn"]
        out = TurnResult(turn_id=turn["id"], status="inProgress")
        deadline = time.monotonic() + timeout
        # At the request bound the turn may still end with that request's
        # answer; it is stopped once that request asked for a tool, since the
        # model's next request would follow the tool's result.
        acted = at_bound = False

        # Interrupts the turn at the request bound, once, with error ``haskapRequestBound``.
        def stop_at_bound() -> None:
            if not out.error and out.status == "inProgress":
                self.interrupt(thread_id, out.turn_id)
                out.error = {"message": f"stopped at the request bound of {max_requests}",
                             "codexErrorInfo": "haskapRequestBound"}

        # No event of this turn for ``idle_seconds`` (harness.subscription.
        # idle_bound): the turn is interrupted and ends as a dropped connection.
        # Its ``turn/completed`` is waited for a short while, so what it finished
        # is on the record; a runtime that never sends it is not waited for.
        from harness.subscription import idle_bound

        watch = idle_bound.Watch(idle_seconds)
        settle_until: float | None = None
        while True:
            if cancelled():
                self.interrupt(thread_id, out.turn_id)
                cancelled = lambda: False
            if watch.due() and not out.error and out.status == "inProgress":
                fired = watch.fire()
                self.boundary["idle"] = fired
                self.interrupt(thread_id, out.turn_id)
                out.error = {"message": idle_bound.message(fired["bound_seconds"]),
                             "codexErrorInfo": idle_bound.CODE, "haskapIdle": fired}
                settle_until = time.monotonic() + self.IDLE_SETTLE_SECONDS
            if settle_until is not None and time.monotonic() > settle_until:
                out.status = "failed"
                out.rate_limits = dict(self.rate_limits)
                return out
            # A search completed with no results: its outcome as soon as the record says it.
            self._settle(thread_id)
            # The last delta of a burst, passed on once its quarter second is up.
            draft.tick()
            try:
                msg = self._events.get(timeout=1)
            except queue.Empty:
                if time.monotonic() > deadline:
                    self.interrupt(thread_id, out.turn_id)
                    out.status, out.error = "failed", {"message": "the turn exceeded its time limit",
                                                       "codexErrorInfo": "haskapTimeout"}
                    return out
                continue
            method, params_ = msg.get("method"), msg.get("params") or {}
            if method == "_exit":
                out.status = "failed"
                out.error = out.error or {"message": "the Codex runtime exited",
                                          "codexErrorInfo": "haskapRuntimeExited"}
                return out
            if params_.get("threadId") not in (None, thread_id):
                continue
            if params_.get("turnId") not in (None, out.turn_id):
                # An earlier turn's, sent after that turn stopped waiting for
                # it (its time limit): every item, usage and error
                # notification names its turn (the pinned app-server's schema
                # requires ``turnId``), so none is taken as this turn's.
                self._seen["foreign_updates"] += 1
                continue
            item_ = params_.get("item") or {}
            watch.heard(f"{method} {item_.get('type') or ''}".strip())
            if method == "item/started" and item_.get("type") not in _ANSWER_ITEMS \
                    and item_.get("id"):
                watch.tool_started(item_["id"])
            elif method == "item/completed" and item_.get("id"):
                watch.tool_ended(item_["id"])
            if method == "item/started":
                started = params_.get("item") or {}
                if started.get("type") == COMPACTION_ITEM:
                    compacting = {"total": self._totals.get(thread_id)}
                elif started.get("type") not in _ANSWER_ITEMS:
                    if started.get("type") == SEARCH_ITEM and self.search \
                            and not self._allowed(started, out, thread_id):
                        continue
                    if started.get("type") == SEARCH_ITEM and started.get("id"):
                        # Until it completes; one that never does failed.
                        self._searching[str(started["id"])] = dict(started)
                    acted = True
                    if at_bound:
                        stop_at_bound()
                    if self.on_started is not None and started.get("id"):
                        self.on_started(started)
            elif method == "item/completed":
                item = params_.get("item") or {}
                if item.get("type") == COMPACTION_ITEM:
                    compacting = None
                    from harness.context import observe

                    out.context.setdefault("compactions", []).append(
                        observe.compaction(trigger="auto", pre_tokens=None))
                if item.get("type") == SEARCH_ITEM and str(item.get("id") or "") in self._over:
                    # The search stopped at the allowance, reported after the
                    # stop: its query is kept, nothing else (``_allowed``).
                    from harness.providers.search import native

                    self._over[str(item["id"])]["query"] = native.query_of(item)
                    self.boundary.setdefault("search_allowance", {})["reported_after_stop"] = \
                        int(self.boundary.get("search_allowance", {}).get(
                            "reported_after_stop") or 0) + 1
                    continue
                unsettled = False
                if item.get("type") == SEARCH_ITEM:
                    # Completed: Codex's item says so only by arriving. One with results
                    # ran; one without may have been refused or failed (``_settle``).
                    self._searching.pop(str(item.get("id") or ""), None)
                    unsettled = (self.search and item.get("results") is None
                                 and "status" not in item and bool(item.get("id")))
                    item.setdefault("status", "completed")
                    self.allowance.stamp(item)
                out.items.append(item)
                if unsettled:
                    self._unsettled[str(item["id"])] = item
                    self._settle(thread_id)
                    continue
                if item.get("type") == SEARCH_ITEM and not self.search:
                    # A search this session was not granted: the turn is
                    # stopped and fails; nothing of it is taken as an answer.
                    self.declined.append(SEARCH_ITEM)
                    self.boundary["ungranted_search"] = True
                    self.interrupt(thread_id, out.turn_id)
                    out.error = {"message": "Codex ran a web search this session was not "
                                            "granted", "codexErrorInfo": "haskapToolBoundary"}
                    out.status = "failed"
                    if self.on_item is not None:
                        self.on_item(item)
                    return out
                if item.get("type") == "agentMessage":
                    out.text = item.get("text") or ""
                    self._seen["messages"] += 1
                if self.on_item is not None:
                    self.on_item(item)
            elif method == "item/agentMessage/delta":
                # The reply so far, for the page only: never the turn's answer.
                draft.add(params_.get("delta"), params_.get("itemId"))
            elif method == "thread/tokenUsage/updated":
                usage = params_.get("tokenUsage") or {}
                total = usage.get("total") or {}
                last = usage.get("last") or {}
                grand = int(total.get("totalTokens") or 0)
                request = compacting is None or grand > int(
                    compacting.get("total") if compacting.get("total") is not None else -1)
                self._totals[thread_id] = grand
                if compacting is not None:
                    compacting["total"] = grand
                if usage.get("modelContextWindow"):
                    out.context["context_window"] = int(usage["modelContextWindow"])
                if before is None:
                    before = ({k: int(total.get(k) or 0) - int(last.get(k) or 0) for k in total}
                              if request else {k: int(total.get(k) or 0) for k in total})
                out.usage = {k: int(total.get(k) or 0) - before.get(k, 0) for k in total}
                if not request:
                    continue
                out.requests += 1
                if max_requests is not None and out.requests >= max_requests:
                    # The bound is reached: no request after this one.
                    at_bound = True
                    if acted or out.requests > max_requests:
                        stop_at_bound()
                acted = False
                out.request_usage.append({k: int(v or 0) for k, v in last.items()
                                          if isinstance(v, int | float)})
                # The request's whole input (``cachedInputTokens`` is part of
                # ``inputTokens``, as the Responses API reports it).
                out.context["last_input_tokens"] = int(last.get("inputTokens") or 0)
            elif method == "error":
                out.error = params_.get("error") or {}
            elif method == "turn/completed":
                t = params_.get("turn") or {}
                if t.get("id") not in (None, out.turn_id):
                    self._seen["foreign_updates"] += 1
                    continue
                self._seen["completed"] = True
                out.status = t.get("status") or "failed"
                stopped = (out.error or {}).get("codexErrorInfo") in _HASKAP_STOPS
                if t.get("error") and not stopped:
                    out.error = t["error"]
                if stopped and out.status == "interrupted":
                    # Haskap's own stop: the interrupt it sent is not the
                    # person's. (A turn that completed before the interrupt
                    # took effect keeps its answer.)
                    out.status = "failed"
                out.rate_limits = dict(self.rate_limits)
                return out


# The client version Codex and the Kimi Code CLI are told (``harness.VERSION_LABEL``).
def _haskap_version() -> str:
    from harness import VERSION_LABEL

    return VERSION_LABEL


# A new empty working directory for one session under ``root/work``.
def fresh_workdir(root: Path) -> Path:
    d = root / "work" / f"{int(time.time() * 1000)}-{os.getpid()}-{threading.get_ident()}"
    file_lock.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    return d


# The models the pinned Codex lists through its app-server's ``model/list``, every page:
# [{"id", "model", "displayName", "description", "isDefault", "hidden",
# "supportedReasoningEfforts", "defaultReasoningEffort"}] as it answers them. Codex is started
# in its sandbox in ``home`` (a home of its own for listing, apart from the sessions'), with no
# token and no tools: a listing sends no model request.
# Errors: RuntimeUnavailable or RpcError when it does not start or answer.
def list_models(home: Path, *, base_url: str, timeout: float = 60) -> list[dict]:
    server = AppServer(token="", base_url=base_url, home=home, workdir=fresh_workdir(home))
    try:
        server.start()
        out: list[dict] = []
        cursor = None
        for _ in range(20):
            res = server.request("model/list", {"cursor": cursor} if cursor else {},
                                 timeout=timeout) or {}
            out += [m for m in res.get("data") or [] if isinstance(m, dict)]
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return out
    finally:
        server.close()
        file_lock.rmtree(home / "work", ignore_errors=True)
