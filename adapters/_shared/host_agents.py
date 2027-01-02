# adapters/_shared/host_agents.py
# Purpose: Gives an orchestrator entry (one that starts coding agents as its own
#   sub-processes, such as Bernstein or Gas City) Haskap's host agents, Claude Code and Codex,
#   with exactly the controls each has when it runs as an entry of its own. The orchestrator
#   runs its agents by command name ("claude", "codex") from its PATH, as each project
#   documents; the first folder on that PATH holds one small wrapper per host, written for
#   this run, that starts the host's pinned binary with:
#   * the environment and the flags the host's own adapter gives it (its runner's
#     ``prepare``, called here for the same connection, model and grant): its model through
#     Haskap's proxy on the run's grant token, or on the Claude plan its own sign-in through
#     the allow-list gate; nothing of the person's own settings, MCP servers or skills; its
#     own web search and fetch off, Haskap's in their place when the orchestrator's run holds a
#     grant for them (web_tool.py: the grant from the orchestrator's environment,
#     HOST_SEARCH_ENV, never in a file); and every shell command checked by Haskap's PreToolUse hook,
#     whose risk socket the wrapper names whatever environment the orchestrator passes on;
#     neither its own grant token nor the orchestrator's (which reaches it in the environment
#     the orchestrator passes on) in any command it runs (without_grant_in_commands);
#     but none of the host's own sub-agents (without_subagents): the orchestrator is what runs
#     agents, each held to its own turn limit or meter (Claude Code's own team only where the
#     orchestrator's own option asks for one: with_team); the grant token itself read from the
#     orchestrator's environment (HOST_GRANT_ENV), or where the orchestrator gave its agent a
#     filtered environment of its own (Bernstein's), from the orchestrator's own process
#     (injail/host_grant.py);
#   * then the orchestrator's own arguments (its prompt, model, output format...), unchanged.
#   What an orchestrator runs itself on its agents' work (a test command, its git) goes
#   through Haskap's tool shell, without its grant (orchestrator_commands_env).
#   The flags each host's adapter decides per run (its prompt, model, output file, turn
#   limit, permission mode) are the orchestrator's to give and are left out.
#   An orchestrator's own arguments come after these flags, so one that names a flag again
#   (Ralph Orchestrator's `--setting-sources user,project,local`) would override it: its
#   adapter gives such flags again after the orchestrator's, by the orchestrator's documented
#   configuration (adapters/ralph_orchestrator_adapter/runner.py, ``backend``).
#   Two per-orchestrator options, given by the orchestrator's ADAPTER (never by the
#   orchestrator, whose arguments only reach the agent through the wrapper):
#   * ``interactive``: the orchestrator also runs its agent as an interactive session (Gas
#     Town drives each of its agents in a tmux pane); such a session gets exactly the
#     flags and environment of a headless one, and the agent's maintenance subcommands
#     (update, mcp, config, login...) are refused. For Codex, the interactive terminal (its
#     TUI) is offered only in a jail whose login shell is Haskap's checked shell
#     (``Hosted.login_shell``, which the orchestrator's adapter gives as its LaunchPlan's
#     ``login_shell``): the TUI's "!command" escape runs a command with no hook, through
#     that login shell, so there every command line is checked before it runs
#     (injail/checked_shell.py). Its wrapper starts the TUI only when the jail's
#     /etc/passwd names that shell, and with what `codex exec`'s exec-only controls do
#     made another way: its configuration file read-only (only the folders it works in,
#     trusted, so it asks nothing) and its rules folder empty and read-only, each folder it
#     works in without a .codex of its own (so trust loads nothing), its shell snapshot off.
#     For GitHub Copilot CLI, the terminal is offered only in ``workdirs``, each trusted in its
#     read-only config.json (so it asks nothing), with what a trusted folder would load that
#     starts programs outside the check (workspace MCP and language servers, repository
#     settings: copilot_cli_adapter REPO_CONFIG) covered there and in every folder above it in
#     the run's scratch; its bash (COPILOT_BASH_PATH) and SHELL are Haskap's checked shell,
#     so every command line it runs (its tool's, a project's hooks', its "!" lines) is checked
#     when it runs, but its own user hooks' (Haskap's check, an orchestrator's from its pinned
#     source: copilot_terminal_shell), which run confined; its extensions, with the task's
#     `copilot: --experimental` line, load in those trusted folders, each launch approved by
#     the --allow-all every session has, as upstream's terminal loads them once the folder is
#     trusted and the launch approved (`copilot help extensions`), every file of their code
#     checked as it loads (its adapter's extensions.py; a headless session's as its -p run
#     takes them: _copilot_extensions). For Kimi CLI, the terminal's shell
#     mode (which has no hook) has each line sent through the checked shell by its grant guard
#     (injail/grant_run.py --checked-shell), its hooks (Haskap's alone) left to /bin/sh. In
#     every interactive session whose adapter sets its PATH, the orchestrator's own PATH (its
#     programs: Gas City's gc and beads) follows the adapter's, less this wrappers' folder;
#   * ``workdirs``: the folders of its own the orchestrator starts Codex in (Bernstein's
#     attempt worktrees, Ralph's review folder), beside the working copy. Codex reads the
#     repository skills of the folder it works in (adapters/codex_adapter/runner.py,
#     repo_skill_folders), so those of each are covered as in a run of Codex itself
#     (``hidden``, which the orchestrator's adapter adds to its own LaunchPlan with
#     ``sealed``), and the wrapper starts `codex exec` only in one of them: in any other
#     folder it refuses, naming why;
#   * ``own_jail``: the agent runs in a jail of its own, with only its own connection's
#     grant and way out (a run with two connections: harness.entries.agent_jails); its
#     wrapper in the orchestrator's jail holds neither and only relays the orchestrator's
#     arguments to Haskap, which checks them as the wrapper below would and starts it there;
#     ``agent_jail`` gives the jail the orchestrator's adapter adds to its LaunchPlan;
#   * ``hooks``: Claude Code hooks the orchestrator's own workflow needs (a hook that
#     loads its role's context at session start), merged into the one --settings the wrapper
#     passes, after Haskap's own. Only events whose hooks add context or record are
#     allowed (EXTRA_HOOK_EVENTS): never PreToolUse or a permission request, so no added
#     hook can allow a tool or a command Haskap's controls refuse. Gemini CLI's, GitHub
#     Copilot CLI's and Kimi CLI's in their own forms, into their adapters' settings, the
#     same way (GEMINI_, COPILOT_, KIMI_EXTRA_HOOK_EVENTS);
#   * ``permissions``, ``settings``, ``project_mcp``: an orchestrator's own Claude settings
#     (Gas City's city-wide .claude/settings.json) for Claude Code, given only through
#     Haskap's controls: deny and ask rules after Haskap's, allow rules only where they allow
#     nothing Haskap's controls do not already (claude_allow_rules); its other settings under
#     Haskap's own (with_settings: how a session looks and talks as they are, a command
#     setting's command by Haskap's checked shell, its env but what would change Haskap's
#     controls or what a command runs; never its model, plugins, sign-in or sandbox settings,
#     nor one that turns hooks off); and the MCP servers of each session's folder (.mcp.json,
#     approved as those settings approve them) read at its start by injail/claude_project_mcp.py,
#     each started by Haskap's checked server (checked, confined, without the grant, every
#     program it starts checked at exec) or reached on this computer only. What is not given is
#     in Hosted.withheld, for the person;
#   * ``project_commands``: the folder of the commands the orchestrator wrote for a headless pi,
#     Kimi CLI, OpenCode or goose (spec-kit's), given to it as its own (PROJECT_COMMANDS): pi's
#     prompt templates, Kimi CLI's skills folder, OpenCode's commands (its pinned `run` no
#     longer takes --command: its wrapper fills the command in as OpenCode does and gives it
#     as the message, each shell interpolation through Haskap's checked shell) and goose's
#     recipes (checked first: only goose's built-in extensions). goose runs in the
#     orchestrator's jail when every program that jail starts is checked at exec
#     (exec_checked), as in its own.
#   On Windows (sys.platform == "win32"), where a program found by name must be an .exe, each
#   wrapper is this same sh text, run by the pinned BusyBox's sh through a program beside it,
#   <command>.exe, made from distlib's pinned launcher (harness/platform/windows/windows_launcher.py:
#   write_command), which an orchestrator finds on its PATH as it finds any program; the
#   jail's system Python (/usr/bin/python3) named by the path of Haskap's own interpreter,
#   which is the Windows jail's trusted one, and each folder check made on the path as BusyBox
#   gives it (forward slashes).
# Used by: adapters/bernstein_adapter/runner.py, adapters/gascity_adapter/runner.py,
#   adapters/ralph_orchestrator_adapter/runner.py; tests/entries/test_bernstein_adapter.py
#   and tests/entries/test_ralph_orchestrator_adapter.py check the wrappers carry each host
#   adapter's controls.

from __future__ import annotations

import dataclasses
import json
import os
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Where Haskap's socket for the Claude plan's sign-in is in an orchestrator's jail
# (harness.entries.signin_hold.SOCKET_INSIDE).
SIGNIN_SOCKET = "/run/haskap-signin.sock"
# The variable naming it where it is elsewhere (harness.entries.signin_hold.SOCKET_ENV).
SIGNIN_SOCKET_ENV = "HASKAP_SIGNIN_SOCKET"
# The command name each host agent is run by.
COMMANDS = {"claude-code": "claude", "codex": "codex", "opencode": "opencode", "pi": "pi",
            "goose": "goose", "gemini-cli": "gemini", "qwen-code": "qwen", "aider": "aider",
            "copilot-cli": "copilot", "kimi-cli": "kimi", "roo-cli": "roo"}
# The hosts that run only in a jail of their own (own_jail): their commands are checked at
# exec by that jail's guard (their manifests' execve-audit), which an orchestrator's jail does
# not run.
OWN_JAIL_HOSTS = ("goose", "aider")
# The hosts given an orchestrator's project commands (``project_commands``), each by its own way
# of reading them: pi's prompt templates (--prompt-template: its adapter loads none of a
# project's), Kimi CLI's skills (extra_skill_dirs: spec-kit writes them where Kimi Code CLI,
# the archived Kimi CLI's successor, reads them, .kimi-code/skills, which the pinned Kimi CLI
# does not), OpenCode's commands (its adapter loads no project configuration, and the pinned
# OpenCode's run no longer takes --command: its wrapper runs the command as OpenCode runs one,
# PROJECT_COMMANDS_HELPER) and goose's recipes (--recipe, checked as its adapter checks a
# working copy's recipe).
PROJECT_COMMANDS = ("pi", "kimi-cli", "opencode", "goose")
# The hosts whose sessions are each given their own folder's project configuration by Haskap's
# session-start step (injail/project_session.py; Claude Code's is injail/claude_project_mcp.py),
# in the orchestrator's jail (an interactive Codex or GitHub Copilot CLI trusts its folders
# itself, with what they would load covered: only a folder of prepare's ``project_for``, read
# from Haskap's copy of it, ``project_from``).
SESSION_HOSTS = ("gemini-cli", "qwen-code", "copilot-cli", "pi", "codex", "opencode")
# The argument of a wrapper's command where injail/project_session.py puts what it gives.
PROJECT_SESSION_MARK = "--haskap-project-session"


# Returns: Whether every program ``ctx``'s orchestrator starts is checked at exec (its
#   manifest's execve-audit): a host of OWN_JAIL_HOSTS may then run in its jail.
def exec_checked(ctx) -> bool:
    return ctx.entry.manifest.controls.get("risky_commands") == "execve-audit"


# The plan whose own client each host is: on that plan it is the one that may be used.
PLAN_HOST = {"claude_sub": "claude-code", "chatgpt_sub": "codex"}

# Flags of each host's own adapter that are decided per run, and left to the orchestrator:
# those that take a value, and those that do not. Every other flag its adapter gives is kept.
_PER_RUN = {
    # Its permission mode and allowed tools are controls, not per-run: the wrapper keeps the
    # adapter's own (dontAsk, Haskap's tool list), and an orchestrator's are dropped
    # (_OVERRIDES), so a sub-agent never falls back to Claude Code's default mode.
    "claude-code": ({"-p", "--output-format", "--model", "--max-turns", "--plugin-dir"},
                    {"--verbose"}),
    "codex": ({"-m", "-C", "-o"}, {"--json"}),
    # OpenCode's controls are its configuration folder and environment (its plugin, its
    # permissions, its one provider), not its flags: only `run`'s own options are per run.
    "opencode": ({"--format", "--title", "--model", "-m", "--session", "-s", "--variant",
                  "--agent", "--file", "-f"}, set()),
    # pi's controls are its agent folder and environment (its one provider, its settings) and
    # its loading flags (Haskap's extension, nothing discovered): its mode, session and prompt
    # options are per run.
    "pi": ({"--mode", "--session", "--session-dir", "--append-system-prompt", "--thinking",
            "--name", "-n"}, {"-p", "--print", "--no-session"}),
    # goose's controls are its flags (its one built-in extension, no profile, its provider and
    # model) and environment; its prompt, output format and turn limit are per run.
    "goose": ({"--text", "-t", "--output-format", "--max-turns"}, {"--quiet", "-q"}),
    # Gemini CLI's controls are its user folder (Haskap's settings: its check, its servers)
    # and its flags (its approval mode, its model, its MCP allow-list): its prompt, output
    # format and session are per run.
    "gemini-cli": ({"-p", "--prompt", "--output-format", "-o", "--resume", "-r",
                    "--include-directories"}, {"--debug", "-d"}),
    # Qwen Code's controls are its system settings (Haskap's: its check, its approvals, its
    # servers) and its flags (its sign-in, its model, its MCP allow-list): its prompt, output,
    # session and limits are per run.
    "qwen-code": ({"-p", "--prompt", "--output-format", "-o", "--input-format", "--resume", "-r",
                   "--session-id", "--include-directories", "--add-dir", "--json-file",
                   "--json-schema", "--input-file", "--max-session-turns", "--max-wall-time",
                   "--max-tool-calls", "--system-prompt", "--append-system-prompt",
                   "--output-style"},
                  {"--debug", "-d", "--continue", "-c", "--fork-session",
                   "--include-partial-messages"}),
    # Aider's controls are its flags (its model by the proxy's route and Aider's own settings
    # for it, its history files, its update and analytics switches): its message is per run.
    "aider": ({"--message", "--msg", "-m", "--message-file", "-f"}, set()),
    # GitHub Copilot CLI's controls are its user folder (Haskap's settings: its check, its
    # hooks, plugins and agents folders empty), its environment (its offline mode, its one
    # provider) and its flags (its model, its MCP servers, its update, telemetry and GitHub
    # server switches): its prompt, output, session and limits are per run.
    "copilot-cli": ({"-p", "--prompt", "--output-format", "--resume", "-r", "--session-id",
                     "--name", "-n", "--reasoning-effort", "--max-ai-credits", "--share",
                     "--usage-output-file", "--max-autopilot-continues", "--mode"},
                    {"-s", "--silent", "--continue", "--autopilot", "--plan"}),
    # Kimi CLI's controls are its configuration file (Haskap's: its one provider and model,
    # its check, its telemetry off), its agent file (its web tools off), its MCP servers, its
    # afk mode and its grant guard (its program's first arguments): its prompt, print mode and
    # output are per run.
    "kimi-cli": ({"-p", "--prompt", "-c", "--command", "--output-format"}, {"--print"}),
    # Roo Code CLI's controls are its folder (Haskap's global state, secrets and MCP settings,
    # read-only: its telemetry off, its custom tools none), its environment (its one provider
    # at Haskap's proxy, its git through Haskap's tool shell) and its flags (its provider, its
    # model, Haskap's checked shell as its terminal shell): its prompt, print mode, output and
    # session are per run.
    "roo-cli": ({"--prompt-file", "--output-format", "--mode", "--session-id",
                 "--create-with-session-id", "-r", "--reasoning-effort",
                 "--consecutive-mistake-limit"},
                {"-p", "--print", "--exit-on-error", "--oneshot", "-c", "--continue", "-d",
                 "--debug"}),
}
# Claude Code's tools for its own sub-agents (Agent; Task in older versions).
AGENT_TOOLS = ("Agent", "Task")
# The tools a team of them works with (agent teams: their messages and their shared list of tasks).
TEAM_TOOLS = ("SendMessage", "TaskCreate", "TaskGet", "TaskList", "TaskUpdate", "TaskStop")
# The variable that turns its agent teams on (code.claude.com/docs/en/agent-teams).
TEAMS_ENV = "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"
# In its files of an orchestrator's run: the sessions that started agents (injail/team_call.py).
TEAM_RECORD = "team-sessions.txt"
# Flags of each host's adapter that take a value (to walk its arguments in pairs).
_VALUED = {
    "claude-code": {"-p", "--output-format", "--model", "--setting-sources", "--settings",
                    "--permission-mode", "--allowedTools", "--disallowedTools", "--max-turns",
                    "--plugin-dir"},
    "codex": {"--color", "-m", "-C", "-o", "-c"},
    "opencode": {"--format", "--title", "--model", "-m", "--session", "-s", "--variant",
                 "--agent", "--file", "-f", "--port", "--hostname", "--attach"},
    "pi": {"--mode", "--provider", "--model", "-e", "--extension", "--skill", "--session",
           "--session-dir", "--append-system-prompt", "--thinking", "--models", "--api-key",
           "--name", "-n", "--prompt-template", "--theme", "--tools", "-t", "--exclude-tools",
           "-xt", "--system-prompt", "--fork"},
    "goose": {"--text", "-t", "--output-format", "--max-turns", "--provider", "--model",
              "--with-builtin", "--with-extension", "--with-remote-extension",
              "--with-streamable-http-extension", "--recipe", "--instructions", "-i", "--params",
              "--system", "--name", "-n", "--path", "-p", "--sub-recipe"},
    "gemini-cli": {"-p", "--prompt", "--output-format", "-o", "--approval-mode", "-m",
                   "--model", "--allowed-mcp-server-names", "-e", "--extensions", "--resume",
                   "-r", "--include-directories", "-i", "--prompt-interactive", "-w",
                   "--worktree", "--allowed-tools", "--delete-session"},
    "aider": {"--model", "--openai-api-key", "--anthropic-api-key", "--openai-api-base",
              "--openai-api-type", "--openai-api-version", "--openai-api-deployment-id",
              "--openai-organization-id", "--set-env", "--api-key", "--list-models", "--models",
              "--model-settings-file", "--model-metadata-file", "--alias", "--reasoning-effort",
              "--thinking-tokens", "--timeout", "--edit-format", "--chat-mode", "--weak-model",
              "--editor-model", "--editor-edit-format", "--max-chat-history-tokens",
              "--cache-keepalive-pings", "--map-tokens", "--map-refresh",
              "--map-multiplier-no-files", "--input-history-file", "--chat-history-file",
              "--llm-history-file", "--code-theme", "--aiderignore", "--commit-prompt",
              "--lint-cmd", "--test-cmd", "--analytics-log", "--analytics-posthog-host",
              "--analytics-posthog-project-api-key", "--message", "--msg", "-m",
              "--message-file", "-f", "--apply", "--voice-format", "--voice-language",
              "--voice-input-device", "--file", "--read", "--chat-language",
              "--commit-language", "--load", "--encoding", "--line-endings", "-c", "--config",
              "--env-file", "--notifications-command", "--editor", "--shell-completions",
              "--haskap-options"},
    "qwen-code": {"-p", "--prompt", "-i", "--prompt-interactive", "-o", "--output-format",
                  "--input-format", "-m", "--model", "--approval-mode", "--auth-type",
                  "--allowed-mcp-server-names", "--disable-mcp-server", "--mcp-config",
                  "--allowed-tools", "--core-tools", "--exclude-tools", "-e", "--extensions",
                  "--include-directories", "--add-dir", "--openai-api-key", "--openai-base-url",
                  "--openai-logging-dir", "--resume", "-r", "--session-id", "--worktree",
                  "--json-fd", "--json-file", "--json-schema", "--input-file",
                  "--max-session-turns", "--max-wall-time", "--max-tool-calls",
                  "--max-subagent-depth", "--system-prompt", "--append-system-prompt",
                  "--output-style", "--advisor", "--workflow-mode", "--fallback-model",
                  "--sandbox-image", "--channel", "--proxy", "--telemetry-target",
                  "--telemetry-otlp-endpoint", "--telemetry-otlp-protocol",
                  "--telemetry-outfile", "--disabled-slash-commands"},
    "copilot-cli": {"-p", "--prompt", "-i", "--interactive", "--output-format", "--model",
                    "--additional-mcp-config", "--add-dir", "--agent", "--allow-tool",
                    "--deny-tool", "--allow-url", "--deny-url", "--available-tools",
                    "--excluded-tools", "--attachment", "--auto-tier", "--bash-env", "-C",
                    "--connect", "--context", "--disable-mcp-server", "--enable-mcp-server",
                    "--extension-sdk-path", "--log-dir", "--log-level", "--max-ai-credits",
                    "--max-autopilot-continues", "--mcp-github-auth", "--mode", "--mouse",
                    "--name", "-n", "--plugin-dir", "--reasoning-effort", "--resume", "-r",
                    "--secret-env-vars", "--session-id", "--share", "--stream",
                    "--usage-output-file", "--add-github-mcp-tool", "--add-github-mcp-toolset",
                    "--dynamic-retrieval", "--decision", "--choice"},
    "kimi-cli": {"-w", "--work-dir", "--add-dir", "--session", "--resume", "-S", "-r",
                 "--config", "--config-file", "--model", "-m", "-p", "--prompt", "--command",
                 "-c", "--input-format", "--output-format", "--agent", "--agent-file",
                 "--mcp-config-file", "--mcp-config", "--skills-dir", "--max-steps-per-turn",
                 "--max-retries-per-step", "--max-ralph-iterations"},
    "roo-cli": {"--prompt-file", "--create-with-session-id", "--session-id", "-w",
                "--workspace", "-e", "--extension", "-k", "--api-key", "--provider", "-m",
                "--model", "--mode", "--terminal-shell", "-r", "--reasoning-effort",
                "--consecutive-mistake-limit", "--output-format"},
}
# Variables of a host adapter's environment that belong to one run of it alone.
_PER_RUN_ENV = frozenset({"HASKAP_STREAM"})
# Variables of its environment that describe a terminal it does not have when headless: an
# interactive session keeps the terminal it was started in (a tmux pane's).
_TERMINAL_ENV = ("TERM", "NO_COLOR")
# Claude Code hook events an orchestrator's adapter may add hooks for: hooks of these events
# add context or record (and a Stop hook may ask the session to go on), but cannot allow a
# tool, a command or a permission. PreToolUse and PermissionRequest stay Haskap's alone.
EXTRA_HOOK_EVENTS = frozenset({"SessionStart", "SessionEnd", "UserPromptSubmit", "PreCompact",
                               "Stop", "SubagentStop", "PostToolUse", "PostToolUseFailure",
                               "Notification"})
# OpenCode's subcommands (any of them a word that is not the folder its terminal is given).
_OPENCODE_SUBCOMMANDS = ("acp", "mcp", "attach", "run", "generate", "debug", "auth", "agent",
                         "upgrade", "uninstall", "serve", "web", "models", "stats", "export",
                         "import", "github", "pr", "session", "plugin", "providers", "db")
# Claude Code's maintenance subcommands, refused in a session an orchestrator starts: none is
# a session, and some would change its installation or configuration.
_SUBCOMMANDS = ("mcp", "config", "doctor", "update", "upgrade", "install", "migrate-installer",
                "setup-token", "plugin", "plugins", "auth", "login", "logout")


