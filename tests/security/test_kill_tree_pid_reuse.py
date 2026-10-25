# tests/security/test_kill_tree_pid_reuse.py
# Purpose: Checks that switchgate.kill_tree leaves alone a pid that another process took
#   between the tree scan and the signal.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys

from harness.runtime import switchgate


# A process listed in the scan as the runtime's child whose start time no longer matches
# when it is signalled (its pid was reused) survives; the runtime itself is ended.
def test_a_reused_child_pid_is_not_signalled(monkeypatch):
    runtime = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                               start_new_session=True)
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                 start_new_session=True)
    try:
        monkeypatch.setattr(switchgate, "_children", lambda: {runtime.pid: [bystander.pid]})
        real = switchgate._start_time
        seen: set[int] = set()

        # The first read of the bystander's start time is the earlier process's.
        def start_time(pid):
            if pid == bystander.pid and pid not in seen:
                seen.add(pid)
                return "1"
            return real(pid)

        monkeypatch.setattr(switchgate, "_start_time", start_time)
        switchgate.kill_tree(runtime, wait=5.0)
        assert runtime.returncode is not None
        assert bystander.poll() is None
    finally:
        for p in (runtime, bystander):
            if p.poll() is None:
                p.kill()
                p.wait()
