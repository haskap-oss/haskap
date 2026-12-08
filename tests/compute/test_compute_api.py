# tests/compute/test_compute_api.py
# Purpose: Checks that a machine's facts give the hardware a step is fitted to.
# Used by: pytest focused compute runs; no machine or provider is contacted.

from __future__ import annotations


def test_a_machines_facts_expose_hardware_for_generic_fitting():
    from harness.compute import resources

    public = resources.machine_resource({
        "id": "m-vm1", "label": "VM1", "remote": "m-vm1", "port": 40001, "state": "ready",
        "ssh": {"user": "tester", "host": "vm1.example", "port": 22},
        "facts": {"cpus": 16, "memory_mb": 32768,
                  "gpu": {"present": True, "name": "NVIDIA A100"}}})
    assert public["name"] == "VM1" and public["gpu_present"] is True
    assert public["gpu"] == "NVIDIA A100" and public["cpus"] == 16
    assert public["memory_mb"] == 32768 and public["address"] == "tester@vm1.example"
