# adapters/pi_adapter/runner.py
# Purpose: How Haskap starts pi (earendil-works/pi's coding agent, @earendil-works/pi-coding-agent
#   at its pinned npm release, unmodified, installed by npm ci from its own shrinkwrapped tree)
#   as a catalog entry, and reads how it ended. Everything is set through its documented options,
#   settings and variables (packages/coding-agent/docs in catalog_upstream/pi):
#   * `pi -p --mode json --no-session`, headless, its JSON events kept in its scratch;
#   * nothing of the person's own pi: its agent folder (PI_CODING_AGENT_DIR: settings, models,
#     sessions, trust decisions) in the run's scratch, read-only to it; no project's own
#     settings, extensions, skills, prompts or themes read by it (--no-approve, and project
#     trust "never" in its settings; its text resources given by Haskap, below), no discovered extensions, skills, prompt templates or themes (--no-*),
#     its packages none; its update checks and telemetry off (PI_OFFLINE, PI_TELEMETRY=0,
#     enableInstallTelemetry false). Context files (AGENTS.md, CLAUDE.md) are read, as by its
#     own default;
#   * its one provider, "haskap", in its models.json: Haskap's proxy with the run's grant
#     token as its key (named only by its {env} reference): Anthropic Messages on an Anthropic
#     key, Chat Completions on every other connection (re-hosted on a plan, OpenRouter, a local
#     model's server), as OpenCode's adapter does; the run's model the only one it names;
#   * its tools: its own (read, bash, edit, write, and grep, find, ls), every shell command
#     checked by Haskap first through Haskap's pi extension (extension/haskap.js: its
#     tool_call event, and its terminal's `!` commands), each run in Haskap's confined shell
#     (its shellPath setting) without the grant. It has no web tools, MCP or sub-agents of its
#     own: none is cut.
#   * a project's own resources as upstream's headless run takes them: without a saved trust
#     decision (none in Haskap's agent folder) its default "ask" ignores them, as "never"
#     does, so Haskap's run matches it; a task line `pi: --approve` (upstream's own option to
#     trust the project for one run) has Haskap give those that are text, read-only
#     (``project_resources``): its skills (.pi/skills, and each folder of .agents/skills) by
#     --skill, its prompt templates (.pi/prompts) by --prompt-template, its .pi/SYSTEM.md and
#     .pi/APPEND_SYSTEM.md as the agent folder's own (which pi reads when a trusted project has
#     none); its extensions (.pi/extensions, each file and folder as pi discovers them, given
#     in place by -e, the folder read-only), each checked as it loads: Haskap's preload in pi's
#     own process (preload/haskap_pi_preload.mjs, by --import) shows the code of every file
#     jiti runs for them (vm.runInThisContext: an extension, its relative files, its packages)
#     and every module Node loads from outside pi's installation and Haskap's folders to
#     Haskap's check before it runs, the code checked the code run; one refused is not run, so
#     pi does without the extension that needed it, named. pi itself still trusts no project
#     (--no-approve): Haskap gives its .pi/settings.json's packages (with_packages), and in its
#     own runs its other settings; what is not given is named in the outcome, and without the
#     line all of its resources are, with the line that gives them.
#   Its own runs (its change and terminal entry points on Linux; not a pack's, not an
#   orchestrator's) go further: kept sessions, the options of its command line, a trusted
#   project's own settings, and its terminal on the run's page: own_runs.py's header.
#   For a skill pack (harness.entries.packs) the pack's skills are its only skills, each given
#   by its --skill option, read-only. Project notes from Haskap's memory (the "notes" input) are
#   appended to its system prompt (--append-system-prompt), the working copy untouched.
#   On Windows (sys.platform == "win32") it runs on the pinned Node's win32-x64 build, in
#   Windows' sandbox: its bash (pi needs one there: Git Bash, or its shellPath) is Haskap's
#   pinned BusyBox (harness.runtime.toolchains.busybox, as workspace commands run on Windows),
#   a copy named bash.exe in its scratch, read-only, each command still checked first and
#   started without the grant by Haskap's extension, which asks Haskap's check through the
#   system Python there (Node reaches no Unix socket on Windows), and which gives its provider
#   the proxy's address from its environment (HASKAP_PI_BASE_URL), where the jail rewrites the
#   proxy's port as in no file; its events kept by the system Python
#   (claude_code_adapter.runner.streamed), which installs a trusted project's packages first
#   (injail/agent_start.py, by injail/package_install.py, as on Linux for its git ones); this
#   PC's git on its PATH, read-only (jail_path.git_folder), as on Linux git is the system's.
# Used by: harness.entries.run (loaded from this file as RUNNER), adapters/_shared/host_agents.py.

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

