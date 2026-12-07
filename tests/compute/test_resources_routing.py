# tests/compute/test_resources_routing.py
# Purpose: Checks credential-free resource views: This PC as the default and the saved
#   machines, with no secret, and Check now.
# Used by: pytest targeted compute tests.

from __future__ import annotations

import json

from harness.compute.models import DEFAULT_LIMITS as ENVELOPE
from harness.compute.resources import check_now, list_resources
from harness.machines import capabilities


def _host(**changes):
    host = {"id": "m-vm1", "label": "VM1", "remote": "m-vm1", "project": "haskap",
            "port": 40001, "ssh": {"user": "runner", "host": "192.0.2.10", "port": 22},
            "state": "ready", "detail": "Ready.",
            "facts": {"memory_mb": 16384, "cpus": 8, "gpu": {"present": True,
                                                              "name": "Test GPU"}}}
    return {**host, **changes}


def test_this_pc_is_always_the_default_and_machines_hold_no_secret(monkeypatch):
    monkeypatch.setattr(capabilities, "local_capabilities", lambda: {"python3"})
    machines = list_resources(hosts=[_host()])
    local, saved = machines
    assert local["default"] is True and local["id"] == "local"
    assert local["limits"] == {"mem_mb": ENVELOPE["mem_mb"], "cpu_s": ENVELOPE["cpu_s"],
                               "timeout_s": ENVELOPE["timeout_s"]}
    assert local["cpus"] >= 1 and local["memory_mb"] > 0
    assert local["gpu"] == "none" and local["gpu_present"] is False
    assert saved["name"] == "VM1" and saved["kind"] == "machine"
    assert saved["reachable"] is True and saved["memory_mb"] == 16384
    assert saved["gpu_present"] is True and saved["gpu"] == "Test GPU"
    visible = json.dumps(machines)
    assert "key" not in visible and "token" not in visible


def test_a_machine_that_did_not_answer_is_not_reachable(monkeypatch):
    monkeypatch.setattr(capabilities, "local_capabilities", lambda: set())
    saved = list_resources(hosts=[_host(state="unreachable", detail="It did not answer.")])[1]
    assert saved["state"] == "unreachable" and saved["reachable"] is False


def test_check_now_asks_the_machine_and_returns_its_new_state(monkeypatch):
    host = _host(state="unchecked")
    called = {}

    def checker(mid):
        called["mid"] = mid
        return {**host, "state": "ready"}

    from harness.machines import registry

    monkeypatch.setattr(registry, "load", lambda: [host])
    result = check_now("VM1", checker=checker)
    assert called == {"mid": "m-vm1"}
    assert result["reachable"] is True and result["state"] == "ready"
