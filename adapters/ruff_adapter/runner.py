# adapters/ruff_adapter/runner.py
# Purpose: How Haskap starts ruff (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options:
#   * "check": `ruff check` over the working copy, no cache (the working copy is read-only), no
#     fixes, its SARIF output written to the outputs folder. In a person's own run the
#     project's own configuration (pyproject.toml's [tool.ruff], ruff.toml, .ruff.toml) and its
#     noqa comments are read as ruff reads them, Haskap's rule set (below) used only where the
#     project has none; acting as a check (RunContext.as_check) it runs with --isolated (no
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
#     --line-length, --target-version, --unsafe-fixes, --preview, --statistics, and for its
#     graph --direction, --detect-string-imports, --type-checking-imports...), each as ruff
#     takes them; its output file and format are the run's;
#   * the task's "formats:" line adds its check's (and fix's) other reports beside the SARIF
#     findings, in reports/: json, json-lines, junit, gitlab, github, pylint, rdjson, azure,
#     grouped, concise, full (its --output-format; one format a run, so it runs once for each,
#     adapters/_shared/injail/each_format.py).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from adapters._shared import lint, scanner
from adapters.gitleaks_adapter.runner import SHIM, asked_formats, each_format

SELECT = "E4,E7,E9,F,B,PLE"
IGNORE = "B008,B905"
# Its own exit codes: 0 no violations, 1 violations (the check ran either way); 2 abnormal.
RAN = frozenset({0, 1})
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


# Returns: Whether the working copy has a ruff configuration of its own at its top.
def has_config(workspace) -> bool:
    if any((workspace / c).is_file() for c in CONFIGS):
        return True
    try:
        return "[tool.ruff" in (workspace / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return False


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
            return scanner.plan(ctx, argv, scanner.env(ctx))
        if point == "format":
            argv = [scanner.program(ctx), "format", "--no-cache", *options,
                    *scanner.targets(ctx)[:1]]
            return scanner.plan(ctx, argv, scanner.env(ctx), writes=True)
        rules = [] if own and has_config(ctx.workspace) else [
            "--select", SELECT, "--ignore", IGNORE, "--target-version", "py314"]
        controls = [] if own else ["--isolated", "--ignore-noqa"]
        fix = ["--fix"] if point == "fix" else ["--no-fix"]
        findings = str(ctx.outputs_dir / scanner.FINDINGS)
        argv = [scanner.program(ctx), "check", *controls, "--no-cache", *fix, *rules, *options,
                "--output-format", "{format}" if asked else "sarif",
                "--output-file", "{report}" if asked else findings,
                *(scanner.targets(ctx)[:1] if point == "fix" else scanner.targets(ctx))]
        if not asked:
            return scanner.plan(ctx, argv, scanner.env(ctx), writes=point == "fix")
        # Its findings, then each report (its fix's first run makes the change; each later
        # one, given the same fixes, finds nothing left to fix and reports what remains).
        folder = ctx.outputs_dir / REPORTS
        folder.mkdir(parents=True, exist_ok=True)
        argv = each_format(argv, [("sarif", findings, []), *(
            (n, str(folder / f"ruff.{FORMATS[n]}"), []) for n in asked)], RAN)
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=(SHIM,), writes=point == "fix")

    def interpret(self, ctx, returncode, outputs, problems):
        point = getattr(getattr(ctx, "entry_point", None), "id", "")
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
    edges = sum(len(v) for v in data.values())
    return Outcome(status="completed", outputs=outputs,
                   detail=f"ruff mapped {len(data)} Python files and {edges} imports between "
                          "them.")


RUNNER = _Runner()
