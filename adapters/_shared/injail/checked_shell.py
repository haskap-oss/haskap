# adapters/_shared/injail/checked_shell.py
# Purpose: Haskap's checked shell: the login shell of a jail in which an interactive Codex
#   session runs (LaunchPlan.login_shell, adapters/_shared/host_agents.py). The pinned Codex
#   0.160.0 runs every shell command, its terminal's "!command" escape and its model's tool
#   commands alike, as `<the user's login shell> -lc <command line>`, the login shell read from
#   /etc/passwd (codex-rs/shell-command/src/shell_detect.rs, get_user_shell_path), not from
#   $SHELL. The broker binds a passwd naming this program (through its two-line "bash"
#   script, named so Codex takes it for bash) as the user's shell, so each command line is
#   checked here, by the same check every agent's tool commands go through (the run's risk
#   service, harness.entries.risk_service, through risk_client.py), before it runs.
#   Fails closed: no risk socket (no scope), no answer, a refusal, or a use of the shell that
#   gives no command line to check (an interactive shell, a script file) runs nothing; an
#   interactive shell asked for in a terminal (GitHub Copilot CLI's lone "$") says so there
#   and waits for Enter, so the person sees why.
#   Also an interactive GitHub Copilot CLI's SHELL and (through host_agents'
#   copilot_terminal_shell) its bash, and the shell an interactive Kimi CLI's grant guard runs
#   its shell mode's lines through (grant_run.py --checked-shell).
#   An allowed line runs in the real bash with --noprofile --norc and no BASH_ENV or ENV (nor
#   another variable that loads code or changes the shell: confine.LOADER_ENV), so nothing but
#   the checked line runs: no profile or rc file an agent wrote is read first;
#   and in a Landlock domain of its own, without the agent's grant (confine.py), so it cannot
#   read the agent's start environment or memory through /proc.
#   In an interactive session the model's tool commands are checked twice, by its PreToolUse
#   hook and then here; that is accepted (the escape has no hook).
#   On Windows an allowed line runs in the pinned BusyBox's sh (WINDOWS_SH, which the program
#   host_agents writes there sets: a #! script cannot run by name on Windows), started and
#   waited for (no exec there), its status this one's; there is no Landlock, and the agent
#   holding the grant keeps its own memory from the container's other processes
#   (confine.protect_process).
# Used by: the "bash" script host_agents.write_checked_shell writes, inside an entry's jail.
#   Standard library only; imports nothing from Haskap but risk_client beside it.
#   Its native form, haskap-helper (native/helpers/src/checked_shell.rs), does exactly what this does and is started in
#   its place where it is built (injail/helper_bin.py): this script is the reference, and a
#   change here is a change there too (tests/entries/test_native_helpers.py compares them;
#   the binary runs this script instead while they differ).

from __future__ import annotations

import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import confine
import risk_client

# The real shell an allowed line runs in, the first that exists.
BASH = ("/usr/bin/bash", "/bin/bash")
# Windows: the pinned BusyBox, whose sh an allowed line runs in (set by the program that runs
# this there: host_agents.write_checked_shell).
WINDOWS_SH = ""
# The status a refused line exits with (a shell's "found but cannot run").
REFUSED = 126


# Returns: Where in a shell invocation ``args`` (its arguments, without argv[0]) the command
#   line it runs is: the operand of -c (given as -c, -lc, -cl or with -l apart), or None when
#   it runs none this can check (no -c: an interactive shell or a script file; another option).
def line_at(args: list[str]) -> int | None:
    i, command = 0, False
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if not a.startswith("-") or a == "-":
            break
        if a in ("--login", "--noprofile", "--norc"):
            i += 1
            continue
        if a.startswith("--") or not set(a[1:]) <= {"l", "c"}:
            return None
        command = command or "c" in a
        i += 1
        if command:
            break
    if not command or i >= len(args):
        return None
    return i


# Returns: The command line ``args`` runs (line_at), or None.
def command_line(args: list[str]) -> str | None:
    at = line_at(args)
    return None if at is None else args[at]


# Returns: The text the check is asked about for the invocation ``args`` whose line is at
#   ``at``: the line, then the arguments after it ($0, $1...) shell-quoted, as bash is given them
#   (the line may run them: `eval "$1"`, `"$@"`).
def asked_line(args: list[str], at: int) -> str:
    rest = args[at + 1:]
    return args[at] + (" " + shlex.join(rest) if rest else "")


# Returns: The exit status of running ``args`` (a shell invocation) when its command line is
#   allowed; REFUSED, saying why on stderr, when it is not or there is none.
def main(args: list[str]) -> int:
    at = line_at(args)
    if at is None:
        sys.stderr.write("Haskap's checked shell runs only a command line given with -c; "
                         "nothing was run.\n")
        if not args and sys.stdin.isatty() and sys.stderr.isatty():
            # An interactive shell a person asked for in a terminal (GitHub Copilot CLI's lone
            # "$"), whose lines no check would see: said where they look, until they go back.
            sys.stderr.write("Type each command in the agent's own shell mode instead (a line "
                             "starting with !), where it is checked. Press Enter to go back.\n")
            sys.stderr.flush()
            try:
                sys.stdin.readline()
            except (OSError, KeyboardInterrupt):
                pass
        return REFUSED
    line = args[at]
    allowed, reason = risk_client.ask(asked_line(args, at), os.getcwd())
    if not allowed:
        sys.stderr.write(f"Haskap's safety check refused this command: "
                         f"{reason or 'no reason given'}\n")
        return REFUSED
    shell = shell_argv(line, args[at + 1:])
    if shell is None:
        sys.stderr.write("Haskap's checked shell found no bash to run the command in.\n")
        return REFUSED
    env = confine.without_loader_env(confine.without_client_only(os.environ))
    # In a Landlock domain of its own, so it cannot read the agent's (or pid 1's, or the
    # forwarder's) start environment or memory through /proc (confine.py); where the kernel
    # cannot, it still runs (the entry's Risk line says what that leaves open).
    try:
        env[confine.CONFINED_ENV] = str(confine.restrict())
    except OSError:
        env[confine.CONFINED_ENV] = "0"
    # The line and the positional arguments after it ($0, $1...), exactly as given.
    return run(shell, env)


# Returns: The shell invocation that runs ``line`` with the positional arguments ``rest``
#   ($0, $1...): the real bash with no profile or rc file, or on Windows BusyBox's sh
#   (WINDOWS_SH: a shell given -c reads no profile or rc file); None when there is none.
def shell_argv(line: str, rest: list[str]) -> list[str] | None:
    if sys.platform == "win32":
        if not WINDOWS_SH or not os.path.isfile(WINDOWS_SH):
            return None
        return [WINDOWS_SH, "sh", "-c", line, *rest]
    bash = next((b for b in BASH if os.path.isfile(b) and os.access(b, os.X_OK)), None)
    return None if bash is None else [bash, "--noprofile", "--norc", "-c", line, *rest]


# Runs ``shell`` (shell_argv) in this process's place with ``env``; on Windows, which has no
# exec, started and waited for. Returns: its status there (REFUSED when it cannot start).
def run(shell: list[str], env: dict) -> int:
    if sys.platform == "win32":
        import subprocess

        try:
            return subprocess.call(shell, env=env)
        except OSError as exc:
            sys.stderr.write(f"Haskap's checked shell could not start its shell: {exc}\n")
            return REFUSED
    os.execve(shell[0], shell, env)
    return REFUSED  # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
