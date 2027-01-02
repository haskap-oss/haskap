# adapters/spec_kit_adapter/runner.py
# Purpose: How Haskap starts spec-kit as a catalog entry (its specify command, built from the
#   pinned source into its hash-locked environment, unmodified) and reads how it ended. It
#   runs `specify init --here` in the working copy with its documented options, as the task's
#   lines name them:
#   * "integration: <key>": any of spec-kit's own integrations (its integrations/<key>, read
#     from the pinned source: INTEGRATIONS), claude by default; "integration-options: ..."
#     their options (--integration-options: codex's --skills, generic's --commands-dir);
#     "trust-integration: yes" its --trust-integration;
#   * "preset: <id>" (--preset) and "extension: <name, path or URL>" (--extension, one a line),
#     with "trust-extension-urls: yes" (--trust-extension-urls) for one given by URL;
#   * "specify: <command>": a further specify command run after it, in order (its extension,
#     preset, integration, workflow, bundle, artifact, event and catalog commands: `specify:
#     extension add jira`, which reads its catalogs and downloads from GitHub), each as specify's own
#     command line; its self-upgrade, its MCP server and another init are not among them (a
#     workflow's run is the workflow entry point's);
#   * "script: sh|ps|py" the kind of scripts it adds (sh unless told), "allow-symlinks: yes" its
#     --allow-symlinks, and "catalog-hosts: a.example.com" the addresses beside GitHub its catalogs
#     and downloads are at (LaunchPlan.hosts, for that run alone);
#   no prompts, merging into the working copy (--force), and no check for
#   the agent's own program (it is not in the sandbox). It reads none of its SPECKIT_*
#   catalogue addresses from the person's environment. The GitHub, GitHub Enterprise Server
#   and Bitbucket tokens the person connected are written into its ~/.specify/auth.json
#   (write_auth) so its catalogue downloads carry them, and taken away while a workflow runs (the
#   shim's sign_ins); nothing is connected, it downloads unauthenticated as it does without Haskap.
#   Its workflow entry point runs `specify workflow run` (or `specify workflow resume`), its
#   own workflow engine, as an orchestrator (WORKFLOW_LINES):
#   * its prompt and command steps start the integration's agent CLI by name from PATH
#     (spec-kit's build_exec_args: `claude -p ...`, `codex exec ...`): the first folder on its
#     PATH holds Haskap's hosted agents (adapters/_shared/host_agents.py), each with exactly the
#     controls its own adapter gives it, on the run's connection; for Claude Code the skills
#     spec-kit wrote into the project (.claude/skills) are checked and recorded by Haskap
#     before each call and offered as that checked copy (host_agents ``rendered_skills``), and
#     its model is the run's (``pin_model``); Codex's the same way, in a jail of its own; pi,
#     Kimi CLI, OpenCode and goose, whose own adapters' runs read no project commands, are
#     given the commands spec-kit wrote for them as their own (host_agents
#     ``project_commands``: pi's prompt templates, Kimi Code's skills folder, OpenCode's
#     commands run as OpenCode runs one, which its pinned `run` no longer does by
#     --command, goose's recipes checked first); Gemini CLI, Qwen Code and Copilot CLI read
#     theirs as they would without Haskap; goose runs in this jail, whose every program is
#     checked at exec as in its own;
#   * its gates read a terminal (its GateStep pauses the run without one): the shim gives the
#     run a pseudo-terminal and asks the person each gate's question, with its options as the
#     choices, through Haskap's ask tool, and types their choice in (shim/haskap_specify.py);
#   * every program it starts is still checked at exec (its manifest's execve-audit).
#   Its terminal entry point opens specify in a terminal in the person's browser (adapters/_shared/
#   terminal.py, injail/command_prompt.py): init with its own choices for a project not yet set up,
#   then whatever command of its the person types, its workflows' agents the same hosted ones and its
#   gates answered there by the person.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

from adapters._shared import agent_project, host_agents, jail_path, terminal
from adapters._shared.injail import plain_file
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# Starts specify as its console script does (its own script names a Python that moved).
SHIM = HERE / "shim" / "haskap_specify.py"

