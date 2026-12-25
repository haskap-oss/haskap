# tests/machines/test_vm_hold.py
# Purpose: Checks who uses a VM of this computer across programs (harness.machines.vm_hold): any number
#   use it at once, it is stopped only when nobody does, a use that begins while it is being stopped
#   waits, one program at a time starts it, and a program that is killed lets go of it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys
import threading
import time

from harness.machines import vm_hold

HOLD = """import sys, time
from harness.machines import vm_hold
with vm_hold.Holds('a-vm').using():
    print('holds', flush=True)
    time.sleep(60)
"""


def test_it_is_stopped_only_when_no_program_uses_it():
    holds = vm_hold.Holds("a-vm")
    with holds.alone() as free:
        assert free
    other = subprocess.Popen([sys.executable, "-c", HOLD], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "holds"
        with holds.using(), holds.alone() as free:
            assert not free
        with holds.alone() as free:
            assert not free
        with vm_hold.Holds("another-vm").alone() as free:
            assert free
    finally:
        other.kill()
        other.wait(timeout=30)
        other.stdout.close()
    with holds.alone() as free:
        assert free


def test_a_use_waits_while_it_is_stopped_and_one_starts_it_at_a_time():
    holds, seen = vm_hold.Holds("a-vm"), []

    def use():
        with holds.using(), holds.starting():
            seen.append("in")
            time.sleep(0.1)
            seen.append("out")

    threads = [threading.Thread(target=use) for _ in range(3)]
    with holds.alone() as free:
        assert free
        for t in threads:
            t.start()
        time.sleep(0.3)
        assert seen == []
    for t in threads:
        t.join(timeout=30)
    assert seen == ["in", "out"] * 3
