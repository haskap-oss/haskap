# adapters/claude_code_adapter/runner.py
# Purpose: How Haskap starts Claude Code as a catalog entry (its official pinned binary,
#   unmodified, its sha256 checked before each start) and reads how it ended. Everything is
#   set through its documented flags and variables (but one, --project-config-root, below):
#   headless (`-p`, stream-json), nothing of
#   the person's own Claude Code (no settings files, no MCP servers but none, no claude.ai
#   connectors, memory or updates), its built-in tools approved by name with its own web
#   search and web fetch off, the run's request bound as its turn limit, and every shell
#   command checked by Haskap through a PreToolUse hook given as flag settings.
#   Its sub-agents (its Agent tool, Task in older versions) are on, under exactly its own
#   controls: they run in its process, so in the same jail, through the same way out on the
#   same grant, with the same allowed and refused tools, the same PreToolUse hook (Claude Code
#   runs a session's hooks for its sub-agents' tool calls too) and the same model
#   (CLAUDE_CODE_SUBAGENT_MODEL, and its availableModels setting, which holds the run's model
#   alone, with the person's own --fallback-model: a sub-agent never picks another; in its
#   terminal, where the person may pick the session's own with /model, a hook instead,
#   adapters/_shared/injail/agent_model.py). Their requests count against the same bound: a
#   meter hook (adapters/_shared/injail/meter_hook.py, on every PostToolUse, Stop and
#   SubagentStop) reports every request of the session and of each
#   sub-agent to Haskap's meter outside the jail (harness.entries.meter_service), which stops
#   the run past its request limit in all (LaunchPlan.meter_bound); --max-turns still bounds
#   its own loop.
#   On a Claude plan it uses its own sign-in (the folder of the stored sign-in alone, bound in by
#   the broker: harness.subscription.signin_home; its configuration is its project's) and
#   reaches only Anthropic through the run's allow-list gate, as a proxy (HTTPS_PROXY): its TLS
#   session is its own. On an API key it reaches Haskap's model proxy with the run's grant token as its key (ANTHROPIC_AUTH_TOKEN, which it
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
#   The working copy's own Claude Code configuration, which no setting sources withhold (its
#   .claude/settings.json and settings.local.json, .mcp.json, CLAUDE.md files, agents, commands
#   and skills), is given through Haskap's controls (_project, adapters/_shared/claude_project
#   .py): its hooks by Haskap's checked shell, its permissions and other settings but Haskap's
#   controls, its MCP servers through Haskap's checked server (approved as Claude Code approves
#   them headless), its CLAUDE.md files read by it as a project's, its agents by --agents, its
#   commands and skills with their own names; its files read-only, what is not given named in
#   the run's outcome.
#   One flag is not documented: --project-config-root, by which its commands and skills keep
#   their own names ("/<name>", not a plugin's "/project:<name>"). With the project setting
#   source on, Claude Code would read the working copy's settings, .mcp.json, agents and output
#   styles by itself, and would find and run a skill written during the run in a .claude/skills
#   folder below its working folder, that skill's hooks unchecked; given a project
#   configuration root it reads those from that folder alone, and finds no such skill. Haskap's
#   folder holds the commands and skills alone, read-only. It is passed only where the binary
#   is Haskap's own pin at the version it was checked on, its sha256 the pinned one
#   (config_root_verified, PROJECT_CONFIG_ROOT_VERSION); anywhere else (the person's own CLI on
#   a Mac, a pin moved without checking it again) they are given as the plugin "project", with
#   no setting sources, as before.
#   Files from the person's Library (the "library" input) are a folder outside the working
#   copy, bound read-only and named in its task by harness.entries.run; its settings'
#   permissions.additionalDirectories let it open them (not --add-dir, which would have it read
#   a CLAUDE.md there as the project's: _library_settings).
#   A person's saved agent doing a turn (ctx.capabilities: harness.host.saved_agents) is given
#   only the built-in tools its capabilities name (narrowed, BY_CAPABILITY), the others refused
#   by name; its words and skills come as the notes file above, and its last message is kept as
#   its answer (answer.md in its outputs folder), handed to the next step. One that may run no commands
#   is given no hooks of the project either (claude_project.without_hooks).
#   On Linux every shell line it starts is checked as it starts too (own_runs.write_shell), so what
#   no hook of Haskap's sees, or a hook made of a command after the check, is asked about.
#   On Windows (sys.platform == "win32") it is the pinned win32-x64 build, in Windows' sandbox:
#   its shell is its PowerShell tool (which it turns on where there is no Git Bash, and none is
#   given), checked by the same hook, and its hooks run in PowerShell (search_gate_check
#   .hook_command's PowerShell form); its stream is kept by the system Python (streamed), not
#   by /bin/sh; its grant is kept out of every command, hook and server it starts by its own
#   documented scrub (CLAUDE_CODE_SUBPROCESS_ENV_SCRUB), in the place of Haskap's tool shell,
#   which starts commands in a Landlock domain; a skill pack's own routes reach what it starts
#   by their own names through the jail's launcher (harness.platform.windows.windows_private), as the
#   tool shell gives them on Linux; and its MCP servers start by Haskap's own
#   interpreter, what of their environment names a place in the jail given to them through
#   variables of its own (${VAR} in --mcp-config), which the jail rewrites.
# Used by: harness.entries.run (loaded from this file as RUNNER); its ``streamed`` by the other
#   host agents' runners.

from __future__ import annotations

import json
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env, own_sessions, passed_on, skills
from adapters._shared import terminal as terminal_mod
from adapters._shared.injail import helper_bin
from adapters.claude_code_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome, OutputFile, request_bound
from harness.runtime import request_limit

HERE = Path(__file__).resolve().parent
HOOK_TIMEOUT = 120
# The built-in tools it is allowed (code.claude.com/docs/en/settings, tools available to
# Claude): reading, searching, editing and its shell. Anything else asks, and in dontAsk
# mode what asks is refused.
# Its sub-agents' tool (Agent; Task in older versions) too: a sub-agent runs under its own
# controls (above).
# On Windows its shell is its PowerShell tool (above): allowed beside Bash, checked the same.
SHELLS = ("Bash", "PowerShell") if sys.platform == "win32" else ("Bash",)
TOOLS = (*SHELLS, "Read", "Edit", "Write", "MultiEdit", "Glob", "Grep", "LS", "NotebookEdit",
         "TodoWrite", "Agent", "Task")
