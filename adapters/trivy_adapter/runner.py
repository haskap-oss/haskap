# adapters/trivy_adapter/runner.py
# Purpose: How Haskap starts Trivy as a catalog entry (its project's own pinned release build,
#   unmodified) and reads how it ended. Everything is set through its documented options:
#   `trivy config` (the misconfiguration scan only) over the working copy, with the checks
#   bundle embedded in the binary (--skip-check-update: nothing is downloaded), no version
#   check, no telemetry, its cache in the run's scratch, and findings written as SARIF 2.1.0 by
#   Trivy itself. The working copy cannot loosen the scan: Trivy's configuration file and
#   ignore file are turned off (--config "" and --ignorefile ""; it starts in the scratch, so
#   no trivy.yaml is found there either), so a trivy.yaml, .trivyignore or .trivyignore.yaml
#   it holds is never read. Exit status 0 means the scan ran, findings or not (--exit-code
#   0); anything else is a failure.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from adapters._shared import scanner


class _Runner:

    def prepare(self, ctx):
        cache = ctx.scratch / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        argv = [scanner.program(ctx), "config", str(ctx.workspace),
                "--config", "", "--ignorefile", "",
                "--cache-dir", str(cache), "--skip-check-update", "--skip-version-check",
                "--disable-telemetry", "--quiet", "--timeout", "25m",
                "--exit-code", "0",
                "--format", "sarif", "--output", str(ctx.outputs_dir / scanner.FINDINGS)]
        return scanner.plan(ctx, argv, scanner.env(ctx), chdir=ctx.scratch)

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="Trivy",
                                 noun="misconfigurations")


RUNNER = _Runner()
