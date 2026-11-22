# adapters/codex_security_adapter/runner.py
# Purpose: How Haskap starts Codex Security (unmodified, from its pinned npm installation) and
#   reads how it ended. Everything is set through its documented options and environment:
#   the workspace scanned, its model through OPENAI_BASE_URL/OPENAI_API_KEY at Haskap's proxy
#   with the run's grant token, its output directory for SARIF, telemetry off (DO_NOT_TRACK),
#   --fail-on-severity to gate the exit code on medium or above.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import glob
import shutil
from pathlib import Path

from adapters._shared import model_env, scanner
from adapters._shared import outputs as collect_outputs
from harness.entries.contract import LaunchPlan

HERE = Path(__file__).resolve().parent


NODE = "node/bin/node"
CS_ENTRY = "node_modules/@openai/codex-security/bin/codex-security.mjs"


class _Runner:

    def prepare(self, ctx):
        target = ctx.inputs.get("target")
        if target is None:
            raise ValueError("Codex Security needs a target")
        for rel, what in ((NODE, "Node"), (CS_ENTRY, "codex-security")):
            if not (ctx.install_dir / rel).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        base = model_env.base_url(ctx)
        scan_out = ctx.scratch / "scan-output"
        scan_out.mkdir(parents=True, exist_ok=True)
        node_bin = ctx.install_dir / NODE

        argv = (str(node_bin), str(ctx.install_dir / CS_ENTRY),
                "scan", str(ctx.workspace),
                "--output-dir", str(scan_out),
                "--fail-on-severity", "medium",
                "--auth", "api-key",
                "--json")
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch),
            "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
            "OPENAI_BASE_URL": base,
            "OPENAI_API_KEY": ctx.proxy_token,
            "DO_NOT_TRACK": "1",
            "CODEX_SECURITY_STATE_DIR": str(ctx.scratch / "state"),
            "PATH": f"{node_bin.parent}:/usr/bin:/bin",
        }
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, ctx.workspace),
                          rw=(ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        scan_out = ctx.scratch / "scan-output"
        sarif_files = sorted(glob.glob(str(scan_out / "**" / "*.sarif"), recursive=True))
        if sarif_files:
            dst = ctx.outputs_dir / scanner.FINDINGS
            shutil.copy2(sarif_files[0], dst)
        outputs, problems = collect_outputs.collect(ctx)
        return scanner.interpret(ctx, returncode, outputs, problems,
                                 name="Codex Security", noun="vulnerabilities",
                                 ran=frozenset({0, 1}),
                                 failed_why={2: "Codex Security could not complete the scan"})


RUNNER = _Runner()
