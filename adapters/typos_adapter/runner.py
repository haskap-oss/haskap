# adapters/typos_adapter/runner.py
# Purpose: How Haskap starts typos (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options: the working copy
#   checked with --isolated (no _typos.toml, typos.toml or .typos.toml is read, so a scanned
#   repository cannot add words to its dictionary or exclude files), its own default
#   dictionary, and its own SARIF format (written to the scratch through the shell's
#   redirection, then made relative to the working copy into the outputs folder).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import shutil

from adapters._shared import lint, scanner

RAW = "typos.sarif.json"
# Its own exit codes: 0 no typos, 2 typos found (the check ran either way); 1 an error.
RAN = frozenset({0, 2})
FAILED = {1: "it could not run (an error of its own)", 64: "a bad option or path"}


def _write(ctx) -> None:
    raw = ctx.scratch / RAW
    if not raw.is_file():
        raise ValueError("it wrote no report")
    shutil.copyfile(raw, ctx.outputs_dir / scanner.FINDINGS)
    lint.make_relative(ctx.outputs_dir / scanner.FINDINGS, ctx.workspace)


class _Runner:

    def prepare(self, ctx):
        argv = lint.to_file(ctx.scratch / RAW, [scanner.program(ctx), "--isolated",
                                                "--format", "sarif", "."])
        return scanner.plan(ctx, argv, scanner.env(ctx))

    def interpret(self, ctx, returncode, outputs, problems):
        return lint.finish(ctx, returncode, outputs, problems, name="typos",
                           noun="possible typos", ran=RAN, failed_why=FAILED, write=_write)


RUNNER = _Runner()
