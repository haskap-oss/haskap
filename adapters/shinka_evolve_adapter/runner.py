# adapters/shinka_evolve_adapter/runner.py
# Purpose: How Haskap starts ShinkaEvolve (SakanaAI/ShinkaEvolve, unmodified, its documented
#   `shinka_run` command run from the pinned source on its pinned installation by
#   shim/haskap_shinka_run.py) and reads how it ended. Everything is set through its
#   documented options: the task folder is the ``program`` input, else the workspace, which
#   holds the person's evaluate.py and initial program (its task contract), copied into the
#   run's scratch; its one model is the run's, as its own "local/<model>@<url>"
#   OpenAI-compatible connection at Haskap's proxy with the run's grant token
#   (LOCAL_OPENAI_API_KEY); no embeddings (so no novelty search), no meta recommendations,
#   one proposal and one evaluation at a time; its prices from its own bundled table
#   (SHINKA_PRICING_MODE=offline: it fetches none), its own cap evo.max_api_costs set; the
#   generations bounded (a task's first lines may give fewer: "generations: N",
#   "max_cost: X"). Haskap's own spending limit and request bound hold whatever it counts.
#   "evaluator: <entry>" (harness.entries.evaluators: zipline-reloaded) runs the person's
#   evaluator on that entry's pinned Python (ShinkaEvolve's job.python_executable), its
#   installation bound read-only: a backtest's score, re-measured the same way by Haskap.
#   Its best program is put into the workspace as evolved.<ext>, its score in best.json.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_shinka_run.py"
_SETTING = re.compile(r"^\s*(generations|max_cost)\s*:\s*([0-9.]+)\s*$", re.IGNORECASE)
_EVALUATOR = re.compile(r"^\s*evaluator\s*:\s*([a-z0-9][a-z0-9-]{0,62})\s*$", re.IGNORECASE)
BOUNDS = {"generations": (1, 100), "max_cost": (0.01, 50.0)}
DEFAULTS = {"generations": 10, "max_cost": 1.0}
NOT_CORRECT = 2


# Returns: (the task's description, its settings) from leading ``generations:``,
#   ``max_cost:`` and ``evaluator:`` lines (the last only when given), then the description.
# Errors: ValueError for no description, a setting out of its bounds, or an evaluator entry
#   that offers no Python.
def parse_task(text: str) -> tuple[str, dict]:
    from harness.entries import evaluators

    rows = text.replace("\r\n", "\n").split("\n")
    settings = dict(DEFAULTS)
    while rows and (not rows[0].strip() or _SETTING.match(rows[0])
                    or _EVALUATOR.match(rows[0])):
        row = rows.pop(0)
        named = _EVALUATOR.match(row)
        if named:
            name = named.group(1).lower()
            if name not in evaluators.PYTHONS:
                raise ValueError(f"evaluator: {name} offers no Python for your evaluator "
                                 f"(one of: {', '.join(sorted(evaluators.PYTHONS))})")
            settings["evaluator"] = name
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
        python = ctx.install_dir / "venv" / "bin" / "python"
        extra_ro: list[Path] = []
        eval_python: tuple[str, ...] = ()
        if settings.get("evaluator"):
            from harness.entries import evaluators, install

            home, program = evaluators.installation(settings["evaluator"])
            extra_ro.append(home)
            if (root := install.interpreter_root(home)) is not None:
                extra_ro.append(root)
            eval_python = ("--eval-python", str(program))
        argv = (str(python), "-I", str(SHIM), "--python", str(python), *eval_python,
                "--source", str(ctx.entry.source_dir), "--task-text", str(given),
                "--task-dir", str(folder), "--work", str(ctx.scratch / "shinka"),
                "--workspace", str(ctx.workspace), "--out", str(ctx.outputs_dir),
                "--model", f"local/{bare}@{model_env.base_url(ctx)}",
                "--generations", str(settings["generations"]),
                "--max-cost", f"{settings['max_cost']:g}",
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120)))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
            # Its local OpenAI-compatible connection's key: the grant token, never a key.
            "LOCAL_OPENAI_API_KEY": ctx.proxy_token,
            "SHINKA_PRICING_MODE": "offline", "WANDB_MODE": "disabled", "DO_NOT_TRACK": "1",
        }
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", *extra_ro,
              *((folder,) if folder != ctx.workspace else ())]
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        if interpreter:
            ro.append(interpreter)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it kept a best program (the detail names its score); failed
    #   otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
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
