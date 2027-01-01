# adapters/roo_cli_adapter/runner.py
# Purpose: How Haskap starts Roo Code CLI (RooCodeInc/Roo-Code apps/cli at its last release,
#   cli-v0.1.17: its release tarball, the Roo Code extension run headless on its VS Code shim,
#   unmodified, its Node packages installed by npm ci from the adapter's lockfile) as a catalog
#   entry, and reads how it ended. Everything is set through its documented flags and variables
#   (apps/cli/README.md, `roo --help`) and the settings files its shim reads
#   (packages/vscode-shim: the extension's global state, secrets and settings folder under
#   ~/.vscode-mock/global-storage), all in catalog_upstream/roo-cli:
#   * `roo --print --prompt-file <task> --output-format stream-json --exit-on-error`, its
#     non-interactive mode, its JSON events kept in its scratch; every action approved by it
#     (print mode without --require-approval: its tools, commands and MCP tools), every
#     command checked by Haskap first (below);
#   * its model at Haskap's proxy through its Roo Code Router provider (--provider roo, an
#     OpenAI Chat Completions client at ROO_CODE_PROVIDER_URL/v1, the variable its README gives
#     for pointing it at another proxy), the run's grant token as its API key (ROO_API_KEY),
#     the run's model by name (--model): on a provider that speaks Chat Completions the proxy
#     forwards it, on every other connection (a plan too) its requests are translated into
#     the provider's protocol and back (harness.providers.translation, harness.entries.rehost).
#     With no saved sign-in in its folder it signs in to nothing, and Roo Code's cloud
#     (settings sync, its telemetry client) has no session to send anything on; its PostHog
#     telemetry has no key in a release build (POSTHOG_API_KEY is never set), and Haskap's
#     global state turns telemetry off besides (telemetrySetting disabled, VS Code's
#     telemetry.telemetryLevel off). It has no update check of its own (`roo upgrade` is a
#     subcommand, refused when hosted);
#   * its own folder (HOME: the CLI's ~/.roo, the shim's ~/.vscode-mock, ~/.agents) in the
#     run's scratch: nothing of the person's. Haskap's files there are read-only to it: its
#     global state (Haskap's switches), its secrets, its global MCP settings (Haskap's servers
#     alone), and its ~/.roo (rules, skills, an empty custom tools folder) and ~/.agents. Its
#     shim writes every setting the CLI gives it (the API key among them, rooApiKey, a global
#     state key) into the global state file; that file read-only, the shim keeps them in memory
#     (its FileMemento's write fails and is ignored), so the grant is never written to disk;
#   * no hook of its own: every command it runs goes through the shell it is given
#     (--terminal-shell, run as `<shell> -c <line>` by its execa terminal), Haskap's checked
#     shell (adapters/_shared/host_agents.write_checked_shell, injail/checked_shell.py), which
#     asks Haskap's check about each command line and runs it, in bash with no profile or rc
#     file, only when allowed, in a Landlock domain of its own and without the grant
#     (HASKAP_CLIENT_ONLY names ROO_API_KEY); a refusal is the command's output, which the model
#     reads. The git it runs itself (the working state and commits an @git-changes or @<hash>
#     mention asks for) starts from `git` on its PATH: Haskap's tool shell before /usr/bin/git,
#     so whatever a repository's configuration makes git run is confined the same way and
#     without the grant;
#   * a project's own custom tools (its customTools experiment, which the CLI turns on: .js/.ts
#     files in ~/.roo/tools and <project>/.roo/tools, loaded into its own process) are checked
#     before it starts: the project's .roo/tools is copied by Haskap into its ~/.roo/tools,
#     read-only, every code file listed with its sha256 (copy_tools); the project's own folder
#     is covered by an empty read-only one, so only the copy loads and nothing can be added;
#     before Roo Code starts, Haskap's code in its process (shim/haskap_roo_preload.mjs, its
#     NODE_OPTIONS) shows each code file of the copy (its node_modules aside) to Haskap's check
#     and starts it only when all are allowed; after that, every module its process loads from
#     outside its pinned installation (what a tool imports or requires from the copy's or the
#     project's node_modules, the bundle it builds for a .ts tool, wherever that came from) is
#     shown to Haskap's check as it loads, the bytes checked being the bytes run, and one
#     refused is not loaded; an import found nowhere beside the copy is looked for beside the
#     project's .roo/tools, as Node would there; the bundler it runs for a .ts tool (the
#     project's esbuild-wasm) runs through Haskap's checked shell (checked, without the grant,
#     confined). The person is told which tools were loaded, by sha256, and how many files
#     they loaded, each checked (Haskap's list of them, LOADED_RECORD), any refused named;
#   * a project's own MCP servers (.roo/mcp.json, kept read-only as it is): Roo Code reads
#     Haskap's copy of that file instead (the same preload), in which each server's command
#     line is started by Haskap's checked server (injail/checked_server.py: checked first,
#     then run without the grant in a Landlock domain of its own, and marked so that every
#     program the server or anything it starts runs is checked at exec by the jail's exec
#     check, LaunchPlan.exec_check_marked, refused when Haskap's check refuses it) and every
#     variable reference (${env:NAME}, ${workspaceFolder}) is given by Haskap, the grant's
#     never (wrapped_mcp); each server's tools are approved as Roo Code approves them (its
#     print mode: the tools a server's alwaysAllow names); servers it connects to by URL are
#     as given, on the jail's network;
#   * a project whose .roo, .roo/tools or .roo/mcp.json is a link is refused, saying why
#     (layout_refusal); in an orchestrator's other folders a project with custom tools or MCP
#     servers of its own still is (project_refusal); on Windows, whose sandbox denies a place
#     only when it is there, the places it covers are made empty before it starts and those
#     made are taken away again when it has ended (MADE_RECORD), leaving the working copy as it
#     was;
#   * its web search and page reading are Haskap's (adapters/_shared/web_tool.py), as for every
#     other host agent: Haskap's web server and Haskap's ask tool (ask_tool) as its global MCP
#     servers, when the run holds a grant for them; it has no web tool of its own.
#   Its own runs (its change and terminal entry points on Linux; not a pack's, not an
#   orchestrator's) go further: kept sessions, the options of its command line, and its terminal
#   on the run's page: own_runs.py's header.
#   For a skill pack the pack's skills are its global skills (~/.roo/skills), read-only.
#   Project notes from Haskap's memory (the "notes" input) are a global rule of its own
#   (~/.roo/rules). A project's own rules, modes (.roomodes), skills, commands and AGENTS.md
#   are read as Roo Code reads them.
#   On Windows (sys.platform == "win32"), which Roo Code publishes no build for, it runs from the
#   same JavaScript (its release's bundle and extension bundle, the same bytes on every
#   platform) on the pinned Node's win32-x64 build, with ripgrep's own Windows build where the
#   extension looks for it (manifest install.extra windows-x64), in Windows' sandbox:
#   * its bundle (WINDOWS_CLI) started as its launcher (bin/roo) would start it, with the
#     variables the launcher sets: the launcher imports the bundle by a path, which Node on
#     Windows cannot import (a drive letter is not a URL scheme), so it cannot start there;
#   * every command in Windows PowerShell, its shell there: --terminal-shell is Haskap's checked
#     PowerShell (host_agents.write_checked_powershell; Roo Code starts it as `<shell> -c
#     <line>`, which it takes as -Command), and ComSpec names Windows PowerShell, the shell its
#     prompt then tells the model it has (its getShell); the grant is left out of every program
#     it starts by Haskap's Node preload in the jail (harness/platform/windows/windows_node_stdio.cjs,
#     HASKAP_CLIENT_ONLY), not by a Landlock domain, which Windows has not; its events kept by
#     the system Python (claude_code_adapter.runner.streamed), which also closes its process to
#     the container's other processes (injail/agent_start.py);
#   * the `wmic` it lists each command's processes with (ps-tree, which stops Roo Code when it
#     cannot start one) is Haskap's (shim/windows_wmic.py, write_wmic): Windows 11 has none from
#     24H2 on;
#   * it starts every stdio MCP server as `cmd.exe /c <command> <args>` there, and cmd.exe in
#     Windows' sandbox starts a program only by the name PATH finds it under: Haskap's servers
#     are programs of its own in BIN_DIR, by name (windows_servers), a project's own servers
#     are started by Haskap's checked server (host_agents.write_checked_server's Windows
#     program, its lines in BusyBox's sh) there, by name, and each value that names a place in
#     the jail (Haskap's servers' values, the risk service's socket) is given by a variable,
#     which the jail rewrites in its environment (never in a file) and Roo Code expands
#     (${env:NAME}); a server's line is checked, but not each program it starts (Windows has
#     no mark that the exec check could enforce for its processes alone: broker._exec_guard);
#   * a project's custom tools are checked as on Linux, Haskap's preload asking the check through
#     the system Python (injail/code_check.py: Node reaches no Unix socket there), and the
#     bundler of a .ts tool run by Haskap's checked shell (BusyBox's sh there);
#   * the git it runs itself is this PC's (jail_path.git_folder), read-only, on its PATH;
#   * a pack's skills are junctions to their read-only folders (a link needs a privilege), and
#     the places covered so that no custom tool or MCP server can be added (covered) are made
#     first when they are not there, as bubblewrap makes them on Linux: Windows' sandbox can
#     deny only a place that is there.
# Used by: harness.entries.run (loaded from this file as RUNNER), adapters/_shared/host_agents.py.

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

