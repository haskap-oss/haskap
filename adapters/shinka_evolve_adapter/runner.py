# adapters/shinka_evolve_adapter/runner.py
# Purpose: How Haskap starts ShinkaEvolve (SakanaAI/ShinkaEvolve, unmodified, its documented
#   `shinka_run` command run from the pinned source on its pinned installation by
#   shim/haskap_shinka_run.py) and reads how it ended. Everything is set through its
#   documented options: the task folder is the ``program`` input, else the workspace, which
#   holds the person's evaluate.py and initial program (its task contract), copied into the
#   run's scratch; its models are the run's, as their own "local/<model>@<url>"
#   OpenAI-compatible connections at Haskap's proxy with the run's grant token
#   (LOCAL_OPENAI_API_KEY) — the run's one model, or (a task's "models:" line) an ensemble it
#   evolves with, a bandit selecting among them ("bandit:"), every model other than the run's
#   own registered in the run's grant role models so the connection serves and bounds each; its
#   optional Weights & Biases logging on the person's own W&B account, once they connect it
#   (harness.entries.accounts, WANDB_API_KEY), off otherwise; its embeddings (its novelty
#   search) at the proxy's embeddings
#   route the same way; its meta recommendations on; its concurrency its own (several
#   proposals and evaluations at a time, as many as it scales to this computer; a task's
#   "evaluation_jobs: N", "proposal_jobs: N", "db_workers: N" lines, or its configuration
#   file's runner keys, set them); its prices from its own bundled table
#   (SHINKA_PRICING_MODE=offline: it fetches none), its own cap evo.max_api_costs set; the
#   generations as the task asks (its first lines may give "generations: N",
#   "max_cost: X" or "max_cost: none", as upstream has it). Its meta recommendations, novelty judge
#   and prompt evolution each on models of their own ("meta_models:", "novelty_models:",
#   "prompt_models:"), its embeddings' model or none ("embedding:"), its extra log ("debug: on").
#   Its own figures of the evolution (shinka.plots) are drawn at the end. Haskap's own spending limit and request bound hold whatever it counts.
#   Its best program is put into the workspace as evolved.<ext>, its score in best.json.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env, project_copy, project_home
from adapters.shinka_evolve_adapter import kept_by_project
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_shinka_run.py"
_SETTING = re.compile(r"^\s*(generations|max_cost)\s*:\s*([0-9.]+|none)\s*$", re.IGNORECASE)
# Its own settings a "set:" line may give (shinka_run's --set evo.*/db.*/job.*), and its
# configuration file a "config:" line names in the task folder; its models, costs and
# embeddings are the run's.
_SET = re.compile(r"^\s*set\s*:\s*((?:evo|db|job)\.[A-Za-z_.]+=.*?)\s*$", re.IGNORECASE)
_CONFIG = re.compile(r"^\s*config\s*:\s*([A-Za-z0-9_./-]+\.ya?ml)\s*$", re.IGNORECASE)
# ("resume:" its last run, or the one of that name, as its viewer lists them.)
_RESUME = re.compile(r"^\s*resume\s*:\s*(on|off|yes|no|true|false|\d{8}-\d{6})\s*$",
                     re.IGNORECASE)
_DEBUG = re.compile(r"^\s*debug\s*:\s*(on|off|yes|no|true|false)\s*$", re.IGNORECASE)
# The model its novelty search embeds programs with (Haskap's proxy answers it: harness.runtime
# .embeddings), or "off" for none, which turns that search off.
_EMBEDDING = re.compile(r"^\s*embedding\s*:\s*([A-Za-z0-9._/-]+)\s*$", re.IGNORECASE)
EMBEDDING = "text-embedding-3-small"
# Its concurrency (shinka_run's --max-evaluation-jobs, --max-proposal-jobs, --max-db-workers):
# without a line, its own defaults (4, 6 and 2, which it scales down to the computer's cores and
# memory) or its configuration file's runner keys, as upstream runs it.
_JOBS = re.compile(r"^\s*(evaluation_jobs|proposal_jobs|db_workers)\s*:\s*([0-9]+)\s*$",
                   re.IGNORECASE)
