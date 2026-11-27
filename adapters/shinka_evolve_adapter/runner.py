# adapters/shinka_evolve_adapter/runner.py
# Purpose: How Haskap starts ShinkaEvolve (SakanaAI/ShinkaEvolve, unmodified, its documented
#   `shinka_run` command run from the pinned source on its pinned installation by
#   shim/haskap_shinka_run.py) and reads how it ended. Everything is set through its
#   documented options: the task folder is the ``program`` input, else the workspace, which
#   holds the person's evaluate.py and initial program (its task contract), copied into the
#   run's scratch; its one model is the run's, as its own "local/<model>@<url>"
#   OpenAI-compatible connection at Haskap's proxy with the run's grant token
#   (LOCAL_OPENAI_API_KEY); its embeddings (its novelty search) at the proxy's embeddings
#   route the same way; its meta recommendations on; its concurrency its own (several
#   proposals and evaluations at a time, as many as it scales to this computer; a task's
#   "evaluation_jobs: N", "proposal_jobs: N", "db_workers: N" lines, or its configuration
#   file's runner keys, set them); its prices from its own bundled table
#   (SHINKA_PRICING_MODE=offline: it fetches none), its own cap evo.max_api_costs set; the
#   generations bounded (a task's first lines may give fewer: "generations: N",
#   "max_cost: X"). Haskap's own spending limit and request bound hold whatever it counts.
#   Its best program is put into the workspace as evolved.<ext>, its score in best.json.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import grant_env, model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_shinka_run.py"
_SETTING = re.compile(r"^\s*(generations|max_cost)\s*:\s*([0-9.]+)\s*$", re.IGNORECASE)
# Its own settings a "set:" line may give (shinka_run's --set evo.*/db.*/job.*), and its
# configuration file a "config:" line names in the task folder; its models, costs and
# embeddings are the run's.
_SET = re.compile(r"^\s*set\s*:\s*((?:evo|db|job)\.[A-Za-z_.]+=.*?)\s*$", re.IGNORECASE)
_CONFIG = re.compile(r"^\s*config\s*:\s*([A-Za-z0-9_./-]+\.ya?ml)\s*$", re.IGNORECASE)
_RESUME = re.compile(r"^\s*resume\s*:\s*(on|off|yes|no|true|false)\s*$", re.IGNORECASE)
# Its concurrency (shinka_run's --max-evaluation-jobs, --max-proposal-jobs, --max-db-workers):
# without a line, its own defaults (4, 6 and 2, which it scales down to the computer's cores and
# memory) or its configuration file's runner keys, as upstream runs it.
_JOBS = re.compile(r"^\s*(evaluation_jobs|proposal_jobs|db_workers)\s*:\s*([0-9]+)\s*$",
                   re.IGNORECASE)
JOBS_BOUNDS = (1, 64)
# Its results kept across runs (each run's folder: its programs database, generations, best),
# in its home, one folder per task folder; its viewer's port (shinka_visualize's own default).
RESULTS = "results"
VIEW_PORT = 8000


# Returns: The folder its runs of task folder ``folder`` keep their results in, in its home.
def results_of(ctx, folder: Path) -> Path:
    import hashlib
    import os

    from harness.entries import homes

    key = hashlib.sha256(os.path.realpath(folder).encode()).hexdigest()[:16]
    return homes.home(ctx.entry.id) / RESULTS / key
REFUSED_SETS = ("evo.llm_models", "evo.meta_llm_models", "evo.novelty_llm_models",
                "evo.prompt_llm_models", "evo.embedding_model", "evo.max_api_costs",
                "evo.task_sys_msg", "evo.init_program_path", "evo.results_dir",
                "job.eval_program_path", "job.extra_cmd_args")
BOUNDS = {"generations": (1, 100), "max_cost": (0.01, 50.0)}
DEFAULTS = {"generations": 10, "max_cost": 1.0}
NOT_CORRECT = 2


# Returns: (the task's description, its settings) from leading ``generations:`` and
#   ``max_cost:`` lines, then the description.
# Errors: ValueError for no description or a setting out of its bounds.
def parse_task(text: str) -> tuple[str, dict]:
    rows = text.replace("\r\n", "\n").split("\n")
    settings = dict(DEFAULTS)
    settings.setdefault("set", [])
    settings.setdefault("config", "")
    settings.setdefault("resume", False)
    settings.setdefault("jobs", {})
    while rows and (not rows[0].strip() or _SETTING.match(rows[0]) or _SET.match(rows[0])
                    or _CONFIG.match(rows[0]) or _RESUME.match(rows[0])
                    or _JOBS.match(rows[0])):
        row = rows.pop(0)
        if _JOBS.match(row):
            name, value = _JOBS.match(row).group(1).lower(), int(_JOBS.match(row).group(2))
            low, high = JOBS_BOUNDS
            if not low <= value <= high:
                raise ValueError(f"{name}: must be from {low} to {high}")
            settings["jobs"][name] = value
            continue
        if _RESUME.match(row):
            settings["resume"] = _RESUME.match(row).group(1).lower() in ("on", "yes", "true")
            continue
        if _SET.match(row):
            value = _SET.match(row).group(1)
            if value.split("=", 1)[0] in REFUSED_SETS:
                raise ValueError(f"{value.split('=', 1)[0]} is the run's")
            settings["set"].append(value)
            continue
        if _CONFIG.match(row):
            settings["config"] = _CONFIG.match(row).group(1)
            continue
        m = _SETTING.match(row)
        if m:
            name, value = m.group(1).lower(), float(m.group(2))
            low, high = BOUNDS[name]
            if not low <= value <= high:
                raise ValueError(f"{name}: must be from {low:g} to {high:g}")
            settings[name] = int(value) if name == "generations" else value
    desc = "\n".join(rows).strip()
    if not desc:
        raise ValueError("the task does not say what to improve")
    return desc, settings