from adapters._shared import grant_env, jail_path, model_env, own_sessions
from adapters._shared import terminal as terminal_mod
from adapters._shared.injail import claude_settings, helper_bin
from adapters.roo_cli_adapter import own_runs
from harness.entries import ask_person
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import anchored

HERE = Path(__file__).resolve().parent
# (The win32-x64 zip's node.exe at the top of its folder: manifest install.extra windows-x64.)
NODE = Path("node") / "node.exe" if sys.platform == "win32" else Path("node") / "bin" / "node"
ROO = Path("bin") / "roo"
# On Windows its bundle, which its launcher (ROO, not installed there) imports, started by
# Haskap with the variables the launcher sets (launcher_env).
WINDOWS_CLI = Path("lib") / "index.js"
# Where the extension looks for ripgrep under its app root (the CLI's folder).
RIPGREP = Path("node_modules") / "@vscode" / "ripgrep" / "bin" / (
    "rg.exe" if sys.platform == "win32" else "rg")
# Haskap's programs on its PATH, in its scratch, read-only to it: its git on Linux and macOS; on
# Windows its wmic, Haskap's MCP servers' programs and Haskap's checked server.
BIN_DIR = "roo-bin"
# On Windows: Haskap's wmic (write_wmic), and the variable reference that gives a project's MCP
# server the risk service's socket (wrap_server), which Roo Code expands from its environment.
WMIC = HERE / "shim" / "windows_wmic.py"
RISK_REF = "${env:HASKAP_RISK_SOCKET}"
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "roo-events.jsonl"
# What its own terminal wrote to its standard error.
ERRORS = "roo-terminal.log"
HOME_DIR = "roo-home"
TASK = "roo-task.md"
# Where its VS Code shim keeps the extension's state, under its HOME.
STORAGE = Path(".vscode-mock") / "global-storage"
# The variable that holds the grant token, read by it alone.
GRANT_ENV = "ROO_API_KEY"
# Its tool that starts a task of its own (its orchestrator mode's subtasks): an orchestrator's
# agent runs none (adapters/_shared/host_agents.without_subagents).
AGENT_TOOLS = ["new_task"]
# Haskap's MCP servers' time limit per call (seconds; its own default is 60).
MCP_TIMEOUT_S = 600
# The files its custom tools are loaded from (its CustomToolRegistry: .ts and .js at the top of
# each tools folder), and every file of a project's tools folder that they may load as code
# (what they import, as Node and its esbuild bundling take them): each checked by Haskap first.
TOOL_FILES = (".ts", ".js")
CODE_FILES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
# The most of a project's .roo/tools Haskap copies for it.
MAX_TOOL_FILES = 4000
MAX_TOOL_BYTES = 256 * 1024 * 1024
# The variable references Roo Code puts into an MCP server's settings (its injectVariables:
# ${env:NAME}, NAME as JavaScript's \w takes it).
_ENV_VAR = re.compile(r"\$\{env:([A-Za-z0-9_]+)\}")
# Haskap's code in its own process (shim/haskap_roo_preload.mjs), its project's custom tools'
# list and the project's MCP settings as Roo Code reads them, in its scratch.
PRELOAD = HERE / "shim" / "haskap_roo_preload.mjs"
TOOLS_RECORD = "roo-custom-tools.json"
PROJECT_MCP = "roo-project-mcp.json"
# Haskap's list of what the project's custom tools loaded as code, each checked as it loaded
# (one JSON row a file: its name, sha256, whether it was allowed), written by the preload.
LOADED_RECORD = "roo-tool-loads.jsonl"
# On Windows the places of the working copy Haskap made to cover them (a JSON list of paths,
# deepest last), taken away again when the run has ended (unmade).
MADE_RECORD = "roo-made-covers.json"


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# Returns: Whether ``path`` is a link: a symbolic link, or on Windows a junction too (which a
#   program there may make without a privilege, and which Python does not take for a link).
def linked(path) -> bool:
    return os.path.islink(path) or (sys.platform == "win32" and os.path.isjunction(path))


