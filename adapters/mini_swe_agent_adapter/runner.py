# adapters/mini_swe_agent_adapter/runner.py
# Purpose: How Haskap starts mini-swe-agent (unmodified, from its pinned installation) and
#   reads how it ended. Everything is set through its documented options and environment
#   variables: headless (-y, --exit-immediately, the task given), its model through LiteLLM
#   at Haskap's proxy with the run's grant token, its commands through the environment
#   class that asks Haskap's safety check first and gives no command the grant token, its
#   own spending limit off (Haskap's proxy
#   holds the run's limits), its first-run setup, cost lookups and update of LiteLLM's model
#   map off. A task's first lines may choose its configuration ("config: mini_textbased", one
#   of its own or a YAML file of the working copy; mini.yaml by default) and set its options
#   ("set: agent.step_limit=40", its -c key=value), except what Haskap sets for the run.
#   Its commands run in the working copy, or, with "environment: docker IMAGE", in a container
#   of that image on Haskap's container daemon with the working copy at its own path in it (its
#   own docker environment), or, with "environment: modal IMAGE", in a sandbox in the person's
#   own Modal account, the working copy sent there and brought back (its own swerex_modal
#   environment: shim/haskap_mswea_modal.py); each command checked first, wherever it runs.
#   With the person at it (the terminal entry point: `mini` as it starts by itself): in a
#   terminal of the run's live preview, it asks what to do, asks before each command (its confirm
#   mode; /y yolo, /u human, /h help), takes a comment on Ctrl-C and a next task at the end; its
#   prompt history is kept between runs. Linux only.
#   Its benchmarks (the swebench entry point): mini-extra swebench (or swebench-single, for a
#   task's "-i <instance>"), each instance in its own container on Haskap's container daemon
#   (its own docker environment, every command it runs there checked first), its datasets from
#   the Hugging Face Hub (cached in its home) or the working copy, its options from the task's
#   "swebench:" lines, its predictions and trajectories the run's outputs; and mini-extra
#   programbench (the programbench entry point), its options from "programbench:" lines. Its trajectories are
#   kept in its home after each run, and its inspector (the inspect entry point: mini-extra
#   inspector, its Textual terminal UI) runs in a terminal opened from the run's page.
#   On Windows its commands run in the pinned BusyBox's sh (HASKAP_SH: its environment class),
#   its Python is its environment's Scripts\python.exe, and its inspector's terminal is ttyd's
#   own Windows build (bin/ttyd.exe, the same release); jless has no Windows build, so its
#   inspector says it is not installed there, as on Linux arm64.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from adapters._shared import model_env, own_sessions, terminal, ttyd
from adapters._shared.jail_path import jail_path
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import anchored

HERE = Path(__file__).resolve().parent
# The variables LiteLLM reads the run's grant token from: never a command's.
GRANT_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")


def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Its own configurations (src/minisweagent/config), and what a "set:" line may not change: the
# model's address, key and name, the environment class and its folder (the run's).
CONFIGS = ("mini", "mini_textbased", "default")
REFUSED = ("model.model_name", "model.model_kwargs.api_base", "model.model_kwargs.base_url",
           "model.model_kwargs.api_key", "model.model_class", "environment.environment_class",
           "environment.cwd", "environment.executable", "environment.image", "agent.cost_limit")
_LINE = re.compile(r"^\s*(config|set|environment)\s*:\s*(\S.*?)\s*$", re.IGNORECASE)
# Where its commands may run ("environment:"), as its environment classes name them, and the
# class Haskap gives each (its own, every command checked).
LOCAL, DOCKER, MODAL = "local", "docker", "modal"
CLASSES = {LOCAL: "haskap_mswea_env.CheckedEnvironment",
           DOCKER: "haskap_mswea_env.CheckedDockerEnvironment",
           MODAL: "haskap_mswea_modal.CheckedModalEnvironment"}
