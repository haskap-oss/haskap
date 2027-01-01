# adapters/opencode_adapter/runner.py
# Purpose: How Haskap starts OpenCode as a catalog entry (its project's own pinned release
#   build, unmodified, with the pinned ripgrep its search tools run) and reads how it ended.
#   Everything is set through its documented configuration and variables
#   (services/site/src/docs/content in catalog_upstream/opencode): `opencode run` headless with JSON
#   events and a private server (--standalone), nothing of the person's own OpenCode (its
#   configuration folder, data, cache and state in the run's scratch, a project's own
#   configuration, plugins and skills off, Claude Code's folders not read), its one provider
#   pointed at Haskap's proxy with the run's grant token as its key, every other provider
#   refused by policy, its update checks, sharing, snapshots, model catalogue download,
#   language servers and formatters off, and only its file tools, its shell and its
#   sub-agents offered (web fetch, web search, questions, Code Mode, schedules, artifacts and
#   its own session tools are removed). Every shell command is checked by Haskap first, through
#   Haskap's own OpenCode plugin (plugin/index.js, its documented tool hook), which also keeps
#   the run's grant token out of every shell's environment (its shell hook). A permission it
#   would ask about is refused (a headless run rejects what would ask).
#   Its model: on an API key it speaks the provider's own protocol (Anthropic Messages for
#   Anthropic, Chat Completions for the rest, which the proxy serves for every provider); re-
#   hosted on a plan (harness.entries.rehost) and on OpenRouter it speaks Chat Completions.
#   For a skill pack (harness.entries.packs) the pack's skills are its only skills: a folder
#   of links to them named in its "skills" setting, its built-in skills refused by permission,
#   and the skills' folders bound read-only. That folder and its configuration folder are
#   bound read-only too (LaunchPlan.sealed), so it cannot add a skill or change its settings
#   while it runs.
#   Its sub-agents (its subagent tool, one level deep) run under exactly its own controls:
#   each is a child session of the same server, so in the same jail, with the same plugins
#   (Haskap's checks each child's shell commands too), the same permissions and policies, and
#   the run's one provider and model (the only model its configuration names, so a sub-agent
#   cannot ask for another), through the same way out on the run's grant: their requests are
#   admitted, counted and charged with its own.
#   Project notes from Haskap's memory (the "notes" input) are an AGENTS.md in its scratch,
#   named in its "instructions" setting; the working copy's own AGENTS.md is named there too
#   (read as its project instructions, which a project's configuration being off would withhold).
#   Web search and page reading are Haskap's (adapters/_shared/web_tool.py): its manifest needs
#   Haskap's search, so a run whose settings allow it is given Haskap's fetch and search as a
#   local MCP server in its configuration (mcp.servers, its tools offered directly, not through
#   Code Mode), on the run's search and fetch limits, each search and page recorded; its own
#   web fetch and search stay removed.
#   The working copy's own OpenCode configuration (off as OpenCode reads it:
#   OPENCODE_DISABLE_PROJECT_CONFIG) is given through Haskap's controls in Haskap's own
#   configuration (``project_parts``, injail/project_config.opencode_merged): its agents
#   (.opencode/agents/**/*.md, and its opencode.json's) as text, each its description, mode,
#   display fields and system prompt, its deny and ask rules, never its model (the run's), its
#   request overlays or an allow rule; its commands (.opencode/commands/**/*.md, and its
#   opencode.json's) as text, a shell block of one (!`...`, which OpenCode runs outside its
#   tool permission flow) run by Haskap's checked shell, the run's "shell" (checked first, run
#   confined and without the grant; a pack's commands' too); the MCP servers of its
#   opencode.json (or opencode.jsonc, .opencode/opencode.json(c)), each under its own name, one
#   it starts (a command line) started through Haskap's checked server (checked first, run
#   confined and without the grant, every program it starts checked at exec:
#   LaunchPlan.exec_check_marked), one it reaches by URL as given, on the jail's network; its
#   settings that change only how it works (project_config.OPENCODE_SETTINGS, under Haskap's),
#   its deny and ask rules (after Haskap's: each only narrows), its instructions and local
#   references; its plugins (.opencode/plugin(s): each file or folder linked into Haskap's
#   configuration folder, where OpenCode discovers it, loaded in place, its folder read-only to
#   the run; a local plugin folder its "plugins" names, before Haskap's own plugin, whose hooks
#   then run last and see what a project's plugin changed), each checked as it loads: Haskap's
#   preload in OpenCode's own Bun process (preload/haskap_preload.js) shows every file of each
#   plugin's import graph to Haskap's check before OpenCode starts, and every other file of
#   code it then loads as it loads; one refused is not loaded, so OpenCode does without the
#   plugin that needed it. Its plugin packages (npm or git "plugins" entries, which OpenCode
#   installs itself with npm's installer, scripts off) are installed by Haskap in its jail
#   before it starts (injail/package_install.py: each into a folder of its own in the run's
#   scratch by the pinned npm, scripts off, a git one over https alone, through its way out to
#   npm's registry and the git host, network.input_hosts), each named before Haskap's own
#   plugin and checked as it loads, every file again as it loads (its folder is the run's to
#   write, so not read-only). Not given, each named in the outcome: its model, providers,
#   policies, formatters and language servers and the rest of its opencode.json
#   (project_config.OPENCODE_NOT_GIVEN). Hosted for an orchestrator (whose agent may work in
#   other folders), each session is given its own folder's as it starts
#   (adapters/_shared/injail/project_session.py), with its AGENTS.md (the folder named to its
#   terminal, `opencode <dir>`, read as that folder), its plugins (this configuration folder's
#   plugin/ and plugins/ link the folder each session works in: _project) and plugin packages.
#   On Windows (sys.platform == "win32") its project's own opencode.exe, in Windows' sandbox,
#   naming its pipes itself (the manifest's sandbox.windows_pipes). Its shell is Windows
#   PowerShell, the one it runs there (checked as above; a project command's shell block by
#   Haskap's checked PowerShell, host_agents.write_checked_powershell). No command can read the
#   grant from OpenCode: its processes are closed to the jail's other programs as they start
#   (harness.platform.windows.windows_private), and so is the one that starts it and keeps its events
#   (injail/agent_start.py, in the place of /bin/sh). What names the way out or one of Haskap's
#   sockets is a variable in its configuration ({env:...}), as the jail puts their real place in
#   an environment, never in a file. A project's plugin file is loaded in place through a file of
#   one import (a symbolic link needs an administrator there), a plugin folder by a junction.
#   Its own runs (its change, terminal and web entry points on Linux; not a pack's, not an
#   orchestrator's) go further: kept sessions, the options of its command line, the project's
#   skills, formatters and experimental settings, its Code Mode, and its terminal on the run's
#   page: own_runs.py's header.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import secrets
import shlex
import sys
from pathlib import Path

