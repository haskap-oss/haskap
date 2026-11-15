# adapters/gitleaks_adapter/runner.py
# Purpose: How Haskap starts gitleaks as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: `gitleaks dir` over the working copy, its own default rules from the pinned
#   source (config/gitleaks.toml, the file its binary embeds) so a scanned repository cannot
#   replace or loosen them (its .gitleaks.toml, .gitleaksignore and gitleaks:allow comments
#   are not honoured), every secret redacted in what it writes, findings as SARIF, and an
#   exit status that does not depend on whether it found anything.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from adapters._shared import scanner


class _Runner:

    def prepare(self, ctx):
        if ctx.entry.source_dir is None:
            raise ValueError("gitleaks's pinned source (its default rules) is missing")
        rules = ctx.entry.source_dir / "config" / "gitleaks.toml"
        if not rules.is_file():
            raise ValueError(f"{rules} is missing from gitleaks's pinned source")
        # An empty folder: no .gitleaksignore, whatever the working copy holds.
        no_ignores = ctx.scratch / "no-ignores"
        no_ignores.mkdir(parents=True, exist_ok=True)
        # The working copy by its absolute path: gitleaks always reads a .gitleaksignore at
        # the top of what it scans, whose entries name findings by path, and a repository
        # cannot know the run's own folder to name its files by it.
        argv = [scanner.program(ctx), "dir", str(ctx.workspace),
                "--config", str(rules), "--gitleaks-ignore-path", str(no_ignores),
                "--ignore-gitleaks-allow", "--redact", "--no-banner", "--no-color",
                "--log-level", "warn", "--exit-code", "0",
                "--report-format", "sarif",
                "--report-path", str(ctx.outputs_dir / scanner.FINDINGS)]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=(rules.parent,))

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="gitleaks",
                                 noun="possible secrets")


RUNNER = _Runner()