# One host agent made ready for an orchestrator's run.
@dataclass(frozen=True)
class Hosted:
    host: str           # the host entry's id: "claude-code" or "codex"
    command: str        # the name the orchestrator runs it by
    binary: Path        # its pinned binary
    flags: tuple[str, ...]
    env: dict[str, str]
    bin_dir: Path       # the folder holding its wrapper, first on the orchestrator's PATH
    ro: tuple[Path, ...]
    rw: tuple[Path, ...]
    # What its binary is started with (_launch_prefix: on Windows, Codex's MCP servers'
    # program); () for none.
    prefix: tuple[str, ...] = ()
    # Its interactive sessions get the same controls as its headless ones (Claude Code).
    interactive: bool = False
    # Claude Code: the controls of a session its orchestrator starts with agent teams on
    # (with_team); () where a session has no helper agents of its own, whatever it is started with.
    team_flags: tuple[str, ...] = ()
    # Its sessions are kept (in the run's own files) though the orchestrator asks for none
    # (--no-session-persistence): Haskap's meter counts their requests from them.
    keep_sessions: bool = False
    # Folders its jail must cover and bind read-only (its own adapter's LaunchPlan.hidden
    # and .sealed, and for Codex each of ``workdirs``' repository skill folders): the
    # orchestrator's adapter adds them to its own LaunchPlan.
    hidden: tuple[Path, ...] = ()
    sealed: tuple[Path, ...] = ()
    # The only folders Codex is started in (the working copy and ``workdirs``); () for
    # Claude Code.
    workdirs: tuple[Path, ...] = ()
    # Folders outside the orchestrator's jail it may also be started in, under each of which
    # every call's skills are Haskap's checked ones: the /workspace of the containers the
    # orchestrator starts its agents in on Haskap's container daemon. Codex only.
    elsewhere: tuple[str, ...] = ()
    # It runs in a jail of its own (``own_jail``): its wrapper only relays to Haskap, and
    # ``ro``/``rw``/``hidden``/``sealed`` are its own jail's, never the orchestrator's.
    own_jail: bool = False
    # The run's model, pinned (Claude Code, ``pin_model``): every session gets
    # ``--model <it>`` as a control and an orchestrator's own --model is dropped, so no
    # session of the orchestrator can ask for another model (Gas City's cost tiers would).
    pin_model: str = ""
    # The folder (under each call's own folder) where the orchestrator writes the skills it
    # renders for its agents (AI-Scientist-v3's ".claude/skills"), or "": before each call
    # the wrapper has Haskap check and record them (harness.entries.rendered_skills, through
    # injail/skills_client.py) and offers only the checked copy, read-only, by --plugin-dir;
    # a skill Haskap refuses stops the call. Claude Code only.
    rendered_skills: str = ""
    # The folder (under each call's own folder) of the commands the orchestrator wrote for this
    # host and names by its own way of running one (spec-kit's .pi/prompts, .kimi-code/skills,
    # .opencode/commands, .goose/recipes), or "": they are given to the host as its own
    # commands, as it reads them without Haskap (PROJECT_COMMANDS), which its own adapter's
    # run would not load from a project (pi's prompt templates, Kimi CLI's skills in a folder
    # the pinned Kimi CLI does not read, OpenCode's commands, goose's recipes).
    project_commands: str = ""
    # The helper an OpenCode wrapper with project commands runs a command by (`opencode run
    # --command`, which the pinned OpenCode no longer takes: opencode_command_text), or None.
    command_helper: Path | None = None
    # For Codex in a jail of its own with rendered skills: the folder of the checked copies
    # (the orchestrator's LaunchPlan.offered_skills, sealed) and the launcher its jail starts
    # instead of Codex, which gives Codex only a checked copy of this call's as its home
    # (launcher_text); None otherwise.
    offered: Path | None = None
    launcher: Path | None = None
    # On the Claude plan in the orchestrator's jail: each Claude Code it starts first asks
    # Haskap for the plan's sign-in (injail/signin_hold.py, harness.entries.signin_hold), so
    # one Claude Code of the account at a time is where it may renew the stored sign-in.
    signin: bool = False
    # The names its adapter gives the run's model (its LaunchPlan.model_names: Gemini CLI's
    # "haskap-model" where the model's own name has a "/"), for the orchestrator's grant too.
    model_names: dict = field(default_factory=dict)
    # Whether its model client speaks Google's Gemini API (its manifest's models.protocol
    # "gemini"): the orchestrator's grant then answers its Gemini requests as the run's model's
    # (LaunchPlan.gemini_client), translated when the provider is not Gemini.
    gemini_client: bool = False
    # Whether it reaches the run's plan re-hosted (its own manifest's route there) while the
    # orchestrator's own route there is the plan's own client (native: OpenCode on the Claude
    # plan on a machine): the run's grant is then re-hosted (LaunchPlan.plan_rehosted).
    rehosted: bool = False
    # An interactive Codex: Haskap's checked shell (write_checked_shell), which the
    # orchestrator's LaunchPlan must give as its ``login_shell``; its folder is in ``sealed``.
    login_shell: Path | None = None
    # Whether its own launch marks programs for the exec check (its LaunchPlan's
    # exec_check_marked: Roo Code CLI's project MCP servers), which the orchestrator's
    # LaunchPlan must then ask for too.
    exec_check_marked: bool = False
    # Claude Code: how its sessions' project MCP servers are approved ({"all", "enabled",
    # "disabled", "server", "risk_socket", "env", "log"}: injail/claude_project_mcp.py, which
    # its wrapper runs first), or None (none is given).
    project_mcp: dict | None = None
    # Claude Code: the hosts of the working copy's own MCP servers by https off this computer,
    # which its sessions reach through the run's way out (the orchestrator's LaunchPlan.hosts,
    # its manifest's network.input_hosts: each on port 443, recorded); () for none.
    hosts: tuple[str, ...] = ()
    # Of those, the ones also reached on port 80 by plain http (an OpenCode plugin package that
    # is a tarball by an http:// address: the orchestrator's LaunchPlan.http_hosts); () for none.
    http_hosts: tuple[str, ...] = ()
    # Gemini CLI, Qwen Code, GitHub Copilot CLI, pi, Codex, OpenCode: what Haskap's
    # session-start step (injail/project_session.py, which its wrapper runs first) is told to
    # give each session of its own folder's project configuration ({"host", "server", "shell",
    # "risk_socket", "own", "grant", "trust", "log", "workspace", "pylib", and OpenCode's
    # "opencode" (its plugins' preload and packages' install), pi's "pi" (its packages'
    # install), Gas City's terminals' "copies" (a covered folder's configuration read from
    # Haskap's copy), GitHub Copilot CLI's "seal", "sealed_copies" and "plugins" (its sessions'
    # homes and plugin copies written by Haskap where the jail sees them read-only, from the
    # marketplaces fetched before the run: _copilot_session_extra) and "extensions" (what the
    # task gives of its extensions: _copilot_extensions)}), or None.
    project_session: dict | None = None
    # What of an orchestrator's own settings (``settings``, ``permissions``) was not given, each
    # said, for the person.
    withheld: tuple[str, ...] = ()
    # Variables of ``env`` holding the run's grant token, or its search grant, that the wrapper
    # sets from the orchestrator's environment ({name: HOST_GRANT_ENV or HOST_SEARCH_ENV}), so
    # the token is never written into
    # the wrapper, which any program in the jail could read: the orchestrator's adapter adds
    # ``orchestrator_env`` to its LaunchPlan's environment.
    env_refs: dict[str, str] = field(default_factory=dict)

    # Returns: What the orchestrator's environment must hold for the wrapper (the grant token
    #   under HOST_GRANT_ENV, a search grant under HOST_SEARCH_ENV, each kept out of every
    #   command its agents run).
    @property
    def orchestrator_env(self) -> dict[str, str]:
        return {held: self.env[k] for k, held in self.env_refs.items() if self.env[k]}


# Returns: The host agent among ``offered`` the run's task names in a leading settings line
#   ("agent: pi", by its entry id or the command it runs by), as an orchestrator's own setting
#   names its backend; "" when it names none. A line naming one per connection, in order
#   ("agent: roo, codex": the run's own connection's, then its second connection's), gives
#   connection ``index``'s; a single name is every connection's.
# Errors: ValueError when it names an agent that is not among ``offered``, or more names than
#   connections a run can hold.
def named_agent(ctx, offered: tuple[str, ...], index: int = 0) -> str:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    try:
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    except OSError:
        text = ""
    for line in text.strip().splitlines():
        key, sep, value = line.partition(":")
        if not sep or not key.strip().replace("-", "").isalpha():
            break
        if key.strip().lower() == "agent":
            names = [v.strip().lower() for v in value.split(",") if v.strip()]
            if len(names) > 2:
                raise ValueError("an agent: line names one agent, or one for each of a run's "
                                 "two connections")
            want = names[min(index, len(names) - 1)] if names else ""
            for h in offered:
                if want in (h, COMMANDS.get(h, h)):
                    return h
            raise ValueError(f"its agent {want!r} is not one Haskap runs it with "
                             f"({', '.join(COMMANDS.get(h, h) for h in offered)})")
    return ""


# Returns: The host agent among ``offered`` that serves ``ctx``'s connection: the plan's own
#   client on a plan whose client is one of them, else the one whose protocol the run's
#   model speaks (Messages: Claude Code; the Responses API: Codex), else the first offered
#   (re-hosted or translated, which answers either).
#   ``index``: which of the run's connections ``ctx`` is (0 its own, 1 its second), for a
#   task that names an agent for each (named_agent).
# Errors: ValueError when none of ``offered`` can serve it.
def choose(ctx, offered: tuple[str, ...], index: int = 0) -> str:
    named = named_agent(ctx, offered, index)
    if named:
        return named
    if ctx.connection in PLAN_HOST:
        host = PLAN_HOST[ctx.connection]
        # Claude Code's own Claude-plan sign-in never leaves this computer: on a machine the
        # plan is reached through OpenCode, re-hosted, where it is one of the agents.
        if (host == "claude-code" and getattr(ctx, "compute", "local") == "machine"
                and "opencode" in offered):
            return "opencode"
        if host in offered:
            return host
        # OpenCode works on a plan re-hosted (its manifest's route), as on every connection.
        if "opencode" in offered:
            return "opencode"
        raise ValueError(f"its plan's own client ({host}) is not one of its agents")
    route = ctx.entry.manifest.models.connections.get(ctx.connection)
    if route == "proxy":
        from harness import providers
        from harness.providers import translation

        a = providers.adapter_of(ctx.model)
        paths = {"claude-code": translation.MESSAGES_PATH, "codex": translation.RESPONSES_PATH}
        ways = {h: translation.way(a, paths[h]) for h in offered if h in paths}
        # The agent whose protocol the provider speaks; else one whose requests Haskap's proxy
        # translates (harness.providers.translation), Claude Code first.
        for want in (translation.DIRECT, translation.VIA_CHAT, translation.VIA_MESSAGES):
            for h in ("claude-code", "codex"):
                if ways.get(h) == want:
                    return h
        # OpenCode speaks each provider's own protocol (Messages for Anthropic, Chat
        # Completions for the rest, which the proxy serves for every provider).
        if "opencode" in offered:
            return "opencode"
        raise ValueError(f"Haskap cannot carry the requests of any of its agents "
                         f"({', '.join(offered)}) to {ctx.model}")
    return offered[0]


