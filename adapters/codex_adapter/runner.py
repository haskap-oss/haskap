# adapters/codex_adapter/runner.py
# Purpose: How Haskap starts Codex CLI as a catalog entry (its official pinned binary,
#   unmodified) and reads how it ended. Everything is set through its documented options:
#   `codex exec` headless with JSON events, nothing of the person's own Codex (no user
#   config, no rules, no project instructions, an ephemeral session in a home of its own),
#   its model through a provider pointed at Haskap's proxy with the run's grant token, its
#   own sandbox off because Haskap's jail confines it, its sub-agents, web search, update
#   checks and analytics off, and every shell command checked by Haskap through its
#   PreToolUse hook.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
PROVIDER = "haskap"
HOOK_TIMEOUT = 120


def _toml(v: str) -> str:
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


class _Runner:

    def prepare(self, ctx):
        from harness import providers
        from harness.providers import wire
        from harness.runtime import toolchains

        found = toolchains.codex()
        if found is None:
            raise ValueError("the pinned Codex is not installed")
        a = providers.adapter_of(ctx.model)
        if a is None or wire.protocol_of(a.id) != wire.OPENAI_RESPONSES \
                and not a.protocol_for("/responses"):
            raise ValueError("Codex speaks OpenAI's Responses API, which this connection's "
                             "model does not")
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Codex needs a task")
        shared = HERE.parent / "_shared" / "injail"
        hook = (f"/usr/bin/python3 -I {HERE / 'shim' / 'codex_risk_hook.py'} {shared}")
        p = f"model_providers.{PROVIDER}"
        over = [
            f'model_provider="{PROVIDER}"', f'{p}.name="Haskap"',
            f"{p}.base_url={_toml(model_env.base_url(ctx))}", f'{p}.env_key="OPENAI_API_KEY"',
            f'{p}.wire_api="responses"', f"{p}.requires_openai_auth=false",
            f"{p}.supports_websockets=false",
            'approval_policy="never"', 'sandbox_mode="danger-full-access"',
            'web_search="disabled"', "agents.enabled=false",
            "check_for_update_on_startup=false", "analytics.enabled=false",
            'history.persistence="none"', "project_doc_max_bytes=0",
            # Headless: nothing that waits for a person, and no goal-tracking tools.
            "tools.experimental_request_user_input.enabled=false", "features.goals=false",
            "features.hooks=true",
            "hooks.PreToolUse=[{matcher=" + _toml("^Bash$") + ", hooks=[{type=\"command\", "
            f"command={_toml(hook)}, timeout={HOOK_TIMEOUT}}}]}}]",
        ]
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        # Its hooks run only once trusted, unless told this run's hooks are already vetted:
        # the one hook is Haskap's own, shipped with this adapter.
        argv = [str(found["binary"]), "exec", "--json", "--ephemeral", "--ignore-user-config",
                "--ignore-rules", "--skip-git-repo-check", "--color", "never",
                "--dangerously-bypass-hook-trust",
                "-m", bare, "-C", str(ctx.workspace),
                "-o", str(ctx.outputs_dir / "last_message.md")]
        for o in over:
            argv += ["-c", o]
        argv.append(Path(task).read_text(encoding="utf-8"))
        home = ctx.scratch / "codex-home"
        home.mkdir(parents=True, exist_ok=True)
        env = {"HOME": str(ctx.scratch), "CODEX_HOME": str(home), "TMPDIR": str(ctx.scratch),
               "LANG": "C.UTF-8", "NO_COLOR": "1", "OPENAI_API_KEY": ctx.proxy_token,
               **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {})}
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, HERE / "shim", shared),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Codex finished its turn.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Codex exited with status {returncode}.")


RUNNER = _Runner()