# Returns: Why Roo Code cannot be run in ``folder`` (its project) with Haskap's controls, or
#   "": a project's .roo, .roo/tools or .roo/mcp.json that is a link (or .roo/tools that is not a
#   folder) cannot be covered or kept read-only as it is, so what it would add could not be kept
#   out of reach of the check.
def layout_refusal(folder: Path) -> str:
    roo = Path(folder) / ".roo"
    if linked(roo):
        return ("the project's .roo is a link, so Haskap cannot keep its custom tools and MCP "
                "servers to the ones it checks")
    tools, mcp = roo / "tools", roo / "mcp.json"
    if linked(tools) or (tools.exists() and not tools.is_dir()):
        return "the project's .roo/tools is not a folder, so Haskap cannot cover it"
    if linked(mcp):
        return "the project's .roo/mcp.json is a link, so Haskap cannot keep it as it is"
    return ""


# Returns: Why Roo Code cannot be started in ``folder``, a folder other than its run's working
#   copy (an orchestrator's other folders: adapters/_shared/host_agents.py), or "": there the
#   project's own custom tools and MCP servers are not the ones Haskap checked and wrapped for
#   the run (those are its working copy's), so a project that has either is refused.
def project_refusal(folder: Path) -> str:
    why = layout_refusal(folder)
    if why:
        return why
    if project_tool_files(folder):
        return ("the project has custom tools of its own (.roo/tools), which Haskap checks only "
                "in the run's working copy")
    if project_servers(folder):
        return ("the project has MCP servers of its own (.roo/mcp.json), which Haskap starts "
                "through its check only in the run's working copy")
    return ""


# Returns: The code files of ``folder``'s .roo/tools (relative paths), its node_modules aside:
#   what Roo Code would load of it (its tools, and what they import from beside them).
def project_tool_files(folder: Path) -> list[str]:
    tools = Path(folder) / ".roo" / "tools"
    if linked(tools) or not tools.is_dir():
        return []
    return sorted(p.relative_to(tools).as_posix() for p in tools.rglob("*")
                  if p.suffix in CODE_FILES and "node_modules" not in p.relative_to(tools).parts
                  and not p.is_dir())


# Returns: The project's MCP settings in ``folder`` (its .roo/mcp.json, read as JSON), or None
#   when it has none, it is not a plain file, or it is not JSON.
def project_mcp(folder: Path) -> dict | None:
    mcp = Path(folder) / ".roo" / "mcp.json"
    if linked(mcp) or not mcp.is_file():
        return None
    try:
        doc = json.loads(anchored.read_bytes(folder, ".roo/mcp.json") or b"")
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


# Returns: Whether ``folder``'s project names MCP servers of its own (.roo/mcp.json), or has
#   one Haskap cannot read as JSON (Roo Code would read it itself).
def project_servers(folder: Path) -> bool:
    mcp = Path(folder) / ".roo" / "mcp.json"
    if linked(mcp) or not mcp.is_file():
        return False
    doc = project_mcp(folder)
    return doc is None or bool(doc.get("mcpServers"))


# Returns: ``value`` (a string, or a list or mapping of them) with the variables Roo Code puts
#   into an MCP server's settings (its injectVariables: ${env:NAME}, then ${workspaceFolder})
#   given here, as it would: NAME from ``env``, "" when ``env`` has none (Roo Code would leave
#   the reference as it is, or give the variable of its own process: the grant's among them),
#   the workspace as ``workspace``. Other values unchanged.
def resolve_vars(value, env: dict[str, str], workspace: str):
    if isinstance(value, str):
        out = _ENV_VAR.sub(lambda m: env.get(m.group(1), ""), value)
        return out.replace("${workspaceFolder}", workspace)
    if isinstance(value, list):
        return [resolve_vars(v, env, workspace) for v in value]
    if isinstance(value, dict):
        return {k: resolve_vars(v, env, workspace) for k, v in value.items()}
    return value


# Returns: One of the project's MCP servers (``cfg``, its entry in .roo/mcp.json) as Roo Code is
#   given it: its variables given here (resolve_vars, with ``env`` and ``workspace``), and, for
#   a server it starts (its command), that command line started by Haskap's checked server
#   ``shell`` (`shell -c '<command> <args>'`, injail/checked_server.py: checked by the run's
#   risk service, at ``risk_socket``, before it runs, then run without the grant in a Landlock
#   domain of its own, each program it starts checked at exec); its other settings (its cwd, environment, timeout, allowed and disabled tools) as
#   given. A server Roo Code would refuse as given (no command line it would take) is left so;
#   one whose environment names a variable that changes what its line runs (PATH, LD_PRELOAD,
#   NODE_OPTIONS... claude_settings.claude_env_loads) is disabled.
def wrap_server(cfg, shell: Path, env: dict[str, str], workspace: str, risk_socket: str):
    if not isinstance(cfg, dict):
        return cfg
    out = resolve_vars(cfg, env, workspace)
    command, args, own = out.get("command"), out.get("args"), out.get("env")
    if isinstance(own, dict) and any(claude_settings.claude_env_loads(k) for k in own):
        # (A variable that changes what its checked line runs: PATH, LD_PRELOAD, NODE_OPTIONS...
        # the server is not started.)
        return {**{k: v for k, v in out.items() if k not in ("command", "args", "env")},
                "command": "/nonexistent-haskap-refused", "disabled": True}
    if "command" not in out or not isinstance(command, str) or not command \
            or not (args is None or (isinstance(args, list)
                                     and all(isinstance(a, str) for a in args))) \
            or not (own is None or (isinstance(own, dict)
                                    and all(isinstance(v, str) for v in own.values()))):
        return out
    out["command"] = str(shell)
    out["args"] = ["-c", shlex.join([command, *(args or [])])]
    out["env"] = {**(own or {}), **({"HASKAP_RISK_SOCKET": risk_socket} if risk_socket else {})}
    return out


