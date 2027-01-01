# adapters/kimi_cli_adapter/runner.py
# Purpose: How Haskap starts Kimi CLI (MoonshotAI/kimi-cli at its pinned release 1.51.0, its
#   own release wheel, unmodified, on its hash-locked environment) as a catalog entry, and
#   reads how it ended. Everything is set through its documented options, configuration and
#   variables (`kimi --help`; docs/en/configuration and docs/en/customization in
#   catalog_upstream/kimi-cli: config.toml, environment variables, agent files, hooks, MCP):
#   * `kimi --print --output-format stream-json --afk -p <task>`, its non-interactive mode,
#     its JSON messages kept in its scratch; every tool approved by it (print mode, afk: no one
#     is there to answer a question), every shell command checked by Haskap first (below);
#   * its model at Haskap's proxy through its OpenAI-compatible provider (Haskap's config.toml,
#     --config-file: one provider of type openai_legacy at the proxy, one model, the run's,
#     with its context window), the run's grant token as its key from its own OPENAI_API_KEY
#     override, never written into a file: on a provider that speaks Chat Completions the
#     proxy forwards it, on every other connection (a plan too) its requests are translated
#     into the provider's protocol and back (harness.providers.translation,
#     harness.entries.rehost);
#   * its telemetry (config.toml telemetry = false, KIMI_DISABLE_TELEMETRY) and update checks
#     (KIMI_CLI_NO_AUTO_UPDATE) off; it signs in to nothing (its only provider is Haskap's);
#   * Haskap's check before every shell command: a PreToolUse hook in its config.toml on its
#     Shell tool (foreground and background), with Claude Code's payload
#     (adapters/_shared/injail/pretooluse_hook.py, exit 2 refuses and its reason reaches the
#     model). Its hooks let a command run when a hook cannot start or ends with another code,
#     so the hook's own line turns any other ending into exit 2: what cannot be decided is
#     refused. Its hooks come from its config.toml alone (a project has none of its own), and
#     that file is Haskap's, read-only;
#   * Haskap's agent file (--agent-file, read-only): its own default agent and sub-agents as
#     they are, but its own web tools (FetchURL, which fetches a page itself, and SearchWeb)
#     off in each; its web search and page reading are Haskap's (adapters/_shared/web_tool.py),
#     as for every other host agent: Haskap's web server and Haskap's ask tool (ask_tool) as its
#     MCP servers (--mcp-config-file), when the run holds a grant for them;
#   * its own folder (HOME, its ~/.kimi) in the run's scratch: nothing of the person's. Its
#     plugins folder (plugin tools run programs of their own, outside Haskap's check) is empty
#     and read-only, its bin folder holds only the pinned ripgrep its Grep tool runs (read-only,
#     so nothing can put another program in its place), its user skills folders read-only;
#   * started with Haskap's grant guard in its process (grant_env.guard_python): the grant is
#     read in-process only, and every program it starts (its commands, background tasks,
#     hooks and MCP servers) runs without it, in a Landlock domain of its own.
#   * its web interface (`kimi web`, the "web" entry point) and tracing visualizer (`kimi vis`,
#     "vis"), on its jail's loopback, opened by the person from the run's page (Haskap's
#     preview), with Haskap's config.toml and MCP configuration at its share folder's own places
#     (neither takes its options); its web server's session workers each run under the grant
#     guard handed on from the server's (grant_run.py --hand-on), with Haskap's agent file
#     (shim/haskap_kimi_web_worker.py); its visualizer is given no grant (served_plan).
#   * its own runs on Linux keep its sessions, take its own options, plugins, MCP servers and
#     agent files from the task's "kimi:" lines, and open its own terminal (own_runs.py).
#   For a skill pack the pack's skills are its user skills (~/.kimi/skills), read-only. Project
#   notes from Haskap's memory (the "notes" input) are its agent's additional role
#   instructions (its system prompt's ROLE_ADDITIONAL). A project's own AGENTS.md and skills
#   are read as Kimi CLI reads them.
#   On Windows (sys.platform == "win32") it runs from its environment's Windows paths
#   (Scripts\python.exe, Lib\site-packages), in Windows' sandbox: its shell, which needs Git
#   Bash there, is Haskap's pinned BusyBox (harness.runtime.toolchains.busybox, as workspace
#   commands run on Windows) as a copy named bash.exe in its scratch, read-only, named by its
#   own KIMI_CLI_GIT_BASH_PATH; its hooks run by cmd.exe (Python's shell there), Haskap's check
#   by Haskap's own interpreter; the pinned ripgrep (rg.exe) and a pack's skills copied and
#   linked by junction into its folder (a link needs a privilege there); the grant kept from
#   every program it starts by the same grant guard (its Popen gives each an environment
#   without it); its events kept by the system Python (claude_code_adapter.runner.streamed).
# Used by: harness.entries.run (loaded from this file as RUNNER), adapters/_shared/host_agents.py.

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env, own_sessions
from adapters._shared import terminal as terminal_mod
from adapters._shared.injail import helper_bin
from adapters.kimi_cli_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# Its JSON messages, kept whole in its scratch for ``interpret``.
EVENTS = "kimi-events.jsonl"
HOME_DIR = "kimi-home"
# What of the project's its own runs' lines name that it was not given, why (own_plan).
NOT_GIVEN = "kimi-not-given.json"
# Which of those servers ended before they answered, why (shim/haskap_kimi_server.py).
ENDED = "kimi-ended.txt"
CONFIG = "kimi-config.toml"
MCP_CONFIG = "kimi-mcp.json"
AGENT_DIR = "kimi-agent"
# The name of the one provider and model of its configuration.
PROVIDER = "haskap"
# Its tool that runs a command line (tool_input.command), checked by Haskap first.
SHELL_TOOLS = ["Shell"]
# Its tool that starts agents of its own (its sub-agents, foreground or background): an
# orchestrator's agent runs none (adapters/_shared/host_agents.without_subagents).
AGENT_TOOL = "kimi_cli.tools.agent:Agent"
# Its own web tools: FetchURL reads a page itself, SearchWeb Moonshot's search service.
WEB_TOOLS = ("kimi_cli.tools.web:FetchURL", "kimi_cli.tools.web:SearchWeb")
# Haskap's check before a shell command: how long it may take (seconds; its hooks' longest).
HOOK_TIMEOUT_S = 600
# The variable that holds the grant token, read by it alone.
GRANT_ENV = "OPENAI_API_KEY"
# A context window for a model Haskap knows none for (its configuration needs one).
DEFAULT_CONTEXT = 131072
# Its user folder's entries that would add tools or skills of their own, given read-only.
SEALED_DIRS = ("plugins", "bin")
# The pinned ripgrep's program (manifest install.extra), as its Grep tool names it.
RG = "rg.exe" if sys.platform == "win32" else "rg"
# On Windows: its shell, a copy of Haskap's pinned BusyBox named as Git Bash (windows_shell).
WINDOWS_SHELL_DIR = "kimi-shell"
# Its user skills folders beside ~/.kimi/skills (skill/__init__.py), read-only and empty.
OTHER_SKILL_DIRS = (".claude/skills", ".codex/skills", ".agents/skills", ".config/agents/skills")


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# Returns: Its environment's Python and its kimi_cli package folder.
# Errors: ValueError when it is not installed as pinned.
def installed(ctx) -> tuple[Path, Path]:
    from harness.entries import install

    venv = ctx.install_dir / "venv"
    python = install.venv_python(venv)
    package = next((site / "kimi_cli" for site in install.venv_site_packages(venv)
                    if (site / "kimi_cli").is_dir()), None)
    if not python.is_file() or package is None or not (package / "__main__.py").is_file():
        raise ValueError("the pinned Kimi CLI is not installed")
    return python, package


