# adapters/copilot_cli_adapter/runner.py
# Purpose: How Haskap starts GitHub Copilot CLI (github/copilot-cli at its pinned release,
#   Haskap's pinned binary of it, config/toolchains.yaml ``copilot``, unmodified) as a catalog
#   entry, and reads how it ended. Everything is set through its documented flags, settings and
#   variables (`copilot help`, `copilot help config`, `copilot help environment`,
#   `copilot help providers-env`, `copilot help permissions`):
#   * `copilot -p <task> --output-format json`, its non-interactive prompt mode, its JSON
#     events kept in its scratch; every tool allowed by it (--allow-all: its tools, paths and
#     URLs), every shell command checked by Haskap first (below);
#   * its model at Haskap's proxy through its own custom provider (COPILOT_PROVIDER_BASE_URL,
#     COPILOT_PROVIDER_TYPE openai, Chat Completions), the run's grant token as its API key
#     (COPILOT_PROVIDER_API_KEY), the run's model by name (--model): on a provider that speaks
#     Chat Completions the proxy forwards it, on every other connection (the Copilot plan too)
#     its requests are translated into the provider's protocol and back
#     (harness.providers.translation, harness.entries.rehost);
#   * its offline mode (COPILOT_OFFLINE): it signs in to nothing, and its telemetry, its own
#     web tools, GitHub's MCP server, session sync and updates are off (--no-auto-update,
#     COPILOT_AUTO_UPDATE=false, --disable-builtin-mcps, --disable-client-telemetry);
#   * its own folder (COPILOT_HOME) and cache (COPILOT_CACHE_HOME, where its binary unpacks
#     itself) in the run's scratch: nothing of the person's. Haskap's settings are its user
#     settings there (settings.json, read-only to it, with its hooks, MCP servers, plugins and
#     personal hooks folders): Haskap's check before every shell command (a PreToolUse hook
#     under Claude Code's event name, which it runs on its own bash tool with Claude Code's
#     payload: adapters/_shared/injail/pretooluse_hook.py, exit 2 refuses). A project's own
#     hooks and MCP servers are withheld, as Copilot CLI itself withholds them from a prompt
#     run in a folder it has not been told to trust (no --trust-folder, COPILOT_ALLOW_ALL not
#     set), so none can rewrite a command after Haskap's check has allowed it. Its own files
#     that would add MCP or language servers or trust a folder (mcp-config.json,
#     lsp-config.json, config.json's trustedFolders) are Haskap's, read-only, and its session
#     tools are off; hosted interactively (Gas City's terminal: adapters/_shared/host_agents.py)
#     its folders are trusted, each with what a trusted folder would load that runs unchecked
#     covered (REPO_CONFIG, ``covers``), a project with any of it refused (``project_refusal``);
#   * its web search and page reading are Haskap's (adapters/_shared/web_tool.py), as for every
#     other host agent: Haskap's web server and Haskap's ask tool (ask_tool) as its MCP
#     servers (--additional-mcp-config), when the run holds a grant for them;
#   * every command it runs, and every hook, through Haskap's confined shell as its bash
#     (COPILOT_BASH_PATH, adapters/_shared/host_agents.write_confined_shell), in a Landlock
#     domain of its own and without the grant (HASKAP_CLIENT_ONLY names its API key variable,
#     which its own --secret-env-vars removes from its shells and MCP servers too).
#   * a task line `copilot: --trust-folder` is the person's own trust of the working copy, as
#     upstream's --trust-folder is for one prompt-mode session (without it, upstream's headless
#     run trusts no folder, and Haskap's matches): the project's own MCP servers (its .mcp.json,
#     else its .github/mcp.json, as upstream reads a folder's) are then given through Haskap's
#     controls (``project_servers``), each under its own name in Haskap's MCP configuration
#     (--additional-mcp-config, which upstream reads after a folder's own), one it starts (a
#     command line) started through Haskap's checked server (checked first, run confined and
#     without the grant, every program it starts checked at exec: LaunchPlan.
#     exec_check_marked), one it reaches by URL as given, on the jail's network; its hooks
#     (.github/hooks, its repository settings' hookDirectories and hooks, and Claude Code's
#     settings' hooks, which a trusted folder's run reads too), each line run by Haskap's
#     checked shell, a preToolUse or permissionRequest hook's answer filtered (injail/
#     copilot_project_hook.py: a changed shell command checked again, refused when Haskap
#     refuses it), in its own hooks folder and user settings after Haskap's own; its repository
#     settings that change only how it works (injail/project_config.copilot_settings). Copilot
#     CLI itself still trusts no folder; as its --trust-folder trusts only the folder it runs
#     in, no folder above the working copy is read. Its plugins from a marketplace (its
#     repository settings' enabledPlugins, extraKnownMarketplaces): each marketplace pinned on
#     first use (its commit and tree sha256, fetched by Haskap outside the jail), each plugin
#     given by --plugin-dir as a copy in the run's scratch, read-only, its hooks, MCP and
#     language servers through Haskap's checked shell and server (plugins.py). Not given, each
#     named in the outcome: its settings naming a model or turning hooks off;
#     without the line, all of it, with the line that gives it. Its project language servers
#     (.github/lsp.json, which Copilot CLI reads in any folder, trusted or not, over any of
#     Haskap's): with the line, each started through Haskap's checked server, in Haskap's copy
#     of the file, which Copilot CLI reads in its place (bound read-only over it:
#     LaunchPlan.swapped; on Windows, which shows no file in another's place, the project's
#     file unreadable to it and the same servers in its own lsp-config.json, in Haskap's home
#     for it; injail/project_config.copilot_lsp_servers), its lsp tool on; without
#     it, its lsp tool off (LSP_OFF), named with the line that gives them.
#   * its extensions (`copilot help extensions`: JavaScript in a process of its own per
#     extension, from a project's .github/extensions, its user folder's extensions, a session's
#     or a plugin's), as without Haskap: experimental, so loaded only with its --experimental (a
#     task line `copilot: --experimental`, which Haskap's settings then keep as its flag would);
#     in its headless run a project's only with GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true (a
#     task line `copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true`), each launch approved by
#     its --allow-all, as upstream's -p run approves it. Every file of an extension's code, and
#     code it builds from a string (eval apart: shim/haskap_extension_hooks.mjs says why), is
#     checked by Haskap's safety check as it loads, the bytes checked the bytes run, a refused
#     one not loaded (and named in the outcome), its process confined in a Landlock domain of
#     its own (extensions.py, shim/haskap_extension_bootstrap.mjs; its package unpacked by
#     Haskap in its cache folder, read-only to it). The person's own extensions (their Copilot
#     folder's) are copied into its user folder's, checked the same way, those they turned off
#     kept off (``person_extensions``, ``settings``). Without the line, they are off, as its
#     own default is (``settings``). An extension that asks for the grant's variable (joinSession's
#     requestedEnvironmentVariables) is joined without asking for it by Haskap's joinSession
#     (shim/haskap_extension_join.mjs), so it loads as where that variable is unset; a request
#     for it made any other way is denied by its own rule (--deny-tool=extension-env-access,
#     which wins over --allow-all), so no extension is given the grant; its provider-endpoint
#     API stays off (COPILOT_ALLOW_GET_PROVIDER_ENDPOINT unset). Hosted for an orchestrator
#     (adapters/_shared/host_agents.py reads the orchestrator's task for these lines and tells
#     this its "copilot_extensions" input) the same, its package unpacked in the hosted
#     scratch's cache and Haskap's stub written over its bootstrap there (the orchestrator's
#     LaunchPlan carries no swapped file), with upstream's gates for the session's mode: a
#     headless session's as above; in Gas City's terminal (interactive), as `copilot help
#     extensions` has it, once the folder is trusted (Haskap trusts each folder it offers the
#     terminal in, so it asks nothing, as it did before) and the launch approved (by the
#     --allow-all every session is given, which upstream's interactive session takes as
#     approving every launch without saving an approval); the prompt-mode line has no effect
#     there, as upstream's variable has none outside -p. Its `/extensions manage` and
#     `/extensions mode` there cannot save a choice (its user settings are Haskap's, read-only),
#     and it applies one only once saved, so the choice does not hold for the session either.
#   * a project's own agents (.github/agents, .claude/agents, those its repository settings
#     name) are used as without Haskap. One that brings MCP servers of its own is read as
#     Haskap's copy: with the trust line each server through Haskap's checked server, without
#     it the agent without them, said (project_agents); one written while it runs is refused by
#     Haskap's hook before it starts (injail/copilot_agents.py), as is a session an orchestrator
#     starts as one (project_session.py);
#   * on Linux it runs behind Haskap's relay (behind_relay), so neither it nor anything it starts
#     holds the run's grant;
#   * its own runs on Linux keep their sessions, take its own options from "copilot:" lines, and
#     open in its own terminal (own_runs.py); no file holds the run's search grant there: its
#     servers' configuration names the variable (grant_env.web_servers).
#   For a skill pack the pack's skills are given as its personal skills, read-only. Project
#   notes from Haskap's memory (the "notes" input) are its personal custom instructions.
#   On Windows (sys.platform == "win32") it is the pinned win32-x64 build's own package
#   (unpacked by Haskap's own code from the verified binary, once per version, beside the
#   toolchains: WINDOWS_PACKAGE_HOME, extensions.unpack; read-only to it) run on Haskap's pinned
#   Node, in Windows' sandbox: its binary is a
#   single-executable Node that takes no --require, and Node there starts a program with pipes
#   only through Haskap's preload (harness/platform/windows/windows_node_stdio.cjs); every command and
#   hook it runs in PowerShell 7, as it asks there (its README: PowerShell v6
#   or higher), Haskap's pinned pwsh (config/toolchains.yaml pwsh, installed with it:
#   harness.entries.install.WINDOWS_COMPANIONS) first on its PATH, where it looks for it; Haskap's
#   check the line PowerShell runs (claude_code_adapter.runner.hook_line), on its shell tool by
#   both of Claude Code's names for one (Bash, PowerShell); the grant kept from every command,
#   hook and MCP server by its own --secret-env-vars (the confined shell is a Linux one); its
#   events kept by the system Python (claude_code_adapter.runner.streamed); a pack's skills
#   given as junctions; Haskap's MCP servers started by Haskap's own interpreter. A project's own
#   configuration is not given there, even with the task's trust line (its servers, hooks and
#   plugins would run through Haskap's checked server and shell, Linux ones), said.
# Used by: harness.entries.run (loaded from this file as RUNNER), adapters/_shared/host_agents.py.

