# adapters/goose_adapter/runner.py
# Purpose: How Haskap starts goose (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options and variables:
#   headless (`goose run --text`, no session kept, started as itself), only its built-in
#   developer extension (a shell and a file editor; none of the person's own extensions or
#   profile), approving its own tool calls (GOOSE_MODE auto: Haskap's check is the approval,
#   at the kernel: every program its tree starts is checked by the execve-audit delivery
#   before it runs), its turn limit, its model through its OpenAI or Anthropic provider at
#   Haskap's proxy with the run's grant token (never a key) and its shell Haskap's tool shell,
#   so no command it runs sees that token, telemetry off, no keyring, and its configuration,
#   data and state folders in the run's scratch.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import request_limit

# Haskap's in-jail helpers, and the shell it is given (adapters/_shared/injail/tool_shell.py).
SHARED = Path(__file__).resolve().parent.parent / "_shared" / "injail"
TOOL_SHELL = "tool_shell.py"
# The variables its providers read the run's grant token from: never a command's.
GRANT_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")


def _provider(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    protocol = wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT
    return "anthropic" if protocol == "anthropic_messages" else "openai"


class _Runner:

    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("goose needs a task")
        program = ctx.install_dir / "goose"
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        provider = _provider(ctx.model)
        argv = [str(program), "run", "--text", Path(task).read_text(encoding="utf-8"),
                "--no-session", "--no-profile", "--with-builtin", "developer",
                # (No limit: a number past any run's, as its own default is 1000.)
                "--max-turns", str(request_bound(ctx) or request_limit.MAX), "--output-format", "json", "--quiet",
                "--provider", provider, "--model", bare]
        # Started as itself, never through a shell: the launch Haskap makes is the one the
        # kernel's exec check trusts, so the task's own words (which may name a command) are
        # never read as a command to check.
        s = ctx.scratch
        for d in ("config", "data", "state", "cache"):
            (s / d).mkdir(parents=True, exist_ok=True)
        base = model_env.base_url(ctx)
        env = {
            "HOME": str(s), "TMPDIR": str(s), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "XDG_CONFIG_HOME": str(s / "config"),
            "XDG_DATA_HOME": str(s / "data"), "XDG_STATE_HOME": str(s / "state"),
            "XDG_CACHE_HOME": str(s / "cache"),
            "GOOSE_MODE": "auto", "GOOSE_TELEMETRY_OFF": "1", "GOOSE_DISABLE_KEYRING": "1",
            "GOOSE_CLI_SHOW_THINKING": "false",
            # Its provider at Haskap's proxy, the run's grant token as its key.
            "OPENAI_HOST": base, "OPENAI_API_KEY": ctx.proxy_token,
            # The proxy's own paths (/chat/completions, /responses), without "v1/".
            "OPENAI_BASE_PATH": "chat/completions",
            "ANTHROPIC_HOST": base, "ANTHROPIC_API_KEY": ctx.proxy_token,
            # Its shell (GOOSE_SHELL, documented) is Haskap's tool shell, which starts bash as
            # goose asks with the grant's variables left out: the token is its provider's
            # alone, never a command's.
            "GOOSE_SHELL": str(SHARED / TOOL_SHELL),
            "HASKAP_CLIENT_ONLY": ",".join(GRANT_ENV),
        }
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, SHARED),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="goose finished its task.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"goose exited with status {returncode}.")


RUNNER = _Runner()
