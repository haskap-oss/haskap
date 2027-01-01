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
# Used by: harness.runtime.jail, harness.runtime.sandbox, harness.entries.remote_agent (on a machine, from its kit);
#   tests/runtime/test_jail_tie.py. Standard library only.

from __future__ import annotations

import os
from collections.abc import Sequence

# Where the starting process's file (statm: how much memory it has, in pages) is bound in the jail.
INSIDE = "/run/haskap-is-running"
# (``read`` is sh's own: no program is started. The fields of /proc/1/stat: number, "(bwrap)", state.)
SCRIPT = ('while read -r _ _ s _ </proc/1/stat && [ "$s" != S ]; do :; done; '
          '[ "$s" = S ] && read -r s _ <"$0" && [ "$s" != 0 ] && exec "$@"; exit 125')


# Returns: The bwrap arguments a jail of this process's needs for ``started``; after what makes its /run.
def bind() -> tuple[str, ...]:
    return ("--ro-bind", f"/proc/{os.getpid()}/statm", INSIDE)


# Returns: What bubblewrap starts in place of ``run``.
def started(run: Sequence[str]) -> list[str]:
    return ["/bin/sh", "-c", SCRIPT, INSIDE, *run]
