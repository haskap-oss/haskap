# adapters/codex_adapter/runner.py
# Purpose: How Haskap starts Codex CLI as a catalog entry (its official pinned binary,
#   unmodified) and reads how it ended. Everything is set through its documented options:
#   `codex exec` headless with JSON events, nothing of the person's own Codex (no user
#   config, no rules, an ephemeral session in a home of its own; the working copy's own
#   AGENTS.md read as its project instructions, as the pinned 0.171.0 reads them in a project
#   not marked untrusted: codex-rs/core/src/agents_md.rs, load_project_instructions),
#   its model through a provider pointed at Haskap's proxy with the run's grant token, its
#   own sandbox off because Haskap's jail confines it, its own web search, update checks and
#   analytics off, and every shell command checked by Haskap through its PreToolUse hook.
#   The grant token is its model client's alone: its shell environment policy excludes the
#   variable holding it (COMMAND_ENV_EXCLUDE) from every command and hook it runs, whatever
#   the variable is named; and its login shell is Haskap's confined shell, which runs each
#   command in a Landlock domain of its own, so none can read its start environment or
#   memory through /proc either (adapters/_shared/injail/confine.py). Its sub-agents (its multi-agent tools, spawn_agent, wait_agent...: agents.enabled and
#   features.multi_agent, the first version, in the namespace multi_agent_v1) are on, under
#   exactly its own controls: each is a thread of the same process, so in the same jail, and
#   its configuration is a copy of its parent's (codex-rs/core/src/agent/child_config.rs): the
#   same provider (Haskap's proxy, with the run's grant token, so its requests are admitted,
#   counted and charged on the run's grant and bounds like its parent's), the same approval
#   policy, sandbox, features, MCP servers and hooks (a sub-agent's session runs the same
#   PreToolUse hook for its shell). The model is the run's: its catalogue (model_catalog_json,
#   written from the pinned source's bundled one, models_catalogue) holds the run's model alone
#   when the bundled catalogue knows it, and the proxy reads any other name the catalogue holds
#   as the run's model (LaunchPlan.model_names), so a sub-agent asking for another model gets
#   the run's. Agent roles of its own (folders agents/ in its home and in the working copy's
#   .codex) are covered by empty read-only folders, so none can be added; its built-in roles
#   change nothing. One level of sub-agents (agents.max_depth 1), at most MAX_AGENTS at once.
#   Its only skills are those Haskap offers (a skill pack's, harness.entries.packs, or those
#   a host step names from the working copy, harness.host.workspace_skills): one link per
#   skill in $CODEX_HOME/skills, which the pinned 0.160.0 reads as user skills even with
#   --ignore-user-config (its user layer stays, empty; it follows directory links there),
#   that folder bound read-only after its scratch (so nothing can be added to it during the
#   run) and the skills' folders bound read-only. Every other place it reads skills from
#   (codex-rs/ext/skills/src/host_roots.rs, rescanned at every step of a turn) is closed:
#   * the working copy's .agents/skills and .codex/skills (repository skills, read in every
#     folder from the project root down to where it works): its project root is where it
#     works (project_root_markers empty, so no parent folder is read), and both folders
#     there are covered by empty read-only folders (LaunchPlan.hidden), so it reads none
#     and can write none; the working copy's own files there are kept, unseen and unchanged;
#   * $HOME/.agents/skills (user skills; its HOME is its scratch): covered the same way;
#   * $CODEX_HOME/skills/.system (its bundled skills): with skills offered, off; with none,
#     put in place by Haskap from the pinned source with the marker Codex writes
#     (system_skills), so it finds them installed and reads them, read-only, as its own;
#   * /etc/codex/skills (admin skills): not in its jail, whose root is read-only, so it
#     cannot be made there either; plugins (its plugins feature off) and a remote
#     environment's skills (none in a local `codex exec`) give none.
#   It reads a skill with its shell, so through the hook.
#   Project notes from Haskap's memory (the "notes" input) are its global $CODEX_HOME/
#   AGENTS.md; the working copy and its own AGENTS.md are untouched.
#   A pack's MCP servers (harness.entries.packs.mcp_servers) are its only MCP servers, each
#   given by Codex's documented `-c mcp_servers.<name>.*` settings: its command, arguments
#   and variables, the run's display passed on (env_vars; Codex gives a stdio server only a
#   few of its own variables), required to start, only the named tools enabled
#   (enabled_tools), each approved by name (tools.<tool>.approval_mode "approve": Haskap's
#   check is the approval, and with approval "never" Codex would refuse a tool its server
#   does not mark read-only). Codex names an MCP tool to its hooks "mcp__<server>__<tool>"
#   (codex-rs/core/src/tools/handlers/mcp.rs hook_tool_name), as Claude Code does, so each
#   tool that runs code is matched by name and checked by the same hook first. A pack that
#   needs the web (manifest network.fetch or search "haskap") is also given Haskap's web
#   tools the same way (adapters/_shared/web_tool.py). So is every run of it whose settings
#   allow Haskap's search (its manifest needs it): fetch and search as MCP tools, on the run's
#   limits, each recorded; its own web search stays off. Every run can ask the person a
#   question and wait for the answer, the run held meanwhile (Haskap's ask tool, the same
#   way: adapters/_shared/ask_tool.py), its tool_timeout_sec as long as a question waits.
#   In the native Mac app (native_codex.enabled()) it is the publisher-verified native Codex,
#   in the Mac's Seatbelt jail, with what differs there: no login shell, no terminal commands
#   (MAC_SETTINGS), Haskap's own interpreter for its helpers (helper_python) and certificates
#   from macOS's bundle (native_codex.TLS_ENVIRONMENT).
#   The working copy's own .codex/config.toml: upstream loads it (with its hooks and exec
#   policies) only in a project the person has marked trusted (`[projects."<path>"]
#   trust_level = "trusted"` in their own config.toml, which `codex exec` then honours), and
#   Haskap's run, reading no user config, is a project not marked trusted, as upstream's. A
#   task line `codex: --trust-project` is that mark for the run: Codex itself still trusts
#   nothing, and Haskap gives the file's parts through its controls as `-c` settings
#   (``project_config``): its MCP servers, each under its own name, one it starts (a command
#   line) started through Haskap's checked server (checked first, run confined and without
#   the grant, every program it starts checked at exec: LaunchPlan.exec_check_marked), one it
#   reaches by URL as given on the jail's network (never with the grant's variable); its
#   command hooks, each line run by Haskap's checked shell, its PreToolUse and
#   PermissionRequest hooks' answers filtered (injail/claude_project_hook.py: a rewritten
#   command checked again); its mcp_tool hooks, each calling a tool of one of the project's
#   own servers Haskap gives (one that may decide a tool call only with a matcher naming
#   exactly the tools whose input Haskap does not check: its answer may rewrite the call);
#   its other settings, each that changes only how it works (project_config.CODEX_SETTINGS,
#   leaf by leaf, a key Haskap's command sets kept Haskap's); never its model providers,
#   model, approvals, sandbox, features, profiles or anything else of Haskap's
#   (CODEX_NOT_GIVEN), each named in the outcome, as are its exec policies (.codex/rules:
#   --ignore-rules). Without the line its file is named there too, with the line that gives it.
#   Its own runs on Linux (the ``change`` entry point as a person or a workflow starts it, and
#   ``terminal``: own_runs.applies) go further than `codex exec`: the first is driven through its
#   app server (shim/codex_turns.py), the second is its terminal (its TUI) on the run's page; both
#   have the features own_runs.settings turns on, a home kept across runs, and the task's
#   "codex:" lines (own_runs.read_options). Everything above holds for them too, but: its home's
#   files are Haskap's read-only copies (LaunchPlan.swapped), its command rules and plugins
#   folders are covered, and its terminal's login shell is Haskap's checked shell. Every other
#   run (a review, an orchestrator's, another entry's, Windows, a Mac) is `codex exec`.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

from adapters._shared import model_env, own_sessions, skills
from adapters._shared import terminal as terminal_mod
from adapters._shared.injail import plain_file
from adapters.codex_adapter import own_runs, system_skills
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import file_lock

HERE = Path(__file__).resolve().parent
PROVIDER = "haskap"
HOOK_TIMEOUT = 120
# In its scratch: a skill pack's own plugin as its hooks run it (pack_hooks).
PACK_HOOKS = "pack-hooks"
# The events of a Claude Code plugin's hooks Codex has too. (PermissionRequest never comes: it asks
# for no approval here. Notification is Claude Code's alone.)
PACK_HOOK_EVENTS = ("PostToolUse", "PreCompact", "SessionStart", "SessionEnd", "UserPromptSubmit",
                    "SubagentStart", "SubagentStop", "Stop")
