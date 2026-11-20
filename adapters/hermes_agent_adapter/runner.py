# adapters/hermes_agent_adapter/runner.py
# Purpose: How Haskap starts Hermes Agent (NousResearch/hermes-agent, unmodified, from the
#   pinned source with its own locked dependencies on Python 3.14) and reads how it ended.
#   Everything is set through its documented command line, configuration and variables
#   (website/docs in catalog_upstream/hermes-agent: reference/cli-commands.md,
#   user-guide/features/hooks.md, reference/mcp-config-reference.md, user-guide/security.md,
#   reference/environment-variables.md):
#   * headless: `hermes chat --oneshot -Q --query-file TASK --format stream-json`, its JSON
#     events kept whole in its scratch for ``interpret``; its finite chat run answers the task
#     and exits with the turn's outcome (0 completed, 1 failed or stopped partway, 130
#     interrupted). Its local gateway (which every chat turn runs through) starts inside the
#     jail, on loopback, and ends with it;
#   * its whole Hermes home (configuration, sessions, its memory, the skills it writes and
#     improves, logs, caches) and HOME in the run's scratch: its "grows with you" learning
#     stays inside the run and reaches nothing of the person's own Hermes;
#   * its one provider a custom endpoint at Haskap's proxy (the run's grant token as its key,
#     named by key_env, never a key), on every connection: Chat Completions on an API key,
#     OpenRouter, a local model and a plan re-hosted (harness.entries.rehost), Anthropic
#     Messages on an Anthropic key (api_mode);
#   * only its file tools, its terminal (and its background-process tool), its to-do list, its
#     memory and its skills offered (its toolsets, chosen on the command line), and Haskap's
#     web search and page reading as an MCP server (adapters/_shared/web_tool.py) when the run
#     holds a grant for them; its own web search and extraction, browser, code execution
#     (whose scripts start programs no hook sees), sub-agents, vision, image and speech tools,
#     cron and messaging are not offered, and its deferred-tool bridge (tool_search) is off, so
#     no other tool can be called through it;
#   * every terminal command, and any text it types into a process its terminal started
#     (process_manage write and submit), checked first by Haskap's safety check through its
#     own pre_tool_call shell hook (the shared PreToolUse hook, adapters/_shared/injail:
#     exit 2 blocks), set fail_closed, pre-approved in its hook allowlist; Haskap's check is
#     the approval (its own approval prompts off, as no person is there to answer them;
#     its hard-coded blocklist still applies);
#   * its passive update checks, model-catalogue download, plugin update checks and lazy
#     package installs off; its shared-metrics telemetry off (as by default); NVIDIA NeMo
#     Relay given an empty plugins file; its file writes held to the working copy, the
#     outputs and its scratch (HERMES_WRITE_SAFE_ROOT);
#   * its configuration, its hook allowlist and its .env bound read-only (LaunchPlan.sealed)
#     and its plugin and gateway-hook folders seen empty and read-only (LaunchPlan.hidden), so
#     nothing it does while it runs can change its settings, drop the hook or load code of
#     its own into its gateway.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import shlex
from pathlib import Path

import yaml

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "_shared" / "injail"
# The most tool-calling iterations one run of it may take unless the run says otherwise.
MAX_TURNS = 60
# Its JSON events (--format stream-json), kept whole in its scratch for ``interpret``.
EVENTS = "hermes-events.jsonl"
# Its own toolsets offered (toolsets-reference.md): file (read, write, patch, search),
# terminal (terminal and process_manage), todo, memory and skills.
TOOLSETS = ("file", "terminal", "todo", "memory", "skills")
# Its tools that run a command, and those that type into one its terminal started (with the
# argument holding the text), each checked by Haskap first.
SHELL_TOOLS = ("terminal",)
INPUT_TOOLS = {"process_manage": "data"}
# The time its hook may take to answer (Haskap's check waits up to 90 seconds).
HOOK_TIMEOUT = 120


# Returns: The transport it speaks to the proxy for ``ctx`` (its api_mode): Anthropic Messages
#   on an Anthropic key (the proxy serves only that for Anthropic; its Anthropic SDK adds
#   /v1/messages to the proxy's root), Chat Completions on every other connection, re-hosted
#   plans among them (the proxy serves it for every other provider; its OpenAI SDK adds
#   /chat/completions).
def api_mode(ctx) -> str:
    from harness import providers
    from harness.providers import wire

    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    a = providers.adapter_of(ctx.model)
    if not rehosted and a is not None and wire.protocol_of(a.id) == wire.ANTHROPIC:
        return "anthropic_messages"
    return "chat_completions"


# Returns: The token limits Haskap's catalogue records for ``ctx.model`` (its context window),
#   or None when it records none.
def _context(ctx) -> int | None:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, bare)
    except Exception:  # noqa: BLE001 - a catalogue that cannot be read gives no limit
        return None
    return int(c.context) if c is not None and c.context else None


# Returns: The command line of its pre_tool_call hook (split by it with shlex, run without a
#   shell): the shared PreToolUse hook with the system Python.
def hook_command() -> str:
    return shlex.join(["/usr/bin/python3", "-I", str(SHARED / "pretooluse_hook.py"),
                       str(SHARED)])


