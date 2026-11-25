# adapters/openhands_adapter/runner.py
# Purpose: How Haskap starts OpenHands (its software-agent SDK and tools, unmodified, from the
#   pinned source with their own locked dependencies) and reads how it ended: its default
#   coding agent run headless by shim/haskap_openhands.py on the task, in the working copy,
#   its model through LiteLLM at Haskap's proxy with the run's grant token, its terminal's
#   commands checked first by the shared PreToolUse hook (adapters/_shared/injail), its
#   iterations bounded, its state and every home folder in the run's scratch, its and its
#   browser library's telemetry off.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import shlex
from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import request_limit

HERE = Path(__file__).resolve().parent


def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


class _Runner:

    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("OpenHands needs a task")
        python = ctx.install_dir / "venv" / "bin" / "python"
        shared = HERE.parent / "_shared" / "injail"
        src = ctx.entry.source_dir
        hook = (f"HASKAP_SHELL_TOOLS='[\"terminal\"]' HASKAP_RISK_SOCKET={ctx.risk_socket} "
                f"/usr/bin/python3 -I {shlex.quote(str(shared / 'pretooluse_hook.py'))} "
                f"{shlex.quote(str(shared))}")
        s = ctx.scratch
        env = {
            "HOME": str(s), "TMPDIR": str(s), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            # The SDK and its tools from the read-only source, and func-timeout (its browser
            # tool's, pinned as its lock's source archive: the manifest's data) beside them.
            "PYTHONPATH": f"{src / 'openhands-sdk'}:{src / 'openhands-tools'}:"
                          f"{ctx.install_dir / 'pylibs'}",
            "HASKAP_OH_MODEL": model_env.litellm_model(ctx, _protocol(ctx.model)),
            "HASKAP_OH_BASE_URL": model_env.base_url(ctx),
            "HASKAP_OH_TOKEN": ctx.proxy_token, "HASKAP_OH_HOOK": hook,
            # The token is its model client's alone: the shim's grant guard keeps it from
            # every program it starts (adapters/_shared/injail/grant_guard.py, from
            # HASKAP_SHARED).
            "HASKAP_CLIENT_ONLY": "HASKAP_OH_TOKEN", "HASKAP_SHARED": str(shared),
            "HASKAP_OH_STATE": str(s / "openhands"),
            "HASKAP_OH_MAX_ITERATIONS": str(
                request_bound(ctx) or request_limit.MAX),
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            # Its browser library's telemetry, and any observability exporter, off.
            "ANONYMIZED_TELEMETRY": "false", "OTEL_SDK_DISABLED": "true",
        }
        argv = (str(python), str(HERE / "shim" / "haskap_openhands.py"), str(task))
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, src, HERE / "shim", shared, Path(task),
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, s))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="OpenHands finished its task.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"OpenHands exited with status {returncode}.")


RUNNER = _Runner()
