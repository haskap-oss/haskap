# adapters/ruff_adapter/runner.py
# Purpose: How Haskap starts ruff (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options:
#   * "check": `ruff check` over the working copy, no cache (the working copy is read-only), no
#     fixes, its SARIF output written to the outputs folder. In a person's own run the
#     project's own configuration (pyproject.toml's [tool.ruff], ruff.toml, .ruff.toml) and its
#     noqa comments are read as ruff reads them, Haskap's rule set (below) used only where the
#     project configures ruff nowhere in the tree (a sub-folder's config counts, as in a
#     monorepo), and never Haskap's --target-version where a pyproject sets requires-python
#     (ruff infers the target from it); acting as a check (RunContext.as_check) it runs with --isolated (no
#     configuration of the project's is read, so a scanned repository cannot switch rules off
#     or exclude files), --ignore-noqa, and Haskap's own rule set (ruff's defaults E4, E7, E9
#     and F, plus flake8-bugbear B and Pylint's errors PLE, without B008 and B905);
#   * "fix": `ruff check --fix` on the working copy (its fixes, the change it makes, are the
#     run's result), what remains as SARIF;
#   * "format": `ruff format`, its formatter, on the working copy (the change is the result);
#   * "graph": `ruff analyze graph`, its map of the working copy's Python imports (each file
#     and the files it imports, or with --direction dependents the files that import it), its
#     JSON written to the outputs folder (graph.json); the project's [tool.ruff.analyze]
#     settings read as ruff reads them;
#   * the task's "ruff:" lines give any other of its options (--select, --extend-select,
#     --line-length, --target-version, --unsafe-fixes, --preview, --statistics, --add-noqa, and
#     for its graph --direction, --detect-string-imports, --type-checking-imports...), each as
#     ruff takes them; its output file and format are the run's. On the fix entry point,
#     --add-noqa writes `# noqa` comments for every current violation (the documented way to
#     adopt ruff in an existing code base) rather than fixing: ruff refuses --add-noqa with
#     --fix, so --fix is not passed then, and the run writes no findings;
#   * the task's "formats:" line adds its check's (and fix's) other reports beside the SARIF
#     findings, in reports/: json, json-lines, junit, gitlab, github, pylint, rdjson, azure,
#     grouped, concise, full (its --output-format; one format a run, so it runs once for each,
#     adapters/_shared/injail/each_format.py).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import sys
from pathlib import Path

from adapters._shared import lint, said, scanner
from adapters._shared import outputs as collect_outputs
from adapters._shared.injail import plain_file
from adapters.gitleaks_adapter.runner import SHIM, asked_formats, each_format

SELECT = "E4,E7,E9,F,B,PLE"
IGNORE = "B008,B905"
# Its own exit codes: 0 no violations, 1 violations (the check ran either way); 2 abnormal.
RAN = frozenset({0, 1})
# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals): ruff itself says nothing of them.
FINDS = "ruff finds your Python files"
CHECKED = ("ruff parsed each file", "ruff ran its rules on each file", "ruff wrote its findings")
FAILED = {2: "it could not run (a bad option or an error of its own)"}
# Its options the task may not give: the run's output; and, acting as a check, anything that
# would read the project's configuration or switch rules off or files out.
REFUSED = ("--output-file", "-o", "--output-format")
CHECK_REFUSED = ("--config", "--ignore", "--extend-ignore", "--exclude", "--extend-exclude",
                 "--per-file-ignores", "--extend-per-file-ignores", "--select", "--no-isolated",
                 "--respect-gitignore", "--force-exclude", "--fix", "--unsafe-fixes")
# The project's own configuration files, as ruff finds them at the top of the working copy.
CONFIGS = ("ruff.toml", ".ruff.toml")
# Its other reports a formats: line may ask for (its --output-format), in the outputs'
# reports/ folder: {name: the file's extension}; its sarif is the findings.
REPORTS = "reports"
FORMATS = {"json": "json", "json-lines": "jsonl", "junit": "junit.xml", "gitlab": "gitlab.json",
           "github": "github.txt", "pylint": "pylint.txt", "rdjson": "rdjson.json",
           "azure": "azure.txt", "grouped": "grouped.txt", "concise": "concise.txt",
           "full": "full.txt"}