# Returns: The text Roo Code reads as the project's MCP settings (served for its .roo/mcp.json
#   by the preload, shim/haskap_roo_preload.mjs): its servers each wrapped (wrap_server), or, for
#   a file Haskap cannot read as JSON, a text Roo Code cannot either (it then starts none, saying
#   so, as it would). ``risk_socket`` may be RISK_REF (on Windows), the one reference left for
#   Roo Code to give.
# Errors: ValueError when any other variable reference would be left for Roo Code to give.
def wrapped_mcp(folder: Path, shell: Path, env: dict[str, str], risk_socket: str) -> str:
    doc = project_mcp(folder)
    if doc is None:
        return "Haskap could not read the project's .roo/mcp.json as JSON.\n"
    servers = doc.get("mcpServers")
    workspace = Path(folder).as_posix()
    if isinstance(servers, dict):
        servers = {name: wrap_server(cfg, shell, env, workspace, risk_socket)
                   for name, cfg in servers.items()}
    text = json.dumps({**doc, "mcpServers": servers}, indent=2) + "\n"
    rest = text.replace(json.dumps(RISK_REF), "") if risk_socket == RISK_REF else text
    if _ENV_VAR.search(rest) or "${workspaceFolder}" in rest:
        raise ValueError("the project's MCP settings name a variable Haskap could not give")
    return text