# The ensemble of models its evolution draws from (a "models:" line naming several, comma- or
# space-separated), and the bandit that selects among them generation by generation (a "bandit:"
# line). Each model is one the run's own connection serves, never an external key: every model
# other than the run's own is registered in the run's grant role models, which run.py checks the
# connection serves, the run's spending limit and request bound still holding (shinka_run's
# evo.llm_models and evo.llm_dynamic_selection). Without a "models:" line its one model is the
# run's, as before.
# "meta_models:", "novelty_models:" and "prompt_models:" name those of its meta recommendations, its
# novelty judge and its prompt evolution (evo.meta_llm_models...), else the ensemble too.
_MODELS = re.compile(r"^\s*(models|meta_models|novelty_models|prompt_models)\s*:\s*(.+?)\s*$",
                     re.IGNORECASE)
_BANDIT = re.compile(r"^\s*bandit\s*:\s*([A-Za-z0-9_]+)\s*$", re.IGNORECASE)
# ShinkaEvolve's own selection strategies (shinka.core.async_runner: its llm_dynamic_selection,
# default ucb), and "off" for none (it then picks uniformly at random among the ensemble).
BANDITS = ("ucb", "ucb1", "thompson", "fixed", "off")
# Its results kept across runs (each run's folder: its programs database, generations, best),
# in its home, one folder per task folder; its viewer's port (shinka_visualize's own default).
RESULTS = "results"
VIEW_PORT = 8000
# The hosts ShinkaEvolve's W&B run is uploaded to, reached only when the person connected the
# account (its own host patterns, allowed for that run alone; harness.entries.way_out
# .ACCOUNT_PATTERNS["wandb"], set on LaunchPlan.host_patterns): W&B's API, and the storage its
# API has the client send files to (the final table of programs). Off otherwise, so a run
# without the account reaches nothing but its model.
WANDB_HOSTS = ("api.forge.coreweave.com", "storage.googleapis.com")


# Returns: The environment of W&B logging with the person's ``saved`` account: their key (and
#   entity), through the run's one way out, the jail's only route to WANDB_HOSTS (the model
#   proxy, on loopback, not), and the client's own error reports to its maker off.
def wandb_env(ctx, saved: dict[str, str]) -> dict[str, str]:
    way = f"http://127.0.0.1:{ctx.proxy_port}"
    return {"WANDB_API_KEY": saved["WANDB_API_KEY"], "WANDB_MODE": "online",
            "WANDB_ERROR_REPORTING": "false",
            **({"WANDB_ENTITY": saved["WANDB_ENTITY"]} if saved.get("WANDB_ENTITY") else {}),
            "HTTPS_PROXY": way, "https_proxy": way,
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}