# Its import map, in the outputs folder.
GRAPH = "graph.json"


# Returns: Whether the working copy configures ruff anywhere in the tree (as ruff's
#   hierarchical configuration finds it): a ruff.toml or .ruff.toml, or a pyproject.toml with a
#   [tool.ruff section, at any depth; environments, caches and vendored packages (lint.SKIPPED)
#   are left out so an installed package's own configuration is not mistaken for the project's.
def has_config(workspace) -> bool:
    import os

    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in lint.SKIPPED]
        for name in CONFIGS:
            p = Path(root) / name
            if name in files and p.is_file() and not p.is_symlink():
                return True
        if "pyproject.toml" in files:
            p = Path(root) / "pyproject.toml"
            try:
                if not p.is_symlink() and "[tool.ruff" in plain_file.read_text(
                        p, errors="replace", within=workspace):
                    return True
            except OSError:
                pass
    return False


# Returns: Whether any pyproject.toml in the tree sets requires-python (ruff reads it from a
#   project's [project] to infer the target version); environments and caches are left out.
def has_requires_python(workspace) -> bool:
    import os
    import re

    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in lint.SKIPPED]
        if "pyproject.toml" in files:
            p = Path(root) / "pyproject.toml"
            try:
                text = "" if p.is_symlink() else plain_file.read_text(p, errors="replace", within=workspace)
            except OSError:
                text = ""
            if re.search(r"(?m)^\s*requires-python\s*=", text):
                return True
    return False


# Returns: Whether a ruff: line asks for --add-noqa (so the fix entry point writes noqa
#   comments for the current violations rather than fixing, and writes no findings).
def wants_add_noqa(ctx) -> bool:
    import re

    task = (getattr(ctx, "inputs", None) or {}).get("task")
    if task is None:
        return False
    try:
        text = Path(task).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(re.search(r"(?:^|\s)--add-noqa(?:=|\s|$)", m.group(1))
               for m in re.finditer(r"(?mi)^\s*ruff\s*:[ \t]*(.+?)[ \t]*$", text))