# Copies ``folder``'s .roo/tools (regular files in plain folders only) into ``dest`` (its
# ~/.roo/tools, read-only to it) and lists every file with its sha256 in ``record``: its code
# files (project_tool_files) marked to be checked before Roo Code starts
# (shim/haskap_roo_preload.mjs), its node_modules and other files (data, .env) not.
# Returns: the list ([{"rel", "path", "sha256", "bytes", "check"}]).
# Errors: ValueError for a link, a special file, or more than Haskap copies.
def copy_tools(folder: Path, dest: Path, record: Path) -> list[dict]:
    import hashlib
    import os
    import stat as stat_

    tools = Path(folder) / ".roo" / "tools"
    rows: list[dict] = []
    if linked(tools) or not tools.is_dir():
        record.write_text(json.dumps({"files": rows}, indent=2) + "\n", encoding="utf-8")
        return rows
    check = set(project_tool_files(folder))
    total = 0
    for here, dirs, names in os.walk(tools, followlinks=False):
        for d in dirs:
            if linked(os.path.join(here, d)):
                raise ValueError(f"the project's .roo/tools holds a link "
                                 f"({Path(here, d).relative_to(tools)}), which Haskap does not "
                                 "copy for Roo Code")
        for n in sorted(names):
            src = Path(here) / n
            rel = src.relative_to(tools).as_posix()
            st = os.lstat(src)
            if not stat_.S_ISREG(st.st_mode):
                raise ValueError(f"the project's .roo/tools holds a link or special file "
                                 f"({rel}), which Haskap does not copy for Roo Code")
            total += st.st_size
            if len(rows) >= MAX_TOOL_FILES or total > MAX_TOOL_BYTES:
                raise ValueError("the project's .roo/tools is larger than Haskap copies for "
                                 f"Roo Code ({MAX_TOOL_FILES} files, {MAX_TOOL_BYTES} bytes)")
            try:
                data = anchored.read_bytes(folder, f".roo/tools/{rel}")
            except anchored.UnsafePath:
                data = None
            if data is None:
                raise ValueError(f"the project's .roo/tools/{rel} was changed as Haskap copied it for Roo Code: "
                                 "start the run again")
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            rows.append({"rel": f".roo/tools/{rel}", "path": str(target),
                         "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                         "check": rel in check})
    record.write_text(json.dumps({"files": rows}, indent=2) + "\n", encoding="utf-8")
    return rows


# Returns: (the paths to cover with an empty read-only folder, the paths to keep read-only as
#   they are) so that no custom tool or MCP server can be added to ``folder``'s project while
#   Roo Code works there: its .roo/tools; its .roo/mcp.json, kept as it is when it is a file,
#   else covered.
def covered(folder: Path) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    roo = Path(folder) / ".roo"
    mcp = roo / "mcp.json"
    if mcp.is_file() and not linked(mcp):
        return (roo / "tools",), (mcp,)
    return (roo / "tools", mcp), ()


# Returns: Haskap's MCP servers for the run, as its global MCP settings ({"mcpServers": {name:
#   its entry}}): its web tools and its ask tool, when the run holds a grant for them, each
#   started with its own environment alone (Roo Code gives a server only HOME, LOGNAME, PATH,
#   SHELL, TERM and USER of its own), each tool allowed; no servers otherwise. On Windows each
#   as windows_servers gives it (its program written into ``ctx``'s scratch).
def mcp_settings(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if sys.platform == "win32":
        own = windows_servers(own, Path(ctx.scratch) / BIN_DIR)
    else:
        # (The run's search grant by its own variable, never in this file: search_env.)
        own, _held = grant_env.web_servers(ctx, own, "${env:%s}")
    return {"mcpServers": {name: {"type": "stdio", "command": s["command"],
                                  "args": list(s["args"]), "env": dict(s["env"]),
                                  "alwaysAllow": list(s["tools"]), "timeout": MCP_TIMEOUT_S}
                           for name, s in own.items()}}


# Returns: The variables mcp_settings' servers name in its environment (grant_env.web_servers).
def search_env(ctx) -> dict[str, str]:
    from adapters._shared import web_tool

    if sys.platform == "win32":
        return {}
    return grant_env.web_servers(ctx, web_tool.servers(ctx), "${env:%s}")[1]


# Returns: Haskap's MCP servers ``own`` ({name: web_tool.servers' form}) as Roo Code is given
#   them on Windows, where it starts each as `cmd.exe /c <command> <args>` and cmd.exe in Windows'
#   sandbox starts a program only by the name PATH finds it under: each a program of its own,
#   haskap-mcp-<n>.exe in ``folder`` (on its PATH), which runs the server's command line on
#   Haskap's own interpreter (gemini_cli_adapter.runner.windows_servers), named by name with no
#   arguments; its values by the variables gemini_cli_adapter.runner.mcp_values gives in its
#   environment (where the jail rewrites what names a place), as ${env:NAME}, which Roo Code
#   expands.
def windows_servers(own: dict, folder: Path) -> dict:
    from adapters.gemini_cli_adapter import runner as gemini
    from harness.platform.windows import windows_launcher
    from harness.subscription import codex_runtime

    out = {}
    for n, (name, s) in enumerate(gemini.windows_servers(own).items()):
        program = f"haskap-mcp-{n}"
        windows_launcher.write_command(Path(folder) / f"{program}.exe",
                                       [s["command"], *s["args"]], codex_runtime.system_python())
        out[name] = {**s, "command": program, "args": [],
                     "env": {k: "${env:" + v[2:-1] + "}" for k, v in s["env"].items()}}
    return out


# Returns: Haskap's switches in its global state (the shim's global-state.json): its
#   telemetry off (its own setting and VS Code's telemetry level, which its PostHog client
#   reads), and ``disabled`` its tools turned off (its disabledTools setting, refused when
#   called too).
def global_state(disabled: tuple[str, ...] = (), asks: bool = False) -> dict:
    return {"telemetrySetting": "disabled", "telemetry.telemetryLevel": "off",
            "disabledTools": list(disabled),
            # (A question with nobody to put it to would hold the run to its time limit: it takes
            # the first answer Roo Code suggests, as its print mode does.)
            "alwaysAllowFollowupQuestions": not asks, "followupAutoApproveTimeoutMs": 1000}


# Returns: The path of its global state file in its folder ``home``.
def state_file(home: Path) -> Path:
    return Path(home) / STORAGE / "global-state.json"


# Returns: (its folder, the paths of it that are read-only to it): its folder in ``scratch``
#   with Haskap's global state, secrets, MCP settings and ~/.roo (the run's pack skills and
#   notes, an empty custom tools folder) and an empty ~/.agents.
def write_home(ctx, scratch: Path) -> tuple[Path, tuple[Path, ...]]:
    home = Path(scratch) / HOME_DIR
    roo, agents, storage = home / ".roo", home / ".agents", home / STORAGE
    for d in (roo / "rules", roo / "skills", roo / "tools", agents, storage / "settings"):
        d.mkdir(parents=True, exist_ok=True)
    state = state_file(home)
    state.write_text(json.dumps(global_state(asks=own_runs.applies(ctx)), indent=2) + "\n", encoding="utf-8")
    secrets = storage / "secrets.json"
    secrets.write_text("{}\n", encoding="utf-8")
    mcp = storage / "settings" / "mcp_settings.json"
    mcp.write_text(json.dumps(mcp_settings(ctx), indent=2) + "\n", encoding="utf-8")
    # A pack's skills, its only global skills (each a link to its read-only folder; on Windows,
    # where a link needs a privilege, a junction).
    for name, path in getattr(ctx, "skills", ()) or ():
        link = roo / "skills" / name
        if link.exists():
            continue
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(Path(path).resolve()), str(link))
        else:
            link.symlink_to(Path(path))
    notes = ctx.inputs.get("notes")
    if notes is not None:
        (roo / "rules" / "haskap-notes.md").write_text(
            Path(notes).read_text(encoding="utf-8"), encoding="utf-8")
    return home, (roo, agents, state, secrets, mcp)


# Returns: Haskap's checked server (injail/checked_server.py, in ``shared``) written as
#   ``folder``/checked-server: what each of the project's own MCP servers is started through.
def write_checked_server(folder: Path, shared: Path) -> Path:
    from adapters._shared import host_agents

    return host_agents.safe_write_program(Path(folder) / "checked-server", "\n".join([
        "#!/bin/sh",
        "# Written by Haskap (adapters/roo_cli_adapter/runner.py): a project MCP server's",
        "# command line, checked first, run confined and without the grant, its programs",
        "# checked at exec (injail/checked_server.py).",
        (f"exec /usr/bin/python3 -I {shlex.quote(str(shared / 'checked_server.py'))} "
         '"$@"')]) + "\n")


# Returns: The `git` its PATH starts (``folder``/git): the system's git through Haskap's tool
#   shell (injail/tool_shell.py: in a Landlock domain of its own, without the grant), or None
#   where the jail has no git (it then runs none).
def write_git(folder: Path, shared: Path) -> Path | None:
    git = shutil.which("git", path="/usr/bin:/bin")
    if git is None:
        return None
    from adapters._shared import host_agents

    return host_agents.safe_write_program(Path(folder) / "git", "\n".join([
        "#!/bin/sh",
        "# Written by Haskap (adapters/roo_cli_adapter/runner.py): the git Roo Code runs, in a",
        "# Landlock domain of its own and without the grant (injail/tool_shell.py).",
        f'exec {helper_bin.command(shared / "tool_shell.py", git)} "$@"']) + "\n")


# Returns: On Windows, the `wmic` its PATH starts (``folder``/wmic.exe): Haskap's
#   (shim/windows_wmic.py) on Haskap's own interpreter (harness/platform/windows/windows_launcher.py).
def write_wmic(folder: Path) -> Path:
    from harness.platform.windows import windows_launcher
    from harness.subscription import codex_runtime

    source = "\n".join([
        "# Written by Haskap (adapters/roo_cli_adapter/runner.py): shim/windows_wmic.py.",
        "import sys",
        f"sys.path.insert(0, {str(WMIC.parent)!r})",
        "import windows_wmic",
        "sys.exit(windows_wmic.main(sys.argv[1:]))"]) + "\n"
    return windows_launcher.write_program(Path(folder) / "wmic.exe", codex_runtime.system_python(),
                                          source)


# Returns: The variables its launcher (bin/roo) sets before it imports its bundle, for its
#   installation ``install``: the CLI's folder (where the extension looks for ripgrep), the
#   extension's, and ripgrep's (which nothing of it reads); given by Haskap where it starts the
#   bundle itself (Windows).
def launcher_env(install: Path) -> dict[str, str]:
    return {"ROO_CLI_ROOT": str(install), "ROO_EXTENSION_PATH": str(Path(install) / "extension"),
            "ROO_RIPGREP_PATH": str(Path(install) / RIPGREP)}


# The only flag a task's "roo:" line may give: the mode Roo Code starts in (--mode <id>). Its
# provider, model, keys, shell, non-interactive mode, the task and where state lives are the
# run's, which Haskap sets.
TASK_LINE_ALLOWED = frozenset({"--mode"})


# Returns: Roo Code's own options from the task's "roo:" lines, in order: only the mode to start
#   in (`roo: --mode architect`, `roo: --mode=ask`, or a project's own .roomodes mode by its id),
#   as its command line takes it (--mode <id>); Haskap always starts it in the default `code`
#   mode otherwise.
# Errors: ValueError for anything other than a --mode with a value, or a line it cannot read.
def task_options(task: Path) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r"^\s*roo\s*:\s*(.*?)\s*$", Path(task).read_text(encoding="utf-8"),
                         re.IGNORECASE | re.MULTILINE):
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"the task's roo: line cannot be read: {exc}") from None
        i = 0
        while i < len(args):
            flag, eq, inline = args[i].partition("=")
            if flag not in TASK_LINE_ALLOWED:
                raise ValueError(f"the task's roo: line gives {flag}, which Haskap does not take "
                                 "there (only --mode <id>)")
            value = inline if eq else (args[i + 1] if i + 1 < len(args) else "")
            if not value:
                raise ValueError(f"the task's roo: line gives {flag} with no mode")
            out += [flag, value]
            i += 1 if eq else 2
    return out