# Codex features that would give the model a tool or service outside its shell and file
# edits (provider-run image generation, apps, plugins, a browser, computer use, memories,
# sub-agents...): off, as in Haskap's own Codex sessions (harness.subscription.codex_runtime
# FEATURES_OFF), except what an entry needs to do its work: its shell, its command sessions
# and the hooks Haskap's command check runs through, and code mode, through which every
# model in the pinned Codex's catalogue except gpt-5.5 runs its commands (its catalogue's
# ``tool_mode: code_mode_only``; tests/entries/test_codex_adapter.py).
# Its sub-agents' tools (multi_agent, their first version) too; their second version stays
# off (its arguments are encrypted, which Haskap's proxy cannot read).
KEPT_ON = ("hooks", "shell_tool", "unified_exec", "unified_exec_tty", "shell_snapshot",
           "write_stdin_approval", "code_mode", "code_mode_only", "code_mode_host",
           "multi_agent", "view_image")
# The variable its provider reads the run's grant token from (env_key; its manifest's
# models.env.key): a name of its own, never OPENAI_API_KEY, which a skill pack's tools may read
# as their own (a tool route of the pack's, on its own grant: harness.entries.run).
KEY_ENV = "HASKAP_CODEX_GRANT"
# The variables no command it runs may see, whatever their names (its shell environment
# policy's exclude, applied after its default *KEY*/*SECRET*/*TOKEN* one: the grant token is
# its client's alone, never a command's).
COMMAND_ENV_EXCLUDE = (KEY_ENV,
                       # Windows: its MCP servers' variables, held for them (_windows_mcp).
                       *(("HASKAP_MCP_*",) if sys.platform == "win32" else ()))
# The folder of its scratch holding its login shell (Haskap's confined shell).
CONFINED_SHELL_DIR = "confined-shell"
# The most sub-agents it may run at once (agents.max_threads), one level deep.
MAX_AGENTS = 4
# The checked shell its terminal's login shell is, and the folders of its scratch holding the
# files Haskap gives its own runs and its project's plugins.
CHECKED_SHELL_DIR = "checked-shell"
OWN_FILES = "codex-own"
PLUGINS = "codex-plugins"
# Its terminal asks for no approval but an MCP server's own questions (codex_turns.py APPROVALS).
TERMINAL_APPROVALS = ("approval_policy={granular={sandbox_approval=false, rules=false, "
                      "skill_approval=false, request_permissions=false, mcp_elicitations=true}}")
# Its model catalogue, written in its scratch (models_catalogue).
CATALOGUE = "codex-models.json"


def _features_off() -> tuple[str, ...]:
    from harness.subscription.codex_runtime import FEATURES_OFF as ALL

    return tuple(f for f in ALL if f not in KEPT_ON)


FEATURES_OFF = _features_off()


# How long a pack's MCP server may take to start (Blender or Godot opening its window on a
# software-rendered display first) and one of its tool calls (a render) may run, in seconds.
MCP_STARTUP_S = 150
MCP_TOOL_S = 900
# Variables of its own environment Codex passes on to a pack's MCP server beyond its few
# defaults (HOME, PATH, TMPDIR, LANG...): the run's virtual display, and the way out to the
# pack's own network.hosts the broker names (set only for a pack that has them; Codex passes
# on only those that are set).
MCP_ENV_PASSED = ("DISPLAY", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy",
                  # The relay browser's address, for a pack's MCP server that drives it.
                  "HASKAP_BROWSER_CDP")
# Windows: the variable holding the token Codex sends its MCP servers over HTTP in its sandbox
# (codex_mcp_http.TOKEN_ENV), and the folder of its scratch holding the programs serving them
# there (_windows_mcp).
MCP_TOKEN_ENV = "HASKAP_MCP_TOKEN"
MCP_HTTP_DIR = "mcp-http"
MCP_HTTP_SHIM = HERE / "shim" / "codex_mcp_stdio_http.py"


# Returns: The folders of ``cwd`` the pinned Codex reads repository skills from when it
#   works there (with project_root_markers empty, as Haskap runs it, no other folder's): a
#   run that starts it there covers both (LaunchPlan.hidden). Orchestrators that start it in
#   folders of their own cover theirs (adapters/_shared/host_agents.py, ``workdirs``).
def repo_skill_folders(cwd) -> tuple[Path, ...]:
    return (Path(cwd) / ".agents" / "skills", Path(cwd) / ".codex" / "skills")


# Returns: ``v`` as a TOML basic string.
def _toml(v: str) -> str:
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


# Returns: ([the PreToolUse hook entry], [the `-c` settings of its other events]) giving Codex a
#   skill pack's plugin hooks ``packed`` (skills.PluginHooks): one command an event, which puts
#   Codex's event in Claude Code's words and runs the hooks it meets (injail/plugin_hooks.py in
#   ``shared``).
def pack_hooks(packed, shared: Path) -> tuple[list[str], list[str]]:
    argv = (helper_python(), "-I", str(shared / "plugin_hooks.py"), "codex", packed.spec)
    if sys.platform == "win32":
        from harness.subscription import search_gate_check

        line = search_gate_check.hook_command(argv, windows_shell="powershell")
    else:
        line = shlex.join(argv)

    def entry(event: str) -> str:
        return (f"{{hooks=[{{type=\"command\", command={_toml(line)}, "
                f"timeout={packed.events[event] + 30}}}]}}")

    return ([entry("PreToolUse")] if "PreToolUse" in packed.events else [],
            [f"hooks.{e}=[{entry(e)}]" for e in PACK_HOOK_EVENTS if e in packed.events])


# The task's line that marks the project trusted for the run.
TRUST = "--trust-project"
PROJECT_CONFIG = Path(".codex") / "config.toml"
# Where Haskap keeps what of the project's configuration was not given (its scratch).
WITHHELD = "codex-project-withheld.json"
# The project's settings given as they are (how it works) and those never given: injail/
# project_config.CODEX_SETTINGS and CODEX_NOT_GIVEN.


# Returns: Whether the task marks the project trusted (a `codex: --trust-project` line).
def trusts_project(ctx) -> bool:
    from adapters._shared import agent_project

    return agent_project.task_flag(ctx, "codex", TRUST)


# The scope flags the `review` entry point's task line may give `codex exec review`
# (codex-rs/exec/src/cli.rs ReviewArgs): which changes it looks at, and a title for a commit.
REVIEW_FLAGS = ("--uncommitted", "--base", "--commit", "--title")
# (And the model that reviews, another of the run's connection: its review_model setting.)
REVIEW_MODEL = own_runs.REVIEW_MODEL


# Returns: (the arguments for `codex exec review` from the task's "codex:" lines, whether one of
#   them chose a scope). A line chooses what the review looks at, as its command line takes it:
#   `codex: --uncommitted` (staged, unstaged and untracked changes), `codex: --base <branch>`,
#   `codex: --commit <sha>` (with an optional `codex: --title <title>`). A `codex: --trust-project`
#   line is left for trusts_project. A scope flag and a custom prompt cannot be combined (upstream
#   refuses it), so a chosen scope means the task text is not sent as the review's prompt.
# Errors: ValueError for a codex: line it cannot read, a flag that is not a review scope, or a
#   value left off.
def review_args(task: Path) -> tuple[list[str], bool]:
    import re
    import shlex

    out: list[str] = []
    scoped = False
    for m in re.finditer(r"^[ \t]*codex[ \t]*:[ \t]*(.*?)[ \t]*\r?$",
                         Path(task).read_text(encoding="utf-8"), re.MULTILINE | re.IGNORECASE):
        line = m.group(1).strip()
        if line == TRUST:
            continue
        try:
            args = shlex.split(line)
        except ValueError as exc:
            raise ValueError(f"the task's codex: line cannot be read: {exc}") from None
        i = 0
        while i < len(args):
            flag, eq, inline = args[i].partition("=")
            if flag not in (*REVIEW_FLAGS, REVIEW_MODEL):
                raise ValueError(f"the task's codex: line gives {flag}, which Haskap does not "
                                 "take for a review (only --uncommitted, --base, --commit, "
                                 f"--title, {REVIEW_MODEL})")
            if flag == "--uncommitted":
                out.append(flag)
                scoped = True
                i += 1
                continue
            value = inline if eq else (args[i + 1] if i + 1 < len(args) else "")
            if not value:
                raise ValueError(f"the task's codex: line gives {flag} with no value")
            out += [flag, value]
            if flag in ("--base", "--commit"):
                scoped = True
            i += 1 if eq else 2
    return out, scoped


