# tests/support/procs.py
# Purpose: Lists the processes a test started, read from /proc (on Windows its process table).
# Used by: tests/conftest.py (codex_runtimes), tests/delegation/test_delegation_stop.py, tests/execution/test_launch_contract.py,
#   tests/subscriptions/test_claude_runtime.py, tests/support/claude_fixture.py,
#   tests/support/run_diag.py and 12 other test modules.
# For the checks that what a test started has ended. They count only this process's
# descendants (or, with `holding`, processes whose arguments name the test's own directory),
# so processes started by another test process running at the same time are not counted.

from __future__ import annotations

import os
import sys
from pathlib import Path


# Maps every readable process to its argv (empty arguments dropped).
# Returns: pid to argv list; processes that exit while being read are skipped.
def commands() -> dict[int, list[str]]:
    out = {}
    if sys.platform == "win32":
        # Windows keeps a process's command line as one string: it is the one argument here.
        from harness.platform.windows import windows_process

        for pid in windows_process.pids():
            line = windows_process.cmdline(pid)
            if line:
                out[pid] = [line]
        return out
    if not os.path.isdir("/proc"):
        # macOS has no /proc: nothing is listed (the native suites check their own processes).
        return out
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        out[int(pid)] = [a for a in argv if a]
    return out


# Maps every readable process to its parent pid, read from /proc/<pid>/stat.
def _parents() -> dict[int, int]:
    out = {}
    if sys.platform == "win32":
        from harness.platform.windows import windows_process

        return dict(windows_process.parents())
    if not os.path.isdir("/proc"):
        return out
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        out[int(pid)] = int(stat.rsplit(")", 1)[1].split()[1])
    return out


# Returns every process below `roots` (default: this process), not the roots themselves.
def descendants(*roots: int) -> set[int]:
    roots = set(roots or (os.getpid(),))
    parent_of = _parents()

    # Whether `pid` has one of `roots` as an ancestor; stops at pid 1 or on a parent-pid cycle.
    def below(pid: int) -> bool:
        seen = set()
        while pid > 1 and pid not in seen:
            seen.add(pid)
            pid = parent_of.get(pid, 0)
            if pid in roots:
                return True
        return False

    return {pid for pid in parent_of if below(pid)}


# Whether `pid` has exited and only waits to be reaped (state Z): it runs nothing and holds
# nothing (for example an earlier test's child whose Popen has not waited for it yet).
# Returns: False when the process is gone or its stat cannot be read.
def _zombie(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


# Lists the Codex app-servers below this process (the confined runtime's bwrap processes and
# the runtime itself: every process whose arguments name a codex binary and ``app-server``).
# Returns: pid to (start time in clock ticks since boot, argv); zombies left out.
def codex_runtimes() -> dict[int, tuple[int, list[str]]]:
    out = {}
    for pid, argv in started_here().items():
        if sys.platform == "win32":
            # Its command line is one string (commands): Codex's program, then app-server; its
            # creation time (Windows has no /proc).
            import re

            from harness.platform.windows import windows_process

            if not re.search(r'(?i)[\\/]codex(?:\.exe)?"?\s+app-server(?:\s|$)', argv[0]):
                continue
            got = windows_process.stat(pid)
            if got is None:
                continue
            out[pid] = (int(got["start"]), argv)
            continue
        if "app-server" not in argv or not any(os.path.basename(a) == "codex" for a in argv):
            continue
        try:
            start = int(Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()[19])
        except (OSError, IndexError, ValueError):
            continue
        out[pid] = (start, argv)
    return out


# Lists this process's descendants and, with `holding`, every process whose arguments name
# that path together with the processes below them.
# Returns: pid to argv; zombies are left out because nothing of them runs.
def started_here(holding: Path | None = None) -> dict[int, list[str]]:
    argvs = commands()
    roots = {os.getpid()}
    if holding is not None:
        roots |= {pid for pid, argv in argvs.items() if any(str(holding) in a for a in argv)}
    mine = descendants(*roots) | (roots - {os.getpid()})
    return {pid: argvs[pid] for pid in mine if pid in argvs and not _zombie(pid)}