# How long a container's image may take to come (its own pull_timeout: two minutes) and a Modal
# sandbox to start, its image built there first (its swebench_modal's ten minutes), in seconds.
PULL_S, MODAL_START_S = 1800, 600
# Where a Modal sandbox keeps the working copy.
MODAL_FOLDER = "/workspace"
# The hosts a Modal sandbox is reached at once it runs (harness.entries.way_out ACCOUNT_PATTERNS).
MODAL_HOSTS = ("*.modal.host", "*.w.modal.host", "*.*.w.modal.host")
# Its prompts' history (minisweagent.agents.utils.prompt_user), kept in its home between a project's runs.
HISTORY = "interactive_history.txt"


# Its benchmarks' own configurations (src/minisweagent/config/benchmarks; swebench_modal runs
# its instances in the person's Modal account), and its benchmark options a line may not give: its
# model, its output folder, its environment class (its docker one, checked: the run's), its
# configuration (config: and set: lines), its cost limit and its confirmations.
BENCH_CONFIGS = ("swebench", "swebench_backticks", "swebench_xml", "swebench_modal")
BENCH_REFUSED = ("-m", "--model", "--model-class", "-o", "--output", "--environment-class",
                 "-c", "--config", "-l", "--cost-limit", "-y", "--yolo", "--exit-immediately")
# Its inspector's module (mini-extra inspector).
INSPECTOR = "minisweagent.run.utilities.mini_extra"
# Its inspector's port on Windows (ttyd's own default), on the jail's loopback.
INSPECT_PORT = 7681
# A project's trajectories kept across runs, in its home, for its inspector.
TRAJECTORIES = "trajectories"


# Returns: (the task without its setting lines, its configuration (a name of ``configs`` or a
#   file of ``workspace``), its "-c" overrides, (where its commands run, the image they run in))
#   from the task's first lines.
# Errors: ValueError for a configuration it has not, or an option it may not set.
def task_settings(text: str, workspace: Path, configs: tuple[str, ...] = CONFIGS,
                  default: str = "mini.yaml") -> tuple[str, str, list[str], tuple[str, str]]:
    lines, config, sets, where = text.strip().splitlines(), default, [], (LOCAL, "")
    while lines and (m := _LINE.match(lines[0])):
        key, value = m.group(1).lower(), m.group(2)
        if key == "environment":
            kind, _, image = value.partition(" ")
            where = (kind.lower(), image.strip())
            if configs is not CONFIGS or where[0] not in CLASSES \
                    or bool(where[1]) != (where[0] != LOCAL) or not re.fullmatch(
                        r"(?!-)[\w./:@-]*", where[1]):
                raise ValueError("environment: is local (your working copy), docker IMAGE (a "
                                 "container on Haskap's container daemon) or modal IMAGE (a "
                                 "sandbox in your own Modal account); a benchmark's is its "
                                 "configuration's")
        elif key == "config":
            name = value.removesuffix(".yaml")
            if name in configs:
                config = f"{name}.yaml"
            else:
                path = (workspace / value).resolve()
                if not path.is_relative_to(workspace.resolve()) or not path.is_file():
                    raise ValueError(f"config: is one of {', '.join(configs)} or a YAML file "
                                     "of the working copy")
                config = str(path)
        else:
            option = value.split("=", 1)[0].strip()
            if "=" not in value or not re.fullmatch(r"[\w.]+", option) or any(
                    option == r or option.startswith(r + ".") for r in REFUSED):
                raise ValueError(f"set: is key=value of its own options, not {value!r} (its "
                                 "model, environment class and folder are the run's)")
            sets.append(value)
        lines = lines[1:]
    return "\n".join(lines).strip(), config, sets, where


# Returns: The connected Modal account's variables for ``ctx``'s run (its token, which only
#   mini-swe-agent's own process holds: each command it runs is given its environment without it;
#   on a machine a stand-in, and Haskap puts the real one in each request) and what its client
#   needs to go by the run's way out.
# Errors: ValueError when the person has not connected one.
def modal_env(ctx) -> dict[str, str]:
    from harness.entries import accounts

    got = {k: v for k, v in accounts.env_for(ctx.entry.manifest).items()
           if k.startswith("MODAL_")}
    if not got:
        raise ValueError("a Modal sandbox needs your own Modal account: connect Modal in "
                         "mini-swe-agent's Setup")
    return {**got, "MODAL_CONFIG_PATH": str(ctx.scratch / "modal.toml")}


