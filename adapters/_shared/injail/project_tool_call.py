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
#   "call"}), set by Haskap in the agent's own environment as it starts. On Windows the checked
#   shell is Haskap's checked PowerShell (injail/checked_powershell.py), given the line with
#   -Command as a child whose status is this one's (Windows has no exec, and os.execv there
#   does not quote what it passes).
#   Usage: project_tool_call.py NAME...
# Used by: Gemini CLI and Qwen Code, inside the jail (adapters/gemini_cli_adapter/runner.py,
#   adapters/qwen_code_adapter/runner.py, and Haskap's session-start step for a hosted one,
#   injail/project_session.py). Standard library only.

from __future__ import annotations

import json
import os
import re
import shlex
import sys

REFUSED = 126
# A word PowerShell reads as it is, needing no quotes.
_PLAIN = re.compile(r"[A-Za-z0-9_\-./:=,@+%]+")


# Returns: The PowerShell line running ``call`` (the project's command line) with ``argv``, each
#   quoted as PowerShell reads a single-quoted word where it is not plain.
def powershell_line(call: str, argv: list[str]) -> str:
    return " ".join([call, *(a if _PLAIN.fullmatch(a) else "'" + a.replace("'", "''") + "'"
                             for a in argv)])


# Returns: The status of the project's command run with ``argv`` by the checked shell (on POSIX
#   never: this process becomes it); REFUSED when HASKAP_TOOL_CALL does not name it.
def main(argv: list[str]) -> int:
    try:
        spec = json.loads(os.environ.get("HASKAP_TOOL_CALL") or "")
        shell, call = str(spec["shell"]), str(spec["call"])
    except (ValueError, KeyError, TypeError) as exc:
        sys.stderr.write(f"Haskap could not find the project's tool command ({exc}); nothing "
                         "was run.\n")
        return REFUSED
    if sys.platform == "win32":
        import subprocess

        return subprocess.run([shell, "-Command", powershell_line(call, argv)],
                              check=False).returncode
    os.execv(shell, [shell, "-c", shlex.join([call, *argv])])
    return REFUSED  # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
