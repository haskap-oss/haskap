# tests/machines/test_real_kvm_vm.py
# Purpose: This PC's Linux VM (harness.machines.kvm_vm) for real, on a Linux PC with KVM: set up
#   from nothing in this test's own Haskap folders (the pinned image downloaded, or taken from
#   HASKAP_REAL_VM_CACHE as tests/machines/test_real_vm.py keeps it, and checked by its
#   digests), booted by this PC's QEMU, reached over SSH with its host key pinned before the
#   first boot, probed as a machine reached by SSH alone (bubblewrap starts a sandbox, a memory
#   scope can be set); its user has no sudo and no group but its own, its key is root's; after
#   the first boot its network is restricted (it cannot reach this PC's loopback through QEMU's
#   gateway); stopped and started again; removed. Opt-in (HASKAP_REAL_VM=1); skipped where the
#   VM is unavailable (no usable /dev/kvm, no QEMU or ISO tool), saying why.
# Used by: pytest (scripts/run_tests.py collects it; skipped unless opted in).

from __future__ import annotations

import os
import shutil
import socket
from pathlib import Path

import pytest

from harness.machines import kvm_vm, registry, ssh_machine, tunnel


def _wanted() -> str:
    if os.environ.get("HASKAP_REAL_VM") != "1":
        return "a real VM is booted only with HASKAP_REAL_VM=1"
    return kvm_vm.unavailable()


pytestmark = pytest.mark.skipif(bool(_wanted()), reason=_wanted() or "-")


@pytest.fixture
def places(tmp_path, monkeypatch):
    import harness.paths

    conf, data = tmp_path / "settings", tmp_path / "data"
    conf.mkdir()
    data.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(harness.paths, "data_dir", lambda: data)
    cache = Path(os.environ.get("HASKAP_REAL_VM_CACHE") or "/var/tmp/haskap-test-vm")
    cached = cache / Path(kvm_vm.pin()["url"]).name
    if cached.is_file():
        base = kvm_vm.home() / "base.qcow2"
        shutil.copyfile(cached, base)
        os.chmod(base, 0o400)
    yield tmp_path
    kvm_vm.stop(grace=5.0)


def _out(command: str) -> str:
    return tunnel.run(kvm_vm.record(), command, timeout=120).stdout.strip()


def test_it_is_set_up_as_a_machine_reached_by_ssh_alone(places):
    kvm_vm.save_settings({"memory_mb": 2048, "cpus": 2})
    st = kvm_vm.set_up(lambda phase, done=0, total=0: None if done else print(phase))
    m = registry.get(kvm_vm.ID)
    assert st["state"] == "running" and m["state"] == "ready", m.get("detail")
    assert m["facts"]["sandbox"] == {"bwrap": True, "memory_limit": True}
    assert 1500 <= int(m["facts"]["memory_mb"]) <= 2048
    # One unprivileged user, no sudo, no group but its own; its key is root's.
    assert _out("id -un; id -Gn").splitlines() == ["haskap-steps", "haskap-steps"]
    assert _out("id -u") != "0"
    assert _out("sudo -n true 2>/dev/null && echo yes || echo no") == "no"
    assert _out("stat -c %U /etc/ssh/haskap/haskap-steps") == "root"
    host = (kvm_vm.secrets_dir() / "host_ed25519.pub").read_text(encoding="utf-8").split()[:2]
    assert _out("cat /etc/ssh/ssh_host_ed25519_key.pub").split()[:2] == host
    assert not kvm_vm._paths()["seed"].exists()
    # Stopped, then started again: its network now reaches nothing, this PC's loopback either.
    assert kvm_vm.stop() is True and kvm_vm.pid() == 0
    with socket.socket() as here:
        here.bind(("127.0.0.1", 0))
        here.listen()
        port = here.getsockname()[1]
        with kvm_vm.use() as rec:
            assert rec["ssh"]["port"] == kvm_vm.state()["port"]
            reached = _out(f"timeout 5 bash -c 'echo > /dev/tcp/10.0.2.2/{port}' 2>/dev/null "
                           "&& echo reached || echo refused")
            assert reached == "refused"
            st, detail, _ = ssh_machine.read(registry.get(kvm_vm.ID))
            assert st == "ready", detail
    said = kvm_vm.remove()
    assert "removed" in said and kvm_vm.pid() == 0
    assert kvm_vm.HOST_ALIAS not in tunnel.known_hosts().read_text(encoding="utf-8")