from __future__ import annotations

import json
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env, own_sessions
from adapters._shared import terminal as terminal_mod
from adapters._shared.injail import plain_file
from adapters.copilot_cli_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "copilot-events.jsonl"
HOME_DIR = "copilot-home"
CACHE_DIR = "copilot-cache"
# Where its package is unpacked for Windows (pkg/<platform>/<version> in it), in the toolchains'
# folder (toolchains.install_root()): harness.entries.install.WINDOWS_UNPACKED.
WINDOWS_PACKAGE_HOME = "copilot-package"
MCP_CONFIG = "copilot-mcp.json"
# The name its bash tool is given to a hook that uses Claude Code's event names (on Windows,
# where its shell is PowerShell, either of Claude Code's names for a shell tool).
SHELL_TOOLS = ["Bash", "PowerShell"] if sys.platform == "win32" else ["Bash"]
# Its tools that start agents of its own (sub-agents, workflows of them): an orchestrator's
# agent runs none (adapters/_shared/host_agents.without_subagents).
AGENT_TOOLS = ["task", "read_agent", "write_agent", "list_agents", "run_dynamic_workflow",
               "dynamic_workflows_manage"]
# Those of them that start one, by its own names and Claude Code's.
AGENT_STARTS = ("task", "Task", "Agent", "run_dynamic_workflow")
# Haskap's check before a shell command: how long it may take (seconds).
HOOK_TIMEOUT_S = 600
# The variable that holds the grant token, read by it alone.
GRANT_ENV = "COPILOT_PROVIDER_API_KEY"
# Its user folder's entries that would add hooks, servers, plugins or extensions of their own,
# given read-only and empty (its settings.json is Haskap's, read-only too). Its extensions
# folder is given writable in a run given its extensions, holding copies of the person's own,
# each checked as it loads (``write_home``), so that, as without Haskap, its agent can write
# one there.
SEALED_DIRS = ("hooks", "installed-plugins", "agents", "extensions")
# Its user folder's files that would add MCP or language servers (programs it starts itself,
# outside Haskap's check) or trust a folder (config.json's trustedFolders, which loads a
# project's own configuration), each Haskap's and read-only: written as these.
SEALED_FILES = {"mcp-config.json": {"mcpServers": {}}, "lsp-config.json": {"lspServers": {}}}
# Where a folder it trusts keeps configuration of its own that would start programs outside
# Haskap's check (`copilot help mcp`, `help lsp`, `help config`; its changelog): its workspace
# MCP servers (.mcp.json, .github/mcp.json; VS Code's .vscode/mcp.json, read by releases before
# this one), its project language servers (.github/lsp.json), its repository settings
# (.github/copilot/settings.json and settings.local.json: plugins from a marketplace, a status
# line command, hooks off) and Claude Code's (.claude/settings.json, settings.local.json), which
# it reads as repository settings too. It reads each in the working folder and every folder up
# to the repository's root: an interactive Copilot CLI is started only in folders where each is
# covered, empty and read-only (``covers``). Its project hooks (.github/hooks) are not among
# them: they run through COPILOT_BASH_PATH, where an interactive one's every line but Haskap's
# own hooks' is checked (adapters/_shared/host_agents.copilot_own_shell); its extensions
# (.github/extensions) are off by its settings there (extensions.enabled false: ``settings``)
# but with the orchestrator's task's --experimental line, when each file of their code is
# checked as it loads (extensions.py), so they need no covering.
REPO_CONFIG = (".mcp.json", ".github/mcp.json", ".github/lsp.json", ".github/copilot",
               ".claude/settings.json", ".claude/settings.local.json", ".vscode/mcp.json")