# Returns: Its command line's controls for the run: its provider, its model and its shell, and
#   the mode a task's "roo:" line asks it to start in (task_options).
def options(ctx, shell: Path, extra: list[str] = ()) -> list[str]:
    return ["--provider", "roo", "--model", _bare(ctx), "--terminal-shell", str(shell),
            *extra]


# Returns: The environment it runs with: ``home`` its folder, ``bins`` the folders first on
#   its PATH (its git; on Windows BIN_DIR), ``node`` its Node's folder. On Windows its PATH also
#   has this PC's git (jail_path.git_folder), Windows' system folder and Windows PowerShell's;
#   ComSpec names Windows PowerShell (its shell there); and it has the variables its launcher
#   would set (launcher_env) and Haskap's MCP servers' values (gemini_cli_adapter.runner
#   .mcp_values, which windows_servers names).
def environment(ctx, home: Path, bins: tuple[Path, ...], node: Path) -> dict[str, str]:
    windows = sys.platform == "win32"
    if windows:
        from adapters.gemini_cli_adapter import runner as gemini
        from adapters.qwen_code_adapter import runner as qwen

        root = os.environ.get("SystemRoot") or r"C:\Windows"
        path = os.pathsep.join([*(str(b) for b in bins), str(node),
                                *(str(g) for g in jail_path.git_folder()),
                                os.path.join(root, "System32"),
                                os.path.join(root, "System32", "WindowsPowerShell", "v1.0")])
        own = {"ComSpec": qwen.windows_powershell(), **launcher_env(ctx.install_dir),
               **gemini.mcp_values(ctx)}
    else:
        path = ":".join([*(str(b) for b in bins), str(node), "/usr/bin", "/bin"])
        own = search_env(ctx)
    hidden = (GRANT_ENV, *(() if windows else own))
    return {
        "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
        "NO_COLOR": "1",
        "PATH": path,
        **own,
        # Its Roo Code Router provider at Haskap's proxy.
        "ROO_CODE_PROVIDER_URL": model_env.base_url(ctx),
        # The grant token as its API key, read by it alone and kept out of every command it
        # runs (HASKAP_CLIENT_ONLY), never written into a file.
        GRANT_ENV: ctx.proxy_token,
        "HASKAP_CLIENT_ONLY": ",".join(hidden),
        **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
    }


# Returns: (``env``, the files to keep read-only) with the project's own custom tools and MCP
#   servers given to Roo Code through Haskap (``ctx``'s working copy; ``home`` its folder,
#   ``shell`` Haskap's checked shell, ``server`` its checked server): its .roo/tools copied into
#   its ~/.roo/tools, each code file listed to be checked before it starts (copy_tools), and
#   what they load checked as it loads, its .ts tools' bundler run by ``shell``; its
#   .roo/mcp.json read as Haskap's copy with each server's command started by ``server``
#   (wrapped_mcp); both through Haskap's code in its process (PRELOAD, its NODE_OPTIONS).
#   ``env`` as it is when the project has neither. On Windows: the bundler's shell is Haskap's
#   checked shell (BusyBox's sh, written beside ``shell``), as the preload's command line for it
#   is a POSIX one; the preload asks the check through the system Python (HASKAP_PYTHON,
#   HASKAP_INJAIL); each server is started by ``server``'s name (cmd.exe, which Roo Code starts
#   it with there, finds it on its PATH), given the risk service's socket by RISK_REF.
def with_project_tools_and_servers(ctx, env: dict, home: Path, shell: Path, server: Path
                                   ) -> tuple[dict, tuple[Path, ...]]:
    env, own = dict(env), []
    windows = sys.platform == "win32"
    if project_tool_files(ctx.workspace):
        record = ctx.scratch / TOOLS_RECORD
        copy = home / ".roo" / "tools"
        copy_tools(ctx.workspace, copy, record)
        env["HASKAP_ROO_TOOLS"] = str(record)
        # What is not checked as it loads (its pinned installation, Haskap's own code), where
        # the copy is and where the project's own tools would be, the bundler's shell, and
        # Haskap's list of what loaded.
        env["HASKAP_ROO_TRUSTED"] = os.pathsep.join((str(ctx.install_dir), str(PRELOAD.parent)))
        env["HASKAP_ROO_COPY"] = str(copy)
        env["HASKAP_ROO_PROJECT_TOOLS"] = str(Path(ctx.workspace) / ".roo" / "tools")
        if windows:
            from adapters._shared import host_agents
            from harness.subscription import codex_runtime

            env["HASKAP_ROO_SHELL"] = str(host_agents.write_checked_shell(
                Path(shell).parent.with_name("bundler-shell")))
            env["HASKAP_PYTHON"] = codex_runtime.system_python()
            env["HASKAP_INJAIL"] = str(HERE.parent / "_shared" / "injail")
            own.append(Path(env["HASKAP_ROO_SHELL"]).parent)
        else:
            env["HASKAP_ROO_SHELL"] = str(shell)
        env["HASKAP_ROO_LOADED"] = str(ctx.scratch / LOADED_RECORD)
        own.append(record)
    if project_servers(ctx.workspace):
        served = ctx.scratch / PROJECT_MCP
        safe = {k: v for k, v in env.items() if k not in (GRANT_ENV, grant_env.OWN_SEARCH)}
        risk = (RISK_REF if windows else ctx.risk_socket) if ctx.risk_socket else ""
        served.write_text(wrapped_mcp(ctx.workspace, Path(server.stem) if windows else server,
                                      safe, risk), encoding="utf-8")
        env["HASKAP_ROO_PROJECT_MCP"] = str(Path(ctx.workspace) / ".roo" / "mcp.json")
        env["HASKAP_ROO_PROJECT_MCP_FROM"] = str(served)
        own.append(served)
    if own:
        env["NODE_OPTIONS"] = f"--import={json.dumps(PRELOAD.as_uri())}"
    return env, tuple(own)


