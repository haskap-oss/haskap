# tests/machines/test_kvm_vm.py
# Purpose: This PC's Linux VM on a Linux PC with KVM (harness.machines.kvm_vm) offline, with
#   stand-ins (no VM is started here): its memory and cores scale with the PC and are held to
#   its limits; its image is pinned for x86_64 and checked by size, sha256 and sha512; it is
#   refused plainly without a usable /dev/kvm or with a QEMU missing or too old, and Haskap
#   never changes either; the first-boot data gives one user with no sudo and no group, Haskap's
#   key alone (root's, outside its home), the host key made here (none generated) and an SSH
#   server that allows no TCP listening or agent forwarding; the seed is a "cidata" volume kept
#   0600 and deleted once it booted; QEMU runs with KVM, its seccomp sandbox, no default
#   devices, SSH forwarded from this PC's loopback alone and a restricted network after the
#   first boot; SSH to it uses its own key and its host key pinned before the first boot under
#   its alias (never the agent, never trusted on first use); a whole setup makes it a machine
#   reached by SSH alone, a step placed on it starts it and runs in its sandbox there; its
#   check, its removal, the CLI, the page's routes and card.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import remote
from harness.machines import (
    incus,
    join,
    kvm_vm,
    local_vm,
    placement,
    registry,
    ssh_machine,
    tunnel,
)
from harness.machines.registry import MachineError
from harness.runtime import toolchains

ROOT = Path(__file__).resolve().parents[2]
GB = 1024
GOOD_PROBE = {"bwrap": "/usr/bin/bwrap", "bwrap_works": True, "scope": True,
              "system_python": True, "tar_filter": True, "platform": "linux-x86_64"}
FACTS = json.dumps({"cpus": 4, "memory_mb": 7900, "gpu": "", "gpu_memory_mb": 0,
                    "arch": "x86_64", "disk_free_mb": 40000, "os": "Debian GNU/Linux 13"})
TOOLS = {"qemu": "/usr/bin/qemu-system-x86_64", "qemu_img": "/usr/bin/qemu-img",
         "iso": "/usr/bin/genisoimage", "ssh_keygen": "/usr/bin/ssh-keygen",
         "ssh": "/usr/bin/ssh"}
# The tests of this PC's VM itself (QEMU with KVM on a Linux host: its unix sockets, waitpid,
# sparse disk, 0600 files, its image's check): on Windows, where Haskap pins no build of it,
# each says so with what Haskap says there (kvm_vm.unavailable; that it says it is
# test_on_windows_haskap_says_this_pcs_vm_is_for_a_linux_pc).
LINUX_HOST = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Haskap on Windows says: " + (kvm_vm.unavailable() if sys.platform == "win32" else ""))


@pytest.fixture(autouse=True)
def _own_places(tmp_path, monkeypatch):
    import harness.paths

    conf, data = tmp_path / "settings", tmp_path / "data"
    conf.mkdir()
    data.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(harness.paths, "data_dir", lambda: data)
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    monkeypatch.setattr(kvm_vm, "_setting_up", None)
    monkeypatch.setattr(kvm_vm, "_checked_image", None)
    monkeypatch.setattr(kvm_vm, "watch", lambda: None)
    return tmp_path


def _pc(ram_gb: int, threads: int) -> dict:
    return kvm_vm.host_facts(meminfo=lambda: f"MemTotal: {ram_gb * GB * 1024} kB\n",
                             cores=lambda: threads)


def _fake_keygen(path: Path, comment: str) -> None:
    if path.exists():
        return
    path.write_text(f"PRIVATE {comment}\n", encoding="utf-8")
    os.chmod(path, 0o600)
    path.with_name(path.name + ".pub").write_text(
        f"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5{comment.replace('-', '')} {comment}\n", encoding="utf-8")