# Returns: The folder the project's runs of task folder ``folder`` keep their results in, in its home: one for each place a
#   task folder has in the project, whatever working copy it is in now.
def results_of(ctx, folder: Path) -> Path:
    import hashlib

    root, rel = project_copy.place(folder, ctx.workspace)
    # (One that is not in the project, a folder another step made, by its name.)
    where = rel if root == ctx.workspace.resolve() else f"/{folder.name}"
    key = hashlib.sha256(where.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return project_home.folder(ctx, f"{kept_by_project.RUNS}/{key}")


REFUSED_SETS = ("evo.llm_models", "evo.meta_llm_models", "evo.novelty_llm_models",
                "evo.prompt_llm_models", "evo.embedding_model", "evo.max_api_costs",
                "evo.task_sys_msg", "evo.init_program_path", "evo.results_dir",
                "job.eval_program_path")
# Only a floor: the run's own spending limit and request bound (Haskap's controls) hold the
# ceiling, so an evolution can run as many generations as the task asks for, as upstream allows.
BOUNDS = {"generations": (1, None), "max_cost": (0.01, None)}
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
    settings.setdefault("models", [])
    settings.setdefault("bandit", "")
    settings.setdefault("embedding", EMBEDDING)
    settings.setdefault("debug", False)
    while rows and (not rows[0].strip() or any(p.match(rows[0]) for p in (
            _SETTING, _SET, _CONFIG, _RESUME, _JOBS, _MODELS, _BANDIT, _EMBEDDING, _DEBUG))):
        row = rows.pop(0)
        if _MODELS.match(row):
            which, said = _MODELS.match(row).groups()
            names = [m for m in re.split(r"[,\s]+", said) if m]
            if not names:
                raise ValueError(f"{which.lower()}: name at least one model")
            settings[which.lower()] = list(dict.fromkeys(names))
            continue
        if _EMBEDDING.match(row):
            value = _EMBEDDING.match(row).group(1)
            settings["embedding"] = "" if value.lower() in ("off", "no", "none") else value
            continue
        if _DEBUG.match(row):
            settings["debug"] = _DEBUG.match(row).group(1).lower() in ("on", "yes", "true")
            continue
        if _BANDIT.match(row):
            value = _BANDIT.match(row).group(1).lower()
            if value not in BANDITS:
                raise ValueError(f"bandit: must be one of {', '.join(BANDITS)}")
            settings["bandit"] = value
            continue
        if _JOBS.match(row):
            name, value = _JOBS.match(row).group(1).lower(), int(_JOBS.match(row).group(2))
            if value < 1:
                raise ValueError(f"{name}: must be at least 1")
            settings["jobs"][name] = value
            continue
        if _RESUME.match(row):
            value = _RESUME.match(row).group(1).lower()
            settings["resume"] = value if value[0].isdigit() else value in ("on", "yes", "true")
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
            name = m.group(1).lower()
            if m.group(2).lower() == "none":
                if name == "generations":
                    raise ValueError("generations: is a number")
                settings[name] = None
                continue
            value = float(m.group(2))
            low, high = BOUNDS[name]
            if value < low or (high is not None and value > high):
                raise ValueError(f"{name}: must be at least {low:g}"
                                 + (f" and at most {high:g}" if high is not None else ""))
            settings[name] = int(value) if name == "generations" else value
    desc = "\n".join(rows).strip()
    if not desc:
        raise ValueError("the task does not say what to improve")
    return desc, settings


# Returns: (the ensemble its evolution draws from, each as its own "local/<model>@<url>"
#   OpenAI-compatible connection at Haskap's proxy; the run's grant role models). Without a
#   "models:" line the ensemble is the run's one model (as before). Every model named other than
#   the run's own is registered in the role models, each itself ({model: model}), so run.py checks
#   the run's connection serves it and the proxy forwards a request naming it to that model on the
#   run's connection, the run's spending limit and request bound still holding. All of them are the
#   run's own connection, never an external key. ``of``: whose models: the ensemble's, or a line's
#   of its other models ("meta_models"...), [] without one (they are the ensemble's then).
def ensemble(ctx, settings: dict, of: str = "models") -> tuple[list[str], dict[str, str]]:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    names = settings.get(of) or ([bare] if of == "models" else [])
    url = model_env.base_url(ctx)
    return [f"local/{m}@{url}" for m in names], {m: m for m in names if m != bare}


# Returns: The task folder (the ``program`` input, else the workspace), checked to hold
#   ShinkaEvolve's contract: evaluate.py and an initial program.
# Errors: ValueError when it does not.
def task_dir(ctx) -> Path:
    given = ctx.inputs.get("program")
    folder = Path(given) if given is not None else ctx.workspace
    if not (folder / "evaluate.py").is_file():
        raise ValueError(f"{folder} holds no evaluate.py: ShinkaEvolve scores each program "
                         "with your evaluator")
    from adapters.shinka_evolve_adapter.shim import haskap_shinka_run

    if haskap_shinka_run.initial_of(folder) is None:
        raise ValueError(f"{folder} holds no initial program (initial.py, ...)")
    return folder


# The runs now going on, by their private folders, that go on from scores of another state of the task folder, and what is said.
_SEVERAL: set[str] = set()
OTHER = ("It went on from an earlier run, and the task folder has changed since: a score from that run is of your evaluator "
         "as it was then.")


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
        kept, again = results_of(ctx, folder), settings.get("resume")
        runs = project_home.turns(kept)
        if again and not runs:
            raise ValueError("resume: on, but ShinkaEvolve has no earlier run of this task to "
                             "resume")
        if isinstance(again, str) and again not in runs:
            raise ValueError(f"resume: ShinkaEvolve has no run {again} of this task; it has "
                             + ", ".join(runs[-5:]))
        # (Every run of the project's stays, for its viewer.)
        results = project_home.last(ctx, kept, name=again if isinstance(again, str) else "") if again \
            else project_home.new(ctx, kept)
        alike = kept_by_project.scored(kept, results.name, kept_by_project.state(folder, ctx.workspace), bool(again))
        if not alike:
            _SEVERAL.add(str(ctx.scratch))
        # The ensemble its evolution draws from (the run's one model without a "models:" line) and
        # the models it adds to the run's grant beyond the run's own, each itself on the run's
        # connection; the bandit that selects among them (its own default without a "bandit:" line).
        models, roles = ensemble(ctx, settings)
        others = []
        for of in ("meta", "novelty", "prompt"):
            its, more = ensemble(ctx, settings, f"{of}_models")
            others += [f"--{of}={m}" for m in its]
            roles.update(more)
        # Its optional Weights & Biases logging, only once the person has connected their W&B
        # account (its key given to the run's environment, never logged; the run logs its
        # generations, scores and best programs to their W&B account).
        from harness.entries import accounts, install

        saved = accounts.env_for(ctx.entry.manifest)
        wandb_key = saved.get("WANDB_API_KEY", "")
        python = install.venv_python(ctx.install_dir / "venv")
        argv = (str(python), "-I", str(SHIM), "--python", str(python),
                "--source", str(ctx.entry.source_dir), "--task-text", str(given),
                "--task-dir", str(folder), "--work", str(ctx.scratch / "shinka"),
                "--workspace", str(ctx.workspace), "--out", str(ctx.outputs_dir),
                "--results", str(results), *(() if alike else ("--scored-before", OTHER)),
                "--model", f"local/{bare}@{model_env.base_url(ctx)}",
                *(f"--ensemble={m}" for m in models),
                *others,
                *(("--bandit", settings["bandit"]) if settings.get("bandit") else ()),
                *(() if settings["embedding"] == EMBEDDING else
                  ("--embedding", settings["embedding"] or "none")),
                *(("--debug",) if settings["debug"] else ()),
                "--generations", str(settings["generations"]),
                "--max-cost", ("none" if settings["max_cost"] is None
                               else f"{settings['max_cost']:g}"),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120)),
                *(("--wandb",) if wandb_key else ()),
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
            # among them: Haskap's grant guard in its process (grant_env.GRANT_RUN). The person's
            # W&B key is kept from them the same way.
            **grant_env.kept("LOCAL_OPENAI_API_KEY", *(("WANDB_API_KEY",) if wandb_key else ())),
            "SHINKA_PRICING_MODE": "offline", "DO_NOT_TRACK": "1",
            # W&B off unless the person connected the account; on it, their key (and entity), so
            # ShinkaEvolve logs to their own W&B account (harness.entries.accounts.env_for).
            **(wandb_env(ctx, saved) if wandb_key else {"WANDB_MODE": "disabled"}),
        }
        if sys.platform == "win32":
            # Its log and its evaluations' logs are UTF-8 (its rich output), not the code page
            # Windows would give a file.
            env["PYTHONUTF8"] = "1"
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", grant_env.SHARED,
              *((folder,) if folder != ctx.workspace else ())]
        interpreter = install.interpreter_root(ctx.install_dir)
        if interpreter:
            ro.append(interpreter)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, results),
                          role_models=roles,
                          host_patterns=WANDB_HOSTS if wandb_key else ())

    # Returns: The launch of its own viewer (shinka_visualize) on every run it kept for the task
    #   folder (or for every one of the project), on VIEW_PORT, opened by the person from the run's page.
    def _view(self, ctx):
        from harness.entries import install

        try:
            root = results_of(ctx, task_dir(ctx))
        except ValueError:
            root = project_home.folder(ctx, kept_by_project.RUNS)
        python = install.venv_python(ctx.install_dir / "venv")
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
                                  "evaluator (in evolved.*)."
                                  + (f" {OTHER}" if str(ctx.scratch) in _SEVERAL else ""))
        why = ("no program it tried was correct by your evaluator"
               if returncode == NOT_CORRECT else f"it exited with status {returncode}")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"ShinkaEvolve: {why}.")

    def ended(self, ctx):
        _SEVERAL.discard(str(ctx.scratch))
        project_home.ended(ctx)


RUNNER = _Runner()

# What its Setup shows of what it keeps, by project.
_SHOWN = project_home.Shown(kept_by_project.RUNS, RESULTS)
home_listing, home_items, home_item_text, home_forget = _SHOWN.listing, _SHOWN.items, _SHOWN.text, _SHOWN.forget
