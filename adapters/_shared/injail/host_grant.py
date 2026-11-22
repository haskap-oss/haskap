#!/usr/bin/python3 -I
# adapters/_shared/injail/host_grant.py
# Purpose: Prints the run's grant token for an orchestrator's agent wrapper whose environment
#   lost it (adapters/_shared/host_agents.py wrapper_text): an orchestrator that hands its
#   agents a filtered environment of its own (Bernstein's allow-list) drops HASKAP_HOST_GRANT,
#   which the wrapper reads its grant from. This reads it from the nearest of its own
#   ancestors that holds it (/proc/<pid>/environ, up the parent chain): the orchestrator's
#   process, which Haskap started with it. It finds it only where that ancestor's environment
#   could be read anyway: never from a command an agent runs, which is in a Landlock domain of
#   its own below the orchestrator's (injail/confine.py) and lacks the variable itself.
#   Prints nothing when no ancestor holds it (the agent's client then fails to authenticate).
# Used by: the wrappers host_agents writes. Standard library only, run with the system python
#   and -I.
#
#   python3 -I host_grant.py NAME

import os
import sys


def _parent(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return int(fh.read().rpartition(b")")[2].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


# Returns: The value of ``name`` in the start environment of the nearest ancestor holding it,
#   or "".
def find(name: str) -> str:
    want = name.encode() + b"="
    pid = _parent(os.getpid())
    for _ in range(64):
        if pid <= 1:
            break
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                for entry in fh.read().split(b"\0"):
                    if entry.startswith(want):
                        return entry[len(want):].decode("utf-8", "replace")
        except OSError:
            pass
        pid = _parent(pid)
    return ""


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: host_grant.py NAME")
    sys.stdout.write(find(sys.argv[1]))
