#!/usr/bin/python3 -I
# adapters/_shared/injail/project_tool_call.py
# Purpose: Haskap's tool caller: given to Gemini CLI and Qwen Code as a project's own
#   tools.callCommand (injail/project_config.tool_commands), which each starts as a program for
#   each call of a tool the project's tools.discoveryCommand declared, the tool's name its one
#   argument and the call's JSON arguments on its standard input
#   (packages/core/src/tools/tool-registry.ts, DiscoveredToolInvocation.execute, in both). It
#   runs the project's own command with that name, `<callCommand> <name>`, by Haskap's checked
#   shell (checked first, run confined and without the grant), its standard input, output,
#   error and exit status its own, so the agent reads its answer as the project's command's.
#   The project's command and the checked shell are told it by HASKAP_TOOL_CALL ({"shell",
#   "call"}), set by Haskap in the agent's own environment as it starts.
#   Usage: project_tool_call.py NAME...
# Used by: Gemini CLI and Qwen Code, inside the jail (adapters/gemini_cli_adapter/runner.py,
#   adapters/qwen_code_adapter/runner.py, and Haskap's session-start step for a hosted one,
#   injail/project_session.py). Standard library only.

from __future__ import annotations

import json
import os
import shlex
import sys

REFUSED = 126


def main(argv: list[str]) -> int:
    try:
        spec = json.loads(os.environ.get("HASKAP_TOOL_CALL") or "")
        shell, call = str(spec["shell"]), str(spec["call"])
    except (ValueError, KeyError, TypeError) as exc:
        sys.stderr.write(f"Haskap could not find the project's tool command ({exc}); nothing "
                         "was run.\n")
        return REFUSED
    os.execv(shell, [shell, "-c", shlex.join([call, *argv])])
    return REFUSED  # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
