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
#   Its benchmarks (the swebench entry point): mini-extra swebench (or swebench-single, for a
#   task's "-i <instance>"), each instance in its own container on Haskap's container daemon
#   (its own docker environment, every command it runs there checked first), its datasets from
#   the Hugging Face Hub (cached in its home) or the working copy, its options from the task's
#   "swebench:" lines, its predictions and trajectories the run's outputs. Its trajectories are
#   kept in its home after each run, and its inspector (the inspect entry point: mini-extra
#   inspector, its Textual terminal UI) runs in a real terminal served on the jail's loopback by
#   the pinned ttyd, opened from the run's page (Haskap's preview).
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

from adapters._shared import model_env
from adapters._shared.jail_path import jail_path
from harness.entries.contract import LaunchPlan, Outcome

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
           "environment.cwd", "agent.cost_limit")
_LINE = re.compile(r"^\s*(config|set)\s*:\s*(\S.*?)\s*$", re.IGNORECASE)


# Its benchmarks' own configurations (src/minisweagent/config/benchmarks; swebench_modal runs
# on Modal's cloud, not here), and its benchmark options a "swebench:" line may not give: its
# model, its output folder, its environment class (its docker one, checked: the run's), its
# configuration (config: and set: lines), its cost limit and its confirmations.
BENCH_CONFIGS = ("swebench", "swebench_backticks", "swebench_xml")
BENCH_REFUSED = ("-m", "--model", "--model-class", "-o", "--output", "--environment-class",
                 "-c", "--config", "-l", "--cost-limit", "-y", "--yolo", "--exit-immediately")
# Its inspector's module (mini-extra inspector).
INSPECTOR = "minisweagent.run.utilities.mini_extra"
# Its inspector's port (ttyd's own default), on the jail's loopback.
INSPECT_PORT = 7681
# Its trajectories kept across runs, in its home, for its inspector.
TRAJECTORIES = "trajectories"


# Returns: (the task without its setting lines, its configuration (a name of ``configs`` or a
#   file of ``workspace``), its "-c" overrides) from the task's first lines.
# Errors: ValueError for a configuration it has not, or an option it may not set.
def task_settings(text: str, workspace: Path, configs: tuple[str, ...] = CONFIGS,
                  default: str = "mini.yaml") -> tuple[str, str, list[str]]:
    lines, config, sets = text.strip().splitlines(), default, []
    while lines and (m := _LINE.match(lines[0])):
        key, value = m.group(1).lower(), m.group(2)
        if key == "config":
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
    return "\n".join(lines).strip(), config, sets


