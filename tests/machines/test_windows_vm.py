# tests/machines/test_windows_vm.py
# Purpose: This PC's Linux VM on Windows offline, with stand-ins (no VM is started here): its
#   memory and cores are held to this PC's limits and the person's setting is kept; its pins
#   (the WSL root file system, QEMU, the guest image) are complete for Windows; the WSL
#   distribution's configuration mounts no drive and runs no Windows program, is baked into the
#   file system before it is imported, and wsl.exe passes no variable of Windows in; only
#   Haskap's own distribution is ever named (terminated, never `--shutdown`); the first-boot
#   script installs from the pinned snapshot, gives no sudo and keeps the user's manager; every
#   command runs through ENTER, in the memory-limited slice; the QEMU guest is emulated with no
#   default devices, SSH on this PC's loopback alone and this PC's address refused; the paths of
#   a run cross as the guest's and come back; a run's session forwards only the run's own
#   sockets through the link; the guest's Python environment is the pinned wheels its Linux
#   side imports, and setting it up installs the pinned uv; which entries run there, and what
#   Windows says of them; the Settings
#   actions.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import io
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.machines import vm_link, vm_session, windows_vm
from harness.machines.registry import MachineError

ROOT = Path(__file__).resolve().parents[2]
GB = 1024
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own VM")


@pytest.fixture(autouse=True)
def _own_places(tmp_path, monkeypatch):
    import harness.paths

    conf, data = tmp_path / "settings", tmp_path / "data"
    conf.mkdir()
    data.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(harness.paths, "data_dir", lambda: data)
    monkeypatch.setattr(windows_vm, "_setting_up", None)
    return tmp_path


def _pc(ram_gb: int, cores: int) -> dict:
    return {"memory_mb": ram_gb * GB, "cores": cores}


# ---------------------------------------------------------------- memory, cores, backend


@pytest.mark.parametrize("ram,cores,mem,cpus,mem_max,cpu_max", [
    (16, 8, 2 * GB, 2, 8 * GB, 7),       # this laptop
    (8, 4, 1 * GB, 2, 4 * GB, 3),
    (4, 2, 1 * GB, 1, 2 * GB, 1),
    (64, 32, 2 * GB, 2, 32 * GB, 31),
])
def test_defaults_and_limits_scale_with_the_pc(ram, cores, mem, cpus, mem_max, cpu_max):
    lim = windows_vm.limits(_pc(ram, cores))
    assert lim["memory_mb"]["default"] == mem and lim["cpus"]["default"] == cpus
    assert lim["memory_mb"]["max"] == mem_max and lim["cpus"]["max"] == cpu_max
    assert lim["memory_mb"]["min"] == 1024


def test_settings_are_kept_held_to_the_limits_and_refused_outside_them(monkeypatch):
    monkeypatch.setattr(windows_vm, "host_facts", lambda: _pc(16, 8))
    assert windows_vm.settings() == {"memory_mb": 2 * GB, "cpus": 2, "backend": "auto"}
    windows_vm.save_settings({"memory_mb": 3 * GB, "cpus": 3, "backend": "qemu"})
    assert windows_vm.settings() == {"memory_mb": 3 * GB, "cpus": 3, "backend": "qemu"}
    for bad, word in (({"memory_mb": 9 * GB}, "Memory"), ({"memory_mb": 512}, "Memory"),
                      ({"cpus": 8}, "Cores"), ({"cpus": True}, "Cores"),
                      ({"backend": "hyper-v"}, "WSL, QEMU")):
        with pytest.raises(MachineError, match=word):
            windows_vm.save_settings(bad)
    assert windows_vm.settings()["memory_mb"] == 3 * GB
    # "Use the defaults" (the page sends no value for each).
    windows_vm.save_settings({"memory_mb": None, "cpus": None, "backend": None})
    assert windows_vm.settings() == {"memory_mb": 2 * GB, "cpus": 2, "backend": "auto"}


def test_wsl_2_is_chosen_where_it_answers_else_qemu_else_neither(monkeypatch):
    monkeypatch.setattr(windows_vm, "_pin_problem", lambda name: "")
    monkeypatch.setattr(windows_vm, "qemu_problem", lambda: "")
    monkeypatch.setattr(windows_vm, "wsl_problem", lambda call=None: "")
    assert windows_vm.backend() == "wsl"
    monkeypatch.setattr(windows_vm, "wsl_problem", lambda call=None: "WSL is not installed")
    assert windows_vm.backend() == "qemu"
    monkeypatch.setattr(windows_vm, "qemu_problem", lambda: "no ssh")
    assert windows_vm.backend() == ""
    windows_vm.save_settings({"backend": "wsl"})
    assert windows_vm.backend() == "wsl"
    # The backend it was made on stays its own.
    windows_vm._save(created=1.0, backend="qemu")
    assert windows_vm.backend() == "qemu"


def test_wsl_status_is_read_as_wsl_says_it():
    def answer(code, text):
        return lambda args, timeout=0: subprocess.CompletedProcess(args, code, text.encode(), b"")

    if sys.platform != "win32":
        assert windows_vm.wsl_problem(answer(0, "")) == "WSL is part of Windows"
        return
    assert windows_vm.wsl_problem(answer(0, "Default Distribution: x\nDefault Version: 2\n")) == ""
    assert "not ready" in windows_vm.wsl_problem(answer(1, "WSL is not installed"))
    assert "not ready" in windows_vm.wsl_problem(answer(
        0, "Default Version: 1\nWSL 2 is not supported with your current machine "
           "configuration. Please enable the Virtual Machine Platform"))


