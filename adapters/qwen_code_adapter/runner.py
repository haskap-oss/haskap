# adapters/qwen_code_adapter/runner.py
# Purpose: How Haskap starts Qwen Code (QwenLM/qwen-code at its pinned npm release,
#   @qwen-code/qwen-code's bundle, unmodified, installed by npm ci from the adapter's lockfile)
#   as a catalog entry, and reads how it ended. Everything is set through its documented flags,
#   settings and variables (docs/users in catalog_upstream/qwen-code):
#   * `qwen -p <task> --output-format stream-json`, headless, its JSON events kept in its
#     scratch; every tool approved by it (tools.approvalMode "yolo" in its system settings),
#     every shell command checked by Haskap first (below);
#   * its model at Haskap's proxy through its OpenAI-compatible sign-in (--auth-type openai,
#     OPENAI_BASE_URL, OPENAI_MODEL), the run's grant token as its API key (OPENAI_API_KEY): on
#     a provider that speaks Chat Completions the proxy forwards it, on every other connection
#     its requests are translated into the provider's protocol and back
#     (harness.providers.translation, harness.entries.rehost);
#   * Haskap's settings as its system settings (QWEN_CODE_SYSTEM_SETTINGS_PATH, read-only to it;
#     its system settings outrank its user and a project's own): its usage statistics,
#     telemetry, update checks and model-catalogue download off; its sign-in the OpenAI one;
#     Haskap's check before every run_shell_command and monitor (its two tools that run a
#     command line: a PreToolUse hook, adapters/_shared/injail/pretooluse_hook.py, exit 2
#     refuses); its context window the run's model's own. A code-mode script's tool calls go
#     through the same scheduler, so the same check;
#   * its web search and page reading are Haskap's (adapters/_shared/web_tool.py), as for every
#     other host agent: Haskap's web server and Haskap's ask tool (ask_tool) as its MCP
#     servers, when the run holds a grant for them, and its own web_search and web_fetch off;
#     its MCP servers named by --allowed-mcp-server-names: Haskap's, and the project's own
#     (.qwen/settings.json's mcpServers over its .mcp.json's, those its own mcp.allowed and
#     mcp.excluded admit), which Qwen Code headless in its YOLO mode starts without asking
#     (a project's servers wait for approval only outside YOLO): each read by Qwen Code from
#     Haskap's copy of its file in place of the file (adapters/_shared/agent_project.py
#     swap_option: Haskap's code in its process, by --import), under its own name, one it
#     starts (a command line) started through Haskap's checked server (checked first, run
#     confined and without the grant, every program it starts checked at exec:
#     LaunchPlan.exec_check_marked), one it reaches by URL as given, on the jail's network;
#     one naming the grant's variable not given, named in the outcome (``project_servers``).
#     Hosted for an orchestrator (whose agent may work in other folders), each session's own
#     folder's the same way as it starts (adapters/_shared/injail/project_session.py);
#     a project's own disableAllHooks does not turn Haskap's check off (its system settings, which
#     outrank the project's, say false); its tools.discoveryCommand (plain words, as Qwen Code
#     splits them; one with an operator, variable or glob not given, named) run by Haskap's
#     checked shell, and each call of a tool it declares by Haskap's tool caller
#     (injail/project_tool_call.py: `<callCommand> <tool>` by the checked shell, told it in its
#     environment, HASKAP_TOOL_CALL), in Haskap's copy of its settings, as Gemini CLI's
#     (injail/project_config.qwen_tools);
#   * its own user folder (HOME/.qwen) in the run's scratch: nothing of the person's. A
#     project's own hooks are withheld, as Qwen Code itself withholds them from a headless run
#     until the person approves them (docs/users/features/hooks.md), so none can rewrite a
#     command after Haskap's check has allowed it;
#   * every command it runs, and every hook, through `bash` on its PATH: Haskap's confined shell
#     (adapters/_shared/host_agents.write_confined_shell), in a Landlock domain of its own and
#     without the grant (HASKAP_CLIENT_ONLY names OPENAI_API_KEY).
#   Its own runs on Linux keep its sessions and memory, take its own options from the task's
#   "qwen:" lines, and open its own terminal (own_runs.py); every line they start goes through a
#   `bash` that checks it.
#   For a skill pack the pack's skills are given in its user skills folder, read-only. Project
#   notes from Haskap's memory (the "notes" input) are its user QWEN.md, its global context.
#   On Windows (sys.platform == "win32") it runs on the pinned Node's win32-x64 build, in
#   Windows' sandbox, as Gemini CLI does there: every command and hook in Windows PowerShell
#   (its getShellConfiguration's choice when ComSpec names PowerShell; Haskap's check the line
#   PowerShell runs, claude_code_adapter.runner.hook_line), with the grant left out of every
#   program it starts by Haskap's Node preload in the jail (harness/runtime/
#   windows_node_stdio.cjs drops the variables HASKAP_CLIENT_ONLY names), not by the confined
#   shell, which is a Linux one; its commands through Node's child processes, not its PTY;
#   its events kept by the system Python (claude_code_adapter.runner.streamed); Haskap's MCP
#   servers started by Haskap's own interpreter, their values by variables of their own, which
#   it expands in its settings (gemini_cli_adapter.runner.mcp_servers); a pack's skills given
#   as junctions to their read-only folders (a link needs a privilege there); a project's own
#   servers by Haskap's checked server (host_agents.write_checked_server's Windows program) and
#   its tool commands by Haskap's checked PowerShell (host_agents.write_checked_powershell), its
#   tool caller a program of its own (host_agents.write_tool_call).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import secrets
import sys
from pathlib import Path