# spec-kit's own integrations ({key: the folder its skills or commands land in, "" for none}),
# read from the pinned source's integrations/<name>/__init__.py (each class's ``key`` and
# ``config["folder"]``): every agent it sets a project up for.
UPSTREAM = (Path(__file__).resolve().parents[2] / "catalog_upstream" / "spec-kit" / "src"
            / "specify_cli" / "integrations")
_KEY = re.compile(r'^\s+key(?::\s*ClassVar\[str\])?\s*=\s*"([a-z0-9-]+)"', re.MULTILINE)
_FOLDER = re.compile(r'"folder":\s*(?:"([^"]*)"|None)')


def _integrations() -> dict[str, str]:
    out: dict[str, str] = {}
    for init in sorted(UPSTREAM.glob("*/__init__.py")):
        text = init.read_text(encoding="utf-8")
        key, folder = _KEY.search(text), _FOLDER.search(text)
        if key and folder is not None:
            out[key.group(1)] = (folder.group(1) or "").rstrip("/")
    return out


INTEGRATIONS = _integrations()
DEFAULT = "claude"
# Names a person may give an integration that are spec-kit's own by another name.
ALIASES = {"claude-code": "claude", "claude_code": "claude", "gemini-cli": "gemini",
           "qwen-code": "qwen", "antigravity": "agy", "kiro": "kiro-cli",
           "cursor": "cursor-agent"}
# The task's lines for init's options: {line key: (option, takes a value, repeatable)}.
OPTION_LINES = {"integration-options": ("--integration-options", True, False),
                "preset": ("--preset", True, False),
                "extension": ("--extension", True, True),
                "trust-extension-urls": ("--trust-extension-urls", False, False),
                "trust-integration": ("--trust-integration", False, False),
                "script": ("--script", True, False),
                "allow-symlinks": ("--allow-symlinks", False, False)}
# The specify commands a "specify:" line may run after init (its first word).
FURTHER = ("extension", "preset", "integration", "workflow", "bundle", "artifact", "event",
           "check", "version")
# A task line naming the addresses beside GitHub its catalogs and downloads are at.
_HOSTS = re.compile(r"^\s*catalog-hosts\s*:\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)
_HOST = re.compile(r"^(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}$")
# A task line naming the integration ("integration: codex"; "agent:" is the same).
_LINE = re.compile(r"^\s*(?:integration|agent)\s*:\s*(\S+)\s*$", re.IGNORECASE | re.MULTILINE)
_ANY_LINE = re.compile(r"^\s*([A-Za-z][A-Za-z-]*)\s*:\s*(.*?)\s*$", re.MULTILINE)
# What specify init makes in the project for every integration.
SPECIFY_DIR = ".specify"


# Effect: Writes ~/.specify/auth.json into the jail ``home`` from the accounts the person
#   connected (harness.entries.accounts.env_for), so spec-kit's catalogue downloads are
#   authenticated (catalog_upstream/spec-kit authentication/http.py, config.py: one provider
#   entry a host, each with its token). github's GH_TOKEN is sent to github.com on a Bearer
#   header (a higher rate limit and the person's private repositories); github-enterprise's
#   token to their GH_HOST; bitbucket's BITBUCKET_TOKEN to their BITBUCKET_HOST (Basic with
#   the Atlassian account email where one is given for a Bitbucket Cloud API token, else
#   Bearer). The file is 0600, and its token is never logged. No account connected: no file,
#   and spec-kit downloads unauthenticated as it does without Haskap.
def write_auth(home: Path, manifest) -> None:
    from harness.entries import accounts

    env = accounts.env_for(manifest)
    providers: list[dict] = []
    if env.get("GH_TOKEN"):
        providers.append({"hosts": ["github.com", "api.github.com"], "provider": "github",
                          "auth": "bearer", "token": env["GH_TOKEN"]})
    gh_host = (env.get("GH_HOST") or "").strip().lower()
    gh_token = env.get("GH_ENTERPRISE_TOKEN") or env.get("GITHUB_ENTERPRISE_TOKEN")
    if gh_host and gh_token:
        providers.append({"hosts": [gh_host], "provider": "github", "auth": "bearer",
                          "token": gh_token})
    bb_host = (env.get("BITBUCKET_HOST") or "").strip().lower()
    if bb_host and env.get("BITBUCKET_TOKEN"):
        entry: dict = {"hosts": [bb_host], "provider": "bitbucket",
                       "token": env["BITBUCKET_TOKEN"]}
        if env.get("BITBUCKET_USERNAME"):
            entry["auth"], entry["username"] = "basic", env["BITBUCKET_USERNAME"]
        else:
            entry["auth"] = "bearer"
        providers.append(entry)
    target = home / SPECIFY_DIR / "auth.json"
    if not providers:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"providers": providers}, indent=1), encoding="utf-8")
    target.chmod(0o600)