class _Runner:

    # Returns: The LaunchPlan: its program with its own folder, its JSON events written to its
    #   scratch.
    # Errors: ValueError when it is not installed as pinned, has no task, or the project's
    #   .roo is laid out so Haskap cannot keep its tools and servers to the checked ones
    #   (layout_refusal, copy_tools, wrapped_mcp).
    def prepare(self, ctx):
        windows = sys.platform == "win32"
        node = ctx.install_dir / NODE
        roo = ctx.install_dir / (WINDOWS_CLI if windows else ROO)
        if not node.is_file() or not roo.is_file():
            raise ValueError("the pinned Roo Code CLI is not installed")
        task = ctx.inputs.get("task")
        # Its own runs (own_runs.py): the task's "roo:" lines, kept tasks, its terminal.
        own_run = own_runs.applies(ctx)
        terminal = own_run and ctx.entry_point.id == own_runs.TERMINAL
        if ctx.entry_point.id == own_runs.TERMINAL and not own_run:
            raise ValueError("Roo Code's terminal opens on Linux only, and not for a skill pack")
        if task is None and not terminal:
            raise ValueError("Roo Code CLI needs a task")
        why = layout_refusal(ctx.workspace)
        if why:
            raise ValueError(why)
        from adapters._shared import host_agents
        from adapters.claude_code_adapter import runner as claude

        shared = HERE.parent / "_shared" / "injail"
        bins = ctx.scratch / BIN_DIR
        if windows:
            # Its shell Haskap's checked PowerShell; its wmic and Haskap's checked server
            # Haskap's programs on its PATH (BIN_DIR); its git this PC's (environment).
            shell = host_agents.write_checked_powershell(ctx.scratch / "checked-shell")
            server = host_agents.write_checked_server(bins)
            write_wmic(bins)
            git = None
        else:
            shell = host_agents.write_checked_shell(ctx.scratch / "checked-shell")
            server = write_checked_server(ctx.scratch / "checked-server", shared)
            git = write_git(bins, shared)
        home, sealed = write_home(ctx, ctx.scratch)
        prompt = ctx.scratch / TASK
        if own_run:
            argv = self._own_argv(ctx, [str(node), str(roo)], shell, home, prompt, task, terminal)
        else:
            extra = task_options(Path(task))
            # The task without its "roo:" lines (they are its options, not its prompt).
            prompt.write_text("".join(
                line for line in Path(task).read_text(encoding="utf-8").splitlines(True)
                if not line.lstrip().lower().startswith("roo:")), encoding="utf-8")
            inner = [str(node), str(roo), "--print", "--prompt-file", str(prompt),
                     "--output-format", "stream-json", "--exit-on-error",
                     *options(ctx, shell, extra)]
            # Its events kept whole: a shell started as `exec`, the arguments passed as arguments
            # (on Windows the system Python).
            argv = claude.streamed(inner)
        bins = (bins,) if windows else (git.parent,) if git is not None else ()
        env = {**environment(ctx, home, bins, node.parent),
               "HASKAP_STREAM": str(ctx.scratch / EVENTS)}
        if own_run:
            # (Its terminal drops the shell its command line names: PRELOAD gives it.)
            env["HASKAP_ROO_COMMAND_SHELL"] = str(shell)
            env["NODE_OPTIONS"] = f"--import={json.dumps(PRELOAD.as_uri())}"
        if terminal:
            env = {**{k: v for k, v in env.items() if k != "NO_COLOR"},
                   "TERM": "xterm-256color", "COLORTERM": "truecolor",
                   **terminal_mod.editor(shell.parent, shell)}
        env, own = with_project_tools_and_servers(ctx, env, home, shell, server)
        hidden, kept = covered(ctx.workspace)
        if windows:
            # (Windows' sandbox denies a place only when it is there: made first, empty, as
            # bubblewrap makes the places it covers; those made, and the .roo folder they are
            # in, recorded to be taken away again when it has ended.)
            made = [str(p) for p in (Path(ctx.workspace) / ".roo", *hidden)
                    if not os.path.lexists(p)]
            (ctx.scratch / MADE_RECORD).write_text(json.dumps(made), encoding="utf-8")
            for p in hidden:
                p.mkdir(parents=True, exist_ok=True)
        pack_ro = tuple(Path(p) for _n, p in ctx.skills)
        notes = ctx.inputs.get("notes")
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro,
                              *((PRELOAD.parent,) if own or own_run or windows else ()),
                              *((Path(notes),) if notes is not None else ()),
                              *(windows_ro() if windows else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch,
                              *((own_runs.tasks(own_sessions.place(ctx)),) if own_run else ())),
                          hidden=hidden,
                          # Its settings and folders that would add tools or servers, the
                          # project's checked tools and wrapped servers, its checked shell and
                          # its git (on Windows Haskap's programs on its PATH) are read-only.
                          sealed=tuple(dict.fromkeys((*sealed, *kept, *own, shell.parent,
                                                      server.parent, *bins))),
                          # A project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          exec_check_marked=project_servers(ctx.workspace))

    # Returns: The command of one of its own runs (own_runs.py): ``program`` with the options the
    #   task's "roo:" lines give, on a new task or one it goes on with, its folder of tasks in
    #   ``home`` the kept one; driven by shim/roo_turns.py, its words in ``prompt``; or its
    #   ``terminal``.
    # Errors: ValueError for an option that is not given, or no such task.
    def _own_argv(self, ctx, program: list[str], shell: Path, home: Path, prompt: Path, task,
                  terminal: bool) -> list[str]:
        given, text = own_runs.read(
            Path(task).read_text(encoding="utf-8") if task is not None else "", terminal)
        session, sid, goes_on = own_runs.resumed(own_sessions.place(ctx), given)
        (home / STORAGE / "tasks").symlink_to(own_runs.tasks(own_sessions.place(ctx)))
        (ctx.scratch / own_runs.RECORD).write_text(json.dumps({"id": sid}), encoding="utf-8")
        own_sessions.going(own_sessions.place(ctx), sid)
        inner = [*program, *options(ctx, shell, given.args()), *session]
        if terminal:
            words = [text.strip()] if text.strip() else []
            # (A new session with no words yet: it makes its task's id itself.)
            inner = inner if words or goes_on else inner[:-2]
            # (Its errors kept in a file: the providers a run does not use, which its network
            # does not reach, would fill its screen with them.)
            return list(terminal_mod.command(
                ctx, ["/bin/sh", "-c", 'exec "$@" 2> ' + shlex.quote(str(ctx.scratch / ERRORS)),
                      "sh", *inner, *(("--", *words) if words else ())], "Roo Code"))
        prompt.write_text(json.dumps({
            "command": own_runs.command(text, sid, goes_on),
            "ask": ask_person.SOCKET_INSIDE if getattr(ctx, "asks", False) else ""}),
            encoding="utf-8")
        inner = [*(inner if goes_on else inner[:-2]), "--print", "--output-format", "stream-json",
                 "--exit-on-error", "--stdin-prompt-stream"]
        return ["/usr/bin/python3", "-I", str(own_runs.TURNS), str(prompt), "--", *inner]

    # Returns: What the outcome says of the task one of its own runs left, noted as its project's
    #   last; "" for none.
    def _kept(self, ctx) -> str:
        record = ctx.scratch / own_runs.RECORD
        try:
            sid = str(json.loads(record.read_text(encoding="utf-8")).get("id") or "")
        except (OSError, ValueError):
            return ""
        if ctx.entry_point.id == own_runs.TERMINAL:
            sid = own_runs.newest_task(own_sessions.place(ctx), record.stat().st_mtime) or sid
        return f" Its session is kept: a `roo: --session-id {sid}` line goes on with it." \
            if own_runs.ended(own_sessions.place(ctx), sid) else ""

    # Prepared but never launched, or launched and ended (harness.entries.run): on Windows the
    # empty folders prepare made in the working copy to cover them are taken away again.
    def ended(self, ctx):
        unmade(ctx.scratch / MADE_RECORD, ctx.workspace)
        own_sessions.over(own_sessions.place(ctx))

    # Returns: completed when its result says it succeeded; failed otherwise, saying what it
    #   reported.
    def interpret(self, ctx, returncode, outputs, problems):
        kept = self._kept(ctx) if own_runs.applies(ctx) else ""
        if ctx.entry_point.id == own_runs.TERMINAL and returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Roo Code's terminal was closed." + kept
                                  + checked_tools_said(ctx.scratch / TOOLS_RECORD)
                                  + loads_said(ctx.scratch / LOADED_RECORD))
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), {})
        calls = sum(1 for e in seen if e.get("type") == "tool_use")
        detail = f" ({calls} tool calls)" if calls else ""
        if returncode == 0 and not problems and result.get("success") is True:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Roo Code CLI finished its task{detail}." + kept
                                  + checked_tools_said(ctx.scratch / TOOLS_RECORD)
                                  + loads_said(ctx.scratch / LOADED_RECORD))
        why = next((str(e.get("content") or "")[:500] for e in reversed(seen)
                    if e.get("type") == "error" and e.get("content")), "")
        if not why and ctx.entry_point.id == own_runs.TERMINAL:
            try:
                why = (ctx.scratch / ERRORS).read_text(encoding="utf-8", errors="replace")[-500:]
            except OSError:
                pass
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Roo Code CLI exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".") + kept
                              + loads_said(ctx.scratch / LOADED_RECORD))