# Returns: ``text`` (a task) without its "codex:" lines (its options, Haskap's to read, not the
#   review's prompt).
def without_codex_lines(text: str) -> str:
    import re

    return "".join(line for line in text.splitlines(keepends=True)
                   if not re.match(r"^[ \t]*codex[ \t]*:", line, re.IGNORECASE))


# Returns: (the `-c` settings giving the project's own .codex/config.toml in ``workspace``
#   through Haskap's controls, its PreToolUse hook entries to add to Haskap's own (inline TOML),
#   whether a server it starts is given, what is not given, each said), as injail/
#   project_config.codex_config reads it: ``server`` Haskap's checked server, ``shell`` its
#   checked shell, ``risk_socket`` the run's, ``own`` Haskap's own servers' names (a project
#   server named so is not given). On Windows (``http`` given) a server it starts is served
#   over HTTP as Haskap's own are there (_served), and its hooks are PowerShell lines, as Codex
#   runs every hook in Windows PowerShell there, their filter run by the jail's trusted Python.
def project_config(workspace: Path, server: Path, shell: Path, risk_socket: str, own=(),
                   taken=(), http: dict | None = None
                   ) -> tuple[list[str], list[str], bool, list[str]]:
    from adapters._shared.injail import project_config as config

    if http is None:
        return config.codex_config(workspace, server, shell, risk_socket, own, KEY_ENV, taken)
    from harness.subscription import search_gate_check

    return config.codex_config(
        workspace, server, shell, risk_socket, own, KEY_ENV, taken,
        serve=lambda name, wrapped, cfg: _served(http, workspace, name, wrapped, cfg),
        line=lambda argv: search_gate_check.hook_command(argv, windows_shell="powershell"),
        python=helper_python())


# Returns: The `-c` settings of a project's MCP server ``name`` (``wrapped``: its command line
#   through Haskap's checked server; ``cfg``: the project's own table) served over HTTP in the
#   Windows sandbox (_windows_mcp), added to ``http``: started in its own cwd (the workspace
#   ``workspace``'s by default, as Codex starts it), given the variables its env_vars names,
#   each value of its own in one of Codex's variables, so the jail rewrites the places they name.
def _served(http: dict, workspace: Path, name: str, wrapped: dict, cfg: dict) -> list[str]:
    from adapters._shared.injail import project_config as config
    from harness.platform.windows import windows_jail

    n = len(http)
    env = {e: f"HASKAP_MCP_{n}_{i}" for i, e in enumerate(sorted(wrapped["env"]))}
    cwd = cfg.get("cwd") if isinstance(cfg.get("cwd"), str) and cfg["cwd"] else str(workspace)
    passed = [v for v in cfg.get("env_vars") or [] if isinstance(v, str)] \
        if isinstance(cfg.get("env_vars"), list) else []
    http[name] = {"port": windows_jail.free_port(), "command": str(wrapped["command"]),
                  "args": [str(a) for a in wrapped["args"]],
                  "cwd": str(Path(workspace) / cwd), "env": env, "pass": passed,
                  "values": {env[e]: str(v) for e, v in wrapped["env"].items()}}
    k = f"mcp_servers.{name}"
    return [f"{k}.url={config.toml_string(f'http://127.0.0.1:{http[name]["port"]}/mcp')}",
            f"{k}.bearer_token_env_var={config.toml_string(MCP_TOKEN_ENV)}"]