# Returns: The integration key the task names (DEFAULT when it names none).
# Errors: ValueError for one spec-kit does not have.
def integration_of(task: Path | None) -> str:
    if task is None or not Path(task).is_file():
        return DEFAULT
    found = _LINE.search(Path(task).read_text(encoding="utf-8", errors="replace"))
    if found is None:
        return DEFAULT
    key = found.group(1).strip().lower()
    key = ALIASES.get(key, key)
    if key not in INTEGRATIONS:
        raise ValueError(f"spec-kit has no integration {found.group(1)!r} (it has "
                         f"{', '.join(sorted(INTEGRATIONS))})")
    return key


# Returns: (init's further options from the task's lines, the further specify commands, each
#   its arguments) for ``task``.
# Errors: ValueError for a "specify:" command it does not run here, or a line it cannot read.
def task_options(task: Path | None) -> tuple[list[str], list[list[str]]]:
    import shlex

    if task is None or not Path(task).is_file():
        return [], []
    options: list[str] = []
    further: list[list[str]] = []
    seen: set[str] = set()
    for m in _ANY_LINE.finditer(Path(task).read_text(encoding="utf-8", errors="replace")):
        key, value = m.group(1).lower(), m.group(2)
        if key == "specify":
            args = shlex.split(value)
            if args[:1] == ["specify"]:
                args = args[1:]
            if not args or args[0] not in FURTHER or args[:2] in (["workflow", "run"],
                                                                 ["workflow", "resume"]):
                raise ValueError(f"a specify: line runs one of spec-kit's {', '.join(FURTHER)} "
                                 f"commands, not {value!r} (a workflow is run by the workflow entry "
                                 "point: its workflow: and resume: lines)")
            further.append(args)
            continue
        if key not in OPTION_LINES:
            continue
        option, valued, repeatable = OPTION_LINES[key]
        if key in seen and not repeatable:
            raise ValueError(f"the task gives {key}: more than once")
        seen.add(key)
        if valued:
            if not value:
                raise ValueError(f"the task's {key}: line names nothing")
            options += [option, value]
        elif value.lower() in ("yes", "true", "on", "1"):
            options.append(option)
    return options, further


# Returns: The addresses beside GitHub that ``task`` says its catalogs and downloads are at.
# Errors: ValueError for one that is no plain address.
def catalog_hosts(task: Path | None) -> tuple[str, ...]:
    if task is None or not Path(task).is_file():
        return ()
    found = [h.strip().lower() for m in _HOSTS.finditer(
        Path(task).read_text(encoding="utf-8", errors="replace")) for h in m.group(1).split(",")]
    if bad := next((h for h in found if not _HOST.match(h)), None):
        raise ValueError(f"catalog-hosts: names addresses such as specs.example.com, not {bad!r}")
    return tuple(dict.fromkeys(found))


# Returns: The folder ``integration``'s skills or commands land in, relative to the working
#   copy ("" for none: spec-kit's "none"), given init's ``options`` (generic's --commands-dir).
def agent_folder(integration: str, options: list[str]) -> str:
    if integration == "generic" and "--integration-options" in options:
        raw = options[options.index("--integration-options") + 1]
        found = re.search(r"--commands-dir(?:=|\s+)(\S+)", raw)
        return found.group(1).strip("/") if found else ""
    return INTEGRATIONS.get(integration, "")


# Returns: The command that runs specify, on the installation's ``python``, setting up the
#   working copy for ``integration``; ``asks``: in a terminal, its own questions (which scripts,
#   whether to add its files to a folder that is not empty) left to the person.
def init_argv(python: Path, integration: str, options: tuple[str, ...] = (),
              asks: bool = False) -> list[str]:
    script = () if asks or "--script" in options else ("--script", "sh")
    return [str(python), "-I", str(SHIM), "init", "--here", "--integration", integration,
            *script, *(() if asks else ("--non-interactive", "--force")),
            "--ignore-agent-tools", *options]