# On Windows: its hooks run in PowerShell; the meter's socket as the jail shows it, by a variable
# the jail rewrites (a hook's line in its settings is not); each MCP server's value, by a
# variable of its own (MCP_VALUE).
HOOK_SHELL = {"shell": "powershell"} if sys.platform == "win32" else {}
METER_SOCKET_ENV = "HASKAP_METER_SOCKET"  # (harness.entries.meter_service.SOCKET_ENV)
MCP_VALUE = "HASKAP_MCP_{}_{}"
# Its stream kept whole in its scratch where there is no /bin/sh (Windows): the system Python
# starts the program with the arguments it is given, its output the stream, its status its own.
AGENT_START = Path(__file__).resolve().parent.parent / "_shared" / "injail" / "agent_start.py"
# Off whatever the mode, for it and its sub-agents: its own web search and fetch (the run's
# search and pages are through Haskap, and its sandbox reaches no web).
DENIED = ("WebSearch", "WebFetch")
METER_HOOK = "meter_hook.py"
# The documented switch that turns its built-in sub-agents off (harness.subscription
# .claude_code.QUIET sets it for Haskap's own sessions): left out here.
BUILTIN_AGENTS_OFF = "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS"
# The switch that turns off its memory of a project, which its own runs keep (own_runs.py).
AUTO_MEMORY_OFF = "CLAUDE_CODE_DISABLE_AUTO_MEMORY"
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
# The variable its own grant is in on the Claude plan on a machine: Claude Code's documented
# OAuth token (CLAUDE_CODE_OAUTH_TOKEN), so it sends each request as it does on a Claude sign-in
# (its OAuth beta, its own headers), to Haskap's proxy, which relays it with the plan's sign-in
# (harness.subscription.claude_relay).
RELAY_KEY = "CLAUDE_CODE_OAUTH_TOKEN"
# What its own client reads that a pack's tool route may set (_Runner.client_env).
CLIENT_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")
# Haskap's command prefix for its shell (CLAUDE_CODE_SHELL_PREFIX), in the injail folder.
TOOL_SHELL = "tool_shell.py"
# Where in its scratch the one program starting the tool shell's native form is written, sealed
# (injail/helper_bin.program: Claude Code takes the prefix as one path for its MCP servers).
TOOL_SHELL_DIR = "tool-shell"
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
                 "run_commands": SHELLS, "run_tests": SHELLS}
# Where a saved agent's last message is kept, in its outputs folder: its answer, handed on.
ANSWER = "answer.md"
# In its scratch: the working copy's own agents (--agents), the plugin naming its commands and
# skills, and what of its own Claude Code configuration is not given (_project).
PROJECT_AGENTS = "project-agents.json"
PROJECT_PLUGIN = "project-plugin"
# The folder in its scratch it is given as its project configuration root (--project-config-root,
# with the project setting source): the working copy's commands and skills alone, read-only, so
# Claude Code names them as a project's, without the plugin's "project:" prefix (_project).
PROJECT_CONFIG_ROOT = "project-config"
# The pinned Claude Code version whose --project-config-root was checked (config_root_verified).
# The flag is not in its --help: its text in the binary reads "Read project settings, .mcp.json
# and the .claude config trees (commands, agents, skills, workflows, routines, output-styles ...)
# from this directory rather than the working directory (for a session a host starts in a
# worktree of it)". Checked on 2.1.332 (linux-x64, offline against a stand-in, 2026-12-02;
# tests/entries/test_claude_project_config.py), with --setting-sources project,
# --strict-mcp-config and no --add-dir of the working copy: the folder's commands and skills
# load with their own names; the working copy's .claude/settings.json (its hooks, env,
# apiKeyHelper, outputStyle, agent), .mcp.json, .claude/agents and .claude/output-styles take no
# effect; and a skill written during the run in a .claude/skills folder below the working folder
# is not found (the project setting source alone, with no such root, finds and runs one, its
# frontmatter hooks unchecked). The flag's text is in all four pinned builds (linux-x64 and
# -arm64, darwin-arm64 and -x64). A pin moved without checking it again keeps the plugin route.
PROJECT_CONFIG_ROOT_VERSION = "2.1.332"
NOT_GIVEN = "project-claude-not-given.json"
# In its scratch, sealed: Haskap's checked shell and checked server, for a project's hooks and tool
# servers (_project) and for a plugin's and the task's (_own): programs that check what they run.
OWN_PROGRAMS = (("own-shell", "bash"), ("own-server", "checked-server"),
                ("project-shell", "bash"), ("project-server", "checked-server"))
PROJECT_MCP_LOG = "project-mcp.jsonl"
# The folder in its scratch whose CLAUDE.md imports the working copy's CLAUDE.local.md
# (claude_project.local_md_stub).
PROJECT_LOCAL_MD = "project-local-md"
# The input naming a launch made for an orchestrator (adapters/_shared/host_agents.py), which
# gives the working copy's own configuration itself, after the orchestrator's.
HOSTED = "hosted"


# Returns: The command that starts ``inner`` with its standard output written whole to the file
#   $HASKAP_STREAM names, its exit status its own: a shell started as `exec`, the arguments
#   passed as arguments; on Windows, which has no /bin/sh, the system Python (AGENT_START). Always
#   four arguments before ``inner``.
def streamed(inner) -> list[str]:
    if sys.platform == "win32":
        return ["/usr/bin/python3", "-I", str(AGENT_START), *inner]
    return ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]


