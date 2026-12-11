#!/usr/bin/python3 -I
# adapters/_shared/injail/tool_shell.py
# Purpose: The command prefix of a host agent's shell (Claude Code's CLAUDE_CODE_SHELL_PREFIX),
#   or an agent's shell itself (goose's GOOSE_SHELL):
#   each shell command the agent runs (already checked by Haskap's PreToolUse hook) starts here,
#   which gives it its tools' own routes to their providers and none of the agent's own grant,
#   then runs it unchanged:
#   * each variable a skill pack's tool route sets that the agent's own client also reads (a
#     pack's ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL on a Claude Code host) reaches the agent
#     only as HASKAP_TOOL__<name> (harness.entries.run.with_routes), so its own client never
#     takes it for its own; here it is given to the command under its own name;
#   * the variables HASKAP_CLIENT_ONLY names (the agent's own grant, ANTHROPIC_AUTH_TOKEN, and
#     an orchestrator's that started it: adapters/_shared/host_agents.py) are left out first,
#     so a tool in the command never sends a grant for its own (a route of the same name is
#     then given as the tool's);
#   * the command runs in a Landlock domain of its own (confine.py), so it cannot read the
#     agent's start environment or memory, nor pid 1's or the forwarder's, through /proc.
#   The command is run as the agent gives it: one argument is a shell command line, run by
#   /bin/bash -c; several starting with an option are a shell's (`-c line`, as an agent runs
#   its shell), given to /bin/bash; otherwise a program and its arguments.
# Used by: adapters/claude_code_adapter/runner.py (CLAUDE_CODE_SHELL_PREFIX),
#   adapters/goose_adapter/runner.py (GOOSE_SHELL). Standard library only, run with the system
#   python and -I.
#   Its native form, haskap-helper (native/helpers/src/tool_shell.rs), does exactly what this does and is started in
#   its place where it is built (injail/helper_bin.py): this script is the reference, and a
#   change here is a change there too (tests/entries/test_native_helpers.py compares them;
#   the binary runs this script instead while they differ).

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import confine

PREFIX = "HASKAP_TOOL__"


def main(argv: list[str]) -> int:
    env = dict(os.environ)
    # The grants first (a route of the same name, given next, is the tool's own).
    for name in env.pop("HASKAP_CLIENT_ONLY", "").split(","):
        if name.strip():
            env.pop(name.strip(), None)
    for k in [k for k in env if k.startswith(PREFIX)]:
        name = k[len(PREFIX):]
        value = env.pop(k)
        if name:
            env[name] = value
    # One argument: a command line. Started as a shell (goose's GOOSE_SHELL, Codex's login
    # shell, OpenCode's shell: `shell -c line`, or no arguments at all): bash with those
    # options. Otherwise a program and its arguments.
    if not argv:
        cmd = ["/bin/bash"]
    elif len(argv) == 1:
        cmd = ["/bin/bash", "-c", argv[0]]
    elif argv[0].startswith("-"):
        cmd = ["/bin/bash", *argv]
    else:
        cmd = argv
    # In a Landlock domain of its own, so the command cannot read the agent's (or pid 1's, or
    # the forwarder's) environment or memory through /proc (confine.py).
    env[confine.CONFINED_ENV] = str(_confine())
    os.execve(cmd[0] if os.path.isabs(cmd[0]) else _which(cmd[0], env), cmd, env)
    return 1


# Returns: The Landlock ABI the command is confined with, 0 when this kernel cannot (the
#   command still runs: its entry's Risk line says what that leaves open).
def _confine() -> int:
    try:
        return confine.restrict()
    except OSError as exc:
        sys.stderr.write(f"tool_shell: not confined ({exc})\n")
        return 0


# Returns: ``name`` found on ``env``'s PATH (``name`` itself when not found, so exec says why).
def _which(name: str, env: dict) -> str:
    for d in env.get("PATH", "/usr/bin:/bin").split(":"):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return name


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