# Returns: What is not given of the project's own configuration (the list ``prepare`` wrote in
#   the run's scratch), as a sentence for the outcome; "" for nothing.
def withheld_said(scratch: Path) -> str:
    try:
        said = json.loads((Path(scratch) / WITHHELD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return (" Of the project's own configuration, not given: " + "; ".join(said) + ".") \
        if said else ""


# Returns: The program that serves Codex's MCP servers over HTTP in its Windows sandbox
#   (shim/codex_mcp_stdio_http.py, with Haskap's own bridge, harness.subscription.codex_mcp_http,
#   and mcp_bridge beside it), copied into ``folder`` (to be sealed), as it is started there.
def mcp_http_program(folder: Path) -> Path:
    import shutil

    from harness.subscription import codex_mcp_http, mcp_bridge

    folder.mkdir(parents=True, exist_ok=True)
    for src in (MCP_HTTP_SHIM, Path(codex_mcp_http.__file__), Path(mcp_bridge.__file__)):
        shutil.copyfile(src, folder / src.name)
    return folder / MCP_HTTP_SHIM.name


# Returns: (``argv`` started by the program that serves Codex's MCP servers ``http`` over HTTP
#   in its Windows sandbox (mcp_http_program, in a folder of its scratch), the folders to seal),
#   ``env`` given the token Codex sends them and each server's variables. Codex starts no stdio
#   MCP server in an AppContainer: the named pipes it makes for one are refused there.
def _windows_mcp(ctx, http: dict, argv: list[str], env: dict) -> tuple[list[str], tuple[Path, ...]]:
    import secrets

    folder = ctx.scratch / MCP_HTTP_DIR
    program = mcp_http_program(folder)
    for s in http.values():
        env.update(s.pop("values"))
    spec = folder / "servers.json"
    spec.write_text(json.dumps({"servers": http, "drop": [KEY_ENV]}, indent=1),
                    encoding="utf-8")
    env[MCP_TOKEN_ENV] = secrets.token_hex(32)
    # (Started by the system Python as a Linux jail names it: the jail's trusted interpreter.)
    return (["/usr/bin/python3", "-I", str(program), str(spec), "--", *argv],
            (folder,))


# Returns: ``items`` as a TOML array of strings.
def _toml_list(items) -> str:
    return "[" + ", ".join(_toml(i) for i in items) + "]"


# Returns: (the `-c` settings giving Codex its MCP servers: the skill pack's ``ctx`` runs, and
#   Haskap's web tools when the run holds a grant for them (web_tool); its hook entry for
#   their tools that run code, {hook tool name: the argument holding the code}); ([], [], {})
#   for a run with none.
# Errors: ValueError when the pack's server is not installed as pinned.
#   ``held``: given, it takes each server's variable that holds the run's search grant, for
#   Codex's own environment, passed on by its name: a command line is read by every program.
def _mcp(ctx, hook: str, http: dict | None = None, held: dict | None = None
         ) -> tuple[list[str], list[str], dict]:
    from adapters._shared import ask_tool, web_tool
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if ctx.pack else None
    servers = {**(packs.mcp_servers(pack) if pack is not None else {}),
               **web_tool.servers(ctx), **ask_tool.servers(ctx)}
    own = set(packs.mcp_servers(pack)) if pack is not None else set()
    over: list[str] = []
    for name, s in servers.items():
        k = f"mcp_servers.{name}"
        command = s["command"]
        if command == "/usr/bin/python3":
            # Haskap's own servers (its web and ask tools): on a Mac, Haskap's interpreter.
            command = helper_python()
        passed = (*MCP_ENV_PASSED, *(_pack_env(pack) if name in own else ()))
        if http is not None:
            # Windows: served over HTTP in its sandbox (_windows_mcp), each value of its
            # variables in one of Codex's own, so the jail rewrites the places they name.
            from harness.platform.windows import windows_jail

            n = len(http)
            env = {e: f"HASKAP_MCP_{n}_{i}" for i, e in enumerate(sorted(s["env"]))}
            http[name] = {"port": windows_jail.free_port(), "command": command,
                          "args": [str(a) for a in s["args"]], "cwd": str(ctx.workspace),
                          "env": env, "pass": list(passed),
                          "values": {env[e]: str(v) for e, v in s["env"].items()}}
            over += [f"{k}.url={_toml(f'http://127.0.0.1:{http[name]["port"]}/mcp')}",
                     f"{k}.bearer_token_env_var={_toml(MCP_TOKEN_ENV)}"]
        else:
            secret = {e: v for e, v in s["env"].items() if held is not None
                      and name not in own and v == getattr(ctx, "search_token", "")}
            if held is not None:
                held.update(secret)
            over += [f"{k}.command={_toml(command)}", f"{k}.args={_toml_list(s['args'])}",
                     *(f"{k}.env.{e}={_toml(v)}" for e, v in sorted(s["env"].items())
                       if e not in secret),
                     f"{k}.env_vars={_toml_list((*passed, *secret))}",
                     f"{k}.cwd={_toml(ctx.workspace)}"]
        over += [f"{k}.required=true",
                 f"{k}.startup_timeout_sec={MCP_STARTUP_S}",
                 # (Haskap's question to the person waits as long as its answer takes.)
                 f"{k}.tool_timeout_sec={max(MCP_TOOL_S, int(s.get('tool_timeout_s') or 0))}",
                 f"{k}.enabled_tools={_toml_list(s['tools'])}",
                 *(f'{k}.tools.{t}.approval_mode="approve"' for t in s["tools"])]
    # The pack's remote MCP servers on the person's connected accounts: Codex reads the token
    # from its own environment by the variable's name (bearer_token_env_var, or
    # env_http_headers for a header with no scheme), never written here.
    for name, r in (packs.remote_mcp_servers(pack) if pack is not None else {}).items():
        k = f"mcp_servers.{name}"
        over += [f"{k}.url={_toml(r['url'])}", f"{k}.required=true",
                 f"{k}.startup_timeout_sec={MCP_STARTUP_S}", f"{k}.tool_timeout_sec={MCP_TOOL_S}"]
        if not r["token_env"]:
            pass
        elif r["header"].lower() == "authorization" and r["scheme"].lower() == "bearer":
            over.append(f"{k}.bearer_token_env_var={_toml(r['token_env'])}")
        elif not r["scheme"]:
            over.append(f"{k}.env_http_headers={{{_toml(r['header'])}={_toml(r['token_env'])}}}")
        else:
            raise ValueError(f"Codex sends a remote MCP server's token as a Bearer token or a "
                             f"plain header, not as {r['scheme']!r}")
    code = {f"mcp__{name}__{t}": arg for name, s in servers.items()
            for t, arg in s["code_tools"].items()}
    # Matched by exact name (Codex reads a matcher of letters, digits, "_" and "|" as names).
    entry = ["{matcher=" + _toml("|".join(sorted(code))) + ", hooks=[{type=\"command\", "
             f"command={_toml(hook)}, timeout={HOOK_TIMEOUT}}}]}}"] if code else []
    return over, entry, code


# Returns: The variables of Codex's own environment a pack's own MCP server is passed too (its
#   tools reach models and services as the pack's scripts do: promptfoo MCP's providers): its
#   tool routes' addresses and grant tokens, the stand-in authority's trust variables when the
#   pack stands in for hosts (pack.intercept), its accounts' variables, and the risk socket a
#   hook its server gives an agent SDK checks commands through.
def _pack_env(pack) -> tuple[str, ...]:
    p = pack.manifest.pack if pack is not None else None
    if p is None:
        return ()
    from harness.entries import accounts as entry_accounts
    from harness.entries import intercept

    names: list[str] = []
    for r in p.tool_routes:
        names += [r.base_url_env, r.key_env]
    if p.intercept:
        names += [*intercept.CA_VARIABLES, intercept.NODE_VARIABLE]
    for a in getattr(pack.manifest, "accounts", ()) or ():
        acc = entry_accounts.ACCOUNTS.get(a)
        for f in (acc.fields if acc is not None else ()):
            names += [f.env, *f.also]
    names.append("HASKAP_RISK_SOCKET")
    return tuple(dict.fromkeys(n for n in names if n and n not in MCP_ENV_PASSED))


# Its earlier name (a pack's servers alone), kept for the tests that call it so.
_pack_mcp = _mcp


# Returns: For a run whose skill pack's scripts start the pinned Codex (pack.clients codex),
#   the setting that names the nested Codex's placeholder home as CODEX_HOME in the shells it
#   runs (its own CODEX_HOME stays its own: harness.entries.packs.NESTED_CODEX_HOME); [] for
#   any other run.
def _nested_codex_home(ctx) -> list[str]:
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if ctx.pack else None
    if pack is None or pack.manifest.pack is None or "codex" not in pack.manifest.pack.clients:
        return []
    return [f"shell_environment_policy.set.CODEX_HOME={_toml(packs.NESTED_CODEX_HOME)}"]


# Returns: The pinned Codex this run starts ({"binary", "home", "version"}), or None: in the
#   native Mac app with its workflows on, the publisher-verified native Codex
#   (harness.subscription.native_codex, the one Haskap's own ChatGPT workflows run there);
#   everywhere else the toolchain's (harness.runtime.toolchains.codex).
def pinned_codex() -> dict | None:
    if _on_mac():
        from harness.subscription import native_codex

        return native_codex.installed()
    from harness.runtime import toolchains

    return toolchains.codex()


# Returns: Whether this run is on the native Mac app's Codex (pinned_codex), so in the Mac's
#   Seatbelt jail (harness.platform.macos.macos_jail) rather than bubblewrap.
def _on_mac() -> bool:
    from harness.subscription import native_codex

    return native_codex.enabled()


# Returns: The Python the in-jail helpers (its hook, Haskap's MCP servers) run with: the
#   system's /usr/bin/python3 on Linux; on a Mac Haskap's own interpreter, which every Seatbelt
#   policy may read (macos_seatbelt.default_readable), since macOS's /usr/bin/python3 may be
#   the Command Line Tools' installer stub (as harness.entries.broker._system_python); on
#   Windows the jail's trusted interpreter, Haskap's own (its folder is granted read there).
def helper_python() -> str:
    if _on_mac() or sys.platform == "win32":
        from harness.subscription import codex_runtime

        return codex_runtime.system_python()
    return "/usr/bin/python3"


# On a Mac, the settings that differ from Linux, after every other (a later `-c` wins):
# * allow_login_shell false: macOS reads a login shell from Open Directory, never from a passwd
#   a jail can be shown, so Haskap's confined shell cannot be its login shell there (the broker
#   refuses a login shell on macOS). Its commands run as `<shell> -c <line>` in the run's
#   Seatbelt jail instead, which already keeps them from its grant: other processes'
#   environment and memory are denied to every process in it (macos_seatbelt
#   PROCESS_INFO_RULES, no task port), and its shell environment policy keeps the grant's
#   variable out of every command (command_env_exclude).
# * unified_exec_tty false: Codex starts a terminal command by calling setsid() in the child
#   (codex-rs/utils/pty, configure_child_terminal), a system call the Mac jail denies so that a
#   stop reaches every process it started. Its commands without a terminal, its hooks and its
#   MCP servers are started by posix_spawn with a new session or group as a flag of the spawn
#   (codex-rs/utils/pty/src/posix_child.rs), not through that call.
MAC_SETTINGS = ("allow_login_shell=false", "features.unified_exec_tty=false")
# On Windows: no login shell either (Codex's shell there is Windows PowerShell, found on the
# system's own PATH, never a passwd's), so its commands run as `powershell -NoProfile -Command
# <line>` in the run's AppContainer jail, which keeps the person's files and network from them;
# its shell environment policy keeps the grant's variable out of every command.
WINDOWS_SETTINGS = ("allow_login_shell=false",)


# Returns: The `-c` setting that keeps COMMAND_ENV_EXCLUDE and ``more`` out of every command's environment
#   (shell_environment_policy.exclude, codex-rs/protocol/src/shell_environment.rs).
def command_env_exclude(*more: str) -> str:
    return "shell_environment_policy.exclude=" + _toml_list((*COMMAND_ENV_EXCLUDE, *more))


class _Runner:

    # The plan as `codex exec` runs it, whatever the entry point (harness.host.extracted: its
    # extracted agent is that run's).
    def prepare_headless(self, ctx):
        return self.prepare(ctx, headless=True)

    # ``binary``: another pinned Codex to start in its place (a catalog entry's own, in its
    # installation: Codex Security's, for its $cloud-findings skill), with the same settings.
    # ``headless``: as `codex exec` runs it, whatever the entry point (an extraction's original).
    def prepare(self, ctx, binary: Path | None = None, headless: bool = False):
        from harness import providers
        from harness.providers import translation, wire

        found = {"binary": binary} if binary is not None else pinned_codex()
        if found is None:
            raise ValueError("the pinned Codex is not installed")
        mac = _on_mac()
        from harness.runtime import proxy

        a = providers.adapter_of(ctx.model)
        relayed = a is not None and proxy.PLAN_RELAY.get(a.id, {}).get("/responses")
        # Re-hosted on a plan, its Responses requests are answered by the plan's own client
        # (harness.entries.rehost).
        rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
        # On a provider that does not speak the Responses API (an Anthropic key, the Kimi
        # Platform), Haskap's proxy translates its requests (harness.providers.translation).
        if a is None or wire.protocol_of(a.id) != wire.OPENAI_RESPONSES \
                and not translation.way(a, translation.RESPONSES_PATH) and not relayed \
                and not rehosted:
            raise ValueError(f"Haskap cannot carry Codex's Responses API requests to {ctx.model}")
        task = ctx.inputs.get("task")
        # Its own runs (own_runs.py): driven through its app server, or in its own terminal.
        own = not headless and not mac and own_runs.applies(ctx, binary)
        terminal = own and ctx.entry_point.id == own_runs.TERMINAL
        if ctx.entry_point.id == own_runs.TERMINAL and not own:
            raise ValueError("Codex's terminal opens on Linux only")
        if task is None and not terminal:
            raise ValueError("Codex needs a task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        options, asked = own_runs.read_options(text, TRUST) if own else (None, "")
        if not own and binary is None and not headless and not ctx.inputs.get("hosted") \
                and ctx.entry_point.id == "change" and own_runs.needs_linux(text, TRUST):
            raise ValueError("Codex's goals, kept sessions, memories, plugins and the other codex: "
                             f"lines are for Linux runs; here only `codex: {TRUST}`")
        shared = HERE.parent / "_shared" / "injail"
        from adapters._shared.injail import helper_bin

        # (haskap-helper where it is built: the hook's native form.)
        hook = (helper_bin.command(shared / "pretooluse_hook.py", shared)
                if helper_bin.binary(shared / "pretooluse_hook.py")
                else f"{helper_python()} -I {shared / 'pretooluse_hook.py'} {shared}")
        if sys.platform == "win32":
            # On Windows Codex runs a hook in its session's shell, Windows PowerShell
            # (`powershell -NoProfile -Command <hook>`): the hook in PowerShell's form, as
            # Haskap's own Codex sessions give theirs (search_gate_check.hook_command).
            from harness.subscription import search_gate_check

            hook = search_gate_check.hook_command(
                (helper_python(), "-I", str(shared / "pretooluse_hook.py"), str(shared)),
                windows_shell="powershell")
        p = f"model_providers.{PROVIDER}"
        # A pack's MCP servers (MCP for Blender's), only their named tools, each that runs
        # code checked by the same hook first.
        http: dict | None = {} if sys.platform == "win32" else None
        held: dict | None = {} if ctx.entry.id == "codex" and http is None else None
        mcp_over, mcp_hooks, code_tools = _mcp(ctx, hook, http, held)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        known = known_model(ctx.entry.source_dir, bare) if own else None
        # Whether the model is OpenAI's own, reached as Codex asks it, and one Codex knows: only
        # then are its sub-agents' second version and its incremental tool lists understood.
        openai = own and known is not None and a.id in ("openai", "chatgpt") and not rehosted
        # Another model of the run's connection for its reviews (its review entry point; its terminal's
        # /review), which run.py checks that connection serves.
        review = ctx.entry_point.id == "review" and binary is None
        scope, scoped, reviewer = [], False, options.review_model if own else ""
        if review:
            scope, scoped = review_args(Path(task))
            while REVIEW_MODEL in scope:
                at = scope.index(REVIEW_MODEL)
                reviewer = scope[at + 1]
                del scope[at:at + 2]
        elif reviewer and not terminal:
            raise ValueError(f"a codex: {REVIEW_MODEL} line is for Codex's review and its terminal")
        reviewers = own_sessions.other_models(ctx.model, [reviewer])
        reviewer = next(iter(reviewers), "")
        catalogue, others = models_catalogue(
            ctx.entry.source_dir, bare, ctx.scratch / CATALOGUE,
            second=own and own_runs.second_agents(options, known, openai), also=reviewer)
        over = [
            f'model_provider="{PROVIDER}"', f'{p}.name="Haskap"',
            f"{p}.base_url={_toml(model_env.base_url(ctx))}", f'{p}.env_key="{KEY_ENV}"',
            f'{p}.wire_api="responses"', f"{p}.requires_openai_auth=false",
            f"{p}.supports_websockets=false",
            'approval_policy="never"', 'sandbox_mode="danger-full-access"',
            'web_search="disabled"',
            # Its sub-agents, one level deep, on the run's model alone.
            "agents.enabled=true", f"agents.max_threads={MAX_AGENTS}", "agents.max_depth=1",
            "features.multi_agent=true",
            f"model_catalog_json={_toml(str(catalogue))}",
            # A model its catalogue does not know has Codex's fallback window (272,000 tokens,
            # models-manager/src/model_info.rs): told the model's own when it is smaller (a
            # local server's), so it compacts at 90% of it, before the provider refuses it.
            *([f"model_context_window={window}"]
              if (window := _unknown_window(ctx, bare)) else []),
            *([f"review_model={_toml(reviewer)}"] if reviewer else []),
            "check_for_update_on_startup=false", "analytics.enabled=false",
            *([] if terminal else ['history.persistence="none"']),
            *(_own_settings(options, known, openai, bare) if own else
              # Headless: nothing that waits for a person.
              ["tools.experimental_request_user_input.enabled=false",
               *(f"features.{f}=false" for f in FEATURES_OFF)]),
            "features.hooks=true",
            "hooks.PreToolUse=[{matcher=" + _toml("^Bash$") + ", hooks=[{type=\"command\", "
            f"command={_toml(hook)}, timeout={HOOK_TIMEOUT}}}]}}"
            + "".join(", " + h for h in mcp_hooks) + "]",
            # Only the skills Haskap offers (a pack's, or a step's from the working copy),
            # then not its bundled ones; and no parent folder's (its project root is the
            # folder it works in).
            *(["skills.bundled.enabled=false"] if ctx.skills else []),
            "project_root_markers=[]",
            # The grant token never reaches a command (or a hook) it runs.
            command_env_exclude(*(held or ())),
            *mcp_over,
            *_nested_codex_home(ctx),
            *(MAC_SETTINGS if mac else ()),
            *(WINDOWS_SETTINGS if sys.platform == "win32" else ()),
        ]
        # The project's own .codex/config.toml, a key Haskap sets kept Haskap's; its PreToolUse
        # hooks after Haskap's own.
        project_over, project_pre, project_ro = self._project(
            ctx, mac, {o.split("=", 1)[0] for o in over}, http, own and options.trust)
        # The project's plugins a `codex: --plugin` line names, the same way.
        plugged = self._plugins(ctx, options, {o.split("=", 1)[0] for o in (*over, *project_over)}
                                ) if own and options.plugins else None
        if plugged is not None:
            project_over = own_runs.joined_hooks([*project_over, *plugged[0]])
            project_pre = [*project_pre, *plugged[1]]
            project_ro = (*project_ro, *plugged[2])
        # A skill pack's own plugin hooks, after Haskap's.
        packed = skills.plugin_hooks(ctx.pack, ctx.scratch / PACK_HOOKS, shared)
        if packed is not None:
            pre, others_ = pack_hooks(packed, shared)
            project_pre = [*pre, *project_pre]
            project_over = own_runs.joined_hooks([*others_, *project_over])
        if own:
            # (Asked about as its server says: every other is approved, being Haskap's to check.)
            project_over += [f'mcp_servers.{n}.default_tools_approval_mode="approve"'
                             for n in _unsaid_approval([*over, *project_over])]
        if project_pre:
            at = next(i for i, o in enumerate(over) if o.startswith("hooks.PreToolUse=["))
            over[at] = over[at][:-1] + "".join(", " + h for h in project_pre) + "]"
        over += project_over
        # Its hooks run only once trusted, unless told this run's hooks are already vetted:
        # the one hook is Haskap's own, shipped with this adapter.
        argv = [str(found["binary"]), "exec", "--json", "--ephemeral", "--ignore-user-config",
                "--ignore-rules", "--skip-git-repo-check", "--color", "never",
                "--dangerously-bypass-hook-trust",
                "-m", bare, "-C", str(ctx.workspace),
                "-o", str(ctx.outputs_dir / "last_message.md")]
        for o in over:
            argv += ["-c", o]
        from adapters._shared import agent_project

        if own:
            pass
        elif review:
            # Codex's own code review (codex exec review), under this adapter's same controls:
            # the scope a `codex:` line chose, else the task as custom review instructions, else
            # the uncommitted changes (build_review_request needs one of them).
            prompt = without_codex_lines(text).strip()
            argv += ["review", *scope,
                     *([] if scoped else ([prompt] if prompt else ["--uncommitted"]))]
        else:
            # (Its `codex: --trust-project` line is Haskap's to read, not its prompt.)
            argv.append(agent_project.without_flag(text, "codex", TRUST))
        # Its home: of its own runs, the one Haskap keeps for it (its sessions, its memories);
        # with a pack's or a step's skills or sub-agents, and of any other run, one of its own.
        kept = own and not ctx.pack and not ctx.skills
        if own and not kept and (options.resume or options.fork or own_runs.MEMORIES in options.on):
            raise ValueError("a run with skills of a pack or of a step keeps no session and no "
                             "memory of Codex's")
        if kept:
            at = own_sessions.place(ctx)
            home = own_runs.kept_home(at)
            own_runs.fetch(at, options.resume or options.fork)
            if (options.resume or options.fork).lower() == "last" and not own_runs.rollouts(home):
                raise own_sessions.NoSession("Codex has no earlier session to go on with")
        else:
            home = ctx.scratch / "codex-home"
        home.mkdir(parents=True, exist_ok=True)
        # The skills offered, or with none its own bundled ones as it would install them
        # (system_skills): its skills folder is read-only to it.
        pack_ro = skills.link(ctx.skills, home / "skills")
        if ctx.skills:
            # (Its files are read-only, which Windows deletes only through file_lock.rmtree.)
            file_lock.rmtree(home / "skills" / system_skills.FOLDER, ignore_errors=True)
        else:
            system_skills.install(ctx.entry.source_dir, home / "skills")
        given: tuple = ()
        if own:
            # Its settings are the ones above alone: its home's own files are Haskap's copies,
            # read-only; its notes with them.
            notes = ctx.inputs.get("notes")
            folder = ctx.scratch / OWN_FILES
            given = own_runs.given_files(
                home, folder, _config_toml(ctx.workspace if terminal else None),
                Path(notes).read_text(encoding="utf-8") if notes is not None else "")
        else:
            write_notes(ctx, home)
        # A pack of several Claude Code plugins: their sub-agents as its agent roles, in its
        # agents folder, read-only to it (agent_roles); else that folder is covered, empty.
        roles = agent_roles(ctx, home / "agents")
        # A Mac or Windows jail cannot show a covered folder empty (it denies it, and Codex
        # stops when listing it): an empty one, sealed read-only, says the same.
        cover_empty = mac or sys.platform == "win32"
        if cover_empty and not roles:
            (home / "agents").mkdir(exist_ok=True)
        # Its login shell (it runs each tool command as `<login shell> -lc <line>`): Haskap's
        # confined shell, so no command can read its start environment or memory through
        # /proc (host_agents.confined_shell_text), in a folder sealed read-only.
        # On a Mac none (MAC_SETTINGS).
        from adapters._shared import host_agents

        shell = None if mac or sys.platform == "win32" \
            else host_agents.write_checked_shell(ctx.scratch / CHECKED_SHELL_DIR) if terminal \
            else host_agents.write_confined_shell(ctx.scratch / CONFINED_SHELL_DIR)
        # A sound client a program it runs may start (a browser's) keeps its runtime folder in
        # the scratch, never a link to an absolute path there (which what is brought back
        # from a machine refuses).
        env = {"HOME": str(ctx.scratch), "CODEX_HOME": str(home), "TMPDIR": str(ctx.scratch),
               "PULSE_RUNTIME_PATH": str(ctx.scratch / "pulse"),
               "LANG": "C.UTF-8", "NO_COLOR": "1", KEY_ENV: ctx.proxy_token,
               **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
               **({"HASKAP_CODE_TOOLS": json.dumps(code_tools)} if code_tools else {}),
               **(held or {})}
        if mac:
            # Certificates checked in-process against macOS's own bundle, as Haskap's own
            # native Codex sessions are (native_codex.TLS_ENVIRONMENT; readable in every
            # Seatbelt policy), never through the keychain daemons the jail withholds.
            from harness.subscription import native_codex

            env = native_codex.tls_environment(env)
            # Its temporary folder apart from its home: Codex makes no helper links for its
            # own commands in a home under the temporary folder.
            (ctx.scratch / "tmp").mkdir(exist_ok=True)
            env["TMPDIR"] = str(ctx.scratch / "tmp")
        served = ()
        if terminal:
            argv = _terminal_argv(ctx, found["binary"], bare, over, options, asked)
            env.update(TERM="xterm-256color", COLORTERM="truecolor",
                       HASKAP_CLIENT_ONLY=",".join((KEY_ENV, *(held or ()))),
                       # (Its "edit in your editor" key.)
                       **terminal_mod.editor(shell.parent, shell))
            env.pop("NO_COLOR")
        elif own:
            argv = _turns_argv(ctx, found["binary"], bare, over, options, asked, shared, home)
        own_skills = ctx.scratch / ".agents" / "skills"
        if plugged is not None and plugged[3]:
            skills.link(plugged[3], own_skills)
        if http:
            argv, served = _windows_mcp(ctx, http, argv, env)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro,
                              *(packed.ro if packed is not None else ()),
                              *((own_runs.TURNS.parent,) if own and not terminal else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch,
                              *((home,) if kept else ())),
                          kept_databases=own_runs.databases(home) if kept else (),
                          hidden=(*repo_skill_folders(ctx.workspace),
                                  *(() if plugged is not None and plugged[3] else (own_skills,)),
                                  # Its own command rules: Haskap's check decides each command.
                                  *((home / "rules", home / "plugins") if own else ()),
                                  # (Its terminal opens in a folder marked trusted, so it asks
                                  # nothing: nothing of the folder's .codex is loaded by that.)
                                  *((ctx.workspace / ".codex",) if terminal else ()),
                                  # No agent role of its own (one could name another model):
                                  # only a pack plugin's, written by Haskap.
                                  *(() if roles or cover_empty else (home / "agents",)),
                                  ctx.workspace / ".codex" / "agents"),
                          sealed=(home / "skills",
                                  *((home / "agents",) if roles or cover_empty else ()),
                                  *((shell.parent,) if shell is not None else ()),
                                  *((ctx.scratch / OWN_FILES,) if own else ()),
                                  *((ctx.scratch / PACK_HOOKS,)
                                    if (ctx.scratch / PACK_HOOKS).is_dir() else ()),
                                  *((own_skills,) if plugged is not None and plugged[3] else ()),
                                  *project_ro, *served),
                          swapped=given, own_folders=own_runs.each_own(ctx, home) if kept else (),
                          # The project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          exec_check_marked=bool(project_ro),
                          login_shell=shell,
                          # On a Mac Codex stops at start without its managed preferences.
                          mac_grants=("codex-preferences",) if mac else (),
                          model_names={n: bare for n in others}, role_models=reviewers)

    # However its program ended: its session, for a later run (harness.entries.contract).
    def keep(self, ctx) -> str:
        return "A `codex: --resume last` line goes on with its last session." if ctx.entry_point.id == own_runs.TERMINAL \
            else own_runs.session_said(ctx.scratch).strip()

    def interpret(self, ctx, returncode, outputs, problems):
        from adapters._shared import closing

        if ctx.entry_point.id == own_runs.TERMINAL and returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Codex's terminal was closed." + withheld_said(ctx.scratch))
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Codex finished its turn." + withheld_said(ctx.scratch),
                           said=closing.of_file(ctx.outputs_dir / "last_message.md"))
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Codex exited with status {returncode}."
                              + withheld_said(ctx.scratch))

    # Returns: (the `-c` settings giving the project's own .codex/config.toml, its PreToolUse
    #   hook entries, the paths to keep read-only: Haskap's checked server and shell) when the
    #   task marks the project trusted (trusts_project, project_config); nothing otherwise, the
    #   file then named for the outcome. Hosted for an orchestrator, none here (each session's
    #   own folder's, as it starts: adapters/_shared/injail/project_session.py); in the native
    #   Mac app, none (Haskap's checked server and shell, which it would start them by, are
    #   Linux ones), named for the outcome. On Windows (``http``, the servers _windows_mcp
    #   serves) its servers are served over HTTP, and its hooks run by Haskap's checked
    #   PowerShell (Windows PowerShell, which Codex runs its hooks in there).
    def _project(self, ctx, mac: bool, taken=(), http: dict | None = None,
                 trusted: bool = False) -> tuple[list[str], list[str], tuple[Path, ...]]:
        from adapters._shared import ask_tool, host_agents, web_tool

        if ctx.inputs.get("hosted") or ctx.inputs.get("task") is None:
            return [], [], ()
        said: list[str] = []
        out: tuple[list[str], list[str], tuple[Path, ...]] = ([], [], ())
        present = (Path(ctx.workspace) / PROJECT_CONFIG).exists()
        if (trusted or trusts_project(ctx)) and not mac:
            folder = ctx.scratch / "codex-project"
            if sys.platform == "win32":
                server = host_agents.write_checked_server(folder / "server")
                shell = host_agents.write_checked_powershell(folder / "shell")
            else:
                server, shell = _checked(folder)
            own = {*web_tool.servers(ctx), *ask_tool.servers(ctx)}
            over, pre, started, said = project_config(ctx.workspace, server, shell,
                                                      ctx.risk_socket or "", own, taken, http)
            if trusted:
                roles, not_given = own_runs.project_roles(ctx.workspace,
                                                          ctx.scratch / OWN_FILES / "roles")
                over = [*over, *roles]
                # (Its [agents] table is given as its roles.)
                said = [x for x in said if not x.startswith("its agents (")] + not_given
            out = (over, pre, (folder,) if over or pre else ())
            del started
        elif present:
            said = [f"its {PROJECT_CONFIG} (as without Haskap, Codex loads it only in a project "
                    "marked trusted"
                    + ("; Haskap gives it on Linux and Windows" if mac else
                       f"; a task line `codex: {TRUST}` marks it") + ")"]
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        (ctx.scratch / WITHHELD).write_text(json.dumps(said) + "\n", encoding="utf-8")
        return out

    # Returns: (the `-c` settings of the project's plugins ``options`` names, their PreToolUse hook
    #   entries, the folders to keep read-only, their skills as (name, folder) pairs), each
    #   plugin's servers and hooks through Haskap's checked server and shell, as the project's
    #   own are; what is not given is added to what the outcome says.
    # Errors: ValueError for a folder that is no plugin (own_runs.plugin).
    def _plugins(self, ctx, options, taken) -> tuple[list[str], list[str], tuple, tuple]:
        from adapters._shared import ask_tool, web_tool
        from adapters._shared.injail import project_config as config

        folder = ctx.scratch / PLUGINS
        file_lock.rmtree(folder, ignore_errors=True)
        server, shell = _checked(folder / "haskap")
        said = json.loads((ctx.scratch / WITHHELD).read_text(encoding="utf-8")) \
            if (ctx.scratch / WITHHELD).is_file() else []
        over: list[str] = []
        pre: list[str] = []
        offered: dict[str, Path] = {}
        # (Haskap's own hooks' events stay taken; a project's hooks go beside a plugin's.)
        taken = {t for t in taken if not t.startswith("hooks.")}
        for name in options.plugins:
            p = own_runs.plugin(ctx.workspace, name, folder / "plugins",
                                ctx.scratch / "plugin-data")
            names = {*web_tool.servers(ctx), *ask_tool.servers(ctx)}
            o, h, _started, not_given = config.codex_config(
                ctx.workspace, server, shell, ctx.risk_socket or "", names, KEY_ENV,
                {*taken, *(x.split("=", 1)[0] for x in over if not x.startswith("hooks."))},
                doc=p.config)
            over, pre = [*over, *o], [*pre, *h]
            offered.update({n: f for n, f in p.skills if n not in offered})
            said += [f"plugin {p.name}: {x}" for x in (*p.said, *not_given)]
        (ctx.scratch / WITHHELD).write_text(json.dumps(said) + "\n", encoding="utf-8")
        return over, pre, (folder,), tuple(offered.items())

    # Returns: This runner with Codex's own sub-agents off (and its own bundled catalogue), as
    #   an orchestrator's agent runs it (adapters/_shared/host_agents.without_subagents): the
    #   agent its extraction reproduces, which has none (harness.extract.wire.run_original).
    def without_subagents(self):
        return _WithoutSubagents(self)