from adapters._shared import grant_env, jail_path, model_env, own_sessions
from adapters._shared import terminal as terminal_mod
from adapters._shared.injail import plain_file
from adapters.pi_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
EXTENSION = HERE / "extension" / "haskap.js"
# Haskap's preload in its process, which checks each of the project's extensions as it loads,
# the variable it is told what it trusts by, and its list of what it checked (in the scratch).
PRELOAD = HERE / "preload" / "haskap_pi_preload.mjs"
CHECK_ENV = "HASKAP_PI_CHECK"
CHECKED = "pi-extensions-checked.jsonl"
# Its program in its installation, and the Node it runs on.
CLI = Path("node_modules") / "@earendil-works" / "pi-coding-agent" / "dist" / "bundle" / "cli.js"
# (The win32-x64 zip's node.exe at the top of its folder: manifest install.extra windows-x64.)
NODE = Path("node") / "node.exe" if sys.platform == "win32" else Path("node") / "bin" / "node"
# On Windows: its bash, a copy of Haskap's pinned BusyBox in its scratch (windows_shell), and
# what Haskap's extension asks Haskap's check by (the system Python, the in-jail helpers).
WINDOWS_SHELL = "bash.exe"
PYTHON_ENV, INJAIL_ENV = "HASKAP_PYTHON", "HASKAP_INJAIL"
# The variable its provider reads the run's grant token from: its own, never a command's
# (Haskap's extension leaves it out of every command's environment: HASKAP_CLIENT_ONLY).
GRANT_ENV = "HASKAP_GRANT"
# The provider id the run's model is named under ("haskap/<model>").
PROVIDER = "haskap"
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "pi-events.jsonl"
AGENT_DIR = "pi-agent"
# The variable naming the file that tells Haskap's extension how to offer Haskap's web tools (an
# orchestrator's agent's: web_file), and the file, in its agent folder.
WEB_ENV, WEB_FILE = "HASKAP_PI_WEB", "haskap-web.json"
# Its options that turn off what would load from outside the run: discovered extensions,
# skills, prompt templates and themes, and a project's own resources.
QUIET_FLAGS = ("--no-extensions", "--no-skills", "--no-prompt-templates", "--no-themes",
               "--no-approve")
# The variables that turn off its startup network operations and telemetry.
QUIET_ENV = {"PI_OFFLINE": "1", "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"}


# The task's line that trusts the project for the run (upstream's own option of that name).
APPROVE = "--approve"
# Where Haskap keeps what of the project's resources was not given (its scratch).
WITHHELD = "pi-project-withheld.json"


# Returns: Whether the task trusts the project for the run (a `pi: --approve` line).
def approves(ctx) -> bool:
    from adapters._shared import agent_project

    return agent_project.task_flag(ctx, "pi", APPROVE, "-a")


# Returns: (pi's options giving the project's text resources in ``workspace`` (--skill,
#   --prompt-template), {its agent folder's file: the project's file to copy there} (its
#   SYSTEM.md, APPEND_SYSTEM.md), the paths to keep read-only, what is not given, each said):
#   injail/project_config.pi_resources.
def project_resources(workspace: Path) -> tuple[list[str], dict[str, Path], tuple[Path, ...],
                                                list[str]]:
    from adapters._shared.injail import project_config

    return project_config.pi_resources(workspace)


