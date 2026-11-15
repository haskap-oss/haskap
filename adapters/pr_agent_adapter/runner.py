# adapters/pr_agent_adapter/runner.py
# Purpose: How Haskap starts pr-agent (unmodified, from its pinned source with its own locked
#   dependencies) and reads how it ended. Everything is set through its documented
#   configuration: plain-diff mode on the run's change (shim/haskap_pr_agent.py), its model
#   through LiteLLM at Haskap's proxy with the run's grant token (never a key), no fallback
#   model, its own limits on a model's size (custom_model_max_tokens) for a model its table
#   does not list, LiteLLM's model map local, nothing published (it has no code host here).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The context a model is taken to have when pr-agent's own table does not list it.
CONTEXT_TOKENS = 128000


def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Its tools, by entry point: what each does to the change, in words.
TOOLS = {"review": "reviewed", "describe": "described", "improve": "suggested improvements to",
         "ask": "answered a question about"}


class _Runner:

    def prepare(self, ctx):
        tool = ctx.entry_point.id if ctx.entry_point.id in TOOLS else "review"
        python = ctx.install_dir / "venv" / "bin" / "python"
        out, scratch = ctx.outputs_dir, ctx.scratch
        argv = [str(python), "-I", str(HERE / "shim" / "haskap_pr_agent.py"), tool,
                str(ctx.workspace), str(out), str(scratch)]
        diff, task = ctx.inputs.get("diff"), ctx.inputs.get("task")
        if diff is not None:
            argv += ["--diff", str(diff)]
        if task is not None:
            argv += ["--task", str(task)]
        base = model_env.base_url(ctx)
        env = {
            "HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            # pr-agent itself from its pinned source, read-only (it is -I above; the shim
            # starts it with python -m, whose path is set here).
            "PYTHONPATH": str(ctx.entry.source_dir),
            "CONFIG__MODEL": model_env.litellm_model(ctx, _protocol(ctx.model)),
            "CONFIG__FALLBACK_MODELS": "[]",
            "CONFIG__CUSTOM_MODEL_MAX_TOKENS": str(CONTEXT_TOKENS),
            "CONFIG__PUBLISH_OUTPUT_PROGRESS": "false",
            # The grant token for whichever provider LiteLLM's route is (never a key), and
            # Haskap's proxy as the endpoint.
            "OPENAI__KEY": ctx.proxy_token, "OPENAI__API_BASE": base,
            "ANTHROPIC__KEY": ctx.proxy_token, "ANTHROPIC_API_BASE": base,
            "ANTHROPIC_BASE_URL": base,
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        }
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
              *((Path(diff),) if diff is not None else ()),
              *((Path(task),) if task is not None else ())]
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        if interpreter is not None:
            ro.append(interpreter)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace, ro=tuple(ro),
                          rw=(out, scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 3:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="pr-agent was given no change to review.")
        if returncode == 4:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="pr-agent was asked no question: the task holds it.")
        if returncode == 0 and not problems:
            what = TOOLS.get(ctx.entry_point.id, "reviewed")
            return Outcome(status="completed", outputs=outputs,
                           detail=f"pr-agent {what} the change.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"pr-agent exited with status {returncode}.")


RUNNER = _Runner()