# Returns: (its "-c" overrides, its environment's variables, its LaunchPlan's host patterns) for
#   commands that run at ``where`` (task_settings), the person's own overrides ``sets``.
# Errors: ValueError where such a place cannot be had.
def place(ctx, where: tuple[str, str], sets: list[str]) -> tuple[list[str], dict, tuple[str, ...]]:
    kind, image = where
    own = [x for s in sets for x in ("-c", s)]
    if kind == LOCAL:
        return [*own, "-c", f"environment.cwd={ctx.workspace}"], {}, ()
    if kind == DOCKER:
        if not sys.platform.startswith("linux"):
            raise ValueError("environment: docker works on Linux only: Haskap's container daemon "
                             "runs there")
        # The working copy at its own path, and what the run was given to read, read-only.
        args = ["--rm", "-v", f"{ctx.workspace}:{ctx.workspace}"]
        library = ctx.inputs.get("library")
        if library is not None:
            args += ["-v", f"{library}:{library}:ro"]
        for s in sets:
            if s.split("=", 1)[0].strip() == "environment.run_args":
                try:
                    more = json.loads(s.split("=", 1)[1])
                except ValueError:
                    more = None
                if not isinstance(more, list) or not all(isinstance(x, str) for x in more):
                    raise ValueError('environment.run_args is a list: ["--memory", "4g"]')
                args += [x for x in more if x != "--rm"]
        return ["-c", f"environment.pull_timeout={PULL_S}", *own,
                "-c", f'environment.image="{image}"', "-c", f"environment.cwd={ctx.workspace}",
                "-c", f"environment.run_args={json.dumps(args)}"], {}, ()
    # (A Modal sandbox lives a day at most, Modal's own limit.)
    life = min(ctx.entry_point.timeout_s, 86400)
    return (["-c", f"environment.startup_timeout={MODAL_START_S}",
             "-c", f"environment.runtime_timeout={life}",
             "-c", f"environment.deployment_timeout={life}", *own,
             "-c", f'environment.image="{image}"', "-c", f"environment.cwd={MODAL_FOLDER}"],
            {**modal_env(ctx), "HASKAP_MSWEA_SEND": str(ctx.workspace)}, MODAL_HOSTS)


# Returns: Its benchmark options from the task's "``bench``:" lines, in order, a --subset that
#   names a folder of the working copy given as that folder's path.
# Errors: ValueError for one Haskap sets (BENCH_REFUSED), a dataset folder outside the working
#   copy, or a line it cannot read.
def bench_options(text: str, workspace: Path, bench: str = "swebench") -> list[str]:
    import shlex

    out: list[str] = []
    for m in re.finditer(rf"^\s*{bench}\s*:\s*(.*?)\s*$", text, re.IGNORECASE | re.MULTILINE):
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"a {bench}: line cannot be read: {exc}") from None
        for a in args:
            if a.split("=", 1)[0] in BENCH_REFUSED:
                raise ValueError(f"a {bench}: line gives {a.split('=', 1)[0]}, which Haskap "
                                 "sets for the run (its model, output, environment and "
                                 "configuration: use config: and set: lines)")
        out += args
    root = workspace.resolve()
    for i, a in enumerate(out):
        flag, eq, value = a.partition("=")
        if flag != "--subset" or not (eq or i + 1 < len(out)):
            continue
        value = value if eq else out[i + 1]
        # A dataset of the working copy (a folder or file there), given by its path; else one
        # of its subsets' names or a Hugging Face dataset, as it reads them.
        local = (root / value).resolve()
        if value.startswith((".", "/")) or (value and (root / value).exists()):
            if not local.is_relative_to(root) or not local.exists():
                raise ValueError("--subset names one of its datasets, a Hugging Face dataset "
                                 "or a dataset of the working copy")
            if eq:
                out[i] = f"--subset={local}"
            else:
                out[i + 1] = str(local)
    return out


