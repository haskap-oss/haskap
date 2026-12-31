# tests/machines/test_local_vm.py
# Purpose: This Mac's Linux VM offline, with stand-ins (no VM is started here): its memory and
#   cores scale with the Mac and are held to its limits, and the person's setting is kept; its
#   pins are declared between the marker lines and refused while incomplete, and the pin
#   script's block resolves to complete pins; a download is kept only with its pinned size and
#   sha256; the runner's signature must carry the virtualization entitlement; the disk is
#   written sparse; the first-boot data gives one user without sudo, an SSH server on the VM's
#   own socket alone and the idle power-off; the runner's command uses
#   Virtualization.framework's devices with the saved memory and cores; SSH uses this VM's key
#   and pinned host key alone; what a Mac says of an entry that needs the VM; a run's session
#   (its plan and context across the wire, its sockets forwarded home, Haskap's broker on the
#   guest's side); and the Settings actions.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from adapters._shared.injail import unix_client
from harness.machines import local_vm, vm_guest, vm_session
from harness.machines.registry import MachineError
from harness.runtime import toolchains, winsock_unix

ROOT = Path(__file__).resolve().parents[2]
GB = 1024
MAC_HOST = pytest.mark.skipif(
    sys.platform == "win32",
    reason="this Mac's VM (vfkit, a sparse disk, its sockets forwarded home over SSH) runs on macOS "
           "only: Windows reports no allocated blocks, its paths are not POSIX and no run is sent to it")


@pytest.fixture(autouse=True)
def _own_places(tmp_path, monkeypatch):
    import harness.paths

    conf, data = tmp_path / "settings", tmp_path / "data"
    conf.mkdir()
    data.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(harness.paths, "data_dir", lambda: data)
    monkeypatch.setattr(local_vm, "_setting_up", None)
    return tmp_path


def _mac(ram_gb: int, cores: int) -> dict:
    return {"memory_mb": ram_gb * GB, "cores": cores}


# ---------------------------------------------------------------- memory and cores


@pytest.mark.parametrize("ram,cores,mem,cpus,mem_max,cpu_max", [
    (8, 4, 2 * GB, 2, 4 * GB, 4),       # an 8 GB Air
    (16, 4, 4 * GB, 2, 8 * GB, 4),
    (32, 10, 8 * GB, 4, 16 * GB, 10),
    (64, 12, 8 * GB, 4, 32 * GB, 12),   # the default stops at 8 GB and 4 cores
    (24, 2, 6 * GB, 1, 12 * GB, 2),
])
def test_defaults_and_limits_scale_with_the_mac(ram, cores, mem, cpus, mem_max, cpu_max):
    lim = local_vm.limits(_mac(ram, cores))
    assert (lim["memory_mb"]["default"], lim["cpus"]["default"]) == (mem, cpus)
    assert (lim["memory_mb"]["max"], lim["cpus"]["max"]) == (mem_max, cpu_max)
    assert (lim["memory_mb"]["min"], lim["cpus"]["min"]) == (1 * GB, 1)
    assert local_vm.settings(_mac(ram, cores)) == {"memory_mb": mem, "cpus": cpus, "custom": []}


def test_a_mac_that_cannot_be_read_gets_two_gb_and_two_cores():
    lim = local_vm.limits({"memory_mb": 0, "cores": 0})
    assert lim["memory_mb"]["default"] == lim["memory_mb"]["max"] == 2 * GB
    assert lim["cpus"]["default"] == lim["cpus"]["max"] == 2


def test_host_facts_read_performance_cores_then_all_cores():
    got = {"hw.memsize": 16 * GB * local_vm.MB, "hw.perflevel0.physicalcpu": 4,
           "hw.physicalcpu": 10}
    assert local_vm.host_facts(lambda n: got.get(n, 0)) == {"memory_mb": 16 * GB, "cores": 4}
    del got["hw.perflevel0.physicalcpu"]
    assert local_vm.host_facts(lambda n: got.get(n, 0))["cores"] == 10


def test_settings_are_kept_and_held_to_this_macs_limits():
    mac = _mac(16, 4)
    assert local_vm.save_settings({"memory_mb": 3 * GB, "cpus": 3}, mac) == {
        "memory_mb": 3 * GB, "cpus": 3, "custom": ["memory_mb", "cpus"]}
    # Read again from the file, and on a smaller Mac held to what that Mac may give.
    assert local_vm.settings(mac)["memory_mb"] == 3 * GB
    assert local_vm.settings(_mac(4, 2)) == {"memory_mb": 2 * GB, "cpus": 2,
                                             "custom": ["memory_mb", "cpus"]}
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert os.stat(local_vm._settings_path()).st_mode & 0o777 == 0o600
    # One value changed keeps the other; "default" forgets it.
    assert local_vm.save_settings({"cpus": 1}, mac)["memory_mb"] == 3 * GB
    assert local_vm.save_settings({"memory_mb": None}, mac) == {
        "memory_mb": 4 * GB, "cpus": 1, "custom": ["cpus"]}


