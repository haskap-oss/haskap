# tests/machines/test_fresh.py
# Purpose: What the machines have, read again as the map opens (harness.machines.fresh): which machines are
#   asked and which are left alone, once in a few minutes; what is saved of one with and without Incus; that a
#   failed read saves nothing; and that a Check now, a removal or the machine added again meanwhile stands.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The machines are records alone and ssh a stand-in: nothing is reached.

from __future__ import annotations

import json
import subprocess
import time
import types

import pytest

from harness.machines import fresh, join, kvm_vm, registry, ssh_machine, tunnel
from harness.machines.registry import MachineError

SAID = {"cpus": 32, "memory_mb": 131072, "gpu": "NVIDIA GeForce RTX 5090", "gpu_memory_mb": 32768, "arch": "x86_64",
        "disk_free_mb": 500000, "os": "Debian 13", "nvidia_runtime": True}


@pytest.fixture(autouse=True)
def _none_tried():
    fresh._TRIED.clear()
    yield
    fresh._TRIED.clear()


# Adds a machine named ``mid``, checked ten minutes ago. Returns: Its record.
def _add(mid, kind="ssh", **more):
    return registry.add({"id": mid, "remote": mid, "label": mid, "kind": kind, "port": 40000, "state": "ready", "detail": "Ready.",
                         "ssh": {"user": "haskap-steps", "host": f"{mid}.example.org", "port": 22}, "checked": time.time() - 600,
                         "facts": {"cpus": 16, "memory_mb": 65536, "share": {"cpus": 8}}, **more})


# A stand-in for ssh: its ``asked`` are the machines logged in to, ``then()`` is called at each.
class Ssh:
    def __init__(self, said=None, code=0, then=lambda: None):
        self.asked, self.said, self.code, self.then = [], said or SAID, code, then

    def __call__(self, m, command, **kw):
        self.asked.append(m["id"])
        self.then()
        text = json.dumps(self.said) if command == join.FACTS else ""
        return subprocess.CompletedProcess([], self.code, text, "")


# Reads what is due with ``ssh``, and waits until it is done. Returns: The machines logged in to.
def _open(ssh, monkeypatch, busy=(), there=lambda host, port: True):
    monkeypatch.setattr(ssh_machine, "problem", lambda look, probe: "")
    for t in fresh.start(set(busy), there, ssh_run=ssh, prober=lambda m: {"bwrap_works": True, "scope": True}):
        t.join(20)
    return ssh.asked


def test_the_hardware_is_read_again_and_not_again_at_once(monkeypatch):
    _add("lab")
    ssh = Ssh()
    assert _open(ssh, monkeypatch)
    m = registry.get("lab")
    assert (m["facts"]["cpus"], m["facts"]["gpu"]["name"], m["state"]) == (32, "NVIDIA GeForce RTX 5090", "ready")
    assert m["facts"]["share"] == {"cpus": 8} and time.time() - m["checked"] < 60
    ssh.asked.clear()
    assert not _open(ssh, monkeypatch)
    # Nor when its last try failed, until the minutes are over.
    registry.update("lab", lambda r: r.update(checked=0))
    assert not _open(ssh, monkeypatch)
    fresh._TRIED["lab"] -= fresh.AGAIN_SECONDS
    assert _open(ssh, monkeypatch)


def test_which_machines_are_left_alone(monkeypatch):
    _add("recent", checked=time.time() - 100)
    _add("busy")
    _add("off")
    _add("pc-linux-vm", vm="kvm")
    _add("nowhere", ssh={})
    _add("free")
    monkeypatch.setattr(kvm_vm, "check", lambda **kw: pytest.fail("the VM was started"))
    ssh = Ssh()
    assert set(_open(ssh, monkeypatch, busy={"busy"}, there=lambda host, port: not host.startswith("off"))) == {"free"}
    assert registry.get("off")["facts"]["cpus"] == 16 and registry.get("off")["state"] == "ready"


