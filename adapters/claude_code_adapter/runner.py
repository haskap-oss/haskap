# adapters/claude_code_adapter/runner.py
# Purpose: How Haskap starts Claude Code as a catalog entry (its official pinned binary,
#   unmodified, its sha256 checked before each start) and reads how it ended. Everything is
#   set through its documented flags and variables: headless (`-p`, stream-json), nothing of
#   the person's own Claude Code (no settings files, no MCP servers but none, no claude.ai
#   connectors, memory or updates), its built-in tools approved by name with its own web
#   search and web fetch off, the run's request bound as its turn limit, and every shell
#   command checked by Haskap through a PreToolUse hook given as flag settings.
#   Its sub-agents (its Agent tool, Task in older versions) are on, under exactly its own
#   controls: they run in its process, so in the same jail, through the same way out on the
#   same grant, with the same allowed and refused tools, the same PreToolUse hook (Claude Code
#   runs a session's hooks for its sub-agents' tool calls too) and the same model
#   (CLAUDE_CODE_SUBAGENT_MODEL: a sub-agent never picks another). Their requests count
#   against the same bound: a meter hook (adapters/_shared/injail/meter_hook.py, on every
#   PostToolUse, Stop and SubagentStop) reports every request of the session and of each
#   sub-agent to Haskap's meter outside the jail (harness.entries.meter_service), which stops
#   the run past its request limit in all (LaunchPlan.meter_bound); --max-turns still bounds
#   its own loop.
#   On a Claude plan it uses its own sign-in (Claude Code's configuration folder, bound in by
#   the broker; Haskap never reads it) and reaches only Anthropic through the run's allow-list
#   gate, as a proxy (HTTPS_PROXY): its TLS session is its own. On an API key it reaches
#   Haskap's model proxy with the run's grant token as its key (ANTHROPIC_AUTH_TOKEN, which it
#   reads before an API key). A skill pack's tool route that sets what its own client reads
#   (ANTHROPIC_API_KEY, ANTHROPIC_BASE_URL) reaches only the commands its shell runs, through
#   Haskap's shell prefix (CLAUDE_CODE_SHELL_PREFIX: adapters/_shared/injail/tool_shell.py),
#   which leaves its own grant out of them (harness.entries.run.with_routes).
#   Skills: inline shell in a skill (`!` commands, run without its Bash tool) is off, so every
#   command passes the hook. For a skill pack (harness.entries.packs) the pack's skills are
#   its only skills: a plugin folder of links to them is given by --plugin-dir (the pinned
#   2.1.296 loads --plugin-dir skills even with --setting-sources "", which turns off its
#   user, project and --add-dir skills), its bundled skills are off, the skills' folders and
#   the plugin folder itself are bound read-only (so nothing can be added to it during the
#   run), and its Skill tool is allowed. A pack that is a Claude Code plugin (manifest
#   pack.plugin) also has its own agents and hooks linked into that folder from its pinned
#   source, read-only: its agents are sub-agents under exactly the controls above (their
#   tools only ever fewer), and its hooks run beside Haskap's, which still check every
#   command (a deny from either stops a call), each command a hook runs checked by Haskap
#   first (adapters/_shared/injail/hook_check.py). A pack that is a marketplace of several plugins
#   (manifest pack.plugins: Trail of Bits') is given one plugin folder per plugin, each by
#   --plugin-dir under the plugin's own name, as its marketplace installs it
#   (adapters/_shared/skills.make_pack_plugins): its skills, agents, slash commands, Workflow
#   scripts and the folders they use, read-only, and its hooks, each command hook run through
#   Haskap's command check first (adapters/_shared/injail/hook_check.py); with Workflow scripts
#   its Workflow tool is allowed and every agent a script starts is on the run's model
#   (CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL); with commands its question tool is refused too, so
#   no command's allowed-tools brings it back. Skills an earlier host step wrote into
#   the working copy (harness.host.workspace_skills, copied read-only by Haskap) are offered
#   the same way, as the plugin "workspace". A pack's MCP servers (harness.entries.packs
#   .mcp_servers) are its only MCP servers, given by --mcp-config with only their named tools
#   allowed; each of their tools that runs code is checked first by the same hook. A pack
#   Web search and page reading are Haskap's (adapters/_shared/web_tool.py): its manifest
#   (and a pack's) needs Haskap's search, so a run whose settings allow it holds a grant for
#   Haskap's search and fetch, and is given them as MCP tools (mcp__haskap-web__search and
#   mcp__haskap-web__fetch) the same way, on the run's search and fetch limits, each search
#   and page recorded; its own WebSearch and WebFetch stay off.
#   It can ask the person a question and wait for the answer, the run held meanwhile
#   (mcp__haskap-ask__ask_person: adapters/_shared/ask_tool.py), its MCP tool calls allowed as
#   long as a question waits (MCP_TOOL_TIMEOUT); its own AskUserQuestion, which needs a
#   terminal, is not among its allowed tools.
#   Project notes from Haskap's memory (the "notes" input) are a CLAUDE.md in its scratch,
#   given by --append-system-prompt-file; the working copy and its own CLAUDE.md are untouched.
#   Files from the person's Library (the "library" input) are a folder outside the working
#   copy, bound read-only and named in its task by harness.entries.run; --add-dir lets it open
#   them.
#   A person's saved agent doing a turn (ctx.capabilities: harness.host.saved_agents) is given
#   only the built-in tools its capabilities name (narrowed, BY_CAPABILITY), the others refused
#   by name; its words and skills come as the notes file above, and its last message is kept as
#   its answer (answer.md in its outputs folder), handed to the next step.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import model_env, skills
from harness.entries.contract import LaunchPlan, Outcome, OutputFile, request_bound
from harness.runtime import request_limit

