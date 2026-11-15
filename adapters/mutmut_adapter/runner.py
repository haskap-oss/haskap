# adapters/mutmut_adapter/runner.py
# Purpose: How Haskap starts mutmut (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. mutmut changes the code it tests, so it runs in a
#   copy of the working copy in its scratch (the working copy itself stays read-only and
#   unchanged), through its own commands (shim/haskap_mutmut.py), with the project's own
#   mutmut settings (its pyproject.toml or setup.cfg: which code to mutate, which tests).
#   The project's tests run on mutmut's pinned pytest, in the entry's jail: no network, only
#   the copy and the scratch writable, every program they start checked at the kernel, and
#   the entry's memory and time limits. A project's own environment (.venv, Python 3.12) is
#   added after mutmut's packages, read-only, for its tests' dependencies.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import source_metadata
from adapters._shared.project_copy import copy_project
from harness.entries.contract import LaunchPlan, Outcome

SHIM = Path(__file__).resolve().parent / "shim"
class _Runner:

    def prepare(self, ctx):
        project = copy_project(ctx.workspace, ctx.scratch / "project")
        python = ctx.install_dir / "venv" / "bin" / "python"
        # It reads its own version from its package metadata, made here (it is not installed).
        meta = source_metadata.dist_info(ctx.scratch, "mutmut", ctx.entry.manifest.upstream.tag)
        paths = [str(SHIM), str(ctx.entry.source_dir / "src"), str(meta)]
        own = next(iter(sorted((ctx.workspace / ".venv" / "lib").glob(
            "python3.12/site-packages"))), None) if (ctx.workspace / ".venv").is_dir() else None
        if own is not None and not own.is_symlink():
            paths.append(str(own))
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {"HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "NO_COLOR": "1", "TERM": "dumb", "PYTHONPATH": ":".join(paths),
               "PYTHONDONTWRITEBYTECODE": "1", "PATH": f"{python.parent}:/usr/bin:/bin"}
        from harness.entries import install

        root = install.interpreter_root(ctx.install_dir)
        argv = [str(python), "-m", "haskap_mutmut", str(project), str(ctx.outputs_dir)]
        return LaunchPlan(argv=tuple(argv), env=env, chdir=project,
                          ro=(ctx.install_dir, ctx.workspace, ctx.entry.source_dir, SHIM,
                              *((root,) if root else ())),
                          rw=(ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            # mutmut stops when the project's tests fail before any mutant is tried; what it
            # printed is in the run's log.
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"mutmut did not finish (status {returncode}). It stops when "
                           "the project's own tests fail before any mutant is tried.")
        data = json.loads((ctx.outputs_dir / "mutation.json").read_text(encoding="utf-8"))
        score, stats = data.get("score_percent"), data.get("stats") or {}
        if score is None:
            return Outcome(status="completed", outputs=outputs,
                           detail="mutmut made no mutant to test (no code it could change).")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"Mutation score {score}%: the tests caught "
                       f"{stats.get('killed', 0) + stats.get('timeout', 0)} of the mutants; "
                       f"{stats.get('survived', 0)} survived and {stats.get('no_tests', 0)} "
                       "had no test.")


RUNNER = _Runner()
