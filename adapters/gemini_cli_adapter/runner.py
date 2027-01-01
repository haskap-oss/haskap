# adapters/gemini_cli_adapter/runner.py
# Purpose: How Haskap starts Gemini CLI (google-gemini/gemini-cli at its pinned npm release,
#   @google/gemini-cli's bundle, unmodified, installed by npm ci from the adapter's lockfile) as
#   a catalog entry, and reads how it ended. Everything is set through its documented flags,
#   settings and variables (docs/ in catalog_upstream/gemini-cli):
#   * `gemini -p <task> --output-format stream-json --approval-mode yolo`, headless, its JSON
#     events kept in its scratch; every tool approved by it, every shell command checked by
#     Haskap first (below);
#   * its model at Haskap's proxy (GOOGLE_GEMINI_BASE_URL), the run's grant token as its Gemini
#     API key (GEMINI_API_KEY, "gemini-api-key" its only sign-in): on a Gemini API key it is
#     Gemini's own API (harness.runtime.gemini); on every other connection its requests are
#     translated by the proxy into the provider's protocol and back (harness.entries.rehost's
#     Gemini reader and writer, harness.providers.translation), the run's model named to it
#     by a name its paths take (MODEL_ALIAS) where the model's own has a "/", and any other
#     model it asks for (its own utility calls) being the run's;
#   * Haskap's settings as its user settings (its own user folder's .gemini/settings.json,
#     read-only to it; Gemini CLI takes a system settings file only when root owns it and every
#     folder above it, which a jail of this user's cannot give): its usage statistics, telemetry
#     and update checks off; its sign-in the API key; Haskap's check before every
#     run_shell_command (a BeforeTool hook: adapters/_shared/injail/pretooluse_hook.py, exit 2
#     refuses); its secrets list naming the grant; its context compression at half of the run's
#     model's own context. What a project's settings could change of these is held by what
#     outranks every settings file: its flags (--approval-mode, -m, --allowed-mcp-server-names
#     naming Haskap's servers and the project's as Haskap gives them, below, so none starts
#     outside Haskap's check) and variables (GEMINI_TELEMETRY_ENABLED, the API key);
#   * its web search and page reading are Haskap's (adapters/_shared/web_tool.py), as for every
#     other host agent: Haskap's web server and Haskap's ask tool (ask_tool) as its MCP
#     servers, when the run holds a grant for them; its own google_web_search and web_fetch
#     (Gemini's own search grounding and URL context, which only a Gemini API key serves) off;
#     a project whose own settings turn its hooks off (hooksConfig.enabled false) has none of its
#     own run, and Haskap's check runs all the same (injail/project_config.gemini_settings);
#   * its own user folder (GEMINI_CLI_HOME) in the run's scratch: nothing of the person's;
#   * every command it runs, and every hook, through `bash` on its PATH: Haskap's confined shell
#     (adapters/_shared/host_agents.write_confined_shell), in a Landlock domain of its own and
#     without the grant (HASKAP_CLIENT_ONLY names GEMINI_API_KEY);
#   * its workspace trusted for the run (GEMINI_CLI_TRUST_WORKSPACE: its headless mode refuses an
#     untrusted one), so a project's own settings, context files, skills and commands load, as
#     they would in CI. Its project settings file (.gemini/settings.json) is read by Gemini CLI
#     as Haskap's copy of it (adapters/_shared/agent_project.py swap_option: Haskap's code in
#     its process, by --import), the same settings with (``project_settings``): each of its
#     MCP servers under its own name, one it starts (a command line, and mcp.serverCommand)
#     started through Haskap's checked server (checked first, run confined and without the
#     grant, every program it starts checked at exec: LaunchPlan.exec_check_marked), one it
#     reaches by URL as given, on the jail's network; those its own mcp.allowed and
#     mcp.excluded admit named to --allowed-mcp-server-names beside Haskap's (upstream's
#     headless run in a trusted folder starts them all); each of its command hooks run by
#     Haskap's hook runner (injail/project_hook.py, its line run by Haskap's checked shell, a
#     BeforeTool hook's changed run_shell_command checked again, refused when Haskap's check
#     refuses it), as Gemini CLI runs a trusted folder's hooks headless (it warns, and runs
#     them); its tools.discoveryCommand run by Haskap's checked shell, and each call of a tool
#     it declares by Haskap's tool caller (injail/project_tool_call.py: the project's
#     tools.callCommand with the tool's name, by the checked shell). What is not given is named in the outcome. Hosted for an orchestrator, each
#     session is given its own folder's settings the same way as it starts
#     (adapters/_shared/injail/project_session.py: the copy written into its Node option
#     itself, each hook's entry into its command).
#   Its own runs on Linux keep its sessions and memory, take its own options from the task's
#   "gemini:" lines, and open its own terminal (own_runs.py); every line they start goes through a
#   `bash` that checks it.
#   For a skill pack the pack's skills are given in its user skills folder, read-only. Project
#   notes from Haskap's memory (the "notes" input) are its user GEMINI.md, its global context.
#   On Windows (sys.platform == "win32") it runs on the pinned Node's win32-x64 build, in
#   Windows' sandbox, as Gemini CLI runs there: every command and hook in Windows PowerShell
#   (its getShellConfiguration's choice on Windows; Haskap's check the line PowerShell runs,
#   search_gate_check.hook_command), the grant kept out of each by its own environment
#   redaction (above), not by the confined shell, which is a Linux one; its events kept by the
#   system Python (claude_code_adapter.runner.streamed); Haskap's MCP servers started by
#   Haskap's own interpreter, their values by variables of their own ("${VAR}" in its settings,
#   which it expands; the jail rewrites them in its environment, as in no file); a pack's skills
#   given as junctions to their read-only folders (a link needs a privilege there); a project's
#   own servers by Haskap's checked server (host_agents.write_checked_server's Windows program),
#   its hooks and tool commands by Haskap's checked PowerShell (write_checked_powershell), its
#   hook runner started as Haskap's own hook is (claude_code_adapter.runner.hook_line) and its
#   tool caller a program of its own (host_agents.write_tool_call).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from adapters._shared import gemini_family as family
from adapters._shared import grant_env, model_env, own_sessions, passed_on
from adapters._shared import terminal as terminal_mod
from adapters.gemini_cli_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
CLI = Path("node_modules") / "@google" / "gemini-cli" / "bundle" / "gemini.js"
# (The win32-x64 zip's node.exe at the top of its folder: manifest install.extra windows-x64.)
NODE = Path("node") / "node.exe" if sys.platform == "win32" else Path("node") / "bin" / "node"
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "gemini-events.jsonl"
HOME_DIR = "gemini-home"
# The name of Haskap's check among its hooks.
HOOK_NAME = "haskap-check"
# An MCP server name no server has: its allow-list then admits none.
NO_MCP = "haskap-none"
# The name the run's model is given when its own has a character Gemini's paths do not take
# (an OpenRouter model's "vendor/model").
MODEL_ALIAS = "haskap-model"
# Haskap's check before a shell command: how long it may take (milliseconds).
HOOK_TIMEOUT_MS = 600_000
# The variable that holds the grant token, read by it alone.
GRANT_ENV = "GEMINI_API_KEY"
_PATH_MODEL = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
# The project's own settings file, and where Haskap keeps its copy of it, its hooks' list and
# what was not given (in the run's scratch, read-only to it).
PROJECT_SETTINGS = Path(".gemini") / "settings.json"
PROJECT_DIR = "gemini-project"
# The folder of the programs an own run finds first (family.write_programs).
PROGRAMS = "gemini-programs"
# Its extension's manifest.
EXTENSION = "gemini-extension.json"
# The hook events whose hooks may decide a tool call: their answers filtered.
DECIDING = ("BeforeTool",)
# On Windows: each of Haskap's MCP servers' values by a variable of its own (mcp_servers).
MCP_VALUE = "HASKAP_MCP_{}_{}"