# Returns: Host ``host`` ready for ``ctx``'s orchestrator: its own adapter's launch for this
#   connection, model and grant, reduced to the controls (``flags``, ``env``), and its
#   wrapper written as ``bin_dir``/<command>. The orchestrator's adapter may ask for
#   ``interactive`` sessions to be controlled too and add ``hooks`` ({event: [Claude Code
#   hook entries]}, EXTRA_HOOK_EVENTS only), both for Claude Code.
#   For Claude Code it may also give its own Claude settings: ``permissions``
#   (with_permissions; allow rules kept only where they allow nothing more, claude_allow_rules),
#   ``settings`` (with_settings) and ``project_mcp`` ({"all", "enabled", "disabled", and
#   "all_set" when its settings set enableAllProjectMcpServers: how its sessions' .mcp.json
#   servers are approved, Hosted.project_mcp); what is not given is in Hosted.withheld, and
#   ``own_settings`` names its own settings files (a session in their folder does not read
#   them again as its project's). Claude Code is also given each session's own folder's Claude
#   Code project settings under those, read as the session starts (injail/claude_project_mcp.py;
#   in a jail of its own the working copy's, adapters/_shared/claude_project.py), its
#   .mcp.json servers (every one not disabled for a headless session, as Claude Code approves
#   them there) and its CLAUDE.md files, unless ``project_settings`` is False (an orchestrator
#   whose agents work elsewhere than the working copy).
#   Gemini CLI, Qwen Code, GitHub Copilot CLI, pi, Codex and OpenCode are given each session's
#   own folder's project configuration as it starts (SESSION_HOSTS: injail/project_session.py,
#   session_spec), as their own adapters give a working copy's; an interactive Codex or
#   GitHub Copilot CLI (which trusts its folders itself, what they would load covered) only in
#   ``project_for``'s folders, each read from ``project_from`` (Haskap's copy of what the
#   folder holds there: Gas City's worktrees, the rig's commit), trusted.
#   For Codex, ``workdirs`` are the folders of its own the orchestrator starts it in.
#   ``teams``: Claude Code's terminal has helper agents of its own where the orchestrator starts it
#   with agent teams on (TEAMS_ENV; with_team).
# Errors: ValueError when the host is not listed or installed as pinned, or its own adapter
#   refuses this connection (a plan not signed in, a model it cannot use), or the options
#   are not for this host or the hooks are not allowed (_checked_hooks).
def prepare(ctx, host: str, bin_dir: Path, *, interactive: bool = False,
            hooks: dict | None = None, disable_hooks: tuple[str, ...] = (),
            extensions: tuple[Path, ...] = (),
            workdirs: tuple[Path, ...] = (),
            elsewhere: tuple[str, ...] = (),
            own_jail: bool = False, pin_model: str = "",
            rendered_skills: str = "", keep_sessions: bool = False,
            not_covered: tuple[Path, ...] = (), offered: Path | None = None,
            project_commands: str = "", permissions: dict | None = None,
            settings: dict | None = None, project_mcp: dict | None = None,
            project_settings: bool = True, own_settings: tuple[Path, ...] = (),
            project_from: Path | None = None, project_for: tuple[Path, ...] = (),
            teams: bool = False) -> Hosted:
    from harness.entries import install, registry
    from harness.entries import run as entry_run

    entry = registry.get(host)
    if entry is None:
        raise ValueError(f"its agent {host} is not a catalog entry here")
    installed = install.for_agent(entry)
    if installed is None:
        raise ValueError(f"its agent {entry.manifest.name} is not installed as pinned")
    # Its coding entry point ("change"; goose's is "solve", its only one).
    point = next((p for p in entry.manifest.entry_points if p.id == "change"),
                 entry.manifest.entry_points[0])
    if teams and (host != "claude-code" or not interactive or not pin_model):
        raise ValueError("a team of helper agents is Claude Code's, in its terminal, on the one "
                         f"model it is given, not {host}'s")
    if own_jail and interactive:
        raise ValueError("an interactive session runs in the orchestrator's jail, not its own")
    if host in OWN_JAIL_HOSTS and not own_jail and not exec_checked(ctx):
        # Its commands are checked at exec, by its own jail's guard (its manifest's
        # execve-audit), which the orchestrator's jail does not run (but for an orchestrator
        # whose every program is checked at exec too: spec-kit's).
        raise ValueError(f"{host} runs only in a jail of its own (own_jail)")
    if project_commands:
        rel = Path(project_commands)
        if (host not in PROJECT_COMMANDS or interactive or own_jail or rel.is_absolute()
                or ".." in rel.parts or not rel.parts):
            raise ValueError(f"project commands are given to a headless {', '.join(PROJECT_COMMANDS)} "
                             f"in the orchestrator's jail, from a folder under its working "
                             f"folder, not to {host}")
    # An agent in a jail of its own keeps its files beside the orchestrator's scratch, never
    # in it: the orchestrator's jail does not bind them.
    scratch = (ctx.scratch.parent / f"{ctx.scratch.name}.agents" / host if own_jail
               else ctx.scratch / "hosts" / host)
    scratch.mkdir(parents=True, exist_ok=True)
    # Its own adapter needs a task to build its command; the orchestrator gives its own.
    placeholder = scratch / "task.md"
    placeholder.write_text("(the orchestrator gives this agent its task)\n", encoding="utf-8")
    # The orchestrator's files from the person's Library (its "library" input, outside every
    # working copy): its agents may read them too, read-only (Claude Code's --add-dir).
    library = ctx.inputs.get("library")
    # Each session given its own folder's project configuration by Haskap's session-start step
    # (session_spec), in the orchestrator's jail: its own adapter then gives none of the
    # working copy's.
    # (An interactive Codex or GitHub Copilot CLI trusts its folders itself, with what they
    # would load covered: given only for ``project_for``, each such folder's read from
    # ``project_from``, Haskap's copy of what the folder holds there: Gas City's worktrees.)
    if project_for and not (interactive and host in ("codex", "copilot-cli")
                            and project_from is not None):
        raise ValueError("a folder's covered configuration is read from Haskap's copy for an "
                         "interactive Codex or GitHub Copilot CLI")
    session = host in SESSION_HOSTS and not own_jail \
        and (not (interactive and host in ("codex", "copilot-cli")) or bool(project_for))
    # GitHub Copilot CLI's extensions, as the orchestrator's task gives them by the lines its
    # own adapter reads (`copilot: --experimental`, and for a headless session's project ones
    # `copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true`): its adapter is told (its own task
    # here is a placeholder), and checks every file of their code as it loads.
    copilot_ext = _copilot_extensions(ctx) if host == "copilot-cli" else None
    host_ctx = dataclasses.replace(
        ctx, entry=entry, entry_point=point, install_dir=installed, scratch=scratch,
        inputs={"task": placeholder, "hosted": True,
                **({"project_session": True} if session else {}),
                **({"copilot_extensions": copilot_ext} if copilot_ext is not None else {}),
                **({"library": library} if library is not None else {})},
        skills=(), pack="")
    plan = entry_run.load_runner(entry).prepare(host_ctx)
    if library is not None and Path(library) not in plan.ro:
        plan = dataclasses.replace(plan, ro=(*plan.ro, Path(library)))
    if pin_model and host != "claude-code":
        raise ValueError(f"a pinned model is for Claude Code, not {host}")
    if (hooks or disable_hooks) and host not in ("claude-code", "gemini-cli", "copilot-cli",
                                                 "kimi-cli"):
        raise ValueError(f"added hooks are for Claude Code, Gemini CLI, GitHub Copilot CLI and "
                         f"Kimi CLI, not {host}")
    if disable_hooks and host != "gemini-cli":
        raise ValueError(f"hooks are turned off by name for Gemini CLI, not {host}")
    if extensions and host != "pi":
        raise ValueError(f"added extensions are for pi, not {host}")
    if rendered_skills and interactive:
        raise ValueError("rendered skills are offered to headless calls")
    if rendered_skills and own_jail and (host != "codex" or offered is None):
        # (Codex in a jail of its own: its working folder's .agents/skills, which it always
        # loads and reloads mid-call, stay covered there; its relay has Haskap check the
        # orchestrator's copy first and its launcher gives it only the checked one.)
        raise ValueError("rendered skills are offered to an agent in a jail of its own only "
                         "for Codex, with the folder of the checked copies (offered)")
    binary, flags = _controls(host, list(plan.argv))
    # An orchestrator's agent has no sub-agents of its own: the orchestrator is the one that
    # runs agents, each bounded by its own turn limit or meter.
    flags, env = without_subagents(host, flags, plan.env)
    if host == "qwen-code" and (interactive or rendered_skills or own_jail):
        raise ValueError("Qwen Code is offered to an orchestrator as a headless agent in its "
                         "jail")
    if host == "gemini-cli" and interactive:
        # In a terminal its "!" shell mode runs a command with no hook: the bash on its PATH
        # then checks every command line (Haskap's checked shell) but its hooks' (Gemini CLI
        # gives a hook alone GEMINI_PLANS_DIR and CLAUDE_PROJECT_DIR, which its wrapper clears
        # before it starts), which run in the confined shell as before.
        env = dict(env)
        first, _, rest = env["PATH"].partition(":")
        terminal = gemini_terminal_shell(bin_dir.parent / "gemini-terminal-shell",
                                         Path(first) / "bash")
        env["PATH"] = f"{terminal.parent}:{rest}"
        plan = dataclasses.replace(plan, sealed=(*plan.sealed, terminal.parent))
    if host == "gemini-cli" and (hooks or disable_hooks):
        gemini_with_hooks(Path(env["GEMINI_CLI_HOME"]) / ".gemini" / "settings.json",
                          hooks or {}, disable_hooks)
    elif host == "copilot-cli" and hooks:
        copilot_with_hooks(Path(env["COPILOT_HOME"]) / "settings.json", hooks)
    elif host == "kimi-cli" and hooks:
        kimi_with_hooks(Path(flags[flags.index("--config-file") + 1]), hooks)
    elif hooks:
        flags = with_hooks(flags, hooks)
    withheld: list[str] = []
    if permissions and host == "claude-code":
        # An orchestrator's own permission rules (Gas City's city-wide Claude settings): those
        # that only take away, and its allow rules where they allow nothing more than Haskap's
        # controls already do (with_permissions, claude_allow_rules).
        permissions = dict(permissions)
        if "allow" in permissions:
            permissions["allow"], said = claude_allow_rules(flags, permissions["allow"])
            withheld += said
        flags = with_permissions(flags, {k: v for k, v in permissions.items() if v})
    elif permissions:
        raise ValueError(f"permission rules are added to Claude Code's settings, not {host}'s")
    if settings and host == "claude-code":
        # An orchestrator's other Claude settings (with_settings): under Haskap's own, a command
        # one's command by Haskap's checked shell.
        shell = None
        if any(k in CLAUDE_COMMAND_SETTINGS for k in settings):
            shell = write_checked_shell(bin_dir.parent / "checked-shell")
            plan = dataclasses.replace(plan, sealed=(*plan.sealed, shell.parent))
        flags, said = with_settings(flags, env, settings, shell)
        withheld += said
    elif settings:
        raise ValueError(f"Claude settings are added to Claude Code's, not {host}'s")
    project = None
    folder_settings = None
    if host == "claude-code" and project_settings:
        # The project's own Claude Code project settings (adapters/_shared/claude_project.py: its
        # .claude/settings.json and settings.local.json, which no setting sources withhold),
        # under the orchestrator's as Claude Code puts its flag settings over a project's: its
        # hooks by Haskap's checked shell, its permissions and other settings as above, its MCP
        # approvals with the orchestrator's. In the orchestrator's jail, each session's own
        # folder's, read as it starts (injail/claude_project_mcp.py's "settings", below: a
        # worktree's own, as it is then; the city folder's for Gas City's Mayor, but the
        # orchestrator's own file, ``own_settings``, given already); in a jail of its own, the
        # working copy's, here. The working copy's files read-only.
        from adapters._shared import claude_project

        project = claude_project.read(Path(ctx.workspace))
        withheld += project.withheld
        shell = write_checked_shell(bin_dir.parent / "checked-shell")
        plan = dataclasses.replace(plan, sealed=(*plan.sealed, shell.parent))
        if own_jail:
            if project.settings:
                flags, _approvals, said = claude_project.with_project(flags, env, project, shell)
                withheld += said
        else:
            folder_settings = {"shell": str(shell),
                               "same_as": [os.path.abspath(p) for p in own_settings],
                               # (A variable of its controls is never a project's to set.)
                               "controls_env": sorted(env)}
        # (Its settings files and .mcp.json; its agents', commands' and skills' folders, not
        # given, stay the orchestrator's to write: Spec Kit writes its commands there.)
        plan = dataclasses.replace(plan, sealed=(*plan.sealed,
                                                 *(p for p in project.sealed if p.is_file())))
        # Its CLAUDE.md files, of each session's own folder (the helper's add_cwd, below).
        env = {**env, "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD": "1"}
        withheld += ([(f"its agents ({', '.join(sorted(project.agents))}: an orchestrator's "
                      "sessions run no sub-agents of their own)")] if project.agents else []) \
            + ([("its commands and skills (an orchestrator's sessions are offered Haskap's "
                "skills only)")] if project.skills or project.commands is not None else [])
        if own_jail:
            withheld.append("the MCP servers and CLAUDE.md files of its sessions' folders (it "
                            "runs in a jail of its own)")
        else:
            # Headless, Claude Code approves every project server not disabled; in a
            # terminal only those the settings approve (the orchestrator's, then each
            # session's folder's: injail/claude_project_mcp.py joins them as it starts).
            given = project_mcp or {}
            project_mcp = {
                "all": bool(given.get("all")), "all_set": bool(given.get("all_set")),
                "enabled": list(given.get("enabled", ())),
                "disabled": list(given.get("disabled", ())),
                "headless": True, "add_cwd": True,
                # (Its CLAUDE.local.md: a folder of each session's own, whose CLAUDE.md
                # imports it, under this one: injail/claude_project_mcp.local_md_stub.)
                "local_md": str(scratch / CLAUDE_LOCAL_MD),
                **({} if given else {"whose": "the project's settings"})}
    if project_mcp is not None and host != "claude-code":
        raise ValueError(f"a project's .mcp.json servers are given to Claude Code, not {host}")
    if host == "kimi-cli" and interactive:
        # In its terminal, its shell mode (Ctrl-X) runs each line it is given with no hook
        # (asyncio.create_subprocess_shell, kimi_cli/ui/shell/__init__.py): its grant guard
        # sends every such line but its hooks' (kimi_cli.hooks.runner, whose hooks are Haskap's
        # alone, from its read-only configuration) through Haskap's checked shell, which checks
        # it first (injail/grant_run.py --checked-shell). Its Shell tool's commands are checked
        # by its PreToolUse hook, as headless.
        shell = write_checked_shell(bin_dir.parent / "checked-shell")
        at = flags.index("kimi_cli")
        flags = (*flags[:at], "--checked-shell", str(shell), "--unchecked-shell-from",
                 KIMI_HOOKS_MODULE, *flags[at:])
        # Its ACP server too (`kimi acp`, an orchestrator's default transport for it: Gas
        # City's), started by its adapter's launcher with these same controls as its sessions'
        # defaults (adapters/kimi_cli_adapter/shim/haskap_kimi_acp.py; wrapper_text).
        from adapters.kimi_cli_adapter import runner as kimi

        plan = dataclasses.replace(plan, sealed=(*plan.sealed, shell.parent),
                                   ro=(*plan.ro, kimi.ACP_LAUNCHER.parent))
    if host == "goose" and not own_jail:
        # In the orchestrator's jail its data folder (its sessions) is the run's own, in its
        # scratch: goose's entry home, where its own runs keep them, is not the orchestrator's
        # to write.
        home = Path(env["XDG_DATA_HOME"])
        env = {**env, "XDG_DATA_HOME": str(scratch / "data")}
        (scratch / "data").mkdir(exist_ok=True)
        plan = dataclasses.replace(plan, rw=tuple(p for p in plan.rw if p != home))
    helper = None
    if project_commands and host == "kimi-cli":
        # The commands' folder is one of its skills folders (its configuration's
        # extra_skill_dirs, relative to the project), as the folders it reads by itself are.
        kimi_with_skill_dirs(Path(flags[flags.index("--config-file") + 1]), (project_commands,))
    elif project_commands and host in ("opencode", "goose"):
        # The helper its wrapper runs a command (OpenCode) or checks a recipe (goose) by.
        helper = safe_write_program(bin_dir.parent / "project-commands" / "commands.py",
                                    PROJECT_COMMANDS_HELPER)
        plan = dataclasses.replace(plan, sealed=(*plan.sealed, helper.parent))
    if extensions:
        # An orchestrator's own pi extension (Gas City's hooks), from its pinned source, read
        # only, after Haskap's: never one it writes into a session's folder.
        flags = (*flags, *(x for p in extensions for x in ("-e", str(Path(p)))))
        plan = dataclasses.replace(plan, ro=(*plan.ro, *(Path(p) for p in extensions)))
    env = {k: v for k, v in env.items() if k not in _PER_RUN_ENV}
    # The orchestrator's own grant reaches the agent in the environment it passes on (the
    # wrapper exports over it): kept out of the agent's commands as its own grant is.
    flags, env = without_grant_in_commands(host, flags, env, orchestrator_grant_env(ctx))
    if rendered_skills and host == "claude-code":
        # The checked skills are its only skills: Claude Code's own bundled ones are off, and
        # its Skill tool is allowed so it can use them.
        flags = _with_skill_tool(flags)
        env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] = "1"
    if ctx.risk_socket:
        env["HASKAP_RISK_SOCKET"] = ctx.risk_socket
    if host == "claude-code":
        # A steering note for the step reaches it with the answer of its next command's check,
        # where its requests do not pass Haskap's proxy (its own Claude-plan sign-in): its
        # PreToolUse hook gives it to the model as additionalContext
        # (adapters/_shared/injail/pretooluse_hook.py; the orchestrator's manifest declares
        # that hook as an inside point carrying notes, harness.entries.injection).
        env["HASKAP_HOOK_NOTES"] = "1"
    # A tool the agent runs (curl to the orchestrator's own server, git) reaches loopback
    # directly, never through the gate.
    if "HTTPS_PROXY" in env:
        env.setdefault("NO_PROXY", "127.0.0.1,localhost")
    hidden, dirs, kept = tuple(plan.hidden), (), ()
    if host == "codex":
        from adapters.codex_adapter.runner import newer_models, repo_skill_folders

        dirs = tuple(dict.fromkeys((Path(ctx.workspace), *map(Path, workdirs))))
        hidden = tuple(dict.fromkeys((*hidden, *(f for d in dirs
                                                 for f in repo_skill_folders(d)))))
    elif host == "roo-cli":
        if interactive:
            raise ValueError("Roo Code CLI is offered to an orchestrator as a headless agent")
        if own_jail and not agent_jails_run(host):
            # (Haskap's agent jails start it by agent_jail_command, once they know it.)
            raise ValueError("Roo Code CLI is offered to an orchestrator as a headless agent in "
                             "its jail: Haskap's agent jails do not start it yet")
        # The working copy's own custom tools and MCP servers are its adapter's to give it
        # (checked, and wrapped by Haskap's checked shell: roo.with_project_tools_and_servers);
        # each other folder it is started in (its project there) is refused when it has either,
        # as Haskap checked and wrapped only the working copy's, and covered so that none can be
        # added.
        from adapters.roo_cli_adapter import runner as roo

        if elsewhere or rendered_skills:
            raise ValueError("Roo Code CLI is offered to an orchestrator in its jail's own "
                             "folders, with no rendered skills")
        dirs = tuple(dict.fromkeys((Path(ctx.workspace), *map(Path, workdirs))))
        for d in dirs[1:]:
            why = roo.project_refusal(d)
            if why:
                raise ValueError(f"{why} ({d})")
        covers = [roo.covered(d) for d in dirs[1:]]
        if sys.platform == "win32":
            # (Windows' sandbox denies a place only when it is there: each made first, empty,
            # as Roo Code CLI's own adapter makes the working copy's.)
            for h, _k in covers:
                for p in h:
                    p.mkdir(parents=True, exist_ok=True)
        hidden = tuple(dict.fromkeys((*hidden, *(p for h, _k in covers for p in h))))
        kept = tuple(p for _h, k in covers for p in k)
    elif host == "copilot-cli" and interactive:
        # Its terminal, only in its folders (``workdirs``), each trusted so it asks nothing, and
        # each with what a trusted folder would load that runs programs outside Haskap's check
        # covered there and in every folder above it in the run's scratch (copilot.covers).
        # Every command line it runs goes through Haskap's checked shell: its bash
        # (COPILOT_BASH_PATH: its tool's commands, every hook but Haskap's own, a project's
        # included, so a hook that rewrites a command has its command checked when it runs)
        # and its SHELL ("!" lines; a lone "$", an interactive shell, is refused).
        from adapters.copilot_cli_adapter import runner as copilot

        if elsewhere or rendered_skills:
            raise ValueError("GitHub Copilot CLI's terminal is offered to an orchestrator in its "
                             "jail's own folders, with no rendered skills")
        dirs = tuple(dict.fromkeys(map(Path, workdirs)))
        if not dirs:
            raise ValueError("GitHub Copilot CLI's terminal is started only in the folders "
                             "Haskap trusts for it (workdirs)")
        # (A working copy with configuration of its own is refused, unless the folders it is
        # checked out in have it covered and given through Haskap's controls: project_for.)
        why = "" if project_for else copilot.project_refusal(Path(ctx.workspace))
        if why:
            raise ValueError(why)
        home = Path(env["COPILOT_HOME"])
        copilot.write_trusted(home, dirs)
        checked = write_checked_shell(bin_dir.parent / "checked-shell")
        settings = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        terminal = copilot_terminal_shell(bin_dir.parent / "copilot-terminal-shell",
                                          Path(env["COPILOT_BASH_PATH"]),
                                          copilot_hook_lines(settings))
        env = {**env, "COPILOT_BASH_PATH": str(terminal), "SHELL": str(checked)}
        # (``not_covered``: files of the orchestrator's own among them, which it reads and
        # writes itself: Gas City's city-wide Claude settings.)
        hidden = tuple(dict.fromkeys((*hidden, *(
            c for c in copilot.covers(dirs, Path(ctx.scratch))
            if c not in {Path(os.path.abspath(n)) for n in not_covered}))))
        kept = (checked.parent, terminal.parent)
    elif workdirs or elsewhere:
        raise ValueError(f"the folders an agent is started in are given for Codex, not {host}")
    if elsewhere and not rendered_skills:
        raise ValueError("an agent is started outside the jail only where Haskap checks each "
                         "call's skills")
    # Its own launch's login shell (Codex's: Haskap's confined shell, its folder among its
    # sealed ones), which the orchestrator's LaunchPlan gives as its own; an interactive
    # Codex's is the checked shell instead (below), which confines each line as well.
    sealed, login_shell = tuple(dict.fromkeys((*plan.sealed, *kept))), plan.login_shell
    if host == "codex" and interactive:
        # Its terminal's commands go through Haskap's checked shell, the jail's login shell;
        # what --ignore-user-config and --ignore-rules do for `codex exec` (which the TUI
        # does not take), its empty, read-only configuration file and rules folder do; each
        # folder it works in has no .codex of its own (project configuration, hooks, rules).
        login_shell = write_checked_shell(bin_dir.parent / "checked-shell")
        codex_home = Path(env["CODEX_HOME"])
        config = codex_home / "config.toml"
        config.unlink(missing_ok=True)
        # Each folder it works in trusted, so it opens there with no question; trust loads
        # nothing from it, whose .codex (project configuration, hooks, rules) is hidden.
        trusted = dict.fromkeys(g for d in dirs for g in (os.path.abspath(d),
                                                          os.path.realpath(d)))
        config.write_text("# Haskap: Codex's settings are its command line's (read-only).\n" + "".join(
            f"[projects.{json.dumps(d)}]\ntrust_level = \"trusted\"\n" for d in trusted)
            # The run's model is kept: each newer one it would offer first is told as seen.
            + "[notice.model_migrations]\n" + "".join(
                f"{json.dumps(a)} = {json.dumps(b)}\n"
                for a, b in newer_models(registry.get("codex").source_dir).items()),
            encoding="utf-8")
        sealed = (*sealed, login_shell.parent, config)
        hidden = tuple(dict.fromkeys((*hidden, codex_home / "rules",
                                      *(Path(d) / ".codex" for d in dirs))))
    launcher = None
    if host == "codex" and own_jail and rendered_skills:
        launcher = write_launcher(scratch / "skills-launch" / "codex", Path(binary),
                                  Path(offered))
    spec = None
    hosts: tuple[str, ...] = ()
    http_hosts: tuple[str, ...] = ()
    if project_mcp:
        # The MCP servers of each session's folder (its .mcp.json files), approved as the
        # orchestrator's settings approve them, each started by Haskap's checked server (its
        # line checked, run confined without the grant, every program it starts checked at
        # exec: the orchestrator's LaunchPlan asks for exec_check_marked) or reached on this
        # computer only (injail/claude_project_mcp.py, run by the wrapper first).
        server = write_checked_server(bin_dir.parent / "checked-server")
        sealed = (*sealed, server.parent)
        given = json.loads(flags[flags.index("--settings") + 1]).get("env") or {}
        spec = {"all": bool(project_mcp.get("all")),
                "enabled": [str(n) for n in project_mcp.get("enabled") or ()],
                "disabled": [str(n) for n in project_mcp.get("disabled") or ()],
                "server": str(server), "risk_socket": ctx.risk_socket or "", "env": given,
                "log": str(scratch / CLAUDE_SESSION_LOG),
                **{k: project_mcp[k] for k in ("all_set", "headless", "add_cwd", "whose",
                                               "local_md")
                   if k in project_mcp},
                **({"settings": folder_settings} if folder_settings is not None else {})}
        if project is not None and not own_jail:
            # The working copy's own servers by https off this computer (its worktrees' too):
            # their hosts opened by the run's way out for this run alone (the orchestrator's
            # LaunchPlan.hosts), each server's headersHelper by Haskap's checked shell.
            from adapters.claude_code_adapter import runner as claude_runner

            hosts, said = claude_runner._project_hosts(ctx, spec["disabled"], given)
            withheld += said
            shell = folder_settings["shell"] if folder_settings is not None \
                else str(write_checked_shell(bin_dir.parent / "checked-shell"))
            spec = {**spec, "hosts": list(hosts), "shell": shell}
            if hosts:
                way = f"http://127.0.0.1:{ctx.proxy_port}"
                env = {**{k: way for k in ("HTTPS_PROXY", "https_proxy")},
                       **{k: "127.0.0.1,localhost" for k in ("NO_PROXY", "no_proxy")}, **env}
    per_session = None
    if session:
        # Each session's own folder's project configuration, read as it starts
        # (injail/project_session.py, run by the wrapper first), through Haskap's controls.
        per_session, more_sealed, more_ro = session_spec(ctx, host, flags, env, bin_dir,
                                                         scratch)
        if project_for:
            # Each of those folders' covered configuration, read from Haskap's copy of what the
            # folder holds there (sealed); the folder trusted, as the agent itself trusts it.
            per_session["copies"] = {g: str(project_from) for d in project_for
                                     for g in (os.path.abspath(d), os.path.realpath(d))}
            per_session["trust"] = True
            more_sealed = (*more_sealed, Path(project_from))
        sealed = (*sealed, *more_sealed)
        # (The hosts its sessions' packages are installed from: the orchestrator's way out.)
        hosts = tuple(dict.fromkeys((*hosts, *per_session.pop("hosts", ()))))
        # (Of those, a plain http tarball's: port 80 too, LaunchPlan.http_hosts.)
        http_hosts = tuple(dict.fromkeys(per_session.pop("http_hosts", ())))
        plan = dataclasses.replace(plan, ro=(*plan.ro, *more_ro))
    write_not_given(scratch, withheld)
    hosted = Hosted(host=host, command=COMMANDS[host], binary=Path(binary), flags=flags,
                    prefix=_launch_prefix(host, list(plan.argv)),
                    env=env, bin_dir=bin_dir, ro=(*plan.ro, *_windows_ro()), rw=tuple(plan.rw),
                    interactive=interactive, hidden=hidden, sealed=sealed,
                    team_flags=with_team(flags, pin_model, scratch / TEAM_RECORD) if teams else (),
                    login_shell=login_shell,
                    exec_check_marked=plan.exec_check_marked or spec is not None
                    or per_session is not None,
                    project_mcp=spec, hosts=hosts, http_hosts=http_hosts,
                    project_session=per_session,
                    withheld=tuple(withheld),
                    workdirs=dirs, elsewhere=tuple(elsewhere), own_jail=own_jail,
                    pin_model=pin_model,
                    rendered_skills=rendered_skills, keep_sessions=keep_sessions,
                    project_commands=project_commands, command_helper=helper,
                    offered=Path(offered) if launcher is not None else None,
                    launcher=launcher,
                    signin=host == "claude-code" and ctx.connection == "claude_sub"
                    and not own_jail,
                    # The grant tokens, from the orchestrator's environment (HOST_GRANT_ENV,
                    # HOST_SEARCH_ENV).
                    env_refs={k: held for k, v in env.items() for held, token in (
                        (HOST_GRANT_ENV, ctx.proxy_token),
                        (HOST_SEARCH_ENV, getattr(ctx, "search_token", "")))
                        if token and v == token},
                    model_names=dict(plan.model_names),
                    rehosted=(entry.manifest.models.connections.get(ctx.connection) == "rehost"
                              and ctx.entry.manifest.models.connections.get(ctx.connection)
                              == "native"),
                    gemini_client=getattr(entry.manifest.models, "protocol", "") == "gemini")
    write_wrapper(hosted)
    return hosted


# Returns: What a hosted GitHub Copilot CLI is given of its extensions by the task of ``ctx``'s
#   orchestrator ({"prompt_mode": whether a headless session loads a project's too}), or None
#   (off: no `copilot: --experimental` line), as its own adapter reads its own task's lines.
def _copilot_extensions(ctx) -> dict | None:
    from adapters._shared import agent_project
    from adapters.copilot_cli_adapter import runner as copilot

    if not agent_project.task_flag(ctx, "copilot", copilot.EXPERIMENTAL):
        return None
    return {"prompt_mode": agent_project.task_flag(ctx, "copilot", copilot.PROMPT_MODE)}


# The folder of an orchestrator's scratch Haskap writes its sealed copies into (the
# orchestrator's LaunchPlan.offered_skills: each call's checked skills, harness.entries.
# rendered_skills; a hosted Copilot CLI session's home and plugins, copilot_sessions).
OFFERED_SKILLS = "offered-skills"
# Where an orchestrator's scratch holds the Copilot CLI marketplaces Haskap fetched for its run.
COPILOT_MARKETS = "copilot-marketplaces"


# Returns: What Haskap's session-start step is told for a hosted GitHub Copilot CLI whose task
#   trusts its sessions' folders, beside the rest of session_spec's: "seal", the socket of
#   Haskap's sealing service in the jail (each session's own home and plugin copies written
#   outside the jail where the jail sees them read-only: harness.entries.copilot_sessions),
#   "sealed_copies", the folder they are written into (added to ``sealed``: the orchestrator's
#   adapter gives it as its LaunchPlan.offered_skills, offered_skills below), and "plugins":
#   the marketplaces and plugin repositories the working copy's settings name, each pinned and
#   fetched now, outside the jail (its jail reaches none: copilot plugins.prefetch), a copy of
#   each tree in ``scratch``, sealed, with why each plugin that cannot be is not.
def _copilot_session_extra(ctx, scratch: Path, sealed: list) -> dict:
    import hashlib
    import shutil

    from adapters.copilot_cli_adapter import plugins
    from harness.entries import rendered_skills

    offered = ctx.scratch / OFFERED_SKILLS
    offered.mkdir(parents=True, exist_ok=True)
    sealed.append(offered)
    trees, why = plugins.prefetch(Path(ctx.workspace))
    markets = scratch / COPILOT_MARKETS
    file_lock.rmtree(markets, ignore_errors=True)
    copies: dict[str, str] = {}
    for key, tree in sorted(trees.items()):
        copy = markets / hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        if not copy.exists():
            shutil.copytree(tree, copy, symlinks=True)
        copies[key] = str(copy)
    if copies:
        sealed.append(markets)
    return {"seal": rendered_skills.SOCKET_INSIDE, "sealed_copies": str(offered),
            "plugins": {"trees": copies, "why": why, "schemes": list(plugins.SCHEMES)}}


# Returns: The folder an orchestrator's LaunchPlan gives as its offered_skills for its hosted
#   agents ``hosts`` (a hosted Copilot CLI's sealed copies: _copilot_session_extra), or
#   ``own`` (its own folder of checked skills) when it has one; None for none.
def offered_skills(hosts, own: Path | None = None) -> Path | None:
    if own is not None:
        return own
    return next((Path(h.project_session["sealed_copies"]) for h in hosts
                 if h.project_session and h.project_session.get("sealed_copies")), None)


# Returns: The entry ids of ``hosts`` (Hosted, as prepare made them) that run in the
#   orchestrator's own jail (not own_jail), once each: its LaunchPlan's hosted, whose manifests'
#   Windows needs (a hosted Copilot CLI's pipes by their own names) its jail is then given.
def in_jail(hosts) -> tuple[str, ...]:
    return tuple(dict.fromkeys(h.host for h in hosts if not h.own_jail))