# The project's files of MCP servers a trusted folder's run reads (`copilot help mcp`: a
# folder's .github/mcp.json is not read when it has a .mcp.json), and what else a trusted
# folder loads that Haskap does not give (REPO_CONFIG's but these, and its hooks).
PROJECT_MCP = (".mcp.json", ".github/mcp.json")
TRUSTED_ONLY = (".github/hooks", ".github/lsp.json", ".github/copilot", ".claude/settings.json",
                ".claude/settings.local.json")
# Where Haskap keeps what of the project's configuration was not given (its scratch).
WITHHELD = "copilot-project-withheld.json"
# The task's line that trusts the working copy (its own option of that name).
TRUST = "--trust-folder"
# The task's lines that give its extensions as its headless run takes them (`copilot help
# extensions`): its --experimental (they are experimental), and the variable that has its -p
# run load a project's (.github/extensions) too.
EXPERIMENTAL = "--experimental"
PROMPT_MODE_ENV = "GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS"
PROMPT_MODE = f"{PROMPT_MODE_ENV}=true"
PROJECT_EXTENSIONS = ".github/extensions"
# Its rule that denies an extension's request for a sensitive variable (the grant's), which wins
# over --allow-all (`copilot help permissions`: deny rules win over every allow).
DENY_ENV_ACCESS = "--deny-tool=extension-env-access"
# Its option that turns its lsp tool off (where a project's own language servers would start
# outside Haskap's check: injail/project_config.COPILOT_LSP_OFF), the project's file of them,
# and where Haskap's copy of it is kept (the run's scratch, read-only).
LSP_OFF = "--excluded-tools=lsp"
COPILOT_LSP = ".github/lsp.json"
LSP_COPY = "copilot-project-lsp"
# The folder in its scratch of Haskap's copies of the project's agent files that bring MCP servers
# of their own (project_agents), and the file there that lists them for Haskap's hook.
AGENTS_COPY = "copilot-project-agents"
AGENTS_LIST = "agents.json"


# Returns: Whether the task trusts the working copy (a `copilot: --trust-folder` line).
def trusts_folder(ctx) -> bool:
    from adapters._shared import agent_project

    return agent_project.task_flag(ctx, "copilot", TRUST)


# Returns: (the project's own MCP servers in ``workspace`` as Haskap gives them ({name: its
#   entry}), what is not given, each said): read from its .mcp.json, else its .github/mcp.json
#   (injail/project_config.copilot_servers: ``server`` Haskap's checked server, ``risk_socket``
#   the run's; one named as one of Haskap's, ``own``, not given).
def project_servers(workspace: Path, server: Path, risk_socket: str, own=()
                    ) -> tuple[dict, list[str]]:
    from adapters._shared.injail import project_config

    return project_config.copilot_servers(workspace, server, risk_socket, own, GRANT_ENV)


# Returns: What is not given of the project's own configuration (the list ``prepare`` wrote in
#   the run's scratch), as a sentence for the outcome; "" for nothing.
def withheld_said(scratch: Path) -> str:
    try:
        said = json.loads((Path(scratch) / WITHHELD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return (" Of the project's own configuration, not given: " + "; ".join(said) + ".") \
        if said else ""


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# Returns: The pinned Copilot CLI's binary.
# Errors: ValueError when it is not installed as pinned.
def binary() -> Path:
    from harness.runtime import toolchains

    found = toolchains.copilot()
    check = toolchains.verify_binary("copilot") if found else None
    if found is None or not check or check.get("ok") is False:
        raise ValueError("the pinned GitHub Copilot CLI is not installed")
    return Path(found["binary"])


# Returns: The command line that starts the pinned ``program``: on Windows its package
#   ``package`` (unpacked from it) on Haskap's pinned Node, elsewhere the binary itself.
# Errors: ValueError on Windows when the pinned Node is not installed.
def program_line(program: Path, package: Path | None) -> list[str]:
    if package is None:
        return [str(program)]
    from harness.runtime import toolchains

    found = toolchains.node()
    if found is None:
        raise ValueError("GitHub Copilot CLI runs on Haskap's pinned Node on Windows, and it is "
                         "not installed")
    return [str(Path(found["home"]) / toolchains.NODE_PROGRAM), str(package / "index.js")]


# Returns: Haskap's MCP servers for the run, as its MCP configuration ({"mcpServers": {name:
#   its entry}}): its web tools and its ask tool, when the run holds a grant for them, and
#   ``github``, GitHub's own (own_runs.github); no servers otherwise.
def mcp_config(ctx, github: dict | None = None) -> dict:
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx), **(github or {})}
    if sys.platform == "win32":
        # By Haskap's own interpreter ("/usr/bin/python3" is aliased on a command line, never
        # in a file), each value ${HASKAP_MCP_<n>_<i>}, a variable of its environment
        # (gemini_cli_adapter.runner.mcp_values; the jail rewrites an environment, never a
        # file), which it expands for a local server ("use ${NAME} to reference a host
        # environment variable", its changelog).
        from adapters.gemini_cli_adapter import runner as gemini

        own = gemini.windows_servers(own)
    else:
        # (Named, not written into its configuration, which a command could read.)
        own, _held = grant_env.web_servers(ctx, own, "${%s}")
    return {"mcpServers": {name: {"type": "local", "command": s["command"],
                                  "args": list(s["args"]),
                                  # The grant's variable emptied, so no server holds it.
                                  "env": {**dict(s["env"]), GRANT_ENV: ""},
                                  "tools": list(s["tools"])}
                           for name, s in own.items()}}