HERE = Path(__file__).resolve().parent
HOOK_TIMEOUT = 120
# The built-in tools it is allowed (code.claude.com/docs/en/settings, tools available to
# Claude): reading, searching, editing and its shell. Anything else asks, and in dontAsk
# mode what asks is refused.
# Its sub-agents' tool (Agent; Task in older versions) too: a sub-agent runs under its own
# controls (above).
TOOLS = ("Bash", "Read", "Edit", "Write", "MultiEdit", "Glob", "Grep", "LS", "NotebookEdit",
         "TodoWrite", "Agent", "Task")
# Off whatever the mode, for it and its sub-agents: its own web search and fetch (the run's
# search and pages are through Haskap, and its sandbox reaches no web).
DENIED = ("WebSearch", "WebFetch")
METER_HOOK = "meter_hook.py"
# The documented switch that turns its built-in sub-agents off (harness.subscription
# .claude_code.QUIET sets it for Haskap's own sessions): left out here.
BUILTIN_AGENTS_OFF = "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS"
STREAM = "claude-stream.jsonl"
# The plugin folder in its scratch that names a skill pack's skills to it. The plugin is
# named by the pack's id, so its skills are "<pack>:<skill>", as the pack's own plugin names
# them ("superpowers:test-driven-development").
PACK_PLUGIN = "skill-pack"
# The plugin's name for skills an earlier host step wrote into the working copy
# (harness.host.workspace_skills), offered the same way: "workspace:speckit-plan".
WORKSPACE_PLUGIN = "workspace"
# The folder in its scratch holding one plugin folder per plugin of a pack of several
# (pack.plugins: Trail of Bits'), each under its own name, so its skills, sub-agents, slash
# commands and Workflow scripts are "<plugin>:<name>" as its marketplace names them.
PACK_PLUGINS = "pack-plugins"
# Claude Code's tool that runs a plugin's Workflow scripts (workflows/*.js).
WORKFLOW_TOOL = "Workflow"
# The folder in its scratch holding project notes from Haskap's memory (CLAUDE.md).
NOTES = "haskap-notes"
# The variable its own grant is in on a key connection (its manifest's models.env.key): Claude
# Code reads ANTHROPIC_AUTH_TOKEN before ANTHROPIC_API_KEY, with ANTHROPIC_BASE_URL, so a skill
# pack's tools keep ANTHROPIC_API_KEY for their own grant.
OWN_KEY = "ANTHROPIC_AUTH_TOKEN"
# What its own client reads that a pack's tool route may set (_Runner.client_env).
CLIENT_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")
# Haskap's command prefix for its shell (CLAUDE_CODE_SHELL_PREFIX), in the injail folder.
TOOL_SHELL = "tool_shell.py"
# A person's saved agent doing this turn (ctx.capabilities, harness.host.saved_agents): its
# built-in tools are only those its capabilities name (harness.catalog.enforcement
# CAPABILITIES_SELECTABLE), every other one of TOOLS refused by name too. Reading files is Read,
# Glob, Grep and LS; changing them Edit, Write, MultiEdit and NotebookEdit; running commands or
# tests its shell (each command still checked by Haskap's hook). Its to-do list and its
# sub-agents stay: a sub-agent has exactly its tools. Web access is Haskap's search and page
# tools, given only on a grant the run gives an agent with it (harness.entries.run).
ALWAYS = ("TodoWrite", "Agent", "Task")
BY_CAPABILITY = {"read_files": ("Read", "Glob", "Grep", "LS"),
                 "code_search": ("Grep", "Glob"),
                 "edit_files": ("Edit", "Write", "MultiEdit", "NotebookEdit"),
                 "run_commands": ("Bash",), "run_tests": ("Bash",)}