# Returns: The task folder (the ``program`` input, else the workspace), checked to hold
#   ShinkaEvolve's contract: evaluate.py and an initial program.
# Errors: ValueError when it does not.
def task_dir(ctx) -> Path:
    given = ctx.inputs.get("program")
    folder = Path(given) if given is not None else ctx.workspace
    if not (folder / "evaluate.py").is_file():
        raise ValueError(f"{folder} holds no evaluate.py: ShinkaEvolve scores each program "
                         "with your evaluator")
    if not any((folder / f"initial{e}").is_file() for e in (".py", ".jl", ".go", ".rs",
                                                             ".cpp", ".json")):
        raise ValueError(f"{folder} holds no initial program (initial.py, ...)")
    return folder


class _Runner:

    # Returns: The launch of ShinkaEvolve's command over the task folder.
    # Errors: ValueError without a task, a task folder, or a model.
    def prepare(self, ctx):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "view":
            return self._view(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("ShinkaEvolve needs a task: what to improve, and how")
        desc, settings = parse_task(Path(task).read_text(encoding="utf-8"))
        folder = task_dir(ctx)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        if not bare:
            raise ValueError("ShinkaEvolve needs a model")
        given = ctx.scratch / "task.md"
        given.write_text(desc + "\n", encoding="utf-8")
        # Its results, kept in its home: a new folder for this run, or ("resume: on") its last
        # run's, which it resumes from its own database, as it does given the same folder.
        import time

        kept = results_of(ctx, folder)
        kept.mkdir(parents=True, exist_ok=True)
        runs = sorted(p for p in kept.iterdir() if p.is_dir())
        if settings.get("resume") and not runs:
            raise ValueError("resume: on, but ShinkaEvolve has no earlier run of this task to "
                             "resume")
        results = runs[-1] if settings.get("resume") else \
            kept / time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = (str(python), "-I", str(SHIM), "--python", str(python),
                "--source", str(ctx.entry.source_dir), "--task-text", str(given),
                "--task-dir", str(folder), "--work", str(ctx.scratch / "shinka"),
                "--workspace", str(ctx.workspace), "--out", str(ctx.outputs_dir),
                "--results", str(results),
                "--model", f"local/{bare}@{model_env.base_url(ctx)}",
                "--generations", str(settings["generations"]),
                "--max-cost", f"{settings['max_cost']:g}",
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120)),
                *(f"--set={x}" for x in settings.get("set", [])),
                *(f"--jobs={k}={v}" for k, v in settings.get("jobs", {}).items()),
                *(("--config", settings["config"]) if settings.get("config") else ()))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
            # Its local OpenAI-compatible connection's key: the grant token, never a key.
            "LOCAL_OPENAI_API_KEY": ctx.proxy_token,
            # Kept from every program it runs, the evaluations of the programs its model writes
            # among them: Haskap's grant guard in its process (grant_env.GRANT_RUN).
            **grant_env.kept("LOCAL_OPENAI_API_KEY"),
            "SHINKA_PRICING_MODE": "offline", "WANDB_MODE": "disabled", "DO_NOT_TRACK": "1",
        }
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", grant_env.SHARED,
              *((folder,) if folder != ctx.workspace else ())]
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        if interpreter:
            ro.append(interpreter)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, kept))

    # Returns: The launch of its own viewer (shinka_visualize) on every run it kept for the task
    #   folder (or every task's), on VIEW_PORT, opened by the person from the run's page.
    def _view(self, ctx):
        from harness.entries import homes, install

        try:
            root = results_of(ctx, task_dir(ctx))
        except ValueError:
            root = homes.home(ctx.entry.id) / RESULTS
        root.mkdir(parents=True, exist_ok=True)
        python = ctx.install_dir / "venv" / "bin" / "python"
        interpreter = install.interpreter_root(ctx.install_dir)
        env = {"HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
               "PYTHONPATH": str(ctx.entry.source_dir), "DO_NOT_TRACK": "1"}
        return LaunchPlan(argv=(str(python), "-m", "shinka.webui.visualization", str(root),
                                "--port", str(VIEW_PORT)), env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, ctx.entry.source_dir, root,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it kept a best program (the detail names its score); failed
    #   otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "view":
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="ShinkaEvolve's viewer was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"ShinkaEvolve's viewer exited with status {returncode}.")
        if returncode == 0 and not problems:
            import json

            best = next((o for o in outputs if o.name == "best"), None)
            score = json.loads(best.path.read_text()).get("combined_score") if best else None
            return Outcome(status="completed", outputs=outputs,
                           detail=f"ShinkaEvolve's best program scored {score} on your "
                                  "evaluator (in evolved.*).")
        why = ("no program it tried was correct by your evaluator"
               if returncode == NOT_CORRECT else f"it exited with status {returncode}")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"ShinkaEvolve: {why}.")


RUNNER = _Runner()
