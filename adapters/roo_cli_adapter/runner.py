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
#     servers of its own still is (project_refusal);
#   * its web search and page reading are Haskap's (adapters/_shared/web_tool.py), as for every
#     other host agent: Haskap's web server and Haskap's ask tool (ask_tool) as its global MCP
#     servers, when the run holds a grant for them; it has no web tool of its own.
#   For a skill pack the pack's skills are its global skills (~/.roo/skills), read-only.
#   Project notes from Haskap's memory (the "notes" input) are a global rule of its own
#   (~/.roo/rules). A project's own rules, modes (.roomodes), skills, commands and AGENTS.md
#   are read as Roo Code reads them.
# Used by: harness.entries.run (loaded from this file as RUNNER), adapters/_shared/host_agents.py.

from __future__ import annotations

import json
import re
import shlex
import shutil
from pathlib import Path

from adapters._shared import model_env
from adapters._shared.injail import claude_settings
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
NODE = Path("node") / "bin" / "node"
ROO = Path("bin") / "roo"
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "roo-events.jsonl"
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


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# Returns: Why Roo Code cannot be run in ``folder`` (its project) with Haskap's controls, or
#   "": a project's .roo, .roo/tools or .roo/mcp.json that is a link (or .roo/tools that is not a
#   folder) cannot be covered or kept read-only as it is, so what it would add could not be kept
#   out of reach of the check.
def layout_refusal(folder: Path) -> str:
    roo = Path(folder) / ".roo"
    if roo.is_symlink():
        return ("the project's .roo is a link, so Haskap cannot keep its custom tools and MCP "
                "servers to the ones it checks")
    tools, mcp = roo / "tools", roo / "mcp.json"
    if tools.is_symlink() or (tools.exists() and not tools.is_dir()):
        return "the project's .roo/tools is not a folder, so Haskap cannot cover it"
    if mcp.is_symlink():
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
    if tools.is_symlink() or not tools.is_dir():
        return []
    return sorted(p.relative_to(tools).as_posix() for p in tools.rglob("*")
                  if p.suffix in CODE_FILES and "node_modules" not in p.relative_to(tools).parts
                  and not p.is_dir())


# Returns: The project's MCP settings in ``folder`` (its .roo/mcp.json, read as JSON), or None
#   when it has none, it is not a plain file, or it is not JSON.
def project_mcp(folder: Path) -> dict | None:
    mcp = Path(folder) / ".roo" / "mcp.json"
    if mcp.is_symlink() or not mcp.is_file():
        return None
    try:
        doc = json.loads(mcp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


# Returns: Whether ``folder``'s project names MCP servers of its own (.roo/mcp.json), or has
#   one Haskap cannot read as JSON (Roo Code would read it itself).
def project_servers(folder: Path) -> bool:
    mcp = Path(folder) / ".roo" / "mcp.json"
    if mcp.is_symlink() or not mcp.is_file():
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
#   so, as it would).
# Errors: ValueError when a variable reference would be left for Roo Code to give.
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
    if _ENV_VAR.search(text) or "${workspaceFolder}" in text:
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
    if tools.is_symlink() or not tools.is_dir():
        record.write_text(json.dumps({"files": rows}, indent=2) + "\n", encoding="utf-8")
        return rows
    check = set(project_tool_files(folder))
    total = 0
    for here, dirs, names in os.walk(tools, followlinks=False):
        for d in dirs:
            if os.path.islink(os.path.join(here, d)):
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
            fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                data = f.read()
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
    if mcp.is_file() and not mcp.is_symlink():
        return (roo / "tools",), (mcp,)
    return (roo / "tools", mcp), ()


# Returns: Haskap's MCP servers for the run, as its global MCP settings ({"mcpServers": {name:
#   its entry}}): its web tools and its ask tool, when the run holds a grant for them, each
#   started with its own environment alone (Roo Code gives a server only HOME, LOGNAME, PATH,
#   SHELL, TERM and USER of its own), each tool allowed; no servers otherwise.
def mcp_settings(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    return {"mcpServers": {name: {"type": "stdio", "command": s["command"],
                                  "args": list(s["args"]), "env": dict(s["env"]),
                                  "alwaysAllow": list(s["tools"]), "timeout": MCP_TIMEOUT_S}
                           for name, s in own.items()}}


# Returns: Haskap's switches in its global state (the shim's global-state.json): its
#   telemetry off (its own setting and VS Code's telemetry level, which its PostHog client
#   reads), and ``disabled`` its tools turned off (its disabledTools setting, refused when
#   called too).
def global_state(disabled: tuple[str, ...] = ()) -> dict:
    return {"telemetrySetting": "disabled", "telemetry.telemetryLevel": "off",
            "disabledTools": list(disabled)}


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
    state.write_text(json.dumps(global_state(), indent=2) + "\n", encoding="utf-8")
    secrets = storage / "secrets.json"
    secrets.write_text("{}\n", encoding="utf-8")
    mcp = storage / "settings" / "mcp_settings.json"
    mcp.write_text(json.dumps(mcp_settings(ctx), indent=2) + "\n", encoding="utf-8")
    # A pack's skills, its only global skills (each a link to its read-only folder).
    for name, path in getattr(ctx, "skills", ()) or ():
        link = roo / "skills" / name
        if not link.exists():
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
        (f"exec /usr/bin/python3 -I {shlex.quote(str(shared / 'tool_shell.py'))} "
         f'{shlex.quote(git)} "$@"')]) + "\n")


# Returns: Its command line's controls for the run: its provider, its model and its shell.
def options(ctx, shell: Path) -> list[str]:
    return ["--provider", "roo", "--model", _bare(ctx), "--terminal-shell", str(shell)]