# Returns: A TOML string literal of ``s``.
def _q(s: str) -> str:
    return json.dumps(str(s))


# Returns: Its config.toml for the run: Haskap's proxy its only provider (its key from its
#   OPENAI_API_KEY override, the file holding none), the run's model its only model, its
#   telemetry off, Haskap's check its only hook.
def config_text(ctx, hook: str) -> str:
    from harness.catalog import capabilities

    context = model_env.context_window(ctx) or DEFAULT_CONTEXT
    # What the model can do, as Kimi's own model capabilities (src/kimi_cli/llm.py: "thinking"
    # lets it reason, "image_in" lets ReadMediaFile show it an image), from Haskap's registry: so
    # Kimi reasons and reads images where the model can, not its text-only, no-thinking default.
    cap_list: list[str] = []
    try:
        if capabilities.reasons(ctx.model):
            cap_list.append("thinking")
        route = ctx.model.split("/", 1)[0]
        c = capabilities.capability(route, _bare(ctx))
        if c is not None and "vision" in c.caps:
            cap_list.append("image_in")
    except Exception:
        cap_list = []
    caps = ("\ncapabilities = [" + ", ".join(_q(x) for x in cap_list) + "]") if cap_list else ""
    return "\n".join([
        "# Written by Haskap for this run (adapters/kimi_cli_adapter/runner.py), read-only.",
        f"default_model = {_q(PROVIDER)}",
        "telemetry = false",
        "",
        f"[providers.{PROVIDER}]",
        'type = "openai_legacy"',
        f"base_url = {_q(model_env.base_url(ctx))}",
        'api_key = ""',
        "",
        f"[models.{PROVIDER}]",
        f"provider = {_q(PROVIDER)}",
        f"model = {_q(_bare(ctx))}",
        f"max_context_size = {int(context)}{caps}",
        "",
        "[[hooks]]",
        'event = "PreToolUse"',
        f"matcher = {_q('^(' + '|'.join(SHELL_TOOLS) + ')$')}",
        f"command = {_q(hook)}",
        f"timeout = {HOOK_TIMEOUT_S}",
        ""])


