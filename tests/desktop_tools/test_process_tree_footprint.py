# Purpose: Process-tree measurements union overlapping roots and refuse missing roots.
import os
import subprocess
import sys

import pytest

from dev.tools.idle_footprint.process_tree import descendants, measure, processes


def test_overlapping_roots_are_counted_once_and_unrelated_processes_excluded():
    table = {1: {"parent": 0}, 2: {"parent": 1}, 3: {"parent": 2}, 4: {"parent": 0}}
    assert descendants(table, [1, 2]) == {1, 2, 3}
    assert descendants(table, [99]) == set()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc measurement")
def test_real_process_measurement_and_missing_root_refusal():
    assert os.getpid() in processes()
    # (A process of its own: this worker may hold another test's child whose memory, in another
    # user namespace, cannot be read, which is refused.)
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as child:
        result = measure([child.pid], 0.02, interval=0.01)
        child.stdin.close()
    assert result["samples"] >= 2 and result["pss_mb_average"] > 0
    with pytest.raises(ValueError, match="must be alive"):
        measure([2147483647], 0.01)