from adapters._shared import gemini_family as family
from adapters._shared import grant_env, model_env, own_sessions, passed_on
from adapters._shared import terminal as terminal_mod
from adapters.qwen_code_adapter import github, own_runs, person, surfaces
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
CLI = Path("node_modules") / "@qwen-code" / "qwen-code" / "cli-entry.js"
# On Windows its bundled CLI, started as its launcher (CLI) would start it, with --expose-gc,
# but by Haskap: the launcher starts it as a program of its own there, and every program it
# starts is given its environment without the grant (windows_node_stdio.cjs, HASKAP_CLIENT_ONLY).
WINDOWS_CLI = CLI.with_name("cli.js")
# (The win32-x64 zip's node.exe at the top of its folder: manifest install.extra windows-x64.)
NODE = Path("node") / "node.exe" if sys.platform == "win32" else Path("node") / "bin" / "node"
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "qwen-events.jsonl"
HOME_DIR = "qwen-home"
SYSTEM_SETTINGS = "qwen-system-settings.json"
# Its tools that run a command line (tool_input.command), each checked by Haskap first.
SHELL_TOOLS = ["run_shell_command", "monitor"]
# Its tools that start agents of its own (sub-agents, teams, sub-sessions): an orchestrator's
# agent runs none (adapters/_shared/host_agents.without_subagents).
AGENT_TOOLS = ["agent", "create_sub_session", "team_create", "send_message"]
# An MCP server name no server has: its allow-list then admits none of Haskap's.
NO_MCP = "haskap-none"
# Haskap's check before a shell command: how long it may take (seconds).
HOOK_TIMEOUT_S = 600
# The variable that holds the grant token, read by it alone.
GRANT_ENV = "OPENAI_API_KEY"
# What the outcome says of each of its other entry points once the person closed it.
ENDED = {own_runs.TERMINAL: "Qwen Code's terminal was closed.", own_runs.WEB: "Qwen Code's Web Shell was closed.",
         surfaces.COMMANDS: "Qwen Code's command line was closed.",
         surfaces.CHANNEL: "Qwen Code's channels stopped."}


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# The project's files that name MCP servers (its settings over its .mcp.json), and where
# Haskap keeps its copies of them and what was not given (in the run's scratch, read-only).
PROJECT_SETTINGS = Path(".qwen") / "settings.json"
PROJECT_MCP = Path(".mcp.json")
PROJECT_DIR = "qwen-project"
# The folder of the programs an own run finds first (family.write_programs).
PROGRAMS = "qwen-programs"
# Its extension's manifest.
EXTENSION = "qwen-extension.json"


# Returns: ({each of the project's files in ``workspace`` that names MCP servers: Haskap's copy
#   of it}, the servers' names given (for --allowed-mcp-server-names), what is not given, each
#   said), as injail/project_config.qwen_servers reads them (``server`` Haskap's checked
#   server, ``risk_socket`` the run's, ``own`` Haskap's servers' names).
def project_servers(workspace: Path, server: Path, risk_socket: str, own=()
                    ) -> tuple[dict[Path, dict], list[str], list[str]]:
    from adapters._shared.injail import project_config

    return project_config.qwen_servers(workspace, server, risk_socket, own, GRANT_ENV)


# Returns: What is not given of the project's own MCP servers (the list ``prepare`` wrote in
#   the run's scratch), as a sentence for the outcome; "" for nothing.
def withheld_said(scratch: Path) -> str:
    try:
        said = json.loads((Path(scratch) / PROJECT_DIR / "withheld.json").read_text("utf-8"))
    except (OSError, ValueError):
        return ""
    return (" Of what the project names, not given: " + "; ".join(said) + ".") \
        if said else ""