from adapters._shared import grant_env, jail_path, model_env, own_sessions, skills
from adapters._shared import terminal as terminal_mod
from adapters.opencode_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
PLUGIN = HERE / "plugin"
# Haskap's preload in its process, which checks each of the project's plugins as it loads, the
# variable it is told them by, and its list of what loaded (in the run's scratch).
PRELOAD = HERE / "preload" / "haskap_preload.js"
PLUGINS_ENV = "HASKAP_OC_PLUGINS"
PLUGINS_RECORD = "opencode-plugins-loaded.jsonl"
# The variable its provider reads the run's grant token from: its own, and never a command's
# (Haskap's plugin leaves it out of every shell's environment: HASKAP_CLIENT_ONLY).
GRANT_ENV = "HASKAP_GRANT"
# Windows: the variable its provider's address is read from (see the header).
BASE_ENV = "HASKAP_OPENCODE_BASE"
# The provider id the run's model is named under in its configuration ("haskap/<model>").
PROVIDER = "haskap"
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "opencode-events.jsonl"
SKILLS = "opencode-skills"
# The folder in its scratch holding project notes from Haskap's memory (AGENTS.md).
NOTES = "haskap-notes"
# Its built-in plugins that are removed (its documented plugin control, "-<id>"): every
# provider integration (their catalogues, sign-ins and local-server probes; the run's one
# provider is configured, not discovered), the tools that would reach past its sandbox or
# wait for a person (web fetch and search, questions, image generation, schedules,
# artifacts, its own session and worktree tools), the model catalogue download
# and cache warming. Its policy plugin and its own Console connection ignore removal, so the
# policies below refuse every provider but the run's.
PLUGINS_OFF = ("opencode.provider.*", "opencode.models.dev", "opencode.warming",
               "opencode.tool.webfetch", "opencode.tool.websearch", "opencode.websearch.*",
               "opencode.tool.question",
               "opencode.tool.image-generate", "opencode.tool.schedule",
               "opencode.tool.artifact", "opencode.tools", "opencode.tools.mcp-resources")
# Its permission rules, in order, the last match winning (docs: permissions): everything its
# remaining tools do is allowed (its jail is what confines it, and Haskap checks every
# command first), what reaches past the sandbox or needs a person is denied, and a skill is
# denied unless it is one of a pack's (added after these).
PERMISSIONS = (
    {"action": "*", "resource": "*", "effect": "allow"},
    *({"action": a, "resource": "*", "effect": "deny"}
      for a in ("execute", "webfetch", "websearch", "question",
                "experimental_image_generate", "skill")),
)
# The environment that turns off its update checks, its model catalogue download, its free
# models, a project's own configuration and Claude Code's folders (packages/cli/src/
# server-process.ts, services/updater.ts).
QUIET = {"OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_MODELS_FETCH": "1",
         "OPENCODE_DISABLE_FREE_MODELS": "1", "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
         "OPENCODE_DISABLE_CLAUDE_CODE": "1"}
# The session title it would otherwise ask the model for (one more request per run).
TITLE = "Haskap catalog run"
# The only flag a task's "opencode:" line may give: the agent `opencode run` starts in
# (--agent <id>, packages/cli/src/commands/commands.ts). Its model, provider, output format,
# server and the message are the run's, which Haskap sets. (A model variant rides in the model
# string, provider/model#variant, which is the run's model, not a flag of its own.)
TASK_LINE_ALLOWED = frozenset({"--agent"})


# Returns: OpenCode's own options from the task's "opencode:" lines, in order: only the agent to
#   start in (`opencode: --agent plan`, or a project's own agent by its name), as `opencode run`
#   takes it (--agent <id>); its default agent otherwise.
# Errors: ValueError for anything other than a --agent with a value, or a line it cannot read.
def task_options(task: Path) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r"^[ \t]*opencode[ \t]*:[ \t]*(.*?)[ \t]*\r?$",
                         Path(task).read_text(encoding="utf-8"), re.MULTILINE | re.IGNORECASE):
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"the task's opencode: line cannot be read: {exc}") from None
        i = 0
        while i < len(args):
            flag, eq, inline = args[i].partition("=")
            if flag not in TASK_LINE_ALLOWED:
                raise ValueError(f"the task's opencode: line gives {flag}, which Haskap does not "
                                 "take there (only --agent <id>)")
            value = inline if eq else (args[i + 1] if i + 1 < len(args) else "")
            if not value:
                raise ValueError(f"the task's opencode: line gives {flag} with no agent")
            out += [flag, value]
            i += 1 if eq else 2
    return out


# Returns: (its provider package, the base URL it is given) for ``ctx``: Anthropic Messages
#   for an Anthropic key (the package adds /messages to a base ending in /v1), else Chat
#   Completions at the proxy's root (the package adds /chat/completions).
def _wire(ctx) -> tuple[str, str]:
    from harness import providers
    from harness.providers import wire

    base = model_env.base_url(ctx)
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    a = providers.adapter_of(ctx.model)
    if not rehosted and a is not None and wire.protocol_of(a.id) == wire.ANTHROPIC:
        return "@opencode/ai/providers/anthropic", base + "/v1"
    return "@opencode/ai/providers/openai-compatible", base


