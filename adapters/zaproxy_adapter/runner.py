# adapters/zaproxy_adapter/runner.py
# Purpose: How Haskap starts OWASP ZAP's passive baseline scan (from its pinned Docker image,
#   through Haskap's container engine) and reads how it ended. The shim
#   (shim/zaproxy_shim/__main__.py) runs inside the entry's jail with docker-py, talks to the
#   container engine over its socket, starts ZAP in its container, and converts ZAP's JSON
#   report to SARIF 2.1.0 in the outputs folder.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import outputs as collect_outputs, scanner
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
REPORT = "zap-report.json"


class _Runner:

    def prepare(self, ctx):
        target = ctx.inputs.get("target")
        if target is None:
            raise ValueError("ZAP needs a target URL")
        python = ctx.install_dir / "venv" / "bin" / "python"
        target_text = Path(target).read_text(encoding="utf-8").strip()
        argv = (str(python), "-I", "-m", "zaproxy_shim",
                target_text, str(ctx.outputs_dir))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch),
            "LANG": "C.UTF-8", "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(HERE / "shim"),
            "DOCKER_HOST": f"unix:///run/haskap-docker.sock",
        }
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, HERE / "shim"),
                          rw=(ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems,
                                 name="ZAP", noun="findings",
                                 ran=frozenset({0}),
                                 failed_why={1: "ZAP could not start or reach the target"})


RUNNER = _Runner()