# Returns: (the model name it is given, {that name: the run's bare model} when it is an alias).
def model_name(ctx) -> tuple[str, dict[str, str]]:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    if _PATH_MODEL.match(bare):
        return bare, {}
    return MODEL_ALIAS, {MODEL_ALIAS: bare}


# Returns: The run's model's context, in tokens, from Haskap's catalogue, or 0.
def _context(ctx) -> int:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, bare)
    except Exception:  # noqa: BLE001 - an unreadable catalogue: no context known
        return 0
    return int(getattr(c, "context", 0) or 0) if c is not None else 0


# Returns: (Haskap's copy of the project's own .gemini/settings.json in ``workspace`` (None when
#   it has none; {} for one Haskap cannot read, said), the project's MCP servers given (their
#   names, for --allowed-mcp-server-names), its hooks' list for Haskap's hook runner
#   (injail/project_hook.py), what is not given, each said), as injail/project_config.
#   gemini_settings reads it (``server`` Haskap's checked server, ``shell`` its checked shell,
#   ``spec`` the hooks' list's path, ``own`` Haskap's servers' names).
def project_settings(workspace: Path, server: Path, shell: Path, spec: Path, risk_socket: str,
                     own=(), tool_call=None) -> tuple[dict | None, list[str], dict, list[str]]:
    from adapters._shared.injail import project_config

    # (On Windows its hooks run in PowerShell, Haskap's hook runner started as Haskap's own
    # hooks are there: claude_code_adapter.runner.hook_line.)
    line = None
    if sys.platform == "win32":
        from adapters.claude_code_adapter import runner as claude

        def line(hook, target, hook_id):
            return claude.hook_line(Path(hook), target, hook_id)
    return project_config.gemini_settings(
        workspace, server, shell, spec, risk_socket, own, GRANT_ENV,
        tool_call=tool_call or project_config.TOOL_CALL, hook_line=line)