# Returns: ``value`` as its configuration file names it: on Windows the variable ``name`` that
#   holds it, as the jail puts a place's real address in the environment only.
def _placed(name: str, value: str) -> str:
    return "{env:" + name + "}" if sys.platform == "win32" and value else value


# Returns: The token limits Haskap's catalogue records for ``ctx.model`` (or ``other`` of its connection) on its route
#   ({"context", "output"}), or {} when it records none.
def _limits(ctx, other: str = "") -> dict:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, other or bare)
    except Exception:
        return {}
    if c is None or not c.context:
        return {}
    return {"context": c.context, **({"output": c.max_output} if c.max_output else {})}


# Returns: The run's whole OpenCode configuration (its global file; the person's and a
#   project's are never read).
def config(ctx, skill_folder: Path | None = None, notes: Path | None = None) -> dict:
    package, base = _wire(ctx)
    mcp = _mcp(ctx)
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    model = {"name": bare, **({"limit": _limits(ctx)} if _limits(ctx) else {})}
    allowed = [{"action": "skill", "resource": name, "effect": "allow"}
               for name, _p in ctx.skills]
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": f"{PROVIDER}/{bare}",
        "update": "disable", "share": "disabled", "snapshots": False,
        "formatter": False, "lsp": False,
        "plugins": [*(f"-{p}" for p in PLUGINS_OFF), str(PLUGIN)],
        "permissions": [*PERMISSIONS, *allowed, *mcp.pop("permissions", [])],
        "policies": [{"action": "provider.use", "resource": "*", "effect": "deny"},
                     {"action": "provider.use", "resource": PROVIDER, "effect": "allow"}],
        "providers": {PROVIDER: {
            "name": "Haskap", "package": package,
            "settings": {"baseURL": _placed(BASE_ENV, base), "apiKey": "{env:" + GRANT_ENV + "}"},
            "models": {bare: model}}},
        **({"skills": [str(skill_folder)]} if skill_folder is not None else {}),
        **({"instructions": instructions} if (instructions := [
            # The working copy's own AGENTS.md, which it reads as its project's instructions
            # (packages/core/src/config/plugin/instruction.ts, projectSource) but with a project's
            # configuration off (OPENCODE_DISABLE_PROJECT_CONFIG: its instruction discovery's
            # "project" is that switch, packages/server/src/routes.ts): named here instead.
            *([str(ctx.workspace / "AGENTS.md")]
              if (Path(ctx.workspace) / "AGENTS.md").is_file() else []),
            *([str(notes)] if notes is not None else [])]) else {}),
        **mcp,
        **plugin_parts(ctx),
    }


# Where Haskap keeps what of the project's own configuration was not given (its scratch).
WITHHELD = "opencode-project-withheld.json"


# Returns: ({"agents", "commands", "servers"} of the project's own OpenCode configuration in
#   ``workspace``, given through Haskap's controls as described above (injail/project_config.
#   opencode_parts: ``server`` Haskap's checked server, ``risk_socket`` the run's; a server
#   named as one of Haskap's, ``own``, not given), what is not given, each said).
def project_parts(workspace: Path, server: Path, risk_socket: str, own=()
                  ) -> tuple[dict, list[str]]:
    from adapters._shared.injail import project_config

    return project_config.opencode_parts(workspace, server, risk_socket, own, GRANT_ENV)