# Returns: Haskap's MCP servers for the run, as its MCP configuration ({"mcpServers": {name:
#   its entry}}): its web tools and its ask tool, when the run holds a grant for them; no
#   servers otherwise.
def mcp_config(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    own = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if sys.platform == "win32":
        # Windows: Haskap's interpreter, each value a variable of its environment the grant
        # guard fills in (grant_guard.own_values; the jail rewrites an environment, never
        # a file).
        from adapters.gemini_cli_adapter import runner as gemini

        return {"mcpServers": {name: {"command": s["command"], "args": list(s["args"]),
                                      "env": {**s["env"], GRANT_ENV: ""}}
                               for name, s in gemini.windows_servers(own).items()}}
    # (Named, not written into the file, which a command could read: shim/haskap_kimi_start.py
    # fills it in for its own runs, the grant guard, grant_guard.own_values, for the others.)
    own, _held = grant_env.web_servers(ctx, own, "${%s}")
    return {"mcpServers": {name: {"command": s["command"], "args": list(s["args"]),
                                  # The grant's variable emptied, so no server holds it.
                                  "env": {**dict(s["env"]), GRANT_ENV: ""}}
                           for name, s in own.items()}}


# Returns: Its agent files for the run in ``folder`` (its main agent's path): its default
#   agent (``package``/agents/default) extended, and each of its sub-agents too, each with
#   its own web tools off; ``notes`` (text) its additional role instructions.
#   ``base`` another agent file it is instead (own_runs.agent_of's reading of it, its path), of the
#   project in ``root``.
def write_agent(folder: Path, package: Path, notes: str = "",
                base: tuple[dict, Path] | None = None, root: Path | None = None) -> Path:
    import yaml

    folder.mkdir(parents=True, exist_ok=True)
    default = package / "agents" / "default"
    main = (yaml.safe_load((default / "agent.yaml").read_text(encoding="utf-8")) or {})["agent"] \
        if base is None else base[0]
    subagents = {}
    for name, sub in (main.get("subagents") or {}).items():
        path = (default / sub["path"]).resolve()    # (A path of its own file's is whole.)
        own = own_runs.agent_file(path, package.resolve(), root or package)
        spec: dict = {"extend": str(path)}
        if own.get("allowed_tools") is not None:
            spec["allowed_tools"] = [t for t in own["allowed_tools"] if t not in WEB_TOOLS]
        spec["exclude_tools"] = list(dict.fromkeys((*(own.get("exclude_tools") or ()),
                                                    *WEB_TOOLS)))
        (folder / f"{name}.yaml").write_text(json.dumps({"version": 1, "agent": spec},
                                                        indent=2) + "\n", encoding="utf-8")
        subagents[name] = {"path": f"./{name}.yaml", "description": sub["description"]}
    agent: dict = {"extend": "default" if base is None else str(base[1]),
                   "exclude_tools": list(dict.fromkeys((
                       *((base[0].get("exclude_tools") or ()) if base is not None else ()),
                       *WEB_TOOLS))),
                   "subagents": subagents}
    if notes:
        agent["system_prompt_args"] = {"ROLE_ADDITIONAL": notes}
    out = folder / "agent.yaml"
    # JSON, which is YAML too: host_agents reads it back to take its sub-agents away.
    out.write_text(json.dumps({"version": 1, "agent": agent}, indent=2) + "\n",
                   encoding="utf-8")
    return out


# Returns: (its user folder ~/.kimi, the sealed paths): its folder in ``scratch`` (HOME), with
#   the pinned ripgrep in its bin folder and the run's pack skills in its skills folder.
def write_home(ctx, scratch: Path) -> tuple[Path, tuple[Path, ...]]:
    home = scratch / HOME_DIR
    share = home / ".kimi"
    share.mkdir(parents=True, exist_ok=True)
    sealed: list[Path] = []
    for name in SEALED_DIRS:
        (share / name).mkdir(exist_ok=True)
        sealed.append(share / name)
    windows = sys.platform == "win32"
    # (On Windows its rg.exe, copied: a link to a file needs a privilege there.)
    rg = ctx.install_dir / "bin" / RG
    link = share / "bin" / RG
    if rg.is_file() and windows and not link.exists():
        import shutil

        shutil.copyfile(rg, link)
    elif rg.is_file() and not windows and not link.is_symlink():
        link.symlink_to(rg)
    # A pack's skills, its only user skills (each a link to its read-only folder; on Windows a
    # junction).
    skills = share / "skills"
    skills.mkdir(exist_ok=True)
    for name, path in getattr(ctx, "skills", ()) or ():
        own = skills / name
        if own.exists():
            continue
        if windows:
            import _winapi

            _winapi.CreateJunction(str(Path(path).resolve()), str(own))
        else:
            own.symlink_to(Path(path))
    sealed.append(skills)
    for rel in OTHER_SKILL_DIRS:
        (home / rel).mkdir(parents=True, exist_ok=True)
        sealed.append(home / rel)
    return share, tuple(sealed)


# Returns: Its command line's options for the run (after `--print`), with ``config`` its
#   config.toml, ``agent`` its agent file, ``mcp`` its MCP configuration file and ``more``
#   further options.
def options(ctx, config: Path, agent: Path, mcp: Path,
            more: tuple[str, ...] = ()) -> list[str]:
    return ["--output-format", "stream-json", "--afk", "--config-file", str(config),
            "--agent-file", str(agent), "--mcp-config-file", str(mcp), *more]


# Returns: The environment it runs with: ``share`` its user folder (~/.kimi), ``python`` its
#   environment's Python.
def environment(ctx, share: Path, python: Path) -> dict[str, str]:
    if sys.platform == "win32":
        return _windows_environment(ctx, share, python)
    return {
        "HOME": str(share.parent), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
        "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        # Its own Python first: its background tasks start their worker with it.
        "PATH": f"{python.parent}:{ctx.install_dir / 'bin'}:/usr/bin:/bin",
        "KIMI_SHARE_DIR": str(share),
        "KIMI_DISABLE_TELEMETRY": "1", "KIMI_CLI_NO_AUTO_UPDATE": "1",
        "OPENAI_BASE_URL": model_env.base_url(ctx),
        # The grant token as its provider's key (its OPENAI_API_KEY override), read in its
        # process alone (grant_env.guard_python), never written into a file.
        GRANT_ENV: ctx.proxy_token,
        "HASKAP_SHELL_TOOLS": json.dumps(SHELL_TOOLS),
        **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        # Its web tools' search grant (mcp_config), kept from its commands as the other one is.
        **({grant_env.OWN_SEARCH: ctx.search_token} if ctx.search_token else {}),
    }


# Returns: environment()'s on Windows: its own Python, its ripgrep and Windows' system folder on
#   its PATH (os.pathsep), its shell Haskap's BusyBox as Git Bash (windows_shell), cmd.exe (its
#   hooks' shell there) by its own ComSpec.
def _windows_environment(ctx, share: Path, python: Path) -> dict[str, str]:
    from adapters._shared import jail_path
    from adapters.gemini_cli_adapter import runner as gemini

    shell = windows_shell(ctx.scratch / WINDOWS_SHELL_DIR)
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return {
        "HOME": str(share.parent), "USERPROFILE": str(share.parent), "TMPDIR": str(ctx.scratch),
        "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1",
        "PATH": jail_path.jail_path(python.parent, ctx.install_dir / "bin", shell.parent),
        "ComSpec": os.path.join(root, "System32", "cmd.exe"),
        "KIMI_CLI_GIT_BASH_PATH": str(shell),
        "KIMI_SHARE_DIR": str(share),
        "KIMI_DISABLE_TELEMETRY": "1", "KIMI_CLI_NO_AUTO_UPDATE": "1",
        "OPENAI_BASE_URL": model_env.base_url(ctx),
        GRANT_ENV: ctx.proxy_token,
        "HASKAP_SHELL_TOOLS": json.dumps(SHELL_TOOLS),
        **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        # Its MCP servers' values, which its grant guard gives them (mcp_config).
        **gemini.mcp_values(ctx),
    }


# Returns: On Windows, its shell: Haskap's pinned BusyBox copied into ``folder`` as bash.exe
#   (pi_adapter.runner.windows_shell: Kimi CLI runs `bash -c` there, as on Linux).
# Errors: ValueError when the pinned BusyBox is not installed.
def windows_shell(folder: Path) -> Path:
    from adapters.pi_adapter import runner as pi

    try:
        return pi.windows_shell(folder)
    except ValueError:
        raise ValueError("Kimi CLI needs a bash on Windows, Haskap's pinned BusyBox, which is "
                         "not installed") from None


# Returns: The hook line that runs Haskap's check (``script``, its helpers ``shared``), any
#   ending of it but "allowed" (0) refusing: its hooks let a command run on any other code. On
#   Windows the line cmd.exe runs (its hooks' shell there), by Haskap's own interpreter.
def hook_line(script: Path, shared: Path) -> str:
    if sys.platform != "win32":
        return helper_bin.command(script, shared) + " || exit 2"
    import subprocess

    from harness.subscription import codex_runtime

    return subprocess.list2cmdline([codex_runtime.system_python(), "-I", str(script),
                                    str(shared)]) + " || exit 2"


# Its entry points that serve a page in its jail, opened by the person from the run's page
# (Haskap's preview of its loopback port: manifest sandbox.preview): `kimi web`, its web
# interface, and `kimi vis`, its agent tracing visualizer.
SERVED = {"web": "web interface", "vis": "tracing visualizer"}
# Haskap's script each of its web interface's session workers runs (shim/), and the module its
# web server starts each worker as.
WEB_WORKER = HERE / "shim" / "haskap_kimi_web_worker.py"
WORKER_MODULE = "kimi_cli.web.runner.worker"
# Haskap's script its web server starts by, its port (Kimi CLI's own), and the variable it holds its page's key in.
WEB_SERVER = HERE / "shim" / "haskap_kimi_web.py"
WEB_PORT, WEB_KEY_ENV = 5494, "KIMI_WEB_SESSION_TOKEN"


# Returns: The first port from ``first`` nothing listens on here: a Windows sandbox shares this computer's
#   ports, and its web server would else take another than the one its key is kept for.
def _free_port(first: int) -> int:
    import socket

    for port in range(first, first + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise ValueError("Kimi CLI's web interface found no free port on this computer")


# Returns: The LaunchPlan of its web interface (`kimi web`) or visualizer (`kimi vis`), on its
#   loopback port in the jail, its browser not opened (the person opens the page from the run's
#   page). Neither takes Kimi CLI's own options: what they read is at its share folder's own
#   places, Haskap's there, read-only: its config.toml (Haskap's proxy its one provider, the
#   run's model, Haskap's check its PreToolUse hook on Shell, telemetry off) and its MCP
#   configuration (Haskap's web tools and ask tool).
#   * `kimi web` runs each session in a worker process of its own (python -m
#     kimi_cli.web.runner.worker), which reads the grant itself: its server starts under
#     Haskap's grant guard, which hands each worker on to the same guard (grant_run.py
#     --hand-on: the worker given the grant, every program it starts without it, each confined),
#     and each worker runs Haskap's script (WEB_WORKER), which gives it Haskap's agent file (its
#     own web tools off). The person approves its tools in the page, as Kimi CLI asks there;
#     every shell command is checked by Haskap first, by its hook.
#     Its server asks for a key (its own --auth-token, given by Haskap's script WEB_SERVER), which
#     Haskap's preview opens the page with (harness/entries/terminal_words.py) and which no command
#     can read: without it a command could speak to the server and approve its own calls there.
#   * `kimi vis` reads its sessions' records and asks no model: it is given no grant.
def served_plan(ctx):
    import dataclasses

    python, package = installed(ctx)
    which = ctx.entry_point.id
    shared = HERE.parent / "_shared" / "injail"
    hook = hook_line(shared / "pretooluse_hook.py", shared)
    share, sealed = write_home(ctx, ctx.scratch)
    # Its sessions of earlier runs, in its page (own_runs.py).
    own = own_runs.applies(ctx)
    if own:
        own_runs.all_moved(own_sessions.place(ctx))
        own_runs.linked(own_sessions.place(ctx), share,
                        own_sessions.last(own_sessions.place(ctx), own_runs.ID))
        own_runs.started(ctx.scratch / own_runs.RECORD, "")
        own_sessions.going(own_sessions.place(ctx))
    config = share / "config.toml"
    config.write_text(config_text(ctx, hook), encoding="utf-8")
    mcp = share / "mcp.json"
    mcp.write_text(json.dumps(mcp_config(ctx), indent=2) + "\n", encoding="utf-8")
    notes = ctx.inputs.get("notes")
    agent = write_agent(ctx.scratch / AGENT_DIR, package,
                        Path(notes).read_text(encoding="utf-8") if notes is not None else "")
    env = environment(ctx, share, python)
    library = ctx.inputs.get("library") if which == "web" else None
    if which == "vis":
        env.pop(GRANT_ENV, None)
    else:
        env["HASKAP_KIMI_AGENT_FILE"] = str(agent)
    if library is not None:
        # The person's Library files: a folder of each session's workspace scope (its worker
        # adds it as --add-dir would).
        env["HASKAP_KIMI_ADD_DIRS"] = json.dumps([str(library)])
    argv = [str(python), "-m", "kimi_cli", which, "--no-open"]
    if which == "web":
        port = WEB_PORT if sys.platform != "win32" else _free_port(WEB_PORT)
        argv = [str(python), str(WEB_SERVER), which, "--no-open", "--port", str(port)]
    from harness.entries import install

    interpreter = install.interpreter_root(ctx.install_dir)
    plan = grant_env.guard_python(LaunchPlan(
        argv=tuple(argv), env=env, chdir=ctx.workspace,
        ro=(ctx.install_dir, shared, WEB_WORKER.parent,
            *((interpreter,) if interpreter else ()),
            *(Path(p) for _n, p in ctx.skills),
            *((Path(notes),) if notes is not None else ()),
            *((Path(library),) if library is not None else ())),
        rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch,
            *((own_runs.sessions(own_sessions.place(ctx)),) if own else ())),
        # Its configuration, MCP servers, agent files and the folders that would add plugins,
        # programs or skills are read-only (on Windows its shell too).
        sealed=(config, mcp, agent.parent, *sealed, *windows_sealed(ctx))))
    if which == "web":
        from harness.entries import terminal_words

        key = terminal_words.begin_key(ctx.scratch, port, "token")
        at = next(i for i, a in enumerate(plan.argv) if a.endswith("grant_run.py")) + 1
        plan = dataclasses.replace(plan, argv=(*plan.argv[:at], "--hand-on",
                                               f"{WORKER_MODULE}={WEB_WORKER}",
                                               *plan.argv[at:]),
                                   env={**plan.env, WEB_KEY_ENV: key, "HASKAP_CLIENT_ONLY": ",".join(
                                       (plan.env["HASKAP_CLIENT_ONLY"], WEB_KEY_ENV))})
    return plan


class _Runner:

    # Returns: The LaunchPlan: Kimi CLI on the task, in the working copy, its grant guarded,
    #   its JSON messages written to its scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        if ctx.entry_point.id in SERVED:
            return served_plan(ctx)
        if own_runs.applies(ctx):
            return own_plan(ctx)
        if ctx.entry_point.id == own_runs.TERMINAL:
            raise ValueError("Kimi CLI's terminal opens on Linux only, and not for a skill pack")
        python, package = installed(ctx)
        task = ctx.inputs.get("task")
        if task is None or not Path(task).read_text(encoding="utf-8").strip():
            raise ValueError("Kimi CLI needs a task")
        shared = HERE.parent / "_shared" / "injail"
        # Any ending of Haskap's check but "allowed" (0) refuses: its hooks let a command run
        # on any other code.
        hook = hook_line(shared / "pretooluse_hook.py", shared)
        share, sealed = write_home(ctx, ctx.scratch)
        config = ctx.scratch / CONFIG
        config.write_text(config_text(ctx, hook), encoding="utf-8")
        mcp = ctx.scratch / MCP_CONFIG
        mcp.write_text(json.dumps(mcp_config(ctx), indent=2) + "\n", encoding="utf-8")
        notes = ctx.inputs.get("notes")
        agent = write_agent(ctx.scratch / AGENT_DIR, package,
                            Path(notes).read_text(encoding="utf-8") if notes is not None
                            else "")
        library = ctx.inputs.get("library")
        more = ("--add-dir", str(library)) if library is not None else ()
        argv = [str(python), "-m", "kimi_cli", "--print",
                *options(ctx, config, agent, mcp, more),
                "-p", Path(task).read_text(encoding="utf-8").strip()]
        env = {**environment(ctx, share, python),
               "HASKAP_STREAM": str(ctx.scratch / EVENTS)}
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        plan = grant_env.guard_python(LaunchPlan(
            argv=tuple(argv), env=env, chdir=ctx.workspace,
            ro=(ctx.install_dir, shared, *((interpreter,) if interpreter else ()),
                *(Path(p) for _n, p in ctx.skills),
                *((Path(notes),) if notes is not None else ()),
                *((Path(library),) if library is not None else ())),
            rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
            # Its configuration (its hooks, its one provider), its agent files, its MCP
            # servers and its folders that would add plugins, programs or skills are
            # read-only (on Windows its shell too).
            sealed=(config, mcp, agent.parent, *sealed, *windows_sealed(ctx))))
        # Its JSON messages kept whole: a shell started as `exec`, the arguments passed as
        # arguments.
        return _streamed(plan)

    # Prepared but never launched, or launched and ended (harness.entries.run).
    def ended(self, ctx):
        own_sessions.over(own_sessions.place(ctx))

    # Returns: completed when it exited 0 (its web interface or visualizer: also when it was
    #   closed); failed otherwise, saying what it reported.
    def interpret(self, ctx, returncode, outputs, problems):
        kept = _kept(ctx) if own_runs.applies(ctx) else ""
        if ctx.entry_point.id in SERVED and not problems and returncode in (0, -15, 143):
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Kimi CLI's {SERVED[ctx.entry_point.id]} was closed." + kept)
        if ctx.entry_point.id == own_runs.TERMINAL and returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Kimi CLI's terminal was closed." + kept)
        from adapters._shared import closing

        seen, said = messages(ctx.scratch / EVENTS)
        steps = sum(1 for m in seen if m.get("role") == "assistant")
        detail = f" ({steps} steps)" if steps else ""
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Kimi CLI finished its task{detail}." + kept,
                           said=closing.last(seen, lambda m: m.get("role") == "assistant"))
        why = " ".join(said[-3:])[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Kimi CLI exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".") + kept)