# Returns: Whether its benchmark options name one instance (swebench-single's -i).
def _single(options: list[str]) -> bool:
    return any(a in ("-i", "--instance") or a.startswith("--instance=") for a in options)


# Returns: Its environment's Python (Scripts\python.exe on Windows).
def _python(ctx) -> Path:
    from harness.entries import install

    return install.venv_python(ctx.install_dir / "venv")


# Returns: On Windows the pinned BusyBox, whose sh runs its commands.
# Errors: ValueError when it is not installed.
def _busybox() -> Path:
    from harness.runtime import toolchains

    found = toolchains.busybox()
    if found is None:
        raise ValueError("mini-swe-agent runs its commands on Windows in BusyBox's sh, which is "
                         "not installed yet: .\\setup.ps1 install busybox installs it")
    return found


# Returns: The launch command of its inspector over ``where``: in Haskap's terminal; on Windows, where
#   that does not open, in its installation's pinned ttyd, whose terminal is one short program written
#   in its scratch folder (ttyd.windows_command).
# Errors: ValueError where neither can open.
def _inspector(ctx, python: Path, where: Path) -> tuple[str, ...]:
    if sys.platform != "win32":
        return terminal.command(ctx, (python, "-m", INSPECTOR, "inspector", where),
                                "mini-swe-agent inspector")
    pinned = ctx.install_dir / "bin" / ttyd.name()
    if not pinned.is_file():
        raise ValueError("its inspector's terminal (ttyd) is not installed")
    return (str(pinned), "--interface", "127.0.0.1", "--port", str(INSPECT_PORT),
            # Its keys reach the inspector; one browser tab at a time.
            "--writable", "--max-clients", "1",
            "--client-option", "titleFixed=mini-swe-agent inspector",
            "--client-option", "disableLeaveAlert=true",
            str(ttyd.windows_command(ctx.scratch / "bin" / "inspector.exe", python, INSPECTOR,
                                     ("inspector", str(where)), called="mini-extra")))


# Returns: The folder of its home with what is the project's of run ``ctx`` (adapters/_shared/own_sessions.py):
#   its runs' trajectories, for its inspector, and what the person typed in its terminal.
def own(ctx) -> Path:
    return own_sessions.own(own_sessions.place(ctx), _bring)


# Copies to ``making`` the runs of those kept together whose trajectories say they worked for the project.
#   (What was typed names no project: it stays where it is.)
def _bring(at: own_sessions.Place, making: Path) -> None:
    for run in sorted(p for p in (at.home / TRAJECTORIES).glob("*") if p.is_dir() and not p.is_symlink()):
        for file in sorted(run.rglob("*.traj.json")):
            try:
                config = json.loads(own_sessions.text(run, file.relative_to(run).as_posix()))["info"]["config"]
                places = [config["agent"].get("output_path"), config["environment"].get("cwd")]
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
            if any(isinstance(p, str) and own_sessions.worked_in(at, p) for p in places):
                own_sessions.brought(at.home, f"{TRAJECTORIES}/{run.name}", making)
                break


# Effect: The trajectories of a finished run (its outputs' *.traj.json) kept for its inspector, a folder
#   per run.
def keep_trajectories(ctx) -> None:
    import time

    out = Path(ctx.outputs_dir)
    files = sorted(p for p in out.rglob("*.traj.json") if p.is_file() and not p.is_symlink())
    if getattr(ctx, "entry", None) is None or not files:
        return
    dest = f"{TRAJECTORIES}/" + time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" \
        + getattr(getattr(ctx, "entry_point", None), "id", "solve")
    mine = own(ctx)
    for f in files:
        rel = f.relative_to(out).as_posix()
        own_sessions.copied(f, out, mine, f"{dest}/{rel}")