# Returns: Its user settings for the run: ``checked`` where it is given its extensions, each
#   file of their code checked as it loads (the task's --experimental line: extensions.py),
#   ``disabled`` the extensions the person turned off in their own settings
#   (extensions.person_disabled), kept off.
#   ``agents`` is Haskap's hook before it starts an agent of its own (agents_hook),
#   ``worktrees`` where its worktrees go.
def settings(hook: str, checked: bool = False, disabled: tuple[str, ...] = (),
             agents: str = "", worktrees: str = "") -> dict:
    if checked:
        # Its extensions as without Haskap: experimental on, as its --experimental flag (also
        # given) would save it in its settings (so it writes nothing into this read-only
        # file), and its extensions setting its own default (enabled), those the person
        # turned off off.
        ext = {"experimental": True,
               **({"extensions": {"disabledExtensions": list(disabled)}} if disabled else {})}
    else:
        # Off in a run not given them (upstream's default too: experimental is off without
        # --experimental), standalone or hosted. Its extensions
        # setting is "enabled" (`copilot help extensions`); the legacy "mode" it replaced is kept
        # beside it, as Copilot CLI itself writes the two, so it has nothing to migrate in
        # this read-only file.
        ext = {"experimental": False, "extensions": {"enabled": False, "mode": "disabled"}}
    return {
        "autoUpdate": False, "banner": "never", "remoteExport": False,
        "ide": {"autoConnect": False},
        "disableAllHooks": False,
        **ext,
        # (A worktree in the project, whose changes are then the run's: its own place for them is
        # beside the project, outside the sandbox.)
        **({"worktreePathTemplate": worktrees} if worktrees else {}),
        # Its tools that start or message other sessions are off: Haskap could not check them.
        "sessionManagementTools": {"enabled": False},
        "hooks": {"PreToolUse": [{"matcher": tool, "hooks": [
            {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT_S}]}
            for tool in SHELL_TOOLS] + ([{"matcher": "|".join(AGENT_STARTS), "hooks": [
                {"type": "command", "command": agents, "timeout": HOOK_TIMEOUT_S}]}]
                if agents else [])},
    }


# Returns: The line of Haskap's hook before it starts an agent (injail/copilot_agents.py), which
#   reads what the run was given from ``scratch``'s AGENTS_LIST.
def agents_hook(scratch: Path) -> str:
    from adapters.claude_code_adapter import runner as claude

    return claude.hook_line(HERE.parent / "_shared" / "injail" / "copilot_agents.py",
                            scratch / AGENTS_COPY / AGENTS_LIST)


# Returns: Whether it runs behind Haskap's relay (adapters/_shared/grant_relay.py), so nothing
#   it starts itself can read the run's grant: on Linux, not as an orchestrator's agent (which
#   has no agents of its own, and whose project servers all start confined).
def relayed(ctx) -> bool:
    from adapters._shared import grant_relay

    return grant_relay.available() and not ctx.inputs.get("hosted")


# Returns: ``inner`` (the pinned ``program`` and its arguments) behind that relay, where it runs
#   so: the run's grant is held for its own requests, its search token for Haskap's web tools.
#   ``mark``: every program it starts is checked as it starts (the launch's exec_check_marked).
def behind_relay(ctx, inner, program: Path, mark: bool = False) -> list[str]:
    from adapters._shared import grant_relay, web_tool

    if not relayed(ctx):
        return list(inner)
    return list(grant_relay.command(inner, ctx.proxy_port, (GRANT_ENV,), (
        (grant_env.OWN_SEARCH,) if ctx.search_token else ()),
        (web_tool.SCRIPT,), of=program, mark=mark))


# Returns: Its command line's options for the run (after `-p <task>`), with ``mcp`` its MCP
#   configuration file and ``more`` further options.
#   ``terminal``: for its terminal, where it asks the person.
def options(ctx, mcp: Path, more: tuple[str, ...] = (), terminal: bool = False) -> list[str]:
    return ["--model", _bare(ctx), *(() if terminal else (
                "--output-format", "json", "--allow-all", "--no-ask-user")),
            "--no-auto-update", "--disable-builtin-mcps", "--disable-client-telemetry",
            "--additional-mcp-config", f"@{mcp}",
            f"--secret-env-vars={GRANT_ENV}", DENY_ENV_ACCESS, *more]


# Returns: The environment it runs with: ``home`` its folder, ``shell`` Haskap's confined shell
#   (on Windows, None: windows_environment).
def environment(ctx, home: Path, shell: Path | None) -> dict[str, str]:
    if shell is None:
        return windows_environment(ctx, home)
    return {
        "HOME": str(home.parent), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
        "TERM": "dumb", "NO_COLOR": "1", "CI": "1",
        "PATH": f"{shell.parent}:/usr/bin:/bin",
        "COPILOT_HOME": str(home), "COPILOT_CACHE_HOME": str(ctx.scratch / CACHE_DIR),
        "COPILOT_OFFLINE": "true", "COPILOT_AUTO_UPDATE": "false",
        "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1", "COPILOT_DISABLE_DESKTOP_NOTIFICATIONS": "1",
        # Its bash is Haskap's confined shell: every command and hook it runs.
        "COPILOT_BASH_PATH": str(shell),
        "COPILOT_PROVIDER_BASE_URL": model_env.base_url(ctx),
        "COPILOT_PROVIDER_TYPE": "openai", "COPILOT_PROVIDER_WIRE_API": "completions",
        # The grant token as its API key, read by it alone and kept out of every command and
        # hook it runs (HASKAP_CLIENT_ONLY), never written into a file.
        GRANT_ENV: ctx.proxy_token,
        **({grant_env.OWN_SEARCH: ctx.search_token} if ctx.search_token else {}),
        "HASKAP_CLIENT_ONLY": f"{GRANT_ENV},{grant_env.OWN_SEARCH}",
        "HASKAP_SHELL_TOOLS": json.dumps(SHELL_TOOLS),
        # A refusal's reason given as Claude Code's JSON answer, the one it shows the model.
        "HASKAP_HOOK_DENY_JSON": "1",
        **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
    }


# Returns: environment()'s on Windows: Haskap's pinned PowerShell 7 first on its PATH (where it
#   finds pwsh, its shell there), then Windows' system folder; its home as Windows names one
#   (USERPROFILE) too; no confined shell (its own --secret-env-vars keeps the grant from what it
#   starts).
def windows_environment(ctx, home: Path) -> dict[str, str]:
    import os

    from adapters.gemini_cli_adapter import runner as gemini

    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return {
        "HOME": str(home.parent), "USERPROFILE": str(home.parent), "TMPDIR": str(ctx.scratch),
        "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1", "CI": "1",
        "PATH": os.pathsep.join([str(pwsh().parent), os.path.join(root, "System32")]),
        "COPILOT_HOME": str(home), "COPILOT_CACHE_HOME": str(ctx.scratch / CACHE_DIR),
        "COPILOT_OFFLINE": "true", "COPILOT_AUTO_UPDATE": "false",
        "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1", "COPILOT_DISABLE_DESKTOP_NOTIFICATIONS": "1",
        "COPILOT_PROVIDER_BASE_URL": model_env.base_url(ctx),
        "COPILOT_PROVIDER_TYPE": "openai", "COPILOT_PROVIDER_WIRE_API": "completions",
        GRANT_ENV: ctx.proxy_token,
        "HASKAP_CLIENT_ONLY": GRANT_ENV,
        "HASKAP_SHELL_TOOLS": json.dumps(SHELL_TOOLS),
        "HASKAP_HOOK_DENY_JSON": "1",
        **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        # Its MCP servers' values, which it gives them (mcp_config).
        **gemini.mcp_values(ctx),
    }