# The catalog asks per entry: WSL is asked once, and its answer kept for a while.
@pytest.mark.skipif(sys.platform != "win32", reason="WSL is part of Windows")
def test_wsl_is_asked_once_and_its_answer_kept(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(windows_vm, "_wsl_probe", [0.0, None])
    monkeypatch.setattr(windows_vm, "wsl_exe", lambda: Path(sys.executable))
    monkeypatch.setattr(windows_vm, "_wsl", lambda args, timeout=0: asked.append(args) or
                        subprocess.CompletedProcess(args, 1, b"no kernel", b""))
    first = windows_vm.wsl_problem()
    assert "not ready" in first and windows_vm.wsl_problem() == first and len(asked) == 1
    monkeypatch.setattr(windows_vm, "WSL_PROBE_S", 0)
    windows_vm.wsl_problem()
    assert len(asked) == 2


# ---------------------------------------------------------------- pins


def test_the_vm_is_pinned_for_windows_by_size_and_sha256():
    from harness.runtime import toolchains

    doc = yaml.safe_load((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"))
    for name in ("wsl_rootfs", "qemu_windows", "linux_vm_image"):
        d = toolchains.resolve(doc[name], "win32-x64")
        assert not d.get("unavailable"), name
        assert d["url"].startswith("https://") and len(d["sha256"]) == 64 and d["size"] > 0
        assert d.get("checked")
        # Elsewhere neither the WSL file system nor QEMU for Windows is offered.
        if name != "linux_vm_image":
            assert toolchains.resolve(doc[name], "linux-x64").get("unavailable")
    assert len(toolchains.resolve(doc["qemu_windows"], "win32-x64")["sha512"]) == 128
    assert toolchains.resolve(doc["wsl_rootfs"], "win32-x64")["snapshot"] == "20261123T000000Z"


def test_a_download_is_checked_against_its_pinned_sha512_too(monkeypatch, tmp_path):
    data = b"qemu installer"
    import hashlib

    pin = {"url": "https://example.org/q.exe", "sha256": hashlib.sha256(data).hexdigest(),
           "size": len(data), "sha512": "0" * 128}
    monkeypatch.setattr(windows_vm, "pins", lambda: {"qemu": pin})
    monkeypatch.setattr(windows_vm, "_pin_problem", lambda name: "")
    with pytest.raises(MachineError, match="sha512"):
        windows_vm.fetch("qemu", opener=lambda url, timeout=0: io.BytesIO(data))
    assert not (windows_vm.home() / "downloads" / "q.exe").exists()
    pin["sha512"] = hashlib.sha512(data).hexdigest()
    got = windows_vm.fetch("qemu", opener=lambda url, timeout=0: io.BytesIO(data))
    assert got.read_bytes() == data


# ---------------------------------------------------------------- the WSL distribution


def test_its_wsl_conf_mounts_no_drive_and_runs_no_windows_program():
    conf = windows_vm.WSL_CONF
    for line in ("[automount]\nenabled = false", "mountFsTab = false", "[interop]\nenabled = false",
                 "appendWindowsPath = false", "[boot]\nsystemd = true"):
        assert line in conf


def test_the_conf_is_in_the_file_system_before_it_is_imported(tmp_path):
    src = tmp_path / "rootfs.tar.gz"
    with tarfile.open(src, "w:gz") as tar:
        for name, text in (("./etc/wsl.conf", b"[automount]\nenabled = true\n"),
                           ("./etc/os-release", b"ID=debian\n")):
            info = tarfile.TarInfo(name)
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text))
        d = tarfile.TarInfo("./usr")
        d.type = tarfile.DIRTYPE
        tar.addfile(d)
    out = tmp_path / "baked.tar.gz"
    windows_vm.bake_rootfs(src, out)
    with gzip.open(out) as raw, tarfile.open(fileobj=raw) as tar:
        names = tar.getnames()
        confs = [m for m in tar.getmembers() if m.name.lstrip("./") == "etc/wsl.conf"]
        assert len(confs) == 1
        assert tar.extractfile(confs[0]).read().decode() == windows_vm.WSL_CONF
        assert tar.extractfile("./etc/os-release").read() == b"ID=debian\n"
    assert "./usr" in names


def test_wsl_exe_is_given_no_variable_of_windows():
    env = windows_vm.subprocess_env()
    assert env["WSLENV"] == "" and env["WSL_UTF8"] == "1"
    assert not any(k in env for k in ("PYTHONPATH", "HASKAP_HOME", "OPENAI_API_KEY"))


def test_commands_name_only_haskaps_own_distribution_and_run_through_enter(monkeypatch):
    monkeypatch.setattr(windows_vm, "backend", lambda: "wsl")
    name = windows_vm.distro()
    assert name.startswith(windows_vm.DISTRO_PREFIX)
    argv = windows_vm.command_argv("echo hi")
    assert argv[1:] == ["-d", name, "-u", "haskap", "--cd", "/", "--exec", windows_vm.ENTER,
                        "echo hi"]
    root = windows_vm.command_argv("id", root=True)
    assert root[1:5] == ["-d", name, "-u", "root"]
    # Haskap never stops all of WSL: only its own distribution, by name.
    src = Path(windows_vm.__file__).read_text(encoding="utf-8")
    assert '"--shutdown"' not in src and "'--shutdown'" not in src
    calls = []
    monkeypatch.setattr(windows_vm, "_wsl", lambda args, **kw: (
        calls.append(args), subprocess.CompletedProcess(args, 0, name.encode() + b"\n", b""))[1])
    windows_vm._save(created=1.0, backend="wsl")
    assert windows_vm.stop() is True
    assert calls[-1] == ["--terminate", name]
    windows_vm.remove()
    assert ["--unregister", name] in calls
    assert all(name in a or a[0] == "--list" for a in calls)


def test_two_haskap_installations_never_share_a_distribution(monkeypatch, tmp_path):
    import harness.paths

    first = windows_vm.distro()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(harness.paths, "data_dir", lambda: other)
    assert windows_vm.distro() != first


def test_the_first_boot_installs_from_the_snapshot_and_gives_no_sudo():
    script = windows_vm.first_boot_script("20261123T000000Z")
    assert "snapshot.debian.org/archive/debian/20261123T000000Z" in script
    assert "snapshot.debian.org/archive/debian-security/20261123T000000Z" in script
    assert "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" in script
    assert "deb.debian.org" not in script and "sudo" not in script.split("install -y")[1]
    for pkg in windows_vm.PACKAGES:
        assert f" {pkg}" in script
    assert "useradd -m -u 1000 -U -s /bin/sh haskap" in script and "passwd -l haskap" in script
    assert "/var/lib/systemd/linger/haskap" in script
    assert f"-m 0700 {windows_vm.GUEST_HOME}" in script
    # This PC's own address is refused in the QEMU guest alone (WSL has no such address).
    assert "10.0.2.2" not in script
    qemu = windows_vm.first_boot_script("20261123T000000Z", qemu=True)
    assert "ip daddr 10.0.2.2 reject" in qemu
    # Only what the guest opens to it: the replies of the SSH QEMU brings in from that address
    # (a forwarded connection's source there) go out, or Haskap could never log in.
    rules = qemu.split("chain out {")[1].split("}")[0]
    assert rules.index("ct state established,related accept") < rules.index("10.0.2.2 reject")
    assert rules.count("accept") == 1
    # In force in the boot that goes on with the setup, not only from the next one, and the
    # user's manager running for its logins.
    assert "systemctl restart nftables.service" in qemu
    # (Started again after the packages: Haskap's SSH logins during this boot started it
    # before its bus was installed.)
    assert "loginctl enable-linger haskap" in qemu
    assert "systemctl restart user@1000.service" in qemu
    assert qemu.index("dbus-user-session") < qemu.index("systemctl restart user@1000.service")
    held = windows_vm.first_boot_script("20261123T000000Z", qemu=True, memory_mb=1024)
    assert "user-1000.slice.d/50-haskap.conf" in held and "MemoryMax=1024M" in held
    assert held.index("MemoryMax=1024M") < held.index("systemctl restart user@1000.service")
    with pytest.raises(MachineError):
        windows_vm.first_boot_script("latest")


def test_every_command_runs_as_its_user_in_the_limited_slice():
    enter = windows_vm.ENTER_SCRIPT
    assert '[ "$(id -u)" = 1000 ] ||' in enter
    assert "exec systemd-run --user --scope --quiet --collect --slice=haskap.slice" in enter
    assert "unset DBUS_SESSION_BUS_ADDRESS" in enter
    limit = windows_vm.slice_limit(2048)
    assert "MemoryMax=2048M" in limit and "MemorySwapMax=0" in limit and "[Slice]" in limit


def test_the_memory_limit_must_be_in_force_before_anything_runs(monkeypatch):
    monkeypatch.setattr(windows_vm, "settings", lambda facts=None: {"memory_mb": 2048, "cpus": 2,
                                                                     "backend": "wsl"})
    ran = []

    def run(command, root=False, timeout=0, **kw):
        ran.append((command, root))
        return subprocess.CompletedProcess(command, 0, "1073741824\n", "")

    monkeypatch.setattr(windows_vm, "run", run)
    with pytest.raises(MachineError, match="memory limit"):
        windows_vm.wsl_start()
    assert ran[0][1] is True and "user-1000.slice.d/50-haskap.conf" in ran[0][0]
    assert len(ran) == 1
    ran.clear()
    monkeypatch.setattr(windows_vm, "run", lambda command, root=False, timeout=0, **kw: (
        ran.append(command), subprocess.CompletedProcess(command, 0, "2147483648\n", ""))[1])
    windows_vm.wsl_start()
    assert ran[-1] == "true" and "CPUQuota=200%" in ran[0]
    # One that runs with others keeps the limits it was started with, whatever was set since.
    windows_vm._save(started_with={"memory_mb": 2048, "cpus": 1})
    monkeypatch.setattr(windows_vm, "settings", lambda facts=None: {"memory_mb": 1024, "cpus": 2,
                                                                     "backend": "wsl"})
    monkeypatch.setattr(windows_vm, "wsl_listed", lambda running=False: True)
    ran.clear()
    windows_vm.wsl_start()
    assert "MemoryMax=2048M" in ran[0] and "CPUQuota=100%" in ran[0]
    assert windows_vm.state()["started_with"] == {"memory_mb": 2048, "cpus": 1}


# What the QEMU guest is ended by, once nothing of this PC's is there to stop it: only once its first
# boot (minutes long, emulated) is over. WSL ends an idle distribution itself.
def test_the_qemu_guest_powers_itself_off_when_nobody_uses_it():
    script = windows_vm.first_boot_script("20261123T000000Z", qemu=True, memory_mb=1024)
    assert "systemctl poweroff" in script
    assert script.rstrip().endswith("systemctl enable --now haskap-idle.timer")
    assert "haskap-idle" not in windows_vm.first_boot_script("20261123T000000Z")


# A first boot that was cut short leaves a disk that never finishes: it is made again; one that still
# boots (its setup's program ended) is waited for as it is.
def test_a_first_boot_cut_short_is_made_again_and_one_that_goes_on_is_waited_for(monkeypatch):
    p, made, started = windows_vm._qpaths(), [], []
    monkeypatch.setattr(windows_vm, "install_qemu", lambda **kw: windows_vm._qemu_dir() / "q.exe")
    monkeypatch.setattr(windows_vm, "cloud_init", lambda k: ("user", "meta"))
    monkeypatch.setattr(windows_vm, "keys", dict)
    monkeypatch.setattr(windows_vm, "qemu_start", lambda **kw: started.append(
        (p["seed"] / "user-data").exists()))
    monkeypatch.setattr(windows_vm, "_wait_ssh", lambda *a, **kw: None)
    monkeypatch.setattr(windows_vm.subprocess, "run", lambda argv, **kw: (
        made.append(argv), p["disk"].write_text("new"),
        subprocess.CompletedProcess(argv, 0, "", ""))[-1])
    p["base"].write_text("image")
    cut_short = {"created": 1.0, "backend": "qemu", "first_boot": False,
                 "started_with": {"memory_mb": 1024, "cpus": 1}}
    for runs, disk, told in ((7, "old", False), (0, "new", True)):
        p["disk"].write_text("old")
        windows_vm._save(**cut_short)
        monkeypatch.setattr(windows_vm, "qemu_pid", lambda n=runs: n)
        started.clear()
        windows_vm.qemu_create()
        assert p["disk"].read_text() == disk and started == [told]
        assert windows_vm.state()["first_boot"] is True and not p["seed"].exists()
    assert len(made) == 1


# ---------------------------------------------------------------- QEMU


def test_the_qemu_guest_is_emulated_with_ssh_on_this_pcs_loopback_alone(tmp_path):
    argv = windows_vm.qemu_argv(str(tmp_path / "qemu-system-x86_64.exe"),
                                {"memory_mb": 1536, "cpus": 2}, port=40022)
    joined = " ".join(argv)
    assert "tcg,tb-size=128" in joined and "-nodefaults" in argv and "-no-user-config" in argv
    assert argv[argv.index("-m") + 1] == "1536" and argv[argv.index("-smp") + 1] == "2"
    assert "hostfwd=tcp:127.0.0.1:40022-:22" in joined and "0.0.0.0" not in joined
    assert "-display" in argv and argv[argv.index("-display") + 1] == "none"
    assert "vvfat" not in joined and "whpx" not in joined and "accel=kvm" not in joined
    first = " ".join(windows_vm.qemu_argv("q.exe", {"memory_mb": 1024, "cpus": 1}, port=1,
                                          first_boot=True))
    assert "file.driver=vvfat" in first and "file.label=cidata" in first and "readonly=on" in first
    # Its memory setting goes with each start, for the guest to hold its user's slice to.
    assert argv[argv.index("-fw_cfg") + 1] == "name=opt/haskap/memory_mb,string=1536"


# A memory setting changed after setup applies at the QEMU guest's next boot: its root-owned
# unit reads the setting QEMU gives, before the user's manager starts, and holds the user's
# slice to it; with none given, the first boot's limit stays.
def test_the_qemu_guest_holds_its_users_slice_to_the_setting_at_each_boot():
    script = windows_vm.first_boot_script("20261123T000000Z", qemu=True, memory_mb=1024)
    assert windows_vm.BOOT_LIMIT in script and windows_vm.BOOT_UNIT in script
    assert script.index("systemctl enable haskap-slice-limit.service") \
        < script.index("systemctl restart user@1000.service")
    assert windows_vm.BOOT_UNIT not in windows_vm.first_boot_script("20261123T000000Z")
    unit = windows_vm.BOOT_UNIT_TEXT
    assert "Before=user@1000.service" in unit and f"ExecStart={windows_vm.BOOT_LIMIT}" in unit
    assert "WantedBy=multi-user.target" in unit and "Type=oneshot" in unit


@pytest.mark.skipif(shutil.which("sh") is None or sys.platform == "win32",
                    reason="runs the guest's script with a POSIX shell, as Linux's")
@pytest.mark.parametrize("given, want", [("2048", "MemoryMax=2048M"), (None, ""), ("12", ""),
                                         ("abc", "")])
def test_the_boot_unit_reads_the_setting_qemu_gives(tmp_path, given, want):
    fw = tmp_path / "fw"
    if given is not None:
        (fw / windows_vm.FW_CFG_MEMORY).mkdir(parents=True)
        (fw / windows_vm.FW_CFG_MEMORY / "raw").write_text(given)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    called = tmp_path / "called"
    for tool, body in (("systemctl", f'echo "$*" >> {called}'), ("modprobe", "exit 1")):
        (bin_ / tool).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / tool).chmod(0o755)
    script = tmp_path / "slice-limit"
    script.write_text(windows_vm.BOOT_LIMIT_SCRIPT.replace(
        "/sys/firmware/qemu_fw_cfg/by_name", str(fw)))
    p = subprocess.run(["sh", str(script)], capture_output=True, text=True, timeout=30,
                       env={"PATH": f"{bin_}:/usr/bin:/bin"}, check=False)
    assert p.returncode == 0, p.stderr
    got = called.read_text() if called.exists() else ""
    if want:
        assert got.split() == ["set-property", "--runtime", "user-1000.slice", want,
                               "MemorySwapMax=0"]
    else:
        assert got == "" and "first boot's limit stays" in p.stderr


