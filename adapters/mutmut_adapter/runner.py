# adapters/mutmut_adapter/runner.py
# Purpose: How Haskap starts mutmut (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. mutmut changes the code it tests, so it runs in a
#   copy of the working copy in its scratch (the working copy itself stays read-only and
#   unchanged), through its own commands (shim/haskap_mutmut.py), with the project's own
#   mutmut settings (its pyproject.toml or setup.cfg: which code to mutate, which tests).
#   The project's tests run on mutmut's pinned pytest, in the entry's jail: no network, only
#   the copy and the scratch writable, every program they start checked at the kernel, and
#   the entry's memory and time limits. The project's own dependencies (what it declares, or
#   its lockfile's pins) are installed for mutmut's Python first (adapters/_shared/
#   project_deps.py: confined, registries only, kept in its home); a project's own environment
#   (.venv, Python 3.12) is added after mutmut's packages too, read-only. A type checker the
#   project declares and its mutmut type_check_command names (mypy, pyrefly or ty) is among
#   those dependencies, its console script on PATH, so mutmut's type-check filter runs it. A task's "mutants:"
#   lines choose the mutants to run (their names, or patterns as mutmut's own run takes
#   them), "workers: N" its test workers. Each score begins anew: its records of each mutant are
#   kept in its home for each project for "apply" and "browse" alone (kept_by_project.py), which say
#   of which score they are and whether the project changed since. Its badge (shields.io JSON) is written,
#   and each surviving mutant's covering tests (its tests-for-mutant) are in the report.
#   The "apply" entry point applies a mutant ("mutant: <name>", from the results kept) to the
#   working copy, as mutmut apply does: a code change, checked like any other. The "browse"
#   entry point runs `mutmut browse` (its Textual terminal UI) over the results kept, in a
#   terminal opened from the run's page, which only the person types in (adapters/_shared/
#   terminal.py; on Windows its installation's ttyd, which any program of the run can reach): its
#   retests run there as they do in a terminal, their results kept again, and
#   the mutants it applies are copied into the working copy when it ends.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from adapters._shared import project_deps, project_home, source_metadata, terminal, ttyd
from adapters._shared.jail_path import jail_path
from adapters._shared.project_copy import copy_project
from adapters.mutmut_adapter import kept_by_project
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import anchored

SHIM = Path(__file__).resolve().parent / "shim"
APPLY = "apply"
BROWSE = "browse"
# Its browse terminal's port on Windows, on the jail's loopback (elsewhere: _shared/terminal.py's).
BROWSE_PORT = 7682
# A mutant's name or pattern (src.calc.x_add__mutmut_1, calc.*).
_MUTANT = re.compile(r"^[\w.*?\[\]-]{1,200}$")


# Returns: {"mutants": [names or patterns], "workers": N or None, "mutant": a name or ""} from
#   the task's "mutants:", "workers:" and "mutant:" lines.
# Errors: ValueError for a name that is not one, or workers out of 1..64.
def task_settings(ctx) -> dict:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    out = {"mutants": [], "workers": None, "mutant": "", "show_killed": False}
    for line in text.splitlines():
        m = re.match(r"^\s*(mutants|workers|mutant|show-killed)\s*:\s*(.+?)\s*$", line,
                     re.IGNORECASE)
        if not m:
            continue
        key, value = m.group(1).lower(), m.group(2)
        if key == "show-killed":
            out["show_killed"] = value.lower() in ("on", "yes", "true")
            continue
        if key == "workers":
            if not value.isdigit() or not 1 <= int(value) <= 64:
                raise ValueError("workers: is a whole number from 1 to 64")
            out["workers"] = int(value)
            continue
        names = value.replace(",", " ").split()
        bad = [n for n in names if not _MUTANT.match(n)]
        if bad:
            raise ValueError(f"not a mutant's name or pattern: {bad[0]!r}")
        if key == "mutant":
            if len(names) != 1 or any(c in names[0] for c in "*?["):
                raise ValueError("mutant: names one mutant (as its results list it)")
            out["mutant"] = names[0]
        else:
            out["mutants"] += names
    return out


# Returns: What its shim starts for `mutmut browse` with ``args``: its own command (python -m mutmut:
#   its retests run it again by the same arguments) in Haskap's terminal, which only the person's page
#   types in; on Windows, where that terminal does not open, in its installation's pinned ttyd, whose
#   terminal is one short program (ttyd.windows_command) that runs mutmut as its shim does there.
# Errors: ValueError where neither can open.
def browse_command(ctx, python: Path, args: tuple[str, ...]) -> list[str]:
    if sys.platform != "win32":
        return list(terminal.command(ctx, (python, "-m", "mutmut", "browse", *args), "mutmut browse"))
    pinned = ctx.install_dir / "bin" / ttyd.name()
    if not pinned.is_file():
        raise ValueError("mutmut browse's terminal (ttyd) is not installed")
    return [str(pinned), "--interface", "127.0.0.1", "--port", str(BROWSE_PORT),
            # Its keys reach mutmut; one browser tab at a time.
            "--writable", "--max-clients", "1", "--client-option", "titleFixed=mutmut browse",
            "--client-option", "disableLeaveAlert=true",
            str(ttyd.windows_command(ctx.scratch / "bin" / "browse.exe", python,
                                     str(SHIM / "haskap_mutmut.py"), ("--cli", "browse", *args)))]


# Returns: ``path`` (the jail's PATH) with the console scripts of the project's own
#   dependencies first, when project_deps installed any: it puts them in a bin/ beside the site
#   folder its environment (``deps_env``) names under project_deps.ENV. So a type checker the
#   project declares and its mutmut type_check_command runs (mypy, pyrefly or ty: run as a
#   program, not imported) is found, as it is on the person's own machine. ``path`` unchanged
#   when the project declares none or they could not be installed.
def path_with_project_scripts(path: str, deps_env: dict[str, str]) -> str:
    site = deps_env.get(project_deps.ENV)
    return f"{Path(site) / 'bin'}{os.pathsep}{path}" if site else path