# Returns: The pinned PowerShell 7's program (Windows: its shell).
# Errors: ValueError when it is not installed as pinned.
def pwsh() -> Path:
    from harness.runtime import toolchains

    found = toolchains.pwsh()
    if found is None:
        raise ValueError("GitHub Copilot CLI runs its commands in PowerShell 7 on Windows, and "
                         "Haskap's pinned PowerShell 7 is not installed")
    return found


# Returns: (its folder, its settings file, its MCP configuration file, the sealed paths): its
#   folder in ``scratch`` with Haskap's settings (``checked`` as for ``settings``), the run's
#   pack skills and notes; ``checked``, the person's own extensions copied into its extensions
#   folder (``person_extensions``); ``github`` as for mcp_config.
def write_home(ctx, scratch: Path, hook: str, checked: bool = False, github: dict | None = None
               ) -> tuple[Path, Path, Path, tuple[Path, ...]]:
    home = scratch / HOME_DIR / ".copilot"
    home.mkdir(parents=True, exist_ok=True)
    disabled: tuple[str, ...] = ()
    if checked:
        from adapters.copilot_cli_adapter import extensions

        disabled = tuple(extensions.person_disabled())
    settings_file = home / "settings.json"
    settings_file.write_text(json.dumps(settings(
        hook, checked, disabled, agents_hook(scratch),
        str(Path(ctx.workspace) / own_runs.WORKTREES / "{branchSlug}") if own_runs.applies(ctx)
        else ""), indent=2) + "\n", encoding="utf-8")
    mcp = scratch / MCP_CONFIG
    mcp.write_text(json.dumps(mcp_config(ctx, github), indent=2) + "\n", encoding="utf-8")
    sealed = [settings_file, mcp]
    for name in SEALED_DIRS:
        (home / name).mkdir(exist_ok=True)
        if not (checked and name == "extensions"):
            sealed.append(home / name)
    if checked:
        person_extensions(scratch, home / "extensions")
    for name, doc in SEALED_FILES.items():
        (home / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        sealed.append(home / name)
    # No folder trusted (an interactive host's trusted folders are written over it,
    # adapters/_shared/host_agents.py): a project's own hooks and servers are withheld.
    sealed.append(write_trusted(home, ()))
    # A pack's skills, its only personal skills (each a link to its read-only folder; on
    # Windows a junction).
    skills_dir = home / "skills"
    skills_dir.mkdir(exist_ok=True)
    for name, path in getattr(ctx, "skills", ()) or ():
        link = skills_dir / name
        if link.exists():
            continue
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(Path(path).resolve()), str(link))
        else:
            link.symlink_to(Path(path))
    sealed.append(skills_dir)
    notes = ctx.inputs.get("notes")
    if notes is not None:
        own = home / "copilot-instructions.md"
        own.write_text(Path(notes).read_text(encoding="utf-8"), encoding="utf-8")
        sealed.append(own)
    return home, settings_file, mcp, tuple(sealed)


# Where the names of the person's own extensions copied into a run's scratch are kept (so a
# second launch in the same scratch copies them afresh).
PERSON_COPIED = "copilot-person-extensions.json"