# Returns: The LaunchPlan of one of its own runs (own_runs.py): its print mode, or its terminal, on
#   a session kept for the next run, with what the task's "kimi:" lines give.
# Errors: ValueError as own_runs' readers say, or for a run with no task that needs one.
def own_plan(ctx):
    import dataclasses

    from adapters._shared import host_agents
    from adapters.roo_cli_adapter import runner as roo
    from harness.entries import install

    python, package = installed(ctx)
    terminal = ctx.entry_point.id == own_runs.TERMINAL
    task = ctx.inputs.get("task")
    given, text = own_runs.read(
        Path(task).read_text(encoding="utf-8") if task is not None else "", terminal)
    if not text.strip() and not terminal:
        raise ValueError("Kimi CLI needs a task")
    shared = HERE.parent / "_shared" / "injail"
    share, sealed = write_home(ctx, ctx.scratch)
    sid, _goes_on = own_runs.resumed(own_sessions.place(ctx), given)
    if terminal:
        own_runs.all_moved(own_sessions.place(ctx))
    own_runs.linked(own_sessions.place(ctx), share, sid)
    own_runs.started(ctx.scratch / own_runs.RECORD, sid)
    own_sessions.going(own_sessions.place(ctx), sid)
    config = ctx.scratch / CONFIG
    config.write_text(config_text(ctx, hook_line(shared / "pretooluse_hook.py", shared)),
                      encoding="utf-8")
    # What the task's lines name of the project: plugins, MCP servers, skills, an agent file.
    server = roo.write_checked_server(ctx.scratch / "checked-server", shared)
    for folder in given.values("--plugin"):
        own_runs.plugin(own_runs.in_project(ctx.workspace, folder, True), share / "plugins", server,
                        ctx.workspace)
    doc, said, ro = mcp_config(ctx), [], []
    for name in given.values("--mcp-config-file"):
        more, why = own_runs.servers(own_runs.in_project(ctx.workspace, name, False), ctx.workspace, server,
                                     ctx.risk_socket, GRANT_ENV, ctx.scratch / ENDED,
                                     tuple(doc["mcpServers"]))
        doc["mcpServers"].update(more)
        said += why
    mcp = ctx.scratch / MCP_CONFIG
    mcp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    (ctx.scratch / NOT_GIVEN).write_text(json.dumps(said), encoding="utf-8")
    base = None
    named = given.pop("--agent-file")
    path = own_runs.in_project(ctx.workspace, named, False) if named else \
        package / "agents" / "okabe" / "agent.yaml" if given.value("--agent") == "okabe" else None
    given.pop("--agent")
    if path is not None:
        base = (own_runs.agent_of(path, package.resolve(), Path(ctx.workspace).resolve()), path)
        ro += [path] if named else []
    notes = ctx.inputs.get("notes")
    agent = write_agent(ctx.scratch / AGENT_DIR, package,
                        Path(notes).read_text(encoding="utf-8") if notes is not None else "", base,
                        Path(ctx.workspace).resolve())
    library = ctx.inputs.get("library")
    for name in given.values("--skills-dir"):
        ro.append(own_runs.in_project(ctx.workspace, name, True))
    options = [x for flag, value in given.options if flag not in ("--plugin", "--mcp-config-file")
               for x in (flag, *(() if value is None else
                                 (str((Path(ctx.workspace) / value).resolve()),)
                                 if flag == "--skills-dir" else (value,)))]
    argv = [str(python), str(own_runs.LAUNCHER),
            *(() if terminal else ("--print", "--output-format", "stream-json")),
            "--config-file", str(config), "--agent-file", str(agent),
            "--mcp-config-file", str(mcp), "--session", sid,
            *(("--add-dir", str(library)) if library is not None else ()), *options,
            *(() if terminal else ("-p", text.strip()))]
    env = {**environment(ctx, share, python), "HASKAP_STREAM": str(ctx.scratch / EVENTS)}
    shell = None
    if terminal:
        shell = host_agents.write_checked_shell(ctx.scratch / "checked-shell")
        first = ctx.scratch / "kimi-first.md"
        first.write_text(text, encoding="utf-8")
        env = {**{k: v for k, v in env.items() if k != "NO_COLOR"}, "TERM": "xterm-256color",
               "COLORTERM": "truecolor", "HASKAP_KIMI_FIRST": str(first),
               **terminal_mod.editor(shell.parent, shell)}
    interpreter = install.interpreter_root(ctx.install_dir)
    plan = grant_env.guard_python(LaunchPlan(
        argv=tuple(argv), env=env, chdir=ctx.workspace,
        ro=(ctx.install_dir, shared, own_runs.LAUNCHER.parent,
            *((interpreter,) if interpreter else ()),
            *((Path(notes),) if notes is not None else ()),
            *((Path(library),) if library is not None else ())),
        rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, own_runs.sessions(own_sessions.place(ctx))),
        # As runner.prepare's, with what its lines name of the project (read before it starts).
        sealed=(config, mcp, agent.parent, server.parent, *sealed, *ro,
                *((shell.parent,) if shell is not None else ())),
        exec_check_marked=True))
    if not terminal:
        return _streamed(plan)
    # (Its shell mode's lines, which no hook of its sees, through Haskap's checked shell.)
    return dataclasses.replace(plan, argv=tuple(terminal_mod.command(
        ctx, [*plan.argv[:2], "--checked-shell", str(shell), "--unchecked-shell-from",
              host_agents.KIMI_HOOKS_MODULE, *plan.argv[2:]], "Kimi CLI")))