# ------------------------------------------------------------------ its workflow engine

# spec-kit's integrations whose agent CLI its workflow steps start (each its build_exec_args:
# integrations/<key>/__init__.py) and that Haskap hosts: {its key: the host agent's entry}.
# The command each runs by (host_agents.COMMANDS) is spec-kit's key, as its steps find it.
HOSTS = {"claude": "claude-code", "codex": "codex", "opencode": "opencode", "pi": "pi",
         "gemini": "gemini-cli", "qwen": "qwen-code", "copilot": "copilot-cli",
         "kimi": "kimi-cli", "goose": "goose"}
# Where spec-kit writes each host's skills in the project, for a host Haskap offers them to
# checked (host_agents ``rendered_skills``): its command steps' `/speckit-<command>` are them.
RENDERED = {"claude-code": ".claude/skills", "codex": ".agents/skills"}
# Where spec-kit writes the commands of each host whose own adapter's run would not read them
# from a project (its integrations' registrar dirs), given to that host as its own
# (host_agents ``project_commands``): pi's prompt templates (`/speckit.<command>`), Kimi Code's
# skills (`/skill:speckit-<command>`, a folder the pinned Kimi CLI does not read by itself),
# OpenCode's commands (`opencode run --command speckit.<command>`) and goose's recipes
# (`goose run --recipe ...`). Gemini CLI and Qwen Code read their project commands, and
# Copilot CLI its project skills, as they would without Haskap.
COMMANDS = {"pi": ".pi/prompts", "kimi-cli": ".kimi-code/skills",
            "opencode": ".opencode/commands", "goose": ".goose/recipes"}
# Its bundled workflows (init copies speckit into .specify/workflows).
BUNDLED = Path(__file__).resolve().parents[2] / "catalog_upstream" / "spec-kit" / "workflows"
DEFAULT_WORKFLOW = "speckit"
# The workflow entry point's task lines (beside init's, for a project not yet set up):
#   "workflow: <id or .yml path in the working copy>" (speckit by default), "input: name=value"
#   (its --input, one a line), "resume: <run id>" (`specify workflow resume`, a run paused at
#   a gate whose on_reject is retry), "integration: <key>" (the agent its steps run, and its
#   integration input); the task's other text is the workflow's first required input the
#   lines do not give (speckit's spec, bugfix's report, assess's idea).
WORKFLOW_LINES = ("workflow", "input", "resume", "integration", "agent", "catalog-hosts",
                  *OPTION_LINES, "specify")
_WORKFLOW_ID = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_RUN_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
_INPUT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
# Where a run's state is (its engine's RunState.runs_dir), under the working copy.
RUNS = Path(SPECIFY_DIR) / "workflows" / "runs"
# The plan the shim runs, in the run's scratch, and its record of the run, in the outputs.
WORKFLOW_PLAN = "specify-workflow.json"
WORKFLOW_RECORD = "workflow-run.json"
# The record of the commands typed in its terminal, in the outputs.
TERMINAL_RECORD = "commands.json"


# Returns: {"workflow", "inputs" ({name: value}), "resume", "text"} from ``task``'s lines.
# Errors: ValueError for a line it cannot read.
def workflow_settings(task: Path | None) -> dict:
    out = {"workflow": DEFAULT_WORKFLOW, "inputs": {}, "resume": "", "text": ""}
    if task is None or not Path(task).is_file():
        return out
    rest: list[str] = []
    for line in Path(task).read_text(encoding="utf-8", errors="replace").splitlines():
        m = _ANY_LINE.match(line)
        key = m.group(1).lower() if m else ""
        if key not in WORKFLOW_LINES:
            # (Its agents' trust lines are Haskap's to read for each session's own folder,
            # never their prompt.)
            if not agent_project.is_trust_line(line):
                rest.append(line)
            continue
        value = m.group(2)
        if key == "workflow":
            if not value:
                raise ValueError("the task's workflow: line names nothing")
            out["workflow"] = value
        elif key == "input":
            name, sep, val = value.partition("=")
            if not sep or not _INPUT_NAME.match(name.strip()):
                raise ValueError(f"an input: line gives name=value, not {value!r}")
            out["inputs"][name.strip()] = val.strip()
        elif key == "resume":
            if not _RUN_ID.match(value):
                raise ValueError(f"resume: names a run of its workflow engine, not {value!r}")
            out["resume"] = value
    out["text"] = "\n".join(rest).strip()
    return out


