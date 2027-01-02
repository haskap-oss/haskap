# tests/support/turns.py
# Purpose: Counts how often a call lets Python's other threads go first. Each time it does beside a thread that only
#   calculates, it waits a whole switch interval for its turn: a call that lets go once a file takes seconds for a list
#   that is made in milliseconds.
# Used by: tests/record/test_unified_library.py, tests/security/test_foreign_record_paths.py, tests/ui/test_projects.py,
#   tests/platform/test_native_library.py.

from __future__ import annotations

import sys
import threading
import time

# (Long beside what the calls here take themselves, so that the time they take says how often they waited.)
INTERVAL = 0.02


# Returns: How many times ``call`` waited for its turn beside a thread that never pauses, the least of ``times`` calls
#   (``before`` is called ahead of each, and not counted).
def waited(call, before=lambda: None, times: int = 3) -> int:
    ended, began = threading.Event(), threading.Event()

    def work():
        n = 0
        while not ended.is_set():
            n += 1
            began.set()

    usual = sys.getswitchinterval()
    other = threading.Thread(target=work, daemon=True)
    found = []
    try:
        for _ in range(times):
            before()
            if not other.is_alive():
                other.start()
                began.wait(10)
            sys.setswitchinterval(INTERVAL)
            start = time.perf_counter()
            call()
            found.append(round((time.perf_counter() - start) / INTERVAL))
            sys.setswitchinterval(usual)
    finally:
        sys.setswitchinterval(usual)
        ended.set()
        if other.ident is not None:
            other.join(10)
    return min(found)