# mini-swe-agent's own names for how it ended, in words (its exceptions: minisweagent.exceptions).
WHY_ENDED = {"RepeatedFormatError": "its model kept answering without calling the tool it was "
                                    "given",
             "LimitsExceeded": "it reached its step limit"}


# Returns: How mini-swe-agent ended, as its trajectory file says ("" when it does not).
def _ended(trajectory: Path) -> str:
    try:
        info = json.loads(trajectory.read_text(encoding="utf-8")).get("info") or {}
    except (OSError, ValueError, AttributeError):
        return ""
    return str(info.get("exit_status") or "")


class _Runner:

    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "solve")
        if point == "inspect":
            return self._inspect(ctx)
        if point in ("swebench", "programbench"):
            return self._bench(ctx, point)
        opened, task = point == "terminal", ctx.inputs.get("task")
        if task is None and not opened:
            raise ValueError("mini-swe-agent needs a task")
        if opened and not sys.platform.startswith("linux"):
            raise ValueError("a terminal of its own opens on Linux only")
        python = _python(ctx)
        shared = HERE.parent / "_shared" / "injail"
        trajectory = ctx.outputs_dir / "trajectory.traj.json"
        base = model_env.base_url(ctx)
        text, config, sets, where = task_settings(
            Path(task).read_text(encoding="utf-8") if task is not None else "", ctx.workspace)
        if not text and not opened:
            raise ValueError("the task is empty")
        placed, more, patterns = place(ctx, where, sets)
        # (Through shim/haskap_mswea_run.py on Windows, for prompt_toolkit with no console there,
        # and with a Modal sandbox, which it ends.)
        through = sys.platform == "win32" or where[0] == MODAL
        argv = (str(python), "-m", *(("haskap_mswea_run",) if through else ()),
                "minisweagent.run.mini", *(() if opened else ("-y", "--exit-immediately")),
                # (With no task it asks for one.)
                *(("-t", text) if text else ()),
                "-m", model_env.litellm_model(ctx, _protocol(ctx.model)),
                "--environment-class", CLASSES[where[0]],
                "-c", config,
                # Its own options from the task, then the run's (which no task line changes).
                *placed,
                "-c", f"model.model_kwargs.api_base={base}",
                "-l", "0", "-o", str(trajectory))
        env = {**self._env(ctx, model=True), **more}
        if more:
            env["HASKAP_CLIENT_ONLY"] = ",".join((*GRANT_ENV, *(k for k in more
                                                                if k.startswith("MODAL_TOKEN"))))
        if opened:
            env.update(TERM="xterm-256color", COLORTERM="truecolor")
            env.pop("NO_COLOR")
            env.pop("MSWEA_SILENT_STARTUP")
            self._history(ctx, back=False)
            argv = terminal.command(ctx, argv, "mini-swe-agent")
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, HERE / "shim", shared,
                              *((interpreter,) if interpreter else ()),
                              *((_busybox().parent,) if sys.platform == "win32" else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          host_patterns=patterns, container_daemon=where[0] == DOCKER)

    # Copies its prompts' history between the project's folder of its home and the run's own folder of its
    # settings: ``back`` after the run. (Only that file: a run never writes into its home itself.)
    def _history(self, ctx, back: bool) -> None:
        kept, here = (own(ctx), HISTORY), (ctx.scratch, f"mini-swe-agent/{HISTORY}")
        source, to = (here, kept) if back else (kept, here)
        typed = own_sessions.text(*source)
        if typed:
            own_sessions.put(*to, typed)

    # Returns: Its environment: its folders in the run's scratch, its first-run setup, cost
    #   lookups and LiteLLM's model map update off; with ``model``, the run's grant token for
    #   LiteLLM, kept from every command it runs.
    def _env(self, ctx, *, model: bool) -> dict:
        shared = HERE.parent / "_shared" / "injail"
        return {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join((str(HERE / "shim"), str(shared))),
            # (Windows: the sh its commands run in, BusyBox's: shim/haskap_mswea_env.py.)
            # (Windows: its output in UTF-8, as LANG gives it elsewhere; Python writes a pipe
            # in the ANSI code page there, which cannot hold what a model writes.)
            **({"HASKAP_SH": str(_busybox()), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
               if sys.platform == "win32" else {}),
            # The grant token for whichever provider LiteLLM's route is (never a key), and
            # kept out of every command it runs (its environment class: HASKAP_CLIENT_ONLY).
            **({k: ctx.proxy_token for k in GRANT_ENV} if model else {}),
            "HASKAP_CLIENT_ONLY": ",".join(GRANT_ENV),
            "MSWEA_CONFIGURED": "1",
            "MSWEA_GLOBAL_CONFIG_DIR": str(ctx.scratch / "mini-swe-agent"),
            "MSWEA_SILENT_STARTUP": "1", "MSWEA_COST_TRACKING": "ignore_errors",
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        }

    # Returns: The launch of its benchmark ``bench`` (mini-extra swebench, or swebench-single for
    #   one instance; mini-extra programbench) on Haskap's container daemon, or in the person's
    #   Modal account (config: swebench_modal), its options from the task.
    # Errors: ValueError for an option Haskap sets, a dataset outside the working copy, or no
    #   Modal account connected.
    def _bench(self, ctx, bench: str):
        from harness.entries import homes, install

        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        # (A benchmark's text has no task: its setting lines count wherever they stand in it.)
        text = "\n".join(sorted(text.splitlines(), key=lambda ln: not _LINE.match(ln)))
        rest, config, sets, _ = task_settings(
            text, ctx.workspace, BENCH_CONFIGS if bench == "swebench" else (bench,),
            f"{bench}.yaml")
        options = bench_options(rest, ctx.workspace, bench)
        python = _python(ctx)
        shared = HERE.parent / "_shared" / "injail"
        modal, single = config == "swebench_modal.yaml", bench == "swebench" and _single(options)
        out = (["-o", str(ctx.outputs_dir / "instance" / "trajectory.traj.json"), "-y",
                "--exit-immediately", "-l", "0"] if single
               else ["-o", str(ctx.outputs_dir)])
        argv = (str(python), "-m", "haskap_mswea_extra",
                "swebench-single" if single else bench, *options,
                "-m", model_env.litellm_model(ctx, _protocol(ctx.model)),
                # Its docker environment (Haskap's checked one under that name: shim/
                # haskap_mswea_extra.py), or its Modal one, whatever a configuration says.
                "--environment-class", "swerex_modal" if modal else "docker",
                "-c", config,
                *(() if modal else ("-c", f"environment.pull_timeout={PULL_S}")),
                *(x for s in sets for x in ("-c", s)),
                # (That configuration names a model of its own by another service's class.)
                *(("-c", "model.model_class=litellm") if modal else ()),
                "-c", f"model.model_kwargs.api_base={model_env.base_url(ctx)}",
                # Its own cost limit off (Haskap's proxy holds the run's limits).
                "-c", "agent.cost_limit=0", *out)
        cache = homes.home(ctx.entry.id) / "huggingface"
        cache.mkdir(parents=True, exist_ok=True)
        env = {**self._env(ctx, model=True), "HF_HOME": str(cache),
               "HF_HUB_DISABLE_TELEMETRY": "1", "HF_DATASETS_DISABLE_PROGRESS_BARS": "1",
               **(modal_env(ctx) if modal else {})}
        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, HERE / "shim", shared, ctx.workspace,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.outputs_dir, ctx.scratch, cache),
                          host_patterns=MODAL_HOSTS if modal else (),
                          container_daemon=not modal)

    # Returns: The launch of its inspector (mini-extra inspector) in a terminal, over the
    #   trajectories given, or those kept of the project's runs.
    # Errors: ValueError where no terminal opens, or there is no trajectory yet.
    def _inspect(self, ctx):
        from harness.entries import install

        given = ctx.inputs.get("trajectories")
        where = Path(given) if given is not None else anchored.folder(own(ctx), TRAJECTORIES)
        if not any(where.rglob("*.traj.json")):
            raise ValueError("there is no trajectory of this project to inspect yet: run mini-swe-agent "
                             "on it first, or give it .traj.json files from your Library")
        python = _python(ctx)
        env = {**self._env(ctx, model=False),
               # A real terminal.
               "TERM": "xterm-256color", "COLORTERM": "truecolor",
               # Its jless (its e and E keys) found as it looks for it.
               "PATH": jail_path(ctx.install_dir / "bin", python.parent)}
        env.pop("NO_COLOR", None)
        argv = _inspector(ctx, python, where)
        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, HERE / "shim", where, terminal.INJAIL,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.outputs_dir, ctx.scratch), container_daemon=False)

    # However its program ended: what it kept for the next run (harness.entries.contract).
    def keep(self, ctx) -> str:
        point = getattr(getattr(ctx, "entry_point", None), "id", "solve")
        if point != "inspect":
            keep_trajectories(ctx)
        if point == "terminal":
            self._history(ctx, back=True)
        return ""

    def interpret(self, ctx, returncode, outputs, problems):
        point = getattr(getattr(ctx, "entry_point", None), "id", "solve")
        if point == "inspect":
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="mini-swe-agent's inspector was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"mini-swe-agent's inspector exited with status {returncode}.")
        if point == "programbench":
            return self._program_outcome(ctx, returncode, outputs, problems)
        if point == "swebench":
            return self._bench_outcome(ctx, returncode, outputs, problems)
        # It exits 0 however it ended (a model that never called its tool, a limit): how, its
        # own trajectory says (info.exit_status).
        ended = _ended(ctx.outputs_dir / "trajectory.traj.json")
        if returncode == 0 and not problems:
            # (Each is a completed run, as its extraction specifies; only what is said differs.)
            return Outcome(status="completed", outputs=outputs, detail=(
                "mini-swe-agent finished and submitted its work." if ended == "Submitted" else
                "mini-swe-agent ended without submitting its work: "
                + WHY_ENDED.get(ended, ended or "it gave no reason") + "."))
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"mini-swe-agent exited with status {returncode}.")

    # Returns: How its ProgramBench run ended: completed with how many instances it handed a
    #   program in for (each folder's submission.tar.gz).
    def _program_outcome(self, ctx, returncode, outputs, problems):
        done = len(list(ctx.outputs_dir.glob("*/submission.tar.gz")))
        tried = len(list(ctx.outputs_dir.glob("*/*.traj.json")))
        if returncode != 0 or problems or not done:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"mini-swe-agent's benchmark exited with status {returncode}, "
                                  f"with {done} of {tried} programs handed in: its log "
                                  "(minisweagent.log) says what happened to each.")
        return Outcome(status="completed", outputs=outputs, detail=(
            f"mini-swe-agent worked on {tried} ProgramBench instance(s) and handed in {done} "
            "(submission.tar.gz, for `programbench eval`)."))

    # Returns: How its benchmark ended: completed with how many instances it gave a patch for
    #   (its preds.json), or how its one instance ended; failed when it exited otherwise.
    def _bench_outcome(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"mini-swe-agent's benchmark exited with status {returncode}.")
        preds = ctx.outputs_dir / "preds.json"
        if preds.is_file():
            try:
                got = json.loads(preds.read_text(encoding="utf-8"))
            except ValueError:
                got = {}
            patched = sum(1 for v in got.values() if isinstance(v, dict) and v.get("model_patch"))
            return Outcome(status="completed", outputs=outputs, detail=(
                f"mini-swe-agent ran {len(got)} SWE-bench instance(s) and gave a patch for "
                f"{patched} (preds.json, for SWE-bench's evaluation)."))
        ended = _ended(ctx.outputs_dir / "instance" / "trajectory.traj.json")
        return Outcome(status="completed", outputs=outputs, detail=(
            "mini-swe-agent ran the SWE-bench instance and "
            + ("submitted its patch." if ended == "Submitted" else
               "ended without submitting: " + WHY_ENDED.get(ended, ended or "it gave no reason")
               + ".")))


RUNNER = _Runner()

