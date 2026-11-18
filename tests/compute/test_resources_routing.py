# tests/compute/test_resources_routing.py
# Purpose: Checks credential-free resource views, named/generic routing and request journals.
# Used by: pytest targeted compute tests.

from __future__ import annotations

import json

from harness.compute import (
    SkyPilotAdapter,
    check_now,
    list_resources,
    request_journal,
    route,
)
from harness.loop.spec import ENVELOPE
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


def test_named_routing_selects_the_saved_machine_and_journals_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities, "local_capabilities", lambda: set())
    machines = list_resources(hosts=[_host()])
    decision = route(tmp_path, {"name": "VM1", "gpu": True, "memory_mb": 8192,
                                "minutes": 40, "reason": "train the declared model"},
                     run_id="run-9", available=machines)
    assert decision["recommended"] == "saved-machine"
    saved, raise_local, decline = decision["options"]
    assert saved["resource"]["id"] == "m-vm1" and saved["fits"] is True
    assert saved["slower"] is True and raise_local["kind"] == "raise-local-limits"
    assert decline["fits"] is False
    journal = request_journal(tmp_path)
    assert journal[0]["run_id"] == "run-9" and journal[0]["request"]["reason"]
    visible = json.dumps(decision) + json.dumps(journal)
    assert "token" not in visible


def test_generic_routing_finds_gpu_and_offers_raised_local_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities, "local_capabilities", lambda: set())
    machines = list_resources(hosts=[_host()])
    gpu = route(tmp_path, {"gpu": True, "memory_mb": 4096, "minutes": 20},
                available=machines)
    assert gpu["options"][0]["resource"]["id"] == "m-vm1"
    local_only = [machine for machine in machines if machine["kind"] == "local"]
    raised = route(tmp_path, {"memory_mb": 4096, "minutes": 40}, available=local_only)
    assert raised["recommended"] == "raise-local-limits"
    choice = raised["options"][1]
    assert choice["fits"] is True and choice["slower"] is True
    assert choice["limits"] == {"mem_mb": 4096, "cpu_s": 2400, "timeout_s": 2400}
    assert raised["options"][2]["kind"] == "decline"


def test_future_pool_is_explicitly_not_set_up():
    status = SkyPilotAdapter().status()
    assert status["not_set_up"] is True and status["state"] == "not_set_up"
    assert set(status["backends"]) == {"cloud", "kubernetes", "slurm", "ssh"}
