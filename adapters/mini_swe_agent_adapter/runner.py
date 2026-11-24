# adapters/mini_swe_agent_adapter/runner.py
# Purpose: How Haskap starts mini-swe-agent (unmodified, from its pinned installation) and
#   reads how it ended. Everything is set through its documented options and environment
#   variables: headless (-y, --exit-immediately, the task given), its model through LiteLLM
#   at Haskap's proxy with the run's grant token, its commands through the environment
#   class that asks Haskap's safety check first and gives no command the grant token, its
#   own spending limit off (Haskap's proxy
#   holds the run's limits), its first-run setup, cost lookups and update of LiteLLM's model
#   map off.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The variables LiteLLM reads the run's grant token from: never a command's.
GRANT_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")


def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# mini-swe-agent's own names for how it ended, in words (its exceptions: minisweagent.exceptions).
WHY_ENDED = {"RepeatedFormatError": "its model kept answering without calling the tool it was "
                                    "given",
             "LimitsExceeded": "it reached its step limit"}


# Returns: How mini-swe-agent ended, as its trajectory file says ("" when it does not).
def _ended(trajectory: Path) -> str:
    try:
        info = json.loads(trajectory.read_text(encoding="utf-8")).get("info") or {}
    except (OSError, ValueError, AttributeError):
        return ""
    return str(info.get("exit_status") or "")


class _Runner:

    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("mini-swe-agent needs a task")
        python = ctx.install_dir / "venv" / "bin" / "python"
        shared = HERE.parent / "_shared" / "injail"
        trajectory = ctx.outputs_dir / "trajectory.traj.json"
        base = model_env.base_url(ctx)
        argv = (str(python), "-m", "minisweagent.run.mini", "-y", "--exit-immediately",
                "-t", Path(task).read_text(encoding="utf-8"),
                "-m", model_env.litellm_model(ctx, _protocol(ctx.model)),
                "--environment-class", "haskap_mswea_env.CheckedEnvironment",
                "-c", "mini.yaml",
                "-c", f"model.model_kwargs.api_base={base}",
                "-c", f"environment.cwd={ctx.workspace}",
                "-l", "0", "-o", str(trajectory))
        mswea = ctx.scratch / "mini-swe-agent"
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": f"{HERE / 'shim'}:{shared}",
            # The grant token for whichever provider LiteLLM's route is (never a key), and
            # kept out of every command it runs (its environment class: HASKAP_CLIENT_ONLY).
            **{k: ctx.proxy_token for k in GRANT_ENV},
            "HASKAP_CLIENT_ONLY": ",".join(GRANT_ENV),
            "MSWEA_CONFIGURED": "1", "MSWEA_GLOBAL_CONFIG_DIR": str(mswea),
            "MSWEA_SILENT_STARTUP": "1", "MSWEA_COST_TRACKING": "ignore_errors",
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, HERE / "shim", shared,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        # It exits 0 however it ended (a model that never called its tool, a limit): how, its
        # own trajectory says (info.exit_status).
        ended = _ended(ctx.outputs_dir / "trajectory.traj.json")
        if returncode == 0 and not problems:
            # (Each is a completed run, as its extraction specifies; only what is said differs.)
            return Outcome(status="completed", outputs=outputs, detail=(
                "mini-swe-agent finished and submitted its work." if ended == "Submitted" else
                "mini-swe-agent ended without submitting its work: "
                + WHY_ENDED.get(ended, ended or "it gave no reason") + "."))
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"mini-swe-agent exited with status {returncode}.")


RUNNER = _Runner()
