# adapters/osv_scanner_adapter/runner.py
# Purpose: How Haskap starts OSV-Scanner as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: `osv-scanner scan source` over the working copy in its default online mode
#   (vulnerabilities matched by osv.dev's live API, a manifest's unpinned dependencies
#   resolved by deps.dev), reaching exactly the manifest's network.hosts through the jail's
#   one way out (the broker sets HTTPS_PROXY to it), this adapter's own configuration in
#   place of any the repository holds, no call analysis (which would run build scripts),
#   findings as SARIF. Its findings reflect osv.dev at the time of the run.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import scanner

CONFIG = Path(__file__).resolve().parent / "osv-scanner.toml"

# OSV-Scanner's own exit codes: 0 nothing found, 1 vulnerabilities found (the scan ran
# either way); 127 an error (osv.dev not reachable is one), 128 no packages found (not an
# error with --allow-no-lockfiles).
RAN = frozenset({0, 1})
FAILED = {127: "it could not finish the scan (osv.dev or deps.dev not reachable through "
               "the entry's allow-list is one cause)",
          128: "it found no packages"}


class _Runner:

    # Returns: The launch plan: the pinned osv-scanner over the working copy, read-only,
    #   online through the jail's way out, SARIF findings into the outputs folder.
    def prepare(self, ctx):
        argv = [scanner.program(ctx), "scan", "source", "--config", str(CONFIG),
                "--no-call-analysis", "all", "--allow-no-lockfiles", "--recursive",
                "--format", "sarif",
                "--output-file", str(ctx.outputs_dir / scanner.FINDINGS),
                "--verbosity", "warn", "."]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=(CONFIG,))

    # Returns: Completed when the scan ran (findings or none) and wrote a SARIF log;
    #   failed otherwise (adapters._shared.scanner.interpret).
    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="OSV-Scanner",
                                 noun="known vulnerabilities", ran=RAN, failed_why=FAILED)


RUNNER = _Runner()