def test_the_qemu_guests_first_boot_gives_one_user_its_key_alone(monkeypatch):
    k = {"login_pub": "ssh-ed25519 AAAAlogin haskap", "host": "-----PRIVATE-----\n",
         "host_pub": "ssh-ed25519 AAAAhost haskap"}
    from harness.runtime import toolchains

    # The pins are Windows': the only system that runs this VM in QEMU.
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "win32-x64")
    user, meta = windows_vm.cloud_init(k)
    doc = yaml.safe_load(user)
    (u,) = doc["users"]
    assert u["name"] == "haskap" and u["lock_passwd"] is True and "sudo" not in u
    assert u["ssh_authorized_keys"] == [k["login_pub"]]
    assert doc["disable_root"] and not doc["ssh_pwauth"] and doc["ssh_genkeytypes"] == []
    sshd = next(f["content"] for f in doc["write_files"] if f["path"].endswith("40-haskap.conf"))
    for line in ("AllowUsers haskap", "AllowTcpForwarding no", "AllowStreamLocalForwarding no",
                 "PermitRootLogin no", "PasswordAuthentication no"):
        assert line in sshd
    boot = next(f["content"] for f in doc["write_files"] if f["path"].endswith("first-boot.sh"))
    assert "ip daddr 10.0.2.2 reject" in boot
    assert "instance-id: win-linux-vm" in meta