# Returns: The environment it runs with: ``home`` its folder, ``bins`` the folders first on
#   its PATH (its git), ``node`` its Node's folder.
def environment(ctx, home: Path, bins: tuple[Path, ...], node: Path) -> dict[str, str]:
    return {
        "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
        "NO_COLOR": "1",
        "PATH": ":".join([*(str(b) for b in bins), str(node), "/usr/bin", "/bin"]),
        # Its Roo Code Router provider at Haskap's proxy.
        "ROO_CODE_PROVIDER_URL": model_env.base_url(ctx),
        # The grant token as its API key, read by it alone and kept out of every command it
        # runs (HASKAP_CLIENT_ONLY), never written into a file.
        GRANT_ENV: ctx.proxy_token,
        "HASKAP_CLIENT_ONLY": GRANT_ENV,
        **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
    }


# Returns: (``env``, the files to keep read-only) with the project's own custom tools and MCP
#   servers given to Roo Code through Haskap (``ctx``'s working copy; ``home`` its folder,
#   ``shell`` Haskap's checked shell, ``server`` its checked server): its .roo/tools copied into
#   its ~/.roo/tools, each code file listed to be checked before it starts (copy_tools), and
#   what they load checked as it loads, its .ts tools' bundler run by ``shell``; its
#   .roo/mcp.json read as Haskap's copy with each server's command started by ``server``
#   (wrapped_mcp); both through Haskap's code in its process (PRELOAD, its NODE_OPTIONS).
#   ``env`` as it is when the project has neither.
def with_project_tools_and_servers(ctx, env: dict, home: Path, shell: Path, server: Path
                                   ) -> tuple[dict, tuple[Path, ...]]:
    env, own = dict(env), []
    if project_tool_files(ctx.workspace):
        record = ctx.scratch / TOOLS_RECORD
        copy = home / ".roo" / "tools"
        copy_tools(ctx.workspace, copy, record)
        env["HASKAP_ROO_TOOLS"] = str(record)
        # What is not checked as it loads (its pinned installation, Haskap's own code), where
        # the copy is and where the project's own tools would be, the bundler's shell, and
        # Haskap's list of what loaded.
        env["HASKAP_ROO_TRUSTED"] = ":".join((str(ctx.install_dir), str(PRELOAD.parent)))
        env["HASKAP_ROO_COPY"] = str(copy)
        env["HASKAP_ROO_PROJECT_TOOLS"] = str(Path(ctx.workspace) / ".roo" / "tools")
        env["HASKAP_ROO_SHELL"] = str(shell)
        env["HASKAP_ROO_LOADED"] = str(ctx.scratch / LOADED_RECORD)
        own.append(record)
    if project_servers(ctx.workspace):
        served = ctx.scratch / PROJECT_MCP
        safe = {k: v for k, v in env.items() if k != GRANT_ENV}
        served.write_text(wrapped_mcp(ctx.workspace, server, safe, ctx.risk_socket or ""),
                          encoding="utf-8")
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
        node, roo = ctx.install_dir / NODE, ctx.install_dir / ROO
        if not node.is_file() or not roo.is_file():
            raise ValueError("the pinned Roo Code CLI is not installed")
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Roo Code CLI needs a task")
        why = layout_refusal(ctx.workspace)
        if why:
            raise ValueError(why)
        from adapters._shared import host_agents

        shared = HERE.parent / "_shared" / "injail"
        shell = host_agents.write_checked_shell(ctx.scratch / "checked-shell")
        server = write_checked_server(ctx.scratch / "checked-server", shared)
        git = write_git(ctx.scratch / "roo-bin", shared)
        home, sealed = write_home(ctx, ctx.scratch)
        prompt = ctx.scratch / TASK
        prompt.write_text(Path(task).read_text(encoding="utf-8"), encoding="utf-8")
        inner = [str(node), str(roo), "--print", "--prompt-file", str(prompt),
                 "--output-format", "stream-json", "--exit-on-error", *options(ctx, shell)]
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        bins = (git.parent,) if git is not None else ()
        env = {**environment(ctx, home, bins, node.parent),
               "HASKAP_STREAM": str(ctx.scratch / EVENTS)}
        env, own = with_project_tools_and_servers(ctx, env, home, shell, server)
        hidden, kept = covered(ctx.workspace)
        pack_ro = tuple(Path(p) for _n, p in ctx.skills)
        notes = ctx.inputs.get("notes")
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro,
                              *((PRELOAD.parent,) if own else ()),
                              *((Path(notes),) if notes is not None else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          hidden=hidden,
                          # Its settings and folders that would add tools or servers, the
                          # project's checked tools and wrapped servers, its checked shell and
                          # its git are read-only.
                          sealed=(*sealed, *kept, *own, shell.parent, server.parent, *bins),
                          # A project's own MCP servers, marked by the checked server: every
                          # program they start checked at exec.
                          exec_check_marked=project_servers(ctx.workspace))

    # Returns: completed when its result says it succeeded; failed otherwise, saying what it
    #   reported.
    def interpret(self, ctx, returncode, outputs, problems):
        seen = events(ctx.scratch / EVENTS)
        result = next((e for e in reversed(seen) if e.get("type") == "result"), {})
        calls = sum(1 for e in seen if e.get("type") == "tool_use")
        detail = f" ({calls} tool calls)" if calls else ""
        if returncode == 0 and not problems and result.get("success") is True:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Roo Code CLI finished its task{detail}."
                                  + checked_tools_said(ctx.scratch / TOOLS_RECORD)
                                  + loads_said(ctx.scratch / LOADED_RECORD))
        why = next((str(e.get("content") or "")[:500] for e in reversed(seen)
                    if e.get("type") == "error" and e.get("content")), "")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Roo Code CLI exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".")
                              + loads_said(ctx.scratch / LOADED_RECORD))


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