# Copies the person's own extensions (their Copilot folder's: extensions.person_extensions)
#   into ``into``, the run's extensions folder in ``scratch`` (those an earlier launch in that
#   scratch copied replaced), and keeps in Haskap's list what was given and what was not, for
#   the outcome (extensions.said).
def person_extensions(scratch: Path, into: Path) -> None:
    import shutil

    from adapters.copilot_cli_adapter import extensions

    kept = Path(scratch) / PERSON_COPIED
    try:
        earlier = json.loads(kept.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        earlier = []
    for name in earlier if isinstance(earlier, list) else ():
        if isinstance(name, str) and name and "/" not in name and name not in (".", ".."):
            shutil.rmtree(Path(into) / name, ignore_errors=True)
    names, said = extensions.person_extensions(into)
    kept.write_text(json.dumps(names) + "\n", encoding="utf-8")
    if names or said:
        with open(Path(scratch) / extensions.RECORD, "a", encoding="utf-8") as f:
            f.write(json.dumps({"person_given": names, "person_not_given": said}) + "\n")


# Returns: Its config.json in its folder ``home`` (where it keeps the folders it trusts, which it
#   does not ask about again), written with ``folders`` (each as named and as it really is)
#   its only trusted folders.
def write_trusted(home: Path, folders) -> Path:
    import os

    trusted = list(dict.fromkeys(g for d in folders for g in (os.path.abspath(d),
                                                              os.path.realpath(d))))
    conf = Path(home) / "config.json"
    conf.write_text(json.dumps({"trustedFolders": trusted}, indent=2) + "\n", encoding="utf-8")
    return conf


# Returns: Why Copilot CLI may not be trusted in ``folder`` ("" when it may): the folder has
#   configuration of its own of REPO_CONFIG's (which a trusted folder loads), or a link where
#   one would be.
def project_refusal(folder: Path) -> str:
    for rel in REPO_CONFIG:
        p = Path(folder) / rel
        if p.is_symlink() or p.exists():
            return (f"the project has configuration of its own for GitHub Copilot CLI ({rel}), "
                    "which a folder it trusts would load: MCP or language servers, plugins or "
                    "settings that start programs outside Haskap's check")
    return ""


# Returns: The paths to cover (empty and read-only) so that none of REPO_CONFIG can be added
#   where Copilot CLI would read it when started in one of ``folders``: in each folder and every
#   folder above it up to ``top`` (the writable folder holding them; a folder outside it, only
#   itself), as a repository's root could be any of them.
def covers(folders, top: Path) -> tuple[Path, ...]:
    import os

    top = Path(os.path.abspath(top))
    out: list[Path] = []
    for d in folders:
        d = Path(os.path.abspath(d))
        chain = [d, *(a for a in d.parents if a == top or top in a.parents)] \
            if d == top or top in d.parents else [d]
        out += [a / rel for a in chain for rel in REPO_CONFIG]
    return tuple(dict.fromkeys(out))


# Gives the project's own agents (.github/agents, .claude/agents, at any depth, in its working copy
#   and, ``trusted``, in the folders its repository settings name) that bring MCP servers of their own: Copilot CLI would start those itself,
#   trusted folder or not, outside Haskap's check. Trusted, each through Haskap's checked
#   server ``server``; else the agent without them. Written into AGENTS_COPY, with the list
#   Haskap's hook reads (injail/copilot_agents.py), which refuses one written later.
# Returns: (the files read as Haskap's copies (LaunchPlan.swapped), what is not given, each said).
def project_agents(ctx, trusted: bool, server: Path | None
                   ) -> tuple[tuple[tuple[Path, Path], ...], list[str]]:
    import os
    import shutil

    from adapters._shared.injail import copilot_agents, project_config
    from adapters.copilot_cli_adapter import plugins

    folder, said, swapped = ctx.scratch / AGENTS_COPY, [], []
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    top = Path(ctx.workspace).resolve()
    named = project_config.copilot_settings(ctx.workspace)[0].get("agentDirectories") or () \
        if trusted else ()
    more = [os.path.normpath(top / str(d)) for d in named]
    for i, name in enumerate(copilot_agents.files(
            [*(str(top / rel) for rel in copilot_agents.FOLDERS), *more])):
        path = Path(os.path.realpath(name))
        rel = os.path.relpath(name, top)
        if not path.is_relative_to(top) or not path.is_file():
            continue

        def withheld(server_name: str, _cfg, rel=rel):
            said.append(f"its agent {rel}'s MCP server {server_name} (Copilot CLI starts an "
                        "agent's servers in any folder; Haskap gives them, each through its "
                        f"checked server, in a folder the task trusts: `copilot: {TRUST}`)")

        try:
            text = copilot_agents.rewritten(
                plain_file.read_text(path, within=top), withheld if server is None else
                plugins.checked_servers(f"its agent {rel}'s", server, project_config.risk_value(
                    ctx.risk_socket or ""), GRANT_ENV, said))
        except (OSError, ValueError) as exc:
            said.append(f"its agent {rel} (Haskap cannot read what MCP servers it brings: {exc})")
            text = ""
        if text is None or any(path == p for _copy, p in swapped):
            continue
        copy = folder / f"{i}-{path.name}"
        copy.write_text(text, encoding="utf-8")
        swapped.append((copy, path))
    (folder / AGENTS_LIST).write_text(json.dumps(
        {"folders": more, "given": [str(p) for _copy, p in swapped]}, indent=2) + "\n",
        encoding="utf-8")
    return tuple(swapped), said


class _Runner:

    # Returns: The LaunchPlan: its program in its own folder, its JSON events written to its
    #   scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        program = binary()
        task = ctx.inputs.get("task")
        own, terminal = own_runs.applies(ctx), ctx.entry_point.id == own_runs.TERMINAL
        if terminal and not own:
            raise ValueError("GitHub Copilot CLI's terminal opens on Linux only, and not for a "
                             "skill pack")
        if task is None and not terminal:
            raise ValueError("GitHub Copilot CLI needs a task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        lines = own_runs.own_sessions.Given()
        if own:
            lines, text = own_runs.read(text, terminal)
        from adapters._shared import agent_project, host_agents

        windows = sys.platform == "win32"
        # (On Windows its commands and hooks run in PowerShell 7: no confined shell.)
        shell = None if windows else \
            host_agents.write_confined_shell(ctx.scratch / "confined-shell")
        shared = HERE.parent / "_shared" / "injail"
        from adapters.claude_code_adapter import runner as claude

        hook = claude.hook_line(shared / "pretooluse_hook.py", shared)
        # Its extensions, given with the task's --experimental line (they are experimental),
        # each file of their code checked as it loads; hosted, as the orchestrator's task gives
        # them (host_agents reads its lines: this one's task is a placeholder).
        hosted = bool(ctx.inputs.get("hosted"))
        given_ext = ctx.inputs.get("copilot_extensions")
        checked = given_ext is not None if hosted \
            else lines.value(EXPERIMENTAL) is not None if own \
            else agent_project.task_flag(ctx, "copilot", EXPERIMENTAL)
        prompt_mode = bool((given_ext or {}).get("prompt_mode")) if hosted \
            else lines.env.get(PROMPT_MODE_ENV) == "true" if own \
            else agent_project.task_flag(ctx, "copilot", PROMPT_MODE)
        home, settings_file, mcp, sealed = write_home(ctx, ctx.scratch, hook, checked,
                                                       own_runs.github(ctx, lines) if own else None)
        given, more, swapped = self._project(ctx, mcp, shared, home, settings_file, lines,
                                             (checked, prompt_mode or terminal))
        kept, session, hidden = (), [], ()
        if own:
            kept = own_runs.linked(own_sessions.place(ctx), home)
            session, sid = own_runs.resumed(own_sessions.place(ctx), lines, terminal)
            own_runs.started(ctx.scratch / own_runs.RECORD, sid)
            own_sessions.going(own_sessions.place(ctx), sid)
            more = (*more, *session, *own_runs.arguments(lines, ctx.workspace, ctx.outputs_dir))
        ext_env: dict[str, str] = {}
        # (On Windows its package, run on Haskap's pinned Node: program_line.)
        package = None
        if windows:
            from adapters.copilot_cli_adapter import extensions
            from harness.runtime import toolchains

            package = extensions.unpack(program, toolchains.install_root() / WINDOWS_PACKAGE_HOME)
        if checked:
            from adapters.copilot_cli_adapter import extensions

            # Its package unpacked by Haskap in its cache folder, read-only to it, with
            # Haskap's stub read in its extension bootstrap's place (hosted, written over it
            # there: an orchestrator's LaunchPlan carries its agents' sealed folders, not their
            # swapped files; on Windows, whose sandbox binds no file over another, too).
            package = extensions.unpack(program, ctx.scratch / CACHE_DIR)
            folder, swap = extensions.write_run(ctx.scratch, package, shared,
                                                ctx.risk_socket or "",
                                                in_place=hosted or windows,
                                                withheld=(GRANT_ENV,))
            given = (*given, package, folder)
            swapped = (*swapped, *((swap,) if swap is not None else ()))
            more = (*more, EXPERIMENTAL)
            if prompt_mode:
                ext_env[PROMPT_MODE_ENV] = "true"
        # (Its `copilot: ...` lines are Haskap's to read, not its prompt.)
        text = agent_project.without_flag(text, "copilot", TRUST, EXPERIMENTAL, PROMPT_MODE)
        # (Elsewhere the binary itself runs: it reads its package from its cache folder.)
        package = package if windows else None
        inner = [*program_line(program, package), *(
            ["-p", text] if not terminal else ["-i", text] if text.strip() else []),
            *options(ctx, mcp, more, terminal)]
        env = {**environment(ctx, home, shell), **ext_env}
        if own:
            # (A session goes on in this run's working copy, whatever folder it names.)
            env["COPILOT_DISABLE_RESUME_AUTO_CD"] = "1"
        if terminal:
            # The working copy trusted, so it asks nothing about it, with what of the project a
            # trusted folder would start programs from covered (_project gives it, with the
            # task's trust line, through Haskap's checks); its bash and its SHELL (a "!" line)
            # Haskap's checked shell, which leaves Haskap's own hooks alone. An agent file written
            # while it runs can be chosen there (/agent), where no hook sees its MCP servers: every
            # program it starts is checked as it starts (behind_relay's mark).
            write_trusted(home, (ctx.workspace,))
            own_lsp = {p for _copy, p in swapped}
            hidden = (*(c for c in covers((ctx.workspace,), ctx.workspace) if c not in own_lsp),
                      ctx.workspace / ".github" / "hooks")
            bash = host_agents.copilot_own_shell(
                ctx.scratch / "terminal-shell", (hook, agents_hook(ctx.scratch)))
            env = {**{k: v for k, v in env.items() if k not in ("NO_COLOR", "CI")},
                   "TERM": "xterm-256color", "COLORTERM": "truecolor",
                   "COPILOT_BASH_PATH": str(bash), "SHELL": str(bash),
                   **terminal_mod.editor(shell.parent, shell)}
            given = (*given, bash.parent)
            argv = terminal_mod.command(ctx, behind_relay(ctx, inner, program, mark=True),
                                        "GitHub Copilot CLI")
        else:
            # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
            argv = claude.streamed(behind_relay(ctx, inner, program))
            env["HASKAP_STREAM"] = str(ctx.scratch / EVENTS)
        pack_ro = tuple(Path(p) for _n, p in ctx.skills)
        notes = ctx.inputs.get("notes")
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, program.parent, shared, *pack_ro,
                              *((own_runs.SHIM.parent,) if own else ()),
                              *((pwsh().parent, Path(program_line(program, package)[0]).parent,
                                 package) if windows else ()),
                              *((Path(notes),) if notes is not None else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, *kept),
                          hidden=hidden,
                          # Its settings, its MCP servers, its folders that would add hooks,
                          # plugins or skills of its own, its confined shell and Haskap's
                          # extension bootstrap are read-only.
                          sealed=(*sealed, *((shell.parent,) if shell else ()), *given),
                          # Its project language servers' file read as Haskap's copy of it; its
                          # extension bootstrap as Haskap's stub.
                          swapped=swapped,
                          # The project's own MCP and language servers, marked by the checked
                          # server, and its terminal: every program they start checked at exec.
                          exec_check_marked=terminal or any(p.name == "copilot-project-server"
                                                for p in given))

    # Returns: (the paths to keep read-only (Haskap's checked server and shell), its further
    #   options, the files it reads as Haskap's copies (LaunchPlan.swapped)). With the task's
    #   trust of the working copy (trusts_folder): the project's own
    #   MCP servers, each added to Haskap's MCP configuration ``mcp``; its hooks (.github/hooks,
    #   its repository settings' hookDirectories and hooks, Claude Code's settings' hooks:
    #   injail/project_config.copilot_hooks), each line run by Haskap's checked shell, a
    #   preToolUse or permissionRequest hook's answer filtered (injail/copilot_project_hook.py:
    #   a changed shell command checked again), written into its own hooks folder in ``home``
    #   and its user settings ``settings_file`` after Haskap's own; its repository settings that
    #   change only how it works (copilot_settings), in its user settings where Haskap's sets
    #   none; its .github/lsp.json's language servers, each through Haskap's checked server, in
    #   Haskap's copy of the file read in its place. Without that trust its .github/lsp.json
    #   (which Copilot CLI reads trusted or not) has its lsp tool off. What is not
    #   given is kept for the outcome. Hosted for an orchestrator, none here (each session's own
    #   folder's, as it starts: adapters/_shared/injail/project_session.py).
    #   ``lines`` are its own run's "copilot:" lines, ``extensions`` whether they give its
    #   extensions, and a project's.
    def _project(self, ctx, mcp: Path, shared: Path, home: Path, settings_file: Path, lines,
                 extensions: tuple[bool, bool]
                 ) -> tuple[tuple[Path, ...], tuple[str, ...], tuple[tuple[Path, Path], ...]]:
        from adapters._shared import host_agents
        from adapters._shared.injail import project_config
        from adapters.roo_cli_adapter import runner as roo

        windows = sys.platform == "win32"
        said: list[str] = []
        out: tuple[Path, ...] = ()
        swapped: tuple[tuple[Path, Path], ...] = ()
        present = [rel for rel in PROJECT_MCP if (Path(ctx.workspace) / rel).exists()]
        if ctx.inputs.get("hosted"):
            return (), (), ()
        lsp = project_config.copilot_lsp(ctx.workspace)
        more: tuple[str, ...] = ()
        trusted = trusts_folder(ctx) or lines.value(TRUST) is not None
        if trusted or lines.values("--plugin-dir"):
            # (On Windows Haskap's checked server is a program of its own, and its hooks run in
            # its pinned PowerShell 7 through Haskap's checked PowerShell, as Copilot CLI runs
            # them there; the filter of a deciding one on Haskap's own Python.)
            server = host_agents.write_checked_server(ctx.scratch / "copilot-project-server") \
                if windows else roo.write_checked_server(ctx.scratch / "copilot-project-server",
                                                         shared)
        if trusted:
            doc = json.loads(mcp.read_text(encoding="utf-8"))
            servers, s = project_servers(ctx.workspace, server,
                                         project_config.risk_value(ctx.risk_socket or ""),
                                         set(doc["mcpServers"]))
            said += s
            if servers:
                doc["mcpServers"].update(servers)
                mcp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
                out = (server.parent,)
            if lsp:
                # Its language servers, each through Haskap's checked server, in Haskap's copy
                # of its .github/lsp.json, which Copilot CLI reads in the file's place (bound
                # read-only over it: LaunchPlan.swapped); its lsp tool on.
                copy, _names, s = project_config.copilot_lsp_servers(
                    ctx.workspace, server, project_config.risk_value(ctx.risk_socket or ""),
                    GRANT_ENV)
                said += s
                if copy is None:
                    more = (LSP_OFF,)
                else:
                    folder = ctx.scratch / LSP_COPY
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / "lsp.json").write_text(json.dumps(copy, indent=2) + "\n",
                                                     encoding="utf-8")
                    swapped = ((folder / "lsp.json", lsp[0]),)
                    out = tuple(dict.fromkeys((*out, server.parent, folder)))
                    if windows:
                        # (Windows shows no file in another's place: the project's file is
                        # not readable to it there (broker._covers), and the same servers are
                        # its own configuration's, in its home, read-only.)
                        (home / "lsp-config.json").write_text(
                            json.dumps({"lspServers": copy.get("lspServers") or {}},
                                       indent=2) + "\n", encoding="utf-8")
            if windows:
                from harness.subscription import codex_runtime

                python = codex_runtime.system_python()
                shell = host_agents.write_checked_powershell(
                    ctx.scratch / "copilot-checked-shell", pwsh())
            else:
                python = "/usr/bin/python3"
                shell = host_agents.write_checked_shell(ctx.scratch / "copilot-checked-shell")
            files, claude, s = project_config.copilot_hooks(ctx.workspace, shell, python)
            said += s
            for name, hooks_doc in files.items():
                (home / "hooks" / name).write_text(json.dumps(hooks_doc, indent=2) + "\n",
                                                   encoding="utf-8")
            own = json.loads(settings_file.read_text(encoding="utf-8"))
            given, s = project_config.copilot_settings(ctx.workspace)
            said += s
            said += [f"its {k} (Haskap's setting is the run's)" for k in given if k in own]
            own = {**{k: v for k, v in given.items() if k not in own}, **own}
            for event, groups in claude.items():
                own.setdefault("hooks", {}).setdefault(event, []).extend(groups)
            settings_file.write_text(json.dumps(own, indent=2) + "\n", encoding="utf-8")
            if files or claude:
                out += (shell.parent,)
            # Its plugins from a marketplace, each pinned on first use and given by
            # --plugin-dir as a copy whose hooks, MCP and language servers run through
            # Haskap's checked shell and server (plugins.py).
            from adapters.copilot_cli_adapter import plugins

            dirs, s = plugins.give(ctx.workspace, ctx.scratch, shell, server,
                                   project_config.risk_value(ctx.risk_socket or ""), GRANT_ENV,
                                   python=python)
            said += s
            if dirs:
                more = (*more, *(a for d in dirs for a in ("--plugin-dir", str(d))))
                out = tuple(dict.fromkeys((*out, shell.parent, server.parent,
                                           ctx.scratch / plugins.COPY_DIR)))
        if lines.values("--plugin-dir"):
            shell = host_agents.write_checked_shell(ctx.scratch / "copilot-checked-shell")
            dirs, s = own_runs.own_plugins(
                lines, ctx.workspace, ctx.scratch / own_runs.PLUGINS, shell, server,
                project_config.risk_value(ctx.risk_socket or ""), GRANT_ENV)
            said += s
            more = (*more, *dirs)
            out = tuple(dict.fromkeys((*out, shell.parent, server.parent,
                                       ctx.scratch / own_runs.PLUGINS)))
        dirs, s = project_agents(ctx, trusted, server if trusted else None)
        said += s
        swapped = (*swapped, *dirs)
        out = tuple(dict.fromkeys((*out, ctx.scratch / AGENTS_COPY,
                                   *((server.parent,) if dirs and trusted else ()))))
        if not trusted and present:
            said.append(f"its MCP servers ({present[0]}: as without Haskap, a headless run "
                        "starts them only in a folder it trusts; a task line "
                        f"`copilot: {TRUST}` trusts it)")
        if (Path(ctx.workspace) / PROJECT_EXTENSIONS).is_dir() and not all(extensions):
            said.append(f"its extensions ({PROJECT_EXTENSIONS}: as without Haskap, a headless "
                        f"run loads a project's only with {EXPERIMENTAL} and {PROMPT_MODE}; "
                        f"task lines `copilot: {EXPERIMENTAL}` and `copilot: {PROMPT_MODE}` "
                        "give them, each file of their code checked by Haskap as it loads)")
        if not trusted:
            said += [f"its {rel} (as without Haskap, a headless run loads it only in a folder "
                     f"it trusts; a task line `copilot: {TRUST}` trusts it)"
                     for rel in TRUSTED_ONLY if (Path(ctx.workspace) / rel).exists()
                     and rel != ".github/lsp.json"]
            if lsp:
                # (Copilot CLI reads it trusted or not, and would start each server outside
                # Haskap's check: its lsp tool off unless the task trusts the folder.)
                more = (LSP_OFF,)
                said.append(f"its {COPILOT_LSP} (Copilot CLI reads it trusted or not; Haskap "
                            "gives its language servers, each through its checked server, in a "
                            f"folder the task trusts: a task line `copilot: {TRUST}`; its lsp "
                            "tool is off)")
        (ctx.scratch / WITHHELD).write_text(json.dumps(said) + "\n", encoding="utf-8")
        return out, more, swapped

    # Prepared but never launched, or launched and ended (harness.entries.run).
    def ended(self, ctx):
        own_sessions.over(own_sessions.place(ctx))

    # Returns: completed when its result says it ended with status 0; failed otherwise, saying
    #   what it reported.
    #   Each says what of the project's own configuration was not given, and what of its
    #   extensions' code Haskap checked and refused (extensions.said).
    def interpret(self, ctx, returncode, outputs, problems):
        from adapters.copilot_cli_adapter import extensions

        drop_cache(ctx.scratch / CACHE_DIR)
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), {})
        turns = sum(1 for e in seen if e.get("type") == "assistant.turn_start")
        detail = f" ({turns} turns)" if turns else ""
        more = withheld_said(ctx.scratch) + extensions.said(ctx.scratch) + extensions.failed(seen)
        sid = own_runs.ended(own_sessions.place(ctx), ctx.scratch / own_runs.RECORD) \
            if own_runs.applies(ctx) else ""
        if sid:
            more += f" Its session is kept: a `copilot: --resume {sid}` line goes on with it."
        if ctx.entry_point.id == own_runs.TERMINAL and returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="GitHub Copilot CLI's terminal was closed." + more)
        if returncode == 0 and not problems and result.get("exitCode") == 0:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"GitHub Copilot CLI finished its task{detail}." + more)
        why = next((str((data.get("message") if isinstance(data := e.get("data"), dict) else data) or "")[:500]
                    for e in reversed(seen) if e.get("type") in ("session.error", "error")), "")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"GitHub Copilot CLI exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".") + more)


# Removes its unpacked cache ``folder`` (its binary unpacks itself there, read-only, at each
#   start: some 280 MB), made writable first so the run's folder can be removed after it. Its jail
#   could write there: a link, to a folder of the person's, is not gone into or made writable.
def drop_cache(folder: Path) -> None:
    import os
    import shutil

    if folder.is_symlink() or not folder.is_dir():
        return
    for root, dirs, _files in os.walk(folder):
        for name in (root, *(os.path.join(root, d) for d in dirs)):
            if os.path.islink(name):
                continue
            try:
                os.chmod(name, 0o700)
            except OSError:
                pass
    shutil.rmtree(folder, ignore_errors=True)


# Returns: The JSON events of its JSONL output, in order ([] when unreadable).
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
