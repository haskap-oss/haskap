# adapters/ruff_adapter/runner.py
# Purpose: How Haskap starts ruff (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options: `ruff check` over
#   the working copy with --isolated (no pyproject.toml, ruff.toml or .ruff.toml is read, so a
#   scanned repository cannot switch rules off or exclude files), a rule set of Haskap's own
#   (ruff's defaults E4, E7, E9 and F, plus flake8-bugbear B and Pylint's errors PLE, without
#   B008 and B905), --ignore-noqa (its noqa comments are not honoured), no cache (the
#   working copy is read-only), no fixes, and its SARIF output written to the outputs folder.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from adapters._shared import lint, scanner

SELECT = "E4,E7,E9,F,B,PLE"
IGNORE = "B008,B905"
# Its own exit codes: 0 no violations, 1 violations (the check ran either way); 2 abnormal.
RAN = frozenset({0, 1})
FAILED = {2: "it could not run (a bad option or an error of its own)"}


class _Runner:

    def prepare(self, ctx):
        argv = [scanner.program(ctx), "check", "--isolated", "--no-cache", "--no-fix",
                "--ignore-noqa", "--select", SELECT, "--ignore", IGNORE,
                "--target-version", "py314", "--output-format", "sarif",
                "--output-file", str(ctx.outputs_dir / scanner.FINDINGS), "."]
        return scanner.plan(ctx, argv, scanner.env(ctx))

    def interpret(self, ctx, returncode, outputs, problems):
        # Its SARIF names each file by its absolute address: made relative to the working copy.
        return lint.finish(
            ctx, returncode, outputs, problems, name="ruff", noun="Python findings", ran=RAN,
            failed_why=FAILED,
            write=lambda c: lint.make_relative(c.outputs_dir / scanner.FINDINGS, c.workspace))


RUNNER = _Runner()
