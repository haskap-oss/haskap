# harness/runtime/env_exec.py
# Purpose: Starts a jail's program with its environment read from a file descriptor, so the
#   jail's own processes (bubblewrap as pid 1, and this one before it becomes the program)
#   never carry that environment, grant tokens included, in the environment they were started
#   with, which any process of the same user could read at /proc/<pid>/environ. The broker
#   writes the environment as JSON into a pipe whose read end the jail inherits; this reads it
#   to its end, closes it, and replaces itself with the program, given exactly that
#   environment (read_env: also used by the forwarders, harness.subscription.claude_forward
#   and harness.runtime.netjail_forward, which start the program the same way).
# Used by: harness.runtime.jail (bound into a jail without a way out at ENV_EXEC_INSIDE and run
#   by the system Python with -I); the forwarders copy read_env. Standard library only.
#
#   python3 -I env_exec.py FD -- COMMAND [ARGS...]

import json
import os
import sys


# Returns: The environment (str to str) written as JSON to descriptor ``fd``, read to its end;
#   the descriptor is closed.
# Errors: SystemExit when it is not a JSON object of strings.
def read_env(fd: int) -> dict:
    chunks = []
    try:
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(fd)
    try:
        env = json.loads(b"".join(chunks) or b"{}")
    except ValueError:
        raise SystemExit("env_exec: the environment given is not JSON") from None
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                            for k, v in env.items()):
        raise SystemExit("env_exec: the environment given is not an object of strings")
    return env


def main(argv: list[str]) -> None:
    # No core dump from the program it becomes (it would hold the jail's memory, tokens
    # included); soft and hard, so it cannot raise it again.
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if len(argv) < 3 or argv[1] != "--":
        raise SystemExit("usage: env_exec.py FD -- COMMAND [ARGS...]")
    env = read_env(int(argv[0]))
    command = argv[2:]
    # Found on the given environment's PATH, as bubblewrap finds a jail's command.
    os.execvpe(command[0], command, env)


if __name__ == "__main__":
    main(sys.argv[1:])