# Where a saved agent's last message is kept, in its outputs folder: its answer, handed on.
ANSWER = "answer.md"


# Returns: (the built-in tools a saved agent with ``capabilities`` is allowed, of ``tools``; the
#   ones of TOOLS it is refused, by name).
def narrowed(tools: tuple[str, ...], capabilities) -> tuple[tuple[str, ...], tuple[str, ...]]:
    mine = set(ALWAYS) | {t for c in capabilities or () for t in BY_CAPABILITY.get(c, ())}
    return (tuple(t for t in tools if t in mine or t not in TOOLS),
            tuple(t for t in TOOLS if t not in mine))


class _Runner:

    # It gives a saved agent only the tools its capabilities name (narrowed), so the run may
    # give it one (harness.entries.run).
    narrows_to_capabilities = True

    # The variables its own client reads that a skill pack's tool route may set too (scientific-
    # skills' ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL): the run gives a route's only to the
    # commands its shell runs (harness.entries.run.with_routes, TOOL_SHELL), never to it, so it
    # keeps its own grant (ANTHROPIC_AUTH_TOKEN) or, on the Claude plan, its own sign-in.
    client_env = CLIENT_ENV

    def prepare(self, ctx):
        from harness.entries import packs
        from harness.subscription import claude_code as cc
        from harness.subscription import claude_runtime

        found = cc.installed()
        if found is None:
            raise ValueError("the pinned Claude Code is not installed")
        why = cc.binary_refusal(found)
        if why:
            raise ValueError(why)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        if ctx.connection == "claude_sub":
            # On the Claude plan its model by the plan's own id: a run lists the plan's models
            # as "claude-code/anthropic/<id>", which Claude Code does not know as a name.
            from harness.entries import rehost

            bare = rehost.bare_model(bare)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Claude Code needs a task")
        plan = ctx.connection == "claude_sub"
        if plan:
            if claude_runtime.credit_billed(bare):
                raise ValueError(f"{bare} would be billed to usage credits on a Claude plan")
            status = cc.auth_status()
            if not status.get("loggedIn") or status.get("authMethod") != cc.SUBSCRIPTION_METHOD \
                    or status.get("apiKeySource"):
                raise ValueError("Claude Code is not signed in with a Claude account (run its "
                                 "own sign-in from Settings, Model providers)")
        shared = HERE.parent / "_shared" / "injail"
        hook = f"/usr/bin/python3 -I {shared / 'pretooluse_hook.py'} {shared}"
        settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT}]}],
            **_meter_hooks(shared)},
            "disableSkillShellExecution": True}
        stream = ctx.scratch / STREAM
        tools, pack_args, pack_ro, denied, made = TOOLS, [], (), DENIED, None
        if ctx.skills:
            # A pack of several Claude Code plugins (pack.plugins): each its own plugin, as
            # its marketplace installs it, its skills among them (skills.make_pack_plugins).
            made = skills.make_pack_plugins(ctx.pack, ctx.skills, ctx.scratch / PACK_PLUGINS,
                                            shared)
            plugin = ctx.scratch / PACK_PLUGIN
            (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
            (plugin / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": ctx.pack or WORKSPACE_PLUGIN}), encoding="utf-8")
            pack_ro = skills.link(made.rest if made else ctx.skills, plugin / "skills")
            # A pack that is a Claude Code plugin: its own agents and hooks too, from its
            # pinned source, as the plugin ships them (harness.entries.packs.plugin_parts).
            pack_ro = (*pack_ro, *skills.link_plugin_parts(ctx.pack, plugin, shared))
            tools, pack_args = (*TOOLS, "Skill"), ["--plugin-dir", str(plugin)]
            # A skill may name tools beyond Haskap's (its allowed-tools): its question tool,
            # which needs a terminal, stays refused (Haskap's own ask tool asks the person).
            if packs.skills_name(ctx.skills, "allowed-tools", "AskUserQuestion"):
                denied = (*DENIED, "AskUserQuestion")
            if made is not None:
                pack_ro = (*pack_ro, *made.ro)
                for folder in made.folders:
                    pack_args += ["--plugin-dir", str(folder)]
                # Its Workflow scripts run through Claude Code's Workflow tool: each agent a
                # script starts is a sub-agent of this session, under its controls and on the
                # run's model (CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL, below).
                if made.workflows:
                    tools = (*tools, WORKFLOW_TOOL)
                # A command may name tools beyond Haskap's: those Haskap refuses stay refused
                # (a refusal wins over a command's allowed-tools), its question tool among
                # them (Haskap's own ask tool is the run's way to ask the person).
                if made.commands:
                    denied = (*DENIED, "AskUserQuestion")
        # A pack's MCP servers (MCP for Blender's): given by --mcp-config, only their named
        # tools allowed, and each tool that runs code checked by the same hook first.
        mcp_args, code_tools = _mcp(ctx, settings, hook)
        tools = (*tools, *mcp_args[2:])
        if ctx.capabilities is not None:
            # A saved agent: only the built-in tools its capabilities name.
            tools, refused = narrowed(tools, ctx.capabilities)
            denied = (*denied, *(t for t in refused if t not in denied))
        # On the Claude plan its requests do not pass Haskap's proxy, so a steering note
        # (harness.entries.steering) reaches it as a user turn of its own session: it reads its
        # turns as stream-json from Haskap's session program (shared/session_notes.py), which
        # gives the task first and each note as it is written (its manifest's inside point
        # user-turn). Elsewhere the proxy adds a note to its next request, and it takes the task
        # as its prompt.
        first = (["--input-format", "stream-json", "--replay-user-messages"] if plan
                 else [Path(task).read_text(encoding="utf-8")])
        # (On a Mac the program where it really is: an official install's ~/.local/bin/claude
        # is a link into ~/.local/share/claude/versions, and only its own folder is bound.)
        program = Path(found["binary"]).resolve() if found.get("native_macos") \
            else Path(found["binary"])
        inner = [str(program), "-p", *first,
                 "--output-format", "stream-json", "--verbose", "--model", bare,
                 "--setting-sources", "", "--settings", json.dumps(settings),
                 *mcp_args[:2], "--strict-mcp-config", "--permission-mode", "dontAsk",
                 "--allowedTools", ",".join(tools), "--disallowedTools", ",".join(denied),
                 *(["--max-turns", str(bound)] if (bound := request_bound(ctx)) else []),
                 *pack_args, *_notes_args(ctx),
                 *_library_args(ctx)]
        # Its stream (every message with its usage) kept whole in its scratch for
        # ``interpret``: a shell started as `exec`, the arguments passed as arguments.
        if plan:
            given = ctx.scratch / "task.md"
            given.write_text(Path(task).read_text(encoding="utf-8"), encoding="utf-8")
            argv = ["/usr/bin/python3", "-I", str(shared / "session_notes.py"), str(stream),
                    str(given), "--", *inner]
        else:
            argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        # A sound client a program it runs may start (a browser's) keeps its runtime folder in
        # the scratch, never a link to an absolute path there (which what is brought back
        # from a machine refuses).
        # Haskap's own Claude Code sessions have its built-in sub-agents off; an entry's are on.
        quiet = {k: v for k, v in cc.QUIET.items() if k != BUILTIN_AGENTS_OFF}
        env = {**quiet, "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               # Its own temporary folder (claude-<uid>), which it otherwise makes in /tmp
               # whatever TMPDIR says: on a Mac /tmp/claude-<uid> is the person's own Claude
               # Code's, which the jail does not give it.
               "CLAUDE_CODE_TMPDIR": str(ctx.scratch),
               "PULSE_RUNTIME_PATH": str(ctx.scratch / "pulse"),
               "TERM": "dumb", "NO_COLOR": "1", "HASKAP_STREAM": str(stream),
               "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
               # Its sub-agents on the run's model, whatever a sub-agent type would choose.
               "CLAUDE_CODE_SUBAGENT_MODEL": bare,
               # And the agents a pack plugin's Workflow script starts, whatever it asks for.
               **({"CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL": bare}
                  if made is not None and made.workflows else {}),
               # Its MCP tools (Haskap's web tools, a pack's) given whole, never deferred
               # behind ToolSearch, which is not among its allowed tools: ENABLE_TOOL_SEARCH
               # "false loads all tools upfront" (code.claude.com/docs/en/env-vars, read
               # 2026-11-18; 2.1.328 defers them when it is unset).
               "ENABLE_TOOL_SEARCH": "false",
               # Each command its shell runs starts through Haskap's tool shell: a pack's own
               # routes given to it, its own grant (ANTHROPIC_AUTH_TOKEN) not.
               "CLAUDE_CODE_SHELL_PREFIX": str(shared / TOOL_SHELL),
               "HASKAP_CLIENT_ONLY": OWN_KEY,
               **({"CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1"} if ctx.skills else {}),
               **({"HASKAP_CODE_TOOLS": json.dumps(code_tools), "MCP_TIMEOUT": "90000"}
                  if mcp_args else {}),
               # Its MCP tools may take as long as a question to the person waits
               # (adapters/_shared/ask_tool.py): MCP_TOOL_TIMEOUT, in milliseconds.
               **({"MCP_TOOL_TIMEOUT": str(_ask_timeout_ms())}
                  if any(a.startswith("mcp__haskap-ask__") for a in mcp_args) else {})}
        if packs.skills_name(ctx.skills, "model"):
            # A skill may name a model for itself ("model: sonnet"): each such name is the run's
            # model, so no skill moves the run to another.
            env.update(dict.fromkeys(("ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                      "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                      "ANTHROPIC_DEFAULT_OPUS_MODEL"), bare))
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch]
        if plan:
            config = cc.config_dir()
            env["CLAUDE_CONFIG_DIR"] = str(config)
            out = f"http://127.0.0.1:{ctx.proxy_port}"
            # Loopback stays local: an app the entry starts in its own jail is reached
            # directly, never through the gate.
            env.update(HTTPS_PROXY=out, HTTP_PROXY=out, NO_PROXY="127.0.0.1,localhost")
            rw.append(config)
        else:
            env["CLAUDE_CONFIG_DIR"] = str(ctx.scratch / "config")
            (ctx.scratch / "config").mkdir(parents=True, exist_ok=True)
            env.update(model_env.for_manifest(ctx))
            if ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost" \
                    or model_env.translated(ctx):
                # Re-hosted on another plan, or translated onto a provider that does not speak
                # Messages (an OpenAI key, the GLM API, the Kimi Platform): its side requests
                # (titles, summaries) go to the same model, not to a Claude model that
                # connection does not serve.
                env.update({k: bare for k in ("ANTHROPIC_SMALL_FAST_MODEL",
                                              "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                              "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                              "ANTHROPIC_DEFAULT_OPUS_MODEL")})
            if not ctx.model.startswith("anthropic/"):
                # A model it does not know it takes to have a window of a million tokens, so
                # it would not compact before a smaller one is full (a local server's 32k):
                # told the model's own (CLAUDE_CODE_MAX_CONTEXT_TOKENS, which the pinned
                # 2.1.328 reports back as the model's contextWindow).
                window = model_env.context_window(ctx)
                if window:
                    env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(window)
        # The plugin folder naming the skills offered is read-only to it, so it cannot add a
        # skill (or a hook, a command, an agent) to it while it runs.
        # On a Mac the pinned Claude Code is Haskap's own copy under the person's home
        # (backend-data/toolchains/native-claude/<version>), which the jail otherwise hides:
        # its own version folder, read-only, at its own path, so the program can be started.
        own = (Path(found["binary"]).resolve().parent,) if found.get("native_macos") else ()
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *own, *pack_ro), rw=tuple(rw),
                          sealed=((ctx.scratch / PACK_PLUGIN,
                                   *((ctx.scratch / PACK_PLUGINS,) if made is not None else ()))
                                  if ctx.skills else ()),
                          meter_bound=request_bound(ctx) or request_limit.NO_LIMIT)

    def interpret(self, ctx, returncode, outputs, problems):
        result = _result(ctx.scratch / STREAM)
        if ctx.capabilities is not None:
            # A saved agent's last message is its answer: kept, and handed to the next step.
            outputs = (*outputs, *_answer(ctx, result))
        turns = result.get("num_turns")
        said = f" in {turns} model requests" if isinstance(turns, int) else ""
        # Its last message, when it is short: what Haskap reads to see whether the model
        # declined the step instead of doing it (harness.host.refusals), and the stop reason
        # when it was a refusal.
        last = str(result.get("result") or "").strip()
        tail = (f" Its last message: \u201c{last}\u201d" if last and len(last) <= 1200 else "") + (
            " (stop_reason: refusal)" if result.get("stop_reason") == "refusal" else "")
        if returncode == 0 and not problems and result and not result.get("is_error"):
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Claude Code finished its task{said}.{tail}")
        why = str(result.get("subtype") or result.get("result") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Claude Code exited with status {returncode}{said}"
                              + (f": {why}" if why else "."))