def test_ssh_uses_this_vms_key_and_pinned_host_key_alone(monkeypatch):
    windows_vm._save(port=41000)
    argv = windows_vm.ssh_argv_base()
    joined = " ".join(argv)
    assert argv[1:3] == ["-F", "none"] and "-p" in argv and "41000" in argv
    for opt in ("IdentitiesOnly=yes", "IdentityAgent=none", "BatchMode=yes",
                "StrictHostKeyChecking=yes", "HostKeyAlias=haskap-win-vm",
                "ClearAllForwardings=yes", "ForwardAgent=no"):
        assert opt in joined
    assert argv[-1] == "haskap@127.0.0.1"
    monkeypatch.setattr(windows_vm, "backend", lambda: "qemu")
    assert windows_vm.command_argv("ls -l")[-1] == f"{windows_vm.ENTER} 'ls -l'"
    with pytest.raises(MachineError):
        windows_vm.command_argv("id", root=True)


# ---------------------------------------------------------------- paths and the session


@pytest.mark.parametrize("here,there", [
    (r"C:\Users\ray\work", "/hx/c/Users/ray/work"),
    (r"D:\data\x y.txt", "/hx/d/data/x y.txt"),
    ("C:\\", "/hx/c"),
    ("\\home\\haskap\\haskap-data", "/home/haskap/haskap-data"),
    ("/tmp/relay.sock", "/tmp/relay.sock"),
    ("plain words", "plain words"),
])
def test_a_runs_paths_are_the_guests_and_come_back(here, there):
    assert windows_vm.guest_path(here) == there
    if here[1:2] == ":" and here != "C:\\":
        assert windows_vm.host_path(there) == here