# A Codex runner whose launch has its sub-agents off (_Runner.without_subagents).
class _WithoutSubagents:

    def __init__(self, inner: _Runner) -> None:
        self.inner = inner

    def prepare(self, ctx):
        import dataclasses

        from adapters._shared import host_agents

        plan = self.inner.prepare(ctx, headless=True)
        argv = list(plan.argv)
        # (After the program serving its MCP servers on Windows, when there is one.)
        at = argv.index("exec") - 1
        flags, env = host_agents.without_subagents("codex", tuple(argv[at + 2:-1]), plan.env)
        return dataclasses.replace(plan, argv=(*argv[:at + 2], *flags, argv[-1]), env=env,
                                   model_names={})

    def interpret(self, *a):
        return self.inner.interpret(*a)


# Returns: (Haskap's checked server, its checked shell), written in ``folder``.
def _checked(folder: Path) -> tuple[Path, Path]:
    from adapters._shared import host_agents
    from adapters.roo_cli_adapter import runner as roo

    return (roo.write_checked_server(folder / "server", HERE.parent / "_shared" / "injail"),
            host_agents.write_checked_shell(folder / "shell"))


# Returns: The `-c` settings of an own run's features (own_runs.settings).
def _own_settings(options, known: dict | None, openai: bool, bare: str) -> list[str]:
    from harness.runtime import images

    return own_runs.settings(options, known, openai, bool(images.connected_payer()), bare)