# Returns: The JSON object at ``path``, or {}.
def _json_object(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: (what Haskap's session-start step (injail/project_session.py) is told for ``host``'s
#   sessions in ``ctx``'s orchestrator (Hosted.project_session): Haskap's checked server (and
#   checked shell, for Gemini CLI's, Copilot CLI's and Codex's hooks, and Gemini CLI's and Qwen
#   Code's tool commands; on Windows Copilot CLI's is Haskap's checked PowerShell) its project
#   servers and hooks run by (on Windows Codex's served over HTTP, by a program of its own where
#   its command has none of Haskap's: "mcp_http"),
#   the names of Haskap's own servers (a project's of the same name is not given), the variable
#   of the run's grant (no project server may name it), whether the run's task trusts a
#   session's folder as the agent's own adapter reads that line (`copilot: --trust-folder`,
#   `pi: --approve`, `codex: --trust-project`: the trust upstream's headless run needs; Gemini
#   CLI, Qwen Code and OpenCode load a folder's configuration headless without it), its log;
#   the folders to seal; the folders to bind read-only). ``flags``, ``env`` are its controls,
#   ``scratch`` its folder of the run's.
def session_spec(ctx, host: str, flags: tuple[str, ...], env: dict, bin_dir: Path,
                 scratch: Path) -> tuple[dict, tuple[Path, ...], tuple[Path, ...]]:
    from adapters._shared import agent_project

    server = write_checked_server(bin_dir.parent / "checked-server")
    sealed, ro = [server.parent], []
    shell = None
    extra: dict = {}
    if host == "copilot-cli" and sys.platform == "win32":
        # (On Windows Copilot CLI runs a hook's "powershell" line, in its pinned PowerShell 7:
        # Haskap's checked PowerShell on that one, as its own adapter gives a working copy's.)
        from adapters.copilot_cli_adapter import runner as copilot

        shell = write_checked_powershell(bin_dir.parent / "checked-shell", copilot.pwsh())
        sealed.append(shell.parent)
    elif host in ("gemini-cli", "qwen-code", "codex") and sys.platform == "win32":
        # (On Windows Gemini CLI, Qwen Code and Codex run a project's hooks, and the first two
        # its tool commands, in Windows PowerShell: Haskap's checked PowerShell, and a tool
        # caller that is a program of its own, as their own adapters give a working copy's.)
        shell = write_checked_powershell(bin_dir.parent / "checked-shell")
        sealed.append(shell.parent)
        if host != "codex":
            call = write_tool_call(bin_dir.parent / "tool-call")
            sealed.append(call.parent)
            extra["tool_call"] = str(call)
    elif host in ("gemini-cli", "qwen-code", "copilot-cli", "codex"):
        shell = write_checked_shell(bin_dir.parent / "checked-shell")
        sealed.append(shell.parent)
    own: list[str] = []
    grant, trust, pylib = "", False, ""
    if host == "gemini-cli":
        from adapters.gemini_cli_adapter import runner as gemini

        grant = gemini.GRANT_ENV
        own = sorted(_json_object(Path(env["GEMINI_CLI_HOME"]) / ".gemini" / "settings.json")
                     .get("mcpServers") or {})
    elif host == "qwen-code":
        from adapters.qwen_code_adapter import runner as qwen

        grant = qwen.GRANT_ENV
        own = sorted(_json_object(Path(env["QWEN_CODE_SYSTEM_SETTINGS_PATH"]))
                     .get("mcpServers") or {})
    elif host == "copilot-cli":
        from adapters.copilot_cli_adapter import runner as copilot

        grant = copilot.GRANT_ENV
        at = flags.index("--additional-mcp-config") + 1 \
            if "--additional-mcp-config" in flags else -1
        if at > 0 and flags[at].startswith("@"):
            own = sorted(_json_object(Path(flags[at][1:])).get("mcpServers") or {})
        trust = agent_project.task_flag(ctx, "copilot", copilot.TRUST)
        if trust:
            extra.update(_copilot_session_extra(ctx, scratch, sealed))
        # (Its extensions as the task gives them, for what a session's folder is not given.)
        extra["extensions"] = _copilot_extensions(ctx)
    elif host == "pi":
        from adapters.pi_adapter import runner as pi

        trust = agent_project.task_flag(ctx, "pi", pi.APPROVE, "-a")
        if trust:
            # Each session's own folder's .pi/settings.json packages, installed as it starts
            # (npm ones by the pinned npm, git ones cloned over https, scripts off:
            # injail/package_install.py), through the run's way out: npm's registry and the
            # git hosts the working copy's packages name (read here), on 443, recorded.
            from adapters._shared.injail import project_config

            got = project_config.pi_packages(ctx.workspace, scratch / "packages" / "npm",
                                             scratch / "packages")
            way_hosts = sorted({*(["registry.npmjs.org"] if got[0] or got[3] else []),
                                *(g["host"] for g in got[3])})
            npm = _npm_tool(scratch, sealed) if way_hosts else None
            if npm is not None:
                extra["pi"] = {"npm": {**npm, "root": str(scratch / "packages"),
                                       "proxy": f"http://127.0.0.1:{ctx.proxy_port}"}}
                extra["hosts"] = way_hosts
    elif host == "codex":
        from adapters.codex_adapter import runner as codex

        grant = codex.KEY_ENV
        own = sorted({f.split("=", 1)[0].split(".")[1] for f in flags
                      if f.startswith("mcp_servers.") and "." in f.split("=", 1)[0]})
        trust = agent_project.task_flag(ctx, "codex", codex.TRUST)
        if sys.platform == "win32":
            # (The program serving a folder's MCP servers over HTTP there, as its own adapter
            # serves a working copy's, for a session whose command has none of Haskap's.)
            program = codex.mcp_http_program(bin_dir.parent / "mcp-http")
            sealed.append(program.parent)
            extra["mcp_http"] = str(program)
    elif host == "opencode":
        from adapters.opencode_adapter import runner as opencode

        grant = opencode.GRANT_ENV
        doc = _json_object(Path(env["OPENCODE_CONFIG_DIR"]) / "opencode.json")
        own = sorted((doc.get("mcp") or {}).get("servers") or {})
        # Each session's own folder's plugins (its adapter's configuration folder links them:
        # opencode runner _project), checked as they load by Haskap's preload in its process,
        # which the step gives it, and Haskap's own plugin, which the step names after them.
        from harness.entries import install, registry

        installed = install.installed(registry.get("opencode"))
        shared = Path(__file__).resolve().parent / "injail"
        # (On a machine too: the links in its configuration folder stay on the machine,
        # which is bound read-only there, so they are not brought back.)
        extra["opencode"] = {
            "plugin": str(opencode.PLUGIN), "preload": str(opencode.PRELOAD),
            "check": str(shared / "code_check.py"), "record": str(scratch / opencode.PLUGINS_RECORD),
            "trusted": [str(installed), str(opencode.PLUGIN), str(opencode.PRELOAD.parent),
                        str(shared)]}
        # Each session's own folder's plugin packages (npm or git "plugins" entries, which
        # OpenCode installs itself), installed as it starts (injail/package_install.py) through
        # the run's way out: npm's registry and the git hosts the working copy's name (read
        # here), on 443, recorded.
        from adapters._shared.injail import project_config

        parts, _said = project_config.opencode_parts(ctx.workspace, "", "")
        npm = _npm_tool(scratch, sealed) if parts["packages"] and extra["opencode"] else None
        if npm is not None:
            extra["opencode"]["npm"] = {**npm, "root": str(scratch / "packages"),
                                        "proxy": f"http://127.0.0.1:{ctx.proxy_port}"}
            extra["hosts"] = list(parts["package_hosts"])
            extra["http_hosts"] = list(parts.get("package_http_hosts") or ())
        # Its agents' and commands' front matter is YAML: a copy of Haskap's own reader (its
        # pure Python files) in the run's scratch, read-only, where the jail's Python has none.
        try:
            import shutil

            import yaml

            found = Path(yaml.__file__).resolve().parent
            lib = scratch / "pylib"
            file_lock.rmtree(lib, ignore_errors=True)
            (lib / "yaml").mkdir(parents=True)
            for f in sorted(found.glob("*.py")):
                shutil.copyfile(f, lib / "yaml" / f.name)
            sealed.append(lib)
            pylib = str(lib)
        except (ImportError, OSError):
            pass
    spec = {"host": host, "server": str(server), "shell": str(shell) if shell else "",
            "risk_socket": ctx.risk_socket or "", "own": own, "grant": grant, "trust": trust,
            "log": str(scratch / SESSION_LOG), "workspace": str(ctx.workspace),
            **({"pylib": pylib} if pylib else {}), **extra}
    return spec, tuple(sealed), tuple(ro)


# Returns: {"node", "npm"}: the pinned Node and npm a hosted agent's session-start step installs
#   a session's packages with, in ``scratch`` (sealed: added to ``sealed``), or None where the
#   pinned Node toolchain is not installed.
def _npm_tool(scratch: Path, sealed: list) -> dict | None:
    from adapters._shared.injail import package_install

    tool = package_install.npm_tool(scratch / "npm-tool")
    if tool is None:
        return None
    sealed.append(scratch / "npm-tool")
    return {"node": str(tool[0]), "npm": str(tool[1])}


# What of the project's own configuration a host's sessions were not given: written by
# Haskap's session-start steps, one line per session (injail/project_session.py,
# injail/claude_project_mcp.py), and by ``prepare`` (what it did not give), in the host's
# folder of the run's scratch.
SESSION_LOG = "project-session.jsonl"
CLAUDE_SESSION_LOG = "project-mcp.jsonl"
# Where a hosted Claude Code's sessions' CLAUDE.local.md stubs are, in its scratch.
CLAUDE_LOCAL_MD = "project-local-md"
PREPARED_NOT_GIVEN = "not-given.json"


# Writes what ``prepare`` did not give (``said``) in a host's folder ``scratch``.
def write_not_given(scratch: Path, said) -> None:
    try:
        (Path(scratch) / PREPARED_NOT_GIVEN).write_text(json.dumps(list(said)) + "\n",
                                                        encoding="utf-8")
    except OSError:
        pass


# Returns: What the hosted agents of the orchestrator run whose scratch is ``scratch`` were not
#   given of the project's own configuration (by ``prepare``, and by each session's start step,
#   in each session's folder), each said once; only ``hosts``' when given.
def not_given(scratch: Path, hosts=None) -> list[str]:
    said: list[str] = []
    root = Path(scratch) / "hosts"
    for folder in sorted(root.iterdir()) if root.is_dir() else ():
        if hosts is not None and folder.name not in hosts:
            continue
        try:
            said += [str(s) for s in json.loads(
                (folder / PREPARED_NOT_GIVEN).read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError):
            pass
        for log, prefix in ((SESSION_LOG, ""), (CLAUDE_SESSION_LOG, "project MCP server ")):
            try:
                lines = (folder / log).read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    entry = json.loads(line)
                    said += [prefix + str(s) for s in entry.get("not_given") or []]
                    # (A Claude Code session's own project settings.)
                    said += [str(s) for s in entry.get("settings_not_given") or []]
                except (ValueError, AttributeError):
                    continue
        # (Each session's plugin or extension code Haskap's check refused as it loaded: its
        # preload's list, OpenCode's and pi's.)
        for log in CHECKED_LOGS:
            try:
                lines = (folder / log).read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("allowed") is False:
                    said.append(f"its code {r.get('file')}"
                                + (f" of its plugin {r['plugin']}" if r.get("plugin") else "")
                                + (f" of its extension {r['extension']}"
                                   if log == COPILOT_EXTENSIONS_LOG and r.get("extension")
                                   else "")
                                + f" (Haskap's safety check refused it: "
                                f"{r.get('reason') or 'no reason given'})")
    return list(dict.fromkeys(said))


# The lists of what Haskap's preloads checked as a hosted session's plugins or extensions loaded
# (OpenCode's, pi's, GitHub Copilot CLI's: copilot_cli_adapter extensions.RECORD), in the
# host's folder of the run's scratch.
COPILOT_EXTENSIONS_LOG = "copilot-extensions-checked.jsonl"
CHECKED_LOGS = ("opencode-plugins-loaded.jsonl", "pi-extensions-checked.jsonl",
                COPILOT_EXTENSIONS_LOG)


# Returns: not_given(``scratch``, ``hosts``) as a sentence after an orchestrator's outcome, or
#   "" for nothing.
def not_given_said(scratch: Path, hosts=None) -> str:
    said = not_given(scratch, hosts)
    return (" Of the project's own configuration, its agents were not given: "
            + "; ".join(said) + ".") if said else ""


# Returns: The most model requests the whole run of an orchestrator may make, for Haskap's meter
#   (LaunchPlan.meter_bound), when one of ``agents`` ((host, connection) pairs) is a plan's own
#   client, whose requests pass no proxy: the number the person chose. 0 for any other run: a
#   run through the proxy is held there, Recommended is each agent's own turn limit, and with no
#   limit nothing is.
def meter_bound(ctx, agents) -> int:
    from harness.entries import registry, support

    n = ctx.request_limit
    if not isinstance(n, int):
        return 0
    for host, connection in agents:
        e = registry.get(host)
        if e is not None and support.NATIVE_WAY.get(connection) == "gate" \
                and e.manifest.models.connections.get(connection) == "native":
            return n
    return 0


# Returns: The keyword arguments of ``prepare`` that have ``host``'s sessions report their model
#   requests to Haskap's meter, for a run it bounds (``bound``, meter_bound); {} for any other.
#   Its hooks are Claude Code's own entry's (claude_code_adapter.runner._meter_hooks): after
#   every tool call, one that failed or was refused too (PostToolUseFailure: an agent whose
#   calls fail is counted as it goes, not only when it stops), when it or a sub-agent stops, and
#   when its session ends. (A hook may add a count: it cannot allow a tool or a command,
#   _checked_hooks.)
def metered(host: str, bound: int) -> dict:
    if not bound or host != "claude-code":
        return {}
    from adapters.claude_code_adapter import runner as cc

    return {"keep_sessions": True,
            "hooks": cc._meter_hooks(Path(__file__).resolve().parent / "injail")}


# Seconds an orchestrator's program has to end its agents at the limit and keep what they made.
METER_GRACE = 20

# The variable of an orchestrator's environment its agents' wrappers read the run's grant token
# from (Hosted.env_refs, orchestrator_env).
HOST_GRANT_ENV = "HASKAP_HOST_GRANT"
# And the one they read its search grant from (Haskap's web tools' own token), when it has one.
HOST_SEARCH_ENV = "HASKAP_HOST_SEARCH"


# Returns: The variables of an orchestrator's environment (``ctx``, its own run) that hold its
#   grant token: HOST_GRANT_ENV (its agents' wrappers read it), HOST_SEARCH_ENV when it has a
#   search grant, and its manifest's key variable (models.env.key), when it has one.
def orchestrator_grant_env(ctx) -> tuple[str, ...]:
    key = str(getattr(ctx.entry.manifest.models.env, "key", "") or "")
    return (HOST_GRANT_ENV, *((HOST_SEARCH_ENV,) if getattr(ctx, "search_token", "") else ()),
            *((key,) if key else ()))


# Returns: (``flags``, ``env``) of host ``host``'s launch with the variables ``names`` also
#   kept out of every command it runs, as its own grant's variable is: for Claude Code, OpenCode,
#   pi, Gemini CLI and Qwen Code named in HASKAP_CLIENT_ONLY (what starts their commands leaves
#   them out), for Codex added to its shell environment policy's exclude.
def without_grant_in_commands(host: str, flags: tuple[str, ...], env: dict,
                              names: tuple[str, ...]) -> tuple[tuple[str, ...], dict]:
    out, env = list(flags), dict(env)
    if not names:
        return tuple(out), env
    if host in ("claude-code", "opencode", "pi", "gemini-cli", "qwen-code", "copilot-cli",
                "kimi-cli", "roo-cli", "goose"):
        # (Claude Code's hook, OpenCode's plugin and pi's extension leave these out of every
        # command; Gemini CLI's, Qwen Code's and Copilot CLI's commands and hooks start by
        # Haskap's confined shell, which does; Kimi CLI's grant guard holds them in its own
        # process, and every program it starts runs without them; Roo Code CLI's commands
        # start by Haskap's checked shell and its git by Haskap's tool shell, which do; so do
        # goose's, by the latter, and its wrapper takes them from goose itself.)
        have = [n for n in str(env.get("HASKAP_CLIENT_ONLY") or "").split(",") if n]
        env["HASKAP_CLIENT_ONLY"] = ",".join(dict.fromkeys((*have, *names)))
    elif host == "codex":
        from adapters.codex_adapter import runner as codex

        setting = "shell_environment_policy.exclude"
        for i in range(len(out) - 1):
            if out[i] == "-c" and out[i + 1].split("=", 1)[0] == setting:
                have = json.loads(out[i + 1].split("=", 1)[1])
                out[i + 1] = setting + "=" + codex._toml_list(dict.fromkeys((*have, *names)))
                break
        else:
            raise ValueError("Codex's launch keeps no variable out of its commands")
    return tuple(out), env


# Returns: (``flags``, ``env``) of host ``host``'s own launch with its own sub-agents off, as
#   an orchestrator's agent runs it: Claude Code's Agent and Task tools refused (out of its
#   allowed tools, into its refused ones), its built-in sub-agents off, its meter hooks on
#   its requests (adapters/_shared/injail/meter_hook.py, for a run of the host itself) and the
#   list of models its sub-agents keep to left out; Codex's multi-agent tools off
#   (agents.enabled false), with its own bundled model catalogue (the run's, written for a run
#   of the host itself, is left out).
def without_subagents(host: str, flags: tuple[str, ...], env: dict) -> tuple[tuple[str, ...],
                                                                             dict]:
    out, env = list(flags), dict(env)
    if host == "claude-code":
        from adapters.claude_code_adapter import runner as cc

        for flag, change in (("--allowedTools", lambda t: [x for x in t if x not in AGENT_TOOLS]),
                             ("--disallowedTools", lambda t: [*t, *(x for x in AGENT_TOOLS
                                                                    if x not in t)])):
            if flag in out:
                i = out.index(flag) + 1
                out[i] = ",".join(change([x for x in out[i].split(",") if x]))
        if "--settings" in out:
            i = out.index("--settings") + 1
            settings = json.loads(out[i])
            own = settings.get("hooks") or {}
            for event in list(own):
                kept = [e for e in own[event] if not any(
                    cc.METER_HOOK in str(h.get("command") or "") for h in e.get("hooks") or [])]
                if kept:
                    own[event] = kept
                else:
                    del own[event]
            # (What keeps its sub-agents on one model: with none, it would only keep an
            # orchestrator from giving a session a model of its own. with_team sets it again.)
            settings.pop("availableModels", None)
            out[i] = json.dumps(settings)
        env.pop("CLAUDE_CODE_SUBAGENT_MODEL", None)
        env[cc.BUILTIN_AGENTS_OFF] = "1"
    elif host == "codex":
        kept: list[str] = []
        i = 0
        while i < len(out):
            a, v = out[i], out[i + 1] if i + 1 < len(out) else ""
            if a == "-c" and v.split("=", 1)[0] in ("agents.enabled", "features.multi_agent"):
                kept += [a, v.split("=", 1)[0] + "=false"]
            elif a == "-c" and v.split("=", 1)[0].startswith(("agents.", "model_catalog_json")):
                pass
            elif a == "-c":
                kept += [a, v]
            else:
                kept.append(a)
                i += 1
                continue
            i += 2
        out = kept
    elif host == "opencode":
        # Its subagent tool refused by a rule after its own (OpenCode's rules: the last that
        # matches decides), in the configuration its adapter wrote for this run.
        conf = Path(env["OPENCODE_CONFIG_DIR"]) / "opencode.json"
        doc = json.loads(conf.read_text(encoding="utf-8"))
        doc["permissions"] = [*doc.get("permissions", []),
                              {"action": "subagent", "resource": "*", "effect": "deny"}]
        conf.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    elif host == "qwen-code":
        # Its agent tool (its sub-agents) and its own team and sub-session tools excluded, in
        # the system settings its adapter wrote for this run.
        from adapters.qwen_code_adapter import runner as qwen

        conf = Path(env["QWEN_CODE_SYSTEM_SETTINGS_PATH"])
        doc = json.loads(conf.read_text(encoding="utf-8"))
        tools = doc.setdefault("tools", {})
        tools["exclude"] = list(dict.fromkeys((*tools.get("exclude", []), *qwen.AGENT_TOOLS)))
        conf.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    elif host == "copilot-cli":
        # Its sub-agent and workflow tools out of the model's sight (its --excluded-tools; its
        # --fleet mode is dropped from an orchestrator's arguments, _OVERRIDES).
        from adapters.copilot_cli_adapter import runner as copilot

        out.append("--excluded-tools=" + ",".join(copilot.AGENT_TOOLS))
    elif host == "kimi-cli":
        # Its Agent tool (its sub-agents, foreground and background) excluded and no sub-agent
        # type offered, in the agent file its adapter wrote for this run.
        from adapters.kimi_cli_adapter import runner as kimi

        conf = Path(out[out.index("--agent-file") + 1])
        doc = json.loads(conf.read_text(encoding="utf-8"))
        agent = doc["agent"]
        agent["exclude_tools"] = list(dict.fromkeys((*agent.get("exclude_tools", []),
                                                     kimi.AGENT_TOOL)))
        agent["subagents"] = {}
        conf.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    elif host == "roo-cli":
        # Its new_task tool (a task of its own: its orchestrator mode's subtasks) turned off and
        # refused when called (its disabledTools), in the global state its adapter wrote for
        # this run.
        from adapters.roo_cli_adapter import runner as roo

        conf = roo.state_file(Path(env["HOME"]))
        doc = json.loads(conf.read_text(encoding="utf-8"))
        doc["disabledTools"] = list(dict.fromkeys((*doc.get("disabledTools", []),
                                                   *roo.AGENT_TOOLS)))
        conf.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return tuple(out), env


# Returns: ``flags`` (Claude Code's controls as an orchestrator's session has them, with none of its
#   own agents) as a session with agent teams on has them: its Agent tool and its team's tools
#   allowed, each helper in the session's own process (its jail, grant, command check and count of
#   requests) and on ``model`` alone (the Agent tool takes another by name), each start of an agent
#   and each message checked first (injail/team_call.py, which notes the session in ``record``).
#   Its listing of other sessions is refused.
def with_team(flags: tuple[str, ...], model: str, record: Path) -> tuple[str, ...]:
    from adapters.claude_code_adapter.runner import HOOK_TIMEOUT, hook_line

    out = list(flags)
    for flag, change in (
            ("--allowedTools", lambda t: [*t, *AGENT_TOOLS, *TEAM_TOOLS]),
            ("--disallowedTools", lambda t: [*(x for x in t if x not in AGENT_TOOLS),
                                             "ListAgents"])):
        i = out.index(flag) + 1
        out[i] = ",".join(dict.fromkeys(change([x for x in out[i].split(",") if x])))
    i = out.index("--settings") + 1
    settings = json.loads(out[i])
    settings.update(teammateMode="in-process", availableModels=[model])
    check = hook_line(Path(__file__).resolve().parent / "injail" / "team_call.py", record)
    settings["hooks"]["PreToolUse"].append(
        {"matcher": "|".join((*AGENT_TOOLS, "SendMessage")), "hooks": [
            {"type": "command", "command": check, "timeout": HOOK_TIMEOUT}]})
    out[i] = json.dumps(settings)
    return tuple(out)


# Returns: Claude Code's control flags ``flags`` with its Skill tool added to its
#   --allowedTools list.
# Errors: ValueError when there is no such list.
def _with_skill_tool(flags: tuple[str, ...]) -> tuple[str, ...]:
    out = list(flags)
    if "--allowedTools" not in out:
        raise ValueError("Claude Code's adapter gives no tool list")
    i = out.index("--allowedTools") + 1
    tools = [t for t in out[i].split(",") if t]
    out[i] = ",".join([*tools, *(("Skill",) if "Skill" not in tools else ())])
    return tuple(out)


# Returns: The jail of its own of ``h`` (prepared with ``own_jail``) on ``connection``, for
#   the orchestrator's LaunchPlan.agent_jails: its own adapter's places less ``keep_out``
#   (folders of the orchestrator's its own adapter would write, which it may not), plus the
#   orchestrator's folders it shares, read-only (``ro``) or writable (``rw``); it may be
#   started only in ``starts`` (for Codex, its workdirs), behind what its binary is started
#   with (Hosted.prefix: on Windows, Codex's MCP servers' program, in its own jail).
def agent_jail(h: Hosted, connection: str, *, ro: tuple[Path, ...] = (),
               rw: tuple[Path, ...] = (), keep_out: tuple[Path, ...] = (),
               starts: tuple[Path, ...] = ()):
    from harness.entries.contract import AgentJail

    mine_rw = tuple(dict.fromkeys((*(p for p in h.rw if p not in keep_out), *rw)))
    # (Codex with rendered skills: its launcher and the checked copies, read-only.)
    extra = (h.launcher.parent, h.offered) if h.launcher is not None else ()
    mine_ro = tuple(dict.fromkeys((*h.ro, *ro, *extra)))
    return AgentJail(host=h.host, command=h.command, connection=connection,
                     binary=h.launcher or h.binary,
                     flags=h.flags, env=dict(h.env), ro=mine_ro, rw=mine_rw, hidden=h.hidden,
                     sealed=h.sealed, workdirs=tuple(starts or h.workdirs),
                     exec_check_marked=h.exec_check_marked, prefix=h.prefix,
                     login_shell=h.login_shell)


# Returns: Where an agent of ``ctx``'s orchestrator that works in a terminal in a jail of its own
#   (own_terminal) has its files, for connection ``conn`` (``ctx``, or one of its ``more``): ``ctx``
#   as that agent's own, with that connection, its model and grant, and a scratch folder beside the
#   orchestrator's, which the orchestrator's jail does not hold.
def terminal_ctx(ctx, host: str, conn):
    scratch = ctx.scratch.parent / f"{ctx.scratch.name}.agents" / host
    scratch.mkdir(parents=True, exist_ok=True)
    return dataclasses.replace(ctx, scratch=scratch, connection=conn.connection, model=conn.model,
                               proxy_token=conn.proxy_token, more=())


# Returns: The jail of its own of ``h``, prepared ``interactive`` for ``own`` (terminal_ctx), for the
#   orchestrator's LaunchPlan.agent_jails: each of its sessions in one of ``folders``, the only one
#   of them it can write, with ``ro`` and ``rw`` of the orchestrator's besides, the orchestrator's
#   programs for it in ``programs`` and its variables ``passes``; and its command written in the
#   orchestrator's ``bin_dir``, which passes the pane it is started in on to it
#   (injail/agent_client.py). The working copy is not its to write: it has the orchestrator's folders
#   for its work, and that only to read (its own tool servers are started there).
def own_terminal(h: Hosted, own, bin_dir: Path, *, folders: tuple[Path, ...], programs: Path,
                 ro: tuple[Path, ...] = (), rw: tuple[Path, ...] = (),
                 passes: tuple[str, ...] = (), env: dict[str, str] | None = None):
    from harness.entries.contract import AgentJail

    shared = Path(__file__).resolve().parent / "injail"
    client = shared / "agent_client.py"
    safe_write_program(Path(bin_dir) / h.command, "\n".join([
        "#!/bin/sh",
        f"# Written by Haskap for this run (adapters/_shared/host_agents.py): {h.host}",
        "# runs in a jail of its own; this passes its pane on to it there.",
        (f"exec /usr/bin/python3 -I {shlex.quote(str(client))} --terminal "
         f'{shlex.quote(",".join(passes))} {h.command} "$@"')]) + "\n")

    # Returns: ``places`` but those of the working copy and the run's outputs.
    def its(places) -> tuple[Path, ...]:
        return tuple(p for p in places if not any(
            Path(p).is_relative_to(d) for d in (own.workspace, own.outputs_dir)))

    return AgentJail(
        host=h.host, command=h.command, connection=own.connection, binary=h.bin_dir / h.command,
        flags=(), terminal=True, passes=passes, workdirs=folders,
        env={**h.orchestrator_env, "HOME": str(h.env.get("HOME") or own.scratch / "home"),
             "PATH": f"{programs}:/usr/bin:/bin", "LANG": "C.UTF-8", "HASKAP_SHARED": str(shared),
             **({"HASKAP_RISK_SOCKET": own.risk_socket} if own.risk_socket else {}),
             **(env or {})},
        own_grant=tuple(k for k, v in h.orchestrator_env.items() if v == own.proxy_token),
        ro=tuple(dict.fromkeys((own.workspace, *its(h.ro), shared, programs, *ro))),
        rw=tuple(dict.fromkeys((own.scratch, *its(h.rw), *rw))), hidden=h.hidden,
        sealed=(*its(h.sealed), h.bin_dir),
        exec_check_marked=h.exec_check_marked, login_shell=h.login_shell,
        hosts=h.hosts, http_hosts=h.http_hosts)


# Returns: Whether Haskap's agent jails (harness.entries.agent_jails.command_for) start
#   ``host`` in a jail of its own: a headless request is answered with a command or a
#   refusal of its own, not "no agent".
def agent_jails_run(host: str) -> bool:
    from harness.entries import agent_jails
    from harness.entries.contract import AgentJail

    probe = AgentJail(host=host, command=COMMANDS.get(host, host), connection="",
                      binary=Path("/nonexistent"), flags=("/nonexistent",), env={})
    got = agent_jails.command_for(probe, ["--print"], "/")
    return not (isinstance(got, str) and got.startswith("no agent"))


# Returns: The command that starts agent ``spec`` (an AgentJail of a host this answers for:
#   Roo Code CLI) in its own jail for an orchestrator's ``args`` run in ``cwd``, or why it is
#   refused, as its wrapper in the orchestrator's jail would (wrapper_text): for Roo Code CLI
#   its print mode only, its subcommands, stdin stream and terminal refused, only in one of
#   its workdirs (its -w/--workspace, else ``cwd``). For harness.entries.agent_jails.
def agent_jail_command(spec, args: list[str], cwd: str) -> list[str] | str:
    if spec.host != "roo-cli":
        return f"no agent {spec.host!r}"
    binary, program = str(spec.binary), spec.flags[0]
    if args[:1] and args[0] in ("--version", "-V", "-h", "--help"):
        return [binary, program, args[0]]
    if args[:1] and args[0] in ("auth", "upgrade", "list"):
        return f"roo {args[0]} is not offered in this sandbox"
    valued, alone = _OVERRIDES["roo-cli"]
    rest, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in valued:
            skip = True
        elif not (a in alone or any(a.startswith(v + "=") for v in valued)
                  or any(a.startswith(v) and len(a) > 2 for v in valued if len(v) == 2)):
            rest.append(a)
    if any(a in ("--stdin-prompt-stream", "--signal-only-exit") for a in rest):
        return "roo --stdin-prompt-stream is not offered in this sandbox"
    if not any(a in ("-p", "--print") for a in rest):
        return "roo (interactive) is not offered in this sandbox: only roo --print"
    folders, take = [cwd], False
    for a in rest:
        if take:
            folders.append(a)
            take = False
        elif a in ("-w", "--workspace"):
            take = True
        elif a.startswith("--workspace="):
            folders.append(a[len("--workspace="):])
        elif a.startswith("-w") and len(a) > 2:
            folders.append(a[2:])
    allowed = {os.path.realpath(d) for d in spec.workdirs}
    for f in folders:
        if os.path.realpath(os.path.join(cwd, f)) not in allowed:
            said = ", ".join(str(d) for d in spec.workdirs)
            return (f"roo: Haskap runs Roo Code here only in {said}, where no custom tool or "
                    f"MCP server can be added; not in {f}")
    return [binary, *spec.flags, *rest]


# Returns: (the binary, the flags to keep) from host ``host``'s own launch ``argv``.
# Errors: ValueError for a launch this does not know how to read.
def _controls(host: str, argv: list[str]) -> tuple[str, tuple[str, ...]]:
    if host not in ("claude-code", "copilot-cli") and len(argv) >= 4 and argv[1] == "-I" \
            and Path(argv[2]).name == "agent_start.py":
        # Windows: /usr/bin/python3 -I agent_start.py PROGRAM ARGS..., its stream kept by the
        # system Python (claude_code_adapter.runner.streamed), read as the shell's form below.
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *argv[3:]]
    if host == "claude-code":
        if argv[:2] == ["/bin/sh", "-c"] and len(argv) >= 5:
            # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh BINARY ARGS...
            binary, rest = argv[4], argv[5:]
        elif len(argv) >= 4 and argv[1] == "-I" and Path(argv[2]).name == "agent_start.py":
            # Windows: /usr/bin/python3 -I agent_start.py BINARY ARGS... (its stream kept by the
            # system Python: claude_code_adapter.runner.streamed).
            binary, rest = argv[3], argv[4:]
        elif (len(argv) >= 8 and argv[1] == "-I" and Path(argv[2]).name == "session_notes.py"
              and argv[5] == "--"):
            # On the Claude plan: python3 -I session_notes.py STREAM TASK -- BINARY -p
            #   --input-format stream-json --replay-user-messages ARGS... (its turns read from
            # Haskap's session program). The orchestrator gives its agent its own prompt, so
            # the -p (here with no prompt) and the stream-json input are its run's alone.
            binary, rest = argv[6], argv[7:]
            if rest[:1] != ["-p"]:
                raise ValueError("Claude Code's adapter launch is not the one this reads")
            rest = rest[1:]
            for flag, valued in (("--input-format", True), ("--replay-user-messages", False)):
                if flag in rest:
                    i = rest.index(flag)
                    del rest[i:i + (2 if valued else 1)]
        else:
            raise ValueError("Claude Code's adapter launch is not the one this reads")
    elif host == "codex":
        # (On Windows after the program serving its MCP servers over HTTP: _launch_prefix.)
        at = len(_launch_prefix(host, argv))
        if len(argv) < at + 3 or argv[at + 1] != "exec":
            raise ValueError("Codex's adapter launch is not the one this reads")
        # The last argument is its prompt.
        binary, rest = argv[at], argv[at + 2:-1]
    elif host == "opencode":
        # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh BINARY run --standalone ... PROMPT
        if argv[:2] != ["/bin/sh", "-c"] or len(argv) < 7 or argv[5] != "run":
            raise ValueError("OpenCode's adapter launch is not the one this reads")
        binary, rest = argv[4], argv[6:-1]
    elif host == "goose":
        # BINARY run --text TASK ...: its prompt is the orchestrator's (per run). (On Linux after
        # Haskap's relay, which holds the grant for it: _launch_prefix.)
        at = len(_launch_prefix(host, argv))
        if len(argv) < at + 2 or argv[at + 1] != "run":
            raise ValueError("goose's adapter launch is not the one this reads")
        binary, rest = argv[at], argv[at + 2:]
    elif host == "gemini-cli":
        # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh NODE CLI -p PROMPT ...: its program (CLI)
        # kept as its first control, on the pinned Node; its prompt is the orchestrator's.
        if argv[:2] != ["/bin/sh", "-c"] or len(argv) < 7 or not argv[5].endswith("gemini.js"):
            raise ValueError("Gemini CLI's adapter launch is not the one this reads")
        binary, rest = argv[4], argv[5:]
    elif host == "aider":
        # PYTHON grant_run.py haskap_aider --message-file MESSAGE ...: its grant guard and its
        # program kept as its first controls; its message is the orchestrator's.
        if len(argv) < 4 or not argv[1].endswith("grant_run.py") or argv[2] != "haskap_aider":
            raise ValueError("Aider's adapter launch is not the one this reads")
        binary, rest = argv[0], argv[1:]
    elif host == "qwen-code":
        # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh NODE CLI -p PROMPT ...: its program (CLI)
        # kept as its first control, on the pinned Node; its prompt is the orchestrator's. (On
        # Windows NODE --expose-gc BUNDLE, its bundled CLI as its launcher starts it:
        # qwen_code_adapter.runner.WINDOWS_CLI.)
        windows_form = len(argv) >= 8 and argv[5] == "--expose-gc" and argv[6].endswith("cli.js")
        if argv[:2] != ["/bin/sh", "-c"] or len(argv) < 7 \
                or not (argv[5].endswith("cli-entry.js") or windows_form):
            raise ValueError("Qwen Code's adapter launch is not the one this reads")
        binary, rest = argv[4], argv[5:]
    elif host == "kimi-cli":
        # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh PYTHON grant_run.py kimi_cli --print
        # ... -p PROMPT: its grant guard and its program kept as its first controls; its
        # prompt, print mode and output are the orchestrator's.
        if argv[:2] != ["/bin/sh", "-c"] or len(argv) < 8 \
                or not argv[5].endswith("grant_run.py") or argv[6] != "kimi_cli":
            raise ValueError("Kimi CLI's adapter launch is not the one this reads")
        binary, rest = argv[4], argv[5:]
    elif host == "roo-cli":
        # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh NODE ROO --print --prompt-file TASK ...:
        # its program (ROO, its launcher) kept as its first control, on the pinned Node; its
        # print mode, prompt and output are the orchestrator's. On Windows its bundle (INDEX)
        # in its launcher's place, as Haskap starts it there (roo_cli_adapter.runner.WINDOWS_CLI),
        # its agent_start.py form read as the shell's form above.
        if argv[:2] != ["/bin/sh", "-c"] or len(argv) < 7 \
                or Path(argv[5]).name not in ("roo", "index.js"):
            raise ValueError("Roo Code CLI's adapter launch is not the one this reads")
        binary, rest = argv[4], argv[5:]
    elif host == "copilot-cli":
        # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh BINARY -p PROMPT ...: its prompt and
        # output are the orchestrator's. On Windows /usr/bin/python3 -I agent_start.py NODE
        # index.js -p PROMPT ... (its package on Haskap's pinned Node, its stream kept by the
        # system Python: copilot_cli_adapter.runner.program_line, claude_code_adapter's
        # streamed): its package kept as its first control, as Roo Code's launcher.
        if len(argv) >= 7 and argv[1] == "-I" and Path(argv[2]).name == "agent_start.py" \
                and Path(argv[4]).name == "index.js" and argv[5] == "-p":
            binary, rest = argv[3], argv[4:]
        elif argv[:2] != ["/bin/sh", "-c"] or len(argv) < 7 or argv[5] != "-p":
            raise ValueError("GitHub Copilot CLI's adapter launch is not the one this reads")
        else:
            binary, rest = argv[4], argv[5:]
    elif host == "pi":
        # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh NODE CLI -p --mode json ... PROMPT: its
        # program (CLI) is kept as its first control, on the pinned Node.
        if argv[:2] != ["/bin/sh", "-c"] or len(argv) < 7 or not argv[5].endswith("cli.js"):
            raise ValueError("pi's adapter launch is not the one this reads")
        binary, rest = argv[4], argv[5:-1]
    else:
        raise ValueError(f"no host agent {host!r}")
    with_value, alone = _PER_RUN[host]
    kept: list[str] = []
    i = 0
    while i < len(rest):
        a = rest[i]
        takes = a in _VALUED[host]
        if a not in with_value and a not in alone:
            kept.append(a)
            if takes:
                kept.append(rest[i + 1])
        i += 2 if takes else 1
    if host == "codex" and "-m" in rest:
        # (A call that names no model runs the run's, not Codex's own default: a "-m" of the
        # orchestrator's goes before it.)
        kept += ["-c", f"model={json.dumps(rest[rest.index('-m') + 1])}"]
    return binary, tuple(kept)


# Returns: What its adapter's launch ``argv`` of ``host`` starts its binary with: on Windows,
#   Codex's MCP servers' program (/usr/bin/python3 -I codex_mcp_stdio_http.py SPEC --, which
#   serves them over HTTP: Codex starts no stdio MCP server in an AppContainer); on Linux,
#   goose's relay (/usr/bin/python3 -I grant_relay.py ... --, which holds the grant so no
#   program goose starts can read it); else ().
def _launch_prefix(host: str, argv: list[str]) -> tuple[str, ...]:
    if host == "codex" and argv[:2] == ["/usr/bin/python3", "-I"] and "--" in argv:
        return tuple(argv[:argv.index("--") + 1])
    if host == "goose" and argv[1:2] == ["-I"] and Path(argv[2]).name == "grant_relay.py":
        return tuple(argv[:argv.index("--") + 1])
    return ()


# Returns: ``hooks`` when an orchestrator's adapter may add them: a mapping of events of
#   EXTRA_HOOK_EVENTS to lists of {"matcher", "hooks": [{"type": "command", "command",
#   "timeout", "shell": "powershell" (how a hook runs on Windows)}]} entries, nothing else.
# Errors: ValueError naming what is not allowed.
def _checked_hooks(hooks: dict) -> dict:
    if not isinstance(hooks, dict):
        raise ValueError("added hooks are a mapping of hook events to entries")  # noqa: TRY004 (callers catch ValueError)
    for event, entries in hooks.items():
        if event not in EXTRA_HOOK_EVENTS:
            raise ValueError(f"an orchestrator's adapter may not add {event!r} hooks: only "
                             f"{', '.join(sorted(EXTRA_HOOK_EVENTS))}")
        if not isinstance(entries, list):
            raise ValueError(f"the {event} hooks are a list of entries")  # noqa: TRY004 (callers catch ValueError)
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) - {"matcher", "hooks"} \
                    or not isinstance(entry.get("matcher", ""), str) \
                    or not isinstance(entry.get("hooks"), list):
                raise ValueError(f"a {event} hook entry is {{'matcher', 'hooks'}} only")
            for h in entry["hooks"]:
                if not isinstance(h, dict) or set(h) - {"type", "command", "timeout", "shell"} \
                        or h.get("shell", "powershell") != "powershell" \
                        or h.get("type") != "command" or not isinstance(h.get("command"), str) \
                        or not isinstance(h.get("timeout", 60), int):
                    raise ValueError(f"a {event} hook is a command hook "
                                     "({'type', 'command', 'timeout', 'shell': 'powershell'}) "
                                     "only")
    return hooks


# The hook events an orchestrator's adapter may add to Gemini CLI's (Gas City's own workflow:
# its session start, compression and turn hooks); never BeforeTool, where Haskap's check is.
GEMINI_EXTRA_HOOK_EVENTS = frozenset({"SessionStart", "SessionEnd", "PreCompress",
                                      "BeforeAgent", "AfterAgent", "AfterTool", "Notification"})


# Adds ``hooks`` (Gemini CLI's own form: {event: [{"matcher", "hooks": [{"type": "command",
#   "command", "timeout"?}]}]}) to its adapter's settings file at ``path``, after Haskap's own,
#   and the hooks named ``disable`` (by their command, as Gemini CLI names a hook) to its
#   hooksConfig.disabled.
# Errors: ValueError when an event or hook is not one an orchestrator may add.
def gemini_with_hooks(path: Path, hooks: dict, disable: tuple[str, ...] = ()) -> None:
    for event, entries in hooks.items():
        if event not in GEMINI_EXTRA_HOOK_EVENTS:
            raise ValueError(f"an orchestrator's adapter may not add Gemini CLI {event!r} "
                             f"hooks: only {', '.join(sorted(GEMINI_EXTRA_HOOK_EVENTS))}")
        for entry in entries if isinstance(entries, list) else [None]:
            if not isinstance(entry, dict) or set(entry) - {"matcher", "hooks"} \
                    or not isinstance(entry.get("hooks"), list) or not all(
                        isinstance(h, dict) and h.get("type") == "command"
                        and isinstance(h.get("command"), str)
                        and not set(h) - {"type", "command", "timeout", "name"}
                        for h in entry["hooks"]):
                raise ValueError(f"a Gemini CLI {event} hook entry is "
                                 "{'matcher', 'hooks': [command hooks]} only")
    settings = json.loads(path.read_text(encoding="utf-8"))
    own = settings.setdefault("hooks", {})
    for event, entries in hooks.items():
        own[event] = [*own.get(event, []), *entries]
    cfg = settings.setdefault("hooksConfig", {})
    cfg["disabled"] = list(dict.fromkeys([*cfg.get("disabled", []), *disable]))
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


# The hook events an orchestrator's adapter may add to GitHub Copilot CLI's (Gas City's own
# workflow: its session start, compaction and prompt hooks), in its own names; never
# preToolUse or permissionRequest, where Haskap's check is (as PreToolUse).
COPILOT_EXTRA_HOOK_EVENTS = frozenset({"sessionStart", "sessionEnd", "userPromptSubmitted",
                                       "preCompact", "postToolUse", "agentStop",
                                       "subagentStop", "errorOccurred"})


# Adds ``hooks`` (GitHub Copilot CLI's own form: {event: [{"type": "command", "bash",
#   "timeoutSec"?}]}) to its adapter's user settings at ``path``, after Haskap's own.
# Errors: ValueError when an event or hook is not one an orchestrator may add.
def copilot_with_hooks(path: Path, hooks: dict) -> None:
    for event, entries in hooks.items():
        if event not in COPILOT_EXTRA_HOOK_EVENTS:
            raise ValueError(f"an orchestrator's adapter may not add GitHub Copilot CLI "
                             f"{event!r} hooks: only "
                             f"{', '.join(sorted(COPILOT_EXTRA_HOOK_EVENTS))}")
        for h in entries if isinstance(entries, list) else [None]:
            if not isinstance(h, dict) or h.get("type") != "command" \
                    or not isinstance(h.get("bash"), str) or set(h) - {"type", "bash",
                                                                        "timeoutSec"}:
                raise ValueError(f"a GitHub Copilot CLI {event} hook is "
                                 "{'type': 'command', 'bash', 'timeoutSec'} only")
    settings = json.loads(path.read_text(encoding="utf-8"))
    own = settings.setdefault("hooks", {})
    for event, entries in hooks.items():
        own[event] = [*own.get(event, []), *entries]
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


# Returns: The command line of every hook in GitHub Copilot CLI's user ``settings`` (its own
#   form's "bash", Claude Code's form's "command"), as its bash is given each (`-c LINE`).
def copilot_hook_lines(settings: dict) -> tuple[str, ...]:
    out: list[str] = []
    for entries in (settings.get("hooks") or {}).values():
        for e in entries or []:
            for h in [e, *(e.get("hooks") or [])] if isinstance(e, dict) else []:
                line = h.get("bash") or h.get("command") if isinstance(h, dict) else None
                if isinstance(line, str) and h.get("type") == "command":
                    out.append(line)
    return tuple(dict.fromkeys(out))


# Returns: The bash an interactive GitHub Copilot CLI runs every command and hook through
#   (COPILOT_BASH_PATH), written as ``folder``/bash: a hook of its user settings, Haskap's alone
#   (``hooks``, their exact command lines, given as `--norc --noprofile -c LINE` with the
#   COPILOT_HOOK_DEPTH only its hook runner sets), runs in ``confined`` (Haskap's confined
#   shell); every other command line (its tool's commands, a project's own hooks) is checked
#   first (Haskap's checked shell, injail/checked_shell.py).
def copilot_terminal_shell(folder: Path, confined: Path, hooks: tuple[str, ...]) -> Path:
    checked = Path(__file__).resolve().parent / "injail" / "checked_shell.py"
    lines = ["#!/bin/sh",
             ("# Written by Haskap (adapters/_shared/host_agents.py): an interactive GitHub "
              "Copilot CLI's"),
             ("# bash; Haskap's own hooks run confined, every other command line is checked "
              "first.")]
    if hooks:
        lines += [('if [ -n "${COPILOT_HOOK_DEPTH:-}" ] && [ "$#" = 4 ] && [ "$1" = --norc ] '
                   '&& [ "$2" = --noprofile ] && [ "$3" = -c ]; then'),
                  '  case "$4" in',
                  f'    {"|".join(shlex.quote(h) for h in hooks)})',
                  f'      exec {shlex.quote(str(confined))} "$@";;',
                  "  esac",
                  "fi"]
    lines.append(f'exec {_helper(checked)} "$@"')
    return safe_write_program(Path(folder) / "bash", "\n".join(lines) + "\n")


# Returns: The shell GitHub Copilot CLI's own terminal (its adapter's) runs every line in
#   (COPILOT_BASH_PATH, and SHELL for its "!" lines), written in ``folder``: a hook of its user settings, Haskap's alone
#   (``hooks``, their exact command lines), runs as it is; every other line (its tool's commands, a
#   project's own hooks) is checked first, one its hook had checked not again
#   (injail/gemini_shell.py). Every program its tree starts is checked as it starts too, so it has
#   the name the check knows it by (harness.entries.risk_service.own_line).
def copilot_own_shell(folder: Path, hooks: tuple[str, ...]) -> Path:
    from harness.entries.risk_service import OWN_SHELL

    injail, folder = Path(__file__).resolve().parent / "injail", Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    known = folder / "known.json"
    known.write_text(json.dumps({"lines": list(hooks), "starts": True}), encoding="utf-8")
    line = ["/usr/bin/python3", "-I", str(injail / "gemini_shell.py"), str(injail), str(known)]
    return safe_write_program(folder / OWN_SHELL, "\n".join([
        "#!/bin/sh", "# Written by Haskap (adapters/_shared/host_agents.py).",
        f'exec {shlex.join(line)} "$@"']) + "\n")


# The hook events an orchestrator's adapter may add to Kimi CLI's (Gas City's own workflow: its
# session start); never PreToolUse, where Haskap's check is, or a permission request.
KIMI_EXTRA_HOOK_EVENTS = frozenset({"SessionStart", "SessionEnd", "UserPromptSubmit",
                                    "PostToolUse", "Stop", "PreCompact", "Notification"})
# The module of Kimi CLI that runs its hooks (asyncio.create_subprocess_shell): the only caller
# whose shell lines its grant guard leaves to /bin/sh in its terminal (its hooks are Haskap's
# alone, from its read-only configuration).
KIMI_HOOKS_MODULE = "kimi_cli.hooks.runner"


# Adds ``hooks`` (Kimi CLI's own form: [{"event", "command", "matcher"?, "timeout"?}]) to its
#   adapter's configuration file at ``path``, after Haskap's own.
# Errors: ValueError when an event or hook is not one an orchestrator may add.
def kimi_with_hooks(path: Path, hooks) -> None:
    if not isinstance(hooks, list):
        raise ValueError("added Kimi CLI hooks are a list of {'event', 'command', ...}")  # noqa: TRY004 (callers catch ValueError)
    out = []
    for h in hooks:
        if not isinstance(h, dict) or set(h) - {"event", "command", "matcher", "timeout"} \
                or not isinstance(h.get("command"), str) \
                or not isinstance(h.get("timeout", 30), int):
            raise ValueError("a Kimi CLI hook is {'event', 'command', 'matcher', 'timeout'} "
                             "only")
        if h.get("event") not in KIMI_EXTRA_HOOK_EVENTS:
            raise ValueError(f"an orchestrator's adapter may not add Kimi CLI "
                             f"{h.get('event')!r} hooks: only "
                             f"{', '.join(sorted(KIMI_EXTRA_HOOK_EVENTS))}")
        out += ["", "[[hooks]]", f"event = {json.dumps(h['event'])}",
                *([f"matcher = {json.dumps(str(h['matcher']))}"] if "matcher" in h else []),
                f"command = {json.dumps(h['command'])}",
                f"timeout = {int(h.get('timeout', 30))}"]
    with path.open("a", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


# Adds ``dirs`` (folders relative to the project) to Kimi CLI's skills folders in its adapter's
#   configuration file at ``path`` (its extra_skill_dirs, a top-level key: before the first
#   table).
def kimi_with_skill_dirs(path: Path, dirs) -> None:
    import re
    import tomllib

    text = path.read_text(encoding="utf-8")
    table = re.search(r"^\[", text, re.MULTILINE)
    top = text[:table.start()] if table else text
    wanted = [str(d) for d in dirs]
    own = re.search(r"^extra_skill_dirs[ \t]*=", top, re.MULTILINE)
    if own:
        # Its own key is kept in place, the folders added to its list (it may span lines).
        lines = top[own.start():].splitlines(keepends=True)
        for n in range(1, len(lines) + 1):
            chunk = "".join(lines[:n])
            try:
                have = tomllib.loads(chunk).get("extra_skill_dirs")
            except ValueError:
                continue
            merged = [*have, *(d for d in wanted if d not in have)] \
                if isinstance(have, list) else wanted
            line = f"extra_skill_dirs = {json.dumps(merged)}\n"
            path.write_text(text[:own.start()] + line + text[own.start() + len(chunk):],
                            encoding="utf-8")
            return
        raise ValueError("Kimi CLI's configuration has an extra_skill_dirs this cannot read")
    line = f"extra_skill_dirs = {json.dumps(wanted)}\n"
    at = table.start() if table else len(text)
    if not table and text and not text.endswith("\n"):
        line = "\n" + line
    path.write_text(text[:at] + line + text[at:], encoding="utf-8")


# Returns: Claude Code's control flags ``flags`` with ``hooks`` (checked by _checked_hooks)
#   added to the hooks of the one --settings they pass, after Haskap's own, which are kept
#   whole and first.
# Errors: ValueError when the hooks are not allowed, or the flags pass no settings.
def with_hooks(flags: tuple[str, ...], hooks: dict) -> tuple[str, ...]:
    _checked_hooks(hooks)
    out = list(flags)
    if "--settings" not in out:
        raise ValueError("Claude Code's adapter passes no settings to add hooks to")
    at = out.index("--settings") + 1
    settings = json.loads(out[at])
    own = settings.setdefault("hooks", {})
    for event, entries in hooks.items():
        own[event] = [*own.get(event, []), *entries]
    out[at] = json.dumps(settings)
    return tuple(out)


# Claude Code settings that are not Haskap's (an orchestrator's own, a project's) given through
# Haskap's controls: permission rules (with_permissions, claude_allow_rules) and other settings
# (with_settings, CLAUDE_GIVEN_SETTINGS, CLAUDE_COMMAND_SETTINGS, CLAUDE_NOT_GIVEN,
# claude_env_given), kept in injail/claude_settings.py, which Haskap's session-start step in an
# orchestrator's jail runs too (injail/claude_project_mcp.py: each session's own project
# settings).
from adapters._shared.injail.claude_settings import (  # noqa: F401
    _ENV_NAMES,
    _ENV_PREFIXES,
    _ENV_TUNING,
    CLAUDE_COMMAND_SETTINGS,
    CLAUDE_GIVEN_SETTINGS,
    CLAUDE_NOT_GIVEN,
    _claude_tools,
    claude_allow_rules,
    claude_env_given,
    with_permissions,
    with_settings,
)
from harness.runtime import file_lock

# Options an orchestrator may not pass to a host agent, because they would replace a control
# its adapter set (a host takes a repeated option's last value, so passing them after the
# adapter's would win): each is dropped from the orchestrator's arguments, with its value.
# Per-run options (the prompt, the model, a turn limit) pass, and so does --add-dir: the
# jail bounds every path, and with no setting sources an added folder brings no settings.
_OVERRIDES = {
    "claude-code": (("--setting-sources", "--settings", "--mcp-config", "--disallowedTools",
                     "--disallowed-tools", "--allowedTools", "--allowed-tools",
                     "--permission-mode", "--tools", "--plugin-dir",
                     "--permission-prompt-tool"),
                    ("--strict-mcp-config", "--dangerously-skip-permissions",
                     "--allow-dangerously-skip-permissions")),
    "codex": (("-c", "--config", "-p", "--profile", "-s", "--sandbox", "--enable",
               "--disable"),
              ("--ignore-user-config", "--dangerously-bypass-hook-trust")),
    # Its model is the run's (the only one its configuration names), its permissions Haskap's,
    # and it never attaches to a server of anyone else's.
    # (--server: another server than its own; --auto: approvals its adapter's rules give.)
    "opencode": (("--model", "-m", "--agent", "--port", "--hostname", "--attach", "--server"),
                 ("--dangerously-skip-permissions", "--auto")),
    # Its provider and model are the run's (its models.json names only those), its extensions
    # Haskap's alone, its skills only those Haskap gives, and a project's own resources never
    # trusted (Headless's --provider/--model, an orchestrator's --approve).
    "pi": (("--provider", "--model", "--models", "--api-key", "-e", "--extension", "--skill",
            "--prompt-template", "--theme"), ("--approve", "-a")),
    # Its provider and model are the run's, its only extension its built-in developer tools
    # (an orchestrator's added extensions, a recipe of its own or a profile are refused).
    "goose": (("--provider", "--model", "--with-builtin", "--with-extension",
               "--with-remote-extension", "--with-streamable-http-extension", "--recipe",
               "--sub-recipe"), ("--profile",)),
    # Its model is the run's, its approvals Haskap's check (yolo, every shell command checked),
    # its MCP servers Haskap's alone, no extension, never in a worktree or sandbox of its own
    # (Haskap's jail is its sandbox), and never another ACP or editor mode.
    "gemini-cli": (("-m", "--model", "--approval-mode", "--allowed-mcp-server-names", "-e",
                    "--extensions", "--allowed-tools", "-w", "--worktree"),
                   ("-y", "--yolo", "-s", "--sandbox", "--experimental-acp",
                    "--experimental-zed-integration")),
    # Its model is the run's (by the proxy's route, with Aider's own settings for it: no other
    # model, key, base URL or settings file of the orchestrator's), its history files its
    # adapter's, its update, analytics, clipboard and GUI switches off.
    "aider": (("--model", "--weak-model", "--editor-model", "--openai-api-key",
               "--anthropic-api-key", "--openai-api-base", "--openai-api-type",
               "--openai-api-version", "--openai-api-deployment-id", "--openai-organization-id",
               "--set-env", "--api-key", "--model-settings-file", "--model-metadata-file",
               "--chat-history-file", "--input-history-file", "--analytics-log",
               "--analytics-posthog-host", "--analytics-posthog-project-api-key",
               "--haskap-options"),
              ("--analytics", "--no-analytics-disable", "--check-update", "--just-check-update",
               "--install-main-branch", "--upgrade", "--update", "--gui", "--browser",
               "--copy-paste", "--apply-clipboard-edits", "--4", "-4", "--4o", "--mini",
               "--4-turbo", "--35turbo", "--35-turbo", "--3", "-3", "--deepseek",
               "--o1-mini", "--o1-preview", "--sonnet", "--haiku", "--opus")),
    # Its sign-in, key, base URL and model are the run's (an advisor or fallback model of its
    # own never), its approvals its settings' (YOLO asked for on its command line would run a
    # project's own hooks after Haskap's check), its MCP servers Haskap's alone, no extension,
    # never with its hooks off (--bare, --safe-mode), in a worktree, sandbox, proxy or
    # telemetry of its own, and never another ACP mode.
    "qwen-code": (("-m", "--model", "--approval-mode", "--auth-type", "--openai-api-key",
                   "--openai-base-url", "--allowed-mcp-server-names", "--mcp-config", "-e",
                   "--extensions", "--allowed-tools", "--worktree", "--advisor",
                   "--fallback-model", "--sandbox-image", "--proxy", "--telemetry-target",
                   "--telemetry-otlp-endpoint", "--telemetry-otlp-protocol",
                   "--telemetry-outfile", "--openai-logging-dir", "--channel"),
                  ("-y", "--yolo", "-s", "--sandbox", "--bare", "--safe-mode", "--insecure",
                   "--acp", "--experimental-acp", "--telemetry", "--telemetry-log-prompts",
                   "--openai-logging")),
    # Its model, its MCP servers and its tool list are the run's (its adapter's), its
    # plugins, extensions and GitHub servers none, its folder never trusted (that would run a
    # project's own hooks and MCP servers after Haskap's check), never a remote session, its
    # fleet of sub-agents, a gist or session sync to GitHub, or its server modes.
    "copilot-cli": (("--model", "--additional-mcp-config", "--available-tools",
                     "--excluded-tools", "--plugin-dir", "--extension-sdk-path", "--connect",
                     "--mcp-github-auth", "--add-github-mcp-tool", "--add-github-mcp-toolset",
                     "--enable-mcp-server", "--secret-env-vars", "--auto-tier", "-C",
                     "--log-dir"),
                    ("--trust-folder", "--fleet", "--share-gist", "--sync-session",
                     "--enable-all-github-mcp-tools", "--acp", "--headless", "--stdio",
                     "--experimental", "--auto-update")),
    # Its configuration, model, agent file and MCP servers are the run's (its adapter's: its
    # one provider at Haskap's proxy, Haskap's check its only hook, its own web tools off), and
    # never its server modes (ACP, Wire).
    "kimi-cli": (("--config", "--config-file", "--model", "-m", "--agent", "--agent-file",
                  "--mcp-config-file", "--mcp-config"),
                 ("--acp", "--wire")),
    # Its provider, key and model are the run's, its terminal shell Haskap's checked shell, its
    # extension bundle its own; its approvals are Haskap's check (--require-approval would ask
    # a person no one is there to be); and its storage is its adapter's, read-only where it
    # holds settings: --ephemeral (a fresh temporary folder each call, which Haskap's settings
    # could not be given in and the agent could write MCP settings into) is dropped, and it
    # keeps nothing from one call to the next either (its state and secrets files read-only).
    "roo-cli": (("--provider", "-k", "--api-key", "-m", "--model", "--terminal-shell", "-e",
                 "--extension"),
                ("--ephemeral", "-a", "--require-approval")),
}


# Returns: The sh lines that rebuild "$@" without ``host``'s _OVERRIDES and the valued
#   ``more`` and lone ``more_alone`` (each valued option with its value, written apart, as
#   --opt=value, or attached to its short form: -cvalue).
def _drop_overrides(host: str, more: tuple[str, ...] = (),
                    more_alone: tuple[str, ...] = ()) -> list[str]:
    valued, alone = _OVERRIDES[host]
    valued, alone = (*valued, *more), (*alone, *more_alone)
    joined = "|".join(valued)
    eq = "|".join([*(f"{v}=*" for v in valued),
                   *(f"{v}?*" for v in valued if len(v) == 2 and v[1] != "-")])
    return ["skip=0",
            'for a do shift; if [ "$skip" = 1 ]; then skip=0; continue; fi',
            (f'  case "$a" in {joined}) skip=1; continue;; '
             f'{eq}|{"|".join(alone)}) continue;; esac'),
            '  set -- "$@" "$a"',
            "done"]


# Returns: The sh lines that refuse (exit 64, naming ``name``) a call in which any word of its
#   arguments that is no option and no valued option's value is one of ``refused``: its
#   subcommand, wherever the options before it put it (`gemini --yolo extensions install`).
#   ``valued`` are the options that take the next word (--opt=value and -ovalue are one word);
#   any other option is taken to be alone, so a word after an unknown option is looked at too,
#   and a word after `--` always is.
def _refuse_subcommands(name: str, valued, refused) -> list[str]:
    take = "|".join(shlex.quote(v) for v in sorted(valued))
    return ["wtake=0; wrest=0",
            "for a do",
            '  if [ "$wtake" = 1 ]; then wtake=0; continue; fi',
            '  if [ "$wrest" = 0 ]; then case "$a" in',
            "    --) wrest=1; continue;;",
            *([f"    {take}) wtake=1; continue;;"] if take else []),
            "    -*) continue;;",
            "  esac; fi",
            f'  case "$a" in {"|".join(refused)})',
            f'    echo "{name} $a is not offered in this sandbox" >&2; exit 64;;',
            "  esac",
            "done"]


# The wrapper's text for ``h``: its environment set, then its binary started with its
# controls and the orchestrator's arguments, less any that would replace a control
# (_OVERRIDES). Claude Code's flags apply to a headless run (-p/--print), and with
# ``h.interactive`` to an interactive session too (its maintenance subcommands refused, its
# terminal variables kept for the session's own terminal); Codex's apply to `codex exec`;
# a version or help check runs as asked, still with the environment; any other use is refused.
# The option Codex's relay wrapper passes its jail's launcher the checked copy by (launcher_text).
SKILLS_HOME_OPTION = "--haskap-skills-home"


# Returns: The launcher Codex's own jail starts in its place when it is given rendered skills:
#   `codex exec` alone (a version or help check too), its home the checked copy the relay names
#   (SKILLS_HOME_OPTION), which must be one of Haskap's under ``offered`` (call-<n>, with its
#   .agents/skills), else nothing starts; the commands Codex runs keep the jail's real HOME.
def launcher_text(binary: Path, offered: Path) -> str:
    # (The folder of checked copies with its separator, as the relay names a copy in it:
    # Windows' own path there, with backslashes.)
    codex, root = shlex.quote(str(binary)), shlex.quote(os.path.join(str(Path(offered)), ""))
    refuse = ('{ echo "codex: Haskap has not checked this call\'s skills, so Codex was not '
              'started" >&2; exit 64; }')
    return "\n".join([
        "#!/bin/sh",
        "# Written by Haskap for this run (adapters/_shared/host_agents.py): Codex in a jail",
        "# of its own, with only the skills Haskap checked for this call as its home's.",
        'case "$1" in',
        f'  --version|-v|-V|-h|--help) exec {codex} "$1";;',
        "  exec) shift;;",
        ('  *) echo "codex ${1:-(interactive)} is not offered in this sandbox: only codex exec"'
        " >&2; exit 64;;"),
        "esac",
        "home= take=",
        'for a do shift',
        '  if [ -n "$take" ]; then home=$a; take=; continue; fi',
        f'  if [ "$a" = {SKILLS_HOME_OPTION} ]; then take=1; continue; fi',
        '  set -- "$@" "$a"',
        "done",
        f'case "$home" in {root}call-[0-9]*) ;; *) {refuse};; esac',
        # (call-<n>, or call-<n>.codex: a copy of it for Codex alone, outside the plugin
        # folder, whose manifest would make Codex name each skill "<plugin>:<name>".)
        # (The root quoted in the pattern, so a backslash of a Windows path is its own.)
        f'n=${{home#{root}call-}}; n=${{n%.codex}}',
        f'case "$n" in *[!0-9]*|"") {refuse};; esac',
        f'[ -d "$home/.agents/skills" ] || {refuse}',
        'real_home=$HOME; export HOME="$home"',
        f'exec {codex} exec -c "shell_environment_policy.set.HOME=\\"$real_home\\"" "$@"',
    ]) + "\n"


# Writes the launcher of Codex's own jail (launcher_text, for ``binary`` and ``offered``) as
#   ``path``, as safe_write_program. Returns: what the jail starts: ``path``, or on Windows,
#   where only a program starts by its path, ``path``.exe beside it, which runs its sh text by
#   BusyBox's sh (as a wrapper is run there: write_wrapper).
def write_launcher(path: Path, binary: Path, offered: Path) -> Path:
    written = safe_write_program(path, launcher_text(binary, offered))
    if sys.platform != "win32":
        return written
    from harness.platform.windows import windows_launcher

    return windows_launcher.write_command(path.with_suffix(".exe"),
                                          [str(_busybox()), "sh", str(written)],
                                          _system_python(), private=True)


def wrapper_text(h: Hosted) -> str:
    if h.own_jail:
        # Its grant and its way out are in its own jail, not here: this only asks Haskap to
        # start it there (harness.entries.agent_jails checks the request as the lines below
        # would).
        client = Path(__file__).resolve().parent / "injail" / "agent_client.py"
        relay = f"/usr/bin/python3 -I {shlex.quote(str(client))} {h.command}"
        checked: list[str] = []
        if h.launcher is not None:
            # Codex with rendered skills: Haskap checks and records this call's folder here
            # first, and its jail's launcher is told the checked copy to give Codex.
            skills = Path(__file__).resolve().parent / "injail" / "skills_client.py"
            checked = ['if [ "$1" = exec ] || [ "$1" = e ]; then shift',
                       (f"  home=$(/usr/bin/python3 -I {shlex.quote(str(skills))} "
                        f"{shlex.quote(h.rendered_skills)} --for codex) || exit 64"),
                       f'  exec {relay} exec {SKILLS_HOME_OPTION} "$home" "$@"',
                       "fi"]
        return "\n".join([
            "#!/bin/sh",
            f"# Written by Haskap for this run (adapters/_shared/host_agents.py): {h.host}",
            "# runs in a jail of its own; this asks Haskap to start it there.",
            *checked,
            f'exec {relay} "$@"']) + "\n"
    terminal = {k: v for k, v in h.env.items() if h.interactive and k in _TERMINAL_ENV}
    env = {k: v for k, v in h.env.items() if k not in terminal}
    if sys.platform == "win32":
        # (On Windows with the Node options the jail gives every Node program, after its
        # adapter's own: _node_options.)
        env["NODE_OPTIONS"] = _node_options(env.get("NODE_OPTIONS", ""))
    lines = ["#!/bin/sh",
             f"# Written by Haskap for this run (adapters/_shared/host_agents.py): {h.host},",
             "# its pinned binary with the controls its own adapter gives it.",
             # Whatever the orchestrator's environment would load into the agent's own process
             # or its shell (a library, startup code, Node options) is cleared; its adapter's
             # own variables below are set after (Roo Code's NODE_OPTIONS is one, and on
             # Windows the jail's own Node options).
             "unset NODE_OPTIONS LD_PRELOAD LD_LIBRARY_PATH BASH_ENV",
             # (On Windows a variable is one whatever the case of its name, but BusyBox's sh
             # keeps one it was given in another case (COMSPEC, as Python's environment names
             # it for a Python orchestrator) beside the one set below (ComSpec), and Node then
             # reads the one given: Qwen Code's shell would be cmd, not its adapter's. So the
             # one given is cleared first.)
             *([f"unset {' '.join(_given_cases(env))}"] if _given_cases(env) else []),
             # OpenCode reads its settings from OPENCODE_* variables too (OPENCODE_PERMISSION,
             # as Bernstein sets it, would replace its adapter's permission rules): every one
             # the orchestrator set is cleared, then its adapter's own are set.
             *(["unset $(env | sed -n 's/^\\(OPENCODE_[A-Za-z0-9_]*\\)=.*/\\1/p')"]
               if h.host == "opencode" else []),
             # A grant token from the orchestrator's own variable, never written here; where
             # the orchestrator gave its agent a filtered environment without it (Bernstein's),
             # from the orchestrator's own process (injail/host_grant.py). On Windows a socket
             # of the jail's /run (Haskap's check, its meter) is where the jail's environment
             # says (JAIL_PLACES): a Windows jail has no /run, and rewrites only its
             # environment, never this file. So is its way out's address (PROXY_ADDR_ENV), as
             # the jail picks its port there.
             "export " + " ".join(
                 f'{k}="${{{h.env_refs[k]}:-$({_host_grant(h.env_refs[k])})}}"'
                 if k in h.env_refs else
                 f'{k}="${{{k}:-{v}}}"' if sys.platform == "win32" and k in JAIL_PLACES
                 and v.startswith("/run/") and v == shlex.quote(v)
                 else f"{k}={_word(v)}"
                 for k, v in sorted(env.items()))]
    if h.host == "goose":
        # Its relay holds the grants (exported above under the names it takes): the
        # orchestrator's own variables of them are no program's behind it.
        lines.append(f"unset {HOST_GRANT_ENV} {HOST_SEARCH_ENV}")
    if h.interactive and "PATH" in env:
        # A session in an orchestrator's pane runs the orchestrator's own programs (Gas City's
        # gc, its beads), as each role's prompt says: its PATH is its adapter's, then the
        # orchestrator's, less the folder of these wrappers (an agent does not start agents).
        lines[-1:-1] = [('set -f; _hx=; IFS=:; for d in $PATH; do '
                         f'[ "$d" = {shlex.quote(str(h.bin_dir))} ] || _hx="$_hx${{_hx:+:}}$d"; '
                         'done; unset IFS; set +f')]
        lines.append('PATH="$PATH${_hx:+:$_hx}"; unset _hx')
    own = (*h.flags, "--model", h.pin_model) if h.pin_model else h.flags
    pinned = ("--model",) if h.pin_model else ()
    flags = " ".join(_word(f) for f in own)
    binary = " ".join(shlex.quote(str(x)) for x in (*h.prefix, h.binary))
    # Haskap's session-start step (Hosted.project_session): each session given its own folder's
    # project configuration, through Haskap's controls, where the step's mark is (OpenCode's as
    # a configuration of its own: ``content``).
    start, smark, content = "", "", []
    if h.project_session is not None:
        step = shlex.quote(str(Path(__file__).resolve().parent / "injail" / "project_session.py"))
        told = shlex.quote(json.dumps(h.project_session, separators=(",", ":")))
        start, smark = f"/usr/bin/python3 -I {step} {told} -- ", f" {PROJECT_SESSION_MARK}"
        # (Told its own arguments: a folder named to its terminal, `opencode <dir>`, is the
        # folder whose configuration it is given.)
        # (It prints the sh that exports its configuration, OPENCODE_CONFIG_CONTENT, and the
        # variables that have its plugins checked as they load: eval'd here.)
        content = [f'given=$(/usr/bin/python3 -I {step} {told} --opencode "$@") || exit 64',
                   'eval "$given"']
    # On the Claude plan: the sign-in asked for first, when Haskap's socket for it is there.
    held = ""
    if h.signin:
        client = Path(__file__).resolve().parent / "injail" / "signin_hold.py"
        # Where the jail has it: SIGNIN_SOCKET, or (a Mac jail, which has no /run) where its
        # environment says it really is (harness.entries.signin_hold.SOCKET_ENV). Read as the
        # wrapper runs: it is written before the broker makes the jail's environment.
        sock = f'"${{{SIGNIN_SOCKET_ENV}:-{SIGNIN_SOCKET}}}"'
        # (On Windows BusyBox's sh sees a Unix socket as a file, not as a socket: -e.)
        kind = "-e" if sys.platform == "win32" else "-S"
        held = (f"[ {kind} {sock} ] && [ -x /usr/bin/python3 ] && exec /usr/bin/python3 -I "
                f"{shlex.quote(str(client))} {sock} -- ")
    # Claude Code with its sessions' project MCP servers (Hosted.project_mcp): Haskap's helper
    # first, which puts those it gives, through Haskap's controls, where its mark is.
    mark: tuple[str, ...] = ()
    if h.host == "claude-code" and h.project_mcp:
        helper = Path(__file__).resolve().parent / "injail" / "claude_project_mcp.py"
        mark = (PROJECT_MCP_MARK,)
        binary = (f"/usr/bin/python3 -I {shlex.quote(str(helper))} "
                  f"{shlex.quote(json.dumps(h.project_mcp))} -- {binary}")
        flags = " ".join(shlex.quote(f) for f in (*own, *mark))
    if h.host == "claude-code" and h.interactive:
        tail = _last_single(own)[len(own):]
        flags = " ".join(shlex.quote(f) for f in (*own, *mark, *tail))
        lines += ['case "$1" in',
                  f'  --version|-v|-h|--help) exec {shlex.quote(str(h.binary))} "$1";;',
                  "esac",
                  # (-p alone, its prompt a word of its own that is looked at too.)
                  *_refuse_subcommands("claude", _VALUED["claude-code"] - {"-p"}, _SUBCOMMANDS),
                  "headless=0",
                  'for a do case "$a" in -p|--print) headless=1;; esac; done',
                  *(['if [ "$headless" = 1 ]; then export '
                     + " ".join(f"{k}={shlex.quote(v)}" for k, v in sorted(terminal.items()))
                     + "; fi"] if terminal else []),
                  *_drop_overrides("claude-code", (*pinned, *(("--teammate-mode",)
                                                              if h.team_flags else ())))]
        if h.team_flags:
            # Agent teams, only as the orchestrator turned them on for this session (Ralph's
            # --teams): its helper agents on, with the controls of with_team.
            from adapters.claude_code_adapter.runner import BUILTIN_AGENTS_OFF

            team = (*h.team_flags, "--model", h.pin_model)
            words = " ".join(shlex.quote(f) for f in (*team, *mark, *_last_single(team)[len(team):]))
            lines += [f'if [ "${{{TEAMS_ENV}:-}}" = 1 ] && [ "$headless" = 0 ]; then',
                      f"  unset {BUILTIN_AGENTS_OFF}",
                      f"  export CLAUDE_CODE_SUBAGENT_MODEL={shlex.quote(h.pin_model)}",
                      *([f'  {held}{binary} {words} "$@"'] if held else []),
                      f'  exec {binary} {words} "$@"',
                      "fi",
                      f"unset {TEAMS_ENV}"]
        lines += [*([f'{held}{binary} {flags} "$@"'] if held else []),
                  f'exec {binary} {flags} "$@"']
        return "\n".join(lines) + "\n"
    if h.host == "claude-code":
        offer = []
        if h.rendered_skills:
            # The skills the orchestrator wrote for this call, checked and recorded by Haskap
            # first; a refusal stops the call (harness.entries.rendered_skills).
            client = Path(__file__).resolve().parent / "injail" / "skills_client.py"
            offer = [(f"  plugin=$(/usr/bin/python3 -I {shlex.quote(str(client))} "
                      f"{shlex.quote(h.rendered_skills)}) || exit 64")]
        plugin = ' --plugin-dir "$plugin"' if h.rendered_skills else ""
        lines += ["headless=0",
                  'for a do case "$a" in -p|--print) headless=1;; esac; done',
                  'if [ "$headless" = 1 ]; then',
                  *("  " + x for x in _drop_overrides(
                      "claude-code", pinned,
                      ("--no-session-persistence",) if h.keep_sessions else ())),
                  *offer,
                  *([f'  {held}{binary} {flags}{plugin} "$@"'] if held else []),
                  f'  exec {binary} {flags}{plugin} "$@"',
                  "fi"]
    elif h.host == "gemini-cli":
        # Gemini CLI with its adapter's controls (its program, its user folder and settings,
        # its model, its approvals and MCP allow-list), its prompt and output as the
        # orchestrator asks; its commands that change its own configuration (MCP servers,
        # extensions, skills, hooks, models) refused.
        offer = []
        if h.rendered_skills:
            # The skills the orchestrator wrote for this call (.gemini/skills), checked and
            # recorded by Haskap first; Haskap's read-only copy of exactly them is put in their
            # place, where Gemini CLI reads a project's skills (and the skills' own scripts
            # look for them).
            client = Path(__file__).resolve().parent / "injail" / "skills_client.py"
            folder = shlex.quote(h.rendered_skills)
            offer = [(f"skills=$(/usr/bin/python3 -I {shlex.quote(str(client))} "
                      f"{folder} --for gemini) || exit 64"),
                     f'rm -rf -- {folder} && ln -s "$skills" {folder} || exit 64']
        lines += [*_refuse_subcommands("gemini", _VALUED["gemini-cli"], (
                      "mcp", "extensions", "extension", "skills", "skill", "hooks", "hook",
                      "gemma", "models")),
                  # Only its hook runner gives these (its terminal shell tells hooks by them).
                  "unset GEMINI_PLANS_DIR CLAUDE_PROJECT_DIR",
                  *_drop_overrides("gemini-cli"),
                  *offer,
                  # (Its Node options, Haskap's copy of the folder's settings, before its program.)
                  f'exec {start}{binary}{smark} {flags} "$@"']
        return "\n".join(lines) + "\n"
    elif h.host == "qwen-code":
        # Qwen Code with its adapter's controls (its program, its user folder and system
        # settings, its sign-in and model, its MCP allow-list), its prompt and output as the
        # orchestrator asks (Bernstein's `qwen ... PROMPT`, its prompt positional); its
        # commands that change its own configuration or start a server of its own refused.
        lines += [*_refuse_subcommands("qwen", _VALUED["qwen-code"], (
                      "mcp", "memory", "extensions", "extension", "auth", "hooks", "hook",
                      "channel", "board", "serve", "daemon", "attach", "sessions", "agents",
                      "batch", "update", "sandbox", "review", "autofix-pr")),
                  *_drop_overrides("qwen-code"),
                  f'exec {start}{binary}{smark} {flags} "$@"']
        return "\n".join(lines) + "\n"
    elif h.host == "roo-cli":
        # Roo Code CLI with its adapter's controls (its program, its folder and settings, its one
        # provider and model, Haskap's checked shell as its terminal shell), its prompt, output
        # and session as the orchestrator asks (Ralph's `roo --print --ephemeral --prompt-file
        # FILE`), and only in its print mode: its terminal (no TTY here) is not offered, nor its
        # stdin stream mode (each task it is sent there may carry settings of its own, its shell
        # among them). Its subcommands that sign in, upgrade it (`roo upgrade` runs an install
        # script) or list are refused. It is started only in one of its folders (its -w, else
        # the current one; both, when it is given one), each covered so that no custom tool or
        # MCP server can be added there. Every ROO_* variable the orchestrator set is cleared
        # first (ROO_CODE_PROVIDER_URL would replace Haskap's proxy, ROO_CODE_IPC_SOCKET_PATH
        # would open a socket that sends it tasks and settings), with POSTHOG_API_KEY and
        # NODE_OPTIONS, then its adapter's own are set.
        lines.insert(3, "unset $(env | sed -n 's/^\\(ROO_[A-Za-z0-9_]*\\)=.*/\\1/p') "
                        "POSTHOG_API_KEY NODE_OPTIONS")
        # (Its program is its launcher, its first control.)
        program = shlex.quote(h.flags[0])
        # (Each folder as `pwd -P` may give it: _shell_forms.)
        allowed = "|".join(shlex.quote(f) for f in dict.fromkeys(
            g for d in h.workdirs for g in _shell_forms(d)))
        said = ", ".join(str(d) for d in h.workdirs).replace('"', "").replace(
            "$", "").replace("`", "")
        lines += ['case "$1" in',
                  f'  --version|-V|-h|--help) exec {binary} {program} "$1";;',
                  "esac",
                  *_refuse_subcommands("roo", _VALUED["roo-cli"], ("auth", "upgrade", "list")),
                  *_drop_overrides("roo-cli"),
                  "asked=0",
                  'for a do case "$a" in',
                  "  -p|--print) asked=1;;",
                  ('  --stdin-prompt-stream|--signal-only-exit) echo "roo $a is not offered in '
                   'this sandbox" >&2; exit 64;;'),
                  "esac; done",
                  'if [ "$asked" = 0 ]; then',
                  ('  echo "roo (interactive) is not offered in this sandbox: only roo --print" '
                   ">&2; exit 64"),
                  "fi",
                  "folder() {",
                  '  real=$(cd "$1" 2>/dev/null && pwd -P) || real=',
                  f'  case "$real" in {allowed}) ;; *)',
                  (f'    echo "roo: Haskap runs Roo Code here only in {said}, where no custom '
                   'tool or MCP server can be added; not in $1" >&2; exit 64;;'),
                  "  esac",
                  "}",
                  'folder "$PWD"',
                  "take=0",
                  "for a do",
                  '  if [ "$take" = 1 ]; then folder "$a"; take=0; continue; fi',
                  ('  case "$a" in -w|--workspace) take=1;; --workspace=*) '
                   'folder "${a#--workspace=}";; -w?*) folder "${a#-w}";; esac'),
                  "done",
                  f'exec {binary} {flags} "$@"']
        return "\n".join(lines) + "\n"
    elif h.host == "copilot-cli":
        # GitHub Copilot CLI with its adapter's controls (its program, its folder and settings,
        # its offline mode and one provider, its model and MCP servers), its prompt, output and
        # session as the orchestrator asks (Ralph's `copilot --allow-all-tools --output-format
        # json -p PROMPT`, Bernstein's `copilot -p PROMPT -s --allow-all-tools --no-ask-user
        # --model M`); its commands that sign in, change its own configuration, install
        # plugins, skills or servers, update it or start an app or workflow of its own refused.
        # Every COPILOT_* variable the orchestrator set is cleared first (COPILOT_ALLOW_ALL
        # "true" would trust the folder, a provider variable would replace Haskap's proxy), and
        # GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS (a project's extensions in a headless session:
        # the person's to give, by the task's line, as in its own run), then its adapter's own
        # are set.
        lines.insert(3, "unset GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS "
                        "$(env | sed -n 's/^\\(COPILOT_[A-Za-z0-9_]*\\)=.*/\\1/p')")
        lines += [*_refuse_subcommands("copilot", _VALUED["copilot-cli"], (
                      "app", "login", "logout", "config", "update", "plugin", "plugins", "mcp",
                      "skill", "skills", "sandbox", "workflow", "completion", "lsp",
                      "instruction", "memories", "sessions", "init")),
                  *_drop_overrides("copilot-cli"),
                  # Its prompt mode (-p, or a prompt piped in); its terminal only for an
                  # interactive host, and only in its folders (each trusted and covered).
                  "asked=0",
                  'for a do case "$a" in -p|--prompt|--prompt=*) asked=1;; esac; done',
                  '[ -t 0 ] || asked=1']
        if h.interactive:
            allowed = "|".join(shlex.quote(f) for f in dict.fromkeys(
                g for d in h.workdirs for g in _shell_forms(d)))
            said = ", ".join(str(d) for d in h.workdirs).replace('"', "").replace(
                "$", "").replace("`", "")
            lines += ['if [ "$asked" = 0 ]; then',
                      '  real=$(pwd -P)',
                      f'  case "$real" in {allowed or "/nonexistent-haskap"}) ;; *)',
                      (f'    echo "copilot: Haskap runs its terminal here only in {said}, which '
                       'it trusts with nothing of their own that runs unchecked; not in $PWD" '
                       '>&2; exit 64;;'),
                      "  esac",
                      "fi"]
        else:
            lines += ['if [ "$asked" = 0 ]; then',
                      ('  echo "copilot (interactive) is not offered in this sandbox: only '
                       'copilot -p" >&2; exit 64'),
                      "fi"]
        lines.append(f'exec {start}{binary} {flags}{smark} "$@"')
        return "\n".join(lines) + "\n"
    elif h.host == "kimi-cli":
        # Kimi CLI with its adapter's controls (its grant guard and program, its configuration,
        # agent file and MCP servers, its afk mode), its prompt as the orchestrator gives it
        # (Bernstein's `kimi --yolo -c PROMPT`) and its print mode and output as it asks. Its
        # terminal (no prompt) is refused: its shell mode runs a command line with no hook. So
        # is every subcommand (it takes no argument of its own: the first is a subcommand),
        # each of which signs in, changes its own configuration or starts a server or UI of its
        # own. Every KIMI_* variable the orchestrator set is cleared first (KIMI_SHARE_DIR
        # would move its folder), then its adapter's own are set.
        lines.insert(3, "unset $(env | sed -n 's/^\\(KIMI_[A-Za-z0-9_]*\\)=.*/\\1/p')")
        takes = "|".join(sorted(v for v in _VALUED["kimi-cli"]
                                if v not in ("-p", "--prompt", "-c", "--command")))
        # (Its program is its grant guard and module, its first controls.)
        program = " ".join(shlex.quote(f) for f in h.flags[:h.flags.index("kimi_cli") + 1])
        acp_flags = ""
        if h.interactive:
            from adapters.kimi_cli_adapter import runner as kimi

            acp_flags = " ".join(shlex.quote(f) for f in kimi.acp_server_flags(h.flags))
        lines += ['case "$1" in',
                  f'  --version|-V|-h|--help) exec {binary} {program} "$1";;',
                  "esac",
                  *_drop_overrides("kimi-cli"),
                  "take=0; asked=0",
                  "for a do",
                  '  if [ "$take" = 1 ]; then take=0; continue; fi',
                  '  case "$a" in',
                  "    -p|--prompt|-c|--command) asked=1; take=1;;",
                  "    --prompt=*|--command=*|-p?*|-c?*|--print|--quiet) asked=1;;",
                  f"    {takes}) take=1;;",
                  "    -*) ;;",
                  # (An interactive host's ACP server: below.)
                  *(["    acp) acp=1; break;;"] if h.interactive else []),
                  ('    *) echo "kimi $a is not offered in this sandbox: only kimi -p" >&2; '
                   "exit 64;;"),
                  "  esac",
                  "done",
                  # For an interactive host, its ACP server (`kimi [options] acp`, Gas City's
                  # default transport for it), which takes none of its own options: started by
                  # its adapter's launcher, the same grant guard and controls given to every
                  # session it creates as its defaults, Kimi CLI reading the orchestrator's
                  # arguments as it does (adapters/kimi_cli_adapter/shim/haskap_kimi_acp.py).
                  *([f'[ "${{acp:-0}}" = 1 ] && exec {binary} {acp_flags} "$@"']
                    if h.interactive else []),
                  # Its terminal only for an interactive host, whose shell mode's lines its
                  # grant guard sends through Haskap's checked shell (prepare).
                  *([] if h.interactive else [
                      'if [ "$asked" = 0 ]; then',
                      ('  echo "kimi (interactive) is not offered in this sandbox: only kimi -p" '
                       ">&2; exit 64"),
                      "fi"]),
                  f'exec {binary} {flags} "$@"']
        return "\n".join(lines) + "\n"
    elif h.host == "pi":
        # pi with its adapter's controls (its program, its one provider and model, Haskap's
        # extension and nothing discovered), its print and JSON modes as the orchestrator asks;
        # its package commands (they would fetch and install extensions) refused.
        offer = []
        if h.rendered_skills:
            # The skills the orchestrator wrote for this call (.pi/agent/skills), checked and
            # recorded by Haskap first, given as Haskap's read-only copy, one --skill each (a
            # project's own .pi is never trusted: --no-approve).
            client = Path(__file__).resolve().parent / "injail" / "skills_client.py"
            offer = [(f"skills=$(/usr/bin/python3 -I {shlex.quote(str(client))} "
                      f"{shlex.quote(h.rendered_skills)} --for pi) || exit 64"),
                     'for d in "$skills"/*/; do [ -d "$d" ] && set -- --skill "${d%/}" "$@"; done']
        if h.project_commands:
            # The orchestrator's prompt templates for it (spec-kit's .pi/prompts, its commands'
            # `/speckit.<command>`), given by --prompt-template, as a project's own are once pi
            # trusts it; nothing else of the project's (its settings, extensions) is loaded.
            rel = shlex.quote(h.project_commands)
            offer.append(f'[ -d {rel} ] && set -- --prompt-template "$PWD"/{rel} "$@"')
        lines += ['case "$1" in',
                  '  install|remove|uninstall|update|list|config)',
                  '    echo "pi $1 is not offered in this sandbox" >&2; exit 64;;',
                  "esac",
                  *_drop_overrides("pi"),
                  *offer,
                  f'exec {start}{binary} {flags}{smark} "$@"']
        return "\n".join(lines) + "\n"
    elif h.host == "goose":
        # `goose run` only (in an orchestrator's jail whose every program is checked at exec,
        # as goose's own is), with its adapter's controls (its provider and model, its
        # built-in extensions, Haskap's tool shell); an orchestrator's recipe (spec-kit's
        # `goose run --recipe .goose/recipes/speckit.<command>.yaml`) only from its folder of
        # them, checked first as its adapter checks a working copy's (PROJECT_COMMANDS_HELPER).
        check = ['  recipe=']
        if h.command_helper is not None:
            # (Behind Haskap's relay goose holds no grant, so a recipe may start programs of its
            # own, each checked at exec, as in goose's own runs.)
            kind = "own-recipe" if h.prefix else "recipe"
            check = [(f"  recipe=$(/usr/bin/python3 -I {shlex.quote(str(h.command_helper))} "
                      f'{kind} {shlex.quote(h.project_commands)} "$@") || exit 64')]
        lines += ['case "$1" in',
                  f'  --version|-V|-h|--help) exec {shlex.quote(str(h.binary))} "$1";;',
                  "esac",
                  'if [ "$1" = run ]; then shift',
                  *check,
                  *("  " + x for x in _drop_overrides("goose")),
                  '  [ -n "$recipe" ] && set -- --recipe "$recipe" "$@"',
                  f'  exec {binary} run {flags} "$@"',
                  "fi",
                  ('echo "goose ${1:-(interactive)} is not offered in this sandbox: only goose '
                   'run" >&2'),
                  "exit 64"]
        return "\n".join(lines) + "\n"
    elif h.host == "opencode":
        # `opencode run` only, with its adapter's configuration folder (its plugin checking
        # every command, its permissions, its one provider and model) and nothing the
        # orchestrator sets in its place: a configuration of its own (OPENCODE_CONFIG,
        # OPENCODE_CONFIG_CONTENT) is cleared, and its --model, --agent, server and
        # permission-skipping options are dropped.
        offer = []
        if h.rendered_skills:
            # The skills the orchestrator wrote for this call (.opencode/skills), checked and
            # recorded by Haskap first, given by a configuration of the call's own: Haskap's
            # read-only copy as its skills, each allowed by name (its rules after the run's).
            client = Path(__file__).resolve().parent / "injail" / "skills_client.py"
            offer = [(f"  content=$(/usr/bin/python3 -I {shlex.quote(str(client))} "
                      f"{shlex.quote(h.rendered_skills)} --for opencode) || exit 64"),
                     '  export OPENCODE_CONFIG_CONTENT="$content"']
        if h.command_helper is not None:
            # A project command (spec-kit's `opencode run --command speckit.<command>`, which
            # the pinned OpenCode's run no longer takes) run as OpenCode runs one: its file in
            # the orchestrator's folder of them, filled in and given as the message
            # (PROJECT_COMMANDS_HELPER), its shell interpolations through Haskap's checked
            # shell.
            checked = Path(__file__).resolve().parent / "injail" / "checked_shell.py"
            run_command = " ".join(shlex.quote(str(x)) for x in (
                h.command_helper, "opencode", h.project_commands, checked, h.binary,
                len(h.flags), *h.flags))
            command = ['  for a do case "$a" in --command|--command=*)',
                       f'    exec /usr/bin/python3 -I {run_command} "$@";;',
                       "  esac; done"]
        else:
            command = []
        # Its database made by one OpenCode at a time: an orchestrator starts several at once, on
        # one new data folder.
        helper = Path(__file__).resolve().parent / "injail" / "opencode_first.py"
        first = f"  /usr/bin/python3 -I {shlex.quote(str(helper))} {shlex.quote(str(h.binary))}"
        # The folder's own configuration (Haskap's session-start step), over the call's skills
        # (told it is `opencode run`, whose arguments name no folder).
        offer += [*("  " + x.replace('--opencode "$@"', '--opencode run "$@"')
                    for x in content), *command]
        lines += ["unset OPENCODE_CONFIG OPENCODE_CONFIG_CONTENT",
                  'if [ "$1" = run ]; then shift',
                  first,
                  *("  " + x for x in _drop_overrides("opencode")),
                  *offer,
                  f'  exec {binary} run {flags} "$@"',
                  "fi"]
        if h.interactive:
            # Its terminal (an orchestrator's pane: `opencode [--prompt ...] [<directory>]`,
            # the folder named it given that folder's configuration), every shell it starts,
            # its "!" mode's too, checked by Haskap's plugin; none of its other subcommands.
            # (Every word that is no option and no option's value a folder that is none of its
            # subcommands: `opencode --print-logs serve` is not its terminal.)
            lines += ["ok=1; wtake=0; wrest=0",
                      "for a do",
                      '  if [ "$wtake" = 1 ]; then wtake=0; continue; fi',
                      '  if [ "$wrest" = 0 ]; then case "$a" in',
                      "    --) wrest=1; continue;;",
                      ("    " + "|".join(shlex.quote(v) for v in sorted(
                          {*_VALUED["opencode"], "--prompt"})) + ") wtake=1; continue;;"),
                      "    -*) continue;;",
                      "  esac; fi",
                      f'  case "$a" in {"|".join(_OPENCODE_SUBCOMMANDS)}) ok=0;; esac',
                      '  [ -d "$a" ] || ok=0',
                      "done",
                      'if [ "$ok" = 1 ]; then',
                      first,
                      *("  " + x for x in _drop_overrides("opencode")),
                      *("  " + x for x in content),
                      f'  exec {binary} {flags} "$@"',
                      "fi"]
    else:
        # `codex exec` (or its alias `codex e`), only in one of its folders. The pinned Codex
        # 0.160.0 TUI has a `!command` shell escape (codex-rs/tui/src/bottom_pane/
        # chat_composer.rs, input_submission.rs -> core/src/tasks/user_shell.rs) that runs a
        # shell command with no PreToolUse hook, and it cannot be turned off by configuration.
        # It runs that command through the user's login shell, so the TUI is offered only to
        # an interactive Hosted, whose jail's login shell is Haskap's checked shell: the
        # wrapper reads the jail's /etc/passwd and refuses the TUI unless it names exactly
        # that shell. Elsewhere the TUI is refused, as before.
        # Codex's global options before its subcommand (Headless's
        # `codex --dangerously-bypass-approvals-and-sandbox exec ...`): each is a control
        # Haskap decides (its sandbox, its approvals, a profile or configuration of its own,
        # its own web search), so each is dropped, with its value, before `exec` is looked for.
        lines += ['while [ $# -gt 0 ]; do case "$1" in',
                  ('  --dangerously-bypass-approvals-and-sandbox|--full-auto|--yolo|--search|'
                   '--oss) shift;;'),
                  ('  -s|--sandbox|-a|--ask-for-approval|-p|--profile|-c|--config|'
                   '--enable|--disable|-C|--cd|--local-provider) shift; [ $# -gt 0 ] && shift;;'),
                  '  --sandbox=*|--ask-for-approval=*|--profile=*|--config=*|--cd=*) shift;;',
                  '  *) break;;',
                  'esac; done']
        offer, home_flag = [], ""
        if h.rendered_skills:
            # The skills the orchestrator wrote for this call (.codex/skills), checked and
            # recorded by Haskap first; Codex is given Haskap's read-only copy as its home
            # ($HOME/.agents/skills), its commands their own home again. A call folder with
            # skills of its own where Codex would read them (.agents/skills) is refused, and
            # the folder's own .codex is a project Codex does not trust, so it reads neither.
            client = Path(__file__).resolve().parent / "injail" / "skills_client.py"
            offer = ['  if [ -e .agents/skills ] || [ -L .agents ]; then',
                     ('    echo "codex: this folder has skills of its own (.agents/skills), which '
                      'Haskap has not checked" >&2; exit 64; fi'),
                     (f"  home=$(/usr/bin/python3 -I {shlex.quote(str(client))} "
                      f"{shlex.quote(h.rendered_skills)} --for codex) || exit 64"),
                     '  real_home=$HOME; export HOME="$home"']
            home_flag = ' -c "shell_environment_policy.set.HOME=\\"$real_home\\""'
        lines += ['if [ "$1" = exec ] || [ "$1" = e ]; then shift',
                  *("  " + x for x in _drop_overrides("codex")),
                  *("  " + x for x in _codex_workdir(h.workdirs, under=bool(h.rendered_skills),
                                                     elsewhere=h.elsewhere)),
                  *offer,
                  f'  exec {start}{binary} exec {flags}{smark}{home_flag} "$@"',
                  "fi"]
        if h.interactive and h.login_shell is not None:
            lines += _codex_tui(h, binary, start, smark)
    # Any other use runs without the controls, so only a version or help check is offered.
    name = {"claude-code": "claude", "opencode": "opencode"}.get(h.host, "codex")
    run_as = {"claude-code": "claude -p", "opencode": "opencode run"}.get(h.host, "codex exec")
    lines += ['case "$1" in',
              f'  --version|-v|-V|-h|--help) exec {shlex.quote(str(h.binary)) if mark or h.prefix else binary} "$1";;',
              "esac",
              f'echo "{name} ${{1:-(interactive)}} is not offered in this sandbox: only {run_as}" >&2',
              "exit 64"]
    return "\n".join(lines) + "\n"


# Returns: The command (for a wrapper's $(...)) printing the value of ``name`` held by the
#   wrapper's nearest ancestor (injail/host_grant.py).
def _host_grant(name: str) -> str:
    helper = Path(__file__).resolve().parent / "injail" / "host_grant.py"
    return f"/usr/bin/python3 -I {shlex.quote(str(helper))} {shlex.quote(name)}"


# Returns: The environment an orchestrator's launch adds so that a program it starts through
#   Haskap's tool shell (a test command, its git, a server of its own: injail/tool_shell.py)
#   gets none of its grant's variables (``ctx``: the orchestrator's run), and the in-jail
#   helpers' folder.
def orchestrator_commands_env(ctx) -> dict[str, str]:
    from adapters._shared import grant_env

    return grant_env.kept(*orchestrator_grant_env(ctx))


# Codex's subcommands: none is its terminal, so an interactive Hosted refuses each (any
# argument that is one: the TUI's only positional argument is its prompt).
_CODEX_SUBCOMMANDS = ("agents", "tcp-tunnel", "exec", "e", "review", "login", "logout", "mcp",
                      "mcp-server", "plugin", "app-server", "remote-control", "app",
                      "completion", "update", "doctor", "sandbox", "debug", "execpolicy",
                      "apply", "a", "resume", "queue", "archive", "delete", "migrate-rollouts",
                      "unarchive", "fork", "cloud", "cloud-tasks", "responses-api-proxy",
                      "stdio-to-uds", "exec-server", "features", "help")
# Flags of Codex's `exec` that its TUI does not take: left out of the TUI's controls, each
# made another way (Hosted.login_shell's comment): (valued, alone).
_EXEC_ONLY = (("--color", "-o"),
              ("--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
               "--skip-git-repo-check"))
# The TUI's own options an orchestrator's arguments may not give: its provider's web search
# (--search, which Haskap's web_search="disabled" keeps off), another provider (--oss,
# --local-provider) or a remote app server (--remote, --remote-auth-token-env).
_TUI_OVERRIDES = (("--local-provider", "--remote", "--remote-auth-token-env"),
                  ("--search", "--oss"))
# What the TUI is given beside its exec controls: in-process (no app-server daemon of its
# own), and no shell snapshot, so each command reaches the checked shell as the line itself.
_TUI_MORE = ("--no-daemon", "-c", "features.shell_snapshot=false")


# Returns: The sh lines that start Codex's terminal (its TUI) for interactive ``h``: a version
#   or help check as asked; a subcommand refused; refused unless the jail's /etc/passwd names
#   ``h.login_shell`` (Haskap's checked shell) as this user's shell; the orchestrator's
#   arguments that would replace a control dropped; only in one of its folders; then the
#   pinned binary with its controls (its exec controls less the exec-only ones, _TUI_MORE),
#   through Haskap's session-start step ``start`` (its mark ``smark``) when it has one.
def _codex_tui(h: Hosted, binary: str, start: str = "", smark: str = "") -> list[str]:
    valued, alone = _EXEC_ONLY
    kept, i = [], 0
    while i < len(h.flags):
        a = h.flags[i]
        takes = a in _VALUED["codex"]
        if a not in valued and a not in alone:
            kept += [a, h.flags[i + 1]] if takes else [a]
        i += 2 if takes else 1
    flags = " ".join(shlex.quote(f) for f in (*kept, *_TUI_MORE))
    shell = shlex.quote(str(h.login_shell))
    return [
        "# Its terminal, only where Haskap's checked shell is the jail's login shell.",
        'case "$1" in',
        f'  --version|-v|-V|-h|--help) exec {binary} "$1";;',
        "esac",
        'for a do case "$a" in',
        f'  {"|".join(_CODEX_SUBCOMMANDS)})',
        '    echo "codex $a is not offered in this sandbox: only codex exec and its terminal" >&2',
        "    exit 64;;",
        "esac; done",
        "login=$(awk -F: -v u=\"$(id -u)\" '$3 == u { print $7; exit }' /etc/passwd)",
        f'if [ "$login" != {shell} ]; then',
        ('  echo "the codex terminal is offered only where Haskap checks every command it'
         ' runs: the login shell of this sandbox is not the checked shell of Haskap" >&2'),
        "  exit 64",
        "fi",
        *_drop_overrides("codex", _TUI_OVERRIDES[0], _TUI_OVERRIDES[1]),
        *_codex_workdir(h.workdirs),
        # (Haskap's session-start step first, for a folder whose .codex is given: ``start``.)
        f'exec {start}{binary} {flags}{smark} "$@"']


# Returns: The sh lines that refuse a `codex exec` whose folder (its last -C/--cd, else the
#   current folder) is not one of ``workdirs``: elsewhere, the repository skills it would
#   read there are not covered. None when ``workdirs`` is empty (an older Hosted).
def _codex_workdir(workdirs: tuple[Path, ...], *, under: bool = False,
                   elsewhere: tuple[str, ...] = ()) -> list[str]:
    if not workdirs:
        return []
    # As the jail binds it (at the path named) and where it really is; with ``under``, any
    # folder below them too (an orchestrator's call folders, whose skills Haskap checks), and
    # ``elsewhere`` (its containers' folders, at the path they have there) with any below.
    allowed = "|".join(shlex.quote(f) + (f"|{shlex.quote(f)}/*" if under else "")
                       for f in dict.fromkeys(
        g for d in workdirs for g in _shell_forms(d)))
    allowed += "".join(f"|{shlex.quote(f)}|{shlex.quote(f)}/*" for f in elsewhere)
    said = ", ".join([*(str(d) for d in workdirs), *elsewhere])
    return ['dir=$PWD; take=0',
            'for a do',
            '  if [ "$take" = 1 ]; then dir=$a; take=0; continue; fi',
            ('  case "$a" in -C|--cd) take=1;; --cd=*) dir=${a#--cd=};; '
             '-C=*) dir=${a#-C=};; -C?*) dir=${a#-C};; esac'),
            'done',
            'real=$(cd "$dir" 2>/dev/null && pwd -P) || real=',
            f'case "$real" in {allowed}) ;; *)',
            '  echo "codex: Haskap runs Codex here only in '
            + said.replace('"', "").replace("$", "").replace("`", "")
            + ', where it sees only the skills Haskap offers; not in $dir" >&2; exit 64;;',
            'esac']


# Returns: The paths a wrapper's sh may give folder ``d`` by (`pwd -P`): as the jail binds it
#   (at the path named) and where it really is; on Windows each as BusyBox's sh gives it too,
#   with forward slashes.
def _shell_forms(d) -> tuple[str, ...]:
    forms = (os.path.abspath(d), os.path.realpath(d))
    if sys.platform == "win32":
        forms = (*forms, *(f.replace("\\", "/") for f in forms))
    return tuple(dict.fromkeys(forms))


# Returns: Claude Code's control flags ``flags`` ending with its --permission-mode (one value)
#   given again, the same: its tool lists take any number of values, so an orchestrator's
#   positional prompt right after them (`claude "<prompt>"`, as Gas City starts its
#   sessions) would be read as one more tool name.
def _last_single(flags: tuple[str, ...]) -> tuple[str, ...]:
    if "--permission-mode" not in flags:
        return flags
    at = flags.index("--permission-mode")
    return (*flags, *flags[at:at + 2])


# Writes ``text`` as a new program at ``path`` (readable and runnable only by its owner),
# never through a link and never over a program that is not one of this run's own: the path
# must be what it resolves to (readlink -f), and anything already there must be a regular
# file in the same folder (an earlier wrapper of this run). Written to a temporary file of
# its own, then renamed into place.
# Errors: ValueError naming the refusal.
def safe_write_program(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.realpath(path.parent) != os.path.abspath(path.parent):
        raise ValueError(f"refused to write {path}: its folder is reached through a link")
    if path.is_symlink():
        raise ValueError(f"refused to write {path}: it is a link (to {os.readlink(path)})")
    if path.exists() and not path.is_file():
        raise ValueError(f"refused to write {path}: it is not a regular file")
    tmp = path.with_name(f".{path.name}.haskap-new")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o700)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    file_lock.replace(tmp, path)
    return path


# The helper an OpenCode or goose wrapper with project commands runs (written by prepare into
# the run's scratch, sealed), on the jail's /usr/bin/python3, standard library (and PyYAML,
# where it is installed: without it a recipe is not run):
#   * `commands.py opencode FOLDER CHECKED BINARY N FLAG1..FLAGN ARGS...`: `opencode run ARGS`
#     with --command NAME, which the pinned OpenCode's run no longer takes (spec-kit's command
#     steps give it), run as OpenCode runs a command (core/src/config/plugin/command.ts,
#     evaluateTemplate): FOLDER/NAME.md (or its legacy command/ folder) read from the call's
#     folder, its front matter set aside, $ARGUMENTS and $1.. filled from the message
#     (run's own arguments, joined), the message appended when the template takes none, and each
#     !`command` in it run through Haskap's checked shell (CHECKED: checked first, confined,
#     without the grant) and replaced by its output; then BINARY run FLAGS ARGS (less
#     --command and the message) with that text as its message. A command whose front matter
#     names an agent, a model or a sub-agent is refused (none is taken from an orchestrator).
#   * `commands.py recipe FOLDER ARGS...`: prints the --recipe goose's ARGS name, as an absolute
#     path, after checking it is a file under FOLDER (in the call's folder) and runs nothing
#     of its own: only built-in or platform extensions, no sub-recipes, retry checks, or
#     provider or model settings; prints nothing when ARGS name none. Exits 64 naming why.
#   * `commands.py own-recipe FOLDER ARGS...`: the same for a goose behind Haskap's relay, which
#     holds no grant: any recipe file under FOLDER, its own programs and recipes with it.
PROJECT_COMMANDS_HELPER = r'''#!/usr/bin/python3 -I
# Written by Haskap (adapters/_shared/host_agents.py PROJECT_COMMANDS_HELPER).
import os
import re
import subprocess
import sys

OPENCODE_VALUED = {"--format", "--title", "--model", "-m", "--session", "-s", "--variant",
                   "--agent", "--file", "-f", "--port", "--hostname", "--attach", "--server",
                   "--command"}
# OpenCode's own (core/src/config/plugin/command.ts).
ARGS = re.compile(r"""(?:\[Image\s+\d+\]|"[^"]*"|'[^']*'|[^\s"']+)""", re.I)
PLACEHOLDER = re.compile(r"\$([1-9]\d*)")
ARGUMENT = re.compile(r"\$(?:ARGUMENTS|([1-9]\d*))")
QUOTES = re.compile(r"""^["']|["']$""")
SHELL = re.compile(r"!`([^`]+)`")
REFUSED_KEYS = ("agent", "model", "subagent", "subtask")
ALLOWED_RECIPE = {"version", "title", "description", "author", "parameters", "extensions",
                  "activities", "instructions", "prompt", "response"}
# The jail's system Python, which runs Haskap's checked shell: on Windows this helper's own
# interpreter (Haskap's, which the Windows jail trusts), as its wrappers name it there.
PYTHON = sys.executable if sys.platform == "win32" else "/usr/bin/python3"


def refuse(why):
    print(why, file=sys.stderr)
    sys.exit(64)


# The regular file ``name`` (from the current folder) when it is under ``folder``, else None.
def under(folder, name):
    root = os.path.realpath(folder)
    path = os.path.realpath(name)
    if os.path.islink(name) or not os.path.isfile(path):
        return None
    if os.path.commonpath([root, path]) != root:
        return None
    return path


# (its front matter, its body), as gray-matter reads a command file.
def front_matter(text):
    if not text.startswith("---"):
        return "", text.strip()
    end = text.find("\n---", 3)
    if end < 0:
        return "", text.strip()
    after = text.find("\n", end + 4)
    return text[3:end], (text[after + 1:] if after >= 0 else "").strip()


def keys_of(block):
    try:
        import yaml
    except ImportError:
        return {m.group(1) for m in re.finditer(r"""^["']?([A-Za-z_][\w-]*)["']?\s*:""",
                                                block, re.M)}
    try:
        doc = yaml.safe_load(block) or {}
    except Exception:
        refuse("opencode: its command's front matter cannot be read")
    return set(doc) if isinstance(doc, dict) else set()


def expand(template, given, checked):
    args = [QUOTES.sub("", a) for a in ARGS.findall(given)]
    marks = [int(x) for x in PLACEHOLDER.findall(template)]
    last = max([0, *marks])

    def fill(m):
        if m.group(0) == "$ARGUMENTS":
            return given
        position = int(m.group(1))
        if position - 1 >= len(args):
            return ""
        if position == last:
            return " ".join(args[position - 1:])
        return args[position - 1]

    filled = ARGUMENT.sub(fill, template)
    if not marks and "$ARGUMENTS" not in template and given.strip():
        text = (filled + "\n\n" + given).strip()
    else:
        text = filled.strip()
    outputs = []
    for m in SHELL.finditer(text):
        got = subprocess.run([PYTHON, "-I", checked, "-c", m.group(1)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, check=False)
        outputs.append(got.stdout.decode("utf-8", "replace"))
    it = iter(outputs)
    return SHELL.sub(lambda _m: next(it, ""), text)


def opencode(argv):
    folder, checked, binary, n = argv[0], argv[1], argv[2], int(argv[3])
    flags, args = argv[4:4 + n], argv[4 + n:]
    name, rest, message, take, ended = "", [], [], None, False
    for a in args:
        if take is not None:
            if take == "--command":
                name = a
            else:
                rest += [take, a]
            take = None
        elif ended or not a.startswith("-") or a == "-":
            message.append(a)
        elif a == "--":
            ended = True
        elif a.startswith("--command="):
            name = a[len("--command="):]
        elif a in OPENCODE_VALUED:
            take = a
        else:
            rest.append(a)
    parts = name.split("/")
    if not name or name.startswith("/") or ".." in parts or "" in parts:
        refuse(f"opencode: {name!r} is not one of the project's commands")
    found = None
    for d in (folder, os.path.join(os.path.dirname(folder), "command")):
        found = under(d, os.path.join(d, name + ".md"))
        if found:
            break
    if found is None:
        refuse(f"opencode: there is no command {name} in {folder}")
    with open(found, encoding="utf-8") as f:
        block, template = front_matter(f.read())
    named = sorted(keys_of(block) & set(REFUSED_KEYS))
    if named:
        refuse(f"opencode: Haskap does not run the command {name}: it names its own "
               f"{', '.join(named)}, which Haskap's OpenCode takes from no orchestrator")
    text = expand(template, " ".join(message), checked)
    argv = [binary, "run", *flags, *rest, *(["--"] if text.startswith("-") else []), text]
    if sys.platform == "win32":
        # Windows has no exec: a new process, whose exit status is this one's.
        sys.stdout.flush()
        sys.exit(subprocess.run(argv, check=False).returncode)
    os.execv(binary, argv)


def recipe(argv, any_kind=False):
    folder, args = argv[0], argv[1:]
    named, take = [], False
    for a in args:
        if take:
            named.append(a)
            take = False
        elif a == "--recipe":
            take = True
        elif a.startswith("--recipe="):
            named.append(a[len("--recipe="):])
    if not named:
        return
    if len(named) > 1:
        refuse("goose: one recipe a call")
    path = under(folder, named[0])
    if path is None:
        refuse(f"goose: {named[0]} is not a recipe in {folder}")
    if any_kind:
        print(path)
        return
    try:
        import yaml
    except ImportError:
        refuse("goose: Haskap cannot read the recipe here to check it (no PyYAML)")
    try:
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
    except Exception as exc:
        refuse(f"goose: its recipe {named[0]} cannot be read: {exc}")
    if not isinstance(doc, dict):
        refuse(f"goose: {named[0]} is not a recipe")
    extra = sorted(set(doc) - ALLOWED_RECIPE)
    if extra:
        refuse(f"goose: Haskap does not run the recipe {named[0]}: its {', '.join(extra)} "
               "would run programs, recipes or a model of its own")
    for ext in doc.get("extensions") or ():
        kind = str(ext.get("type", "")).lower() if isinstance(ext, dict) else ""
        if kind not in ("builtin", "platform"):
            what = ext.get("name", kind) if isinstance(ext, dict) else ext
            refuse(f"goose: Haskap does not run the recipe {named[0]}: its extension {what} "
                   "is not one of goose's built-in ones")
    print(path)


if __name__ == "__main__":
    {"opencode": opencode, "recipe": recipe,
     "own-recipe": lambda a: recipe(a, True)}[sys.argv[1]](sys.argv[2:])
'''


# The first line after "#!/bin/sh" of Haskap's checked shell: what the broker reads it by.
CHECKED_SHELL_MARK = "# Haskap's checked shell"
# The argument of a Claude Code wrapper's command where injail/claude_project_mcp.py puts the
# project MCP servers it gives (its MARK).
PROJECT_MCP_MARK = "--haskap-project-mcp"


# Returns: The shell words that start Haskap's in-jail helper ``script`` (a path) with ``args``:
#   its native form, haskap-helper, where it is built for this checkout, else the system Python
#   running it (injail/helper_bin.py).
def _helper(script: Path, *args: str) -> str:
    from adapters._shared.injail import helper_bin

    return helper_bin.command(script, *args)


# Returns: The text of Haskap's checked shell program: it runs injail/checked_shell.py (in
#   ``shared``, Haskap's in-jail helpers; this checkout's by default), which checks the
#   command line it is given and runs it only when allowed. The broker binds a passwd naming
#   it only when a launch's login shell is exactly this text (harness.entries.broker). With
#   ``in_folder``, it runs each line in that folder (_in_folder_lines): never a login shell.
def checked_shell_text(shared: Path | None = None, in_folder: Path | None = None) -> str:
    shared = Path(shared) if shared is not None else Path(__file__).resolve().parent / "injail"
    return "\n".join([
        "#!/bin/sh",
        f"{CHECKED_SHELL_MARK} (adapters/_shared/host_agents.py): each command line is",
        "# checked by Haskap's safety check before it runs (injail/checked_shell.py).",
        *_in_folder_lines(in_folder),
        f'exec {_helper(shared / "checked_shell.py")} "$@"']) + "\n"


# Returns: The lines that start a program of Haskap's in ``folder`` (none for None), with
#   CLAUDE_PROJECT_DIR naming it where it is set: a Claude Code project's hooks and MCP servers
#   where Claude Code starts them elsewhere (in its --project-config-root, which it also names as
#   CLAUDE_PROJECT_DIR: adapters/claude_code_adapter/runner.py), so they run in the working copy
#   as they would without Haskap.
def _in_folder_lines(folder: Path | None) -> list[str]:
    if folder is None:
        return []
    where = shlex.quote(str(folder))
    return [f"cd {where} || exit 126",
            (f'if [ -n "${{CLAUDE_PROJECT_DIR+x}}" ]; then CLAUDE_PROJECT_DIR={where}; '
             "export CLAUDE_PROJECT_DIR; fi")]


# Returns: The "bash" an interactive Gemini CLI runs every command and hook through, written as
#   ``folder``/bash: a hook's (GEMINI_PLANS_DIR and CLAUDE_PROJECT_DIR set, as only its hook
#   runner sets them) runs in ``confined`` (Haskap's confined shell); every other command line
#   is checked first (Haskap's checked shell, injail/checked_shell.py).
def gemini_terminal_shell(folder: Path, confined: Path) -> Path:
    checked = Path(__file__).resolve().parent / "injail" / "checked_shell.py"
    return safe_write_program(Path(folder) / "bash", "\n".join([
        "#!/bin/sh",
        "# Written by Haskap (adapters/_shared/host_agents.py): an interactive Gemini CLI's",
        "# bash; its hooks run confined, every other command line is checked first.",
        'if [ -n "${GEMINI_PLANS_DIR:-}" ] && [ -n "${CLAUDE_PROJECT_DIR:-}" ]; then',
        f'  exec {shlex.quote(str(confined))} "$@"',
        "fi",
        f'exec {_helper(checked)} "$@"']) + "\n")


# Returns: Haskap's checked shell written as ``folder``/bash (named so the pinned Codex takes
#   it for bash: codex-rs/shell-command/src/shell_detect.rs), as safe_write_program. The
#   orchestrator's adapter seals ``folder`` and names the program as its LaunchPlan's
#   ``login_shell``. With ``in_folder``, each line runs in that folder (checked_shell_text).
#   On Windows ``folder``/bash.exe, a program (_windows_checked).
def write_checked_shell(folder: Path, in_folder: Path | None = None) -> Path:
    if sys.platform == "win32":
        return _windows_checked(Path(folder) / "bash.exe", "checked_shell", in_folder)
    return safe_write_program(Path(folder) / "bash", checked_shell_text(in_folder=in_folder))


# Returns: Haskap's checked PowerShell (injail/checked_powershell.py) written as
#   ``folder``/powershell.exe: the shell an agent whose shell on Windows is PowerShell is given.
#   ``program``: the PowerShell its allowed lines run in (the agent's own PowerShell 7), or None
#   for Windows PowerShell.
def write_checked_powershell(folder: Path, program: Path | None = None) -> Path:
    return _windows_checked(Path(folder) / "powershell.exe", "checked_powershell", None,
                            {"PROGRAM": str(program)} if program is not None else None)


# Returns: Haskap's tool caller (injail/project_tool_call.py) as a program an agent starts by name
#   (a project's tools.callCommand: injail/project_config.tool_commands): the script itself, or
#   on Windows, where a #! script cannot run by name, ``folder``/tool-call.exe.
def write_tool_call(folder: Path) -> Path:
    from adapters._shared.injail import project_config

    if sys.platform != "win32":
        return Path(project_config.TOOL_CALL)
    return _windows_checked(Path(folder) / "tool-call.exe", "project_tool_call", None)


# Returns: On Windows, where a #! script cannot run by name, Haskap's checked shell or server
#   (injail/<module>.py, this checkout's) written as the program ``exe``
#   (harness/platform/windows/windows_launcher.py) on the jail's trusted interpreter, its lines run in
#   the pinned BusyBox's sh (checked_shell.WINDOWS_SH); with ``in_folder``, as _in_folder_lines;
#   ``settings`` {name: value} of the module's own, set before it runs.
def _windows_checked(exe: Path, module: str, in_folder: Path | None,
                     settings: dict | None = None) -> Path:
    from harness.platform.windows import windows_launcher

    shared = Path(__file__).resolve().parent / "injail"
    folder = [] if in_folder is None else [
        f"os.chdir({str(in_folder)!r})",
        "if 'CLAUDE_PROJECT_DIR' in os.environ:",
        f"    os.environ['CLAUDE_PROJECT_DIR'] = {str(in_folder)!r}"]
    source = "\n".join([
        f"# Written by Haskap (adapters/_shared/host_agents.py): injail/{module}.py.",
        "import os",
        "import sys",
        f"sys.path.insert(0, {str(shared)!r})",
        *folder,
        "import checked_shell",
        f"checked_shell.WINDOWS_SH = {str(_busybox())!r}",
        f"import {module}",
        *(f"{module}.{k} = {v!r}" for k, v in (settings or {}).items()),
        f"sys.exit({module}.main(sys.argv[1:]))"]) + "\n"
    return windows_launcher.write_program(exe, _system_python(), source)


# Returns: Haskap's checked server (injail/checked_server.py, this checkout's) written as
#   ``folder``/checked-server, as safe_write_program: what a hosted Claude Code's project MCP
#   servers are started by (`checked-server -c '<command> <args>'`); the folder is sealed.
#   With ``in_folder``, each server starts in that folder (_in_folder_lines). On Windows
#   ``folder``/checked-server.exe, a program (_windows_checked).
def write_checked_server(folder: Path, in_folder: Path | None = None) -> Path:
    if sys.platform == "win32":
        return _windows_checked(Path(folder) / "checked-server.exe", "checked_server", in_folder)
    server = Path(__file__).resolve().parent / "injail" / "checked_server.py"
    return safe_write_program(Path(folder) / "checked-server", "\n".join([
        "#!/bin/sh",
        "# Written by Haskap (adapters/_shared/host_agents.py): a project MCP server's command",
        "# line, checked first, run confined and without the grant, its programs checked at",
        "# exec (injail/checked_server.py).",
        *_in_folder_lines(in_folder),
        f'exec /usr/bin/python3 -I {shlex.quote(str(server))} "$@"']) + "\n")


# The first line after "#!/bin/sh" of Haskap's confined shell.
CONFINED_SHELL_MARK = "# Haskap's confined shell"


# Returns: The text of Haskap's confined shell program: it runs injail/tool_shell.py (in
#   ``shared``; this checkout's by default), which starts bash as it was asked to be started,
#   in a Landlock domain of its own and without the agent's grant (injail/confine.py). The
#   login shell of a jail whose agent runs its commands through its user's login shell
#   (Codex: its tool commands are `<login shell> -lc <line>`), so none of them can read the
#   agent's start environment or memory. The broker takes it as a login shell as it takes the
#   checked shell.
def confined_shell_text(shared: Path | None = None) -> str:
    shared = Path(shared) if shared is not None else Path(__file__).resolve().parent / "injail"
    return "\n".join([
        "#!/bin/sh",
        f"{CONFINED_SHELL_MARK} (adapters/_shared/host_agents.py): each command runs in a",
        "# Landlock domain of its own, without the agent's grant (injail/tool_shell.py). What it is",
        "# given is bash's: a script's name too, whose own \"env bash\" may find this shell again.",
        f'exec {_helper(shared / "tool_shell.py", "/bin/bash")} "$@"']) + "\n"


# Returns: Haskap's confined shell written as ``folder``/bash (named so the pinned Codex takes
#   it for bash), as safe_write_program; the adapter seals ``folder`` and names the program
#   as its LaunchPlan's ``login_shell``.
def write_confined_shell(folder: Path) -> Path:
    return safe_write_program(Path(folder) / "bash", confined_shell_text())


# Writes ``h``'s wrapper (readable and runnable only by its owner), as safe_write_program.
def write_wrapper(h: Hosted) -> Path:
    if sys.platform != "win32":
        return safe_write_program(h.bin_dir / h.command, wrapper_text(h))
    # Windows: the sh text run by BusyBox's sh, through <command>.exe (see the header).
    from harness.platform.windows import windows_launcher

    python = _system_python()
    path = safe_write_program(h.bin_dir / h.command, platform_wrapper_text(h))
    if os.path.lexists(h.bin_dir / f"{h.command}.exe") \
            and not os.path.isfile(h.bin_dir / f"{h.command}.exe"):
        raise ValueError(f"refused to write {h.bin_dir / h.command}.exe: it is not a regular file")
    # (Closed to the jail's other programs: it holds the agent's grant in its environment.)
    windows_launcher.write_command(h.bin_dir / f"{h.command}.exe",
                                   [str(_busybox()), "sh", str(path)], python, private=True)
    return path


# Returns: ``h``'s wrapper as write_wrapper writes it here: wrapper_text, with Haskap's own
#   interpreter for the jail's system Python on Windows (which has no /usr/bin/python3).
def platform_wrapper_text(h: Hosted) -> str:
    if sys.platform != "win32":
        return wrapper_text(h)
    return wrapper_text(h).replace(SYSTEM_PYTHON, shlex.quote(_system_python()))


# The jail's system Python as a wrapper names it (each of its helpers is run by it).
SYSTEM_PYTHON = "/usr/bin/python3"
# The variables naming a socket of the jail's /run (Haskap's check, its meter, its sign-in hold,
# its skill and sealing service), which on Windows a wrapper (wrapper_text) and its session-start
# step (injail/project_session.py) take from the environment they are started with, and an
# orchestrator that filters its agents' environment lets through (Bernstein's, on Windows).
JAIL_PLACES = ("HASKAP_RISK_SOCKET", "HASKAP_METER_SOCKET", SIGNIN_SOCKET_ENV,
               "HASKAP_SKILLS_SOCKET")


# The way out's address in the jail as a Linux jail has it (harness.entries.broker.PROXY_PORT),
# and the variable naming where it is on Windows, rewritten by the jail (broker.PROXY_ADDR_ENV):
# a wrapper names it there, and an orchestrator that filters its agents' environment lets it
# through (Bernstein's, on Windows).
PROXY_ADDR = "127.0.0.1:18080"
PROXY_ADDR_ENV = "HASKAP_PROXY_ADDR"


# Returns: ``v`` as one sh word; on Windows with the way out's address in it (an
#   ANTHROPIC_BASE_URL, a proxy variable, Codex's -c model_providers...base_url) taken from
#   PROXY_ADDR_ENV where it is set.
def _word(v: str) -> str:
    if sys.platform != "win32" or PROXY_ADDR not in v:
        return shlex.quote(v)
    return f'"${{{PROXY_ADDR_ENV}:-{PROXY_ADDR}}}"'.join(
        shlex.quote(part) if part else "" for part in v.split(PROXY_ADDR))


# Returns: ``options`` (an agent's adapter's own NODE_OPTIONS, or "") with the Node options the
#   Windows jail gives every Node program after them (harness.platform.windows.windows_jail.NODE_NEEDS):
#   its links kept as named, and its stdio help, without which Node's first start of a program
#   with pipes never returns. A wrapper clears whatever the orchestrator's environment names
#   (Bernstein's filtered one has none of the jail's), so it gives them again itself.
def _node_options(options: str) -> str:
    from harness.platform.windows import windows_jail

    if windows_jail.NODE_NEEDS in options:
        return options
    return (options + " " + windows_jail.NODE_NEEDS).strip()


# Returns: On Windows each name of ``env`` (a wrapper's variables) that is not all capitals, in
#   capitals, as Python's environment names it on Windows (COMSPEC for ComSpec), sorted: the
#   variables a wrapper clears before it sets its own (wrapper_text). Elsewhere, where a name's
#   case is its own, none.
def _given_cases(env: dict) -> list[str]:
    if sys.platform != "win32":
        return []
    return sorted({k.upper() for k in env if k != k.upper()})


# Returns: On Windows the interpreter a wrapper runs Haskap's helpers with: Haskap's own, which the
#   Windows jail trusts and grants read (harness.subscription.codex_runtime.system_python).
def _system_python() -> str:
    from harness.subscription import codex_runtime

    return codex_runtime.system_python()


# Returns: On Windows the pinned BusyBox, whose sh runs the wrappers.
# Errors: ValueError when it is not installed (setup installs it).
def _busybox() -> Path:
    from harness.runtime import toolchains

    found = toolchains.busybox()
    if found is None:
        raise ValueError("Haskap's programs run on Windows through BusyBox's sh, "
                         "which is not installed yet: .\\setup.ps1 install busybox installs it")
    return found


# Returns: What an orchestrator's jail must also read for its host agents' wrappers: on Windows
#   BusyBox's folder (its sh runs them); elsewhere nothing.
def _windows_ro() -> tuple[Path, ...]:
    return (_busybox().parent,) if sys.platform == "win32" else ()
