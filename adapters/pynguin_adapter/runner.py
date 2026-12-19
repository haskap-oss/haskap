# adapters/pynguin_adapter/runner.py
# Purpose: How Haskap starts Pynguin (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. Pynguin imports and runs the code it writes tests
#   for, so it works on a copy of the working copy in its scratch, inside the entry's jail: no
#   network, every program the code starts checked at the kernel, the entry's memory and time
#   limits (its documented PYNGUIN_DANGER_AWARE acknowledgement is given because of them). Its
#   tests are put into the working copy under tests/pynguin/, a code change checked like any
#   other. The modules are the task's ("module: calc", one per line), else each module of the
#   project's own code (not its tests), at most MAX_MODULES, each searched for SECONDS (or the
#   task's "seconds: N", from 5 to 600). Its model-assisted mode (entry point
#   generate-with-model): its OpenAI client at Haskap's proxy with the grant token
#   (model_env, the manifest's models.env) and the run's model named to the shim
#   (HASKAP_PYNGUIN_MODEL), which turns on Pynguin's own model options. The project's own
#   dependencies (what it declares, or its lockfile's pins) are installed for Pynguin's Python
#   first (adapters/_shared/project_deps.py: confined, registries only, kept in its home), so
#   the modules it imports find them. A task's "pynguin:" lines give its other options
#   (--algorithm MOSA, --assertion-generation, --create-coverage-report True,
#   --type-inference-strategy...), except what Haskap sets for the run.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from adapters._shared import model_env, project_deps, scanner, source_metadata
from adapters._shared.jail_path import jail_path
from adapters._shared.project_copy import copy_project
from harness.entries.contract import LaunchPlan, Outcome

SHIM = Path(__file__).resolve().parent / "shim"
MAX_MODULES = 10
SECONDS = 60
# The entry point whose search the run's model assists.
WITH_MODEL = "generate-with-model"
NOT_CODE = {"tests", "test", "docs", "build", "dist", "scripts", "examples"}
# Its options a "pynguin:" line may not give: what Haskap sets for the run (the project, the
# module, where its tests and reports go, the model and its key and address).
REFUSED = ("--project-path", "--project_path", "--module-name", "--module_name",
           "--output-path", "--output_path", "--report-dir", "--report_dir", "--model_name",
           "--model-name", "--api_key", "--api-key", "--llm_url", "--llm-url",
           "--log-file", "--log_file", "--no-rich", "--no_rich")


# Returns: The modules the task names ("module: pkg.mod"), all of them (the person chose them,
#   so none is dropped; the run's time per module and the entry point's timeout bound the work),
#   else those of the project's own code in ``project``: each .py file outside its tests (no
#   test_*, conftest or setup), under src/ when it has one, at most MAX_MODULES.
# Errors: ValueError for a named module that is not a plain module name.
def modules(ctx, project: Path) -> list[str]:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    named = re.findall(r"^\s*module:\s*(\S+)\s*$", text, re.MULTILINE)
    for m in named:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*", m):
            raise ValueError(f"{m!r} is not a module name")
    if named:
        return named
    root = project / "src" if (project / "src").is_dir() else project
    found = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if (NOT_CODE.intersection(rel.parts[:-1]) or p.name.startswith("test_")
                or p.name in ("conftest.py", "setup.py", "__main__.py")
                or any(part.startswith(".") for part in rel.parts)):
            continue
        name = ".".join(rel.with_suffix("").parts).removesuffix(".__init__")
        if name and name != "__init__":
            found.append(name)
    return found[:MAX_MODULES]


# Returns: The seconds each module is searched for: the task's "seconds: N" (5 to 600), else
#   SECONDS.
def seconds(ctx) -> int:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*seconds:\s*(\d+)\s*$", text, re.MULTILINE)
    return min(600, max(5, int(m.group(1)))) if m else SECONDS


class _Runner:

    def prepare(self, ctx):
        from harness.entries import install

        project = copy_project(ctx.workspace, ctx.scratch / "project")
        names = modules(ctx, project)
        if not names:
            raise ValueError("it found no Python module to write tests for")
        python = install.venv_python(ctx.install_dir / "venv")
        options = scanner.task_options(ctx, "pynguin", REFUSED)
        # The project's own dependencies, for Pynguin's Python (its modules import them).
        deps = project_deps.install(ctx, python, project)
        if deps.note:
            (ctx.outputs_dir / "project-deps.txt").write_text(deps.note + "\n",
                                                               encoding="utf-8")
        meta = source_metadata.dist_info(ctx.scratch, "pynguin", ctx.entry.manifest.upstream.tag)
        code = project / "src" if (project / "src").is_dir() else project
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {"HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "NO_COLOR": "1", "TERM": "dumb", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": os.pathsep.join([str(SHIM), str(ctx.entry.source_dir / "src"),
                                              str(meta), str(code)]),
               "PATH": jail_path(python.parent), "PYNGUIN_DANGER_AWARE": "1",
               "HASKAP_PYNGUIN_OPTIONS": json.dumps(options)}
        env.update(project_deps.env(deps, env["PYTHONPATH"]))
        if ctx.entry_point.id == WITH_MODEL:
            if not ctx.proxy_token:
                raise ValueError("its model-assisted mode needs the run's model")
            env.update(model_env.for_manifest(ctx))
            env["HASKAP_PYNGUIN_MODEL"] = ctx.model.split("/", 1)[-1]
        root = install.interpreter_root(ctx.install_dir)
        argv = [str(python), "-m", "haskap_pynguin", str(code), str(ctx.workspace),
                str(ctx.outputs_dir), str(seconds(ctx)), *names]
        return LaunchPlan(argv=tuple(argv), env=env, chdir=project,
                          ro=(ctx.install_dir, ctx.entry.source_dir, SHIM,
                              *((root,) if root else ()), *project_deps.ro(deps)),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        try:
            data = json.loads((ctx.outputs_dir / "pynguin.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        made, missed = data.get("modules") or [], data.get("not_generated") or {}
        if returncode != 0 or problems or not made:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="Pynguin wrote no tests"
                           + (f" ({'; '.join(f'{m}: {w[0]}' for m, w in missed.items())})"
                              if missed else f" (status {returncode})."))
        cov = [f"{r['module']} {round(r['coverage'] * 100)}%" for r in made
               if isinstance(r.get("coverage"), (int, float))]
        return Outcome(status="completed", outputs=outputs,
                       detail=f"Pynguin wrote tests for {len(made)} module"
                       + ("s" if len(made) != 1 else "") + " in tests/pynguin/"
                       + (f" (branch coverage {', '.join(cov)})" if cov else "")
                       + (f"; none for {', '.join(missed)}" if missed else "") + ".")


RUNNER = _Runner()
