# tests/compute/test_compute_api.py
# Purpose: Checks Settings and typed compute approvals with a real local measurement bound to its run.
# Used by: pytest focused compute runs; no SSH host or provider is contacted.

from __future__ import annotations

from harness.record import interruptions
from tests.planning.test_team_tree_ui import world  # noqa: F401


def _request(run_dir, command):
    return interruptions.request(
        run_dir,
        agent="research",
        conversation_id="step:measure",
        question="Run this measurement with 4096 MB?",
        kind="approval",
        approval_kind="compute",
        details={"memory_mb": 4096, "minutes": 1, "reason": "The measured arrays need more room.",
                 "command": command, "outputs": ["metrics.json"]},
        request_id="request-local-compute",
    )


def test_saved_machine_probe_exposes_hardware_for_generic_fitting():
    from harness.runtime import exec_hosts

    result = exec_hosts._readiness("os=Linux\ncpus=16\nmemory_mb=32768\ngpu=NVIDIA A100\n", [])
    assert result["cpus"] == 16 and result["memory_mb"] == 32768 and result["gpu"] == "NVIDIA A100"
    from harness.compute import resources

    public = resources.saved_resource({
        "id": "host-vm1", "label": "VM1", "host": "vm1.example", "port": 22, "user": "tester",
        "key_path": "", "last": result,
    })
    assert public["name"] == "VM1" and public["gpu_present"] is True
    assert public["memory_mb"] == 32768 and "key_path" not in public
