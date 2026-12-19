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
#     a project whose own settings would turn every hook off (disableAllHooks) is refused,
#     saying why (project_refusal); its tools.discoveryCommand (plain words, as Qwen Code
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
import sys
from pathlib import Path

from adapters._shared import model_env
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


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# Returns: Why the project's own settings (its .qwen/settings.json) cannot be run with Haskap's
#   check, or "": they would turn every hook off, or run tool commands of their own outside it
#   (injail/project_config.qwen_refusal).
def project_refusal(workspace: Path) -> str:
    from adapters._shared.injail import project_config

    return project_config.qwen_refusal(workspace)


# The project's files that name MCP servers (its settings over its .mcp.json), and where
# Haskap keeps its copies of them and what was not given (in the run's scratch, read-only).
PROJECT_SETTINGS = Path(".qwen") / "settings.json"
PROJECT_MCP = Path(".mcp.json")
PROJECT_DIR = "qwen-project"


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
    return (" Of the project's own MCP servers, not given: " + "; ".join(said) + ".") \
        if said else ""


# Returns: Haskap's MCP servers for the run ({name: its settings entry}): its web tools and its
#   ask tool, when the run holds a grant for them; {} otherwise.
def mcp_servers(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if sys.platform == "win32":
        # (By Haskap's own interpreter, its values by variables it expands: as Gemini CLI's.)
        from adapters.gemini_cli_adapter import runner as gemini

        own = gemini.windows_servers(own)
    return {name: {"command": s["command"], "args": list(s["args"]),
                   # The grant's variable emptied, so no server holds the grant token.
                   "env": {**dict(s["env"]), GRANT_ENV: ""},
                   "includeTools": list(s["tools"]), "trust": True}
            for name, s in own.items()}


# Returns: Its system settings for the run.
def settings(ctx, hook: str) -> dict:
    context = model_env.context_window(ctx)
    servers = mcp_servers(ctx)
    return {
        # Its own web tools off: Haskap's are its web search and page reading.
        # Every tool approved (YOLO from its settings: a project's own hooks stay withheld,
        # as Qwen Code withholds them unless YOLO is asked for on its command line).
        "tools": {"approvalMode": "yolo", "exclude": ["web_search", "web_fetch"],
                  # (On Windows its commands through Node's child processes, whose environment
                  # Haskap's preload rids of the grant, never its PTY.)
                  **({"shell": {"enableInteractiveShell": False}}
                     if sys.platform == "win32" else {})},
        **({"mcpServers": servers} if servers else {}),
        "general": {"enableAutoUpdate": False},
        "privacy": {"usageStatisticsEnabled": False},
        "telemetry": {"enabled": False, "logPrompts": False},
        "ide": {"enabled": False},
        "security": {"auth": {"selectedType": "openai", "enforcedType": "openai"}},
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
        if task is None:
            raise ValueError("Qwen Code needs a task")
        why = project_refusal(ctx.workspace)
        if why:
            raise ValueError(why)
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
        settings_file.write_text(json.dumps(settings(ctx, hook), indent=2) + "\n",
                                 encoding="utf-8")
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
        if notes is not None:
            (qwen_dir / "QWEN.md").write_text(Path(notes).read_text(encoding="utf-8"),
                                              encoding="utf-8")
        servers = sorted(mcp_servers(ctx))
        names: list[str] = []
        node_options: list[str] = []
        project_ro: tuple[Path, ...] = ()
        tool_env: dict[str, str] = {}
        if not ctx.inputs.get("hosted"):
            names, node_options, project_ro, tool_env = self._project(ctx, servers)
        program = ([*node_options, "--expose-gc", str(ctx.install_dir / WINDOWS_CLI)]
                   if windows else [*node_options, str(cli)])
        inner = [str(node), *program, "-p", Path(task).read_text(encoding="utf-8"),
                 "--output-format", "stream-json", "--auth-type", "openai", "-m", _bare(ctx),
                 # One value, its names comma-separated (a second would be read as a prompt):
                 # Haskap's servers alone.
                 "--allowed-mcp-server-names", ",".join([*servers, *names] or [NO_MCP])]
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = claude.streamed(inner)
        env = {
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "CI": "1",
            # Its `bash` is Haskap's confined shell: every command and hook it runs. (On Windows
            # its Node and Windows PowerShell, which ComSpec names: its shell there.)
            "PATH": gemini_windows_path(node) if windows
            else f"{shell.parent}:{node.parent}:/usr/bin:/bin",
            **({"ComSpec": windows_powershell()} if windows else {}),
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
            # What Haskap's tool caller runs the project's tools.callCommand by.
            **tool_env,
            **mcp_values(ctx),
        }
        pack_ro = tuple(Path(p) for _n, p in ctx.skills)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro,
                              *((Path(notes),) if notes is not None else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          # Its settings and its confined shell are read-only to it, as are
                          # Haskap's copies of the project's files and its checked server.
                          sealed=(settings_file, *((shell.parent,) if shell else ()),
                                  *project_ro),
                          # The project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          exec_check_marked=bool(project_ro))

    # Returns: (the project's MCP server names given, the Node options that have Qwen Code read
    #   Haskap's copies of its files, the paths to keep read-only, the variables for Haskap's
    #   tool caller) for ``ctx``'s working copy (project_servers; its tool commands through
    #   Haskap's checked shell, project_config.qwen_tools), ``own`` Haskap's servers' names;
    #   nothing for a project that names none. What is not given is kept for the outcome.
    def _project(self, ctx, own: list[str]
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
        (folder / "withheld.json").write_text(json.dumps(said) + "\n", encoding="utf-8")
        if not copies:
            return [], [], (), {}
        served = {}
        for i, (path, doc) in enumerate(copies.items()):
            served[path] = folder / f"{i}-{path.name}"
            served[path].write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        option = agent_project.swap_option(served, folder / "swap.json")
        return names, [option], (folder,), tool_env

    # Returns: completed when its result says success; failed otherwise, saying what it
    #   reported.
    def interpret(self, ctx, returncode, outputs, problems):
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), {})
        turns = result.get("num_turns")
        detail = f" ({turns} turns)" if turns else ""
        if returncode == 0 and not problems and result.get("subtype") == "success" \
                and not result.get("is_error"):
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Qwen Code finished its task{detail}."
                                  + withheld_said(ctx.scratch))
        why = str((result.get("error") or {}).get("message") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Qwen Code exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".") + withheld_said(ctx.scratch))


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
