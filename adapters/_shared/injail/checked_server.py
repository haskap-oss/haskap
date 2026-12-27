# adapters/_shared/injail/checked_server.py
# Purpose: Haskap's checked server: what a project's own MCP server is started through, inside
#   an agent's jail (Roo Code CLI's .roo/mcp.json servers: adapters/roo_cli_adapter/runner.py
#   wrap_server). As Haskap's checked shell (checked_shell.py), it is given the server's command
#   line (`-c <line>`), asks Haskap's check about it, and runs it only when allowed, in bash with
#   no profile or rc file, in a Landlock domain of its own and without the agent's grant
#   (confine.py): so the server and every program it starts can read neither the agent's start
#   environment nor its memory. Then, unlike the checked shell, it marks the server's process
#   tree for the exec check (mark): a seccomp filter of its own that allows every call, which no
#   process can take off and every process it starts inherits, so the jail's exec check
#   (harness.runtime.execve_guard, started by the broker for a launch whose LaunchPlan has
#   exec_check_marked) checks each program the server or anything it starts runs, before it
#   runs, and refuses what Haskap's check refuses (the jail's own commands are only recorded
#   there, as before). Where the kernel has no seccomp filters (or the computer is not Linux) it
#   says so on its standard error and the server still runs, confined.
#   Fails closed as the checked shell does: no risk socket, no answer, a refusal, or no command
#   line runs nothing (exit 126).
#   On Windows the server runs in the pinned BusyBox's sh as the checked shell's lines do
#   (checked_shell.shell_argv and run), and is not marked (no seccomp there).
# Used by: the program adapters/roo_cli_adapter/runner.py writes (write_checked_server), and
#   the one adapters/_shared/host_agents.py writes (write_checked_server: a hosted Claude Code's
#   project MCP servers, injail/claude_project_mcp.py), inside the entry's jail. Standard library only; imports nothing from Haskap but what is beside it.

from __future__ import annotations

import ctypes
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import checked_shell
import confine
import risk_client

# Set in the server's environment once its tree is marked (for its own account; the mark is
# the filter, not this).
MARKED_ENV = "HASKAP_EXEC_MARKED"
_PR_SET_NO_NEW_PRIVS, _PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 38, 22, 2
# BPF_RET | BPF_K, SECCOMP_RET_ALLOW: a filter of one instruction that allows every call.
_RET_K, _RET_ALLOW = 0x06, 0x7FFF0000


class _Fprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


# Marks the calling process, and so every process it becomes or starts, for the exec check: a
# seccomp filter that allows every call (the kernel counts a process's filters in
# /proc/<pid>/status, Seccomp_filters, and none can be taken off), after no_new_privs (which the
# kernel asks of an unprivileged filter).
# ``libc``: the C library, already opened (a caller between its fork and its start).
# Returns: whether it is marked (False where the kernel cannot: not Linux, no seccomp filters).
def mark(libc=None) -> bool:
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = libc or ctypes.CDLL(None, use_errno=True)
        raw = struct.pack("=HBBI", _RET_K, 0, 0, _RET_ALLOW)
        buf = ctypes.create_string_buffer(raw, len(raw))
        prog = _Fprog(1, ctypes.cast(buf, ctypes.c_void_p))
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            return False
        return libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(prog), 0, 0) == 0
    except (OSError, AttributeError):
        return False


# Returns: The exit status of running ``args`` (a shell invocation: -c <line>) when its line is
#   allowed; checked_shell.REFUSED, saying why on stderr, when it is not or there is none.
def main(args: list[str]) -> int:
    at = checked_shell.line_at(args)
    if at is None:
        sys.stderr.write("Haskap's checked server runs only a command line given with -c; "
                         "nothing was run.\n")
        return checked_shell.REFUSED
    line = args[at]
    allowed, reason = risk_client.ask(checked_shell.asked_line(args, at), os.getcwd())
    if not allowed:
        sys.stderr.write(f"Haskap's safety check refused this server's command: "
                         f"{reason or 'no reason given'}\n")
        return checked_shell.REFUSED
    shell = checked_shell.shell_argv(line, args[at + 1:])
    if shell is None:
        sys.stderr.write("Haskap's checked server found no bash to run the server in.\n")
        return checked_shell.REFUSED
    env = confine.without_loader_env(confine.without_client_only(os.environ))
    try:
        env[confine.CONFINED_ENV] = str(confine.restrict())
    except OSError:
        env[confine.CONFINED_ENV] = "0"
    if mark():
        env[MARKED_ENV] = "1"
    else:
        sys.stderr.write("Haskap could not mark this server for its exec check (this kernel "
                         "has no seccomp filters): the programs it starts are not checked one "
                         "by one; it runs confined, without the grant.\n")
    return checked_shell.run(shell, env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
