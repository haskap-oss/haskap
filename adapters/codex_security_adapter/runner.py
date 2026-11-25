# adapters/codex_security_adapter/runner.py
# Purpose: How Haskap starts Codex Security (unmodified, from its pinned npm installation) and
#   reads how it ended. Everything is set through its documented options and environment:
#   the workspace scanned, its model through OPENAI_BASE_URL/OPENAI_API_KEY at Haskap's proxy
#   with the run's grant token, its output directory for SARIF, telemetry off (DO_NOT_TRACK),
#   --fail-on-severity to gate the exit code on medium or above. Its Codex runs with no sandbox of
#   its own (Haskap's jail is its sandbox), each command checked first (shim/codex).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import glob
import json
import shutil
from pathlib import Path

from adapters._shared import host_agents, model_env, scanner
from adapters._shared import outputs as collect_outputs
from adapters.codex_adapter.runner import (
    CONFINED_SHELL_DIR,
    HOOK_TIMEOUT,
    helper_python,
)
from harness.entries.contract import LaunchPlan

HERE = Path(__file__).resolve().parent


NODE = "node/bin/node"
CS_ENTRY = "node_modules/@openai/codex-security/bin/codex-security.mjs"


# The Codex its installation holds (@openai/codex's package for this platform).
CODEX = "node_modules/@openai/codex-*/vendor/*/bin/codex"


# Returns: The settings every start of its Codex is given last (shim/codex): its model requests
#   at Haskap's proxy ``base``, each shell command checked first by Haskap's hook (in ``shared``)
#   and run without the grant, no web search of its own.
def codex_settings(base: str, shared: Path) -> list[str]:
    hook = f"{helper_python()} -I {shared / 'pretooluse_hook.py'} {shared}"
    return [f'openai_base_url="{base}"', 'web_search="disabled"', "features.hooks=true",
            ('hooks.PreToolUse=[{matcher="^Bash$", hooks=[{type="command", '
             f'command={json.dumps(hook)}, timeout={HOOK_TIMEOUT}}}]}}]'),
            'shell_environment_policy.exclude=["OPENAI_API_KEY", "CODEX_API_KEY"]']


class _Runner:

    def prepare(self, ctx):
        target = ctx.inputs.get("target")
        if target is None:
            raise ValueError("Codex Security needs a target")
        for rel, what in ((NODE, "Node"), (CS_ENTRY, "codex-security")):
            if not (ctx.install_dir / rel).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        base = model_env.base_url(ctx)
        # It refuses an output folder under one that others may write (a group-writable umask).
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        ctx.scratch.chmod(0o700)
        scan_out = ctx.scratch / "scan-output"
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        node_bin = ctx.install_dir / NODE
        binaries = sorted(ctx.install_dir.glob(CODEX))
        if len(binaries) != 1:
            raise ValueError("its pinned Codex is not in its installation")
        shared = HERE.parent / "_shared" / "injail"

        argv = (str(node_bin), str(ctx.install_dir / CS_ENTRY),
                "scan", str(ctx.workspace),
                "--output-dir", str(scan_out),
                "--fail-on-severity", "medium",
                "--auth", "api-key",
                # The run's model at Haskap's proxy (its Codex reads its address from its
                # configuration, not from OPENAI_BASE_URL), and no other: its own default is a
                # model of OpenAI's.
                "--model", bare, "--codex", f'openai_base_url="{base}"',
                "--headless", "--json")
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch),
            "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
            "OPENAI_BASE_URL": base,
            "OPENAI_API_KEY": ctx.proxy_token,
            "DO_NOT_TRACK": "1",
            "CODEX_SECURITY_STATE_DIR": str(ctx.scratch / "state"),
            "PATH": f"{node_bin.parent}:/usr/bin:/bin",
            # Its Codex, under Haskap's controls (shim/codex).
            "CODEX_CLI_PATH": str(HERE / "shim" / "codex"),
            "HASKAP_CS_CODEX": str(binaries[0]),
            "HASKAP_CS_SETTINGS": json.dumps(codex_settings(base, shared)),
        }
        # Its Codex's login shell is Haskap's confined shell, as the Codex entry's is: no
        # command can read the grant from a process's start environment or memory.
        shell = host_agents.write_confined_shell(ctx.scratch / CONFINED_SHELL_DIR)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace, login_shell=shell,
                          sealed=(shell.parent,),
                          ro=(ctx.install_dir, ctx.workspace, HERE / "shim", shared),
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