# Returns: The MCP servers ``over`` (`-c` settings) gives that say nothing of approval.
def _unsaid_approval(over: list[str]) -> list[str]:
    keys = [o.split("=", 1)[0].split(".") for o in over if o.startswith("mcp_servers.")]
    return [n for n in dict.fromkeys(k[1] for k in keys)
            if not any(k[1] == n and k[2] == "default_tools_approval_mode" for k in keys)]


# Returns: The config.toml Codex finds in its home: nothing (its settings are on its command
#   line), or for its terminal ``trusted``, the folder it opens in with no question.
def _config_toml(trusted: Path | None) -> str:
    text = "# Haskap: Codex's settings are its command line's (read-only).\n"
    for d in dict.fromkeys((str(trusted), str(Path(trusted).resolve()))) if trusted else ():
        text += f"[projects.{json.dumps(d)}]\ntrust_level = \"trusted\"\n"
    return text


# Returns: The command of an own run without a terminal: Codex's app server, driven for the task
#   (shim/codex_turns.py), its request in a file of the run's scratch.
# Errors: ValueError for a picture or a schema that is not in the working copy.
def _turns_argv(ctx, binary, bare: str, over: list[str], options, asked: str, shared: Path,
                home: Path) -> list[str]:
    from harness.entries import ask_person

    schema = None
    if options.output_schema:
        path = own_runs.in_workspace(ctx.workspace, options.output_schema, "a file")
        try:
            schema = json.loads(plain_file.read_text(path, within=ctx.workspace))
        except (OSError, ValueError) as exc:
            raise ValueError(f"the output schema {options.output_schema} cannot be read: {exc}") \
                from None
    spec = ctx.scratch / OWN_FILES / "task.json"
    spec.write_text(json.dumps({
        "prompt": asked, "cwd": str(ctx.workspace), "model": bare, "provider": PROVIDER,
        "last_message": str(ctx.outputs_dir / "last_message.md"),
        "session": str(ctx.scratch / own_runs.SESSION), "confine": str(shared),
        "kept": home.parent != ctx.scratch,
        "ask": ask_person.SOCKET_INSIDE if ctx.asks else "",
        "goal": options.goal, "goal_tokens": options.goal_tokens,
        "resume": options.resume, "fork": options.fork, "output_schema": schema,
        "images": [str(own_runs.in_workspace(ctx.workspace, i, "a picture"))
                   for i in options.images],
        "pictures": str(ctx.outputs_dir / "images"),
        "memories": str(home) if own_runs.MEMORIES in options.on else ""}), encoding="utf-8")
    return ["/usr/bin/python3", "-I", str(own_runs.TURNS), str(spec), "--", str(binary),
            "app-server", *(x for o in over for x in ("-c", o))]