# Returns: What the outcome says of the session one of its own runs left, noted as its project's
#   last, and of what of the project it was not given; "" for nothing.
def _kept(ctx) -> str:
    share = ctx.scratch / HOME_DIR / ".kimi"
    sid = "" if ctx.entry_point.id == "vis" else \
        own_runs.session_of(own_sessions.place(ctx), ctx.scratch / own_runs.RECORD, share)
    out = ""
    if ctx.entry_point.id != "vis" and own_runs.ended(own_sessions.place(ctx), sid):
        out = f" Its session is kept: a `kimi: --session {sid}` line goes on with it."
    try:
        said = json.loads((ctx.scratch / NOT_GIVEN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        said = []
    try:
        ended = (ctx.scratch / ENDED).read_text(encoding="utf-8", errors="replace").splitlines()
        said += [f"its MCP server {line}" for line in dict.fromkeys(ended)]
    except OSError:
        pass
    return out + (f" Not given: {'; '.join(said)}." if said else "")


# Returns: ``plan`` with its output written to HASKAP_STREAM: /bin/sh started as `exec`, the
#   program and its arguments passed as arguments.
def _streamed(plan):
    import dataclasses

    from adapters.claude_code_adapter import runner as claude

    return dataclasses.replace(plan, argv=tuple(claude.streamed(plan.argv)))


# Returns: On Windows its shell's folder (windows_shell), to keep read-only; () elsewhere.
def windows_sealed(ctx) -> tuple[Path, ...]:
    return (ctx.scratch / WINDOWS_SHELL_DIR,) if sys.platform == "win32" else ()


# Returns: (the JSON messages of its stream-json output, in order; the lines of it that are
#   not JSON, such as an error it printed), each [] when unreadable.
def messages(path: Path) -> tuple[list[dict], list[str]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], []
    out, said = [], []
    for line in lines:
        try:
            m = json.loads(line)
        except ValueError:
            if line.strip():
                said.append(line.strip())
            continue
        if isinstance(m, dict):
            out.append(m)
    return out, said


RUNNER = _Runner()


# ------------------------------------------------------------------ its ACP server, hosted

# Haskap's launcher of its ACP server (`kimi acp`, which takes none of its own options): its
# terminal's options as the defaults of every session the server creates
# (shim/haskap_kimi_acp.py).
ACP_LAUNCHER = HERE / "shim" / "haskap_kimi_acp.py"


# Returns: The arguments that start its ACP server in place of ``flags`` (a hosted terminal's
#   controls after its Python: its grant guard, its module kimi_cli, then its options): the same
#   grant guard, Haskap's launcher in place of the module, the same options, then "--", after
#   which the orchestrator's own arguments (`--yolo --no-thinking acp`) follow, for Kimi CLI to
#   read as it does.
# Errors: ValueError when ``flags`` do not run its module.
def acp_server_flags(flags) -> tuple[str, ...]:
    flags = tuple(flags)
    if "kimi_cli" not in flags:
        raise ValueError("Kimi CLI's controls do not run its module")
    at = flags.index("kimi_cli")
    return (*flags[:at], str(ACP_LAUNCHER), *flags[at + 1:], "--")