# Takes away the places ``record`` (MADE_RECORD) lists that are still empty folders, the deepest
# first, then the record: what Haskap made in the working copy to cover it, and nothing the run
# put there. Its jail could write the record: a place it names outside ``workspace``, or reached
# through a link out of it, stays. Nothing when there is no record.
def unmade(record: Path, workspace: Path) -> None:
    try:
        made = json.loads(Path(record).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for p in sorted(map(Path, made), key=lambda x: len(x.parts), reverse=True):
        try:
            if p.parent.resolve().is_relative_to(Path(workspace).resolve()) \
                    and p.is_dir() and not p.is_symlink() and not any(p.iterdir()):
                p.rmdir()
        except OSError:
            pass
    Path(record).unlink(missing_ok=True)


# Returns: What its jail must also read on Windows: the pinned BusyBox's folder (Haskap's checked
#   server and the bundler's checked shell run their lines in its sh) and this PC's git's
#   (jail_path.git_folder).
def windows_ro() -> tuple[Path, ...]:
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    return (*((busybox.parent,) if busybox is not None else ()), *jail_path.git_folder())


# Returns: What the person is told of the project's custom tools Roo Code was given (the list
#   Haskap made of its copy, ``record``, read-only to it): each code file checked by Haskap
#   before it started, by its sha256; "" when it was given none.
def checked_tools_said(record: Path) -> str:
    try:
        rows = json.loads(Path(record).read_text(encoding="utf-8")).get("files") or []
    except (OSError, ValueError, AttributeError):
        return ""
    checked = [f"{r['rel']} (sha256 {str(r['sha256'])[:12]})" for r in rows if r.get("check")]
    return (" The project's custom tools it loaded, each checked by Haskap before it started: "
            + ", ".join(checked) + ".") if checked else ""


# Returns: What the person is told of what the project's custom tools loaded as code (Haskap's
#   list of it, ``record``, written as each file loaded): how many files, each checked by
#   Haskap as it loaded, and each one refused (so not loaded), by name; "" when none loaded.
def loads_said(record: Path) -> str:
    try:
        lines = Path(record).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    loaded = {str(r.get("file")) for r in rows if r.get("allowed") is True}
    refused = list(dict.fromkeys(str(r.get("file")) for r in rows if r.get("allowed") is False))
    said = ""
    if loaded:
        said += (f" The files those tools loaded ({len(loaded)}: what they import, their "
                 "bundles) were each checked by Haskap as they loaded.")
    if refused:
        said += (" Haskap's check refused " + ", ".join(refused[:10])
                 + (" and more" if len(refused) > 10 else "")
                 + ", so the tool that needed it was not loaded.")
    return said


# Returns: The JSON events of its stream-json output, in order ([] when unreadable).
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