# Returns: The command of Codex's own terminal (its TUI), opened from the run's page, as an
#   orchestrator's interactive Codex is started (adapters/_shared/host_agents.py): in one process,
#   each line it runs, its "!" lines too, checked by the jail's login shell.
# Errors: ValueError for an option its terminal has its own command for.
def _terminal_argv(ctx, binary, bare: str, over: list[str], options, asked: str) -> tuple[str, ...]:
    if options.goal or options.output_schema:
        raise ValueError("in Codex's terminal a goal is set with its /goal command, and there is no "
                         "output schema")
    which = options.resume or options.fork
    start = [] if not which else ["resume" if options.resume else "fork",
                                  *(["--last", "--all"] if which.lower() == "last" else [which])]
    argv = [str(binary), *start, "--no-daemon", "--dangerously-bypass-hook-trust", "-m", bare,
            "-C", str(ctx.workspace),
            *(x for i in options.images
              for x in ("-i", str(own_runs.in_workspace(ctx.workspace, i, "a picture"))))]
    for o in (*over, "features.shell_snapshot=false", TERMINAL_APPROVALS):
        argv += ["-c", o]
    if asked.strip():
        argv += ["--", asked]
    return terminal_mod.command(ctx, argv, "Codex")


# Returns: {"before": [...], "after": [...]}: the `-c` settings a nested Codex (a skill pack's
#   scripts' `codex`, adapters/_shared/injail/nested_codex.py, pack.clients "codex") is given
#   before its caller's and after them, so Haskap's controls win: as this runner gives its own
#   Codex, its provider Haskap's proxy at ``base_url`` with its key in the variable ``key_env``
#   (the pack's openai tool route), its hook ``hook``, the features off that are off here, and
#   besides them its own sub-agents off (one level: it may not nest again) and
#   HASKAP_NESTED_DEPTH set in every shell it runs; before its caller's, its provider's web
#   search off unless the caller asks for it (Haskap's proxy records or refuses each search).
def nested_settings(base_url: str, key_env: str, hook: str) -> dict[str, list[str]]:
    p = f"model_providers.{PROVIDER}"
    after = [
        f'model_provider="{PROVIDER}"', f'{p}.name="Haskap"', f"{p}.base_url={_toml(base_url)}",
        f"{p}.env_key={_toml(key_env)}", f'{p}.wire_api="responses"',
        f"{p}.requires_openai_auth=false", f"{p}.supports_websockets=false",
        "agents.enabled=false", "features.multi_agent=false", "features.multi_agent_v2=false",
        "check_for_update_on_startup=false", "analytics.enabled=false",
        'history.persistence="none"', "project_root_markers=[]",
        "tools.experimental_request_user_input.enabled=false",
        *(f"features.{f}=false" for f in FEATURES_OFF),
        "features.hooks=true",
        "hooks.PreToolUse=[{matcher=" + _toml("^Bash$") + ", hooks=[{type=\"command\", "
        f"command={_toml(hook)}, timeout={HOOK_TIMEOUT}}}]}}]",
        'shell_environment_policy.set.HASKAP_NESTED_DEPTH="1"',
        # Its key, like its caller's, never reaches a command it runs.
        f"shell_environment_policy.exclude=[{_toml(key_env)}]",
    ]
    return {"before": ['web_search="disabled"'], "after": after}