# Of each run now going on, by its private folder: the state its project was in as it began, and what it says of the results
#   it goes by.
_OF: dict[str, tuple[str, str]] = {}


class _Runner:

    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "score")
        settings = task_settings(ctx)
        if point == APPLY and not settings["mutant"]:
            raise ValueError("name the mutant to apply (a task line \"mutant: <name>\", as "
                             "its results list it)")
        kept = project_home.folder(ctx, kept_by_project.RESULTS)
        of = kept_by_project.state(ctx.workspace)
        project = copy_project(ctx.workspace, ctx.scratch / "project")
        # (Results the person's own mutmut left in the project may be of other tests too.)
        anchored.remove(project, kept_by_project.RESULTS)
        said = ""
        if point in (APPLY, BROWSE):
            if not kept_by_project.given(kept, project):
                raise ValueError("mutmut has no results for this project yet: run its score "
                                 "first, then " + ("apply one of its mutants" if point == APPLY
                                                   else "browse them"))
            said = f" {kept_by_project.told(kept, of)}"
        _OF[str(ctx.scratch)] = of, said
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        browse = browse_command(ctx, python, ("--show-killed",) if settings["show_killed"] else ()) \
            if point == BROWSE else []
        # The project's own dependencies, for mutmut's Python and the tests it runs.
        deps = project_deps.install(ctx, python, project)
        if deps.note:
            (ctx.outputs_dir / "project-deps.txt").write_text(deps.note + "\n",
                                                               encoding="utf-8")
        # It reads its own version from its package metadata, made here (it is not installed).
        meta = source_metadata.dist_info(ctx.scratch, "mutmut", ctx.entry.manifest.upstream.tag)
        paths = [str(SHIM), str(ctx.entry.source_dir / "src"), str(meta)]
        # (A project's own environment keeps its packages in Lib\site-packages on Windows.)
        own = next(iter(sorted((ctx.workspace / ".venv").glob(
            "Lib/site-packages" if sys.platform == "win32" else "lib/python3.12/site-packages"
        ))), None) if (ctx.workspace / ".venv").is_dir() else None
        if own is not None and not own.is_symlink():
            paths.append(str(own))
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {"HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "NO_COLOR": "1", "TERM": "dumb", "PYTHONPATH": os.pathsep.join(paths),
               "PYTHONDONTWRITEBYTECODE": "1", "PATH": jail_path(python.parent),
               "HASKAP_MUTMUT": json.dumps({**settings, "apply_to": str(ctx.workspace)
                                            if point in (APPLY, BROWSE) else "",
                                            "browse": browse})}
        if sys.platform == "win32":
            # Its progress and report are UTF-8 (its spinner, its emoji), not the console's
            # code page Windows would give a pipe.
            env["PYTHONUTF8"] = "1"
        if point == BROWSE:
            # A real terminal.
            env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor"})
            env.pop("NO_COLOR", None)
        deps_env = project_deps.env(deps, env["PYTHONPATH"])
        env.update(deps_env)
        # A type checker the project declares and its mutmut type_check_command runs (mypy,
        # pyrefly or ty) is installed among those dependencies; put their console scripts on
        # PATH so mutmut finds it, as it would on the person's own machine.
        env["PATH"] = path_with_project_scripts(env["PATH"], deps_env)
        root = install.interpreter_root(ctx.install_dir)
        argv = [str(python), "-m", "haskap_mutmut", str(project), str(ctx.outputs_dir)]
        writes = (ctx.workspace,) if point in (APPLY, BROWSE) else ()
        return LaunchPlan(argv=tuple(argv), env=env, chdir=project,
                          ro=(ctx.install_dir, *(() if writes else (ctx.workspace,)),
                              ctx.entry.source_dir, SHIM, *((root,) if root else ()),
                              *((terminal.INJAIL,) if browse else ()),
                              *project_deps.ro(deps)),
                          rw=(ctx.outputs_dir, ctx.scratch, *writes))

    def interpret(self, ctx, returncode, outputs, problems):
        of = _OF.get(str(ctx.scratch), ("", ""))[1]
        if getattr(getattr(ctx, "entry_point", None), "id", "") == BROWSE:
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="mutmut browse was closed; its results are kept, and any "
                                      f"mutant it applied is the change.{of}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"mutmut browse exited with status {returncode}.")
        if getattr(getattr(ctx, "entry_point", None), "id", "") == APPLY:
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail=f"mutmut applied the mutant to the working copy.{of}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"mutmut could not apply the mutant (status {returncode}).")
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

    # (Also of a run that was stopped: each mutant's record is written as its tests end. What a person retested in browse is
    # kept while the project is as the score found it: not once a mutant was applied.)
    def ended(self, ctx):
        of, _said = _OF.pop(str(ctx.scratch), ("", ""))
        scored = getattr(getattr(ctx, "entry_point", None), "id", "score") not in (APPLY, BROWSE)
        if of and (scored or kept_by_project.state(ctx.workspace) == of):
            kept_by_project.brought(ctx.scratch, "project", project_home.folder(ctx, kept_by_project.RESULTS), of, scored)


RUNNER = _Runner()

# What its Setup shows of what it keeps, by project.
_SHOWN = project_home.Shown(kept_by_project.RESULTS, "results")
home_listing, home_items, home_item_text, home_forget = _SHOWN.listing, _SHOWN.items, _SHOWN.text, _SHOWN.forget
