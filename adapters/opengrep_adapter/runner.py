# adapters/opengrep_adapter/runner.py
# Purpose: How Haskap starts opengrep as a catalog entry (its project's own pinned, signed
#   release build, unmodified) and reads how it ended. Everything is set through its
#   documented options: `opengrep scan` over the working copy with only the rule set this
#   adapter bundles (nothing fetched from a registry), no version check, and the scanned
#   repository unable to hide code from it (its .semgrepignore files, .gitignore and
#   nosemgrep comments are not honoured); findings as SARIF.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import scanner

RULES = Path(__file__).resolve().parent / "rules"
RULE_SET = RULES / "haskap-security.yaml"

# opengrep's own exit codes for a scan that could not run.
FAILED = {2: "a fatal error", 3: "a file could not be parsed", 4: "an invalid rule pattern",
          5: "an unparsable rule file", 7: "an invalid rule set", 8: "an unknown language"}


class _Runner:

    def prepare(self, ctx):
        if not RULE_SET.is_file():
            raise ValueError(f"{RULE_SET} is missing from the opengrep adapter")
        argv = [scanner.program(ctx), "scan", "--config", str(RULE_SET),
                "--sarif-output", str(ctx.outputs_dir / scanner.FINDINGS),
                "--disable-version-check", "--disable-nosem",
                "--x-ignore-semgrepignore-files", "--no-git-ignore",
                "--jobs", "2", "--quiet", "."]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=(RULES,))

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="opengrep",
                                 noun="rule matches", failed_why=FAILED)


RUNNER = _Runner()
