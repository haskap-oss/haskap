# adapter/runner.py
# Purpose: How Haskap starts this tool and reads how it ended. Haskap calls prepare() before the
#   run and interpret() after it, each in a sandbox without a network: it may import only the
#   standard library, harness.entries.contract and adapters._shared.model_env.

from __future__ import annotations

import re

from harness.entries.contract import LaunchPlan, Outcome


class Runner:
    # Returns: The command that counts the words. "python" is the entry's own Python, with the
    #   packages of requirements.lock; Haskap gives the sandbox its places from the manifest.
    def prepare(self, ctx):
        argv = ["python", str(ctx.entry.source_dir / "word_count.py"), str(ctx.workspace),
                str(ctx.outputs_dir)]
        task = ctx.inputs.get("task")
        asked = re.search(r"^shortest:\s*(\d{1,2})\s*$", task.read_text(encoding="utf-8"),
                          re.MULTILINE) if task else None
        if asked:
            argv += ["--shortest", asked.group(1)]
        return LaunchPlan(argv=tuple(argv), env={}, chdir=ctx.scratch)

    # Returns: How it ended. Haskap has collected and checked the outputs already.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"word_count.py ended with {returncode}")


RUNNER = Runner()