# Returns: What is not given of the project's own resources (the list ``prepare`` wrote in the
#   run's scratch), as a sentence for the outcome; "" for nothing.
def withheld_said(scratch: Path) -> str:
    try:
        said = json.loads((Path(scratch) / WITHHELD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        said = []
    said = [*said, *refused_said(scratch)]
    return (" Of the project's own resources, not given: " + "; ".join(said) + ".") \
        if said else ""


# Returns: (its API for the run's provider, the base URL it is given): Anthropic Messages for
#   an Anthropic key (its SDK adds /v1/messages), else Chat Completions at the proxy's root
#   (its SDK adds /chat/completions).
def _wire(ctx) -> tuple[str, str]:
    from harness import providers
    from harness.providers import wire

    base = model_env.base_url(ctx)
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    a = providers.adapter_of(ctx.model)
    if not rehosted and a is not None and wire.protocol_of(a.id) == wire.ANTHROPIC:
        return "anthropic-messages", base
    return "openai-completions", base


# Returns: The model fields Haskap's catalogue records for ``ctx.model`` on its route, in pi's
#   own shape ({"contextWindow", "maxTokens", "reasoning", "input"}; "input" is ["text", "image"]
#   for a model that sees images, else ["text"]): so pi reasons and reads images where the model
#   can, instead of its text-only, no-thinking default. {} when the model is not recorded.
def _limits(ctx) -> dict:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, bare)
    except Exception:
        return {}
    if c is None:
        return {}
    out: dict = {"reasoning": c.reasoning in ("in_output", "reasons"),
                 "input": ["text", "image"] if "vision" in c.caps else ["text"]}
    if c.context:
        out["contextWindow"] = c.context
        if c.max_output:
            out["maxTokens"] = c.max_output
    return out


# Returns: Its models.json for the run: the one provider at Haskap's proxy, the run's model and
#   ``others``, those the task names beside it.
def models(ctx, others=()) -> dict:
    api, base = _wire(ctx)
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    return {"providers": {PROVIDER: {
        "baseUrl": base, "api": api, "apiKey": "$" + GRANT_ENV,
        # A local model's server, or a provider behind the proxy's Chat Completions, may not
        # take the developer role or a reasoning effort: the system prompt as a system message.
        **({"compat": {"supportsDeveloperRole": False}} if api == "openai-completions" else {}),
        "models": [{"id": bare, "name": bare, **_limits(ctx)},
                   *({"id": n, "name": n} for n in others)]}}}


# Returns: Its settings.json for the run (its global settings; a project's are never read):
#   ``packages`` its packages (a trusted project's, as Haskap gives them: pi_packages), ``more`` a
#   trusted project's own settings (project_config.pi_settings).
def settings(shell: Path, packages=(), more: dict | None = None) -> dict:
    return {**(more or {}), "defaultProjectTrust": "never", "enableInstallTelemetry": False,
            "shellPath": str(shell), "packages": list(packages)}


# Returns: The variables that offer pi Haskap's web tools (its search and page reading, when the
#   run, or the orchestrator's whose agent it is, holds a grant for them: web_tool): WEB_ENV, naming
#   the file in its agent folder ``agent`` its extension reads (no grant in it), the addresses it
#   reaches them at (which a Windows jail rewrites in an environment, never in a file) and the
#   grant's own variable (grant_env.OWN_SEARCH); {} for a run without that grant.
def web_tools(ctx, agent: Path) -> dict[str, str]:
    from adapters._shared import search_env, web_tool
    from adapters._shared.injail import haskap_web_mcp

    server = web_tool.servers(ctx, offered=bool(ctx.inputs.get("hosted"))).get(web_tool.NAME)
    if server is None:
        return {}
    given = {k: v for k, v in server["env"].items() if k != search_env.TOKEN_ENV}
    offered = {t["name"]: t for t in (haskap_web_mcp.FETCH, haskap_web_mcp.SEARCH)}
    (agent / WEB_FILE).write_text(json.dumps({
        "command": _python() if sys.platform in ("win32", "darwin")
        and server["command"] == "/usr/bin/python3" else server["command"],
        "args": server["args"], "pass": sorted(given), "token": search_env.TOKEN_ENV,
        "held": grant_env.OWN_SEARCH,
        "tools": [offered[name] for name in server["tools"]]}), encoding="utf-8")
    return {**given, WEB_ENV: str(agent / WEB_FILE), grant_env.OWN_SEARCH: ctx.search_token}


# Where a project's npm packages are installed (the run's scratch), and the pinned npm that
# installs them: the pinned Node toolchain's (config/toolchains.yaml, npm 11.20.0, as
# markdownlint-cli2's adapter's), run on pi's own Node.
NPM_DIR = "pi-npm"
# Where a project's git packages are cloned (the run's scratch: git/<host>/<path> under it).
GIT_DIR = "pi-packages"
NPM_FAILED = 65
# What injail/agent_start.py is told to install before it starts pi on Windows.
PI_INSTALL_ENV = "HASKAP_PI_INSTALL"


# Returns: The pinned npm's npm-cli.js, or None where the pinned Node toolchain is not installed.
#   (Windows' Node has its npm at the top of its folder.)
def npm_cli() -> Path | None:
    from harness.runtime import toolchains

    found = toolchains.node()
    top = Path(found["home"]) if found and sys.platform == "win32" else \
        Path(found["home"]) / "lib" if found else None
    cli = top / "node_modules" / "npm" / "bin" / "npm-cli.js" if top is not None else None
    return cli if cli is not None and cli.is_file() else None


# Returns: (``argv`` started after the pinned npm, on pi's own ``node``, installs ``specs`` (a
#   project's packages) into the run's scratch: from npm's registry through the run's way out,
#   no install script run, a failed install ending it with NPM_FAILED; npm's environment; the
#   copy of the pinned npm, to keep read-only), as markdownlint-cli2's adapter installs a
#   project's packages; ``argv`` as it is for none.
#   With ``gits`` (its git packages: project_config.pi_packages's), Haskap's install of both
#   (injail/package_install.py): its npm ones as above, each git one cloned over https into the
#   run's scratch (GIT_DIR) as pi clones one, its ref checked out, its dependencies installed
#   in it as pi installs them, scripts off, through the run's way out. On Windows, where pi
#   starts by injail/agent_start.py, that install is its (told by PI_INSTALL_ENV), ``argv``
#   as it is.
def with_packages(ctx, node: Path, argv: list, specs: list[str], gits=()
                  ) -> tuple[list, dict[str, str], tuple[Path, ...]]:
    import shlex

    found = npm_cli() if specs or gits else None
    if found is None:
        return argv, {}, ()
    # (A copy in the run's scratch, sealed read-only: the jail reads only what is the run's.)
    tool = ctx.scratch / "pi-npm-tool"
    shutil.rmtree(tool, ignore_errors=True)
    shutil.copytree(found.parents[1], tool / "npm", symlinks=True)
    cli = tool / "npm" / "bin" / "npm-cli.js"
    prefix, cache = ctx.scratch / NPM_DIR, ctx.scratch / "pi-npm-cache"
    for d in (prefix, cache):
        d.mkdir(parents=True, exist_ok=True)
    # Its settings files, empty (npm refuses one file as both).
    empty, empty_global = ctx.scratch / "pi-npmrc", ctx.scratch / "pi-npmrc-global"
    for f in (empty, empty_global):
        f.write_text("", encoding="utf-8")
    told = {"kind": "pi", "node": str(node), "npm": str(cli), "root": str(ctx.scratch / GIT_DIR),
            "prefix": str(prefix), "proxy": f"http://127.0.0.1:{ctx.proxy_port}",
            "packages": {"npm": list(specs), "git": list(gits)}}
    if sys.platform == "win32":
        return argv, {PI_INSTALL_ENV: json.dumps(told)}, (tool,)
    if gits:
        helper = HERE.parent / "_shared" / "injail" / "package_install.py"
        script = (f"out=$(/usr/bin/python3 -I {shlex.quote(str(helper))} "
                  f"{shlex.quote(json.dumps(told))}) || exit {NPM_FAILED}\n"
                  'case "$out" in *\'"failed": {}}\'*) ;; *) echo "Haskap could not install the '
                  f'project\'s packages: $out" >&2; exit {NPM_FAILED};; esac\nexec "$@"')
        return ["/bin/sh", "-c", script, "sh", *argv], {}, (tool,)
    npm = [str(node), str(cli), "install", "--prefix", str(prefix), "--ignore-scripts",
           "--legacy-peer-deps", "--no-audit", "--no-fund", "--no-save", "--no-package-lock",
           "--loglevel=warn", "--registry=https://registry.npmjs.org/", "--", *specs]
    script = (" ".join(shlex.quote(a) for a in npm)
              + f" >&2 || {{ echo 'npm could not install {' '.join(specs)}' >&2; "
              f"exit {NPM_FAILED}; }}\nexec \"$@\"")
    env = {"npm_config_cache": str(cache), "npm_config_userconfig": str(empty),
           "npm_config_globalconfig": str(empty_global), "npm_config_update_notifier": "false"}
    return ["/bin/sh", "-c", script, "sh", *argv], env, (tool,)


# Returns: What Haskap's preload (PRELOAD) is told: the folders whose code is not checked as it
#   loads (pi's pinned installation ``install``, Haskap's extension and preload and in-jail
#   helpers), Haskap's check's helper, and ``record``, its list of what it checked.
def check_spec(install: Path, record: Path) -> str:
    shared = HERE.parent / "_shared" / "injail"
    return json.dumps({"trusted": [str(install), str(EXTENSION.parent), str(PRELOAD.parent),
                                   str(shared)],
                       "check": str(shared / "code_check.py"), "record": str(record)})


# Returns: The project's extension code Haskap's check refused as it loaded (CHECKED in
#   ``scratch``), each said.
def refused_said(scratch: Path) -> list[str]:
    try:
        rows = [json.loads(x) for x in (Path(scratch) / CHECKED).read_text(
            encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []
    return sorted({f"its extension code {r.get('file')} (Haskap's safety check refused it: "
                   f"{r.get('reason') or 'no reason given'})" for r in rows
                   if isinstance(r, dict) and r.get("allowed") is False})


# Returns: Its bash on Windows: Haskap's pinned BusyBox copied as ``folder``/bash.exe (BusyBox
#   runs as the applet its own name says: bash, its shell).
# Errors: ValueError when the pinned BusyBox is not installed.
def windows_shell(folder: Path) -> Path:
    from harness.runtime import toolchains

    found = toolchains.busybox()
    if found is None:
        raise ValueError("pi needs a bash on Windows, Haskap's pinned BusyBox, which is not "
                         "installed")
    folder.mkdir(parents=True, exist_ok=True)
    shell = folder / WINDOWS_SHELL
    shutil.copyfile(found, shell)
    return shell


# Returns: Its PATH on Windows: its Node's folder, its bash's, this PC's git's
#   (jail_path.git_folder), and Windows' system folder.
def windows_path(node: Path, shell: Path) -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.pathsep.join([str(node.parent), str(shell.parent),
                            *map(str, jail_path.git_folder()), os.path.join(root, "System32")])


class _Runner:

    # Returns: The LaunchPlan: its program with the run's agent folder, its JSON events written
    #   to its scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        node, cli = ctx.install_dir / NODE, ctx.install_dir / CLI
        if not node.is_file() or not cli.is_file():
            raise ValueError("the pinned pi is not installed")
        task = ctx.inputs.get("task")
        # Its own runs (own_runs.py): the task's "pi:" lines, kept sessions, its terminal.
        own = own_runs.applies(ctx)
        terminal = own and ctx.entry_point.id == own_runs.TERMINAL
        if ctx.entry_point.id == own_runs.TERMINAL and not own:
            raise ValueError("pi's terminal opens on Linux only, and not for a skill pack")
        if task is None and not terminal:
            raise ValueError("pi needs a task")
        from adapters._shared import host_agents

        home, agent = ctx.scratch / "home", ctx.scratch / AGENT_DIR
        for d in (home, agent, agent / "sessions"):
            d.mkdir(parents=True, exist_ok=True)
        windows = sys.platform == "win32"
        shell = windows_shell(ctx.scratch / "confined-shell") if windows else \
            host_agents.write_confined_shell(ctx.scratch / "confined-shell")
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        skills = [a for _n, p in ctx.skills for a in ("--skill", str(p))]
        notes = ctx.inputs.get("notes")
        self._gits: list = []
        given, resumed, asked = None, [], []
        if own:
            given, _text = own_runs.read(
                Path(task).read_text(encoding="utf-8") if task is not None else "", terminal)
            resumed = own_runs.resumed(own_sessions.place(ctx), given)
        others = own_runs.other_models(ctx.model, given)
        (agent / "models.json").write_text(json.dumps(models(ctx, others), indent=2) + "\n",
                                           encoding="utf-8")
        self._more: dict = {}
        project, project_ro, prompt, packages, specs = self._project(
            ctx, agent, Path(task) if task is not None else None, own,
            given is not None and given.value("--approve") is not None)
        if own:
            prompt = _text.strip("\n")
            options, asked, named = own_runs.arguments(given, ctx.workspace, ctx.model)
            project, project_ro = [*project, *options], (*project_ro, *named)
        # (Words that start with "@" name a file on pi's own command line: a line break first.)
        prompt = "\n" + prompt if prompt.startswith(("@", "-")) else prompt
        (agent / "settings.json").write_text(json.dumps(settings(shell, packages, self._more),
                                                        indent=2) + "\n", encoding="utf-8")
        # (Its extensions, when the project's or its packages' are given, each checked as it
        # loads; its packages, as its settings name them, read only without its --no-* options,
        # its agent folder and home holding nothing else.)
        extensions = "-e" in project or "--extension" in project or bool(packages)
        quiet = ("--no-approve",) if packages else QUIET_FLAGS
        inner = [str(node), *((f"--import={PRELOAD.as_uri()}",) if extensions else ()),
                 str(cli), *(() if terminal else ("-p", "--mode", "json")),
                 *(("--session-dir", str(own_runs.sessions(own_sessions.place(ctx))), *resumed) if own
                   else ("--no-session",)),
                 "--provider", PROVIDER, "--model", bare, *quiet,
                 "-e", str(EXTENSION), *skills, *project,
                 *(("--append-system-prompt", Path(notes).read_text(encoding="utf-8"))
                   if notes is not None else ()),
                 *(("--", *asked, *([prompt] if prompt.strip() else ())) if own else (prompt,))]
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        from adapters.claude_code_adapter import runner as claude

        argv = list(terminal_mod.command(ctx, inner, "pi")) if terminal else claude.streamed(inner)
        gits, self._gits = self._gits, []
        argv, npm_env, npm_ro = with_packages(ctx, node, argv, specs, gits)
        web = web_tools(ctx, agent)
        env = {
            **QUIET_ENV,
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            **({"TERM": "xterm-256color", "COLORTERM": "truecolor",
                **terminal_mod.editor(shell.parent, shell)} if terminal
               else {"TERM": "dumb", "NO_COLOR": "1"}), "SHELL": str(shell) if windows else "/bin/bash",
            "PATH": windows_path(node, shell) if windows else f"{node.parent}:/usr/bin:/bin",
            "PI_CODING_AGENT_DIR": str(agent),
            "HASKAP_STREAM": str(ctx.scratch / EVENTS),
            # The grant token, named only in its models.json ($HASKAP_GRANT, never a key), and
            # kept out of every command it runs by Haskap's extension (HASKAP_CLIENT_ONLY).
            GRANT_ENV: ctx.proxy_token,
            "HASKAP_CLIENT_ONLY": ",".join((GRANT_ENV, *([grant_env.OWN_SEARCH] if web else []))),
            **web,
            "HASKAP_CONFINED_SHELL": str(shell),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            **({CHECK_ENV: check_spec(ctx.install_dir, ctx.scratch / CHECKED)}
               if extensions else {}),
            **npm_env,
            # (On Windows Haskap's extension asks Haskap's check through the system Python.)
            **({PYTHON_ENV: _python(), INJAIL_ENV: str(HERE.parent / "_shared" / "injail"),
                "HASKAP_PI_BASE_URL": _wire(ctx)[1], "HASKAP_PI_PROVIDER": PROVIDER}
               if windows else {}),
        }
        pack_ro = tuple(Path(p) for _n, p in ctx.skills)
        # Haskap's in-jail helpers, read-only: its confined shell runs one (tool_shell.py).
        shared = HERE.parent / "_shared" / "injail"
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, EXTENSION.parent, PRELOAD.parent, shared, *pack_ro,
                              *((Path(notes),) if notes is not None else ()),
                              *(jail_path.git_folder() if windows else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch,
                              *((own_runs.sessions(own_sessions.place(ctx)),) if own else ())),
                          # Its settings and models are read-only to it (its sessions folder is
                          # off: --no-session); its confined shell's folder too.
                          sealed=(agent / "models.json", agent / "settings.json",
                                  *((agent / WEB_FILE,) if web else ()),
                                  shell.parent, *project_ro, *npm_ro),
                          role_models=others,
                          # The https hosts of its git packages, for Haskap's clone of them
                          # (network.input_hosts; npm's registry is its manifest's own).
                          hosts=tuple(sorted({g["host"] for g in gits})) if npm_ro else ())

    # Returns: (pi's options giving the project's text resources and extensions, the paths to
    #   keep read-only, its prompt: the task without its pi: lines, its .pi/settings.json's
    #   packages as Haskap's settings give them, the npm packages to install for them) when the
    #   task trusts the project (approves); nothing otherwise, the project's resources then
    #   named for the outcome. Hosted for an orchestrator, none here (each session's own
    #   folder's, as it starts: adapters/_shared/injail/project_session.py).
    #   ``own``: one of its own runs, which gives the project's settings too (own_runs.py).
    #   ``trusted``: its task says so among other options (approves reads a line of its own).
    def _project(self, ctx, agent: Path, task: Path | None, own: bool = False,
                 trusted: bool = False) -> tuple[list[str], tuple[Path, ...], str, list, list[str]]:
        text = task.read_text(encoding="utf-8") if task is not None else ""
        if ctx.inputs.get("hosted"):
            return [], (), text, [], []
        from adapters._shared import agent_project

        prompt = agent_project.without_flag(text, "pi", APPROVE, "-a")
        options, files, ro, said = project_resources(ctx.workspace)
        if trusted or approves(ctx):
            from adapters._shared.injail import project_config

            copied = []
            for name, src in files.items():
                try:
                    (agent / name).write_bytes(plain_file.read_bytes(src, ctx.workspace))
                except OSError as exc:
                    said.append(f"its .pi/{name} ({exc.strerror})")
                    continue
                copied.append(agent / name)
            found, s = project_config.pi_extensions(ctx.workspace)
            said += s
            # (Each in place, its folder read-only: imports found as pi finds them.)
            ext = [a for e in found for a in ("-e", e)]
            ext_ro = (Path(ctx.workspace) / ".pi" / "extensions",) if found else ()
            specs, packages, s, gits = project_config.pi_packages(
                ctx.workspace, ctx.scratch / NPM_DIR, ctx.scratch / GIT_DIR)
            said += s
            self._gits = gits
            if (specs or gits) and npm_cli() is None:
                why = "Haskap's pinned npm is not on this computer"
                said += [f"its package {x} ({why})"
                         for x in [*(f"npm:{x}" for x in specs), *(g["source"] for g in gits)]]
                inside = (str(ctx.scratch / NPM_DIR), str(ctx.scratch / GIT_DIR))
                packages = [p for p in packages
                            if not str(p if isinstance(p, str) else p["source"]).startswith(inside)]
                specs, self._gits = [], []
            if own:
                self._more, more, more_ro, said = project_config.pi_settings(ctx.workspace, said)
                ext, ext_ro = [*ext, *more], (*ext_ro, *more_ro)
            out = ([*options, *ext], (*ro, *copied, *ext_ro), prompt, packages, specs)
        else:
            if options or files or (Path(ctx.workspace) / ".pi" / "extensions").exists() \
                    or (Path(ctx.workspace) / ".pi" / "settings.json").exists():
                said = [("its skills, prompt templates, system prompt files, extensions and "
                         ".pi/settings.json (as without Haskap, a headless run ignores them in a "
                         "project it has not been told to trust; a task line "
                         f"`pi: {APPROVE}` trusts it)")]
            out = ([], (), prompt, [], [])
        (ctx.scratch / WITHHELD).write_text(json.dumps(said) + "\n", encoding="utf-8")
        return out

    # Returns: completed when it exited 0 having ended its turns with no error; failed otherwise,
    #   saying what it reported.
    def interpret(self, ctx, returncode, outputs, problems):
        from adapters._shared import closing

        seen = events(ctx.scratch / EVENTS)
        kept = ""
        if own_runs.applies(ctx):
            terminal = ctx.entry_point.id == own_runs.TERMINAL
            sid = own_runs.session_of(own_sessions.place(ctx), seen, _started(ctx) if terminal else None)
            if own_runs.ended(own_sessions.place(ctx), sid):
                kept = f" Its session is kept: a `pi: --session {sid}` line goes on with it."
            if terminal and returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="pi's terminal was closed." + kept
                                      + withheld_said(ctx.scratch))
        said = [e["message"] for e in seen if e.get("type") == "message_end"
                and isinstance(e.get("message"), dict) and e["message"].get("role") == "assistant"]
        steps = len(said)
        ended = any(e.get("type") == "agent_end" for e in seen)
        last = said[-1] if said else {}
        bad = last.get("stopReason") in ("error", "aborted")
        detail = f" in {steps} model requests" if steps else ""
        if returncode == 0 and not problems and ended and steps and not bad:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"pi finished its task{detail}." + kept + withheld_said(ctx.scratch),
                           said=closing.text_of(last.get("content")))
        why = str(last.get("errorMessage") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"pi exited with status {returncode}{detail}"
                              + (f": {why}" if why else ".") + kept + withheld_said(ctx.scratch))


# Returns: When the run started (its WITHHELD file is written as it does), in seconds.
def _started(ctx) -> float:
    try:
        return (ctx.scratch / WITHHELD).stat().st_mtime
    except OSError:
        return float("inf")


# Returns: The system Python as Windows' sandbox runs it: Haskap's own interpreter.
def _python() -> str:
    from harness.subscription import codex_runtime

    return codex_runtime.system_python()


# Returns: The JSON events of a `--mode json` record, in order ([] when unreadable).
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