def test_a_launch_crosses_with_every_path_given_as_the_guests():
    request = {"op": "launch", "workspace": r"C:\w", "places": [r"C:\o", "/tmp/x"],
               "plan": {"ro": ["\\home\\haskap\\i"], "env": {"A": r"C:\a", "B": "x"}},
               "n": 3, "flag": True, "unc": r"\\server\share"}
    got = windows_vm.guest_data(request)
    assert got == {"op": "launch", "workspace": "/hx/c/w", "places": ["/hx/c/o", "/tmp/x"],
                   "plan": {"ro": ["/home/haskap/i"], "env": {"A": "/hx/c/a", "B": "x"}},
                   "n": 3, "flag": True, "unc": r"\\server\share"}


@WINDOWS
def test_the_plan_comes_back_with_this_pcs_paths(tmp_path):
    from harness.entries.contract import LaunchPlan

    plan = LaunchPlan(argv=("/home/haskap/i/bin/x",), env={"A": "b"},
                      chdir=Path("/hx/c/Users/ray/w"),
                      ro=(Path("/home/haskap/i"),), rw=(Path("/hx/c/Users/ray/w"),))
    back = vm_session.host_plan(plan)
    assert back.chdir == Path(r"C:\Users\ray\w") and back.rw == (Path(r"C:\Users\ray\w"),)
    # A place only the guest has keeps its guest form, and crosses back the same.
    assert windows_vm.guest_path(back.ro[0]) == "/home/haskap/i"
    assert back.argv == plan.argv


class _Transport:
    def __init__(self):
        self.ran = []

    def run(self, command, *, stdin=None, stdout=None, timeout=0):
        self.ran.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")


