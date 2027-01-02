# harness/runtime/jail_tie.py
# Purpose: Keeps a jail from outliving the process that starts it. bubblewrap's --die-with-parent ends a jail with
#   that process, but each of its two processes asks for that only once it runs, and the inner one (pid 1 of the
#   jail) only after everything is mounted and the jail's program is started: when the starting process is killed in
#   those first milliseconds, nothing ends the jail, and its program goes on with nobody watching it.
#   So the first thing a jail runs waits until pid 1 has asked (it then does nothing but wait for its program, which
#   its state in /proc says), and only then looks whether the starting process is still there; if not, it ends, and
#   the jail with it. In that order no moment is left between the two: whenever the starting process is killed, it is
#   either seen here, or bubblewrap is told. It then becomes the program: no process more, and about a millisecond.
#   That process is seen by a file of its own in /proc, bound read-only: once it is killed it has no memory there,
#   once its own parent has taken note of that the file cannot be read, and a process that is given the same number
#   later has another file.
#   In the same way the outer process of the two may be killed alone, by a stop in the middle of a start: the inner one
#   then never hears of it, and the program would go on though Haskap was told that it ended. So it is looked at too:
#   the inner one's own file in /proc says who its parent is, and once the outer one is gone that is one of the
#   processes above Haskap, or Haskap itself. (Where bubblewrap has more rights than who calls it, another process
#   of its own puts the file there and is gone by then: nothing is read, and this part is left out.)
#   Not helped: killed before it has told the inner one to begin, the outer one leaves that waiting for ever
#   (bubblewrap 0.11.1); none of the jail's programs has been started then.
# Used by: harness.runtime.jail, harness.runtime.sandbox, harness.entries.remote_agent (on a machine, from its kit);
#   tests/runtime/test_jail_tie.py. Standard library only.

from __future__ import annotations

import os
from collections.abc import Sequence

# Where the starting process's file (statm: how much memory it has, in pages) is bound in the jail, and pid 1's own as
# it is seen outside (stat: number, "(bwrap)", state, its parent's number).
INSIDE, ABOVE = "/run/haskap-is-running", "/run/haskap-is-started-by"
# ($0 is INSIDE and $1 the numbers pid 1's parent has once the outer bubblewrap is gone, a space around each. ``read`` is
# sh's own: no program is started. The fields of /proc/1/stat: number, "(bwrap)", state.)
SCRIPT = ('over=$1; shift; while read -r _ _ s _ </proc/1/stat && [ "$s" != S ]; do :; done; '
          '[ "$s" = S ] && read -r s _ <"$0" && [ "$s" != 0 ] || exit 125; '
          '{ read -r _ _ _ up _ <' + ABOVE + '; } 2>/dev/null && case $over in *" $up "*) exit 125;; esac; exec "$@"')


# Returns: The number of this process and of each above it, as SCRIPT takes them.
def _over() -> str:
    found, pid = [], os.getpid()
    while pid > 1 and pid not in found:
        found.append(pid)
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
                pid = int(f.read().rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return " ".join(["", *map(str, found), "1", "0", ""])


# Returns: The bwrap arguments a jail of this process's needs for ``started``; after what makes its /run.
def bind() -> tuple[str, ...]:
    return ("--ro-bind", f"/proc/{os.getpid()}/statm", INSIDE, "--ro-bind", "/proc/self/stat", ABOVE)


# Returns: What bubblewrap starts in place of ``run``.
def started(run: Sequence[str]) -> list[str]:
    return ["/bin/sh", "-c", SCRIPT, INSIDE, _over(), *run]
