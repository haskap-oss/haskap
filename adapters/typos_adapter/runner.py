# adapters/typos_adapter/runner.py
# Purpose: How Haskap starts typos (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options: the working copy
#   checked ("check"), its own SARIF format (written to the scratch through the shell's
#   redirection, then made relative to the working copy into the outputs folder); or its typos
#   corrected in a copy of the working copy ("fix": --write-changes, the change its result). In
#   a person's own run the project's own _typos.toml, typos.toml or .typos.toml is read as
#   typos reads it, and the task's "typos:" lines give its other options (--locale en-gb,
#   --hidden, --no-ignore, --binary, --type, --exclude...); acting as a check
#   (RunContext.as_check) it runs with --isolated, so a scanned repository cannot add words to
#   its dictionary or exclude files.
#   The task's "formats:" line adds its other reports beside the SARIF findings, in reports/:
#   json, brief and long (its --format). typos writes one format a run to its standard output,
#   so the check runs once for the SARIF findings and once for each report
#   (adapters/_shared/injail/each_format.py). On the fix entry point a "typos: --diff" line
#   writes a preview of its corrections (a unified diff, reports/typos.diff) and leaves the
#   working copy unchanged, since typos refuses --diff together with --write-changes.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from adapters._shared import lint, said, scanner
from adapters.gitleaks_adapter.runner import SHIM, asked_formats, each_format
from harness.runtime import anchored

RAW = "typos.sarif.json"
# Its other reports a formats: line may ask for (its --format), in the outputs' reports/
# folder: {name: the file's extension}; each is one its own run writes to its standard output.
# Its sarif is the findings', and silent writes nothing.
REPORTS = "reports"
FORMATS = {"json": "json", "brief": "brief.txt", "long": "long.txt"}
# The diff preview the fix entry point writes when a typos: line gives --diff.
DIFF = "typos.diff"
# Its own exit codes: 0 no typos, 2 typos found (the check ran either way); 1 an error.
RAN = frozenset({0, 2})
# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals): typos itself says nothing of them.
FINDS = "typos finds your files"
CHECKED = ("typos split their text into words", "typos looked each word up in its dictionary",
           "typos wrote its findings")
FAILED = {1: "it could not run (an error of its own)", 64: "a bad option or path"}
# Its options the task may not give: the run's report; and, acting as a check, what would read
# the project's configuration or leave files out.
REFUSED = ("--format", "--write-changes", "-w", "--diff", "--files", "--words",
           "--identifiers", "--dump-config", "--type-list")
CHECK_REFUSED = ("--config", "-c", "--exclude", "--force-exclude", "--no-check-filenames",
                 "--no-check-files", "--type", "--type-not", "--locale")


def _write(ctx) -> None:
    raw = ctx.scratch / RAW
    if not raw.is_file():
        raise ValueError("it wrote no report")
    anchored.put_file(ctx.scratch, RAW, ctx.outputs_dir, scanner.FINDINGS)
    lint.make_relative(ctx.outputs_dir / scanner.FINDINGS, ctx.workspace)


class _Runner:

    def prepare(self, ctx):
        own = scanner.honours_project(ctx)
        point = getattr(getattr(ctx, "entry_point", None), "id", "")
        refused = REFUSED + (() if own else CHECK_REFUSED)
        # On the fix entry point --diff is allowed (a preview of its corrections instead of
        # writing them); it stays refused elsewhere.
        if point == "fix":
            refused = tuple(r for r in refused if r != "--diff")
        options = scanner.task_options(ctx, "typos", refused)
        controls = [] if own else ["--isolated"]
        asked = asked_formats(ctx, FORMATS, name="typos")
        if asked and point != "check":
            raise ValueError("typos's other reports (formats:) are its check's")
        if point == "fix":
            if "--diff" in options:
                # A preview, not a change: --diff writes a unified diff to its standard output
                # and the working copy is left as it is (typos refuses --diff with
                # --write-changes).
                options = [o for o in options if o != "--diff"]
                report = ctx.outputs_dir / REPORTS / DIFF
                report.parent.mkdir(parents=True, exist_ok=True)
                argv = lint.to_file(report, [scanner.program(ctx), *controls, "--diff",
                                             *options, "."])
                return said.plan(scanner.plan(ctx, argv, scanner.env(ctx)), [FINDS],
                                 CHECKED[:2], RAN)
            argv = [scanner.program(ctx), *controls, "--write-changes", *options, "."]
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), writes=True), [FINDS],
                             CHECKED[:2], RAN)
        if not asked:
            argv = lint.to_file(ctx.scratch / RAW, [scanner.program(ctx), *controls, *options,
                                                    "--format", "sarif", *scanner.targets(ctx)])
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx)), [FINDS], CHECKED, RAN)
        # Its other reports, as the task's formats: line asks, in reports/: each its own run,
        # the SARIF findings first, every one written to its standard output (typos has no
        # output-file option), through the shim that runs a program once for each format.
        folder = ctx.outputs_dir / REPORTS
        folder.mkdir(parents=True, exist_ok=True)
        command = [scanner.program(ctx), *controls, *options, "--format", "{format}",
                   *scanner.targets(ctx)]
        runs = [("sarif", str(ctx.scratch / RAW), []),
                *((n, str(folder / f"typos.{FORMATS[n]}"), []) for n in asked)]
        argv = each_format(command, runs, RAN, stdout=("sarif", *asked))
        return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), ro=(SHIM,)), [FINDS],
                         CHECKED, RAN)

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            from harness.entries.contract import Outcome

            # (It exits 2 when it found typos, which it then corrected, or wrote a diff of.)
            diff = (ctx.outputs_dir / REPORTS / DIFF).is_file()
            if returncode in RAN and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="typos wrote a diff preview of its corrections (the "
                                      "working copy is unchanged)." if diff else
                                      "typos corrected the working copy's typos.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"typos exited with status {returncode}: "
                                  + FAILED.get(returncode, "it could not run") + ".")
        return lint.finish(ctx, returncode, outputs, problems, name="typos",
                           noun="possible typos", ran=RAN, failed_why=FAILED, write=_write)


RUNNER = _Runner()
