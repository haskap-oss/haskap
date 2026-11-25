# adapters/browser_use_adapter/runner.py
# Purpose: How Haskap starts browser-use (browser-use/browser-use 1.0.5, unmodified, run from
#   the pinned source on its pinned installation by shim/haskap_browser_use_run.py, through its
#   documented library API) and reads how it ended. Everything is set through its own options
#   and environment:
#   * its browser: Browser(cdp_url=...) at the browser relay Haskap serves in its jail
#     (HASKAP_BROWSER_CDP, harness.runtime.browser_relay): the pinned Chrome Headless Shell of
#     its installation, in a jail of its own, every page it opens checked, counted against the
#     run's page-visit limit and recorded, logins, payments and purchases stopped for the
#     person's approval;
#   * its model: the run's, at Haskap's proxy with the run's grant token, on its
#     OpenAI-compatible client (ChatOpenAI with a base_url: Chat Completions) on every
#     connection (re-hosted on the plans), or Pydantic AI's Anthropic model for an Anthropic
#     model on an API key;
#   * its telemetry and update check off (ANONYMIZED_TELEMETRY=false, which browser-harness
#     reads too; BROWSER_USE_NO_UPDATE_CHECK=1); its own web search (search()) is on with a
#     search grant, answered by Haskap's search service (the shim: each search recorded, as
#     every entry's), in place of Browser Use's paid one; its judge runs on the run's model,
#     as by default;
#   * the REPL its model writes Python in runs inside its jail, which has no network but the
#     proxy and the relay; every program it starts is checked at the kernel first;
#   * a task may start with a settings line ``steps: N`` (its max_steps, 25 by default).
#   Its answer (result.md) and its record (run.json) are written to the outputs folder; what
#   its browser downloaded is handed on by the run as ``downloads``.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import grant_env, model_env, search_env
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import request_limit

HERE = Path(__file__).resolve().parent
# The most steps a task may ask for while the person leaves the limit at Recommended.
MOST_STEPS = 100
_STEPS = re.compile(r"^\s*steps:\s*(\d+)\s*$", re.IGNORECASE)


# Returns: (the task, its max_steps) from the task's text: a first line ``steps: N``, if any,
#   sets how many model turns it may take (1 to ``most``); else ``steps``.
def task_of(text: str, steps: int, most: int = MOST_STEPS) -> tuple[str, int]:
    lines = text.strip().splitlines()
    if lines and (m := _STEPS.match(lines[0])):
        steps = max(1, min(int(m.group(1)), most))
        lines = lines[1:]
    return "\n".join(lines).strip(), steps


# Returns: "anthropic" (Pydantic AI's Anthropic model) for an Anthropic model on an API key,
#   else "openai" (its OpenAI-compatible client: every other connection, and the plans, whose
#   re-hosting answers Chat Completions).
def provider_of(ctx) -> str:
    route = ctx.model.split("/", 1)[0] if "/" in ctx.model else ""
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    return "anthropic" if route == "anthropic" and not rehosted else "openai"


class _Runner:

    # Returns: The launch of the shim over the task.
    # Errors: ValueError without a task.
    def prepare(self, ctx):
        given = ctx.inputs.get("task")
        if given is None:
            raise ValueError("browser-use needs a task: what to do on which website")
        bound = request_bound(ctx) or request_limit.MAX
        task, steps = task_of(Path(given).read_text(encoding="utf-8"), bound,
                              MOST_STEPS if ctx.request_limit == request_limit.RECOMMENDED
                              else bound)
        if not task:
            raise ValueError("the task is empty")
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        told = ctx.scratch / "browser-task.md"
        told.write_text(task + "\n", encoding="utf-8")
        workspace = ctx.scratch / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = (str(python), "-m", "haskap_browser_use_run", "--task", str(told),
                "--out", str(ctx.outputs_dir), "--workspace", str(workspace),
                "--model", bare, "--provider", provider_of(ctx), "--max-steps", str(steps),
                "--timeout", str(max(60, int(ctx.entry_point.timeout_s) - 120)))
        config = ctx.scratch / "config"
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CONFIG_HOME": str(config),
            "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
            # Its own settings (browser_use/telemetry, update_check; browser-harness's
            # telemetry reads the same switch): nothing is sent home, nothing is looked up.
            "ANONYMIZED_TELEMETRY": "false", "BROWSER_USE_NO_UPDATE_CHECK": "1",
            "DO_NOT_TRACK": "1", "BROWSER_USE_CONFIG_DIR": str(config / "browseruse"),
            # browser-harness's daemon socket: a Unix socket's path is capped (108 bytes), so
            # it is in the jail's own /tmp (empty, the jail's alone), not the long scratch path.
            "BH_RUNTIME_DIR": "/tmp/haskap-bh",
            **model_env.for_manifest(ctx),
            # Its search() on Haskap's search service, with the run's search grant.
            **search_env.for_run(ctx),
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim",
              *((interpreter,) if interpreter else ())]
        # With Haskap's grant guard in its process: the REPL its model writes Python in (a
        # worker process) neither holds nor can read the grant token.
        return grant_env.guard_python(LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                                                 ro=tuple(ro), rw=(ctx.outputs_dir, ctx.scratch)))

    # Returns: Completed when it finished the task with an answer; failed when it ended
    #   unfinished (its own error or step limit), could not start, or its answer is missing.
    def interpret(self, ctx, returncode, outputs, problems):
        try:
            record = json.loads((ctx.outputs_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if returncode != 0 or problems:
            why = ({3: f"browser-use ended without finishing: "
                       f"{record.get('error') or record.get('status') or 'no answer'}",
                    2: "browser-use could not start"}.get(
                        returncode, f"browser-use exited with status {returncode}"))
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"{why}.")
        steps = record.get("steps")
        said = "" if record.get("success") is not False else " (it says it did not succeed)"
        return Outcome(status="completed", outputs=outputs,
                       detail=f"browser-use finished in {steps} step(s){said}; its answer is "
                              "in result.md.")


RUNNER = _Runner()