# Returns: (the argument `specify workflow run` is given for ``source``, the workflow's
#   definition file to read its inputs and steps from, or None) in ``workspace``.
# Errors: ValueError for a path outside the working copy or an ID spec-kit would refuse.
def workflow_source(workspace: Path, source: str) -> tuple[str, Path | None]:
    if source.lower().endswith((".yml", ".yaml")):
        path = (workspace / source).resolve()
        if path != workspace.resolve() and workspace.resolve() not in path.parents:
            raise ValueError(f"the workflow {source!r} is not in the working copy")
        if not path.is_file():
            raise ValueError(f"there is no workflow file {source!r} in the working copy")
        return str(path), path
    if not _WORKFLOW_ID.match(source) or source in ("overlays", "runs", "steps", "functions"):
        raise ValueError(f"{source!r} is not a workflow ID (or a .yml file in the working copy)")
    for d in (workspace / SPECIFY_DIR / "workflows" / source, BUNDLED / source):
        if (d / "workflow.yml").is_file():
            return source, d / "workflow.yml"
    return source, None


# Returns: The workflow definition at ``path``, of the project in ``workspace`` or Spec Kit's own ({} when there is
#   none or it cannot be read: spec-kit itself then says why).
def _definition(path: Path | None, workspace: Path) -> dict:
    import yaml

    if path is None:
        return {}
    try:
        doc = yaml.safe_load(plain_file.read_text(
            path, within=BUNDLED if path.is_relative_to(BUNDLED) else workspace))
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The integration keys ``doc``'s steps (and its workflow default) name as literal
#   values (an expression, "auto" or none left to spec-kit), in order.
def literal_integrations(doc: dict) -> list[str]:
    found: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            v = node.get("integration")
            if isinstance(v, str) and v and "{{" not in v and v != "auto":
                found.append(ALIASES.get(v.lower(), v.lower()))
            for k, child in node.items():
                if k != "inputs":
                    walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(doc.get("workflow") or {})
    walk(doc.get("steps") or [])
    return list(dict.fromkeys(found))


# Returns: The integration the project in ``workspace`` was set up for (its
#   .specify/integration.json), or "".
def project_integration(workspace: Path) -> str:
    try:
        doc = json.loads(plain_file.read_text(workspace / SPECIFY_DIR / "integration.json", within=workspace))
    except (OSError, ValueError):
        return ""
    key = doc.get("integration") if isinstance(doc, dict) else None
    return key if isinstance(key, str) else ""


# Returns: The host agent that runs spec-kit's ``key`` integration's CLI.
# Errors: ValueError when Haskap hosts none for it.
def host_of(key: str) -> str:
    if key not in HOSTS:
        raise ValueError(f"spec-kit's {key} integration starts no agent CLI Haskap runs (its "
                         f"workflow steps run here on {', '.join(HOSTS)})")
    return HOSTS[key]


# Returns: The `specify workflow run` (or resume) arguments for ``settings`` on the workflow
#   ``source`` (its definition ``doc``) with integration ``key`` named by the task (or "").
# Errors: ValueError when the task's text has no input to go to.
def workflow_args(settings: dict, source: str, doc: dict, key: str) -> list[str]:
    if settings["resume"]:
        return ["workflow", "resume", settings["resume"],
                *(x for n, v in settings["inputs"].items() for x in ("-i", f"{n}={v}"))]
    inputs = dict(settings["inputs"])
    declared = doc.get("inputs") if isinstance(doc.get("inputs"), dict) else {}
    if key and "integration" in declared and "integration" not in inputs:
        inputs["integration"] = key
    if settings["text"]:
        slot = next((n for n, d in declared.items() if isinstance(d, dict)
                     and d.get("required") and n not in inputs), None)
        if slot is None:
            raise ValueError("the task's text is for none of the workflow's inputs (each is "
                             "given by an input: line, or it has none)")
        inputs[slot] = settings["text"]
    return ["workflow", "run", source,
            *(x for n, v in inputs.items() for x in ("-i", f"{n}={v}"))]


