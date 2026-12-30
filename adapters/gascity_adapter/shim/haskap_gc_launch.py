# adapters/gascity_adapter/shim/haskap_gc_launch.py
# Purpose: Whether a line Gas City runs by `sh -c` is its own start of a session whose first prompt is
#   long: it writes the prompt to a file and has tmux run `sh -c '<read the file, remove it,
#   exec the agent with it>'` (internal/runtime/tmux/adapter.go longPromptCommand). With a pack of
#   the project's own, the `sh` it finds runs each line through Haskap's checked shell without the
#   run's grant (adapters/gascity_adapter/own_pack.py checked_sh), and an agent started so could not
#   reach its model. This runs such a line, and only one in exactly that form whose program is one
#   of Haskap's agent wrappers and that has nothing for a shell to work out, as tmux's other
#   starts are run: by /bin/sh, with the grant that wrapper gives its agent alone. Every other line
#   goes to the checked shell.
#   Run as `haskap_gc_launch.py CHECKED_SHELL -c LINE [ARGS...]`, which it becomes.
# Used by: the `sh` own_pack.checked_sh writes; tests/entries/test_gascity_pack_folders.py. Standard
#   library only, run with the system python and -I.

import os
import re
import sys

# The commands of Haskap's agent wrappers (adapters/_shared/host_agents.py COMMANDS) a city starts.
AGENTS = ("claude", "codex", "gemini", "opencode", "pi", "copilot", "kimi")
# One word of a command line that a shell takes as it is written.
_WORD = r"""(?:[\w./:=@%+,-]|'[^']*'|\\'|"[^"$`\\]*")+"""
_START = re.compile(
    rf"""__gc_prompt="\$\(cat (?P<file>{_WORD}) && printf \.\)"; __gc_status=\$\?; """
    r"""rm -f (?P=file); \[ "\$__gc_status" -eq 0 \] \|\| exit "\$__gc_status"; """
    r"""__gc_prompt="\$\{__gc_prompt%\.\}"; """
    rf"""exec (?:{'|'.join(AGENTS)})(?: {_WORD})* "\$__gc_prompt\"""", re.ASCII)


# Returns: Whether ``line`` is that start of an agent.
def starts_agent(line: str) -> bool:
    return _START.fullmatch(line) is not None


if __name__ == "__main__":
    shell, rest = sys.argv[1], sys.argv[2:]
    program = "/bin/sh" if len(rest) == 2 and rest[0] == "-c" and starts_agent(rest[1]) else shell
    os.execv(program, [program, *rest])
