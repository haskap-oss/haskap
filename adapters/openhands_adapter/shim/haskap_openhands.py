# adapters/openhands_adapter/shim/haskap_openhands.py
# Purpose: Runs OpenHands' own default coding agent (openhands.tools.preset.default
#   .get_default_agent in its CLI mode: its terminal, file editor and task tracker, no
#   browser) on the task, in the working copy, as the SDK's own standalone example does:
#   an LLM, a Conversation on the local workspace, the task sent, the conversation run.
#   Its model is Haskap's proxy (HASKAP_OH_BASE_URL, the run's grant as its key, never a
#   key), its iterations bounded, and every command its terminal runs checked first by
#   Haskap's safety check through the SDK's documented PreToolUse hook (Claude Code's hook
#   contract: exit 2 blocks), run with the system Python. Nothing of OpenHands is changed.
# Used by: adapters/openhands_adapter/runner.py (run inside the entry's jail with its own
#   Python: python haskap_openhands.py TASK_FILE).

from __future__ import annotations

import os
import sys
from pathlib import Path

from openhands.sdk import LLM, Conversation
from openhands.sdk.hooks import HookConfig, HookDefinition, HookMatcher
from openhands.tools.preset.default import get_default_agent
from pydantic import SecretStr


def main(argv: list[str]) -> int:
    task = Path(argv[1]).read_text(encoding="utf-8")
    llm = LLM(usage_id="agent", model=os.environ["HASKAP_OH_MODEL"],
              base_url=os.environ["HASKAP_OH_BASE_URL"],
              api_key=SecretStr(os.environ["HASKAP_OH_TOKEN"]), num_retries=2)
    agent = get_default_agent(llm=llm, cli_mode=True)
    hooks = HookConfig(pre_tool_use=[HookMatcher(matcher="terminal", hooks=[
        HookDefinition(command=os.environ["HASKAP_OH_HOOK"], timeout=120)])])
    conversation = Conversation(
        agent=agent, workspace=os.getcwd(), hook_config=hooks,
        persistence_dir=os.environ.get("HASKAP_OH_STATE"),
        max_iteration_per_run=int(os.environ.get("HASKAP_OH_MAX_ITERATIONS", "60")))
    conversation.send_message(task)
    conversation.run()
    print("OpenHands finished its task.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