# Returns: Haskap's MCP servers for the run ({name: its settings entry}): its web tools and its
#   ask tool, when the run holds a grant for them; {} otherwise.
def mcp_servers(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if sys.platform != "win32":
        # (Named, not written into its settings, which a command could read.)
        own, _held = grant_env.web_servers(ctx, own, "${%s}")
    else:
        # (By Haskap's own interpreter, its values by variables it expands: as Gemini CLI's.)
        from adapters.gemini_cli_adapter import runner as gemini

        own = gemini.windows_servers(own)
    return {name: {"command": s["command"], "args": list(s["args"]),
                   # The grant's variable emptied, so no server holds the grant token.
                   "env": {**dict(s["env"]), GRANT_ENV: ""},
                   "includeTools": list(s["tools"]), "trust": True}
            for name, s in own.items()}


# Returns: Its system settings for the run: ``mode`` how much it asks (its tools.approvalMode),
#   ``trusted`` whether its person trusts the project (own_runs.py).
def settings(ctx, hook: str, mode: str = "yolo", trusted: bool = False) -> dict:
    context = model_env.context_window(ctx)
    servers = mcp_servers(ctx)
    return {
        # Its own web tools off: Haskap's are its web search and page reading. (Disabled, not
        # excluded: an excluded web_fetch has it refuse every command that uses curl or wget.)
        # Every tool approved (YOLO from its settings: a project's own hooks stay withheld,
        # as Qwen Code withholds them unless YOLO is asked for on its command line).
        "tools": {"approvalMode": mode, "disabled": ["web_search", "web_fetch"],
                  # (On Windows its commands through Node's child processes, whose environment
                  # Haskap's preload rids of the grant, never its PTY.)
                  **({"shell": {"enableInteractiveShell": False}}
                     if sys.platform == "win32" else {})},
        **({"mcpServers": servers} if servers else {}),
        "general": {"enableAutoUpdate": False},
        "privacy": {"usageStatisticsEnabled": False},
        "telemetry": {"enabled": False, "logPrompts": False},
        "ide": {"enabled": False},
        "security": {"auth": {"selectedType": "openai", "enforcedType": "openai"},
                     **({"folderTrust": {"enabled": True}} if trusted else {})},
        "disableAllHooks": False,
        "hooks": {"PreToolUse": [{"matcher": "^(run_shell_command|monitor)$", "hooks": [
            {"type": "command", "name": "haskap-check", "command": hook,
             "timeout": HOOK_TIMEOUT_S}]}]},
        "model": {"name": _bare(ctx), "catalogRefresh": False,
                  **({"generationConfig": {"contextWindowSize": context}} if context else {})},
    }


class _Runner:

    # Returns: The LaunchPlan: its program in its own user folder, its JSON events written to its
    #   scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        node, cli = ctx.install_dir / NODE, ctx.install_dir / CLI
        if not node.is_file() or not cli.is_file():
            raise ValueError("the pinned Qwen Code is not installed")
        task = ctx.inputs.get("task")
        if ctx.entry_point.id in (surfaces.COMMANDS, surfaces.CHANNEL):
            return self._rest(ctx, node, cli, task)
        web = ctx.entry_point.id == own_runs.WEB
        terminal = web or ctx.entry_point.id == own_runs.TERMINAL
        own = own_runs.applies(ctx)
        if terminal and not own:
            raise ValueError("Qwen Code's terminal and its Web Shell open on Linux only, and not for a "
                             "skill pack")
        if task is None and not terminal:
            raise ValueError("Qwen Code needs a task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        given, library, listed = None, ctx.inputs.get("library"), ""
        urls: list[str] = []
        if web:
            # (Its page is told of the person's Library files in its instructions, below.)
            from harness.entries.run import without_library_note

            text, listed = without_library_note(text, library)
        if own:
            urls, text = person.remote(text)
            given, text = own_runs.read(text, terminal, web)
            if not text.strip() and not terminal:
                raise ValueError("Qwen Code needs a task")
            self._sign_ins(ctx, urls)
        from adapters._shared import host_agents

        home = ctx.scratch / HOME_DIR
        qwen_dir = home / ".qwen"
        for d in (home, qwen_dir):
            d.mkdir(parents=True, exist_ok=True)
        windows = sys.platform == "win32"
        # (On Windows its commands and hooks run in PowerShell: no confined shell.)
        shell = None if windows else \
            host_agents.write_confined_shell(ctx.scratch / "confined-shell")
        shared = HERE.parent / "_shared" / "injail"
        from adapters.claude_code_adapter import runner as claude

        hook = claude.hook_line(shared / "pretooluse_hook.py", shared)
        settings_file = ctx.scratch / SYSTEM_SETTINGS
        trusted = own and given.value("--trust-folder") is not None
        mode = (given.value("--approval-mode") or ("default" if terminal else "yolo")) if own \
            else "yolo"
        settings_file.write_text(json.dumps(settings(ctx, hook, mode, trusted), indent=2) + "\n",
                                 encoding="utf-8")
        options: list[str] = []
        rw: tuple[Path, ...] = ()
        roles: dict[str, str] = {}
        if own:
            roles = own_runs.models(ctx.model, given)
            shell = self._shell(ctx, shared, hook)
            rw = own_runs.linked(own_sessions.place(ctx), qwen_dir)
            if web:
                own_runs.all_moved(own_sessions.place(ctx))
            options, sid = ([], "") if web else \
                own_runs.resumed(own_sessions.place(ctx), given, terminal)
            options += own_runs.arguments(given, ctx.workspace)
            own_runs.started(ctx.scratch / own_runs.RECORD, sid)
            own_sessions.going(own_sessions.place(ctx), sid)
            if trusted:
                (qwen_dir / "trustedFolders.json").write_text(json.dumps(
                    {str(Path(ctx.workspace).resolve()): "TRUST_FOLDER"}), encoding="utf-8")
        # A pack's skills, its only user skills (each a link to its read-only folder).
        if ctx.skills:
            skills_dir = qwen_dir / "skills"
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
        told = [*([Path(notes).read_text(encoding="utf-8")] if notes is not None else []),
                *([listed] if listed else [])]
        servers = sorted(mcp_servers(ctx))
        names: list[str] = []
        node_options: list[str] = []
        project_ro: tuple[Path, ...] = ()
        tool_env: dict[str, str] = {}
        if not ctx.inputs.get("hosted"):
            names, node_options, project_ro, tool_env = self._project(ctx, servers, given)
        if own:
            more, extra, sealed = self._lines(ctx, given, servers, qwen_dir)
            names += more
            options += extra
            project_ro = (*project_ro, *sealed)
            off = given.values("--disable-mcp-server")
            names = [n for n in names if n not in off]
            servers = [n for n in servers if n not in off]
        theirs = person.Given()
        if own:
            # (The project's own hold over the person's of the same name, as in Qwen Code.)
            theirs, checked = self._person(ctx, [*servers, *names], urls, qwen_dir)
            names += [n for n in theirs.names if n not in names and n not in off]
            project_ro = (*project_ro, *theirs.sealed)
            told += [theirs.told] if theirs.told.strip() else []
        if told:
            (qwen_dir / "QWEN.md").write_text("\n\n".join(told), encoding="utf-8")
        program = ([*node_options, "--expose-gc", str(ctx.install_dir / WINDOWS_CLI)]
                   if windows else [*node_options, str(cli)])
        ask = [*(["-i", text.strip()] if text.strip() else [])] if terminal else \
            ["-p", text, "--output-format", "stream-json"]
        inner = [str(node), *program, *ask, *options,
                 *(["--include-directories", str(library)] if own and library is not None else []),
                 "--auth-type", "openai", "-m", _bare(ctx),
                 # One value, its names comma-separated (a second would be read as a prompt):
                 # Haskap's servers alone.
                 "--allowed-mcp-server-names", ",".join([*servers, *names] or [NO_MCP])]
        port = 0
        if web:
            # (Its server takes none of those options for the sessions it starts, each a program of its own
            # with the Node options it was started with: Haskap's start of each adds them.)
            port, start = own_runs.web_port(), shell.parent / "web.sh"
            session = shell.parent / "session.mjs"
            at = inner.index("--include-directories" if library is not None else "--auth-type")
            session.write_text(own_runs.session_script(cli, inner[at:]), encoding="utf-8")
            start.write_text(own_runs.web_script([str(node), *program], options, port, ctx.workspace,
                                                 ctx.scratch / "web.log"), encoding="utf-8")
            inner = ["/bin/bash", "--norc", str(start)]
            from adapters._shared import own_pages
            from adapters.roo_cli_adapter import runner as roo

            page_shell = own_pages.terminal_shell(shell.parent, roo.write_checked_server(shell.parent, shared))
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = claude.streamed(inner)
        env = {**self._env(ctx, home, shell, node, settings_file), **tool_env}
        if theirs.programs:
            own_options = [o for o in node_options if o.startswith("--import=")]
            self._programs(ctx, env, shell, checked, (session,) if web else (), own_options)
        if theirs.hosts:
            way = f"http://127.0.0.1:{ctx.proxy_port}"
            env.update(HTTPS_PROXY=way, https_proxy=way, NO_PROXY="127.0.0.1,localhost",
                       no_proxy="127.0.0.1,localhost")
        if terminal:
            env = {**{k: v for k, v in env.items() if k not in ("NO_COLOR", "CI")},
                   "TERM": "xterm-256color", "COLORTERM": "truecolor",
                   **terminal_mod.editor(shell.parent, shell)}
            argv = terminal_mod.command(ctx, inner, "Qwen Code")
        if web:
            env.update({own_runs.KEY_ENV: secrets.token_urlsafe(32), "QWEN_CLI_ENTRY": str(session),
                        "SHELL": str(page_shell)})
            env["HASKAP_CLIENT_ONLY"] += "," + own_runs.KEY_ENV
        pack_ro = tuple(Path(p) for _n, p in ctx.skills)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro, *theirs.reads,
                              *((github.SHIM.parent,) if own else ()),
                              *((surfaces.PRELOAD.parent,) if theirs.programs else ()),
                              *((Path(library),) if own and library is not None else ()),
                              *((Path(notes),) if notes is not None else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, *rw),
                          # Its settings and its confined shell are read-only to it, as are
                          # Haskap's copies of the project's files and its checked server.
                          sealed=(settings_file, *((shell.parent,) if shell else ()),
                                  *project_ro),
                          # The project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          exec_check_marked=bool(project_ro) or web or theirs.programs,
                          exposed_port=port,
                          # The remote tool servers of the person's that a task of theirs named.
                          hosts=tuple(theirs.hosts),
                          # (Its channels' accounts are their entry point's alone.)
                          accounts=False,
                          # Its advisor's model and those it falls back to.
                          role_models=roles)

    # Returns: The environment every run of its is started in: ``home`` its HOME, ``shell`` the bash it finds
    #   on its PATH (None on Windows), ``node`` and ``settings_file`` its Node and its system settings.
    def _env(self, ctx, home: Path, shell: Path | None, node: Path, settings_file: Path) -> dict:
        env = {
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "CI": "1",
            # Its `bash` is Haskap's confined shell: every command and hook it runs. (On Windows
            # its Node and Windows PowerShell, which ComSpec names: its shell there.)
            "PATH": gemini_windows_path(node) if sys.platform == "win32"
            else f"{shell.parent}:{node.parent}:/usr/bin:/bin",
            **({"ComSpec": windows_powershell()} if sys.platform == "win32" else {}),
            "QWEN_CODE_SYSTEM_SETTINGS_PATH": str(settings_file),
            "QWEN_TELEMETRY_ENABLED": "false",
            "QWEN_CODE_MODELS_DEV_REFRESH": "off",
            "QWEN_CODE_NO_RELAUNCH": "1",
            "OPENAI_BASE_URL": model_env.base_url(ctx),
            "OPENAI_MODEL": _bare(ctx),
            "HASKAP_STREAM": str(ctx.scratch / EVENTS),
            # The grant token as its API key, read by it alone and kept out of every command and
            # hook it runs (HASKAP_CLIENT_ONLY), never written into a file.
            GRANT_ENV: ctx.proxy_token,
            "HASKAP_CLIENT_ONLY": GRANT_ENV,
            "HASKAP_SHELL_TOOLS": json.dumps(SHELL_TOOLS),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            **mcp_values(ctx),
        }
        if sys.platform != "win32" and ctx.search_token:
            # (Its web tools' search grant, kept from its commands as its model's is.)
            env[grant_env.OWN_SEARCH] = ctx.search_token
            env["HASKAP_CLIENT_ONLY"] += "," + grant_env.OWN_SEARCH
        return env

    # Refuses a task that names a remote tool server (``urls``) the person has yet to sign in to.
    def _sign_ins(self, ctx, urls: list[str]) -> None:
        from harness.entries import named_servers

        if urls:
            own_key = person.keyed(ctx.entry.id)
            named_servers.require(ctx.entry, [u for u in urls if u not in own_key])

    # Writes the programs an own run finds first: its bash and git (family.write_programs), and the gh and
    #   git that reach GitHub with the person's account.  Returns: The bash.
    def _shell(self, ctx, shared: Path, hook: str) -> Path:
        from adapters._shared.injail import helper_bin

        shell = family.write_programs(ctx.scratch / PROGRAMS, shared, [hook])
        github.write(shell.parent, ctx.entry.manifest, ctx.install_dir, helper_bin.argv(shared / "tool_shell.py"),
                     Path(ctx.outputs_dir))
        return shell

    # Has every program Qwen Code starts from a run in ``env`` go through Haskap's (surfaces.programs):
    #   ``shell`` its bash, ``checked`` the checked server, ``entries`` other files that start it, ``more``
    #   the run's other Node options.
    def _programs(self, ctx, env: dict, shell: Path, checked: Path, entries=(), more=()) -> None:
        env.update(surfaces.programs(
            (ctx.install_dir / CLI).parent, shell, checked, (HERE.parent / "_shared" / "injail",),
            (ctx.scratch / PROJECT_DIR,), entries, more))
        env["HASKAP_CLIENT_ONLY"] += ",NODE_OPTIONS,HASKAP_QWEN_PROGRAMS"

    # Gives a run the person's own set-up (person.given) in ``qwen_dir``, its user folder; ``own``: the
    #   tool servers it has already; ``urls``: the remote ones its task named.
    # Returns: (what it has of it, the checked server's program).
    def _person(self, ctx, own: list[str], urls: list[str], qwen_dir: Path
                ) -> tuple[person.Given, Path]:
        from adapters.roo_cli_adapter import runner as roo

        folder = ctx.scratch / PROJECT_DIR
        folder.mkdir(parents=True, exist_ok=True)
        server = roo.write_checked_server(folder / "server", HERE.parent / "_shared" / "injail")
        withheld = folder / "withheld.json"
        said = json.loads(withheld.read_text("utf-8")) if withheld.is_file() else []
        had = person.given(ctx.entry.id, qwen_dir, server, ctx.risk_socket or "", GRANT_ENV, own, urls, said)
        withheld.write_text(json.dumps(said) + "\n", encoding="utf-8")
        return had, server

    # Returns: The launch of its command line (surfaces.COMMANDS), whose home folder is the person's own, or
    #   of its messaging channels (surfaces.CHANNEL).
    # Errors: ValueError off Linux, and for channels with no account connected.
    def _rest(self, ctx, node: Path, cli: Path, task) -> LaunchPlan:
        from adapters.claude_code_adapter import runner as claude
        from harness.runtime import remote_access

        channel = ctx.entry_point.id == surfaces.CHANNEL
        if not sys.platform.startswith("linux") or ctx.pack:
            raise ValueError("Qwen Code's commands and channels run on Linux only, and not for a skill pack")
        shared = HERE.parent / "_shared" / "injail"
        hook = claude.hook_line(shared / "pretooluse_hook.py", shared)
        shell = self._shell(ctx, shared, hook)
        settings_file = ctx.scratch / SYSTEM_SETTINGS
        system = settings(ctx, hook, "default")
        library, extra, sealed, reads, hosts = ctx.inputs.get("library"), {}, [], [], []
        if channel:
            from harness.entries import accounts, intercept

            home = ctx.scratch / HOME_DIR
            qwen_dir = home / person.DIR
            qwen_dir.mkdir(parents=True, exist_ok=True)
            had, server = self._person(ctx, sorted(mcp_servers(ctx)), [], qwen_dir)
            reads, sealed, hosts = had.reads, had.sealed, had.hosts
            if had.told.strip():
                (qwen_dir / "QWEN.md").write_text(had.told, encoding="utf-8")
            got = accounts.env_for(ctx.entry.manifest)
            named = person.settings_of(ctx.entry.id).get("channels")
            channels, said = surfaces.channels(got, Path(ctx.workspace).resolve(),
                                               named if isinstance(named, dict) else {})
            system["channels"] = channels
            withheld = ctx.scratch / PROJECT_DIR / "withheld.json"
            withheld.write_text(json.dumps([*json.loads(withheld.read_text("utf-8")), *said]) + "\n",
                                encoding="utf-8")
            # (Each key goes in as a placeholder: LaunchPlan.keys_outside.)
            running = [a for a in surfaces.CHANNELS if accounts.connected(a)]
            extra = {f.env: got[f.env] for a in running for f in accounts.ACCOUNTS[a].fields if got.get(f.env)}
            hosts += [h for a in running for h in intercept.SERVICES[a].hosts if "*" not in h]
            keeps = person.channels(ctx.entry.id)
            own_runs.own_sessions.remove(qwen_dir / "channels")
            (qwen_dir / "channels").symlink_to(keeps, target_is_directory=True)
            writes = (keeps,)
            if got.get("WEIXIN_TOKEN"):
                at = ctx.scratch / "weixin"
                surfaces.weixin(at, got["WEIXIN_TOKEN"])
                extra["WEIXIN_STATE_DIR"] = str(at)
            argv = (str(node), str(cli), "channel", "start")
        else:
            from adapters.roo_cli_adapter import runner as roo
            from harness.entries.run import without_library_note

            home = person.home(ctx.entry.id)
            qwen_dir, writes = home / person.DIR, (home,)
            server = roo.write_checked_server(ctx.scratch / PROJECT_DIR / "server", shared)
            text = Path(task).read_text(encoding="utf-8") if task is not None else ""
            text, listed = without_library_note(text, library)
            urls, text = person.remote(text)
            self._sign_ins(ctx, urls)
            person.named(ctx.entry.id, urls)
            if theirs := person.signed_servers(ctx.entry.id, GRANT_ENV):
                system["mcpServers"] = {**theirs, **system.get("mcpServers", {})}
            if library is not None:
                system["context"] = {"includeDirectories": [str(library)]}
            spec = shell.parent / "commands.json"
            spec.write_text(json.dumps({**surfaces.refused(remote_access.offered()), "told": listed,
                                        "first": surfaces.first(text)}), encoding="utf-8")
            argv = ("/usr/bin/python3", "-I", str(surfaces.SCRIPT), str(spec), "--", str(node), str(cli))
        settings_file.write_text(json.dumps(system, indent=2) + "\n", encoding="utf-8")
        writes += own_runs.linked(own_sessions.place(ctx), qwen_dir)
        own_runs.all_moved(own_sessions.place(ctx))
        own_runs.started(ctx.scratch / own_runs.RECORD, "")
        own_sessions.going(own_sessions.place(ctx))
        env = {**self._env(ctx, home, shell, node, settings_file), **extra,
               # (Its daemon's key, kept from every command as its grant is.)
               own_runs.KEY_ENV: secrets.token_urlsafe(32)}
        env["HASKAP_CLIENT_ONLY"] += "," + ",".join([own_runs.KEY_ENV, *extra])
        self._programs(ctx, env, shell, server)
        if channel:
            way = f"http://127.0.0.1:{ctx.proxy_port}"
            env.update(HTTPS_PROXY=way, https_proxy=way, NO_PROXY="127.0.0.1,localhost",
                       no_proxy="127.0.0.1,localhost")
        else:
            for name in ("NO_COLOR", "CI"):
                env.pop(name)
            env.update(TERM="xterm-256color", COLORTERM="truecolor", **terminal_mod.editor(shell.parent, shell))
            argv = terminal_mod.command(ctx, argv, "Qwen Code's commands")
        return LaunchPlan(
            argv=tuple(argv), env=env, chdir=ctx.workspace,
            ro=(ctx.install_dir, shared, surfaces.SCRIPT, surfaces.PRELOAD.parent, github.SHIM.parent, *reads,
                *((Path(library),) if library is not None else ())),
            rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, *writes),
            sealed=(settings_file, shell.parent, ctx.scratch / PROJECT_DIR, *sealed),
            exec_check_marked=True, hosts=tuple(dict.fromkeys(hosts)), accounts=channel,
            keys_outside="full" if channel else "")

    # Returns: (the project's MCP server names given, the Node options that have Qwen Code read
    #   Haskap's copies of its files, the paths to keep read-only, the variables for Haskap's
    #   tool caller) for ``ctx``'s working copy (project_servers; its tool commands through
    #   Haskap's checked shell, project_config.qwen_tools), ``own`` Haskap's servers' names;
    #   nothing for a project that names none. What is not given is kept for the outcome.
    #   ``given``: an own run's options (its disableAllHooks then holds for the project's own hooks,
    #   and a trusted project's language servers are given).
    def _project(self, ctx, own: list[str], given=None
                 ) -> tuple[list[str], list[str], tuple[Path, ...], dict[str, str]]:
        from adapters._shared import agent_project, host_agents
        from adapters._shared.injail import project_config
        from adapters.roo_cli_adapter import runner as roo

        folder = ctx.scratch / PROJECT_DIR
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            # Windows: its servers by Haskap's checked server as a program of its own, and its
            # tool commands by Haskap's checked PowerShell, the shell Qwen Code runs them in
            # there.
            server = host_agents.write_checked_server(folder / "server")
            shell = host_agents.write_checked_powershell(folder / "checked-shell")
        else:
            server = roo.write_checked_server(folder / "server",
                                              HERE.parent / "_shared" / "injail")
            shell = host_agents.write_checked_shell(folder / "checked-shell")
        copies, names, said = project_servers(
            ctx.workspace, server, project_config.risk_value(ctx.risk_socket or ""), own)
        copies, tool_env, s = project_config.qwen_tools(
            ctx.workspace, copies, shell, GRANT_ENV,
            host_agents.write_tool_call(folder / "tool-call"))
        said += s
        if given is not None and given.value("--trust-folder") is not None:
            path = Path(ctx.workspace) / PROJECT_SETTINGS
            doc = copies.get(path) or project_config.read_json(path, ctx.workspace)[0] or {}
            if doc.get("disableAllHooks") is True and doc.get("hooks"):
                copies[path] = {k: v for k, v in doc.items() if k != "hooks"}
            path = Path(ctx.workspace) / ".lsp.json"
            doc, why = project_config.read_json(path, ctx.workspace)
            said += [f"its .lsp.json ({why})"] if why else []
            if doc is not None or why:
                copies[path] = family.languages(doc, folder / "languages", server,
                                                ctx.risk_socket or "", GRANT_ENV, said, "its")
        (folder / "withheld.json").write_text(json.dumps(said) + "\n", encoding="utf-8")
        if not copies:
            return [], [], (), {}
        served = {}
        for i, (path, doc) in enumerate(copies.items()):
            served[path] = folder / f"{i}-{path.name}"
            served[path].write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        option = agent_project.swap_option(served, folder / "swap.json")
        return names, [option], (folder,), tool_env

    # Gives an own run what its lines (``given``) name of the project: its tool servers and
    #   extensions, each server through Haskap's checked one (``own``: Haskap's servers' names),
    #   in ``qwen_dir``, its user folder.
    # Returns: (the servers' names, its options, the paths to keep read-only).
    def _lines(self, ctx, given, own: list[str], qwen_dir: Path
               ) -> tuple[list[str], list[str], tuple[Path, ...]]:
        from adapters.roo_cli_adapter import runner as roo

        folder = ctx.scratch / PROJECT_DIR
        files, extensions = given.values("--mcp-config"), given.values("--extensions")
        if not files and not extensions:
            return [], [], ()
        server = roo.write_checked_server(folder / "server", HERE.parent / "_shared" / "injail")
        withheld = folder / "withheld.json"
        said = json.loads(withheld.read_text("utf-8")) if withheld.is_file() else []
        names, options, sealed = [], [], [folder]
        found: dict = {}
        for name in files:
            found.update(own_runs.servers(ctx.workspace, name, server, ctx.risk_socket or "",
                                          GRANT_ENV, own, said))
        if found:
            names += found
            config = folder / "mcp-config.json"
            config.write_text(json.dumps({"mcpServers": found}, indent=2), encoding="utf-8")
            options.append(f"--mcp-config={config}")
        for name in extensions:
            got, theirs = family.extension(
                own_runs.in_project(ctx.workspace, name), qwen_dir / "extensions", EXTENSION,
                server, ctx.risk_socket or "", GRANT_ENV, said, ctx.workspace)
            names += [n for n in theirs if n not in own]
            sealed.append(qwen_dir / "extensions" / got)
        withheld.write_text(json.dumps(said) + "\n", encoding="utf-8")
        return names, options, tuple(sealed)

    # Returns: What the outcome says of the session one of its own runs left; "" for nothing.
    def _kept(self, ctx, result: dict) -> str:
        if not own_runs.applies(ctx):
            return ""
        sid = own_runs.ended(own_sessions.place(ctx), ctx.scratch / own_runs.RECORD,
                             ctx.scratch / HOME_DIR / ".qwen", str(result.get("session_id") or ""))
        return f" Its session is kept: a `qwen: --resume {sid}` line goes on with it." \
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
        if ctx.entry_point.id == surfaces.COMMANDS:
            person.home(ctx.entry.id)
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), {})
        kept = withheld_said(ctx.scratch) + self._kept(ctx, result)
        if ctx.entry_point.id in ENDED and returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail=ENDED[ctx.entry_point.id] + kept)
        turns = result.get("num_turns")
        detail = f" ({turns} turns)" if turns else ""
        if returncode == 0 and not problems and result.get("subtype") == "success" \
                and not result.get("is_error"):
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Qwen Code finished its task{detail}."
                                  + kept)
        # (What a run wrote may have any shape.)
        why = result.get("error") or ""
        why = str(why.get("message") or "" if isinstance(why, dict) else why)[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Qwen Code exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".") + kept)


# Returns: On Windows, {variable: value} of Haskap's MCP servers' values, as mcp_servers names
#   them (gemini_cli_adapter.runner.mcp_values); {} elsewhere.
def mcp_values(ctx) -> dict:
    from adapters.gemini_cli_adapter import runner as gemini

    return gemini.mcp_values(ctx)


# Returns: Its PATH on Windows: its Node's folder, Windows' system folder and Windows
#   PowerShell's (gemini_cli_adapter.runner._windows_path).
def gemini_windows_path(node: Path) -> str:
    from adapters.gemini_cli_adapter import runner as gemini

    return gemini._windows_path(node)


# Returns: Windows PowerShell's program on this PC (ComSpec for it: its shell on Windows).
def windows_powershell() -> str:
    import os

    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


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