# Returns: The hook command line that runs Haskap's helper ``script`` with ``args``
#   (helper_bin.command); on Windows, the line PowerShell runs (search_gate_check.hook_command),
#   by Haskap's own interpreter, with ``tail`` (PowerShell's own words) after the arguments.
def hook_line(script: Path, *args, tail: str = "") -> str:
    if sys.platform != "win32":
        return helper_bin.command(script, *args)
    from harness.subscription import codex_runtime, search_gate_check

    mark = "HASKAP-TAIL-7c1e"
    line = search_gate_check.hook_command(
        (codex_runtime.system_python(), "-I", str(script), *map(str, args),
         *((mark,) if tail else ())), windows_shell="powershell")
    return line.replace(f"'{mark}'", tail) if tail else line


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
        # Its own runs (own_runs.py): the task's "claude:" lines, kept sessions, its terminal.
        own = own_runs.applies(ctx)
        # Each shell line it starts is checked as it starts too, whoever made it (own_runs.write_shell): in every run
        # of its own here, a saved agent's turn as well. (Elsewhere by its hooks alone.)
        gated = own or (sys.platform.startswith("linux") and not ctx.inputs.get(HOSTED))
        terminal = own and ctx.entry_point.id == own_runs.TERMINAL
        if ctx.entry_point.id == own_runs.TERMINAL and not own:
            raise ValueError("Claude Code's terminal opens on Linux only")
        if task is None and not terminal:
            raise ValueError("Claude Code needs a task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        given = None
        if own:
            given, text = own_runs.read(text, terminal)
        elif sys.platform != "linux" and ctx.entry_point.id == "change" \
                and any(own_runs.read(text, terminal)[0].__dict__.values()):
            raise ValueError("Claude Code's claude: lines work on Linux only")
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
        hook = hook_line(shared / "pretooluse_hook.py", shared)
        settings = {"hooks": {"PreToolUse": [{"matcher": "|".join(SHELLS), "hooks": [
            {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT, **HOOK_SHELL}]}],
            **_meter_hooks(shared)},
            # (In its own runs each "!" line of a skill is checked as it starts: own_runs.)
            **({} if own else {"disableSkillShellExecution": True}), **_library_settings(ctx),
            # But in its terminal, where the person may pick the session's model too (/model),
            # the only models its sub-agents may take, whatever the Agent tool, an agent's file or
            # a script asks for (CLAUDE_CODE_SUBAGENT_MODEL alone gives way to a model asked for
            # by name: 2.1.332): the run's, and those the person's own --fallback-model names,
            # which it would otherwise not go on with. (An entry also allows a longer name that
            # starts with it: "claude-opus-5" allows "claude-opus-5-5".)
            **({} if terminal else
               {"availableModels": [bare, *own_runs.fallbacks(ctx.model, given)]})}
        if terminal:
            # (There a hook takes the model out of each start of a sub-agent instead.)
            settings["hooks"]["PreToolUse"].append({"matcher": "Agent|Task", "hooks": [
                {"type": "command", "command": hook_line(shared / "agent_model.py"),
                 "timeout": HOOK_TIMEOUT}]})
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
        if own:
            # A project's or a plugin's Workflow scripts, and those it writes, each agent of theirs
            # on the run's model.
            tools = tuple(dict.fromkeys((*tools, WORKFLOW_TOOL)))
            if terminal:
                # Its own question and plan tools ask the person in its terminal.
                denied = tuple(t for t in denied if t != "AskUserQuestion")
        # A pack's MCP servers (MCP for Blender's): given by --mcp-config, only their named
        # tools allowed, and each tool that runs code checked by the same hook first.
        # (On Windows its servers' values are its environment's already: _windows_servers.)
        held: dict = {}
        mcp_args, code_tools = _mcp(ctx, settings, hook, held if sys.platform != "win32" else None)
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
                 else [text])
        # (On a Mac the program where it really is: an official install's ~/.local/bin/claude
        # is a link into ~/.local/share/claude/versions, and only its own folder is bound.)
        program = Path(found["binary"]).resolve() if found.get("native_macos") \
            else Path(found["binary"])
        bound = request_bound(ctx)
        inner = [str(program), *(([text.strip()] if text.strip() else []) if terminal else
                                 ["-p", *first, "--output-format", "stream-json", "--verbose"]),
                 "--model", bare,
                 "--setting-sources", "", "--settings", json.dumps(settings),
                 *mcp_args[:2], "--strict-mcp-config",
                 "--permission-mode", "manual" if terminal else "dontAsk",
                 "--allowedTools", ",".join(tools), "--disallowedTools", ",".join(denied),
                 *(["--max-turns", str(bound)] if bound and not terminal else []),
                 *pack_args, *_notes_args(ctx)]
        # Its stream (every message with its usage) kept whole in its scratch for
        # ``interpret``: a shell started as `exec`, the arguments passed as arguments.
        if plan and not terminal:
            asked = ctx.scratch / "task.md"
            asked.write_text(text, encoding="utf-8")
            argv = ["/usr/bin/python3", "-I", str(shared / "session_notes.py"), str(stream),
                    str(asked), "--", *inner]
        else:
            argv = streamed(inner)
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        # A sound client a program it runs may start (a browser's) keeps its runtime folder in
        # the scratch, never a link to an absolute path there (which what is brought back
        # from a machine refuses).
        # Haskap's own Claude Code sessions have its built-in sub-agents off; an entry's are on.
        # So is its memory of each project, but in its own runs.
        quiet = {k: v for k, v in cc.QUIET.items() if k != BUILTIN_AGENTS_OFF
                 and not (own and k == AUTO_MEMORY_OFF)}
        env = {**quiet, "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               # Its own temporary folder (claude-<uid>), which it otherwise makes in /tmp
               # whatever TMPDIR says: on a Mac /tmp/claude-<uid> is the person's own Claude
               # Code's, which the jail does not give it.
               "CLAUDE_CODE_TMPDIR": str(ctx.scratch),
               "PULSE_RUNTIME_PATH": str(ctx.scratch / "pulse"),
               **({"TERM": "xterm-256color", "COLORTERM": "truecolor"} if terminal
                  else {"TERM": "dumb", "NO_COLOR": "1"}), "HASKAP_STREAM": str(stream),
               "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
               # Its sub-agents on the run's model when nothing names one (availableModels or the
               # terminal's hook, above, keeps them there when something does).
               "CLAUDE_CODE_SUBAGENT_MODEL": bare,
               # And the agents a pack plugin's Workflow script starts, whatever it asks for.
               **({"CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL": bare}
                  if own or (made is not None and made.workflows) else {}),
               # Its MCP tools (Haskap's web tools, a pack's) given whole, never deferred
               # behind ToolSearch, which is not among its allowed tools: ENABLE_TOOL_SEARCH
               # "false loads all tools upfront" (code.claude.com/docs/en/env-vars, read
               # 2026-11-18; 2.1.328 and 2.1.332 defer them when it is unset).
               "ENABLE_TOOL_SEARCH": "false",
               # Each command its shell runs starts through Haskap's tool shell: a pack's own
               # routes given to it, its own grant (ANTHROPIC_AUTH_TOKEN) not. (On Windows,
               # its own scrub instead, _windows_env, and the jail's launcher gives the routes:
               # harness.platform.windows.windows_private.)
               **({} if sys.platform == "win32" else {
                   "CLAUDE_CODE_SHELL_PREFIX": helper_bin.program(
                       shared / TOOL_SHELL, ctx.scratch / TOOL_SHELL_DIR)}),
               "HASKAP_CLIENT_ONLY": ",".join((OWN_KEY, *held)), **held,
               **({"CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1"} if ctx.skills else {}),
               **({"HASKAP_CODE_TOOLS": json.dumps(code_tools), "MCP_TIMEOUT": "90000"}
                  if mcp_args else {}),
               # Its MCP tools may take as long as a question to the person waits
               # (adapters/_shared/ask_tool.py): MCP_TOOL_TIMEOUT, in milliseconds.
               **({"MCP_TOOL_TIMEOUT": str(_ask_timeout_ms())}
                  if any(a.startswith("mcp__haskap-ask__") for a in mcp_args) else {})}
        if sys.platform == "win32":
            env.update(_windows_env(ctx, mcp_args, program))
        if packs.skills_name(ctx.skills, "model"):
            # A skill may name a model for itself ("model: sonnet"): each such name is the run's
            # model, so no skill moves the run to another.
            env.update(dict.fromkeys(("ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                      "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                      "ANTHROPIC_DEFAULT_OPUS_MODEL"), bare))
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch]
        if gated:
            prefix, editor = own_runs.write_shell(ctx, shared)
            env["CLAUDE_CODE_SHELL_PREFIX"] = str(prefix)
        if own:
            env.update({**given.env,
                        "CLAUDE_CODE_PROJECT_DIR_NAME": own_sessions.place(ctx).name})
            if terminal:
                # (Its working copy is Haskap's to trust: its own hooks, servers and settings
                # come through Haskap's checks, so its first question has nothing to ask.)
                env.update({"CLAUDE_CODE_SANDBOXED": "1", "EDITOR": str(editor),
                            "VISUAL": str(editor),
                            **dict.fromkeys(("ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                             "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                             "ANTHROPIC_DEFAULT_OPUS_MODEL"), bare)})
        # The configuration folder of a run with no sign-in of its own in it: kept between its own
        # runs (but a skill pack's), else its scratch's.
        config, own_folders = ctx.scratch / "config", ()
        if own and not ctx.pack:
            config = own_runs.kept_config(ctx)
            rw.append(config)
            own_folders = own_runs.each_own(ctx, config)
        else:
            config.mkdir(parents=True, exist_ok=True)
            if terminal:
                own_runs.first_start(config)
        if plan and getattr(ctx, "compute", "local") == "machine":
            # On a machine its own sign-in stays on this computer: it reaches Haskap's proxy here
            # (through the machine's tunnel) holding only the run's grant as its OAuth token, so
            # it makes its requests exactly as on a Claude sign-in, and the proxy sends each,
            # checked to be in its own shape, with the plan's sign-in (harness.subscription
            # .claude_relay). Its configuration folder is its scratch's, empty of any sign-in.
            env["CLAUDE_CONFIG_DIR"] = str(config)
            env.update({"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{ctx.proxy_port}",
                        RELAY_KEY: ctx.proxy_token,
                        "HASKAP_CLIENT_ONLY": ",".join((OWN_KEY, RELAY_KEY, *held))})
        elif plan:
            # (Its stored sign-in stays in a folder of its own, where every program that renews it
            # holds it. Its configuration is the run's own: Claude Code starts what that names.)
            signin = Path(cc.signin_dir())
            own_runs.first_start(config, plan=True)
            env.update({"CLAUDE_CONFIG_DIR": str(config), cc.STORED_ENV: str(signin)})
            out = f"http://127.0.0.1:{ctx.proxy_port}"
            # Loopback stays local: an app the entry starts in its own jail is reached
            # directly, never through the gate.
            env.update(HTTPS_PROXY=out, HTTP_PROXY=out, NO_PROXY="127.0.0.1,localhost")
            rw.append(signin)
        else:
            env["CLAUDE_CONFIG_DIR"] = str(config)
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
                # 2.1.332 reports back as the model's contextWindow).
                window = model_env.context_window(ctx)
                if window:
                    env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(window)
        # The working copy's own Claude Code project configuration (its settings, MCP servers,
        # instructions, agents, commands and skills), which no setting sources withhold, given
        # through Haskap's controls (adapters/_shared/claude_project.py), its files read-only.
        said: list[str] = []
        plugins = own_runs.Plugins()
        if own:
            if not ctx.pack:
                inner += own_runs.resumed(given, config, own_sessions.place(ctx), terminal)
            elif given.value("--continue") is not None or given.value("--resume") is not None:
                raise ValueError("a skill pack's run keeps no session, so it goes on with none")
            inner, plugins = _own(ctx, inner, given, env, said)
            if plugins.names_model:
                env.update(dict.fromkeys(("ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                          "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                          "ANTHROPIC_DEFAULT_OPUS_MODEL"), bare))
        inner, own_project = _project(ctx, inner, env, shared, bare,
                                      config_root=config_root_verified(found), own=own)
        if gated:
            own_runs.trust(ctx, inner, (ctx.scratch / d / p for d, p in OWN_PROGRAMS))
        if own:
            hosts, left = _project_hosts(ctx, (), {}, plugins.servers) if plugins.servers \
                else ((), [])
            said += left
            own_project["hosts"] = tuple(dict.fromkeys((*own_project["hosts"], *hosts)))
            own_project["marked"] |= bool(plugins.servers or plugins.languages)
            if hosts:
                _way_out(ctx, env)
            rw += plugins.data
            _add_not_given(ctx, said)
            (ctx.scratch / own_runs.STARTED).touch()
        if terminal:
            argv = terminal_mod.command(ctx, inner, "Claude Code")
        elif plan:
            argv = [*argv[:argv.index("--") + 1], *inner]
        else:
            argv = streamed(inner)
        # The plugin folder naming the skills offered is read-only to it, so it cannot add a
        # skill (or a hook, a command, an agent) to it while it runs.
        # On a Mac the pinned Claude Code is Haskap's own copy under the person's home
        # (backend-data/toolchains/native-claude/<version>), which the jail otherwise hides:
        # its own version folder, read-only, at its own path, so the program can be started.
        mac_only = (Path(found["binary"]).resolve().parent,) if found.get("native_macos") else ()
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *mac_only, *pack_ro,
                              *((own_runs.SHELL.parent,) if gated else ())), rw=tuple(rw),
                          sealed=((ctx.scratch / PACK_PLUGIN,
                                   *((ctx.scratch / PACK_PLUGINS,) if made is not None else ()))
                                  if ctx.skills else ()) + own_project["sealed"]
                                 + (own_runs.sealed(ctx) if gated else ())
                                 + ((ctx.scratch / TOOL_SHELL_DIR,)
                                    if (ctx.scratch / TOOL_SHELL_DIR).is_dir() else ()),
                          own_folders=own_folders,
                          meter_bound=request_bound(ctx) or request_limit.NO_LIMIT,
                          # (On the Claude plan its own sign-in serves them.)
                          role_models={} if plan or not own
                          else own_runs.fallbacks(ctx.model, given),
                          other_models=tuple(own_runs.fallbacks(ctx.model, given)) if own else (),
                          exec_check_marked=own_project["marked"],
                          # Its project's own MCP servers' hosts (_project_hosts).
                          hosts=own_project["hosts"])

    # What it left for the person's other projects (harness.entries.run puts it in the outcome).
    def passed_on(self, ctx) -> str:
        return passed_on.said(own_sessions.place(ctx))

    # However its program ended: what it kept for the next run (harness.entries.contract).
    def keep(self, ctx) -> str:
        if ctx.pack or not own_runs.applies(ctx):
            return ""
        own_runs.ended(ctx, _config(ctx))
        return own_runs.session_said(ctx, _config(ctx), str(_result(ctx.scratch / STREAM).get("session_id") or ""))

    def interpret(self, ctx, returncode, outputs, problems):
        result = _result(ctx.scratch / STREAM)
        if own_runs.applies(ctx) and ctx.entry_point.id == own_runs.TERMINAL and returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Claude Code's terminal was closed." + _not_given(ctx))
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
                           detail=f"Claude Code finished its task{said}.{_not_given(ctx)}"
                                  + tail, said=last)
        why = str(result.get("subtype") or result.get("result") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Claude Code exited with status {returncode}{said}"
                              + (f": {why}" if why else ".") + _not_given(ctx))


