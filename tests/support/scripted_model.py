# tests/support/scripted_model.py
# Purpose: Scripted model replies, in the shape litellm returns them.
# Used by: tests/execution/test_resume.py, tests/execution/test_interrupt.py,
#   tests/providers/test_sdk_contract.py, tests/security/test_confined_tools.py and 2 other test
#   modules; also imported by the scripted harness CLI that tests/support/standin.py writes.
# Shared by tests that run the real SDK agent loop with only the network call replaced. Kept out
# of any test module on purpose: importing a test module from another test imports it a second
# time under a different name, and a test module that defines an SDK subclass (a condenser, for
# example) then registers that class twice, which the SDK refuses when it restores a conversation.

from __future__ import annotations

import json
import os


# The token usage a scripted reply reports. HASKAP_SCRIPTED_TOKENS scales it so a spending
# threshold test's real pricing path charges amounts that reach a small allowance; nothing is
# called or billed.
def _usage() -> dict:
    scale = int(os.environ.get("HASKAP_SCRIPTED_TOKENS") or 1)
    return {"prompt_tokens": 10 * scale, "completion_tokens": 5 * scale,
            "total_tokens": 15 * scale}


# A litellm ModelResponse whose one choice calls `tool_name` with `arguments` (as JSON).
def tool_call(tool_name: str, arguments: dict, model: str = "m"):
    from litellm.types.utils import Choices, ModelResponse
    from litellm.types.utils import Message as LMessage

    return ModelResponse(
        id="r",
        choices=[Choices(
            index=0, finish_reason="tool_calls",
            message=LMessage(role="assistant", content=None, tool_calls=[{
                "id": "c1", "type": "function",
                "function": {"name": tool_name, "arguments": json.dumps(arguments)},
            }]),
        )],
        model=model,
        usage=_usage(),
    )


# A litellm ModelResponse whose one choice is a plain text answer.
def text(content: str, model: str = "m"):
    from litellm.types.utils import Choices, ModelResponse
    from litellm.types.utils import Message as LMessage

    return ModelResponse(
        id="r", model=model,
        choices=[Choices(index=0, finish_reason="stop",
                         message=LMessage(role="assistant", content=content))],
        usage=_usage(),
    )