def _ready_here(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(kvm_vm, "kvm_problem", lambda dev="/dev/kvm": "")
    monkeypatch.setattr(kvm_vm, "tools", lambda version=None: (dict(TOOLS), ""))
    monkeypatch.setattr(toolchains, "machine", lambda: "x86_64")
    monkeypatch.setattr(kvm_vm, "_keygen", _fake_keygen)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _pin_bytes(monkeypatch, body: bytes, *, sha512: str | None = None) -> dict:
    d = {"url": "https://cloud.debian.org/x.qcow2", "size": len(body),
         "sha256": hashlib.sha256(body).hexdigest(),
         "sha512": sha512 or hashlib.sha512(body).hexdigest()}
    monkeypatch.setattr(kvm_vm, "pin", lambda: dict(d))
    return d


# ---------------------------------------------------------------- memory and cores


@pytest.mark.parametrize("ram,threads,mem,cpus,mem_max,cpu_max", [
    (8, 4, 2 * GB, 1, 4 * GB, 3),
    (16, 8, 4 * GB, 3, 8 * GB, 7),
    (64, 32, 8 * GB, 4, 32 * GB, 31),   # the default stops at 8 GB and 4 cores
    (4, 1, 2 * GB, 1, 2 * GB, 1),       # one core: the VM still gets one
])
def test_defaults_and_limits_scale_with_this_pc(ram, threads, mem, cpus, mem_max, cpu_max):
    facts = _pc(ram, threads)
    lim = kvm_vm.limits(facts)
    assert (lim["memory_mb"]["default"], lim["cpus"]["default"]) == (mem, cpus)
    assert (lim["memory_mb"]["max"], lim["cpus"]["max"]) == (mem_max, cpu_max)
    assert kvm_vm.settings(facts) == {"memory_mb": mem, "cpus": cpus, "custom": []}


def test_settings_are_kept_apart_from_the_macs_and_held_to_this_pcs_limits():
    from harness.machines import local_vm

    facts = _pc(16, 8)
    got = kvm_vm.save_settings({"memory_mb": 6 * GB, "cpus": 5}, facts)
    assert got == {"memory_mb": 6 * GB, "cpus": 5, "custom": ["memory_mb", "cpus"]}
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (kvm_vm.secrets_dir() / "settings.json").stat().st_mode & 0o777 == 0o600
    assert not (local_vm.secrets_dir() / "settings.json").exists()
    with pytest.raises(MachineError, match="from 1 GB to 8 GB on this PC"):
        kvm_vm.save_settings({"memory_mb": 12 * GB}, facts)
    with pytest.raises(MachineError, match="whole number"):
        kvm_vm.save_settings({"cpus": "4"}, facts)
    assert kvm_vm.settings(facts)["memory_mb"] == 6 * GB
    assert kvm_vm.save_settings({"memory_mb": None}, facts)["memory_mb"] == 4 * GB


def test_reading_its_state_makes_no_folder(tmp_path):
    assert kvm_vm.state() == {} and kvm_vm.pid() == 0
    assert kvm_vm.settings(_pc(8, 4))["cpus"] == 1
    assert not (tmp_path / "data" / "pc-linux-vm").exists()
    assert not (tmp_path / "settings" / "pc-linux-vm").exists()


# ---------------------------------------------------------------- what this PC must have


def test_its_image_is_pinned_for_x86_64_with_debians_digests():
    doc = yaml.safe_load((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"))
    x64 = toolchains.resolve(doc["linux_vm_image"], "linux-x64")
    assert x64["url"].startswith("https://cloud.debian.org/images/cloud/trixie/")
    assert x64["url"].endswith("-amd64-20261123-2671.qcow2")
    assert len(x64["sha256"]) == 64 and len(x64["sha512"]) == 128 and x64["size"] > 10 ** 8
    assert x64.get("checked") and not x64.get("unavailable")
    # The real-VM tests boot the same image.
    real = (ROOT / "tests/machines/test_real_vm.py").read_text(encoding="utf-8")
    assert x64["sha256"] in real and x64["url"] in real.replace('"\n            "', "")
    assert f'"size": {x64["size"]}' in real
    assert toolchains.resolve(doc["linux_vm_image"], "linux-arm64").get("unavailable")
    assert toolchains.resolve(doc["linux_vm_image"], "darwin-arm64").get("unavailable")


@LINUX_HOST
def test_without_a_usable_kvm_it_is_refused_plainly(tmp_path, monkeypatch):
    why = kvm_vm.kvm_problem(str(tmp_path / "kvm"))
    assert "no KVM (/dev/kvm)" in why and "firmware" in why
    # (A folder stands in for a /dev/kvm this user cannot open, even as root.)
    why = kvm_vm.kvm_problem(str(tmp_path))
    assert "cannot open /dev/kvm" in why and "usermod -aG kvm" in why
    assert "never uses sudo" in why
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(toolchains, "machine", lambda: "x86_64")
    monkeypatch.setattr(kvm_vm, "kvm_problem", lambda dev="/dev/kvm": "no KVM here")
    assert kvm_vm.unavailable() == "no KVM here"
    with pytest.raises(MachineError, match="cannot be set up: no KVM here"):
        kvm_vm.create()
    monkeypatch.setattr(toolchains, "machine", lambda: "aarch64")
    assert "x86_64" in kvm_vm.unavailable()
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "a Mac has its own" in kvm_vm.unavailable()


def test_qemu_must_be_the_distributions_and_new_enough(monkeypatch):
    seen = []

    def which(name, path=None):
        seen.append(path)
        return "" if name == "qemu-system-x86_64" else f"/usr/bin/{name}"

    monkeypatch.setattr(kvm_vm.shutil, "which", which)
    got, why = kvm_vm.tools(version=lambda b: (8, 2, 2))
    assert "QEMU (qemu-system-x86_64) is not installed" in why and "qemu-system-x86" in why
    assert set(seen) == {"/usr/bin:/bin"}
    monkeypatch.setattr(kvm_vm.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    assert kvm_vm.tools(version=lambda b: (8, 2, 2))[1] == ""
    assert kvm_vm.tools(version=lambda b: (6, 2))[1] == ""
    assert "6.1.0, older than the 6.2" in kvm_vm.tools(version=lambda b: (6, 1, 0))[1]
    assert "did not say its version" in kvm_vm.tools(version=lambda b: ())[1]
    # An ISO tool: any of the three.
    monkeypatch.setattr(kvm_vm.shutil, "which",
                        lambda name, path=None: "" if name in ("genisoimage", "mkisofs")
                        else f"/usr/bin/{name}")
    got, why = kvm_vm.tools(version=lambda b: (9, 0))
    assert why == "" and got["iso"] == "/usr/bin/xorriso"


@LINUX_HOST
def test_the_qemu_version_is_read_from_its_own_words(tmp_path):
    fake = tmp_path / "qemu-system-x86_64"
    fake.write_text("#!/bin/sh\necho 'QEMU emulator version 8.2.2 (Debian 1:8.2.2+ds-0ubuntu1)'\n", encoding="utf-8")
    fake.chmod(0o755)
    assert kvm_vm._version_of(str(fake)) == (8, 2, 2)
    assert kvm_vm._version_of(str(tmp_path / "none")) == ()


# The Machines page asks from more than one thread, and QEMU is upgraded meanwhile: each look has its answer.
@LINUX_HOST
def test_the_qemu_version_is_asked_by_many_at_once(tmp_path, monkeypatch):
    programs = [tmp_path / f"qemu-{n}" for n in range(40)]
    for program in programs:
        program.write_text("", encoding="utf-8")
    monkeypatch.setattr(kvm_vm.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout="QEMU emulator version 8.2.2"))

    def looks(k: int) -> set:
        got = set()
        for n in range(1500):
            program = programs[(n * 7 + k) % len(programs)]
            if n % 3 == 0:
                os.utime(program, ns=(n, n * 10 + k))
            got.add(kvm_vm._version_of(str(program)))
        return got

    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        with ThreadPoolExecutor(8) as pool:
            assert list(pool.map(looks, range(8))) == [{(8, 2, 2)}] * 8
    finally:
        sys.setswitchinterval(before)


# ---------------------------------------------------------------- the image


# On Windows Haskap refuses this PC's VM, with its reason, before anything of it is made.
@pytest.mark.skipif(sys.platform != "win32", reason="Haskap on Windows only")
def test_on_windows_haskap_says_this_pcs_vm_is_for_a_linux_pc(monkeypatch):
    assert kvm_vm.unavailable() == "this PC's Linux VM is for a Linux PC (a Mac has its own Linux VM)"
    made = []
    monkeypatch.setattr(kvm_vm, "fetch_image", lambda *a, **k: made.append(a))
    with pytest.raises(MachineError, match="is for a Linux PC"):
        kvm_vm.create()
    assert made == []


@LINUX_HOST
def test_the_image_is_kept_only_with_its_pinned_size_sha256_and_sha512(tmp_path, monkeypatch):
    body = b"qcow2" * 1000
    _pin_bytes(monkeypatch, body)
    dest = tmp_path / "base.qcow2"
    kvm_vm.fetch_image(dest, opener=lambda url, timeout=0: _Resp(body))
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert dest.read_bytes() == body and dest.stat().st_mode & 0o777 == 0o400
    # The right size and sha256, another sha512: refused and deleted.
    _pin_bytes(monkeypatch, body, sha512="0" * 128)
    monkeypatch.setattr(kvm_vm, "_checked_image", None)
    with pytest.raises(MachineError, match="not the pinned Debian image"):
        kvm_vm.check_image(dest)
    assert not dest.exists()
    # Changed after it was checked: read again, refused.
    _pin_bytes(monkeypatch, body)
    kvm_vm.fetch_image(dest, opener=lambda url, timeout=0: _Resp(body))
    os.chmod(dest, 0o600)
    dest.write_bytes(b"x" * len(body))
    with pytest.raises(MachineError, match="not the pinned"):
        kvm_vm.check_image(dest)
    with pytest.raises(MachineError, match="refused"):
        kvm_vm.fetch_image(dest, opener=lambda url, timeout=0: _Resp(body + b"more"))
    assert not dest.exists()


# ---------------------------------------------------------------- keys and first boot


def test_its_keys_are_its_own_and_the_host_key_is_pinned_before_the_first_boot(monkeypatch):
    k = kvm_vm.keys(keygen=_fake_keygen)
    assert k["login"] == kvm_vm.secrets_dir() / "id_ed25519"
    pinned = tunnel.known_hosts().read_text(encoding="utf-8").splitlines()
    assert pinned == [f"{kvm_vm.HOST_ALIAS} {' '.join(k['host_pub'].split()[:2])}"]
    # Again: the same keys, pinned once.
    assert kvm_vm.keys(keygen=_fake_keygen) == k
    assert len(tunnel.known_hosts().read_text(encoding="utf-8").splitlines()) == 1


# Returns: Haskap's known-hosts file as ssh's option names it (on Windows quoted, with forward
#   slashes: harness.machines.tunnel.options).
def _hosts_file() -> str:
    if sys.platform == "win32":
        return f'"{tunnel.known_hosts().as_posix()}"'
    return str(tunnel.known_hosts())


def test_ssh_to_it_uses_its_own_key_and_pinned_host_key_alone(monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/user/1000/agent.sock")
    kvm_vm._save(port=40022)
    argv = tunnel.argv(kvm_vm.record(), command="true")
    opts = " ".join(argv)
    for o in ("IdentitiesOnly=yes", "IdentityAgent=none", f"HostKeyAlias={kvm_vm.HOST_ALIAS}",
              "StrictHostKeyChecking=yes", "UpdateHostKeys=no", "ForwardAgent=no",
              f"UserKnownHostsFile={_hosts_file()}"):
        assert o in opts, o
    assert argv[argv.index("-i") + 1] == str(kvm_vm.secrets_dir() / "id_ed25519")
    assert argv[argv.index("-p") + 1] == "40022"
    assert argv[argv.index("-l") + 1] == ssh_machine.STEPS_USER
    assert argv[-2:] == ["127.0.0.1", "true"]
    # Another machine reached by SSH alone keeps the person's agent and no key of Haskap's.
    other = tunnel.argv({"kind": "ssh", "ssh": {"user": "u", "host": "h", "port": 22}})
    assert "-i" not in other and "IdentityAgent=none" not in " ".join(other)


def test_first_boot_gives_one_user_without_sudo_and_haskaps_key_alone():
    k = kvm_vm.keys(keygen=_fake_keygen)
    user, meta = kvm_vm.cloud_init(k)
    assert user.startswith("#cloud-config\n")
    doc = yaml.safe_load(user)
    assert doc["users"] == [{"name": "haskap-steps", "shell": "/bin/sh", "lock_passwd": True}]
    assert "sudo" not in user and "groups" not in user and "ssh_authorized_keys" not in user
    assert doc["disable_root"] is True and doc["ssh_pwauth"] is False
    # The host key made here, no other generated; the old ones deleted.
    assert doc["ssh_keys"] == {"ed25519_private": k["host"], "ed25519_public": k["host_pub"]}
    assert doc["ssh_genkeytypes"] == [] and doc["ssh_deletekeys"] is True
    files = {f["path"]: f for f in doc["write_files"]}
    keyfile = files["/etc/ssh/haskap/haskap-steps"]
    assert keyfile["content"].strip() == k["login_pub"]
    assert keyfile["owner"] == "root:root" and keyfile["permissions"] == "0644"
    sshd = files["/etc/ssh/sshd_config.d/40-haskap.conf"]["content"]
    for line in ("PermitRootLogin no", "AllowUsers haskap-steps", "PasswordAuthentication no",
                 "AllowAgentForwarding no", "X11Forwarding no", "PermitListen none",
                 "GatewayPorts no", "AuthorizedKeysFile /etc/ssh/haskap/%u"):
        assert line in sshd, line
    assert set(kvm_vm.PACKAGES) <= set(doc["packages"]) and "bubblewrap" in doc["packages"]
    assert ["loginctl", "enable-linger", "haskap-steps"] in doc["runcmd"]
    assert doc["runcmd"][-1] == ["touch", kvm_vm.READY_FILE]
    assert "systemctl poweroff" in files["/usr/local/sbin/haskap-idle"]["content"]
    assert f"instance-id: {kvm_vm.ID}" in meta


@pytest.mark.parametrize("tool,head", [("/usr/bin/genisoimage", ["/usr/bin/genisoimage"]),
                                       ("/usr/bin/xorriso", ["/usr/bin/xorriso", "-as",
                                                             "mkisofs"])])
@LINUX_HOST
def test_the_seed_is_a_cidata_volume_kept_private(tmp_path, tool, head):
    seen = {}

    def call(argv, **kw):
        seen["argv"] = argv
        seen["modes"] = {Path(a).name: Path(a).stat().st_mode & 0o777 for a in argv[-2:]}
        Path(argv[argv.index("-output") + 1]).write_bytes(b"iso")
        return subprocess.CompletedProcess(argv, 0, "", "")

    iso = tmp_path / "seed.iso"
    kvm_vm.write_seed(iso, "#cloud-config\n", "instance-id: x\n", tool, call=call)
    assert seen["argv"][:len(head)] == head
    assert seen["argv"][seen["argv"].index("-volid") + 1] == "cidata"
    assert seen["modes"] == {"user-data": 0o600, "meta-data": 0o600}
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert iso.stat().st_mode & 0o777 == 0o600 and not (tmp_path / "seed").exists()
    bad = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no space")
    with pytest.raises(MachineError, match="no space"):
        kvm_vm.write_seed(iso, "a", "b", tool, call=bad)


# ---------------------------------------------------------------- QEMU's command


@LINUX_HOST
def test_qemu_runs_with_kvm_its_sandbox_and_ssh_on_the_loopback_alone():
    first = kvm_vm.argv("/usr/bin/qemu-system-x86_64", {"memory_mb": 4096, "cpus": 3},
                        port=40022, first_boot=True)
    later = kvm_vm.argv("/usr/bin/qemu-system-x86_64", {"memory_mb": 4096, "cpus": 3},
                        port=40022)
    for a in (first, later):
        assert a[a.index("-machine") + 1] == "q35,accel=kvm"
        assert a[a.index("-m") + 1] == "4096" and a[a.index("-smp") + 1] == "3"
        assert a[a.index("-sandbox") + 1] == ("on,obsolete=deny,elevateprivileges=deny,"
                                              "spawn=deny,resourcecontrol=deny")
        assert "-nodefaults" in a and "-no-user-config" in a
        assert a[a.index("-display") + 1] == "none"
        # The pinned image resets without a display adapter: one, the plainest.
        assert "bochs-display" in a and "-vga" not in a
        assert not any(x in a for x in ("-virtfs", "-fsdev", "-chardev", "-vnc", "-spice"))
        net = a[a.index("-netdev") + 1]
        # One way in: SSH on this PC's loopback.
        assert net.count("hostfwd=") == 1 and "hostfwd=tcp:127.0.0.1:40022-:22" in net
        assert a[a.index("-qmp") + 1].startswith(f"unix:{kvm_vm.home()}/qmp.sock,server=on")
    seed = f"file={kvm_vm.home()}/seed.iso,if=virtio,format=raw,readonly=on"
    assert seed in first and seed not in later
    assert "restrict=on" not in first[first.index("-netdev") + 1]
    assert later[later.index("-netdev") + 1].endswith(",restrict=on")


def test_a_comma_in_its_folder_is_refused(tmp_path, monkeypatch):
    import harness.paths

    odd = tmp_path / "a,b"
    odd.mkdir()
    monkeypatch.setattr(harness.paths, "data_dir", lambda: odd)
    with pytest.raises(MachineError, match="comma"):
        kvm_vm.argv("/usr/bin/qemu-system-x86_64", {"memory_mb": 2048, "cpus": 1}, port=1)


# ---------------------------------------------------------------- making and starting it


def _fake_call(seen: list):
    def call(argv, **kw):
        seen.append(argv)
        if "-output" in argv:
            Path(argv[argv.index("-output") + 1]).write_bytes(b"iso")
        elif argv[1:2] == ["create"]:
            Path(argv[-2]).write_bytes(b"overlay")
        return subprocess.CompletedProcess(argv, 0, "", "")
    return call


def _made(monkeypatch) -> list:
    body = b"debian" * 100
    _pin_bytes(monkeypatch, body)
    _ready_here(monkeypatch)
    seen: list = []
    kvm_vm.create(opener=lambda url, timeout=0: _Resp(body), call=_fake_call(seen))
    return seen


def test_create_makes_an_overlay_on_the_checked_image_and_its_seed(monkeypatch):
    seen = _made(monkeypatch)
    p = kvm_vm._paths()
    create = next(a for a in seen if a[1:2] == ["create"])
    assert create[:2] == [TOOLS["qemu_img"], "create"]
    assert create[create.index("-b") + 1] == str(p["base"]) and create[-1] == "48G"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert p["disk"].stat().st_mode & 0o777 == 0o600
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert p["seed"].stat().st_mode & 0o777 == 0o600
    s = kvm_vm.state()
    assert s["created"] and s["booted"] is False and s["ready"] is False
    assert 0 < s["port"] < 65536
    assert kvm_vm.HOST_ALIAS in tunnel.known_hosts().read_text(encoding="utf-8")


def test_start_refuses_one_never_made_and_use_one_not_set_up(monkeypatch):
    _ready_here(monkeypatch)
    with pytest.raises(MachineError, match="not set up yet"):
        kvm_vm.start()
    with pytest.raises(MachineError, match="not set up yet"), kvm_vm.use():
        pass


def _start(monkeypatch, **kw):
    started = []

    class Proc:
        pid = 4242

        def poll(self):
            return None

    def popen(argv, **k):
        started.append((argv, k))
        return Proc()

    monkeypatch.setattr(kvm_vm, "check_image", lambda path, d=None: None)
    got = kvm_vm.start(popen=popen, wait=lambda seconds, proc: started.append(seconds), **kw)
    return got, started


@LINUX_HOST
def test_start_boots_it_once_with_its_seed_then_forgets_the_seed(monkeypatch):
    _made(monkeypatch)
    kvm_vm.save_settings({"memory_mb": 3 * GB, "cpus": 2}, kvm_vm.host_facts())
    monkeypatch.setattr(kvm_vm, "pid", lambda: 0)
    got, started = _start(monkeypatch)
    argv, kw = started[0]
    assert argv[0] == TOOLS["qemu"] and argv[argv.index("-m") + 1] == str(3 * GB)
    assert any("seed.iso" in a for a in argv) and started[1] == kvm_vm.FIRST_BOOT_WAIT
    assert kw["start_new_session"] and set(kw["env"]) == {"PATH", "HOME", "LANG"}
    assert "SSH_AUTH_SOCK" not in kw["env"]
    assert got["pid"] == 4242 and kvm_vm._paths()["pid"].read_text(encoding="utf-8") == "4242"
    assert not kvm_vm._paths()["seed"].exists() and kvm_vm.state()["booted"] is True
    got, started = _start(monkeypatch)
    assert not any("seed.iso" in a for a in started[0][0]) and started[1] == kvm_vm.BOOT_WAIT
    assert "restrict=on" in started[0][0][started[0][0].index("-netdev") + 1]


def test_a_busy_port_moves_it_and_its_record(monkeypatch):
    _made(monkeypatch)
    monkeypatch.setattr(kvm_vm, "pid", lambda: 0)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        kvm_vm._save(port=port, booted=True)
        registry.add({**kvm_vm.record(), "state": "ready"})
        _, started = _start(monkeypatch)
    now = kvm_vm.state()["port"]
    assert now != port and registry.get(kvm_vm.ID)["ssh"]["port"] == now
    assert f"hostfwd=tcp:127.0.0.1:{now}-:22" in " ".join(started[0][0])


def test_a_vm_that_does_not_answer_is_stopped_and_one_that_cannot_run_here_not_started(
        monkeypatch):
    _made(monkeypatch)
    monkeypatch.setattr(kvm_vm, "pid", lambda: 0)
    stopped = []
    monkeypatch.setattr(kvm_vm, "stop", lambda grace=0: stopped.append(grace))
    monkeypatch.setattr(kvm_vm, "check_image", lambda path, d=None: None)

    def no_answer(seconds, proc):
        raise MachineError("This PC's Linux VM did not answer in time.")

    with pytest.raises(MachineError, match="did not answer"):
        kvm_vm.start(popen=lambda a, **k: SimpleNamespace(pid=1, poll=lambda: None),
                     wait=no_answer)
    assert stopped and kvm_vm._paths()["seed"].exists()
    monkeypatch.setattr(kvm_vm, "kvm_problem", lambda dev="/dev/kvm": "no KVM now")
    with pytest.raises(MachineError, match="cannot start: no KVM now"):
        kvm_vm.start(popen=lambda a, **k: pytest.fail("not started"))


def test_waiting_stops_at_once_on_a_host_key_that_is_not_the_pinned_one(monkeypatch):
    kvm_vm._save(port=40022)
    calls = []

    def ssh_run(m, command, timeout=0):
        calls.append(command)
        raise MachineError(tunnel.reason("Host key verification failed."))

    monkeypatch.setattr(kvm_vm.time, "sleep", lambda s: None)
    with pytest.raises(MachineError, match="not the one Haskap pinned"):
        kvm_vm.wait_ssh(60, ssh_run=ssh_run)
    assert calls == [f"test -e {kvm_vm.READY_FILE}"]
    answers = iter([subprocess.CompletedProcess("", 1, "", ""),
                    subprocess.CompletedProcess("", 0, "", "")])
    kvm_vm.wait_ssh(60, ssh_run=lambda m, c, timeout=0: next(answers))
    ended = SimpleNamespace(poll=lambda: 1)
    with pytest.raises(MachineError, match="did not start"):
        kvm_vm.wait_ssh(60, ended, ssh_run=lambda *a, **k: pytest.fail("no ssh"))


@LINUX_HOST
def test_pid_is_only_qemu_on_this_vms_disk(monkeypatch):
    kvm_vm.home()
    kvm_vm._paths()["pid"].write_text(str(os.getpid()), encoding="utf-8")
    assert kvm_vm.pid() == 0     # this test's own process is not QEMU
    assert kvm_vm.stop() is False and not kvm_vm._paths()["pid"].exists()


# ---------------------------------------------------------------- a machine of its own


def _ssh_run(seen: list | None = None):
    def run(m, command, timeout=0):
        if seen is not None:
            seen.append((m, command))
        out = ("systemd=yes\npid1=systemd\n" if command == ssh_machine.LOOK
               else FACTS if command == join.FACTS else "")
        return subprocess.CompletedProcess(command, 0, stdout=out, stderr="")
    return run


def _set_up(monkeypatch) -> dict:
    _made(monkeypatch)
    running = {"pid": 0}
    monkeypatch.setattr(kvm_vm, "pid", lambda: running["pid"])

    def start(**kw):
        running["pid"] = 99
        kvm_vm._save(booted=True)
        return {"pid": 99, "boot_s": 1.0}

    monkeypatch.setattr(kvm_vm, "start", start)
    monkeypatch.setattr(kvm_vm, "create", lambda **kw: kvm_vm.state())
    monkeypatch.setattr(ssh_machine, "_probe", lambda m: dict(GOOD_PROBE))
    seen: list = []
    kvm_vm.set_up(ssh_run=_ssh_run(seen))
    return {"seen": seen, "running": running}


@LINUX_HOST
def test_set_up_makes_it_a_machine_reached_by_ssh_alone(monkeypatch):
    got = _set_up(monkeypatch)
    m = registry.get(kvm_vm.ID)
    assert m["kind"] == "ssh" and m["vm"] == "kvm" and m["state"] == "ready"
    assert m["ssh"] == {"user": "haskap-steps", "host": "127.0.0.1",
                        "port": kvm_vm.state()["port"]}
    # Its memory and cores are what the person gave it, not the little less the guest reports.
    conf = kvm_vm.settings()
    assert (m["facts"]["memory_mb"], m["facts"]["cpus"]) == (conf["memory_mb"], conf["cpus"])
    assert m["facts"]["sandbox"]["bwrap"] is True
    assert "id_ed25519" not in json.dumps(m)       # no key in its record
    assert all(seen_m["ssh"]["user"] == "haskap-steps" for seen_m, _ in got["seen"])
    assert kvm_vm.state()["ready"] is True and kvm_vm.status()["state"] == "running"
    assert placement.problem(kvm_vm.ID) == "" and placement.any_ready() == ""
    # Its memory is the step's own: no instance's overhead.
    need = {"entry": "x", "memory_mb": conf["memory_mb"], "gpu": "none", "platforms": ()}
    assert placement.fit(need, m).ok, placement.fit(need, m).reasons
    # Given less, what fits on it is told from that at once; given it back, the same.
    kvm_vm.save_settings({"memory_mb": 1024})
    assert "memory" in " ".join(placement.fit(need, registry.get(kvm_vm.ID)).reasons)
    kvm_vm.save_settings({"memory_mb": None})
    assert placement.fit(need, registry.get(kvm_vm.ID)).ok


def test_a_vm_whose_sandbox_cannot_work_is_not_added(monkeypatch):
    _made(monkeypatch)
    monkeypatch.setattr(kvm_vm, "start", lambda **kw: {"pid": 1, "boot_s": 0})
    monkeypatch.setattr(kvm_vm, "create", lambda **kw: kvm_vm.state())
    monkeypatch.setattr(ssh_machine, "_probe", lambda m: {**GOOD_PROBE, "scope": False})
    with pytest.raises(MachineError, match="memory limit"):
        kvm_vm.set_up(ssh_run=_ssh_run())
    assert registry.get(kvm_vm.ID)["state"] == "unreachable"
    assert not kvm_vm.state().get("ready")
    assert placement.problem(kvm_vm.ID) != ""


@LINUX_HOST
def test_a_step_placed_on_it_starts_it_and_runs_in_its_sandbox_there(monkeypatch):
    _set_up(monkeypatch)
    started = []
    monkeypatch.setattr(kvm_vm, "start", lambda **kw: started.append(1) or {"pid": 99})
    got = {}

    def fake_run(m, launch, send, ops, on_start=None):
        with kvm_vm.HOLDS.alone() as free:
            got.update(transport=m.t, held=not free)

    monkeypatch.setattr(remote, "run", fake_run)
    never = lambda *a, **k: pytest.fail("no Incus call for this PC's Linux VM")
    launch = SimpleNamespace(entry_name="probe", gpu="none", memory_mb=1024, tasks_max=0)
    placed = placement.run(kvm_vm.ID, launch, lambda e: None, iter(()), call=never)
    assert placed.instance is None and placed.target.ssh_only and started == [1]
    assert isinstance(got["transport"], ssh_machine.SSHTransport)
    assert got["transport"].m["vm"] == "kvm" and got["held"]
    with kvm_vm.HOLDS.alone() as free:
        assert free
    # One that cannot start is refused before anything ran.
    monkeypatch.setattr(kvm_vm, "start",
                        lambda **kw: (_ for _ in ()).throw(MachineError("no KVM now")))
    with pytest.raises(remote.RemoteRefused, match="no KVM now"):
        placement.run(kvm_vm.ID, launch, lambda e: None, iter(()), call=never)
    with kvm_vm.HOLDS.alone() as free:
        assert free


@LINUX_HOST
def test_its_check_starts_it_and_its_removal_takes_everything(monkeypatch):
    got = _set_up(monkeypatch)
    got["running"]["pid"] = 0
    started = []
    monkeypatch.setattr(kvm_vm, "start", lambda **kw: started.append(1) or {"pid": 99})
    never = lambda *a, **k: pytest.fail("no Incus call for this PC's Linux VM")
    m = join.check(kvm_vm.ID, call=never, ssh_run=_ssh_run(), opener=never)
    assert m["state"] == "ready" and started == [1]
    monkeypatch.setattr(kvm_vm, "start",
                        lambda **kw: (_ for _ in ()).throw(MachineError("QEMU ended")))
    m = join.check(kvm_vm.ID, ssh_run=_ssh_run())
    assert m["state"] == "unreachable" and m["detail"] == "QEMU ended"
    monkeypatch.setattr(kvm_vm, "stop", lambda grace=0: False)
    said = join.remove(kvm_vm.ID, call=never)
    assert "was removed" in said and registry.load() == []
    assert not kvm_vm.home(make=False).exists()
    assert not (kvm_vm.secrets_dir() / "id_ed25519").exists()
    assert kvm_vm.HOST_ALIAS not in tunnel.known_hosts().read_text(encoding="utf-8")


def test_removal_waits_for_the_steps_using_it():
    with kvm_vm.HOLDS.using(), pytest.raises(MachineError, match="using this PC's Linux VM"):
        kvm_vm.remove()


# A VM whose memory was changed while it ran is started again for the next step once nothing uses it,
# and never under a step.
@LINUX_HOST
def test_new_memory_applies_once_nothing_uses_it(monkeypatch):
    _set_up(monkeypatch)
    kvm_vm._save(started_with=local_vm.size(kvm_vm.settings()))
    stopped = []
    monkeypatch.setattr(kvm_vm, "stop", lambda grace=0: stopped.append(1))
    with kvm_vm.use():
        assert not stopped
    kvm_vm.save_settings({"memory_mb": 1024})
    with kvm_vm.HOLDS.using(), kvm_vm.use():
        assert not stopped
    with kvm_vm.use():
        assert stopped == [1]


def test_it_stops_with_the_app_only_on_linux_and_only_when_made(monkeypatch):
    stopped = []
    monkeypatch.setattr(kvm_vm, "stop", lambda grace=0: stopped.append(grace))
    monkeypatch.setattr(sys, "platform", "linux")
    kvm_vm.stop_on_quit()
    assert stopped == []
    kvm_vm._save(created=1.0)
    monkeypatch.setattr(sys, "platform", "darwin")
    kvm_vm.stop_on_quit()
    assert stopped == []
    monkeypatch.setattr(sys, "platform", "linux")
    with kvm_vm.HOLDS.using():       # a run still uses it: it goes on without the app
        kvm_vm.stop_on_quit()
    assert stopped == []
    kvm_vm.stop_on_quit()
    assert stopped == [10.0]


@LINUX_HOST
def test_status_says_what_the_page_shows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(toolchains, "machine", lambda: "x86_64")
    monkeypatch.setattr(kvm_vm, "kvm_problem", lambda dev="/dev/kvm": "this PC has no KVM")
    st = kvm_vm.status()
    assert st["state"] == "unavailable" and st["detail"] == "This PC has no KVM."
    assert st["id"] == "pc-linux-vm" and st["where"] == "this PC" and "QEMU" in st["about"]
    _ready_here(monkeypatch)
    monkeypatch.setattr(kvm_vm, "pid", lambda: 0)
    st = kvm_vm.status()
    assert st["state"] == "absent" and "MB" in st["setup_about"]
    kvm_vm._save(created=1.0, error="Debian could not be downloaded")
    assert kvm_vm.status()["state"] == "failed"
    kvm_vm._save(ready=True, error="")
    assert kvm_vm.status()["state"] == "stopped"
    monkeypatch.setattr(kvm_vm, "pid", lambda: 77)
    assert kvm_vm.status()["state"] == "running"


# ---------------------------------------------------------------- CLI and page


@LINUX_HOST
def test_the_cli_drives_this_pcs_vm_on_linux(monkeypatch, capsys):
    from harness.machines import cli

    _set_up(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    p = argparse.ArgumentParser()
    cli.add_parser(p.add_subparsers())
    args = p.parse_args(["machines", "vm", "settings", "--memory-mb", "2048", "--cpus", "1"])
    assert args.func(args) == 0
    assert kvm_vm.settings()["memory_mb"] == 2048
    assert "This PC's Linux VM: running" in capsys.readouterr().out
    assert args.func(p.parse_args(["machines", "list"])) == 0
    assert "a VM on this PC, without Incus" in capsys.readouterr().out
    monkeypatch.setattr(kvm_vm, "unavailable", lambda: "this PC has no KVM")
    args = p.parse_args(["machines", "vm", "set-up", "--yes"])
    assert args.func(args) == 1
    assert "cannot be set up: this PC has no KVM" in capsys.readouterr().err


@LINUX_HOST
def test_the_page_shows_its_card_and_its_actions_are_checked(monkeypatch):
    from harness.ui import machines_routes as routes

    assert routes.PC_VM == kvm_vm.ID
    _ready_here(monkeypatch)
    monkeypatch.setattr(kvm_vm, "pid", lambda: 0)
    facts = _pc(16, 8)
    monkeypatch.setattr(kvm_vm, "host_facts", lambda **kw: dict(facts))
    got = routes.action(None, routes.PC_VM, "settings", {"memory_mb": 6 * GB, "cpus": 4})
    assert got["ok"] and got["linux_vm"]["settings"]["memory_mb"] == 6 * GB
    bad = routes.action(None, routes.PC_VM, "settings", {"memory_mb": 12 * GB})
    assert bad == {"ok": False, "error": "Memory for the Linux VM must be from 1 GB to 8 GB "
                                         "on this PC."}
    started = []
    monkeypatch.setattr(kvm_vm, "set_up_in_background", lambda: started.append(1))
    assert routes.action(None, routes.PC_VM, "set-up", {})["ok"] is False and not started
    assert routes.action(None, routes.PC_VM, "set-up", {"confirm": True})["ok"] and started
    monkeypatch.setattr(kvm_vm, "unavailable", lambda: "this PC has no KVM")
    said = routes.action(None, routes.PC_VM, "set-up", {"confirm": True})
    assert said == {"ok": False, "error": "This PC's Linux VM cannot be set up: this PC has "
                                          "no KVM."}
    monkeypatch.setattr(routes, "_this_pc_more", dict)
    monkeypatch.setattr(join, "this_pc", lambda: {"id": "this-pc", "detail": "x"})
    from harness.machines import capabilities

    monkeypatch.setattr(capabilities, "here", lambda needs: {})
    assert routes.answer(None)["linux_vm"]["id"] == kvm_vm.ID
    js = (ROOT / "harness/ui/page/machines.js").read_text(encoding="utf-8")
    assert "machinePost(id, action, body)" in js and "vm.setup_about" in js
    assert "'mac-linux-vm'" in js     # (the Mac's card, when the server gives no id)