def test_a_read_that_fails_saves_nothing(monkeypatch):
    # Says no, as ssh does when the machine refuses the key.
    def refuse():
        raise MachineError("The machine refused your SSH key.")

    for mid, kind, ssh in (("a", "ssh", Ssh(then=refuse)), ("b", "remote", Ssh(then=refuse)), ("c", "remote", Ssh(code=1)),
                           ("d", "ssh", Ssh(said=["x"]))):
        was = _add(mid, kind)
        assert _open(ssh, monkeypatch) and registry.get(mid) == was, mid


# Its Incus is not asked (a step may be about to take the tunnel's port), so its state stays.
def test_a_machine_with_incus_is_read_over_ssh_alone(monkeypatch):
    monkeypatch.setattr(tunnel.Tunnel, "open", lambda self, **kw: pytest.fail("a tunnel was opened"))
    two = [{"name": "RTX 4090", "memory_mb": 24576}, {"name": "RTX 4090", "memory_mb": 24576}]
    was = _add("lab", "remote", state="unreachable", facts={
        "cpus": 16, "share": {"cpus": 8}, "gpus": two, "gpu": {"present": True, "count": 2, "name": "RTX 4090", "memory_mb": 24576}})
    _open(Ssh(said={**SAID, "gpu": "NVIDIA GeForce RTX 4090", "gpu_memory_mb": 24576}), monkeypatch)
    m = registry.get("lab")
    assert (m["facts"]["cpus"], m["facts"]["gpus"], m["facts"]["gpu"]["count"]) == (32, two, 2)
    assert (m["state"], m["checked"], m["facts"]["share"]) == ("unreachable", was["checked"], {"cpus": 8})
    # Another card, and none.
    for said, name in ((SAID, "NVIDIA GeForce RTX 5090"), ({**SAID, "gpu": "", "gpu_memory_mb": 0}, "none")):
        fresh._TRIED.clear()
        _open(Ssh(said=said), monkeypatch)
        assert registry.get("lab")["facts"]["gpu"]["name"] == name


@pytest.mark.parametrize("kind", ["ssh", "remote"])
def test_what_the_person_did_meanwhile_stands(monkeypatch, kind):
    _add("lab", kind)
    # A Check now that ended while it was read.
    checked = Ssh(then=lambda: registry.update("lab", lambda r: r.update(checked=time.time(), state="unreachable", facts={"cpus": 1})))
    assert _open(checked, monkeypatch)
    assert registry.get("lab")["facts"] == {"cpus": 1} and registry.get("lab")["state"] == "unreachable"
    # Removed; and added again, as another record of the same place.
    registry.update("lab", lambda r: r.update(checked=0))
    fresh._TRIED.clear()
    once = []

    # Takes the machine away, then adds it again.
    def again():
        if not once:
            once.append(registry.remove("lab"))
            _add("lab-2", kind, ssh=once[0]["ssh"], checked=0)

    assert _open(Ssh(then=again), monkeypatch)
    assert [m["id"] for m in registry.load()] == ["lab-2"] and registry.get("lab-2")["facts"]["cpus"] == 16


def test_the_map_asks_for_it_from_this_pc_alone(ui, monkeypatch):
    from harness.ui import machine_map, server
    from tests.support.github_world import post

    started = []
    monkeypatch.setattr(fresh, "start", lambda busy, answers: started.append((busy, answers)))
    monkeypatch.setattr(machine_map, "at_work", lambda state: {"local": [], "lab": [{}]})
    assert post(ui, "/api/machines/map/fresh", {}) == (200, {"ok": True})
    assert started == [({"local", "lab"}, machine_map.answers)]
    caller = server.Handler._caller
    monkeypatch.setattr(server.Handler, "_caller", lambda self: types.SimpleNamespace(sandboxed=True))
    assert post(ui, "/api/machines/map/fresh", {})[0] == 403
    monkeypatch.setattr(server.Handler, "_caller", caller)
    monkeypatch.setattr(server.Handler, "_is_local", lambda self: False)
    assert post(ui, "/api/machines/map/fresh", {})[0] == 403 and len(started) == 1
