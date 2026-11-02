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
from harness.runtime import exec_hosts


def _host(**changes):
    host = {"id": "host-vm1", "label": "VM1", "host": "192.0.2.10", "port": 22,
            "user": "runner", "key_path": "/home/private/secret-id",
            "pinned": [{"type": "ED25519", "fingerprint": "SHA256:pinned", "line": "secret-line"}],
            "offered": [], "last": {"state": "ready", "detail": "Answered.",
                                    "capabilities": ["python3"], "memory_mb": 16384,
                                    "cpus": 8, "gpu": {"present": True, "name": "Test GPU"}}}
    return {**host, **changes}


def test_this_pc_is_always_the_default_and_saved_hosts_are_sanitized(monkeypatch):
    monkeypatch.setattr(exec_hosts, "local_capabilities", lambda: {"python3"})
    machines = list_resources(hosts=[_host()])
    local, saved = machines
    assert local["default"] is True and local["id"] == "local"
    assert local["limits"] == {"mem_mb": ENVELOPE["mem_mb"], "cpu_s": ENVELOPE["cpu_s"],
                               "timeout_s": ENVELOPE["timeout_s"]}
    assert local["cpus"] >= 1 and local["memory_mb"] > 0
    assert local["gpu"] == "none" and local["gpu_present"] is False
    assert saved["name"] == "VM1" and saved["capabilities"] == ["python3"]
    assert saved["reachable"] is True and saved["memory_mb"] == 16384
    visible = json.dumps(machines)
    assert "secret-id" not in visible and "secret-line" not in visible
    assert "key_path" not in visible and "pinned" not in visible


def test_key_failures_never_show_a_raw_or_resolved_private_key_path(monkeypatch):
    monkeypatch.setattr(exec_hosts, "local_capabilities", lambda: set())
    host = _host(last={"state": "key_unusable",
                       "detail": "/home/resolved/private-key cannot be read", "capabilities": []})
    saved = list_resources(hosts=[host])[1]
    assert saved["state"] == "key_unusable"
    assert saved["detail"] == "The saved machine's private key cannot be used."
    assert "private-key" not in json.dumps(saved) and "secret-id" not in json.dumps(saved)


def test_check_now_uses_exec_hosts_and_returns_the_new_reachability(monkeypatch):
    host = _host()
    monkeypatch.setattr(exec_hosts, "load", lambda: [host])
    monkeypatch.setattr(exec_hosts, "get", lambda hid: host)
    called = {}

    def checked(hid, needs, *, forbidden_roots):
        called.update(hid=hid, needs=needs, forbidden_roots=forbidden_roots)
        return exec_hosts.describe({**host, "last": {**host["last"], "state": "ready"}})

    monkeypatch.setattr(exec_hosts, "test", checked)
    result = check_now("VM1", ["python3"])
    assert called == {"hid": "host-vm1", "needs": ["python3"], "forbidden_roots": []}
    assert result["reachable"] is True and result["state"] == "ready"


def test_named_routing_selects_the_saved_machine_and_journals_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(exec_hosts, "local_capabilities", lambda: set())
    machines = list_resources(hosts=[_host()])
    decision = route(tmp_path, {"name": "VM1", "gpu": True, "memory_mb": 8192,
                                "minutes": 40, "reason": "train the declared model"},
                     run_id="run-9", available=machines)
    assert decision["recommended"] == "saved-machine"
    saved, raise_local, decline = decision["options"]
    assert saved["resource"]["id"] == "host-vm1" and saved["fits"] is True
    assert saved["slower"] is True and raise_local["kind"] == "raise-local-limits"
    assert decline["fits"] is False
    journal = request_journal(tmp_path)
    assert journal[0]["run_id"] == "run-9" and journal[0]["request"]["reason"]
    visible = json.dumps(decision) + json.dumps(journal)
    assert "secret-id" not in visible and "secret-line" not in visible


def test_generic_routing_finds_gpu_and_offers_raised_local_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(exec_hosts, "local_capabilities", lambda: set())
    machines = list_resources(hosts=[_host()])
    gpu = route(tmp_path, {"gpu": True, "memory_mb": 4096, "minutes": 20},
                available=machines)
    assert gpu["options"][0]["resource"]["id"] == "host-vm1"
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
