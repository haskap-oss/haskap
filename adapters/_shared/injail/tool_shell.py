#!/usr/bin/python3 -I
# adapters/_shared/injail/tool_shell.py
# Purpose: The command prefix of a host agent's shell (Claude Code's CLAUDE_CODE_SHELL_PREFIX):
#   each shell command the agent runs (already checked by Haskap's PreToolUse hook) starts here,
#   which gives it its tools' own routes to their providers and none of the agent's own grant,
#   then runs it unchanged:
#   * each variable a skill pack's tool route sets that the agent's own client also reads (a
#     pack's ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL on a Claude Code host) reaches the agent
#     only as HASKAP_TOOL__<name> (harness.entries.run.with_routes), so its own client never
#     takes it for its own; here it is given to the command under its own name;
#   * the variables HASKAP_CLIENT_ONLY names (the agent's own grant, ANTHROPIC_AUTH_TOKEN) are
#     left out, so a tool in the command never sends the agent's grant for its own.
#   The command is run as the agent gives it: one argument is a shell command line, run by
#   /bin/bash -c; several are a program and its arguments.
# Used by: adapters/claude_code_adapter/runner.py (CLAUDE_CODE_SHELL_PREFIX). Standard library
#   only, run with the system python and -I.

import os
import sys

PREFIX = "HASKAP_TOOL__"


def main(argv: list[str]) -> int:
    env = dict(os.environ)
    for k in [k for k in env if k.startswith(PREFIX)]:
        name = k[len(PREFIX):]
        value = env.pop(k)
        if name:
            env[name] = value
    for name in env.pop("HASKAP_CLIENT_ONLY", "").split(","):
        if name.strip():
            env.pop(name.strip(), None)
    if not argv:
        sys.stderr.write("tool_shell: no command given\n")
        return 2
    cmd = ["/bin/bash", "-c", argv[0]] if len(argv) == 1 else argv
    os.execve(cmd[0] if os.path.isabs(cmd[0]) else _which(cmd[0], env), cmd, env)
    return 1


# Returns: ``name`` found on ``env``'s PATH (``name`` itself when not found, so exec says why).
def _which(name: str, env: dict) -> str:
    for d in env.get("PATH", "/usr/bin:/bin").split(":"):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return name


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