@WINDOWS
def test_the_broker_there_gets_the_runs_sockets_at_the_guests_paths(tmp_path, monkeypatch):
    from harness.runtime import winsock_unix

    monkeypatch.setattr(windows_vm, "backend", lambda: "wsl")
    tmp = tmp_path / "t"
    tmp.mkdir()
    srv = winsock_unix.unix_bind(str(tmp / "relay.sock"))
    started, procs = [], []

    def popen(argv):
        started.append(argv)
        procs.append(SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(b"ready\n"),
                                     stderr=io.BytesIO(), kill=lambda: None,
                                     wait=lambda timeout=0: 0))
        return procs[-1]

    t = _Transport()
    s = vm_session.Session(transport=t, popen=popen, guest="PY")
    s.places = []
    record = tmp_path / "run" / "execve-audit.jsonl"
    try:
        request = {"op": "launch", "proxy_socket": "/tmp/relay.sock",
                   "workspace": str(tmp_path / "w"), "exec_record": str(record)}
        here = s.broker(request, tmp)
    finally:
        srv.close()
    argv = started[0]
    assert argv[2] == str(Path(vm_link.__file__).resolve()) and argv[3] == "client"
    spec = json.loads(argv[4])
    relay = str(tmp / "relay.sock")
    assert spec["reverse"] == [[windows_vm.guest_path(relay), relay]]
    assert spec["local"] == [[here, f"/tmp/hx-vm-{s.id}/broker.sock"]]
    assert spec["command"] == "PY -m harness.machines.vm_guest broker"
    transport = argv[argv.index("--") + 1:]
    assert transport[-1] == f"exec python3 -I {windows_vm.GUEST_LINK} serve"
    assert windows_vm.distro() in transport
    # The launch itself is sent with the guest's paths; the sockets keep the run's /tmp names.
    assert request["workspace"] == windows_vm.guest_path(tmp_path / "w")
    assert request["exec_record"] == windows_vm.guest_path(record)
    assert request["proxy_socket"] == "/tmp/relay.sock"
    made = next(c for c in t.ran if c.startswith("mkdir -p -m 700"))
    assert windows_vm.guest_path(tmp) in made and windows_vm.guest_path(record.parent) in made
    assert "C:" not in made and "\\" not in made
    # This PC's Linux VM has no Docker of its own for an appliance: its broker is not told to
    # use one (a saved machine's is: tests/machines/test_machine_guest.py).
    conf = json.loads(procs[0].stdin.getvalue().splitlines()[0])
    assert "own_docker" not in conf


@WINDOWS
def test_places_are_shipped_to_the_guests_paths(tmp_path, monkeypatch):
    t = _Transport()
    s = vm_session.Session(transport=t, popen=None, guest="PY")
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "a.txt").write_text("x")
    shipped = []
    monkeypatch.setattr(s.m, "_agent", lambda *a, **kw: subprocess.CompletedProcess(a, 3, b"",
                                                                                    b""))
    monkeypatch.setattr(s.m, "_ship", lambda real, digest, dest: shipped.append((real, dest)))
    s.push([tmp_path / "w"])
    assert shipped == [(tmp_path / "w", windows_vm.guest_path(tmp_path / "w"))]


# ---------------------------------------------------------------- the guest's Python