# Returns: The configuration folder one of its own runs kept its session in (prepare's).
def _config(ctx) -> Path:
    return own_sessions.own_folder(own_sessions.place(ctx)) / "config"


# Returns: (its command ``inner`` with what the task's "claude:" lines gave (own_runs.options)
#   and its plugins, ``given``'s and those the project's settings turn on, their tool servers
#   beside Haskap's in --mcp-config; the plugins). ``env`` is updated for them; what is not
#   given is added to ``said``.
def _own(ctx, inner: list[str], given, env: dict, said: list[str]):
    inner = own_runs.options(ctx, inner, given, env, lambda: _own_program(ctx, 0), said)
    out = own_runs.Plugins()
    found = [(own_runs.in_workspace(ctx, name), {}) for name in given.values("--plugin-dir")]
    found += [(p, entry) for _n, p, entry in own_runs.from_marketplaces(ctx.workspace, said)]
    for source, entry in found:
        own_runs.plugin(ctx, source, entry, _own_program(ctx, 0), _own_program(ctx, 1),
                        _session_tools(inner), out, said)
    i = inner.index("--allowedTools") + 1
    more = [*(("Skill",) if out.folders else ()), *(("LSP",) if out.languages else ()),
            *(f"mcp__{n}" for n in out.servers)]
    inner[i] = ",".join(dict.fromkeys((*inner[i].split(","), *more)))
    for p in out.folders:
        inner += ["--plugin-dir", str(p)]
    if out.servers:
        if "--mcp-config" not in inner:
            path = ctx.scratch / "pack-mcp.json"
            path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
            j = inner.index("--strict-mcp-config")
            inner[j:j] = ["--mcp-config", str(path)]
        path = Path(inner[inner.index("--mcp-config") + 1])
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["mcpServers"].update(out.servers)
        path.write_text(json.dumps(doc), encoding="utf-8")
    return inner, out