@pytest.mark.parametrize("values,word", [
    ({"memory_mb": 512}, "Memory"), ({"memory_mb": 9 * GB}, "Memory"),
    ({"memory_mb": "4096"}, "Memory"), ({"memory_mb": True}, "Memory"),
    ({"cpus": 0}, "CPU cores"), ({"cpus": 5}, "CPU cores"), ({"cpus": 2.5}, "CPU cores"),
])
def test_settings_outside_the_limits_are_refused_and_nothing_is_saved(values, word):
    mac = _mac(16, 4)
    local_vm.save_settings({"memory_mb": 2 * GB, "cpus": 2}, mac)
    with pytest.raises(MachineError, match=word):
        local_vm.save_settings(values, mac)
    assert local_vm.settings(mac)["memory_mb"] == 2 * GB and local_vm.settings(mac)["cpus"] == 2


# ---------------------------------------------------------------- pins


def _declared() -> dict:
    return yaml.safe_load((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"))


def test_the_vm_is_declared_and_never_set_up_from_an_incomplete_pin(monkeypatch):
    doc = _declared()
    for name in ("vfkit", "mac_vm_image"):
        for plat in ("darwin-arm64", "darwin-x64"):
            block = toolchains.resolve(doc[name], plat)
            pinned = all(block.get(k) for k in ("url", "sha256", "size"))
            # Each Mac's block is a whole pin or says why there is none.
            assert pinned != bool(block.get("unavailable")), (name, plat, block)
            if pinned:
                assert block["url"].startswith("https://")
                assert len(block["sha256"]) == 64 and block.get("checked")
    assert doc["vfkit"]["licence"] == "Apache-2.0"
    # Off a Mac it is not offered at all.
    assert "Mac app" in local_vm.unavailable()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(local_vm, "pins", lambda: {
        "vfkit": {"url": "https://x/vfkit", "sha256": "a" * 64, "size": 1},
        "image": {"url": "https://x/i.tar.xz", "sha256": "", "size": 1}})
    assert "no complete pin of the VM's image" in local_vm.unavailable()
    with pytest.raises(MachineError, match="cannot be set up"):
        local_vm.create()


def test_the_pin_script_writes_complete_pins_between_the_markers():
    from scripts import macos_vm_pin as pin

    body = b"vfkit-bytes"
    sha = hashlib.sha256(body).hexdigest()
    rel = {"tag_name": "v9.9.9", "assets": [
        {"name": "vfkit-unsigned", "browser_download_url": "https://e/u", "size": 1},
        {"name": "vfkit", "browser_download_url": "https://e/vfkit", "size": len(body),
         "digest": "sha256:" + sha}]}
    digests = lambda url: (sha, hashlib.sha512(body).hexdigest(), len(body))
    v = pin.vfkit_pin("v9.9.9", get=lambda url: json.dumps(rel).encode(), digests=digests)
    assert v["version"] == "9.9.9" and v["sha256"] == sha
    # A download that is not what the publisher records is never pinned.
    with pytest.raises(SystemExit, match="not what GitHub records"):
        pin.vfkit_pin("", get=lambda url: json.dumps(rel).encode(),
                      digests=lambda url: ("0" * 64, "", len(body)))
    name = "debian-13-genericcloud-arm64-20261110-1.tar.xz"
    sums = f"{hashlib.sha512(body).hexdigest()}  {name}\n".encode()
    img = pin.image_pin("20261110-1", "arm64", get=lambda url: sums, digests=digests)
    assert img["url"].endswith("/20261110-1/" + name) and img["sha512"]
    with pytest.raises(SystemExit, match="SHA512SUMS"):
        pin.image_pin("20261110-1", "arm64", get=lambda url: sums,
                      digests=lambda url: (sha, "f" * 128, 1))
    assert pin.debian_latest(lambda url: b'<a href="20261001-9/">x</a><a href="20261110-1/">')\
        == "20261110-1"
    text = pin.replaced((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"),
                        pin.block(v, {"darwin-arm64": img}, "2026-11-23"))
    doc = yaml.safe_load(text)
    arm = toolchains.resolve(doc["mac_vm_image"], "darwin-arm64")
    assert (arm["sha256"], arm["size"], arm["member"]) == (sha, len(body), "disk.raw")
    assert "unavailable" in toolchains.resolve(doc["mac_vm_image"], "darwin-x64")
    assert toolchains.resolve(doc["vfkit"], "darwin-x64")["url"] == "https://e/vfkit"
    assert doc["incus"]["version"]  # the rest of the file is as it was


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_download_is_kept_only_with_its_pinned_size_and_sha256(tmp_path):
    body = b"x" * 5000
    sha = hashlib.sha256(body).hexdigest()
    opener = lambda url, timeout=0: _Resp(body)
    dest = tmp_path / "got"
    local_vm.download("https://e/f", sha, len(body), dest, opener=opener)
    assert dest.read_bytes() == body
    for bad_sha, size in (("0" * 64, len(body)), (sha, len(body) - 1), (sha, len(body) + 1)):
        other = tmp_path / "other"
        with pytest.raises(MachineError, match="refused"):
            local_vm.download("https://e/f", bad_sha, size, other, opener=opener)
        assert not other.exists() and not list(tmp_path.glob("*.part"))
    with pytest.raises(MachineError, match="not an https"):
        local_vm.download("http://e/f", sha, len(body), dest, opener=opener)


def test_the_runner_must_carry_the_virtualization_entitlement(tmp_path):
    binary = tmp_path / "vfkit"
    binary.write_bytes(b"x")

    def tool_for(entitled_after: int, verify_ok: bool = True):
        calls = []

        def tool(argv, timeout=0):
            calls.append(argv)
            if "--verify" in argv:
                return (0 if verify_ok else 1), ""
            if "-d" in argv:
                signed = sum(1 for c in calls if "--sign" in c)
                return 0, (local_vm.ENTITLEMENT if signed >= entitled_after else "")
            return 0, ""
        return tool, calls

    tool, calls = tool_for(0)
    assert local_vm.check_signature(binary, tool) == "published"
    assert not any("--sign" in c for c in calls)
    # A published file without it is signed ad hoc with that one entitlement, as the person.
    tool, calls = tool_for(1)
    assert local_vm.check_signature(binary, tool) == "ad-hoc"
    sign = next(c for c in calls if "--sign" in c)
    assert sign[:4] == ["/usr/bin/codesign", "--force", "--sign", "-"] and "sudo" not in sign
    assert local_vm.ENTITLEMENT in (tmp_path / "vz.entitlements").read_text(encoding="utf-8")
    tool, _ = tool_for(99)
    with pytest.raises(MachineError, match="entitlement"):
        local_vm.check_signature(binary, tool)


@MAC_HOST
def test_the_disk_is_written_sparse_and_grown(tmp_path):
    raw = b"\x01" * 4096 + bytes(3 << 20) + b"\x02" * 4096
    archive = tmp_path / "image.tar.xz"
    with tarfile.open(archive, "w:xz") as tar:
        info = tarfile.TarInfo("disk.raw")
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))
    disk = tmp_path / "disk.raw"
    local_vm.write_disk(archive, disk, size_gb=1)
    st = disk.stat()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert st.st_size == 1 << 30 and st.st_mode & 0o777 == 0o600
    assert st.st_blocks * 512 < 2 << 20            # only what was written takes space
    with open(disk, "rb") as fh:
        assert fh.read(len(raw)) == raw
    with pytest.raises(MachineError, match="does not hold"):
        local_vm.write_disk(archive, disk, member="other.raw")


# ---------------------------------------------------------------- first boot, runner, SSH


def _keys(tmp_path) -> dict:
    def keygen(path: Path, comment: str) -> None:
        path.write_text(f"PRIVATE {comment}\n", encoding="utf-8")
        path.with_name(path.name + ".pub").write_text(f"ssh-ed25519 AAAA{comment} {comment}\n", encoding="utf-8")

    return local_vm.keys(keygen)


def test_first_boot_gives_one_user_no_sudo_and_ssh_on_the_vms_own_socket(tmp_path):
    k = _keys(tmp_path)
    user, meta = local_vm.cloud_init(k)
    assert user.startswith("#cloud-config\n") and "instance-id: mac-linux-vm" in meta
    doc = yaml.safe_load(user)
    assert doc["users"] == [{"name": "haskap", "shell": "/bin/bash", "lock_passwd": True,
                             "ssh_authorized_keys": [k["login_pub"]]}]
    assert "sudo" not in user and "default" not in doc["users"]
    # The guest's host key is the one made (and pinned) here, before it ever boots.
    assert doc["ssh_keys"]["ed25519_public"] == k["host_pub"]
    kh = (local_vm.secrets_dir() / "known_hosts").read_text(encoding="utf-8")
    assert kh == "haskap-vm ssh-ed25519 AAAAhaskap-vm-host\n"
    assert {"bubblewrap", "xvfb", "python3", "nftables"} <= set(doc["packages"])
    assert "incus" not in doc["packages"]
    files = {f["path"]: f["content"] for f in doc["write_files"]}
    assert f"ListenStream=vsock::{local_vm.VSOCK_PORT}" in files[
        "/etc/systemd/system/haskap-ssh.socket"]
    conf = files["/etc/ssh/haskap_sshd_config"]
    assert "PasswordAuthentication no" in conf and "AllowUsers haskap" in conf
    assert "PermitRootLogin no" in conf and "PermitListen none" in conf
    assert "AllowStreamLocalForwarding yes" in conf and "PermitOpen none" not in conf.splitlines()
    assert "systemctl poweroff" in files["/usr/local/sbin/haskap-idle"]
    cmds = doc["runcmd"]
    # The network SSH server is off, and Haskap's own comes up last (a guest that answers
    # has finished).
    assert ["systemctl", "disable", "--now", "ssh.service", "ssh.socket"] in cmds
    assert cmds[-1] == ["systemctl", "enable", "--now", "haskap-ssh.socket"]
    assert cmds[0][:2] == ["install", "-d"] and "/Users" in cmds[0]


@MAC_HOST
def test_the_runner_starts_a_virtualization_framework_vm_with_the_saved_size(monkeypatch):
    local_vm.save_settings({"memory_mb": 3 * GB, "cpus": 3}, _mac(16, 4))
    monkeypatch.setattr(local_vm, "host_facts", lambda read=None: _mac(16, 4))
    cmd = local_vm.argv(Path("/t/vfkit"), local_vm.settings(), mac="52:54:00:aa:bb:cc",
                        first_boot=True)
    assert cmd[:5] == ["/t/vfkit", "--cpus", "3", "--memory", "3072"]
    devices = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--device"]
    assert any(d.startswith("virtio-blk,path=") and d.endswith("disk.raw") for d in devices)
    assert "virtio-net,nat,mac=52:54:00:aa:bb:cc" in devices
    assert "virtio-balloon" in devices and "virtio-rng" in devices
    assert any(d.startswith(f"virtio-vsock,port={local_vm.VSOCK_PORT},socketURL=")
               and d.endswith("ssh.sock,connect") for d in devices)
    # No folder of the Mac is shared, nothing emulated, no port forwarded.
    text = " ".join(cmd)
    assert "virtio-fs" not in text and "qemu" not in text.lower() and "sudo" not in text
    assert cmd[cmd.index("--bootloader") + 1].startswith("efi,variable-store=")
    assert "--cloud-init" in cmd
    later = local_vm.argv(Path("/t/vfkit"), local_vm.settings(), mac="52:54:00:aa:bb:cc")
    assert "--cloud-init" not in later


def test_ssh_uses_this_vms_key_and_pinned_host_key_alone():
    cmd = local_vm.ssh_argv("true", local=(("/h/a.sock", "/g/a.sock"),),
                            reverse=(("/g/r.sock", "/h/r.sock"),))
    opts = {o.split("=", 1)[0]: o.split("=", 1)[1]
            for i, o in enumerate(cmd) if cmd[i - 1] == "-o"}
    d = local_vm.secrets_dir()
    assert cmd[:5] == ["/usr/bin/ssh", "-F", "/dev/null", "-i", str(d / "id_ed25519")]
    assert opts["IdentitiesOnly"] == "yes" and opts["IdentityAgent"] == "none"
    assert opts["StrictHostKeyChecking"] == "yes" and opts["HostKeyAlias"] == "haskap-vm"
    assert opts["UserKnownHostsFile"] == f'"{d / "known_hosts"}"'   # one file, spaces and all
    assert opts["GlobalKnownHostsFile"] == "/dev/null" and opts["ForwardAgent"] == "no"
    assert opts["ProxyCommand"].startswith("/usr/bin/nc -U ")
    assert ".ssh" not in " ".join(cmd) and "SSH_AUTH_SOCK" not in local_vm.ssh_env()
    assert cmd[cmd.index("-L") + 1] == "/h/a.sock:/g/a.sock"
    assert cmd[cmd.index("-R") + 1] == "/g/r.sock:/h/r.sock"
    assert cmd[-3:] == ["--", "haskap-vm", "true"]


def test_start_refuses_a_vm_that_was_never_made_and_use_one_not_set_up():
    with pytest.raises(MachineError, match="not set up yet"):
        local_vm.start()
    with pytest.raises(MachineError, match="not set up yet"), local_vm.use():
        pass
    assert local_vm.stop() is False


# A first boot that was cut short (Haskap quit) never goes on: its disk is made again; one that
# finished is kept.
def test_a_disk_whose_first_boot_was_cut_short_is_made_again(monkeypatch):
    p, img = local_vm._paths(), {"url": "https://x/i.tar.xz", "sha256": "0", "size": 1}
    monkeypatch.setattr(local_vm, "unavailable", lambda: "")
    monkeypatch.setattr(local_vm, "install_runner", lambda **kw: None)
    monkeypatch.setattr(local_vm, "pins", lambda: {"image": img})
    monkeypatch.setattr(local_vm, "keys", dict)
    monkeypatch.setattr(local_vm, "cloud_init", lambda k: ("user", "meta"))
    monkeypatch.setattr(local_vm, "download", lambda url, sha, size, dest, **kw:
                        dest.write_text("archive"))
    monkeypatch.setattr(local_vm, "write_disk", lambda a, dest, **kw: dest.write_text("new"))
    for booted, disk in ((True, "old"), (False, "new")):
        p["disk"].write_text("old")
        local_vm._save(created=1.0, booted=booted, started_with={"memory_mb": 2048, "cpus": 2})
        local_vm.create()
        assert p["disk"].read_text() == disk
    # (Made again and not started yet: kept by the next look.)
    p["disk"].write_text("fresh")
    local_vm.create()
    assert p["disk"].read_text() == "fresh"


# Where the data folder's path is too long for a socket, two Haskaps' VMs have a folder each.
def test_two_haskaps_with_long_paths_never_share_the_vms_sockets(monkeypatch, tmp_path):
    monkeypatch.setattr(local_vm.Path, "home", lambda: tmp_path)
    seen = set()
    for name in ("one", "two"):
        long = tmp_path / ("d" * 100) / name
        long.mkdir(parents=True)
        monkeypatch.setattr(local_vm, "home", lambda d=long: d)
        seen.add(local_vm.socket_dir())
        assert local_vm.socket_dir().parent == tmp_path
    assert len(seen) == 2


def test_start_waits_for_ssh_and_forgets_the_first_boot_data(tmp_path, monkeypatch):
    monkeypatch.setattr(local_vm, "host_facts", lambda read=None: _mac(16, 4))
    p = local_vm._paths()
    p["disk"].write_bytes(b"")
    p["user_data"].write_text("#cloud-config\nssh_keys: secret\n", encoding="utf-8")
    local_vm._save(created=1.0, mac="52:54:00:00:00:01", booted=False)
    monkeypatch.setattr(local_vm, "runner", lambda: Path("/t/vfkit"))
    monkeypatch.setattr(local_vm, "pid", lambda: 0)
    started, waited = [], []

    def popen(cmd, **kw):
        started.append((cmd, kw))
        return SimpleNamespace(pid=4242, poll=lambda: None)

    got = local_vm.start(popen=popen, wait=lambda seconds, proc: waited.append(seconds))
    assert got["pid"] == 4242 and waited == [local_vm.FIRST_BOOT_WAIT]
    cmd, kw = started[0]
    assert "--cloud-init" in cmd and kw["start_new_session"] is True
    assert set(kw["env"]) == {"PATH", "HOME"}
    assert "secret" not in p["user_data"].read_text(encoding="utf-8") and local_vm.state()["booted"] is True
    local_vm.start(popen=popen, wait=lambda seconds, proc: waited.append(seconds))
    assert "--cloud-init" not in started[1][0] and waited[1] == local_vm.BOOT_WAIT


def test_the_guest_gets_haskaps_own_files_and_its_linux_setup_without_sudo(monkeypatch,
                                                                           tmp_path):
    import harness.paths

    src = tmp_path / "Haskap App"
    (src / "harness").mkdir(parents=True)
    (src / "setup.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (src / ".venv").mkdir()
    (src / ".venv" / "big").write_text("x", encoding="utf-8")
    monkeypatch.setattr(harness.paths, "harness_root", lambda: src)
    calls = []

    def call(command, *, stdin=None, timeout=0):
        names = []
        if stdin is not None:
            with tarfile.open(fileobj=stdin, mode="r:gz") as tar:
                names = tar.getnames()
        calls.append((command, names))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    local_vm.provision(runner_=call)
    unpack, names = calls[0]
    assert "./setup.sh" in names and not any(".venv" in n for n in names)
    assert "! -name .venv" in unpack and "'" + str(src) + "'" in unpack
    setup = calls[1][0]
    assert "./setup.sh --required-only --no-start" in setup
    assert "HASKAP_LINUX_DESKTOP=1" in setup and "sudo" not in setup
    assert f"HASKAP_HOME={local_vm.GUEST_HOME}" in setup
    assert local_vm.state()["ready"] is True
    # Nothing is sent again while Haskap's files are the same.
    local_vm.provision(runner_=call)
    assert len(calls) == 3


# Haskap's own data, settings and state (provider keys, sign-ins, runs), wherever they are in
# the checkout, a move's backups of them, and the checkout's dotenv files never reach the
# guest: only Haskap's code is copied there.
def test_the_guest_never_gets_the_persons_data_or_dotenv_files(monkeypatch, tmp_path):
    import harness.paths

    src = tmp_path / "haskap"
    (src / "harness").mkdir(parents=True)
    (src / "harness" / "x.py").write_text("", encoding="utf-8")
    (src / "setup.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (src / ".env").write_text("OPENAI_API_KEY=sk-secret\n", encoding="utf-8")
    (src / ".env.example").write_text("OPENAI_API_KEY=\n", encoding="utf-8")
    (src / "mydata" / "config").mkdir(parents=True)
    (src / "mydata" / "config" / "keys.json").write_text("{}", encoding="utf-8")
    (src / "haskap-data.before-move" / "config").mkdir(parents=True)
    (src / "haskap-data.before-move" / "config" / "keys.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(harness.paths, "harness_root", lambda: src)
    monkeypatch.setattr(harness.paths, "haskap_home", lambda: src / "mydata")
    monkeypatch.setattr(harness.paths, "config_dir", lambda: src / "mydata" / "config")
    monkeypatch.setattr(harness.paths, "state_dir", lambda: src / "mydata" / "state")
    stamp = local_vm.source_stamp(src)
    (src / "harness" / "native" / "target" / "release").mkdir(parents=True)
    (src / "harness" / "native" / "target" / "release" / "made_here").write_text("", encoding="utf-8")
    with local_vm._source_archive(src) as fh, tarfile.open(fileobj=fh, mode="r:gz") as tar:
        names = [n.removeprefix("./") for n in tar.getnames()]
    assert "harness/x.py" in names and "setup.sh" in names and ".env.example" in names
    assert ".env" not in names
    assert not any(n.startswith(("mydata", "haskap-data")) for n in names)
    # Nor what cargo made for this computer, which is no change of Haskap's either.
    assert not any("target" in n for n in names) and local_vm.source_stamp(src) == stamp
    # A data folder that is the checkout itself: nothing is sent.
    monkeypatch.setattr(harness.paths, "haskap_home", lambda: src)
    with pytest.raises(MachineError), local_vm._source_archive(src):
        pass


def test_status_says_what_the_page_shows(monkeypatch):
    assert local_vm.status()["state"] == "unavailable"
    monkeypatch.setattr(local_vm, "unavailable", lambda: "")
    monkeypatch.setattr(local_vm, "pid", lambda: 0)
    st = local_vm.status()
    assert st["state"] == "absent" and st["label"] == "This Mac's Linux VM"
    assert st["settings"]["memory_mb"] and st["limits"]["cpus"]["max"]
    local_vm._save(created=1.0, error="Debian could not be downloaded")
    assert local_vm.status()["state"] == "failed"
    local_vm._save(ready=True, error="")
    assert local_vm.status()["state"] == "stopped"
    monkeypatch.setattr(local_vm, "pid", lambda: 77)
    st = local_vm.status()
    assert st["state"] == "running" and st["running"] and "5 minutes" in st["detail"]


def test_it_stops_with_the_app_only_on_a_mac_and_only_when_made(monkeypatch):
    stopped = []
    monkeypatch.setattr(local_vm, "stop", lambda grace=0: stopped.append(grace))
    local_vm._save(created=1.0)
    local_vm.stop_on_quit()
    assert stopped == []
    monkeypatch.setattr(sys, "platform", "darwin")
    local_vm.stop_on_quit()
    assert stopped == [10.0]


# ---------------------------------------------------------------- which entries, and refusals


def _entry(**kw):
    base = {"name": "Thing", "kind": "tool", "platforms": ("linux-x64", "linux-arm64",
                                                      "darwin-arm64", "darwin-x64"),
                "sandbox": SimpleNamespace(needs=()), "network": SimpleNamespace(web="none"),
                "models": SimpleNamespace(intercept=()), "pack": None,
                "controls": {"risky_commands": "none"}, "compute": SimpleNamespace(gpu="none")}
    base.update(kw)
    return SimpleNamespace(**base)


def test_what_runs_in_the_vm_and_what_stays_native_or_refused(monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    assert local_vm.reason(_entry()) == ""
    for need in ("display", "container", "container-engine", "container-daemon",
                 "service-stack"):
        assert local_vm.reason(_entry(sandbox=SimpleNamespace(needs=(need,))))
    assert "public web" in local_vm.reason(_entry(network=SimpleNamespace(web="public")))
    assert local_vm.reason(_entry(models=SimpleNamespace(intercept=("api.openai.com",))))
    assert "checked" in local_vm.reason(_entry(controls={"risky_commands": "execve-audit"}))
    assert local_vm.reason(_entry(platforms=("linux-x64", "linux-arm64"))) == "runs only on Linux"
    # Not what the VM takes away: an x86-only build (nothing is emulated), a required GPU.
    assert local_vm.reason(_entry(platforms=("linux-x64",))) == ""
    assert local_vm.reason(_entry(sandbox=SimpleNamespace(needs=("display",)),
                                  platforms=("linux-x64", "darwin-arm64"))) == ""
    assert local_vm.reason(_entry(sandbox=SimpleNamespace(needs=("display", "gpu")))) == ""
    assert local_vm.reason(_entry(compute=SimpleNamespace(gpu="required"),
                                  controls={"risky_commands": "execve-audit"})) == ""


def test_a_mac_offers_the_vm_instead_of_refusing_and_runs_there_once_set_up(monkeypatch):
    from harness.entries import install, registry, support

    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(local_vm, "unavailable", lambda: "")
    goose = registry.get("goose").manifest          # every command checked at exec
    why = support.here_refusal(goose, "api_key", "local")
    assert "this Mac's Linux VM" in why and "Set up the Linux VM" in why
    assert "seccomp" not in why
    local_vm._save(created=1.0, ready=True)
    assert support.here_refusal(goose, "api_key", "local") == ""
    linux_only = registry.get("gpt-researcher").manifest
    assert support.here_refusal(linux_only, "api_key", "local") == ""
    # An x86-only entry stays refused with its platforms (the VM is this Mac's architecture).
    x86 = registry.get("mini-swe-agent").manifest
    assert "runs only on" in support.here_refusal(x86, "api_key", "local")


def test_linux_says_nothing_of_the_vm():
    from harness.entries import registry, support

    if sys.platform != "linux":
        pytest.skip("Linux's own refusals")
    why = support.here_refusal(registry.get("goose").manifest, "api_key", "local")
    assert "VM" not in why


# ---------------------------------------------------------------- a run's session


def test_a_plan_and_a_context_cross_the_wire_whole():
    from harness.entries.contract import AgentJail, LaunchPlan

    plan = LaunchPlan(argv=("/i/bin/x", "run"), env={"A": "b"}, chdir=Path("/w"),
                      ro=(Path("/i"),), rw=(Path("/w"), Path("/o")), hidden=(Path("/w/.s"),),
                      system_build_tools=False, model_names={"m": "n"}, meter_bound=7,
                      offered_skills=Path("/s/skills"), hosts=("example.org",),
                      agent_jails=(AgentJail(host="h", command="c", connection="api_key",
                                             binary=Path("/b"), flags=("-x",), env={}),))
    data = json.loads(json.dumps(vm_guest.plan_data(plan)))
    assert vm_guest.plan_from(data) == plan


@MAC_HOST
def test_only_the_runs_own_sockets_are_forwarded_home(tmp_path):
    tmp = tmp_path / "t"
    tmp.mkdir()
    srv = winsock_unix.unix_bind(str(tmp / "relay.sock"))
    (tmp / "icept").mkdir()
    try:
        socks, folders = vm_session._sockets_and_folders(
            {"proxy_socket": "/tmp/relay.sock", "risk_socket": "", "entry": "x",
             "intercept_dir": "/tmp/icept", "ask_socket": "/tmp/none.sock", "plan": {}}, tmp)
    finally:
        srv.close()
    assert socks == [str(tmp / "relay.sock")] and folders == [tmp / "icept"]


class _Transport:
    def __init__(self):
        self.ran = []

    def run(self, command, *, stdin=None, stdout=None, timeout=0):
        self.ran.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")


@MAC_HOST
def test_the_broker_there_gets_the_runs_sockets_and_refuses_what_the_vm_does_not_give(tmp_path):
    tmp = tmp_path / "t"
    tmp.mkdir()
    srv = winsock_unix.unix_bind(str(tmp / "relay.sock"))
    dial = winsock_unix.unix_bind(str(tmp / "dial.sock"))
    started = []

    def popen(argv):
        started.append(argv)
        return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(b"ready\n"),
                               stderr=io.BytesIO(), kill=lambda: None,
                               wait=lambda timeout=0: 0)

    t = _Transport()
    s = vm_session.Session(transport=t, popen=popen, guest="PY")
    s.places = []
    try:
        for bad in ({"signin": True}, {"agents_socket": "/tmp/a.sock"}):
            with pytest.raises(vm_session.VmRefused):
                s.broker({"op": "launch", **bad}, tmp)
        assert started == []
        request = {"op": "launch", "proxy_socket": "/tmp/relay.sock", "preview_dir": "/x",
                   "preview_socket": "/tmp/dial.sock",
                   "exec_record": str(tmp_path / "run" / "execve-audit.jsonl")}
        here = s.broker(request, tmp)
    finally:
        srv.close()
        dial.close()
    argv = started[0]
    relay, home = str(tmp / "relay.sock"), str(tmp / "dial.sock")
    # The run's model relay and its preview's way home, each forwarded to the Mac.
    forwarded = {argv[k + 1] for k, a in enumerate(argv) if a == "-R"}
    assert forwarded == {f"{relay}:{relay}", f"{home}:{home}"}
    assert argv[argv.index("-L") + 1] == f"{here}:/tmp/hx-vm-{s.id}/broker.sock"
    assert argv[-1] == "PY -m harness.machines.vm_guest broker"
    assert request["preview_dir"] == "/x" and Path(here).parent == tmp
    made = next(c for c in t.ran if c.startswith("mkdir -p -m 700"))
    assert str(tmp_path / "run") in made and str(tmp) in made


def test_haskaps_own_broker_serves_on_the_guests_side(tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("the guest's side is Linux")
    sock = tmp_path / "b" / "broker.sock"
    proc = subprocess.Popen([sys.executable, "-m", "harness.machines.vm_guest", "broker"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=ROOT)
    try:
        proc.stdin.write(json.dumps({"socket": str(sock), "private_tmp": str(tmp_path),
                                     "writable": [str(tmp_path)]}).encode() + b"\n")
        proc.stdin.flush()
        assert proc.stdout.readline().strip() == b"ready"
        with unix_client.connect(str(sock)) as c:
            c.sendall(b'{"op": "launch", "entry": "no-such-entry"}\n')
            said = json.loads(c.makefile("rb").readline())
        assert said["event"] == "refused" and "no catalog entry" in said["reason"]
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0 and not sock.exists()
    finally:
        proc.kill()


def test_a_native_entry_never_touches_the_vm(monkeypatch):
    from harness.entries import run

    monkeypatch.setattr(vm_session, "wanted", lambda m, pack=None: "")
    monkeypatch.setattr(vm_session, "open_session",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("not used")))
    assert run._in_linux_vm({"entry_id": "goose", "connection": "api_key", "model": "m"}) is None
    assert run._in_linux_vm({"entry_id": "no-such-entry"}) is None


def test_an_entry_that_needs_the_vm_is_refused_plainly_when_it_is_not_set_up(monkeypatch):
    from harness.entries import run

    monkeypatch.setattr(vm_session, "wanted", lambda m, pack=None: "needs a virtual display")
    with pytest.raises(run.EntryRefused, match="not set up yet"):
        run._in_linux_vm({"entry_id": "goose", "connection": "api_key", "model": "m"})


# ---------------------------------------------------------------- Settings


def test_settings_actions_are_checked_on_the_server(monkeypatch):
    from harness.ui import machines_routes as routes

    assert routes.LINUX_VM == local_vm.ID
    assert routes.action(None, routes.LINUX_VM, "settings", {"cpus": 1})["ok"] is False
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(local_vm, "host_facts", lambda read=None: _mac(16, 4))
    monkeypatch.setattr(local_vm, "unavailable", lambda: "")
    monkeypatch.setattr(local_vm, "pid", lambda: 0)
    got = routes.action(None, routes.LINUX_VM, "settings", {"memory_mb": 6 * GB, "cpus": 4})
    assert got["ok"] and got["linux_vm"]["settings"]["memory_mb"] == 6 * GB
    bad = routes.action(None, routes.LINUX_VM, "settings", {"memory_mb": 12 * GB})
    assert bad == {"ok": False, "error": "Memory for the Linux VM must be from 1 GB to 8 GB "
                                         "on this Mac."}
    assert local_vm.settings()["memory_mb"] == 6 * GB
    # Nothing is downloaded without the person's yes.
    started = []
    monkeypatch.setattr(local_vm, "set_up_in_background", lambda: started.append(1))
    assert routes.action(None, routes.LINUX_VM, "set-up", {})["ok"] is False and not started
    assert routes.action(None, routes.LINUX_VM, "set-up", {"confirm": True})["ok"] and started


@unittest.skipUnless(sys.platform == "darwin", "reads this Mac")
class OnAMac(unittest.TestCase):

    def test_this_macs_memory_and_cores_are_read(self):
        facts = local_vm.host_facts()
        self.assertGreater(facts["memory_mb"], 2000)
        self.assertGreater(facts["cores"], 0)
        lim = local_vm.limits(facts)
        self.assertLessEqual(lim["memory_mb"]["default"], facts["memory_mb"] // 2)
        self.assertLessEqual(lim["cpus"]["max"], os.cpu_count())

    def test_the_macs_own_tools_the_vm_uses_are_there(self):
        for tool in ("/usr/bin/codesign", "/usr/bin/ssh", "/usr/bin/ssh-keygen", "/usr/bin/nc",
                     "/usr/sbin/sysctl"):
            self.assertTrue(os.access(tool, os.X_OK), tool)