# Returns: The names Gemini CLI gives the hooks of the project's own .gemini/settings.json
#   (each hook's name, else its command), so they can be turned off: for Gemini CLI hosted for
#   an orchestrator, whose agent may work in folders other than the run's working copy, where
#   Haskap's copy of the settings is not what it reads.
def project_hooks(workspace: Path) -> list[str]:
    from adapters._shared import agent_project

    doc, _why = agent_project.read_json(Path(workspace) / PROJECT_SETTINGS, workspace)
    names: list[str] = []
    for groups in ((doc.get("hooks") or {}) if isinstance(doc, dict) else {}).values():
        for g in groups if isinstance(groups, list) else []:
            for h in (g.get("hooks") or []) if isinstance(g, dict) else []:
                if isinstance(h, dict) and (h.get("name") or h.get("command")):
                    name = str(h.get("name") or h.get("command"))
                    if name not in names:
                        names.append(name)
    return names


# Returns: What is not given of the project's own settings (the list ``prepare`` wrote in the
#   run's scratch), as a sentence for the outcome; "" for nothing.
def withheld_said(scratch: Path) -> str:
    try:
        said = json.loads((Path(scratch) / PROJECT_DIR / "withheld.json").read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    return (" Of the project's own settings, not given: " + "; ".join(said) + ".") \
        if said else ""


# Returns: Haskap's MCP servers for the run ({name: its settings entry}): its web tools and its
#   ask tool, when the run holds a grant for them; {} otherwise.
def mcp_servers(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if sys.platform == "win32":
        own = windows_servers(own)
    else:
        # (Named, not written into its settings, which a command could read.)
        own, _held = grant_env.web_servers(ctx, own, "${%s}")
    return {name: {"command": s["command"], "args": list(s["args"]),
                   # (It starts a server with its environment redacted, over these: the grant's
                   # variable emptied too, so no server holds the grant token.)
                   "env": {**dict(s["env"]), GRANT_ENV: ""},
                   "includeTools": list(s["tools"]), "trust": True}
            for name, s in own.items()}


# Returns: Haskap's MCP servers ``own`` ({name: web_tool.servers' form}) as given on Windows:
#   started by Haskap's own interpreter ("/usr/bin/python3" is aliased on a command line, never
#   in a file), their values by variables (mcp_values), which the agent expands in its settings.
#   Used by qwen_code_adapter.runner too.
def windows_servers(own: dict) -> dict:
    from harness.subscription import codex_runtime

    return {name: {**s, "command": codex_runtime.system_python()
                   if s["command"] == "/usr/bin/python3" else s["command"],
                   "env": {k: "${" + MCP_VALUE.format(n, i) + "}"
                           for i, k in enumerate(s["env"])}}
            for n, (name, s) in enumerate(own.items())}


# Returns: On Windows, {variable: value} of Haskap's MCP servers' values, as mcp_servers names
#   them: given in its environment, where the jail rewrites what names a place in it (its
#   sockets, the way out's port); {} elsewhere.
def mcp_values(ctx) -> dict:
    if sys.platform != "win32":
        return {}
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    return {MCP_VALUE.format(n, i): v for n, s in enumerate(own.values())
            for i, v in enumerate(s["env"].values())}


# Returns: Its settings for the run (its user settings); ``disabled`` the hooks turned off by
#   name (a hosted one's project hooks: project_hooks); ``worktrees`` whether it may make git
#   worktrees (its --worktree, which its settings must turn on).
def settings(ctx, hook: str, disabled: list[str] | tuple[str, ...] = (),
             worktrees: bool = False) -> dict:
    context = _context(ctx)
    servers = mcp_servers(ctx)
    return {
        # Its own web tools off: Haskap's are its web search and page reading.
        "tools": {"exclude": ["google_web_search", "web_fetch"]},
        **({"mcpServers": servers} if servers else {}),
        "general": {"enableAutoUpdate": False, "enableAutoUpdateNotification": False},
        "privacy": {"usageStatisticsEnabled": False},
        "telemetry": {"enabled": False, "logPrompts": False},
        "ide": {"enabled": False},
        "security": {
            "auth": {"selectedType": "gemini-api-key", "enforcedType": "gemini-api-key"},
            "folderTrust": {"enabled": False},
            "environmentVariableRedaction": {"enabled": True, "blocked": [
                GRANT_ENV, grant_env.OWN_SEARCH]},
        },
        "hooksConfig": {"enabled": True, **({"disabled": list(disabled)} if disabled else {})},
        "hooks": {"BeforeTool": [{"matcher": "run_shell_command", "hooks": [
            {"type": "command", "name": HOOK_NAME, "command": hook,
             "timeout": HOOK_TIMEOUT_MS}]}]},
        **({"experimental": {"worktrees": True}} if worktrees else {}),
        # Its context compressed at half of the run's model's own context (its own default
        # fraction, of the limit it assumes for a model it does not know).
        **({"model": {"compressionThreshold": round(min(0.5, 0.5 * context / 1_048_576), 4)}}
           if context else {}),
    }


# Returns: The command lines of the hooks in ``copy``, Haskap's copy of the project's settings (each
#   Haskap's hook runner's: project_config.hook_command); [] for a project with none.
def _hook_lines(copy: Path) -> list[str]:
    try:
        hooks = json.loads(copy.read_text(encoding="utf-8")).get("hooks")
    except (OSError, ValueError, AttributeError):
        return []
    return [h["command"] for groups in (hooks.values() if isinstance(hooks, dict) else ())
            if isinstance(groups, list) for g in groups if isinstance(g, dict)
            for h in g.get("hooks") or [] if isinstance(h, dict)
            and h.get("type", "command") == "command" and isinstance(h.get("command"), str)]


class _Runner:

    # Returns: The LaunchPlan: its program in its own user folder, its JSON events written to its
    #   scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        node, cli = ctx.install_dir / NODE, ctx.install_dir / CLI
        if not node.is_file() or not cli.is_file():
            raise ValueError("the pinned Gemini CLI is not installed")
        task = ctx.inputs.get("task")
        terminal = ctx.entry_point.id == own_runs.TERMINAL
        mine = own_runs.applies(ctx)
        if terminal and not mine:
            raise ValueError("Gemini CLI's terminal opens on Linux only, and not for a skill pack")
        if task is None and not terminal:
            raise ValueError("Gemini CLI needs a task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        given = None
        if mine:
            given, text = own_runs.read(text, terminal)
            if not text.strip() and not terminal:
                raise ValueError("Gemini CLI needs a task")
        from adapters._shared import host_agents

        home = ctx.scratch / HOME_DIR
        gemini_dir = home / ".gemini"
        for d in (home, gemini_dir):
            d.mkdir(parents=True, exist_ok=True)
        windows = sys.platform == "win32"
        # (On Windows its commands and hooks run in PowerShell: no confined shell.)
        shell = None if windows else \
            host_agents.write_confined_shell(ctx.scratch / "confined-shell")
        shared = HERE.parent / "_shared" / "injail"
        from adapters.claude_code_adapter import runner as claude

        hook = claude.hook_line(shared / "pretooluse_hook.py", shared)
        settings_file = gemini_dir / "settings.json"
        # Hosted for an orchestrator, its agent may work in other folders than the run's working
        # copy: each session is given its own folder's settings by Haskap's session-start step
        # (adapters/_shared/injail/project_session.py, "project_session"); without that step
        # the working copy's hooks stay off by name and no project server is started.
        hosted = bool(ctx.inputs.get("hosted"))
        off = project_hooks(ctx.workspace) if hosted and not ctx.inputs.get("project_session") \
            else ()
        settings_file.write_text(json.dumps(settings(
            ctx, hook, off, mine and given.value("--worktree") is not None), indent=2) + "\n",
            encoding="utf-8")
        own = mcp_servers(ctx)
        names: list[str] = []
        node_options: list[str] = []
        project_ro: tuple[Path, ...] = ()
        project_env: dict = {}
        if not hosted:
            names, node_options, project_ro, project_env = self._project(ctx, sorted(own))
        options: list[str] = []
        rw: tuple[Path, ...] = ()
        mode = "yolo"
        if mine:
            mode = given.value("--approval-mode") or ("default" if terminal else "yolo")
            rw = own_runs.linked(own_sessions.place(ctx), gemini_dir)
            options, sid = own_runs.resumed(own_sessions.place(ctx), given)
            more, files = own_runs.arguments(given, ctx.workspace)
            options += more
            own_runs.started(ctx.scratch / own_runs.RECORD, sid)
            own_sessions.going(own_sessions.place(ctx), sid)
            more, extensions = self._extensions(ctx, given, sorted(own), gemini_dir)
            names += more
            project_ro = (*project_ro, *files, *extensions)
            # (Haskap's hook and its runner of the project's, which checks each one's line, are
            # let by.)
            shell = family.write_programs(ctx.scratch / PROGRAMS, shared, [
                hook, *_hook_lines(ctx.scratch / PROJECT_DIR / "settings.json")])
        # A pack's skills, its only user skills (each a link to its read-only folder).
        skills_dir = gemini_dir / "skills"
        if ctx.skills:
            skills_dir.mkdir(exist_ok=True)
            for name, path in ctx.skills:
                link = skills_dir / name
                if link.exists():
                    continue
                if windows:
                    import _winapi

                    _winapi.CreateJunction(str(Path(path).resolve()), str(link))
                else:
                    link.symlink_to(Path(path))
        notes = ctx.inputs.get("notes")
        if mine:
            own_runs.remembered(own_sessions.place(ctx), gemini_dir, Path(notes).read_text(encoding="utf-8")
                                if notes is not None else "")
        elif notes is not None:
            (gemini_dir / "GEMINI.md").write_text(Path(notes).read_text(encoding="utf-8"),
                                                  encoding="utf-8")
        name, aliases = model_name(ctx)
        ask = [*(["-i", text.strip()] if text.strip() else [])] if terminal else \
            ["-p", text, "--output-format", "stream-json"]
        library = ctx.inputs.get("library")
        inner = [str(node), *node_options, str(cli), *ask, *options,
                 *(["--include-directories", str(library)] if mine and library is not None else []),
                 "--approval-mode", mode, "-m", name,
                 # One value, its names comma-separated (a second would be read as a prompt).
                 "--allowed-mcp-server-names",
                 ",".join([*sorted(own), *names] or [NO_MCP])]
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = claude.streamed(inner)
        env = {
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "CI": "1",
            # Its `bash` is Haskap's confined shell: every command and hook it runs. (On Windows
            # its Node and Windows PowerShell, which it runs them in.)
            "PATH": _windows_path(node) if windows
            else f"{shell.parent}:{node.parent}:/usr/bin:/bin",
            "GEMINI_CLI_HOME": str(home),
            "GEMINI_CLI_TRUST_WORKSPACE": "true",
            # On Windows not started again as a child of its own (its relaunch, for a larger
            # heap): Node's channel to that child (stdio "ipc") is a named pipe a program in
            # Windows' sandbox may not make, and Node then tries other names without end.
            **({"GEMINI_CLI_NO_RELAUNCH": "true"} if windows else {}),
            "GEMINI_TELEMETRY_ENABLED": "false",
            "GOOGLE_GEMINI_BASE_URL": model_env.base_url(ctx),
            "HASKAP_STREAM": str(ctx.scratch / EVENTS),
            # The grant token as its Gemini API key, read by it alone and kept out of every
            # command and hook it runs (HASKAP_CLIENT_ONLY), never written into a file.
            GRANT_ENV: ctx.proxy_token,
            "HASKAP_CLIENT_ONLY": GRANT_ENV,
            "HASKAP_SHELL_TOOLS": json.dumps(["run_shell_command"]),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            # What Haskap's tool caller runs a project's tools.callCommand by.
            **project_env,
            **mcp_values(ctx),
        }
        if sys.platform != "win32" and ctx.search_token:
            # (Its web tools' search grant, kept from its commands as its model's is.)
            env[grant_env.OWN_SEARCH] = ctx.search_token
            env["HASKAP_CLIENT_ONLY"] += "," + grant_env.OWN_SEARCH
        if terminal:
            env = {**{k: v for k, v in env.items() if k not in ("NO_COLOR", "CI")},
                   "TERM": "xterm-256color", "COLORTERM": "truecolor",
                   **terminal_mod.editor(shell.parent, shell)}
            argv = terminal_mod.command(ctx, inner, "Gemini CLI")
        pack_ro = tuple(Path(p) for _n, p in ctx.skills)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro,
                              *((Path(library),) if mine and library is not None else ()),
                              *((Path(notes),) if notes is not None else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, *rw),
                          # Its settings and its confined shell are read-only to it, as are
                          # Haskap's copy of the project's settings and what it starts them by.
                          sealed=(settings_file, *((shell.parent,) if shell else ()),
                                  *project_ro),
                          model_names=aliases,
                          # The project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          exec_check_marked=bool(project_ro))

    # Returns: (the project's MCP server names given, the Node options that have Gemini CLI read
    #   Haskap's copy of its .gemini/settings.json, the paths to keep read-only, the variables
    #   Haskap's tool caller is told the project's tools.callCommand by) for ``ctx``'s
    #   working copy (project_settings), ``own`` Haskap's servers' names; nothing for a project
    #   with no settings file of its own. What is not given is kept for the outcome.
    def _project(self, ctx, own: list[str]
                 ) -> tuple[list[str], list[str], tuple[Path, ...], dict]:
        from adapters._shared import agent_project, host_agents
        from adapters._shared.injail import project_config
        from adapters.roo_cli_adapter import runner as roo

        folder = ctx.scratch / PROJECT_DIR
        folder.mkdir(parents=True, exist_ok=True)
        shared = HERE.parent / "_shared" / "injail"
        if sys.platform == "win32":
            # Windows: its servers by Haskap's checked server as a program of its own, and its
            # hooks and tool commands by Haskap's checked PowerShell, the shell Gemini CLI runs
            # them in there.
            server = host_agents.write_checked_server(folder / "server")
            shell = host_agents.write_checked_powershell(folder / "shell")
        else:
            server = roo.write_checked_server(folder / "server", shared)
            shell = host_agents.write_checked_shell(folder / "shell")
        spec = folder / "hooks.json"
        copy, names, hooks, said = project_settings(
            ctx.workspace, server, shell, spec,
            project_config.risk_value(ctx.risk_socket or ""), own,
            host_agents.write_tool_call(folder / "tool-call"))
        (folder / "withheld.json").write_text(json.dumps(said) + "\n", encoding="utf-8")
        if copy is None:
            return [], [], (), {}
        spec.write_text(json.dumps(hooks, indent=2) + "\n", encoding="utf-8")
        served = folder / "settings.json"
        served.write_text(json.dumps(copy, indent=2) + "\n", encoding="utf-8")
        option = agent_project.swap_option(
            {Path(ctx.workspace) / PROJECT_SETTINGS: served}, folder / "swap.json")
        from adapters._shared.injail import project_config

        return names, [option], (folder,), project_config.tool_call_env(hooks)

    # Gives an own run the project's extensions its lines (``given``) name, each server of theirs
    #   through Haskap's checked one (``own``: Haskap's servers' names), in ``gemini_dir``, its user
    #   folder.
    # Returns: (their servers' names, the paths to keep read-only).
    def _extensions(self, ctx, given, own: list[str], gemini_dir: Path
                    ) -> tuple[list[str], tuple[Path, ...]]:
        from adapters.roo_cli_adapter import runner as roo

        named = given.values("--extensions")
        if not named:
            return [], ()
        folder = ctx.scratch / PROJECT_DIR
        server = roo.write_checked_server(folder / "server", HERE.parent / "_shared" / "injail")
        withheld = folder / "withheld.json"
        said = json.loads(withheld.read_text("utf-8")) if withheld.is_file() else []
        names, sealed = [], [folder]
        for name in named:
            got, theirs = family.extension(
                own_runs.in_project(ctx.workspace, name), gemini_dir / "extensions", EXTENSION,
                server, ctx.risk_socket or "", GRANT_ENV, said, ctx.workspace)
            names += [n for n in theirs if n not in own]
            sealed.append(gemini_dir / "extensions" / got)
        withheld.write_text(json.dumps(said) + "\n", encoding="utf-8")
        return names, tuple(sealed)

    # Returns: What the outcome says of the session one of its own runs left; "" for nothing.
    def _kept(self, ctx) -> str:
        if not own_runs.applies(ctx):
            return ""
        sid = own_runs.ended(own_sessions.place(ctx), ctx.scratch / own_runs.RECORD,
                             ctx.scratch / HOME_DIR / ".gemini")
        return f" Its session is kept: a `gemini: --resume {sid}` line goes on with it." \
            if sid else ""

    # Prepared but never launched, or launched and ended (harness.entries.run).
    def ended(self, ctx):
        own_sessions.over(own_sessions.place(ctx))

    # What it left for the person's other projects (harness.entries.run puts it in the outcome).
    def passed_on(self, ctx) -> str:
        return passed_on.said(own_sessions.place(ctx))

    # Returns: completed when its result says success; failed otherwise, saying what it
    #   reported.
    def interpret(self, ctx, returncode, outputs, problems):
        from adapters._shared import closing

        kept = withheld_said(ctx.scratch) + self._kept(ctx)
        if ctx.entry_point.id == own_runs.TERMINAL and returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Gemini CLI's terminal was closed." + kept)
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), {})
        tools = sum(1 for e in seen if e.get("type") == "tool_use")
        # (What a run wrote may have any shape.)
        stats, why = (x if isinstance(x, dict) else {"message": x} for x in (result.get("stats"), result.get("error")))
        detail = (f" ({tools} tool calls, {stats.get('total_tokens')} tokens)"
                  if stats.get("total_tokens") else "")
        if returncode == 0 and not problems and result.get("status") == "success":
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Gemini CLI finished its task{detail}."
                                  + kept,
                           said=closing.after(seen, lambda e: e.get("type") == "tool_use", lambda e: (
                               e.get("content") if e.get("role") == "assistant" else "")))
        why = str(why.get("message") or next(
            (e.get("message") for e in reversed(seen) if e.get("type") == "error"
             and e.get("severity") == "error"), "") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Gemini CLI exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".") + kept)


# Returns: Its PATH on Windows: its Node's folder, then Windows' system folder and Windows
#   PowerShell's (its shell there, found by name), of this PC.
def _windows_path(node: Path) -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.pathsep.join([str(node.parent), os.path.join(root, "System32"),
                            os.path.join(root, "System32", "WindowsPowerShell", "v1.0")])


# Returns: The JSON events of a stream-json record, in order ([] when unreadable).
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