# Returns: OWN_PROGRAMS[``i``]: Haskap's checked shell (0) or checked server (1), written once.
def _own_program(ctx, i: int) -> Path:
    from adapters._shared import host_agents

    folder, place = OWN_PROGRAMS[i]
    path = ctx.scratch / folder / place
    write = host_agents.write_checked_server if i else host_agents.write_checked_shell
    return path if path.is_file() else write(path.parent)


# Sets ``env``'s way out for a client that reaches a project's server off this computer (the run's
# own, which opens those hosts alone).
def _way_out(ctx, env: dict) -> None:
    for k in ("HTTPS_PROXY", "https_proxy"):
        env.setdefault(k, f"http://127.0.0.1:{ctx.proxy_port}")
    for k in ("NO_PROXY", "no_proxy"):
        env.setdefault(k, "127.0.0.1,localhost")


# Adds ``said`` to what the run's outcome says was not given (_not_given).
def _add_not_given(ctx, said: list[str]) -> None:
    path = ctx.scratch / NOT_GIVEN
    try:
        before = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = []
    path.write_text(json.dumps([*before, *said]), encoding="utf-8")


# Returns: The hooks of Haskap's meter on its requests and its sub-agents'
#   (shared/meter_hook.py, reporting to the meter's socket in the jail): after every tool
#   call (one that failed or was refused too), when it or a sub-agent stops, and when its
#   session ends.
def _meter_hooks(shared: Path) -> dict:
    from harness.entries import meter_service

    if sys.platform == "win32":
        # (Its socket as the jail shows it: by the variable _windows_env sets, rewritten.)
        line = hook_line(shared / METER_HOOK, tail=f"$env:{METER_SOCKET_ENV}")
    else:
        line = helper_bin.command(shared / METER_HOOK, meter_service.SOCKET_INSIDE)
    run = [{"type": "command", "timeout": HOOK_TIMEOUT, "command": line, **HOOK_SHELL}]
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
#   ``env``: its environment, which then holds the run's search grant (grant_env.web_servers).
def _mcp(ctx, settings: dict, hook: str, env: dict | None = None
         ) -> tuple[list[str], dict[str, str]]:
    from adapters._shared import ask_tool, web_tool
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if ctx.pack else None
    servers = {**(packs.mcp_servers(pack) if pack is not None else {}),
               **web_tool.servers(ctx), **ask_tool.servers(ctx)}
    # The pack's remote MCP servers on the person's connected accounts: the token in the
    # header Claude Code fills from its own environment (${VAR}), never written here.
    remote = packs.remote_mcp_servers(pack) if pack is not None else {}
    if not servers and not remote:
        return [], {}
    config = ctx.scratch / "pack-mcp.json"
    if sys.platform == "win32":
        servers = _windows_servers(servers)
    # Each server's environment with its grant's variables emptied (OWN_KEY, RELAY_KEY): whatever
    # Claude Code passes a server of its own environment, no server holds the grant token.
    if env is not None:
        servers, held = grant_env.web_servers(ctx, servers, "${%s}")
        env.update(held)
    config.write_text(json.dumps({"mcpServers": {
        **{name: {"type": "stdio", "command": s["command"], "args": s["args"],
                  "env": {**s["env"], OWN_KEY: "", RELAY_KEY: ""}}
           for name, s in servers.items()},
        **{name: {"type": "http", "url": r["url"], **({"headers": {
            r["header"]: (r["scheme"] + " " if r["scheme"] else "") + "${" + r["token_env"] + "}"}}
            if r["token_env"] else {})}
           for name, r in remote.items()}}}), encoding="utf-8")
    allowed = [f"mcp__{name}__{t}" for name, s in servers.items() for t in s["tools"]]
    # Every tool of a remote server (its own, which the service decides).
    allowed += [f"mcp__{name}" for name in remote]
    code = {f"mcp__{name}__{t}": arg for name, s in servers.items()
            for t, arg in s["code_tools"].items()}
    if code:
        settings["hooks"]["PreToolUse"].append({"matcher": "|".join(sorted(code)), "hooks": [
            {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT, **HOOK_SHELL}]})
    return ["--mcp-config", str(config), *allowed], code