def test_the_guests_environment_is_the_pinned_wheels_its_linux_side_imports():
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    reqs = windows_vm.guest_requirements(lock)
    for name in windows_vm.GUEST_WHEELS:
        block = next(b for b in reqs.split("\n") if b.lower().startswith(name + "=="))
        assert "==" in block
    assert reqs.count("--hash=sha256:") >= len(windows_vm.GUEST_WHEELS)
    # What Haskap's Linux side there imports (its broker, its installer, the guest's commands),
    # outside the standard library, is in those wheels.
    code = ("import sys; before = set(sys.modules); "
            "import harness.machines.vm_guest, harness.entries.broker, harness.entries.install, "
            "harness.entries.run, harness.entries.needs, harness.runtime.podman_engine, "
            "harness.runtime.container_engine; "
            "print(sorted({m.split('.')[0] for m in set(sys.modules) - before}))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=ROOT, timeout=300, check=True).stdout
    tops = {t for t in eval(out) if t not in sys.stdlib_module_names}
    wheel_modules = {"annotated_types", "pydantic", "pydantic_core", "yaml", "typing_extensions",
                     "typing_inspection", "zstandard", "harness", "adapters", "cython_runtime"}
    # (_sysconfigdata_*: Python's own record of how it was built, named for the computer.)
    assert {t for t in tops
            if not t.startswith(("_cython", "_sysconfigdata"))} <= wheel_modules, tops
    with pytest.raises(MachineError):
        windows_vm.guest_requirements("pydantic==2.0 \\\n    --hash=sha256:00\n")


# Setting the guest up copies Haskap there, makes its environment from the pinned wheels and
# installs the pinned uv (which installs entries' environments there) and by it the Python
# Haskap has on Linux, each with Haskap's home there; the guest is ready only when they are
# in place, and nothing is sent again
# while Haskap's files are the same.
def test_setting_the_guest_up_installs_the_pinned_uv_there(monkeypatch, tmp_path):
    import harness.paths

    src = tmp_path / "haskap"
    (src / "harness").mkdir(parents=True)
    (src / "harness" / "x.py").write_text("", encoding="utf-8")
    shutil.copy(ROOT / "requirements.lock", src / "requirements.lock")
    monkeypatch.setattr(harness.paths, "harness_root", lambda: src)
    calls, uv_there = [], [False]

    def call(command, *, stdin=None, input=None, timeout=0):
        calls.append(command)
        fails = "python\", \"install" in command and not uv_there[0]
        return SimpleNamespace(returncode=1 if fails else 0, stdout="no uv", stderr="")

    with pytest.raises(MachineError):
        windows_vm.provision(runner_=call)
    assert not windows_vm.state().get("ready")
    uv = calls[-1]
    assert "install_uv()" in uv and uv.count(f"HASKAP_HOME={windows_vm.GUEST_HOME}") == 2
    then = f'[str(uv), "python", "install", "{windows_vm.GUEST_ENTRY_PYTHON}"]'
    assert uv.index("install_uv()") < uv.index(then)
    # (The Python version Haskap's own environment has on Linux.)
    setup = (ROOT / "setup.sh").read_text(encoding="utf-8")
    assert f"\nPY_VERSION={windows_vm.GUEST_ENTRY_PYTHON}\n" in setup
    uv_there[0] = True
    calls.clear()
    windows_vm.provision(runner_=call)
    assert windows_vm.state()["ready"] is True and any("install_uv()" in c for c in calls)
    calls.clear()
    windows_vm.provision(runner_=call)
    assert calls == []


# The guest's Haskap needs its native library: brought with its copy, or built there, which takes a
# compiler. A build that fails says why, not only that the import did.
def test_the_guest_has_haskaps_native_library_before_it_is_ready(monkeypatch, tmp_path):
    import harness.paths

    snap = "20261201T000000Z"
    for carried in (True, False):
        monkeypatch.setattr(windows_vm.native, "carried_for_linux", lambda c=carried: c)
        assert (" gcc libc6-dev" in windows_vm.first_boot_script(snap)) is not carried
    (tmp_path / "haskap").mkdir()
    shutil.copy(ROOT / "requirements.lock", tmp_path / "haskap" / "requirements.lock")
    monkeypatch.setattr(harness.paths, "harness_root", lambda: tmp_path / "haskap")
    calls = []

    def call(command, *, stdin=None, input=None, timeout=0):
        calls.append(command)
        fails = "native_build needed" in command
        return SimpleNamespace(returncode=int(fails), stdout="no compiler" if fails else "", stderr="")

    with pytest.raises(MachineError) as said:
        windows_vm.provision(runner_=call)
    assert "no compiler" in str(said.value) and calls[-1] == windows_vm.guest_library(
        windows_vm.guest_env(), windows_vm.guest_python())
    assert not windows_vm.state().get("ready")


# ---------------------------------------------------------------- which entries run there


def _entry(**kw):
    base = {"platforms": ("linux-x64", "linux-arm64"), "sandbox": SimpleNamespace(needs=()),
            "compute": SimpleNamespace(gpu="none"), "kind": "own-client", "pack": None}
    return SimpleNamespace(**{**base, **kw})


def test_what_runs_in_the_vm_on_windows(monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    for need in ("container", "container-engine", "container-daemon", "service-stack"):
        assert windows_vm.reason(_entry(sandbox=SimpleNamespace(needs=(need,))))
    # One with no Windows build runs there as Linux's, as on a Mac.
    assert windows_vm.reason(_entry()) == "runs only on Linux"
    assert windows_vm.reason(_entry(platforms=("linux-arm64",))) == ""
    # Not what the VM takes away: a display (given natively), no Linux build, a required GPU, an
    # entry that runs only on a machine the person adds.
    both = ("linux-x64", "windows-x64")
    assert windows_vm.reason(_entry(platforms=both)) == ""
    assert windows_vm.reason(_entry(platforms=both,
                                    sandbox=SimpleNamespace(needs=("display",)))) == ""
    assert windows_vm.reason(_entry(compute=SimpleNamespace(gpu="none", local=False))) == ""
    assert windows_vm.reason(_entry(sandbox=SimpleNamespace(needs=("container-engine",)),
                                    platforms=("darwin-arm64",))) == ""
    assert windows_vm.reason(_entry(sandbox=SimpleNamespace(needs=("container-engine", "gpu")))) \
        == ""
    # A skill pack whose Linux-only skills run containers: there once the VM is set up.
    pack = _entry(kind="skill-pack", platforms=("linux-x64", "windows-x64"),
                  sandbox=SimpleNamespace(needs=(), optional_needs=("container-daemon",)),
                  pack=SimpleNamespace(skills=(SimpleNamespace(platforms=("linux-x64",)),
                                               SimpleNamespace(platforms=()))))
    assert windows_vm.reason(pack) == ""
    windows_vm._save(ready=True)
    assert "containers" in windows_vm.reason(pack)
    # One whose container daemon is among its Linux needs alone (Windows' leave it out,
    # sandbox.platform_needs): there too once the VM is set up.
    tob = _entry(kind="skill-pack", platforms=("linux-x64", "windows-x64"),
                 sandbox=SimpleNamespace(needs=(), optional_needs=(), platform_needs={
                     "windows-x64": (), "linux-x64": ("container-daemon",)}),
                 pack=SimpleNamespace(skills=(SimpleNamespace(platforms=("linux-x64",)),)))
    assert "containers" in windows_vm.reason(tob)
    tob.sandbox.platform_needs = {"windows-x64": (), "linux-x64": ()}
    assert windows_vm.reason(tob) == ""


# Trail of Bits' skills: natively on Windows without their container steps, and the whole pack,
# its container daemon and all its skills, in this PC's Linux VM once it is set up.
@WINDOWS
def test_trail_of_bits_runs_in_the_vm_once_it_is_set_up(monkeypatch):
    from harness.entries import registry, support

    m = registry.get("trail-of-bits-skills").manifest
    assert m.sandbox.needs == () and "container-daemon" in m.sandbox.platform_needs["linux-x64"]
    monkeypatch.setattr(windows_vm, "state", dict)
    assert windows_vm.reason(m) == ""
    monkeypatch.setattr(windows_vm, "state", lambda: {"ready": True})
    assert windows_vm.reason(m) == "has skills that run Linux containers"
    assert support.here_refusal(m, "api_key", "local") == ""


@WINDOWS
def test_windows_offers_the_vm_for_entries_it_cannot_hold_and_runs_them_there_once_set_up(monkeypatch):
    from harness.entries import registry, support

    monkeypatch.setattr(windows_vm, "unavailable", lambda: "")
    for eid in ("strix", "ai-scientist-v3", "penpot", "jcode", "gascity", "rust-anything"):
        m = registry.get(eid).manifest
        why = support.here_refusal(m, "api_key", "local")
        assert "this PC's Linux VM" in why and "Set up the Linux VM" in why, (eid, why)
    windows_vm._save(created=1.0, ready=True)
    for eid in ("strix", "ai-scientist-v3", "penpot", "jcode", "gascity", "rust-anything"):
        assert support.here_refusal(registry.get(eid).manifest, "api_key", "local") == "", eid
    # An entry that runs natively says nothing of the VM.
    assert "VM" not in support.here_refusal(registry.get("goose").manifest, "api_key", "local")


# A Strix run on Windows goes to this PC's Linux VM: the run asked is made again there (the VM
# held for it), saying so first; an entry that runs natively never opens the VM.
@WINDOWS
def test_a_strix_run_on_windows_is_made_in_the_vm(monkeypatch):
    import contextlib

    from harness.entries import run

    opened, again, events = [], [], []

    @contextlib.contextmanager
    def session(**kw):
        opened.append(kw)
        yield "the session"

    monkeypatch.setattr(vm_session, "open_session", session)
    monkeypatch.setattr(run, "run_entry", lambda **kw: again.append(kw) or "outcome")
    windows_vm._save(created=1.0, ready=True)
    asked = {"entry_id": "strix", "entry_point_id": "", "connection": "api_key",
             "model": "openai/gpt-5.5", "on_event": events.append}
    assert run._in_linux_vm(asked) == "outcome"
    assert len(opened) == 1 and again[0]["_vm"] == "the session"
    assert {k: v for k, v in again[0].items() if k != "_vm"} == asked
    assert events[0]["control"] == "linux_vm" and "this PC's Linux VM" in events[0]["reason"]
    assert "containers" in events[0]["reason"]
    opened.clear()
    assert run._in_linux_vm({"entry_id": "goose", "entry_point_id": "",
                             "connection": "api_key", "model": "m"}) is None
    assert opened == []


@WINDOWS
def test_a_vm_that_cannot_be_set_up_says_why(monkeypatch):
    from harness.entries import registry, support

    monkeypatch.setattr(windows_vm, "unavailable", lambda: "WSL is not installed on this PC")
    why = support.here_refusal(registry.get("strix").manifest, "api_key", "local")
    assert "cannot be set up here: WSL is not installed on this PC" in why


# ---------------------------------------------------------------- the page and the actions


def test_status_says_what_the_page_shows(monkeypatch):
    monkeypatch.setattr(windows_vm, "unavailable", lambda: "")
    monkeypatch.setattr(windows_vm, "backend", lambda: "wsl")
    monkeypatch.setattr(windows_vm, "running", lambda: False)
    st = windows_vm.status()
    assert st["state"] == "absent" and st["id"] == "win-linux-vm"
    assert st["where"] and st["about"] and "{size}" not in st["setup_about"]
    windows_vm._save(created=1.0, ready=True)
    assert windows_vm.status()["state"] == "stopped"
    monkeypatch.setattr(windows_vm, "running", lambda: True)
    assert windows_vm.status()["state"] == "running"
    monkeypatch.setattr(windows_vm, "unavailable", lambda: "WSL is not installed on this PC")
    windows_vm._state_path().unlink()
    st = windows_vm.status()
    assert st["state"] == "unavailable" and st["detail"].startswith("WSL is not installed")


def test_settings_actions_are_checked_on_the_server(monkeypatch):
    from harness.ui import machines_routes as routes

    assert routes.WIN_VM == windows_vm.ID
    monkeypatch.setattr(sys, "platform", "linux")
    assert routes.action(None, routes.WIN_VM, "settings", {"cpus": 1})["ok"] is False
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(windows_vm, "host_facts", lambda: _pc(16, 8))
    monkeypatch.setattr(windows_vm, "unavailable", lambda: "")
    monkeypatch.setattr(windows_vm, "backend", lambda: "wsl")
    monkeypatch.setattr(windows_vm, "running", lambda: False)
    got = routes.action(None, routes.WIN_VM, "settings", {"memory_mb": 3 * GB, "cpus": 2})
    assert got["ok"] and got["linux_vm"]["settings"]["memory_mb"] == 3 * GB
    bad = routes.action(None, routes.WIN_VM, "settings", {"memory_mb": 12 * GB})
    assert bad == {"ok": False, "error": "Memory for this PC's Linux VM must be from 1 GB to "
                                         "8 GB."}
    # Nothing is downloaded without the person's yes.
    started = []
    monkeypatch.setattr(windows_vm, "set_up_in_background", lambda: started.append(1))
    assert routes.action(None, routes.WIN_VM, "set-up", {})["ok"] is False and not started
    assert routes.action(None, routes.WIN_VM, "set-up", {"confirm": True})["ok"] and started