# Returns: {name: its MCP server entry} for Haskap's web tools on a run that holds a grant
#   for them (web_tool.servers), as its mcp_servers setting takes them; {} otherwise.
def _web(ctx) -> dict:
    from adapters._shared import web_tool

    return {name: {"command": s["command"], "args": list(s["args"]), "env": dict(s["env"]),
                   "enabled": True, "timeout": 180}
            for name, s in web_tool.servers(ctx).items()}


# Returns: The toolsets it is offered on the command line: its own, and Haskap's web tools'
#   server (an MCP server's toolset is its name) when the run has them.
def toolsets(ctx) -> list[str]:
    return [*TOOLSETS, *_web(ctx)]


# Returns: The run's whole Hermes configuration (its config.yaml; the person's is never read).
def config(ctx) -> dict:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    context = _context(ctx)
    model = {"default": bare, "provider": "custom", "base_url": model_env.base_url(ctx),
             # The grant token is read from this variable (never written here).
             "key_env": "HASKAP_GRANT", "api_mode": api_mode(ctx),
             **({"context_length": context} if context else {})}
    web = _web(ctx)
    return {
        "model": model,
        "agent": {"max_turns": MAX_TURNS},
        "approvals": {"mode": "off", "single_query_mode": "deny", "unattended_mode": "deny"},
        "hooks_auto_accept": True,
        "hooks": {"pre_tool_call": [{
            "matcher": "|".join((*SHELL_TOOLS, *INPUT_TOOLS)),
            "command": hook_command(), "timeout": HOOK_TIMEOUT, "fail_closed": True}]},
        "tools": {"tool_search": {"enabled": "off"}, "connectors": {"enabled": False}},
        "updates": {"check": False},
        "model_catalog": {"enabled": False},
        "plugins": {"auto_update_check_hours": 0, "auto_apply": False},
        "security": {"allow_lazy_installs": False},
        "telemetry": {"shared_metrics": {"enabled": False, "send": False}},
        "skills": {"project_discovery": False},
        "terminal": {"backend": "local", "auto_source_bashrc": False},
        **({"mcp_servers": web} if web else {}),
    }


class _Runner:

    # Returns: The LaunchPlan: its CLI with the run's configuration in its Hermes home, its
    #   JSON events written to its scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Hermes Agent needs a task")
        python = ctx.install_dir / "venv" / "bin" / "python"
        if not python.exists():
            raise ValueError("the pinned Hermes Agent is not installed")
        src = ctx.entry.source_dir
        s = ctx.scratch
        home, hermes, tmp = s / "home", s / "hermes-home", s / "tmp"
        for d in (home, hermes, tmp, hermes / "plugins", hermes / "hooks"):
            d.mkdir(parents=True, exist_ok=True)
        conf, allow, dotenv = (hermes / "config.yaml", hermes / "shell-hooks-allowlist.json",
                               hermes / ".env")
        conf.write_text(yaml.safe_dump(config(ctx), sort_keys=False), encoding="utf-8")
        # Its hook approved ahead (hooks.md, manual allowlisting), so it never waits to ask.
        allow.write_text(json.dumps({"approvals": [
            {"event": "pre_tool_call", "command": hook_command()}]}, indent=2) + "\n",
            encoding="utf-8")
        dotenv.write_text("", encoding="utf-8")
        relay = s / "relay-plugins.toml"
        relay.write_text("", encoding="utf-8")
        inner = [str(python), str(src / "hermes"), "chat", "--oneshot", "-Q",
                 "--query-file", str(task), "--format", "stream-json",
                 "--toolsets", ",".join(toolsets(ctx)), "--max-turns", str(MAX_TURNS),
                 "--source", "tool"]
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        env = {
            "HOME": str(home), "TMPDIR": str(tmp), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PATH": "/usr/bin:/bin", "SHELL": "/bin/bash",
            "PYTHONPATH": str(src), "PYTHONDONTWRITEBYTECODE": "1",
            "HERMES_HOME": str(hermes), "HERMES_ACCEPT_HOOKS": "1",
            "HERMES_WRITE_SAFE_ROOT": ":".join(
                str(p) for p in (ctx.workspace, ctx.outputs_dir, s)),
            "HERMES_NEMO_RELAY_PLUGINS_TOML": str(relay),
            "HASKAP_STREAM": str(s / EVENTS),
            # The grant token, named only in its configuration's key_env (never a key).
            "HASKAP_GRANT": ctx.proxy_token,
            # Read by its hook (which inherits its environment).
            "HASKAP_SHELL_TOOLS": json.dumps(list(SHELL_TOOLS)),
            "HASKAP_INPUT_TOOLS": json.dumps(INPUT_TOOLS),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, src, SHARED, Path(task),
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, s),
                          hidden=(hermes / "plugins", hermes / "hooks"),
                          sealed=(conf, allow, dotenv))

    # Returns: completed when it exited 0 and its last event is a result with exit code 0 and
    #   no error, every output present; failed otherwise, saying what it reported.
    def interpret(self, ctx, returncode, outputs, problems):
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), None)
        tools = sum(1 for e in seen if e.get("type") == "tool_use")
        said = f" after {tools} tool calls" if tools else ""
        ok = (result is not None and result.get("exit_code") == 0
              and not result.get("error"))
        if returncode == 0 and not problems and ok:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Hermes Agent finished its task{said}.")
        why = str((result or {}).get("error") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Hermes Agent exited with status {returncode}{said}"
                              + (f": {why}" if why else "."))


# Returns: The JSON events of a `--format stream-json` record, in order ([] when unreadable).
def events(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


RUNNER = _Runner()
