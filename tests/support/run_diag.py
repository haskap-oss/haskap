# tests/support/run_diag.py
# Purpose: Shows what a scripted run was doing when a test gave up waiting for it (thread and task stacks).
# Used by: tests/delegation/test_delegation_stop.py (collect); the scripted CLI written by
#   tests/support/standin.py calls install at start.
# When HASKAP_JOURNEY_DIAG names a directory, SIGUSR1 then writes every thread's Python stack and
# every asyncio task's to `<pid>.py.txt` there, and SIGUSR2 every thread's stack from C
# (faulthandler) to `<pid>.c.txt`, which works even when no Python code can run. `collect` sends
# both to a run and returns what was written, with the run's process tree, for a test's failure
# message.

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

ENV = "HASKAP_JOURNEY_DIAG"


# Installs the SIGUSR1 and SIGUSR2 handlers when HASKAP_JOURNEY_DIAG is set; does nothing otherwise.
# Side effects: creates the directory and opens `<pid>.c.txt` for the process's life.
def install() -> None:
    where = os.environ.get(ENV, "")
    if not where or not hasattr(signal, "SIGUSR1"):        # Windows has no SIGUSR1 or SIGUSR2
        return
    import faulthandler

    d = Path(where)
    d.mkdir(parents=True, exist_ok=True)
    # Kept open for the process's life: faulthandler writes to its fd.
    c_out = open(d / f"{os.getpid()}.c.txt", "w", encoding="utf-8")  # noqa: SIM115
    faulthandler.register(signal.SIGUSR2, file=c_out, all_threads=True)

    # The SIGUSR1 handler: appends every thread's stack and the running loop's tasks to `<pid>.py.txt`.
    def dump(signum, frame) -> None:
        import asyncio
        import sys
        import threading
        import traceback

        names = {t.ident: t.name for t in threading.enumerate()}
        with open(d / f"{os.getpid()}.py.txt", "a", encoding="utf-8") as out:
            out.write(f"== {time.strftime('%H:%M:%S')} threads\n")
            for ident, f in sys._current_frames().items():
                out.write(f"-- thread {names.get(ident, ident)}\n")
                out.write("".join(traceback.format_stack(f)))
            loop = asyncio._get_running_loop()
            if loop is not None:
                tasks = asyncio.all_tasks(loop)
                out.write(f"== {len(tasks)} tasks\n")
                for t in tasks:
                    out.write(f"-- {t!r}\n")
                    t.print_stack(file=out)

    signal.signal(signal.SIGUSR1, dump)


# Asks run `proc` (a subprocess.Popen of this process) for its stacks (both signals, `wait` seconds
# in all) and reads them from `where`. The signals go through a pidfd taken while the run is still
# this process's unreaped child (testroot.signal_child), never to a process that took its pid:
# SIGUSR1 and SIGUSR2 end a process that has no handler for them.
# Returns: the process tree below the run and both files' last 60000 characters (or "(none)"); a
#   note when the run cannot be signalled.
def collect(proc, where: Path, *, wait: float = 3.0) -> str:
    from tests.support import procs, testroot

    pid = proc.pid
    if not hasattr(signal, "SIGUSR1"):
        # Windows: no signal asks a process for its stacks (signal_child would end it).
        return f"(the run {pid} could not be asked: Windows has no SIGUSR1 or SIGUSR2)"
    for sig in (signal.SIGUSR1, signal.SIGUSR2):
        if not testroot.signal_child(proc, sig, group=False):
            return f"(the run {pid} could not be asked: it has ended)"
        time.sleep(wait / 2)
    argvs = procs.commands()
    tree = "\n".join(f"{p}: {' '.join(argvs.get(p, []))[:200]}"
                     for p in sorted(procs.descendants(pid)))
    parts = [f"process tree below {pid}:\n{tree or '(none)'}"]
    for name in (f"{pid}.py.txt", f"{pid}.c.txt"):
        path = Path(where) / name
        parts.append(f"{name}:\n" + (path.read_text(encoding="utf-8")[-60000:] if path.exists() else "(none)"))
    return "\n\n".join(parts)