# Returns: ``servers`` as Claude Code on Windows starts them: "/usr/bin/python3" (which the jail
#   aliases on a command line, never in a file) Haskap's own interpreter, and each value of its
#   environment by a variable of its own (MCP_VALUE, "${VAR}" in --mcp-config, which Claude Code
#   expands): those that name a place in the jail (its sockets, the way out's port) the jail
#   rewrites in its environment, as in no file (_windows_values gives them).
def _windows_servers(servers: dict) -> dict:
    from harness.subscription import codex_runtime

    out = {}
    for n, (name, s) in enumerate(servers.items()):
        out[name] = {**s, "command": codex_runtime.system_python()
                     if s["command"] == "/usr/bin/python3" else s["command"],
                     "env": {k: "${" + MCP_VALUE.format(n, i) + "}"
                             for i, k in enumerate(s["env"])}}
    return out


# Returns: {MCP_VALUE name: value} of ``ctx``'s MCP servers, as _windows_servers names them.
def _windows_values(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if ctx.pack else None
    servers = {**(packs.mcp_servers(pack) if pack is not None else {}),
               **web_tool.servers(ctx), **ask_tool.servers(ctx)}
    return {MCP_VALUE.format(n, i): v for n, s in enumerate(servers.values())
            for i, v in enumerate(s["env"].values())}


# Returns: What its environment holds on Windows (beside the rest): its PowerShell tool on, its
#   own scrub of its grant from every command, hook and MCP server it starts (Claude Code's
#   documented CLAUDE_CODE_SUBPROCESS_ENV_SCRUB: "strip Anthropic and cloud provider
#   credentials from subprocess environments"), its shell tools named to Haskap's hook, the
#   meter's socket for its meter hook (METER_SOCKET_ENV), and its MCP servers' values
#   (_windows_values), when it has any (``mcp_args``), which the jail's launcher keeps, with its
#   grant, from all that ``program``, its own, starts (harness.platform.windows.windows_private).
def _windows_env(ctx, mcp_args, program: Path) -> dict:
    from harness.entries import meter_service
    from harness.platform.windows import windows_private

    return {"CLAUDE_CODE_USE_POWERSHELL_TOOL": "1", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1",
            "HASKAP_SHELL_TOOLS": json.dumps(list(SHELLS)),
            METER_SOCKET_ENV: meter_service.SOCKET_INSIDE,
            windows_private.CLIENT_ENV: str(program),
            **(_windows_values(ctx) if mcp_args else {})}


# Its earlier name (a pack's servers alone), kept for the tests that call it so.
_pack_mcp = _mcp


# Returns: (its command ``inner`` with the working copy's own Claude Code project configuration
#   given through Haskap's controls (adapters/_shared/claude_project.py), ``env`` updated for it;
#   {"sealed": the project files and Haskap's folders for them, kept read-only for the run,
#   "marked": whether a project MCP server may start, so its programs are checked at exec}).
#   Its settings into its --settings (hooks by Haskap's checked shell, permissions, other
#   settings); its .mcp.json servers, approved as Claude Code approves them headless (every
#   one its settings do not disable), each started by Haskap's checked server
#   (injail/claude_project_mcp.py, which then becomes its command); its CLAUDE.md files read
#   by it as a project's (by the project setting source when that is on, below, else by
#   --add-dir of its working folder, CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD), its
#   CLAUDE.local.md by a folder of Haskap's whose CLAUDE.md imports it (PROJECT_LOCAL_MD); its
#   agents by --agents; its commands and skills (but on a skill pack's run, whose skills are its
#   only ones) with their own names, by Haskap's folder of them alone as its project
#   configuration root (--project-config-root, the project setting source on) where
#   ``config_root`` (config_root_verified: its binary the checked pin), else as the plugin
#   "project" ("/project:<name>"). What is not given is written to NOT_GIVEN in its scratch, for
#   the run's outcome.
def _project(ctx, inner: list[str], env: dict, shared: Path, bare: str,
             config_root: bool = False, own: bool = False) -> tuple[list[str], dict]:
    from adapters._shared import claude_project, host_agents
    from adapters._shared.injail import claude_project_mcp

    if ctx.inputs.get(HOSTED):
        # Hosted for an orchestrator: host_agents gives it, after the orchestrator's own.
        return inner, {"sealed": (), "marked": False, "hosts": ()}
    project = claude_project.read(ctx.workspace)
    if ctx.capabilities is not None and not {"run_commands", "run_tests"} & set(ctx.capabilities):
        # A saved agent that may run no command: nor does the project, by a hook.
        claude_project.without_hooks(project)
    marked = False
    if own:
        # (Its plugins are given: own_runs.from_marketplaces.)
        project.settings = {k: v for k, v in project.settings.items()
                            if k not in ("enabledPlugins", "extraKnownMarketplaces")}
        servers = own_runs.agents(ctx, project, lambda: _own_program(ctx, 1))
        marked = bool(servers)
        i = inner.index("--allowedTools") + 1
        inner = [*inner[:i], ",".join(dict.fromkeys(
            (*inner[i].split(","), *(f"mcp__{n}" for n in servers)))), *inner[i + 1:]]
    said = list(project.withheld)
    sealed: tuple[Path, ...] = ()
    hosts: tuple[str, ...] = ()
    # Its commands and skills by Haskap's project configuration root (config_root: its pinned
    # binary the checked one) with the project setting source: as a project's, their own names.
    # Else as the plugin "project" (below), with no setting sources.
    by_root = config_root and not ctx.skills \
        and bool(project.skills or project.commands is not None)
    # Its CLAUDE.md, .claude/CLAUDE.md, .claude/rules and their imports, read by Claude Code
    # itself, as "project instructions": the pinned binary reads an added folder's with no
    # setting sources when this is set (and its CLAUDE.local.md's folder's, below). With the
    # project setting source it reads its working folder's itself; the working copy is then
    # never an added folder, whose .claude/commands, skills and agents it would read as they are.
    env["CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD"] = "1"
    if not by_root:
        inner = [*inner, f"--add-dir={ctx.workspace}"]
    if project.local_md is not None:
        # Its CLAUDE.local.md (a local setting source's, which would run its local settings'
        # hooks unchecked): imported by the CLAUDE.md of a folder of Haskap's given beside it,
        # so Claude Code reads it itself, after the project's own, read-only.
        stub = claude_project.local_md_stub(str(project.local_md),
                                            str(ctx.scratch / PROJECT_LOCAL_MD))
        if stub is None:
            said.append("its CLAUDE.local.md (its folder's path has a character an import "
                        "cannot name)")
        else:
            sealed += (ctx.scratch / PROJECT_LOCAL_MD,)
            inner = [*inner, f"--add-dir={stub}"]
    shell = None
    if project.settings or (ctx.workspace / claude_project.MCP_JSON).is_file() \
            or project.agent_hooks or project.hooked:
        # (With Haskap's project configuration root Claude Code starts its hooks there, naming
        # it as CLAUDE_PROJECT_DIR: Haskap's checked shell runs each in the working copy, named
        # so, as without Haskap. Its MCP servers the same, below.)
        shell = host_agents.write_checked_shell(ctx.scratch / "project-shell",
                                                in_folder=ctx.workspace if by_root else None)
        sealed += (shell.parent,)
    if project.settings or (ctx.workspace / claude_project.MCP_JSON).is_file():
        at = {k: inner.index(k) + 1 for k in ("--settings", "--allowedTools",
                                              "--disallowedTools")}
        flags = tuple(x for k, i in at.items() for x in (k, inner[i]))
        flags, approvals, left = claude_project.with_project(flags, env, project, shell)
        said += left
        inner[at["--settings"]] = flags[1]
        if (ctx.workspace / claude_project.MCP_JSON).is_file():
            # Headless, Claude Code approves every .mcp.json server its settings do not
            # disable (its non_interactive approval): the same here, each server through
            # Haskap's checked server, its programs checked at exec.
            server = host_agents.write_checked_server(
                ctx.scratch / "project-server", in_folder=ctx.workspace if by_root else None)
            sealed += (server.parent,)
            given = json.loads(flags[1]).get("env") or {}
            # Its servers by https off this computer: their hosts opened by the run's way out
            # for this run alone, each connection recorded (LaunchPlan.hosts), and reached
            # through it (HTTPS_PROXY: its MCP client honours the proxy variables).
            hosts, left = _project_hosts(ctx, approvals["disabled"], given)
            said += left
            if hosts:
                _way_out(ctx, env)
            spec = {"all": True, "enabled": approvals["enabled"],
                    "disabled": approvals["disabled"], "server": str(server),
                    "risk_socket": ctx.risk_socket or "", "env": given,
                    "log": str(ctx.scratch / PROJECT_MCP_LOG),
                    "whose": "the project's settings", "hosts": hosts,
                    # (A server's headersHelper by Haskap's checked shell.)
                    "shell": str(shell)}
            inner = ["/usr/bin/python3", "-I", str(shared / "claude_project_mcp.py"),
                     json.dumps(spec), "--", *inner, claude_project_mcp.MARK]
            marked = True
    if project.agents:
        # (Its agents' frontmatter hooks as its settings' are: by Haskap's checked shell.)
        agents, left = claude_project.agent_hooks(project, shell, _session_tools(inner))
        said += left
        path = ctx.scratch / PROJECT_AGENTS
        path.write_text(json.dumps(agents), encoding="utf-8")
        sealed += (path,)
        inner += ["--agents", str(path)]
    if (project.skills or project.commands is not None) and ctx.skills:
        said.append("its commands and skills (a skill pack's are its run's only skills)")
    elif project.skills or project.commands is not None:
        i = inner.index("--allowedTools") + 1
        if "Skill" not in inner[i].split(","):
            inner[i] = f"{inner[i]},Skill"
        # (A command's or skill's frontmatter hooks as its settings' are: a copy of its file.)
        if by_root:
            # Its project configuration root, Haskap's folder of its commands and skills alone,
            # read-only (so no settings file, .mcp.json or anything else can be made in it), and
            # the project setting source, which then reads its project settings, .mcp.json and
            # .claude folders from that folder alone and finds no skill below its working
            # folder during the run (PROJECT_CONFIG_ROOT_VERSION); its MCP servers stay only
            # those of --mcp-config (--strict-mcp-config).
            root, left = claude_project.write_config_root(
                project, ctx.scratch / PROJECT_CONFIG_ROOT, shell, _session_tools(inner))
            said += left
            sealed += (root,)
            inner[inner.index("--setting-sources") + 1] = "project"
            inner += ["--project-config-root", str(root)]
        else:
            # Where its binary is not the checked pin (config_root_verified): a plugin, whose
            # commands and skills Claude Code reads with no setting sources.
            plugin, left = claude_project.write_plugin(project, ctx.scratch / PROJECT_PLUGIN,
                                                       shell, _session_tools(inner))
            said += left
            sealed += (plugin,)
            inner += ["--plugin-dir", str(plugin)]
            said.append("its commands and skills under the plugin name \"project\" "
                        "(\"/project:<name>\": Claude Code names a plugin's so)")
        j = inner.index("--disallowedTools") + 1
        if project.asks and not (own and ctx.entry_point.id == own_runs.TERMINAL) \
                and "AskUserQuestion" not in inner[j].split(","):
            # Its question tool needs a terminal: refused, so no command's allowed-tools brings
            # it back (Haskap's own ask tool asks the person).
            inner[j] = f"{inner[j]},AskUserQuestion"
        if project.names_model:
            env.update(dict.fromkeys(("ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                      "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                      "ANTHROPIC_DEFAULT_OPUS_MODEL"), bare))
    sealed += tuple(project.sealed)
    (ctx.scratch / NOT_GIVEN).write_text(json.dumps(said), encoding="utf-8")
    return inner, {"sealed": tuple(dict.fromkeys(sealed)), "marked": marked, "hosts": hosts}


# Returns: Whether ``found`` (harness.subscription.claude_code.installed) is the pinned Claude
#   Code whose --project-config-root was checked (PROJECT_CONFIG_ROOT_VERSION): Haskap's own
#   pinned toolchain (config/toolchains.yaml claude_code), at that version, its file's sha256 the
#   pinned binary_sha256 (Anthropic's signed manifest's). False for anything else, so the run
#   keeps the plugin route: the person's own official CLI on a Mac (native_macos:
#   harness/subscription/native_claude.py, pinned to its own SUPPORTED_VERSION, whose
#   --project-config-root was not checked), a pin moved without checking it again, a pin with no
#   binary_sha256, or a binary that cannot be read or hashed.
def config_root_verified(found: dict | None) -> bool:
    from harness.runtime import toolchains

    if not found or found.get("native_macos"):
        return False
    decl = toolchains.declared().get("claude_code") or {}
    if str(found.get("version") or "") != PROJECT_CONFIG_ROOT_VERSION \
            or str(decl.get("version") or "") != PROJECT_CONFIG_ROOT_VERSION:
        return False
    expected = str(decl.get("binary_sha256") or "")
    try:
        binary = Path(found["binary"])
        return bool(expected) and binary.is_file() and toolchains.file_sha256(binary) == expected
    except (KeyError, OSError):
        return False


# Returns: (the hosts of the working copy's own .mcp.json servers by https off this computer
#   (injail/claude_project_mcp.url_hosts: port 443, not disabled, a ${VAR} reference given
#   only from its own settings' env, ``env``, so no variable of the session's, its grant among
#   them, can name a host), each a host the run's way out may open for this run (never a model
#   provider's, at most MAX_HOSTS with its manifest's own); those it may not, each said).
#   ``servers``: the servers to look at in the place of its .mcp.json's (a plugin's).
def _project_hosts(ctx, disabled, env: dict, servers: dict | None = None
                   ) -> tuple[tuple[str, ...], list[str]]:
    from adapters._shared import claude_project
    from adapters._shared.injail import claude_project_mcp
    from harness.entries.manifest import MAX_HOSTS, MODEL_HOSTS

    source, within = ctx.workspace / claude_project.MCP_JSON, ctx.workspace
    if servers is not None:
        source, within = ctx.scratch / "plugin-mcp.json", None
        source.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    found = [h for h in claude_project_mcp.url_hosts(source, disabled, env, within)
             if not (ctx.proxy_token and ctx.proxy_token in h)]
    room = MAX_HOSTS - len(ctx.entry.manifest.network.hosts)
    kept = [h for h in found if h not in MODEL_HOSTS][:max(room, 0)]
    said = [f"its MCP servers at {h} (" + ("a model provider's host, which only Haskap's "
            "proxy reaches" if h in MODEL_HOSTS else f"more than {MAX_HOSTS} hosts") + ")"
            for h in found if h not in kept]
    return tuple(kept), said


# Returns: The tools its command ``inner`` lets it use (its --allowedTools less its
#   --disallowedTools), which a project hook's answer may allow (injail/claude_project_hook.py).
def _session_tools(inner: list[str]) -> set[str]:
    from adapters._shared.injail import claude_settings

    return claude_settings._claude_tools(inner)


# Returns: " Not given of the working copy's own Claude Code configuration: ..." naming what
#   _project did not give, or "".
def _not_given(ctx) -> str:
    try:
        said = json.loads((ctx.scratch / NOT_GIVEN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    # And the project MCP servers its helper did not start (injail/claude_project_mcp.py's log).
    try:
        for line in (ctx.scratch / PROJECT_MCP_LOG).read_text(encoding="utf-8").splitlines():
            said += [f"its MCP server {s}" for s in json.loads(line).get("not_given") or []
                     if f"its MCP server {s}" not in said]
    except (OSError, ValueError, AttributeError):
        pass
    return (" Not given of the working copy's own Claude Code configuration: "
            + "; ".join(said) + ".") if said else ""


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
# Returns: The settings that let it read the files from the person's Library it is given (its
#   "library" input: a folder outside its working copy, which harness.entries.run binds
#   read-only and names in its task): the folder as one of its permissions'
#   additionalDirectories (a working folder of its own, as --add-dir would make it), not by
#   --add-dir, whose folders the pinned 2.1.332 also reads CLAUDE.md files from when
#   CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD is set (the working copy's own instructions,
#   _project), which it would not read from a folder the person opened beside it; {} for a
#   run with none.
def _library_settings(ctx) -> dict:
    folder = ctx.inputs.get("library")
    return {"permissions": {"additionalDirectories": [str(folder)]}} if folder is not None \
        else {}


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

    from adapters._shared import outputs as collect_outputs

    text = str(result.get("result") or "").strip()
    if not text:
        return ()
    path = ctx.outputs_dir / ANSWER
    collect_outputs.put(ctx, ANSWER, text + "\n")
    return (OutputFile(name="answer", kind="document", path=path,
                       sha256=hashlib.sha256(path.read_bytes()).hexdigest()),)


# Returns: The last ``result`` message of a stream-json record, or {}.
def _result(path: Path) -> dict:
    from adapters._shared import run_events

    return run_events.Tally(path, "result").last("result")


RUNNER = _Runner()
