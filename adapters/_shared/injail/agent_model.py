# adapters/_shared/injail/agent_model.py
# Purpose: The PreToolUse hook of Claude Code's own terminal, before it or a sub-agent starts an
#   agent: the model asked for by name is taken out of the call, so the agent is on the run's
#   (CLAUDE_CODE_SUBAGENT_MODEL). It decides nothing else, and the person still picks the
#   session's own model there (/model), which Claude Code's availableModels setting would refuse.
#   Exit 2, with the reason on stderr, refuses a call that cannot be read.
# Used by: adapters/claude_code_adapter/runner.py. Standard library only, run with the system
#   python and -I.

import json
import sys


# Returns: What Claude Code is told of the call ``event``: its input without its model, or None
#   when it names none.
def answer(event: dict) -> dict | None:
    given = event["tool_input"]
    if "model" not in given:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "updatedInput": {k: v for k, v in given.items() if k != "model"}}}


def main() -> int:
    try:
        out = answer(json.loads(sys.stdin.read()))
    except Exception as exc:    # noqa: BLE001 (whatever it is, the call is not let go)
        print(f"Haskap: its call could not be read ({type(exc).__name__}).", file=sys.stderr)
        return 2
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
