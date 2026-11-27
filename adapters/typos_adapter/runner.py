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
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import shutil

from adapters._shared import lint, scanner

RAW = "typos.sarif.json"
# Its own exit codes: 0 no typos, 2 typos found (the check ran either way); 1 an error.
RAN = frozenset({0, 2})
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
    shutil.copyfile(raw, ctx.outputs_dir / scanner.FINDINGS)
    lint.make_relative(ctx.outputs_dir / scanner.FINDINGS, ctx.workspace)


class _Runner:

    def prepare(self, ctx):
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "typos", REFUSED + (() if own else CHECK_REFUSED))
        controls = [] if own else ["--isolated"]
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            argv = [scanner.program(ctx), *controls, "--write-changes", *options, "."]
            return scanner.plan(ctx, argv, scanner.env(ctx), writes=True)
        argv = lint.to_file(ctx.scratch / RAW, [scanner.program(ctx), *controls, *options,
                                                "--format", "sarif", *scanner.targets(ctx)])
        return scanner.plan(ctx, argv, scanner.env(ctx))

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            from harness.entries.contract import Outcome

            # (It exits 2 when it found typos, which it then corrected.)
            if returncode in RAN and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="typos corrected the working copy's typos.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"typos exited with status {returncode}: "
                                  + FAILED.get(returncode, "it could not run") + ".")
        return lint.finish(ctx, returncode, outputs, problems, name="typos",
                           noun="possible typos", ran=RAN, failed_why=FAILED, write=_write)


RUNNER = _Runner()