# Returns: Its benchmark options from the task's "swebench:" lines, in order, a --subset that
#   names a folder of the working copy given as that folder's path.
# Errors: ValueError for one Haskap sets (BENCH_REFUSED), a dataset folder outside the working
#   copy, or a line it cannot read.
def bench_options(text: str, workspace: Path) -> list[str]:
    import shlex

    out: list[str] = []
    for m in re.finditer(r"^\s*swebench\s*:\s*(.*?)\s*$", text, re.IGNORECASE | re.MULTILINE):
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"a swebench: line cannot be read: {exc}") from None
        for a in args:
            if a.split("=", 1)[0] in BENCH_REFUSED:
                raise ValueError(f"a swebench: line gives {a.split('=', 1)[0]}, which Haskap "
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


# Returns: The pinned ttyd (its installation's bin/ttyd, bin/ttyd.exe on Windows) as a program
#   the jail can run (adapters/_shared/ttyd.py).
# Errors: ValueError where it is not installed (it is pinned for Linux and Windows, where a
#   live preview runs).
def runnable_ttyd(ctx) -> Path:
    from adapters._shared import ttyd

    pinned = ctx.install_dir / "bin" / ttyd.name()
    if not pinned.is_file():
        raise ValueError("its inspector's terminal (ttyd) is pinned for Linux and Windows, "
                         "where a live preview runs")
    return ttyd.runnable(pinned, ctx.scratch / "bin" / ttyd.name())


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


# Returns: The command of its inspector over ``where`` that ttyd starts (on Windows one short
#   program written in its scratch folder: ttyd.windows_command).
def _inspector(ctx, python: Path, where: Path) -> tuple[str, ...]:
    if sys.platform != "win32":
        return (str(python), "-m", INSPECTOR, "inspector", str(where))
    from adapters._shared import ttyd

    return (str(ttyd.windows_command(ctx.scratch / "bin" / "inspector.exe", python, INSPECTOR,
                                     ("inspector", str(where)), called="mini-extra")),)


# Effect: The trajectories of a finished run (its outputs' *.traj.json) kept in its home, a
#   folder per run, for its inspector.
def keep_trajectories(ctx) -> None:
    import shutil
    import time

    entry = getattr(ctx, "entry", None)
    out = Path(ctx.outputs_dir)
    files = sorted(p for p in out.rglob("*.traj.json") if p.is_file() and not p.is_symlink())
    if entry is None or not files:
        return
    from harness.entries import homes

    dest = homes.home(entry.id) / TRAJECTORIES / (
        time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-"
        + getattr(getattr(ctx, "entry_point", None), "id", "solve"))
    for f in files:
        to = dest / f.relative_to(out)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, to)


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
        if point == "swebench":
            return self._swebench(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("mini-swe-agent needs a task")
        python = _python(ctx)
        shared = HERE.parent / "_shared" / "injail"
        trajectory = ctx.outputs_dir / "trajectory.traj.json"
        base = model_env.base_url(ctx)
        text, config, sets = task_settings(Path(task).read_text(encoding="utf-8"),
                                           ctx.workspace)
        if not text:
            raise ValueError("the task is empty")
        # (On Windows through shim/haskap_mswea_run.py: prompt_toolkit with no console there.)
        argv = (str(python), "-m", *(("haskap_mswea_run",) if sys.platform == "win32" else ()),
                "minisweagent.run.mini", "-y", "--exit-immediately",
                "-t", text,
                "-m", model_env.litellm_model(ctx, _protocol(ctx.model)),
                "--environment-class", "haskap_mswea_env.CheckedEnvironment",
                "-c", config,
                # Its own options from the task, then the run's (which no task line changes).
                *(x for s in sets for x in ("-c", s)),
                "-c", f"model.model_kwargs.api_base={base}",
                "-c", f"environment.cwd={ctx.workspace}",
                "-l", "0", "-o", str(trajectory))
        env = self._env(ctx, model=True)
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, HERE / "shim", shared,
                              *((interpreter,) if interpreter else ()),
                              *((_busybox().parent,) if sys.platform == "win32" else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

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

    # Returns: The launch of its benchmark (mini-extra swebench, or swebench-single for one
    #   instance) on Haskap's container daemon, its options from the task.
    # Errors: ValueError for an option Haskap sets, or a dataset outside the working copy.
    def _swebench(self, ctx):
        from harness.entries import homes, install

        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        rest, config, sets = task_settings(text, ctx.workspace, BENCH_CONFIGS, "swebench.yaml")
        options = bench_options(rest, ctx.workspace)
        python = _python(ctx)
        shared = HERE.parent / "_shared" / "injail"
        single = _single(options)
        out = (["-o", str(ctx.outputs_dir / "instance" / "trajectory.traj.json"), "-y",
                "--exit-immediately", "-l", "0"] if single
               else ["-o", str(ctx.outputs_dir)])
        argv = (str(python), "-m", "haskap_mswea_extra",
                "swebench-single" if single else "swebench", *options,
                "-m", model_env.litellm_model(ctx, _protocol(ctx.model)),
                # Its docker environment (Haskap's checked one under that name: shim/
                # haskap_mswea_extra.py), whatever a configuration says.
                "--environment-class", "docker",
                "-c", config, *(x for s in sets for x in ("-c", s)),
                "-c", f"model.model_kwargs.api_base={model_env.base_url(ctx)}",
                # Its own cost limit off (Haskap's proxy holds the run's limits).
                "-c", "agent.cost_limit=0", *out)
        cache = homes.home(ctx.entry.id) / "huggingface"
        cache.mkdir(parents=True, exist_ok=True)
        env = {**self._env(ctx, model=True), "HF_HOME": str(cache),
               "HF_HUB_DISABLE_TELEMETRY": "1", "HF_DATASETS_DISABLE_PROGRESS_BARS": "1"}
        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, HERE / "shim", shared, ctx.workspace,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.outputs_dir, ctx.scratch, cache))

    # Returns: The launch of its inspector (mini-extra inspector) in a terminal the pinned ttyd
    #   serves on INSPECT_PORT of the jail's loopback, over the trajectories given or kept.
    # Errors: ValueError where ttyd is not installed (a live preview runs on Linux only), or
    #   there is no trajectory yet.
    def _inspect(self, ctx):
        from harness.entries import homes, install

        ttyd = runnable_ttyd(ctx)
        given = ctx.inputs.get("trajectories")
        where = Path(given) if given is not None else homes.home(ctx.entry.id) / TRAJECTORIES
        if given is None:
            where.mkdir(parents=True, exist_ok=True)
        if not any(where.rglob("*.traj.json")):
            raise ValueError("there is no trajectory to inspect yet: run mini-swe-agent first, "
                             "or give it .traj.json files from your Library")
        python = _python(ctx)
        env = {**self._env(ctx, model=False),
               # A real terminal (ttyd gives its program TERM=xterm-256color as well).
               "TERM": "xterm-256color", "COLORTERM": "truecolor",
               # Its jless (its e and E keys) found as it looks for it.
               "PATH": jail_path(ctx.install_dir / "bin", python.parent)}
        env.pop("NO_COLOR", None)
        argv = (str(ttyd), "--interface", "127.0.0.1", "--port", str(INSPECT_PORT),
                # Its keys reach the inspector; one browser tab at a time.
                "--writable", "--max-clients", "1",
                "--client-option", "titleFixed=mini-swe-agent inspector",
                "--client-option", "disableLeaveAlert=true",
                *_inspector(ctx, python, where))
        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, HERE / "shim", where,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        point = getattr(getattr(ctx, "entry_point", None), "id", "solve")
        if point == "inspect":
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="mini-swe-agent's inspector was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"mini-swe-agent's inspector exited with status {returncode}.")
        keep_trajectories(ctx)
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