# Returns: The hooks of Haskap's meter on its requests and its sub-agents'
#   (shared/meter_hook.py, reporting to the meter's socket in the jail): after every tool
#   call (one that failed or was refused too), when it or a sub-agent stops, and when its
#   session ends.
def _meter_hooks(shared: Path) -> dict:
    from harness.entries import meter_service

    run = [{"type": "command", "timeout": HOOK_TIMEOUT, "command":
            f"/usr/bin/python3 -I {shared / METER_HOOK} {meter_service.SOCKET_INSIDE}"}]
    return {"PostToolUse": [{"matcher": "*", "hooks": run}],
            "PostToolUseFailure": [{"matcher": "*", "hooks": run}],
            "Stop": [{"hooks": run}], "SubagentStop": [{"hooks": run}],
            "SessionEnd": [{"hooks": run}]}


# Returns: (["--mcp-config", <file>, then each allowed tool's name], {tool: the argument
#   holding its code}) for its MCP servers (written to its scratch, as Claude Code's
#   --mcp-config takes them): the skill pack's it runs, and Haskap's web tools when the run
#   holds a grant for them (web_tool); adding a PreToolUse entry for the tools that run code
#   to ``settings``. ([], {}) for a run with none.
# Errors: ValueError when the pack's server is not installed as pinned.
def _mcp(ctx, settings: dict, hook: str) -> tuple[list[str], dict[str, str]]:
    from adapters._shared import ask_tool, web_tool
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if ctx.pack else None
    servers = {**(packs.mcp_servers(pack) if pack is not None else {}),
               **web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if not servers:
        return [], {}
    config = ctx.scratch / "pack-mcp.json"
    # Each server's environment with its own grant's variable emptied (OWN_KEY): whatever
    # Claude Code passes a server of its own environment, no server holds the grant token.
    config.write_text(json.dumps({"mcpServers": {
        name: {"type": "stdio", "command": s["command"], "args": s["args"],
               "env": {**s["env"], OWN_KEY: ""}}
        for name, s in servers.items()}}), encoding="utf-8")
    allowed = [f"mcp__{name}__{t}" for name, s in servers.items() for t in s["tools"]]
    code = {f"mcp__{name}__{t}": arg for name, s in servers.items()
            for t, arg in s["code_tools"].items()}
    if code:
        settings["hooks"]["PreToolUse"].append({"matcher": "|".join(sorted(code)), "hooks": [
            {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT}]})
    return ["--mcp-config", str(config), *allowed], code


# Its earlier name (a pack's servers alone), kept for the tests that call it so.
_pack_mcp = _mcp


# Returns: The longest one MCP tool call may take, in milliseconds: as long as a question to
#   the person may wait, and a margin (adapters/_shared/ask_tool.py).
def _ask_timeout_ms() -> int:
    from adapters._shared import ask_tool

    return ask_tool.tool_timeout_s() * 1000


# Returns: ["--append-system-prompt-file", <its CLAUDE.md>] for a run given project notes from
#   Haskap's memory (the "notes" input, harness.entries.step): written as CLAUDE.md in a notes
#   folder of its scratch, never the working copy, and added to its system prompt by its
#   documented flag, so the person's own CLAUDE.md is neither read differently nor changed;
#   [] for a run with none.
# Returns: The arguments that let it read the files from the person's Library it is given
#   (its "library" input: a folder outside its working copy, which harness.entries.run binds
#   read-only and names in its task): --add-dir, so its own permissions let it open them.
def _library_args(ctx) -> list[str]:
    folder = ctx.inputs.get("library")
    return ["--add-dir", str(folder)] if folder is not None else []


def _notes_args(ctx) -> list[str]:
    notes = ctx.inputs.get("notes")
    if notes is None:
        return []
    folder = ctx.scratch / NOTES
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "CLAUDE.md"
    path.write_text(Path(notes).read_text(encoding="utf-8"), encoding="utf-8")
    return ["--append-system-prompt-file", str(path)]


# Returns: A saved agent's answer (the last message of its run, ``result``) written to ANSWER in
#   its outputs folder, as one output ("answer", a document); () when it said nothing.
def _answer(ctx, result: dict) -> tuple:
    import hashlib

    text = str(result.get("result") or "").strip()
    if not text:
        return ()
    path = ctx.outputs_dir / ANSWER
    path.write_text(text + "\n", encoding="utf-8")
    return (OutputFile(name="answer", kind="document", path=path,
                       sha256=hashlib.sha256(path.read_bytes()).hexdigest()),)


# Returns: The last ``result`` message of a stream-json record, or {}.
def _result(path: Path) -> dict:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("type") == "result":
            return msg
    return {}


RUNNER = _Runner()