class _Runner:

    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "check")
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "ruff", REFUSED + (() if own else CHECK_REFUSED))
        asked = asked_formats(ctx, FORMATS, name="ruff")
        if asked and point not in ("check", "fix"):
            raise ValueError("ruff's other reports (formats:) are its check's and fix's")
        if point == "graph":
            # Its import map, as JSON on its standard output.
            argv = lint.to_file(ctx.outputs_dir / GRAPH, [
                scanner.program(ctx), "analyze", "graph", *([] if own else ["--isolated"]),
                *options, *scanner.targets(ctx)])
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx)), [FINDS],
                             ["ruff followed their imports", "ruff wrote the map of imports"])
        if point == "format":
            argv = [scanner.program(ctx), "format", "--no-cache", *options,
                    *scanner.targets(ctx)[:1]]
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), writes=True), [FINDS],
                             ["ruff formatted the files"])
        if not own:
            # Acting as a check: Haskap's rule set in isolation (the project cannot loosen it),
            # at the newest target version.
            rules = ["--select", SELECT, "--ignore", IGNORE, "--target-version", "py314"]
            controls = ["--isolated", "--ignore-noqa"]
        else:
            # A person's own run: Haskap's rule set only where the project configures ruff
            # nowhere in the tree, and never a target version the project may already set (its
            # [tool.ruff] target-version, caught by has_config, or a requires-python ruff reads).
            controls = []
            if has_config(ctx.workspace):
                rules = []
            else:
                rules = ["--select", SELECT, "--ignore", IGNORE]
                if not has_requires_python(ctx.workspace):
                    rules += ["--target-version", "py314"]
        # Its --add-noqa writes noqa comments to the working copy instead of fixing (fix entry
        # point only); ruff refuses it together with --fix, and it writes no report.
        add_noqa = point == "fix" and any(o == "--add-noqa" or o.startswith("--add-noqa=")
                                          for o in options)
        if add_noqa:
            if asked:
                raise ValueError("ruff writes no reports (formats:) with --add-noqa")
            argv = [scanner.program(ctx), "check", "--no-cache", *rules, *options,
                    *scanner.targets(ctx)[:1]]
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), writes=True), [FINDS],
                             CHECKED[:2], RAN)
        fix = ["--fix"] if point == "fix" else ["--no-fix"]
        findings = str(ctx.outputs_dir / scanner.FINDINGS)
        argv = [scanner.program(ctx), "check", *controls, "--no-cache", *fix, *rules, *options,
                "--output-format", "{format}" if asked else "sarif",
                "--output-file", "{report}" if asked else findings,
                *(scanner.targets(ctx)[:1] if point == "fix" else scanner.targets(ctx))]
        if not asked:
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), writes=point == "fix"),
                             [FINDS], CHECKED, RAN)
        # Its findings, then each report (its fix's first run makes the change; each later
        # one, given the same fixes, finds nothing left to fix and reports what remains).
        folder = ctx.outputs_dir / REPORTS
        folder.mkdir(parents=True, exist_ok=True)
        argv = each_format(argv, [("sarif", findings, []), *(
            (n, str(folder / f"ruff.{FORMATS[n]}"), []) for n in asked)], RAN)
        return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), ro=(SHIM,),
                                      writes=point == "fix"), [FINDS], CHECKED, RAN)

    def interpret(self, ctx, returncode, outputs, problems):
        point = getattr(getattr(ctx, "entry_point", None), "id", "")
        if point == "fix" and wants_add_noqa(ctx):
            from harness.entries.contract import Outcome

            # --add-noqa writes the comments and no findings; its run is read by its status.
            if returncode in RAN:
                return Outcome(status="completed", outputs=outputs,
                               detail="ruff wrote noqa comments for the working copy's current "
                                      "violations.")
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"ruff --add-noqa exited with status {returncode}"
                           + (f": {why}" if why else "."))
        if point == "graph":
            return _graph_outcome(ctx, returncode, outputs, problems)
        if point == "format":
            if returncode == 0 and not problems:
                from harness.entries.contract import Outcome

                return Outcome(status="completed", outputs=outputs,
                               detail="ruff formatted the working copy's Python files.")
            return lint.finish(ctx, returncode, outputs, problems, name="ruff format",
                               noun="Python files", ran=frozenset({0}), failed_why=FAILED)
        # Its SARIF names each file by its absolute address: made relative to the working copy.
        return lint.finish(
            ctx, returncode, outputs, problems, name="ruff", noun="Python findings", ran=RAN,
            failed_why=FAILED,
            write=lambda c: lint.make_relative(c.outputs_dir / scanner.FINDINGS, c.workspace))


# Returns: How its import map ended: completed when it exited 0 and wrote a JSON map of
#   files (the detail counts them and their imports); failed otherwise.
def _graph_outcome(ctx, returncode, outputs, problems):
    import json

    from harness.entries.contract import Outcome

    if returncode != 0 or problems:
        why = FAILED.get(returncode, "")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"ruff analyze graph exited with status {returncode}"
                       + (f": {why}" if why else "."))
    try:
        data = json.loads((ctx.outputs_dir / GRAPH).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        data, why = None, str(exc)
    if not isinstance(data, dict) or not all(isinstance(v, list) for v in data.values()):
        return Outcome(status="failed", outputs=outputs,
                       problems=(*problems, f"{GRAPH}: not its map of files"
                                 + (f" ({why})" if data is None else "")),
                       detail="ruff analyze graph ran but its map is not usable.")
    if sys.platform == "win32":
        # Its files named with / between their parts, as on Linux and macOS (ruff on Windows
        # writes \\).
        data = {k.replace("\\", "/"): [v.replace("\\", "/") for v in vs]
                for k, vs in data.items()}
        collect_outputs.put(ctx, GRAPH, json.dumps(data, indent=2) + "\n")
    edges = sum(len(v) for v in data.values())
    return Outcome(status="completed", outputs=outputs,
                   detail=f"ruff mapped {len(data)} Python files and {edges} imports between "
                          "them.")


RUNNER = _Runner()