# Returns: What is not given of the project's own configuration (the list ``prepare`` wrote in
#   the run's scratch, and each of its plugins' files Haskap's check refused as it loaded:
#   PLUGINS_RECORD), as a sentence for the outcome; "" for nothing.
def withheld_said(scratch: Path) -> str:
    try:
        said = json.loads((Path(scratch) / WITHHELD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        said = []
    try:
        rows = [json.loads(x) for x in (Path(scratch) / PLUGINS_RECORD).read_text(
            encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        rows = []
    refused = {f"{r.get('file')}" + (f" of its plugin {r['plugin']}" if r.get("plugin") else "")
               + f" (Haskap's safety check refused it: {r.get('reason') or 'no reason given'})"
               for r in rows if isinstance(r, dict) and r.get("allowed") is False}
    said = [*said, *sorted(refused)]
    return (" Of the project's own configuration, not given: " + "; ".join(said) + ".") \
        if said else ""


# Returns: {"agents": ..., "commands": ...} for a run of a pack of several Claude Code plugins
#   (pack.plugins, or a plugin whose agents are given everywhere:
#   harness.entries.packs.role_sets): each plugin's sub-agents as its agents
#   ("<plugin>/<agent>", sub-agents only, their Markdown body their system prompt, no model or
#   permission of their own beyond refusing the shell or edits an agent's tools leave out: an
#   agent only ever narrows what the run allows) and each plugin's slash commands as its
#   commands ("<plugin>:<command>", named as Claude Code names them, a sub-folder's command
#   "<plugin>:<folder>:<command>": harness.entries.packs.plugin_commands; their body the
#   template, ${CLAUDE_PLUGIN_ROOT} filled in as Claude Code fills it); and the sub-agents its
#   author wrote for Codex (pack.codex_agents), under their own names; {} for any other run.
def plugin_parts(ctx) -> dict:
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if getattr(ctx, "pack", "") else None
    plugins = packs.role_sets(pack) if pack is not None else ()
    # (Agents written in words of their own: pack.plugin agent_tools.)
    own_words = bool(plugins and pack.manifest.pack.plugin and pack.manifest.pack.plugin.agent_tools)
    agents, commands = {}, {}
    for p in plugins:
        for f in p.agent_files:
            fm = packs.frontmatter(f)
            if not fm.get("name") or not fm.get("description"):
                continue
            agents[f"{p.name}/{fm['name']}"] = {
                "description": str(fm["description"]), "mode": "subagent",
                "system": packs.body(f),
                **_narrowed(packs.agent_tools(pack, fm.get("tools")) if own_words
                            else fm.get("tools"), fm.get("disallowedTools"))}
        for name, f in packs.plugin_commands(p.commands) if p.commands is not None else ():
            fm = packs.frontmatter(f)
            commands[f"{p.name}:{name}"] = {
                "template": packs.body(f).replace("${CLAUDE_PLUGIN_ROOT}", str(p.root)),
                **({"description": str(fm["description"])} if fm.get("description") else {})}
    for a in packs.codex_agents(pack) if pack is not None else ():
        agents[a.dashed] = {"description": a.description, "mode": "subagent",
                            "system": a.instructions}
    return {**({"agents": agents} if agents else {}),
            **({"commands": commands} if commands else {})}


# Returns: {"permissions": [...]} refusing the shell and edits to an agent whose Claude Code
#   ``tools`` (a list, or names split by commas or spaces) leave them out, or whose
#   ``disallowedTools`` names them; {} for an agent that names none (it has the run's tools).
def _narrowed(tools, refused=None) -> dict:
    if not tools and not refused:
        return {}

    def words(v) -> set[str]:
        return set(v if isinstance(v, list) else str(v or "").replace(",", " ").split())

    names = words(tools) if tools else {"Bash", "Edit", "Write"}
    names -= words(refused)
    deny = ([] if "Bash" in names else ["shell"]) + \
        ([] if names & {"Edit", "Write", "MultiEdit", "NotebookEdit"} else ["edit"])
    return {"permissions": [{"action": a, "resource": "*", "effect": "deny"} for a in deny]} \
        if deny else {}


# Returns: OpenCode's name for MCP server ``server``'s tool ``tool`` (packages/core/src/tool/
#   mcp.ts and runtime.ts: "<server>_<tool>", each part's characters outside [A-Za-z0-9_-] as
#   "_"), the action its permission rules and its tool hook know the tool by.
def mcp_tool_id(server: str, tool: str) -> str:
    clean = lambda t: re.sub(r"[^A-Za-z0-9_-]", "_", t)
    return f"{clean(server).replace('.', '_')}_{clean(tool)}"


# Returns: {"mcp": {"servers": ...}, "permissions": [...]} for a run's MCP servers: Haskap's
#   web and ask tools when the run holds a grant for them (web_tool, ask_tool); the skill pack's
#   own servers (packs.mcp_servers), each with only the tools its manifest names allowed (every
#   other tool of it refused by a rule after them: OpenCode's rules, the last that matches
#   decides); and the pack's remote servers on the person's connected accounts
#   (packs.remote_mcp_servers), the token in the header OpenCode fills from its own
#   environment ({env:...}), never written here, its own OAuth off. Each tool offered directly,
#   not through Code Mode. {} for a run with none.
def _mcp(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if ctx.pack else None
    # Haskap's question to the person too (ask_tool): OpenCode's own limit on one MCP tool
    # call (12 hours) is past the longest a question waits.
    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    local = packs.mcp_servers(pack) if pack is not None else {}
    remote = packs.remote_mcp_servers(pack) if pack is not None else {}
    if not own and not local and not remote:
        return {}
    if sys.platform == "win32":
        # By Haskap's own interpreter ("/usr/bin/python3" is aliased on a command line, never in
        # a file), each value of Haskap's own a variable of its environment (gemini_cli_adapter.
        # runner.mcp_values), which OpenCode fills in.
        from adapters.gemini_cli_adapter import runner as gemini
        from harness.subscription import codex_runtime

        own = {name: {**s, "env": {k: "{env:" + v[2:-1] + "}" for k, v in s["env"].items()}}
               for name, s in gemini.windows_servers(own).items()}
        local = {name: {**s, "command": codex_runtime.system_python()
                        if s["command"] == "/usr/bin/python3" else s["command"]}
                 for name, s in local.items()}
    else:
        # (The run's search grant by its own variable, never in this file: search_env.)
        own, _held = grant_env.web_servers(ctx, own, "{env:%s}")
    servers = {
        # (It starts a local server with its own environment over these: the grants'
        # variables emptied, so no server holds a grant but its own.)
        **{name: {"type": "local", "command": [s["command"], *s["args"]],
                  "environment": {**dict(s["env"]), GRANT_ENV: "", grant_env.OWN_SEARCH: ""},
                  "codemode": False}
           for name, s in {**own, **local}.items()},
        **{name: {"type": "remote", "url": r["url"], "oauth": False, "codemode": False,
                  **({"headers": {r["header"]: (r["scheme"] + " " if r["scheme"] else "")
                                  + "{env:" + r["token_env"] + "}"}} if r["token_env"] else {})}
           for name, r in remote.items()}}
    rules = []
    for name, s in local.items():
        rules.append({"action": mcp_tool_id(name, "x")[:-1] + "*", "resource": "*",
                      "effect": "deny"})
        rules += [{"action": mcp_tool_id(name, t), "resource": "*", "effect": "allow"}
                  for t in s["tools"]]
    return {"mcp": {"servers": servers}, "permissions": rules}


# In its scratch: a skill pack's own plugin as its hooks run it (skills.plugin_hooks).
PACK_HOOKS = "pack-hooks"


# Returns: The Python that runs Haskap's in-jail helpers: the jail's own, on Windows Haskap's.
def _python() -> str:
    if sys.platform != "win32":
        return "/usr/bin/python3"
    from harness.subscription import codex_runtime

    return codex_runtime.system_python()


# Its earlier name, kept for the tests that call it so.
_web = _mcp


# Returns: The variables _mcp's servers name in its environment (grant_env.web_servers).
def search_env(ctx) -> dict[str, str]:
    from adapters._shared import web_tool

    if sys.platform == "win32":
        return {}
    return grant_env.web_servers(ctx, web_tool.servers(ctx), "{env:%s}")[1]


# Returns: {OpenCode's tool id: the argument holding its code, or {"arg", "language"}} for the
#   pack's MCP tools that run code, which Haskap's plugin checks before each call
#   (HASKAP_CODE_TOOLS, shown as adapters/_shared/injail/pretooluse_hook.py shows them).
def code_tools(ctx) -> dict:
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if ctx.pack else None
    local = packs.mcp_servers(pack) if pack is not None else {}
    return {mcp_tool_id(name, t): spec for name, s in local.items()
            for t, spec in s["code_tools"].items()}


class _Runner:

    # Returns: The LaunchPlan: its program with the run's configuration in its own
    #   configuration folder, its JSON events written to its scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        from harness.entries import install

        program = install.program(ctx.entry, ctx.install_dir)
        if not program.is_file():
            raise ValueError("the pinned OpenCode is not installed")
        task = ctx.inputs.get("task")
        # Its own runs (own_runs.py): the task's "opencode:" lines, kept sessions, its terminal.
        own = own_runs.applies(ctx)
        web = own and ctx.entry_point.id == own_runs.WEB
        terminal = web or own and ctx.entry_point.id == own_runs.TERMINAL
        if ctx.entry_point.id in (own_runs.TERMINAL, own_runs.WEB) and not own:
            raise ValueError("OpenCode's terminal and its web page open on Linux only, and not for a "
                             "skill pack")
        if task is None and not terminal:
            raise ValueError("OpenCode needs a task")
        home, conf = ctx.scratch / "home", ctx.scratch / "opencode-config"
        from adapters._shared import host_agents
        from adapters.qwen_code_adapter import runner as qwen

        windows = sys.platform == "win32"
        # (Windows PowerShell itself on Windows, where OpenCode's process is closed to it.)
        shell = Path(qwen.windows_powershell()) if windows else \
            host_agents.write_confined_shell(ctx.scratch / "confined-shell")
        for d in (home, conf):
            d.mkdir(parents=True, exist_ok=True)
        folder, pack_ro = None, ()
        if ctx.skills:
            folder = ctx.scratch / SKILLS
            pack_ro = skills.link(ctx.skills, folder)
        words = Path(task).read_text(encoding="utf-8") if task is not None else ""
        listed = ""
        if web:
            # (Its page is told of the person's Library files in its instructions.)
            from harness.entries.run import without_library_note

            words, listed = without_library_note(words, ctx.inputs.get("library"))
        notes = write_notes(ctx, listed)
        doc = config(ctx, folder, notes)
        self._install = None
        given, image_model, moved = None, "", ""
        if own:
            given, text = own_runs.read(words, terminal)
            image_model = _image_model()
            doc = own_runs.configured(doc, ctx.workspace, terminal, image_model,
                                      model_env.base_url(ctx).removesuffix("/v1") + "/v1")
        doc, project_ro, project_env = self._project(ctx, doc, conf, shell if own else None)
        small = own_sessions.other_models(ctx.model, [given.value(own_runs.SMALL) or ""]) if own else {}
        for name in small:
            own_runs.small_model(doc, name, _limits(ctx, name))
        if web:
            # The terminal of its page: its command lines still go to Haskap's checked shell.
            from adapters._shared import own_pages
            from adapters.roo_cli_adapter import runner as roo

            # (And its SHELL, which its server starts until it has read its settings.)
            doc["shell"] = str(own_pages.terminal_shell(shell.parent, roo.write_checked_server(
                shell.parent, HERE.parent / "_shared" / "injail"), Path(doc["shell"])))
        (conf / "opencode.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        if own:
            inner, moved = _own_argv(ctx, str(program), given, text, terminal)
            if web:
                if text.strip() or any(f != own_runs.SMALL for f, _v in given.options):
                    raise ValueError("a task of OpenCode's web page holds only opencode: --continue, "
                                     f"--session or {own_runs.SMALL} lines: what it should do is said in the page")
                start = shell.parent / "web.sh"
                start.write_text(own_runs.web_script(str(program), ctx.scratch / "web.log"),
                                 encoding="utf-8")
                inner = ["/bin/bash", "--norc", str(start)]
        else:
            extra = task_options(Path(task))
            # The task without its "opencode:" lines (they are its options, not its message).
            message = "".join(line for line in Path(task).read_text(encoding="utf-8")
                              .splitlines(True) if not line.lstrip().lower()
                              .startswith("opencode:"))
            inner = [str(program), "run", "--standalone", "--format", "json", "--title", TITLE,
                     *extra, message]
        shared = HERE.parent / "_shared" / "injail"
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = ["/usr/bin/python3", "-I", str(shared / "agent_start.py"), *inner] if windows \
            else ["/bin/sh", "-c", moved + 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        # A skill pack's own plugin hooks, run by Haskap's plugin on OpenCode's like events.
        packed = skills.plugin_hooks(ctx.pack, ctx.scratch / PACK_HOOKS, shared)
        hosts: tuple[str, ...] = ()
        http_hosts: tuple[str, ...] = ()
        if self._install is not None:
            # The project's plugin packages installed first (Haskap's install, in this jail,
            # through its way out), then given: injail/package_install.py. (Of their hosts,
            # those of a tarball by plain http: port 80 too.)
            install, hosts, http_hosts = self._install
            helper = shared / "package_install.py"
            if not windows:      # (There agent_start.py does it.)
                argv[2] = (f"given=$(/usr/bin/python3 -I {shlex.quote(str(helper))} "
                           "\"$HASKAP_OC_INSTALL\" --opencode-sh) || exit 65; eval \"$given\"; "
                           "unset HASKAP_OC_INSTALL; " + argv[2])
        if terminal:
            # (Its packages' install, if any, before its terminal opens in place of its events.)
            argv = [*argv[:2], argv[2].replace(' > "$HASKAP_STREAM"', ""), "sh",
                    *terminal_mod.command(ctx, inner, "OpenCode")]
        xdg = ctx.scratch / "xdg"
        kept = own_runs.kept_home(own_sessions.place(ctx)) if own else (xdg / "data", xdg / "state")
        held = search_env(ctx)
        env = {
            **QUIET,
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            **({"TERM": "xterm-256color", "COLORTERM": "truecolor",
                **terminal_mod.editor(shell.parent, shell)} if terminal
               else {"TERM": "dumb", "NO_COLOR": "1"}), **({} if windows else {"SHELL": doc["shell"] if web else "/bin/bash"}),
            # Its bundled ripgrep first: its search tools find it there and download none.
            "PATH": jail_path.jail_path(program.parent, *((shell.parent,) if windows else ()),
                                        git=True),
            "OPENCODE_CONFIG_DIR": str(conf),
            "XDG_CONFIG_HOME": str(xdg / "config"), "XDG_DATA_HOME": str(kept[0]),
            "XDG_CACHE_HOME": str(xdg / "cache"), "XDG_STATE_HOME": str(kept[1]),
            "HASKAP_STREAM": str(ctx.scratch / EVENTS),
            # The grant token, named only in its configuration's {env:...} (never a key), and
            # kept out of every shell it starts by Haskap's plugin (HASKAP_CLIENT_ONLY).
            GRANT_ENV: ctx.proxy_token,
            "HASKAP_CLIENT_ONLY": ",".join((GRANT_ENV, *held,
                                            *((own_runs.PASSWORD_ENV,) if web else ()))), **held,
            **({own_runs.PASSWORD_ENV: secrets.token_urlsafe(24)} if web else {}),
            **(given.env if own else {}),
            # The shell Haskap's plugin starts every command in: Haskap's confined shell
            # (host_agents.confined_shell_text), in a folder sealed read-only.
            "HASKAP_CONFINED_SHELL": str(shell),
            # The pack's MCP tools that run code, each checked by Haskap's plugin first.
            **({"HASKAP_CODE_TOOLS": json.dumps(code_tools(ctx))} if code_tools(ctx) else {}),
            **({"HASKAP_PLUGIN_HOOKS": json.dumps({
                "argv": [_python(), "-I", str(shared / "plugin_hooks.py")],
                "spec": packed.spec, "events": sorted(packed.events)})} if packed else {}),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            **(self._windows_env(ctx, program) if windows else {}),
            # The project's own plugins, each checked as it loads (preload/haskap_preload.js).
            **project_env,
            # Its plugin packages, which Haskap installs before it starts.
            **({"HASKAP_OC_INSTALL": json.dumps(self._install[0])} if self._install else {}),
        }
        if hosts:
            # (npm's registry, and the git hosts its packages name, through its way out.)
            way = f"http://127.0.0.1:{ctx.proxy_port}"
            env["HASKAP_OC_INSTALL"] = json.dumps({**self._install[0], "proxy": way})
        # Its configuration folder (which it watches, and where it would also find skills)
        # and the folder of links to the skills offered: read-only to it, so it can change
        # neither during the run.
        # Haskap's in-jail helpers, read-only: its web tools' server is one (web_tool).
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, PLUGIN, PRELOAD.parent, shared, *pack_ro,
                              *(packed.ro if packed is not None else ()),
                              *jail_path.git_folder()),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch,
                              *(kept if own else ())),
                          kept_databases=own_runs.databases(kept[0]) if own else (),
                          sealed=(conf, *((folder,) if folder is not None else ()),
                                  *((ctx.scratch / PACK_HOOKS,)
                                    if (ctx.scratch / PACK_HOOKS).is_dir() else ()),
                                  *(() if windows else (shell.parent,)), *project_ro),
                          # The project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          # npm's registry and its git packages' hosts, on port 443, for
                          # Haskap's install of its plugin packages (network.input_hosts).
                          hosts=hosts, http_hosts=http_hosts,
                          exposed_port=own_runs.WEB_PORT if web else 0, role_models=small,
                          exec_check_marked=any(p.name == "opencode-project-server"
                                                for p in project_ro) or own)

    # Returns: What its environment holds on Windows alone: its provider's address, the values of
    #   Haskap's MCP servers (the header says why), and its own ``program``, what it starts being
    #   given neither those nor its grant by the jail's launcher (harness.platform.windows.windows_private).
    def _windows_env(self, ctx, program: Path) -> dict[str, str]:
        from adapters.gemini_cli_adapter import runner as gemini
        from harness.platform.windows import windows_private

        return {BASE_ENV: _wire(ctx)[1], windows_private.CLIENT_ENV: str(program),
                **gemini.mcp_values(ctx)}

    # Returns: (Haskap's ``doc`` with the project's own configuration added (project_parts,
    #   project_config.opencode_merged: a pack's or Haskap's own of the same name kept), and
    #   Haskap's checked shell its shell, so every command's shell block (!`...`, which OpenCode
    #   runs outside its tool permission flow) is checked first, run confined and without the
    #   grant; the paths to keep read-only (Haskap's checked server and shell, the project's
    #   plugin folders); the variables that have each of its plugins checked as it loads).
    #   Each plugin file or folder of its .opencode/plugin(s) is linked into its configuration
    #   folder ``conf``'s plugins, where OpenCode discovers it (its project's own configuration
    #   being off), loaded in place; a local plugin folder its "plugins" names is named in
    #   Haskap's, before Haskap's own plugin. What is not given is kept for the outcome. Hosted
    #   for an orchestrator, none here: each session's own folder's, as it starts
    #   (adapters/_shared/injail/project_session.py).
    #   ``confined``: Haskap's confined shell, in one of its own runs (own_runs.py), which gives
    #   more of the project's and starts every program of OpenCode's own through Haskap's.
    def _project(self, ctx, doc: dict, conf: Path, confined: Path | None = None
                 ) -> tuple[dict, tuple[Path, ...], dict]:
        from adapters._shared import host_agents
        from adapters._shared.injail import project_config
        from adapters.roo_cli_adapter import runner as roo

        windows = sys.platform == "win32"
        shell = (host_agents.write_checked_powershell if windows else
                 host_agents.write_checked_shell)(ctx.scratch / "opencode-checked-shell")
        if ctx.inputs.get("hosted"):
            doc = project_config.opencode_merged(doc, {}, shell)
            if ctx.inputs.get("project_session"):
                # Each session's own folder's plugins: this folder's plugin/ and plugins/ are
                # links to the folder its process works in (/proc/self/cwd), so each session
                # discovers its own folder's .opencode/plugin(s) as OpenCode discovers a
                # configuration folder's, each checked as it loads (Haskap's preload, which the
                # session-start step gives it); Haskap's own plugin is named by that step, after
                # the folder's plugin folders, so that its hooks run last. (On a machine the
                # links are in a folder bound read-only there, which is not brought back.)
                for name in ("plugin", "plugins"):
                    link = conf / name
                    if link.is_symlink() or link.exists():
                        link.unlink()
                    link.symlink_to(f"/proc/self/cwd/.opencode/{name}")
                doc["plugins"] = [p for p in doc.get("plugins") or [] if p != str(PLUGIN)]
            return doc, (shell.parent,), {}
        folder = ctx.scratch / "opencode-project-server"
        server = host_agents.write_checked_server(folder) if windows else \
            roo.write_checked_server(folder, HERE.parent / "_shared" / "injail")
        own = set((doc.get("mcp") or {}).get("servers") or {})
        parts, said = project_parts(ctx.workspace, server,
                                    _placed("HASKAP_RISK_SOCKET", ctx.risk_socket or ""), own)
        doc = project_config.opencode_merged(doc, parts, shell, str(PLUGIN))
        entries = []
        links, given = conf / "plugins", []
        for p in parts["plugins"]:
            if (links / p["name"]).exists():
                said.append(f"its plugin {p['rel']} (another of its plugins has its name)")
                continue
            links.mkdir(exist_ok=True)
            given += _give_plugin(Path(p["path"]), links / p["name"])
            entries.append({"rel": p["rel"], "path": p["path"]})
        entries += [{"rel": d, "path": d} for d in parts["plugin_dirs"]]
        sealed: tuple[Path, ...] = (shell.parent, *((server.parent,) if parts["servers"]
                                                    or confined is not None else ()))
        env: dict = {}
        programs: dict = {}
        if confined is not None:
            said = own_runs.project_settings(doc, parts["own_runs"], said)
            sealed += tuple(Path(ctx.workspace) / s for s in own_runs.skill_folders(ctx.workspace))
            programs = {"programs": own_runs.programs(confined, server, (
                ctx.install_dir, HERE.parent / "_shared", confined.parent, shell.parent,
                server.parent))}
        if entries or programs:
            sealed += tuple(dict.fromkeys(
                [*(Path(ctx.workspace) / rel for rel in project_config.OPENCODE_CODE
                   if (Path(ctx.workspace) / rel).is_dir()),
                 *(Path(d) for d in parts["plugin_dirs"])]))
            env = {"BUN_INSPECT_PRELOAD": str(PRELOAD), PLUGINS_ENV: json.dumps({
                "entries": entries, "record": str(ctx.scratch / PLUGINS_RECORD),
                "check": str(HERE.parent / "_shared" / "injail" / "code_check.py"),
                **self._windows_spec(), **programs,
                "trusted": [str(ctx.install_dir), str(PLUGIN), str(PRELOAD.parent), *given,
                            str(HERE.parent / "_shared" / "injail")]})}
        if parts.get("packages"):
            # Its plugin packages (npm or git "plugins" entries, which OpenCode installs itself,
            # scripts off): installed by Haskap in its jail before it starts, each into a folder
            # of its own by the pinned npm, scripts off, git over https alone, through its way
            # out; each then named in a configuration of its own before Haskap's own plugin
            # (so Haskap's plugin is named there, after them) and checked as it loads by
            # Haskap's preload, every file again as it loads (its folder is the run's to write).
            from adapters._shared.injail import package_install

            tool = package_install.npm_tool(ctx.scratch / "opencode-npm-tool")
            if tool is None:
                said += [f"its plugin {p['spec']} (Haskap's pinned npm is not on this computer)"
                         for p in parts["packages"]]
            else:
                node, cli = tool
                doc["plugins"] = [p for p in doc.get("plugins") or [] if p != str(PLUGIN)]
                shared = HERE.parent / "_shared" / "injail"
                self._install = ({
                    "kind": "opencode", "node": str(node), "npm": str(cli),
                    "root": str(ctx.scratch / "opencode-packages"),
                    "packages": [p["spec"] for p in parts["packages"]],
                    "entries": parts["packages"], "plugin": str(PLUGIN),
                    "preload": str(PRELOAD), "said": str(ctx.scratch / WITHHELD),
                    "preload_spec": {"record": str(ctx.scratch / PLUGINS_RECORD),
                                     "check": str(shared / "code_check.py"),
                                     **self._windows_spec(), **programs,
                                     "trusted": [str(ctx.install_dir), str(PLUGIN),
                                                 str(PRELOAD.parent), str(shared)]}},
                    tuple(parts["package_hosts"]), tuple(parts.get("package_http_hosts") or ()))
                sealed += (node.parent.parent,)
        (ctx.scratch / WITHHELD).write_text(json.dumps(said) + "\n", encoding="utf-8")
        return doc, sealed, env

    # Returns: What Haskap's preload is told on Windows alone: the Python its check runs on.
    def _windows_spec(self) -> dict[str, str]:
        if sys.platform != "win32":
            return {}
        from harness.subscription import codex_runtime

        return {"python": codex_runtime.system_python()}

    # Returns: completed when it exited 0 with no error event and every output present;
    #   failed otherwise, saying what it reported.
    def interpret(self, ctx, returncode, outputs, problems):
        from adapters._shared import closing

        seen = events(ctx.scratch / EVENTS)
        kept = ""
        if own_runs.applies(ctx):
            terminal = ctx.entry_point.id in (own_runs.TERMINAL, own_runs.WEB)
            try:
                sid = _session(ctx, seen, terminal)
            except ValueError as exc:
                sid, kept = "", f" {exc}: `opencode: --continue` goes on with the session before this run's."
            if sid:
                own_runs.ended(own_sessions.place(ctx), sid)
                kept = f" Its session is kept: an `opencode: --session {sid}` line goes on with it."
            if terminal and returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail=("OpenCode's web page was closed."
                                       if ctx.entry_point.id == own_runs.WEB
                                       else "OpenCode's terminal was closed.") + kept
                                      + withheld_said(ctx.scratch))
        steps = sum(1 for e in seen if e.get("type") == "step_finish")
        errors = [e for e in seen if e.get("type") == "error"]
        said = f" in {steps} model requests" if steps else ""
        if returncode == 0 and not problems and not errors and steps:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"OpenCode finished its task{said}." + kept
                                  + withheld_said(ctx.scratch),
                           said=closing.after(seen, lambda e: e.get("type") == "tool_use", lambda e: (
                               e["part"].get("text") if e.get("type") == "text" and isinstance(e.get("part"), dict) else "")))
        why = ""
        if errors:
            err = errors[-1].get("error")
            why = str(err.get("message") if isinstance(err, dict) else err or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"OpenCode exited with status {returncode}{said}"
                              + (f": {why}" if why else ".") + kept
                              + withheld_said(ctx.scratch))


# Returns: The model an entry's pictures are made with (harness.runtime.images), "" when no
#   connection makes them.
def _image_model() -> str:
    from harness.runtime import images

    return images.HOSTED_MODEL if images.connected_payer() else ""


# Returns: The command of one of its own runs: `opencode run` with the options ``given`` and the
#   session they go on with, on ``text``; or for ``terminal`` its terminal (its smaller one, with
#   --mini); and what runs before it (own_runs.moved).
# Errors: ValueError for a file that is not in the working copy, or no such session.
def _own_argv(ctx, program: str, given, text: str, terminal: bool) -> tuple[list[str], str]:
    sid = own_runs.resumed(own_sessions.place(ctx), given)
    session = [f"--session={sid}"] if sid else []
    moved = own_runs.moved(program, sid, own_runs.place_of(own_runs.data(own_sessions.place(ctx)), sid),
                           ctx.workspace) if sid else ""
    root = Path(ctx.workspace).resolve()
    options = []
    for flag, value in given.options:
        if flag == "--file":
            path = (root / value).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError(f"the task's opencode: line names {value!r}, which is not in the "
                                 "project")
            value = str(path)
        if flag not in ("--mini", own_runs.SMALL):
            options += [flag if value is None else f"{flag}={value}"]
    if terminal:
        mini = ["mini"] if given.value("--mini") is not None else []
        asked = [f"--prompt={text.strip()}"] if text.strip() else []
        return [program, *mini, "--standalone", *session, *options, *asked], moved
    title = [] if sid or given.value("--title") else [f"--title={_title(text)}"]
    return [program, "run", "--standalone", "--format=json", *title, *session, *options, "--",
            text], moved


# Returns: A session's title: the task's first line (OpenCode would ask the model for one).
def _title(text: str) -> str:
    line = next((x.strip() for x in text.splitlines() if x.strip()), "")
    return line[:77] + "..." if len(line) > 80 else line or TITLE


# Returns: The session this run left: the one its events ``seen`` name, or for its terminal the
#   one changed last since the run started; "" for none.
# Errors: ValueError when its sessions cannot be read.
def _session(ctx, seen: list[dict], terminal: bool) -> str:
    if not terminal:
        return next((str(e["sessionID"]) for e in seen if e.get("sessionID")), "")
    try:
        since = (ctx.scratch / WITHHELD).stat().st_mtime
    except OSError:
        return ""
    return own_runs.newest_session(own_runs.data(own_sessions.place(ctx)), since)


# Gives OpenCode the project's plugin ``path`` (a file or a folder) as ``link`` in its
#   configuration folder, loaded in place: a symbolic link; on Windows (which asks for an
#   administrator for one) a junction to a folder, and for a file one that imports it.
# Returns: The file of Haskap's own it wrote for that, if any.
def _give_plugin(path: Path, link: Path) -> list[str]:
    if sys.platform != "win32":
        link.symlink_to(path)
    elif path.is_dir():
        import _winapi

        _winapi.CreateJunction(str(path.resolve()), str(link))
    else:
        link.write_text(f"export {{ default }} from {json.dumps(path.resolve().as_uri())}\n",
                        encoding="utf-8")
        return [str(link)]
    return []


# Writes project notes from Haskap's memory (the "notes" input, harness.entries.step) as an
#   AGENTS.md in a notes folder of its scratch, which its configuration names in its documented
#   "instructions" setting (packages/core/src/config/plugin/instruction.ts: an explicit request,
#   read even with discovery off), never the working copy's AGENTS.md; ``more`` after them.
# Returns: The file written, or None for a run given neither.
def write_notes(ctx, more: str = "") -> Path | None:
    given = ctx.inputs.get("notes")
    told = [*([Path(given).read_text(encoding="utf-8")] if given is not None else []),
            *([more] if more else [])]
    if not told:
        return None
    path = ctx.scratch / NOTES / "AGENTS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n\n".join(told), encoding="utf-8")
    return path


# Returns: The JSON events of a `run --format json` record, in order ([] when unreadable).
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