# Returns: Its environment's Python (venv/bin/python; on Windows venv\Scripts\python.exe).
# Errors: ValueError when its specify program is not in the installation.
def _python(ctx) -> Path:
    from harness.entries import install

    venv = Path(ctx.install_dir) / "venv"
    if not any((install.venv_bin(venv) / name).is_file() for name in ("specify", "specify.exe")):
        raise ValueError("spec-kit's specify is not in its installation")
    return install.venv_python(venv)


class _Runner:
    # The accounts its catalogs are read with.
    key_files = ("home/.specify/auth.json",)

    # Returns: The launch of the entry point ``ctx`` runs (init, or its workflow engine).
    def prepare(self, ctx):
        if ctx.entry_point.id in ("workflow", "terminal"):
            return self._workflow(ctx)
        return self._init(ctx)

    # Returns: The launch of specify init in the working copy, read-write.
    # Errors: ValueError for an integration it does not set up, or when its program is not
    #   in the installation.
    def _init(self, ctx):
        from harness.entries import install

        integration = integration_of(ctx.inputs.get("task"))
        options, further = task_options(ctx.inputs.get("task"))
        python = _python(ctx)
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        # The person's GitHub, GitHub Enterprise and Bitbucket tokens for its catalogue
        # downloads (none connected: no file, unauthenticated as without Haskap).
        write_auth(home, ctx.entry.manifest)
        env = {"HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "120",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
               "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
               "XDG_CONFIG_HOME": str(home / ".config"), "PATH": jail_path.jail_path()}
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = (ctx.install_dir, SHIM.parent, *((interpreter,) if interpreter else ()))
        argv = init_argv(python, integration, tuple(options))
        if further:
            # Its further commands after init, in order, each its own specify command line
            # (the shim runs them one after another and stops at the first that fails).
            plan_file = ctx.scratch / "specify-commands.json"
            plan_file.write_text(json.dumps([argv[3:], *further]), encoding="utf-8")
            argv = [*argv[:3], "--commands", str(plan_file)]
        return LaunchPlan(argv=tuple(argv), env=env, hosts=catalog_hosts(ctx.inputs.get("task")),
                          chdir=ctx.workspace, ro=ro,
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    # Returns: The launch of `specify workflow run` (or resume) in the working copy, its
    #   project set up first by init when it is not yet (with the agent's integration and the
    #   task's init lines), its steps' agent CLIs Haskap's hosted agents on the run's
    #   connection (first on its PATH), its gates asked of the person (the shim); or, for its
    #   terminal, of specify's own commands with the same agents.
    # Errors: ValueError for a task it cannot read, a workflow it cannot find, an integration
    #   whose CLI Haskap does not host, a second connection, or when a host agent cannot serve
    #   the connection (its own adapter's refusal).
    def _workflow(self, ctx):
        from harness.entries import install

        task = ctx.inputs.get("task")
        opened = ctx.entry_point.id == "terminal"
        if ctx.more:
            raise ValueError("spec-kit's workflow steps run on one connection")
        python = _python(ctx)
        settings = workflow_settings(task)
        options, further = task_options(task)
        ws = Path(ctx.workspace)
        source, definition = workflow_source(ws, settings["workflow"])
        doc = _definition(definition, ws)
        named = ""
        if task is not None and Path(task).is_file() and _LINE.search(
                Path(task).read_text(encoding="utf-8", errors="replace")):
            named = integration_of(task)
        offered = tuple(ctx.entry.manifest.agents)
        # The agent its steps run: the one the task names, else the project's own
        # integration, else the one that serves this connection (host_agents.choose).
        key = named or project_integration(ws)
        if key:
            primary = host_of(key)
        else:
            primary = host_agents.choose(ctx, offered)
            key = next(k for k, h in HOSTS.items() if h == primary)
        if primary not in offered:
            raise ValueError(f"its agent {primary} is not one Haskap runs it with")
        # And any other a step names by its key (its integration: field), each on this same
        # connection.
        hosts = list(dict.fromkeys([primary, *(host_of(k) for k in literal_integrations(doc))]))
        bound = host_agents.meter_bound(ctx, [(h, ctx.connection) for h in hosts])
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        bin_dir = ctx.scratch / "bin"
        offered_dir = ctx.scratch / "offered-skills"
        hosted = []
        for h in hosts:
            kw = dict(host_agents.metered(h, bound))
            if h in RENDERED:
                kw["rendered_skills"] = RENDERED[h]
            if h in COMMANDS:
                kw["project_commands"] = COMMANDS[h]
            if h == "claude-code":
                # Every step on the run's model, whatever model a step names.
                kw["pin_model"] = bare
            # Codex in a jail of its own: its working folder's .agents/skills (which it always
            # loads, and reloads mid-call) covered there, init writing them here, and each
            # call given only Haskap's checked copy (host_agents, offered).
            # (goose, which runs in a jail of its own for an orchestrator whose programs are
            # not each checked at exec, runs in this one, whose every program is.)
            apart_h = h == "codex" or (h in host_agents.OWN_JAIL_HOSTS
                                       and not host_agents.exec_checked(ctx))
            if h == "codex":
                kw["offered"] = offered_dir
            hosted.append(host_agents.prepare(ctx, h, bin_dir, own_jail=apart_h, **kw))
        inside = [h for h in hosted if not h.own_jail]
        apart = [h for h in hosted if h.own_jail]
        rendered = any(h.rendered_skills for h in hosted)
        if rendered:
            offered_dir.mkdir(parents=True, exist_ok=True)
        before: list[list[str]] = []
        if not (ws / SPECIFY_DIR).is_dir():
            # Not set up yet: init first, for the agent its steps run, with the task's init
            # lines.
            before.append(init_argv(python, key, tuple(options), asks=opened)[3:])
        before += further
        run = [] if opened else workflow_args(settings, source, doc, named)
        run_id = settings["resume"] or f"haskap-{secrets.token_hex(6)}"
        shared = HERE.parent / "_shared" / "injail"
        plan_file = ctx.scratch / WORKFLOW_PLAN
        plan_file.write_text(json.dumps({
            "before": before, "run": run, "run_id": run_id, "agents": str(bin_dir),
            "state": str(ws / RUNS / run_id / "state.json"),
            "record": str(Path(ctx.outputs_dir) / (TERMINAL_RECORD if opened else
                                                   WORKFLOW_RECORD))}, indent=1),
            encoding="utf-8")
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        # The person's GitHub, GitHub Enterprise and Bitbucket tokens for the catalogue
        # downloads of a `specify:` line or a project not yet set up (none connected: no file).
        write_auth(home, ctx.entry.manifest)
        env = {
            # The grant token its agents' wrappers read (never written into them).
            **{k: v for h in inside for k, v in h.orchestrator_env.items()},
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            **({"TERM": "xterm-256color"} if opened else
               {"TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "120"}),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "XDG_CONFIG_HOME": str(home / ".config"),
            # Its steps find their agents' CLIs first on its PATH: Haskap's wrappers.
            # (On Windows each wrapper is <command>.exe there, and this PC's git, which its
            # steps and extensions run, is on the jail's PATH after it.)
            "PATH": jail_path.jail_path(bin_dir, git=True),
            # Its run's ID, so its state is found after it (its engine reads this variable; in its
            # terminal, where the person may start several, each has its own).
            **({} if opened else {"SPECKIT_WORKFLOW_RUN_ID": run_id}),
            # Every program it starts but its agents' wrappers without the grant's variables
            # and confined (the shim), and Haskap's ask tool, which its gates are asked through.
            **host_agents.orchestrator_commands_env(ctx),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, SHIM.parent, shared, *jail_path.git_folder(),
              *((Path(task),) if task else ()),
              *((interpreter,) if interpreter else ()), *(p for h in inside for p in h.ro)]
        rw = [ws, Path(ctx.outputs_dir), ctx.scratch, *(p for h in inside for p in h.rw)]
        jails = tuple(host_agents.agent_jail(h, ctx.connection, rw=(ws,)) for h in apart)
        names: dict = {}
        for h in hosted:
            names.update(h.model_names)
        argv = (str(python), "-I", str(SHIM), "--terminal" if opened else "--workflow",
                str(plan_file))
        return LaunchPlan(
            argv=terminal.command(ctx, argv, "Spec Kit") if opened else argv, env=env,
            chdir=ws, ro=tuple(dict.fromkeys(p for p in ro if p not in rw)),
            rw=tuple(dict.fromkeys(rw)),
            hidden=tuple(dict.fromkeys(p for h in inside for p in h.hidden)),
            # Its agents' wrappers and the checked skills are read-only to it and to them.
            sealed=tuple(dict.fromkeys((*(p for h in inside for p in h.sealed), bin_dir,
                                        *((offered_dir,) if rendered else ())))),
            # (And a hosted Copilot CLI's sealed session homes and plugin copies, written there
            # by Haskap: host_agents.offered_skills.)
            offered_skills=host_agents.offered_skills(inside,
                                                      offered_dir if rendered else None),
            # Its agents that run in this jail, whose manifests' Windows needs the jail is given
            # (a hosted Copilot CLI's pipes by their names).
            hosted=host_agents.in_jail(inside),
            login_shell=next((h.login_shell for h in inside if h.login_shell), None),
            agent_jails=jails, meter_bound=bound,
            model_names=names, gemini_client=any(h.gemini_client for h in hosted),
            plan_rehosted=any(h.rehosted for h in hosted),
            # A hosted Claude Code's project MCP servers: their programs checked at exec.
            exec_check_marked=any(h.exec_check_marked for h in inside),
            # A hosted Claude Code's project MCP servers' hosts (Hosted.hosts).
            hosts=tuple(dict.fromkeys((*(x for h in inside for x in h.hosts),
                                       *catalog_hosts(task)))),
                          http_hosts=tuple(dict.fromkeys(x for h in inside for x in h.http_hosts)))

    # Returns: For init: completed when specify init exited 0 and the working copy has
    #   spec-kit's .specify/ folder and the agent's skills or commands. For its workflow:
    #   completed when its run ended completed; failed otherwise, with its engine's reason.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == "workflow":
            return self._interpret_workflow(ctx, returncode, outputs, problems)
        if ctx.entry_point.id == "terminal":
            ran = _record(Path(ctx.outputs_dir) / TERMINAL_RECORD).get("commands") or []
            return Outcome(
                status="failed" if returncode or problems else "completed", outputs=outputs,
                problems=problems, detail=f"You ran {len(ran)} of spec-kit's commands in its terminal."
                + host_agents.not_given_said(ctx.scratch))
        integration = integration_of(ctx.inputs.get("task"))
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"spec-kit's specify init exited with status {returncode}.")
        specify_dir = ctx.workspace / SPECIFY_DIR
        folder = agent_folder(integration, task_options(ctx.inputs.get("task"))[0])
        agent_dir = ctx.workspace / folder if folder else None
        missing = [d.name for d in (specify_dir, agent_dir) if d is not None and not d.is_dir()]
        if missing:
            return Outcome(status="failed", outputs=outputs,
                           problems=tuple(f"{m}: not made" for m in missing),
                           detail="spec-kit ran but did not set up the project.")
        made = sum(1 for p in specify_dir.rglob("*") if p.is_file())
        return Outcome(status="completed", outputs=outputs,
                       detail=f"spec-kit set up spec-driven development for {integration}: "
                              f"{made} files in {SPECIFY_DIR}/"
                              + (f" and its /speckit commands in {folder}/." if folder
                                 else "."))

    def _interpret_workflow(self, ctx, returncode, outputs, problems):
        record = _record(Path(ctx.outputs_dir) / WORKFLOW_RECORD)
        state = record.get("state") if isinstance(record.get("state"), dict) else {}
        status = str(state.get("status") or "")
        gates = record.get("gates") or []
        asked = f"; {len(gates)} gates asked of you" if gates else ""
        name = state.get("workflow_id") or "its workflow"
        if returncode == 0 and not problems and status == "completed":
            return Outcome(status="completed", outputs=outputs, detail=(
                f"spec-kit's workflow {name} completed (run {state.get('run_id')}{asked})."
                + host_agents.not_given_said(ctx.scratch)))
        if status == "paused":
            why = (f"paused at {state.get('current_step_id')}: resume it with a task line "
                   f"\"resume: {state.get('run_id')}\"")
        else:
            why = state.get("error") or record.get("why") or \
                f"specify exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"spec-kit's workflow {name} did not complete ({why}{asked})."
                              + host_agents.not_given_said(ctx.scratch))


# Returns: The JSON object at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()