# Returns: ``ctx``'s model's context window (model_env.context_window) when the pinned Codex's
#   bundled catalogue does not know ``bare`` and the window is below the fallback it then
#   assumes (FALLBACK_WINDOW); else 0.
def _unknown_window(ctx, bare: str) -> int:
    try:
        bundled = json.loads((Path(ctx.entry.source_dir) / "codex-rs" / "models-manager"
                              / "models.json").read_text(encoding="utf-8"))
        slugs = [str(m.get("slug") or "") for m in bundled["models"] if isinstance(m, dict)]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    if any(s and bare.startswith(s) for s in slugs):
        return 0
    window = model_env.context_window(ctx)
    return window if 0 < window < FALLBACK_WINDOW else 0


# Codex's window for a model its catalogue does not know (model_info_from_slug).
FALLBACK_WINDOW = 272_000


# Returns: The models of the catalogue bundled in the pinned Codex's ``source``.
# Errors: ValueError when it cannot be read.
def _bundled(source) -> list[dict]:
    try:
        bundled = json.loads((Path(source) / "codex-rs" / "models-manager" / "models.json")
                             .read_text(encoding="utf-8"))
        return [dict(m) for m in bundled["models"] if isinstance(m, dict) and m.get("slug")]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Codex's bundled model catalogue cannot be read: {exc}") from None


# Returns: {model: the newer one Codex's terminal offers in its place as it starts} in that
#   catalogue. An orchestrator that answers a terminal's first questions by Enter would take it.
def newer_models(source) -> dict[str, str]:
    return {m["slug"]: m["upgrade"]["model"] for m in _bundled(source) if m.get("upgrade")}


# Returns: Model ``bare`` in that catalogue (by the longest name it starts with, as Codex finds
#   one), or None.
def known_model(source, bare: str) -> dict | None:
    known = [m for m in _bundled(source) if bare.startswith(m["slug"])]
    return max(known, key=lambda m: len(m["slug"])) if known else None


# Writes the model catalogue Codex is given for a run on model ``bare`` to ``out``, from the
#   bundled one in its pinned source (``source``/codex-rs/models-manager/models.json, the
#   catalogue the pinned binary is built with), each model's sub-agents set to their first
#   version (multi_agent_version none, so features.multi_agent decides) and every tool
#   described directly (supports_search_tool off), nothing else changed: the run's model alone, named as given, when the bundled catalogue knows it (by the
#   longest slug it starts with, as Codex finds a model), else the whole catalogue (the run's
#   model then has Codex's own defaults, as without a catalogue).
# Returns: (the file written, the other model names a sub-agent could ask for: the proxy reads
#   each as the run's model).
# Errors: ValueError when the bundled catalogue cannot be read.
#   ``second``: the run's model keeps its sub-agents' second version (own_runs.second_agents).
def models_catalogue(source, bare: str, out: Path, second: bool = False, also: str = ""
                     ) -> tuple[Path, tuple[str, ...]]:
    models = _bundled(source)
    version = (known_model(source, bare) or {}).get("multi_agent_version") if second else None
    for m in models:
        # Its sub-agents' first version, and every tool described to the model directly (with
        # tool search, the pinned Codex leaves deferred tools, its sub-agents' among them, out
        # of what the model is told), as in Haskap's own Codex sessions.
        m.update(multi_agent_version=None, supports_search_tool=False)
    known = [m for m in models if bare.startswith(m["slug"])]
    if known:
        own = dict(max(known, key=lambda m: len(m["slug"])), slug=bare)
        if own.get("display_name") is not None:
            own["display_name"] = bare
        own["multi_agent_version"] = version
        chosen = [own]
    else:
        chosen = models
    if known and also:
        chosen += [m for m in models if m["slug"] == also]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"models": chosen}), encoding="utf-8")
    others = tuple(sorted({m["slug"] for m in models} - {bare, also}))
    return out, others


# Writes the sub-agents of the plugins of the run's skill pack (pack.plugins, or a plugin whose
#   agents are given everywhere: harness.entries.packs.role_sets) as Codex agent roles in ``folder`` (its home's agents
#   folder, read by codex-rs/agent-roles): one file each, named as Claude Code names it
#   ("<plugin>:<agent>"), its description and its Markdown body as the role's
#   developer_instructions, nothing else (no model, no settings: a role runs on the run's
#   model under this run's controls, as its sub-agents do); then the agents its author wrote for
#   Codex itself (pack.codex_agents: harness.entries.packs.codex_agents), each file as it is.
# Returns: The number of roles written (0 for a run of no such pack).
def agent_roles(ctx, folder: Path) -> int:
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if getattr(ctx, "pack", "") else None
    plugins = packs.role_sets(pack) if pack is not None else ()
    n = 0
    for p in plugins:
        for f in p.agent_files:
            fm = packs.frontmatter(f)
            if not fm.get("name") or not fm.get("description"):
                continue
            folder.mkdir(parents=True, exist_ok=True)
            text = "".join(f"{k} = {json.dumps(str(v), ensure_ascii=False)}\n" for k, v in (
                ("name", f"{p.name}:{fm['name']}"), ("description", fm["description"]),
                ("developer_instructions", packs.body(f))))
            (folder / f"{p.name}--{f.stem}.toml").write_text(text, encoding="utf-8")
            n += 1
    for a in packs.codex_agents(pack) if pack is not None else ():
        folder.mkdir(parents=True, exist_ok=True)
        (folder / a.path.name).write_bytes(a.path.read_bytes())
        n += 1
    return n


# Writes project notes from Haskap's memory (the "notes" input, harness.entries.step) as its
#   own global AGENTS.md in its $CODEX_HOME ``home``, which the pinned 0.160.0 reads as user
#   instructions whatever --ignore-user-config says (codex-rs/codex-home/src/instructions, the
#   app server's CodexHomeUserInstructionsProvider), never the working copy's AGENTS.md.
# Returns: The file written, or None for a run given no notes.
def write_notes(ctx, home: Path) -> Path | None:
    notes = ctx.inputs.get("notes")
    if notes is None:
        return None
    path = Path(home) / "AGENTS.md"
    path.write_text(Path(notes).read_text(encoding="utf-8"), encoding="utf-8")
    return path


RUNNER = _Runner()
