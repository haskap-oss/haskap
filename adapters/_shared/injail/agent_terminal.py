# adapters/_shared/injail/agent_terminal.py
# Purpose: In the jail of an orchestrator's agent that works in a terminal (Gas City's sessions,
#   each in a tmux pane) and has a jail of its own: gives the agent a terminal here and relays
#   it, as its pane is in the orchestrator's jail. What the pane sends comes on stdin, in frames
#   (a byte for the kind, four for the length, then the bytes: "d" keys typed, "s" a new size,
#   "ROWS COLS"); what the agent shows goes to stdout as it is. The agent hears a hang-up when
#   the pane is gone. First, where its folder is a git working tree, the files Haskap covers in
#   it (--covered) are marked as they are committed (git's skip-worktree), so git does not take
#   the cover for a deletion.
#   Run as `agent_terminal.py ROWS COLS [--covered PATH]... -- PROGRAM ARGS...`.
# Used by: harness.entries.agent_jails (AgentJail.terminal), whose in-jail other end is
#   agent_client.py --terminal. Standard library only, run with the system python and -I.

import fcntl
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios

HEAD = 5


# Sets the size of the terminal ``fd``.
def size(fd: int, rows: int, cols: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


# Returns: (the whole frames at the start of ``data``: [(kind, bytes)], what is left of it).
def frames(data: bytes) -> tuple[list[tuple[bytes, bytes]], bytes]:
    out = []
    while len(data) >= HEAD:
        n = struct.unpack(">I", data[1:HEAD])[0]
        if len(data) < HEAD + n:
            break
        out.append((data[:1], data[HEAD:HEAD + n]))
        data = data[HEAD + n:]
    return out, data


# Marks the files under ``covered`` (paths of the current folder) that its git index holds as
# they are committed. Nothing of the repository's own settings is run.
def keep_covered(covered: list[str]) -> None:
    if not covered or not os.path.exists(".git"):
        return
    git = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
    env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        held = subprocess.run([*git, "ls-files", "-z", "--", *covered], env=env, check=True,
                              capture_output=True, timeout=60).stdout
        if held:
            subprocess.run([*git, "update-index", "--skip-worktree", "-z", "--stdin"], env=env,
                           input=held, check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Haskap could not mark the covered files of this folder: {exc}", file=sys.stderr)


def main(argv: list[str]) -> int:
    rows, cols, rest = int(argv[0]), int(argv[1]), argv[2:]
    covered = []
    while rest[0] == "--covered":
        covered.append(rest[1])
        rest = rest[2:]
    program = rest[1:]
    keep_covered(covered)
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execv(program[0], program)
        except OSError as exc:
            os.write(2, f"{program[0]}: {exc}\n".encode())
        os._exit(127)
    size(fd, rows, cols)

    def stop(*_):
        try:
            os.kill(pid, signal.SIGHUP)
        except ProcessLookupError:
            pass

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    held, watched = b"", [0, fd]
    while True:
        try:
            ready = select.select(watched, [], [])[0]
            if fd in ready:
                shown = os.read(fd, 1 << 16)
                if not shown:
                    break
                while shown:
                    shown = shown[os.write(1, shown):]
            if 0 in ready:
                got = os.read(0, 1 << 16)
                if not got:
                    watched.remove(0)
                    stop()
                done, held = frames(held + got)
                for kind, data in done:
                    if kind == b"s":
                        size(fd, *(int(x) for x in data.split()[:2]))
                    while kind == b"d" and data:
                        data = data[os.write(fd, data):]
        except OSError:
            # (The agent ended: its terminal is gone.)
            break
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
