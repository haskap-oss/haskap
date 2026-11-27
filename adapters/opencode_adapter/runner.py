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
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import model_env, skills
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


# Returns: The token limits Haskap's catalogue records for ``ctx.model`` on its route
#   ({"context", "output"}), or {} when it records none.
def _limits(ctx) -> dict:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, bare)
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
            "settings": {"baseURL": base, "apiKey": "{env:" + GRANT_ENV + "}"},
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


# Returns: Whether a hosted OpenCode's sessions are given their own folders' plugins (its
#   configuration folder linking the folder each works in, /proc/self/cwd): on this computer;
#   not on a machine, where what the run brings back may hold no link to an absolute path.
def sessions_plugins(ctx) -> bool:
    return getattr(ctx, "compute", "local") == "local"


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
#   commands ("<plugin>:<command>", their body the template, ${CLAUDE_PLUGIN_ROOT} filled in
#   as Claude Code fills it); {} for any other run.
def plugin_parts(ctx) -> dict:
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if getattr(ctx, "pack", "") else None
    plugins = packs.role_sets(pack) if pack is not None else ()
    agents, commands = {}, {}
    for p in plugins:
        for f in sorted(p.agents.glob("*.md")) if p.agents is not None else ():
            fm = packs.frontmatter(f)
            if not fm.get("name") or not fm.get("description"):
                continue
            agents[f"{p.name}/{fm['name']}"] = {
                "description": str(fm["description"]), "mode": "subagent",
                "system": packs.body(f),
                **_narrowed(fm.get("tools"), fm.get("disallowedTools"))}
        for f in sorted(p.commands.glob("*.md")) if p.commands is not None else ():
            fm = packs.frontmatter(f)
            commands[f"{p.name}:{f.stem}"] = {
                "template": packs.body(f).replace("${CLAUDE_PLUGIN_ROOT}", str(p.root)),
                **({"description": str(fm["description"])} if fm.get("description") else {})}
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
    servers = {
        # (It starts a local server with its own environment over these: the grant's
        # variable emptied, so no server holds the grant token.)
        **{name: {"type": "local", "command": [s["command"], *s["args"]],
                  "environment": {**dict(s["env"]), GRANT_ENV: ""}, "codemode": False}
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


# Its earlier name, kept for the tests that call it so.
_web = _mcp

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
        if task is None:
            raise ValueError("OpenCode needs a task")
        home, conf = ctx.scratch / "home", ctx.scratch / "opencode-config"
        from adapters._shared import host_agents

        shell = host_agents.write_confined_shell(ctx.scratch / "confined-shell")
        for d in (home, conf):
            d.mkdir(parents=True, exist_ok=True)
        folder, pack_ro = None, ()
        if ctx.skills:
            folder = ctx.scratch / SKILLS
            pack_ro = skills.link(ctx.skills, folder)
        notes = write_notes(ctx)
        doc = config(ctx, folder, notes)
        self._install = None
        doc, project_ro, project_env = self._project(ctx, doc, conf)
        (conf / "opencode.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        inner = [str(program), "run", "--standalone", "--format", "json", "--title", TITLE,
                 Path(task).read_text(encoding="utf-8")]
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        hosts: tuple[str, ...] = ()
        if self._install is not None:
            # The project's plugin packages installed first (Haskap's install, in this jail,
            # through its way out), then given: injail/package_install.py.
            install, hosts = self._install
            helper = HERE.parent / "_shared" / "injail" / "package_install.py"
            argv[2] = (f"given=$(/usr/bin/python3 -I {helper} \"$HASKAP_OC_INSTALL\" "
                       "--opencode-sh) || exit 65; eval \"$given\"; unset HASKAP_OC_INSTALL; "
                       + argv[2])
        xdg = ctx.scratch / "xdg"
        env = {
            **QUIET,
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "SHELL": "/bin/bash",
            # Its bundled ripgrep first: its search tools find it there and download none.
            "PATH": f"{program.parent}:/usr/bin:/bin",
            "OPENCODE_CONFIG_DIR": str(conf),
            "XDG_CONFIG_HOME": str(xdg / "config"), "XDG_DATA_HOME": str(xdg / "data"),
            "XDG_CACHE_HOME": str(xdg / "cache"), "XDG_STATE_HOME": str(xdg / "state"),
            "HASKAP_STREAM": str(ctx.scratch / EVENTS),
            # The grant token, named only in its configuration's {env:...} (never a key), and
            # kept out of every shell it starts by Haskap's plugin (HASKAP_CLIENT_ONLY).
            GRANT_ENV: ctx.proxy_token,
            "HASKAP_CLIENT_ONLY": GRANT_ENV,
            # The shell Haskap's plugin starts every command in: Haskap's confined shell
            # (host_agents.confined_shell_text), in a folder sealed read-only.
            "HASKAP_CONFINED_SHELL": str(shell),
            # The pack's MCP tools that run code, each checked by Haskap's plugin first.
            **({"HASKAP_CODE_TOOLS": json.dumps(code_tools(ctx))} if code_tools(ctx) else {}),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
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
        shared = HERE.parent / "_shared" / "injail"
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, PLUGIN, PRELOAD.parent, shared, *pack_ro),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          sealed=(conf, *((folder,) if folder is not None else ()),
                                  shell.parent, *project_ro),
                          # The project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          # npm's registry and its git packages' hosts, on port 443, for
                          # Haskap's install of its plugin packages (network.input_hosts).
                          hosts=hosts,
                          exec_check_marked=any(p.name == "opencode-project-server"
                                                for p in project_ro))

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
    def _project(self, ctx, doc: dict, conf: Path) -> tuple[dict, tuple[Path, ...], dict]:
        from adapters._shared import host_agents
        from adapters._shared.injail import project_config
        from adapters.roo_cli_adapter import runner as roo

        shell = host_agents.write_checked_shell(ctx.scratch / "opencode-checked-shell")
        if ctx.inputs.get("hosted"):
            doc = project_config.opencode_merged(doc, {}, shell)
            if ctx.inputs.get("project_session") and sessions_plugins(ctx):
                # Each session's own folder's plugins: this folder's plugin/ and plugins/ are
                # links to the folder its process works in (/proc/self/cwd), so each session
                # discovers its own folder's .opencode/plugin(s) as OpenCode discovers a
                # configuration folder's, each checked as it loads (Haskap's preload, which the
                # session-start step gives it); Haskap's own plugin is named by that step, after
                # the folder's plugin folders, so that its hooks run last.
                for name in ("plugin", "plugins"):
                    link = conf / name
                    if link.is_symlink() or link.exists():
                        link.unlink()
                    link.symlink_to(f"/proc/self/cwd/.opencode/{name}")
                doc["plugins"] = [p for p in doc.get("plugins") or [] if p != str(PLUGIN)]
            return doc, (shell.parent,), {}
        server = roo.write_checked_server(ctx.scratch / "opencode-project-server",
                                          HERE.parent / "_shared" / "injail")
        own = set((doc.get("mcp") or {}).get("servers") or {})
        parts, said = project_parts(ctx.workspace, server, ctx.risk_socket or "", own)
        doc = project_config.opencode_merged(doc, parts, shell, str(PLUGIN))
        entries = []
        links = conf / "plugins"
        for p in parts["plugins"]:
            if (links / p["name"]).exists():
                said.append(f"its plugin {p['rel']} (another of its plugins has its name)")
                continue
            links.mkdir(exist_ok=True)
            (links / p["name"]).symlink_to(p["path"])
            entries.append({"rel": p["rel"], "path": p["path"]})
        entries += [{"rel": d, "path": d} for d in parts["plugin_dirs"]]
        sealed: tuple[Path, ...] = (shell.parent, *((server.parent,) if parts["servers"] else ()))
        env: dict = {}
        if entries:
            sealed += tuple(dict.fromkeys(
                [*(Path(ctx.workspace) / rel for rel in project_config.OPENCODE_CODE
                   if (Path(ctx.workspace) / rel).is_dir()),
                 *(Path(d) for d in parts["plugin_dirs"])]))
            env = {"BUN_INSPECT_PRELOAD": str(PRELOAD), PLUGINS_ENV: json.dumps({
                "entries": entries, "record": str(ctx.scratch / PLUGINS_RECORD),
                "check": str(HERE.parent / "_shared" / "injail" / "code_check.py"),
                "trusted": [str(ctx.install_dir), str(PLUGIN), str(PRELOAD.parent),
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
                                     "trusted": [str(ctx.install_dir), str(PLUGIN),
                                                 str(PRELOAD.parent), str(shared)]}},
                    tuple(parts["package_hosts"]))
                sealed += (node.parent.parent,)
        (ctx.scratch / WITHHELD).write_text(json.dumps(said) + "\n", encoding="utf-8")
        return doc, sealed, env

    # Returns: completed when it exited 0 with no error event and every output present;
    #   failed otherwise, saying what it reported.
    def interpret(self, ctx, returncode, outputs, problems):
        seen = events(ctx.scratch / EVENTS)
        steps = sum(1 for e in seen if e.get("type") == "step_finish")
        errors = [e for e in seen if e.get("type") == "error"]
        said = f" in {steps} model requests" if steps else ""
        if returncode == 0 and not problems and not errors and steps:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"OpenCode finished its task{said}."
                                  + withheld_said(ctx.scratch))
        why = ""
        if errors:
            err = errors[-1].get("error")
            why = str(err.get("message") if isinstance(err, dict) else err or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"OpenCode exited with status {returncode}{said}"
                              + (f": {why}" if why else ".") + withheld_said(ctx.scratch))


# Writes project notes from Haskap's memory (the "notes" input, harness.entries.step) as an
#   AGENTS.md in a notes folder of its scratch, which its configuration names in its documented
#   "instructions" setting (packages/core/src/config/plugin/instruction.ts: an explicit request,
#   read even with discovery off), never the working copy's AGENTS.md.
# Returns: The file written, or None for a run given no notes.
def write_notes(ctx) -> Path | None:
    if ctx.inputs.get("notes") is None:
        return None
    path = ctx.scratch / NOTES / "AGENTS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(Path(ctx.inputs["notes"]).read_text(encoding="utf-8"), encoding="utf-8")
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
