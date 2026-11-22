# adapters/strix_adapter/runner.py
# Purpose: How Haskap starts Strix (unmodified, from its pinned installation) and reads how
#   it ended. Everything is set through its documented options and environment: headless
#   (-n), the target from the run's input, its model through LiteLLM at Haskap's proxy with
#   the run's grant token, its Docker socket from the container engine
#   (DOCKER_HOST=unix:///run/haskap-docker.sock), telemetry off, its SARIF findings
#   collected from strix_runs/.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import glob
import shutil
from pathlib import Path

from adapters._shared import model_env, scanner
from adapters._shared import outputs as collect_outputs
from harness.entries.contract import LaunchPlan

HERE = Path(__file__).resolve().parent


class _Runner:

    def prepare(self, ctx):
        target = ctx.inputs.get("target")
        if target is None:
            raise ValueError("Strix needs a target")
        python = ctx.install_dir / "venv" / "bin" / "python"
        source = ctx.entry.source_dir
        target_text = Path(target).read_text(encoding="utf-8").strip()
        base = model_env.base_url(ctx)
        strix_model = model_env.litellm_model(ctx, "openai-chat")
        strix_runs = ctx.scratch / "strix_runs"
        strix_runs.mkdir(parents=True, exist_ok=True)

        # Strix takes its model from STRIX_LLM (settings.py), not a CLI flag: its own
        # `-m`/`--scan-mode` chooses quick/standard/deep (default deep), and
        # `--max-budget`/`--max-budget-usd` must be > 0, so neither is passed here. The
        # scan mode is left at its default; Haskap's own spending limits apply at the proxy.
        argv = (str(python), "-m", "strix.interface.main",
                "-t", target_text, "-n",
                "--fail-on", "medium")
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch),
            "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(source),
            "OPENAI_BASE_URL": base,
            "OPENAI_API_KEY": ctx.proxy_token,
            "LLM_API_BASE": base,
            "LLM_API_KEY": ctx.proxy_token,
            "STRIX_LLM": strix_model,
            "DOCKER_HOST": "unix:///run/haskap-docker.sock",
            "DO_NOT_TRACK": "1",
            "STRIX_TELEMETRY": "off",
            "STRIX_IMAGE": "ghcr.io/usestrix/strix-sandbox:1.4.1",
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, source, HERE,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        sarif_files = sorted(glob.glob(
            str(ctx.scratch / "strix_runs" / "*" / "findings.sarif")))
        if sarif_files:
            dst = ctx.outputs_dir / scanner.FINDINGS
            shutil.copy2(sarif_files[-1], dst)
        md_files = sorted(glob.glob(
            str(ctx.scratch / "strix_runs" / "*" / "*.md")))
        if md_files:
            shutil.copy2(md_files[-1], ctx.outputs_dir / "report.md")
        outputs, problems = collect_outputs.collect(ctx)
        return scanner.interpret(ctx, returncode, outputs, problems,
                                 name="Strix", noun="vulnerabilities",
                                 ran=frozenset({0, 2}),
                                 failed_why={1: "Strix could not start or reach the target"})


RUNNER = _Runner()
