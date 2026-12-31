# harness/machines/kvm_vm.py
# Purpose: This PC's Linux VM: on a Linux PC with KVM, a small Debian 13 guest that is a machine
#   of its own, steps placed on it running there as on a machine reached by SSH alone (its
#   record's kind "ssh", with "vm": "kvm"; harness.machines.ssh_machine: each step in the same
#   bubblewrap sandbox as on this PC, as the guest's one unprivileged user, held to its limits
#   by a systemd user scope there). The Mac has its own (harness.machines.local_vm); this is the
#   Linux PC's. It is opt-in and light:
#   * nothing is downloaded or made until the person sets it up (Settings, Machines, or
#     `harness machines vm set-up`);
#   * it is started by the distribution's own QEMU (qemu-system-x86_64, at least QEMU_MIN) as
#     the person: no sudo, no root, no helper; only /dev/kvm, which the person's user must be
#     able to open (refused plainly, saying why, without it). QEMU runs with its seccomp
#     sandbox on (no new privileges, no programs started, no obsolete calls), no default
#     devices and no configuration file of the person's;
#   * it is never started when the app starts, only when a step placed on it runs or it is
#     checked (``use``), stopped IDLE_S after the last one ended and when the app quits
#     (``stop_on_quit``); the guest also powers itself off when nobody has been logged in to it
#     for GUEST_IDLE_MIN minutes, so a VM whose app died does not stay up;
#   * its memory and CPU cores are the person's setting (``settings``), by default a quarter of
#     the PC's memory (2 to 8 GB) and half its cores but one (1 to 4), never more than half the
#     memory or all the cores but one;
#   * its disk is a qcow2 overlay of its own on the pinned image (config/toolchains.yaml
#     linux_vm_image:, checked by size, sha256 and sha512 when downloaded and again before each
#     start), so it takes space only as the guest writes.
#   Haskap reaches the guest only over SSH, on a port of this PC's loopback forwarded by QEMU to
#   the guest's port 22 (nothing else is forwarded, nothing listens on another address). The
#   login key and the guest's host key are made here for this VM alone, kept in Haskap's
#   settings folder (never ~/.ssh, never an SSH agent); the host key is given to the guest in its
#   first-boot data (a cloud-init seed made here, 0600, deleted once it booted) and pinned in
#   Haskap's known-hosts file under HOST_ALIAS before the first boot: never trusted on first
#   use, whatever answers on that port. The login key is root's in the guest, outside the
#   user's home (as prepare_ssh.sh does on a machine reached by SSH alone), so what a step runs
#   cannot add a key. After the first boot (Debian's packages installed from its archive) the
#   guest's network is QEMU's restricted one: it reaches nothing, neither this PC nor beyond;
#   a step's way out is the sockets its sandbox is given, forwarded home over SSH.
# Used by: harness.machines.{placement,join,cli,tunnel}, harness.ui.machines_routes,
#   harness.ui.server (stopped when the app quits), tests/machines/test_kvm_vm.py,
#   tests/machines/test_real_vm.py (a real boot, opt-in).

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from harness.machines import local_vm, registry, ssh_machine, tunnel, vm_hold
from harness.machines.registry import MachineError
from harness.runtime import file_lock, run_control
from harness.runtime.language import kept, shown
from harness.ui.words import N_, known_saying, saying, saying_text, tr, tr_known

# (Said in the person's language on the Machines page: status.)
LABEL = N_("This PC's Linux VM")
# Its id in the registry and in /api/machines/<id>/<action>.
ID = "pc-linux-vm"
KIND = "kvm"
# The guest's one unprivileged user, the only one that can log in (the name a machine reached
# by SSH alone gives Haskap's user).
USER = ssh_machine.STEPS_USER
# The name the guest's host key is pinned under (ssh HostKeyAlias), whatever port it is on.
HOST_ALIAS = "haskap-pc-vm"
# The oldest QEMU it is started with (Ubuntu 22.04's; Debian 12 has 7.2).
QEMU_MIN = (6, 2)
# Where QEMU and its tools are looked for: the distribution's own folders alone.
TOOL_PATH = "/usr/bin:/bin"
ISO_TOOLS = ("genisoimage", "mkisofs", "xorriso")
IDLE_S = 300
GUEST_IDLE_MIN = 15
DISK_GB = 48
# What the guest installs once from Debian's own archive: what a step's sandbox needs there
# (the same as prepare_ssh.sh installs on a machine reached by SSH alone).
PACKAGES = ("python3", "bubblewrap", "xvfb", "ca-certificates", "git", "dbus-user-session",
            "nftables", "iproute2")
# Made by the first boot's last command: a guest that has it finished its setup.
READY_FILE = "/var/lib/haskap-ready"
FIRST_BOOT_WAIT = 1200.0
BOOT_WAIT = 180.0
MB = 1024 * 1024

_lock = threading.RLock()
# Who uses it, in every program of Haskap's (harness.machines.vm_hold).
HOLDS = vm_hold.Holds(ID)
_setting_up: threading.Thread | None = None
_checked_image: tuple | None = None


# ---------------------------------------------------------------- places


def _folder(d: Path, make: bool) -> Path:
    if make:
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    return d


# Returns: The VM's folder in Haskap's data (its disk, seed, console log, state), 0700; made
#   unless ``make`` is False (reading what is there makes nothing).
def home(make: bool = True) -> Path:
    from harness.paths import data_dir

    return _folder(data_dir() / "pc-linux-vm", make)


# Returns: The folder of its keys and settings in Haskap's settings (0700), as ``home``.
def secrets_dir(make: bool = True) -> Path:
    from harness.paths import config_dir

    return _folder(config_dir() / "pc-linux-vm", make)


def _paths() -> dict:
    h = home(make=False)
    return {"disk": h / "disk.qcow2", "base": h / "base.qcow2", "seed": h / "seed.iso",
            "console": h / "console.log", "pid": h / "qemu.pid", "qmp": h / "qmp.sock",
            "log": h / "qemu.log"}


def _state_path() -> Path:
    return home(make=False) / "vm.json"


# Returns: What is recorded of the VM ({} when it was never made).
def state() -> dict:
    try:
        got = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Records ``change`` of the VM, one program at a time (the app and a run may both).
def _save(**change) -> dict:
    with HOLDS.saving():
        home()
        s = {**state(), **change}
        tmp = _state_path().with_name("vm.json.new")
        tmp.write_text(json.dumps(s, indent=1, sort_keys=True), encoding="utf-8")
        os.chmod(tmp, 0o600)
        file_lock.replace(tmp, _state_path())
        return s


# ---------------------------------------------------------------- memory and cores


def _meminfo() -> str:
    try:
        return Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return ""


def _cores() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 0


# Returns: This PC's memory in MB and the cores the VM may have (all this process may use but
#   one, at least one), each 0 when it cannot be read.
def host_facts(meminfo=_meminfo, cores=_cores) -> dict:
    m = re.search(r"^MemTotal:\s+(\d+)\s*kB", meminfo() or "", re.MULTILINE)
    n = int(cores() or 0)
    return {"memory_mb": int(m.group(1)) // 1024 if m else 0,
            "cores": max(1, n - 1) if n else 0}


# Returns: What the VM may be given on this PC (harness.machines.local_vm.limits, from this
#   PC's facts).
def limits(facts: dict | None = None) -> dict:
    return local_vm.limits(host_facts() if facts is None else facts)


def _settings_path(make: bool = False) -> Path:
    return secrets_dir(make) / "settings.json"


# Returns: The VM's memory (MB) and cores: the person's, held to this PC's limits, else its
#   defaults.
def settings(facts: dict | None = None) -> dict:
    return local_vm.settings(host_facts() if facts is None else facts, path=_settings_path())


# Saves the VM's memory and cores (local_vm.save_settings's rules, this PC's limits), in its
# machine record too, which says what fits on it. They apply the next time a step needs it: a VM
# running with others is started again once nothing uses it (``use``).
# Errors: MachineError naming the value that is not within this PC's limits.
def save_settings(values: dict, facts: dict | None = None) -> dict:
    got = local_vm.save_settings(values, host_facts() if facts is None else facts,
                                 path=_settings_path(make=True), where="this PC")
    with contextlib.suppress(MachineError):
        registry.update(ID, lambda r: r.update(facts=_sized(r.get("facts") or {}, got)))
    return got


# Returns: ``facts`` of the guest with the memory and cores of settings ``conf``: what the person gave
#   it. (The guest itself reports a little less memory, its kernel's own part left out, so a step that
#   needs 8 GB would never fit a VM of 8 GB.)
def _sized(facts: dict, conf: dict) -> dict:
    return {**facts, "memory_mb": int(conf["memory_mb"]), "cpus": int(conf["cpus"])}


# ---------------------------------------------------------------- what this PC must have


# Returns: The pinned guest image's declaration for this computer.
def pin() -> dict:
    from harness.runtime import toolchains

    return dict(toolchains.declared().get("linux_vm_image") or {})


# Returns: Why /dev/kvm cannot be used by this user ("" when it can), in plain words (its
#   English, keeping its saying: language.kept); Haskap never changes that itself.
def kvm_problem(dev: str = "/dev/kvm") -> str:
    if not os.path.exists(dev):
        return kept(saying("this PC has no KVM (/dev/kvm): its processor's virtualization (Intel "
                           "VT-x or AMD-V) is off in its firmware settings, its kernel has no KVM "
                           "module loaded, or Haskap itself runs in a VM or container that does "
                           "not pass KVM through"))
    try:
        fd = os.open(dev, os.O_RDWR | file_lock.CLOEXEC)
        os.close(fd)
    except OSError:
        return kept(saying("your user cannot open /dev/kvm. Haskap never uses sudo for it: add "
                           "yourself to its group (sudo usermod -aG kvm $USER, then log in "
                           "again), as your distribution's QEMU expects"))
    return ""


def _which(name: str) -> str:
    return shutil.which(name, path=TOOL_PATH) or ""


# The version each QEMU program answered, by its path and what its file is now: it is a program to
# start, and the Machines page asks at every look.
_VERSIONS: dict[tuple, tuple[int, ...]] = {}


def _version_of(binary: str) -> tuple[int, ...]:
    try:
        st = os.stat(binary)
        key = (binary, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    except (OSError, ValueError):
        key = None
    if key in _VERSIONS:
        return _VERSIONS[key]
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                             check=False, env=subprocess_env()).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ()
    m = re.search(r"version (\d+)\.(\d+)(?:\.(\d+))?", out or "")
    got = tuple(int(x) for x in m.groups() if x is not None) if m else ()
    # (One that did not answer is asked again. One entry a program: an upgrade takes its place.)
    if got and key is not None:
        for old in [k for k in _VERSIONS if k[0] == binary]:
            _VERSIONS.pop(old, None)
        _VERSIONS[key] = got
    return got


_INSTALL = N_("Install your distribution's QEMU and an ISO tool (Debian, Ubuntu: sudo apt "
              "install qemu-system-x86 qemu-utils genisoimage; Fedora: sudo dnf install qemu-kvm "
              "qemu-img genisoimage)")


# Returns: The programs the VM needs ({"qemu", "qemu_img", "iso", "ssh_keygen", "ssh"}: paths
#   in the distribution's folders) and why it cannot be started ("" when it can; its English,
#   keeping its saying: language.kept): a missing program, or a QEMU older than QEMU_MIN.
def tools(version=_version_of) -> tuple[dict, str]:
    got = {"qemu": _which("qemu-system-x86_64"), "qemu_img": _which("qemu-img"),
           "iso": next((p for p in map(_which, ISO_TOOLS) if p), ""),
           "ssh_keygen": _which("ssh-keygen"), "ssh": _which("ssh")}
    for key, what in (("qemu", "QEMU (qemu-system-x86_64)"), ("qemu_img", "qemu-img"),
                      ("iso", N_("an ISO tool (genisoimage, mkisofs or xorriso)"))):
        if not got[key]:
            return got, kept(saying("{what} is not installed. {install}",
                                    what=known_saying(what) if key == "iso" else what,
                                    install=known_saying(_INSTALL)))
    if not (got["ssh"] and got["ssh_keygen"]):
        return got, kept(saying("ssh and ssh-keygen are not installed (Debian, Ubuntu: "
                                "openssh-client)"))
    v = version(got["qemu"])
    if not v:
        return got, kept(saying("{qemu} did not say its version", qemu=got["qemu"]))
    if v[:2] < QEMU_MIN:
        return got, kept(saying("this PC's QEMU is {have}, older than the {need} Haskap starts "
                                "the VM with. {install}", have=".".join(map(str, v)),
                                need=".".join(map(str, QEMU_MIN)),
                                install=known_saying(_INSTALL)))
    return got, ""


# Returns: Why the VM cannot be set up or started on this computer ("" when it can): not
#   Linux, no pin for its processor, no usable KVM, or a program missing or too old. Its English,
#   keeping its saying (language.kept) when it is Haskap's own: the page says it in the
#   person's language.
def unavailable(*, kvm=None, tools_=None) -> str:
    from harness.runtime import toolchains

    if not sys.platform.startswith("linux"):
        return kept(saying("this PC's Linux VM is for a Linux PC (a Mac has its own Linux VM)"))
    d = pin()
    why = toolchains.unavailable(d)
    if why:
        return why
    if toolchains.machine() != "x86_64":
        return kept(saying("this PC's Linux VM is pinned for x86_64 PCs only"))
    if not (d.get("url") and d.get("sha256") and d.get("sha512") and d.get("size")):
        return kept(saying("config/toolchains.yaml has no complete pin of the VM's image"))
    why = (kvm or kvm_problem)()
    if why:
        return why
    return (tools_ or tools)()[1]


# Returns: The bytes the first setup downloads.
def download_bytes() -> int:
    return int(pin().get("size") or 0)


# ---------------------------------------------------------------- the image


def _digests(path: Path) -> tuple[int, str, str]:
    h256, h512 = hashlib.sha256(), hashlib.sha512()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h256.update(chunk)
            h512.update(chunk)
    return path.stat().st_size, h256.hexdigest(), h512.hexdigest()


# Checks the VM's base image against the pin: its size, sha256 and sha512 (read again when the
# file changed since its last check in this process). A file that differs is deleted.
# Errors: MachineError saying it is not the pinned image.
def check_image(path: Path, d: dict | None = None) -> None:
    global _checked_image
    d = pin() if d is None else d
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns, st.st_ino, d.get("sha256"))
    if _checked_image == key:
        return
    got = _digests(path)
    if got != (int(d["size"]), d["sha256"], d["sha512"]):
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
            path.unlink()
        raise MachineError("The Linux VM's image is not the pinned Debian image (its size or "
                           "digests differ), so it was deleted; set the VM up again.")
    _checked_image = key


# Downloads the pinned image to ``dest`` (kept only with its pinned size and sha256:
# local_vm.download; then its sha512), read-only.
def fetch_image(dest: Path, *, opener=urllib.request.urlopen, progress=None) -> None:
    d = pin()
    if dest.is_file():
        check_image(dest, d)
        return
    local_vm.download(d["url"], d["sha256"], int(d["size"]), dest, opener=opener,
                      progress=progress)
    os.chmod(dest, 0o400)
    check_image(dest, d)


# ---------------------------------------------------------------- keys and cloud-init


def _keygen(path: Path, comment: str) -> None:
    if path.exists():
        return
    p = subprocess.run([_which("ssh-keygen") or "ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                        "-C", comment, "-f", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=30, check=False, env=subprocess_env())
    if p.returncode != 0:
        raise MachineError("A key for the Linux VM could not be made: {why}",
                           why=p.stderr.strip()[:200])
    os.chmod(path, 0o600)


# Makes this VM's own keys when missing (the login key and the guest's host key, ed25519, in
# Haskap's settings folder, 0600) and pins the host key in Haskap's known-hosts file under
# HOST_ALIAS.
# Returns: {"login": private key path, "login_pub", "host": the host private key's text,
#   "host_pub"}.
def keys(keygen=None) -> dict:
    keygen = keygen or _keygen
    d = secrets_dir()
    keygen(d / "id_ed25519", "haskap-pc-vm-login")
    keygen(d / "host_ed25519", "haskap-pc-vm-host")
    host_pub = (d / "host_ed25519.pub").read_text(encoding="utf-8").strip()
    tunnel.pin(HOST_ALIAS, 22, [f"{HOST_ALIAS} {' '.join(host_pub.split()[:2])}"])
    return {"login": d / "id_ed25519", "login_pub": (d / "id_ed25519.pub").read_text(encoding="utf-8").strip(),
            "host": (d / "host_ed25519").read_text(encoding="utf-8"), "host_pub": host_pub}


# The guest's SSH server: Haskap's user alone, its key alone (root's, outside its home), no
# password, no agent or X forwarding, no TCP port it may listen on; Unix-socket forwards (a
# step's sockets home) allowed. First in sshd's drop-ins, so its values win.
_SSHD_DROP_IN = f"""# Haskap (harness/machines/kvm_vm.py): this PC's Linux VM.
PermitRootLogin no
AllowUsers {USER}
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
AllowAgentForwarding no
X11Forwarding no
PermitListen none
GatewayPorts no
AllowStreamLocalForwarding yes
StreamLocalBindUnlink yes
StreamLocalBindMask 0177
PrintMotd no
Match User {USER}
\tAuthorizedKeysFile /etc/ssh/haskap/%u
"""

_IDLE_SCRIPT = f"""#!/bin/sh
# Powers this VM off when nobody has been logged in for {GUEST_IDLE_MIN} minutes.
f=/run/haskap-idle
if pgrep -u {USER} -f sshd >/dev/null 2>&1; then echo 0 > "$f"; touch /run/haskap-used; exit 0; fi
# Not during its first start. (A login can end between two checks, never seen here.)
[ -e /run/haskap-used ] || [ -e /var/lib/cloud/instance/boot-finished ] || exit 0
n=$(( $(cat "$f" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$f"
[ "$n" -lt {GUEST_IDLE_MIN} ] || systemctl poweroff
"""

_IDLE_SERVICE = """[Unit]
Description=Power the VM off when Haskap is not using it
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/haskap-idle
"""

_IDLE_TIMER = """[Unit]
Description=Check once a minute whether Haskap still uses this VM
[Timer]
OnBootSec=5min
OnUnitActiveSec=1min
[Install]
WantedBy=timers.target
"""


# Returns: (user-data, meta-data) for the guest's first boot: the one user (no password, no
#   sudo, no group but its own) whom Haskap's login key alone logs in as (that key root's, in
#   /etc/ssh/haskap), the host key made here (no other generated), Debian's PACKAGES, its
#   systemd manager kept running (a step's scope), the SSH server's drop-in and the idle
#   power-off; READY_FILE last.
def cloud_init(k: dict) -> tuple[str, str]:
    import yaml

    files = [(f"/etc/ssh/haskap/{USER}", k["login_pub"] + "\n", "0644"),
             ("/etc/ssh/sshd_config.d/40-haskap.conf", _SSHD_DROP_IN, "0644"),
             ("/usr/local/sbin/haskap-idle", _IDLE_SCRIPT, "0755"),
             ("/etc/systemd/system/haskap-idle.service", _IDLE_SERVICE, "0644"),
             ("/etc/systemd/system/haskap-idle.timer", _IDLE_TIMER, "0644")]
    doc = {
        "hostname": HOST_ALIAS,
        "users": [{"name": USER, "shell": "/bin/sh", "lock_passwd": True}],
        "disable_root": True,
        "ssh_pwauth": False,
        "ssh_deletekeys": True,
        "ssh_genkeytypes": [],
        "ssh_keys": {"ed25519_private": k["host"], "ed25519_public": k["host_pub"]},
        "package_update": True,
        "packages": list(PACKAGES),
        "write_files": [{"path": p, "content": c, "permissions": mode, "owner": "root:root"}
                        for p, c, mode in files],
        "runcmd": [
            ["loginctl", "enable-linger", USER],
            ["systemctl", "daemon-reload"],
            ["systemctl", "enable", "--now", "haskap-idle.timer"],
            ["sh", "-c", "sshd -t && systemctl try-reload-or-restart ssh"],
            ["touch", READY_FILE],
        ],
    }
    user = ("#cloud-config\n# Made by Haskap for this PC's Linux VM.\n"
            + yaml.safe_dump(doc, sort_keys=False, width=1000))
    meta = f"instance-id: {ID}\nlocal-hostname: {HOST_ALIAS}\n"
    return user, meta


# Writes the first-boot seed ``iso`` (a "cidata" ISO 9660 volume of user-data and meta-data,
# cloud-init's NoCloud source), 0600, with ``iso_tool``.
def write_seed(iso: Path, user: str, meta: str, iso_tool: str, *, call=subprocess.run) -> None:
    work = iso.with_name("seed")
    file_lock.rmtree(work, ignore_errors=True)
    work.mkdir(mode=0o700)
    try:
        for name, text in (("user-data", user), ("meta-data", meta)):
            (work / name).write_text(text, encoding="utf-8")
            os.chmod(work / name, 0o600)
        head = [iso_tool, "-as", "mkisofs"] if Path(iso_tool).name == "xorriso" else [iso_tool]
        p = call([*head, "-quiet", "-output", str(iso), "-volid", "cidata", "-joliet", "-rock",
                  str(work / "user-data"), str(work / "meta-data")], capture_output=True,
                 text=True, timeout=60, check=False, env=subprocess_env())
        if p.returncode != 0:
            raise MachineError("The Linux VM's first-boot data could not be written: {why}",
                               why=str(p.stderr or "").strip()[-300:])
        os.chmod(iso, 0o600)
    finally:
        file_lock.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- the machine record


# Returns: The VM as a machine reached by SSH alone (what ssh_machine and tunnel use): on this
#   PC's loopback at its port, as USER, its host key pinned under HOST_ALIAS.
def record() -> dict:
    s = state()
    return {"id": ID, "kind": ssh_machine.KIND, "vm": KIND, "label": LABEL,
            "ssh": {"user": USER, "host": "127.0.0.1", "port": int(s.get("port") or 0)}}


# Returns: The ssh options a connection to the VM has besides tunnel.options(): its own login
#   key alone (no agent, no other identity) and its host key looked up under HOST_ALIAS.
def ssh_options() -> list[str]:
    return ["-i", str(secrets_dir() / "id_ed25519"), "-o", "IdentitiesOnly=yes",
            "-o", "IdentityAgent=none", "-o", f"HostKeyAlias={HOST_ALIAS}"]


# Returns: Whether machine record ``m`` is this VM.
def is_vm(m: dict | None) -> bool:
    return bool(m) and m.get("vm") == KIND


# ---------------------------------------------------------------- the VM's process


# QEMU's own seccomp sandbox: on, and no obsolete system calls, no new privileges (setuid and
# the like), no programs started, no changes to scheduling or affinity.
SECCOMP = "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny"


# Returns: QEMU's command for the VM with ``conf`` (memory_mb, cpus) and SSH on ``port`` of
#   this PC's loopback: KVM, the host's CPU model, no default devices and no configuration file,
#   QEMU's seccomp sandbox on, its one disk (and the seed on the first boot, read-only), a
#   user-mode network card whose only way in is SSH on the loopback port (restricted after the
#   first boot: the guest reaches nothing), entropy, the console to a log file, its control
#   socket in the VM's folder. Nothing of this PC's is shared with it. One display adapter
#   (bochs-display, no legacy VGA), shown nowhere (-display none): with none the pinned
#   Debian image resets as GRUB hands over to its kernel, and -no-reboot ends QEMU.
# Errors: MachineError for a path QEMU's option syntax would read otherwise (a comma).
def argv(qemu: str, conf: dict, *, port: int, first_boot: bool = False) -> list[str]:
    p = _paths()
    for v in p.values():
        if "," in str(v):
            raise MachineError("The Linux VM's folder has a comma in its path ({path}), which "
                               "QEMU cannot take.", path=str(v))
    net = f"user,id=n0,hostfwd=tcp:127.0.0.1:{int(port)}-:22"
    if not first_boot:
        net += ",restrict=on"
    return [qemu, "-name", HOST_ALIAS, "-nodefaults", "-no-user-config",
            "-machine", "q35,accel=kvm", "-cpu", "host",
            "-m", str(int(conf["memory_mb"])), "-smp", str(int(conf["cpus"])),
            "-sandbox", SECCOMP,
            "-device", "bochs-display",
            "-display", "none", "-serial", f"file:{p['console']}", "-no-reboot",
            "-drive", f"file={p['disk']},if=virtio,format=qcow2,discard=unmap",
            *(["-drive", f"file={p['seed']},if=virtio,format=raw,readonly=on"]
              if first_boot else []),
            "-netdev", net, "-device", "virtio-net-pci,netdev=n0",
            "-device", "virtio-rng-pci",
            "-qmp", f"unix:{p['qmp']},server=on,wait=off"]


# Returns: What the VM's process file holds ("" when there is none).
def _pid_text() -> str:
    try:
        return _paths()["pid"].read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# Returns: Whether process ``n`` runs and is QEMU on this VM's disk, by its arguments: never another
#   that has its number now, nor one that ended and is not reaped yet.
def _runs(n: int) -> bool:
    if n <= 1:
        return False
    with contextlib.suppress(ChildProcessError, OSError):
        if os.waitpid(n, os.WNOHANG)[0] == n:
            return False
    disk = f"file={_paths()['disk']},".encode()
    return run_control.runs(n, lambda args: Path(os.fsdecode(args[0])).name.startswith(
        "qemu-system") and any(a.startswith(disk) for a in args))


# Returns: QEMU's process id when the VM is running, else 0.
def pid() -> int:
    n = _pid_text()
    return int(n) if n.isdigit() and _runs(int(n)) else 0


# Forgets the VM's process, when its file still holds ``was``: another program may have started the
# VM again meanwhile, and that one's file and socket stay.
def _forget(was: str) -> None:
    if was and _pid_text() == was:
        for f in ("pid", "qmp"):
            with contextlib.suppress(OSError):
                _paths()[f].unlink()


# Returns: A free port on this PC's loopback: ``want`` when nothing listens on it, else another.
def _port(want: int = 0) -> int:
    if want:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", int(want)))
                return int(want)
            except OSError:
                pass
    return registry.free_port()


# Makes the VM (nothing is started): the image downloaded and checked, its overlay disk, its
# keys and first-boot seed.
# Errors: MachineError with the reason.
def create(*, progress=None, opener=urllib.request.urlopen, call=subprocess.run,
           tools_=None) -> dict:
    say = progress or (lambda *_a: None)
    why = unavailable(tools_=tools_)
    if why:
        raise MachineError("This PC's Linux VM cannot be set up: {why}.", why=why)
    got = (tools_ or tools)()[0]
    home()
    p = _paths()
    if local_vm.half_booted(state()) and not pid():
        # A first boot that was cut short (Haskap quit, a restart of this PC) never goes on: its disk
        # is made again.
        with contextlib.suppress(OSError):
            p["disk"].unlink()
    if not p["disk"].is_file():
        say("image")
        fetch_image(p["base"], opener=opener,
                    progress=lambda done, total: say("image", done, total))
        say("disk")
        user, meta = cloud_init(keys())
        write_seed(p["seed"], user, meta, got["iso"], call=call)
        part = p["disk"].with_name("disk.qcow2.part")
        r = call([got["qemu_img"], "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b",
                  str(p["base"]), str(part), f"{DISK_GB}G"], capture_output=True, text=True,
                 timeout=120, check=False, env=subprocess_env())
        if r.returncode != 0:
            raise MachineError("The Linux VM's disk could not be made: {why}",
                               why=str(r.stderr or "").strip()[-300:])
        os.chmod(part, 0o600)
        file_lock.replace(part, p["disk"])
        _save(created=time.time(), booted=False, ready=False, started_with={}, port=_port(),
              image=str(pin().get("url") or ""))
    return state()


# Starts the VM when it is not running and waits until its user logs in over SSH, its host key
# the pinned one, and its first boot finished (READY_FILE): one that a program which ended meanwhile
# had started is waited for, and one that is going off is ended and started again.
# Returns: {"pid", "boot_s"} (boot_s 0.0 when it was running already).
# Errors: MachineError when it was never made, cannot run here, QEMU ends at once, or the
#   guest does not answer.
def start(*, popen=subprocess.Popen, wait=None, tools_=None) -> dict:
    with _lock, HOLDS.starting():
        running, s = pid(), state()
        if running and s.get("stopping") == running:
            stop()
            running = 0
        if running and s.get("answered") == running:
            return {"pid": running, "boot_s": 0.0}
        p = _paths()
        if not s.get("created") or not p["disk"].is_file():
            raise MachineError("This PC's Linux VM is not set up yet (Settings, Machines: Set "
                               "up the Linux VM).")
        first = not s.get("booted")
        began = time.monotonic()
        if running:
            proc = local_vm.Running(running, pid)
        else:
            proc = _launch(s, first, popen, tools_)
        try:
            (wait or wait_ssh)(FIRST_BOOT_WAIT if first else BOOT_WAIT, proc)
        except MachineError:
            stop(grace=5.0)
            raise
        if first:
            # The seed held the guest's host key: not kept once it has booted.
            with contextlib.suppress(OSError):
                p["seed"].unlink()
        _save(booted=True, answered=proc.pid)
        HOLDS.used()
        return {"pid": proc.pid, "boot_s": round(time.monotonic() - began, 1)}


# Starts QEMU for the VM of state ``s`` with its settings (``first``: its first boot).
# Returns: Its process, recorded.
# Errors: MachineError when it cannot run here or lost its first-boot data.
def _launch(s: dict, first: bool, popen, tools_):
    p = _paths()
    why = unavailable(tools_=tools_)
    if why:
        raise MachineError("This PC's Linux VM cannot start: {why}.", why=why)
    check_image(p["base"])
    if first and not p["seed"].is_file():
        raise MachineError("This PC's Linux VM lost its first-boot data before it booted; "
                           "remove it and set it up again.")
    port = _port(int(s.get("port") or 0))
    if port != s.get("port"):
        _save(port=port)
        with contextlib.suppress(MachineError):
            registry.update(ID, lambda r: r["ssh"].update(port=port))
    for f in ("qmp", "pid"):
        with contextlib.suppress(OSError):
            p[f].unlink()
    conf = settings()
    cmd = argv((tools_ or tools)()[0]["qemu"], conf, port=port, first_boot=first)
    _save(started_with=local_vm.size(conf), answered=0, stopping=0)
    with open(p["log"], "ab") as log:
        proc = popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                     start_new_session=True, env=subprocess_env())
    p["pid"].write_text(str(proc.pid), encoding="utf-8")
    # Other runs use it too: ending the run that starts it leaves it.
    run_control.set_apart(ID, proc.pid)
    return proc


# Waits until the guest's user logs in and its first boot finished.
# Errors: MachineError when QEMU ended (its last line) or ``seconds`` passed.
def wait_ssh(seconds: float, proc=None, *, ssh_run=tunnel.run) -> None:
    end = time.monotonic() + seconds
    last = ""
    while time.monotonic() < end:
        if proc is not None and proc.poll() is not None:
            tail = ""
            with contextlib.suppress(OSError, IndexError):
                tail = _paths()["log"].read_text(errors="replace", encoding="utf-8").strip().splitlines()[-1]
            if not tail[:300]:
                raise MachineError("This PC's Linux VM did not start: QEMU ended")
            raise MachineError("This PC's Linux VM did not start: {why}", why=tail[:300])
        try:
            r = ssh_run(record(), f"test -e {READY_FILE}", timeout=20)
            if r.returncode == 0:
                return
            last = kept(saying("its first start has not finished"))
        except MachineError as exc:
            last = kept(exc.say)
            # A host key other than the pinned one: nothing more is sent.
            if "not the one Haskap pinned" in last:
                break
        time.sleep(2)
    if last:
        raise MachineError("This PC's Linux VM did not answer in time ({why}).",
                           why=last if len(last) <= 200 else last[:200])
    raise MachineError("This PC's Linux VM did not answer in time.")


def _qmp(command: str, timeout: float = 5.0) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(_paths()["qmp"]))
        f = s.makefile("rwb")
        f.readline()
        for c in ("qmp_capabilities", command):
            f.write(json.dumps({"execute": c}).encode() + b"\n")
            f.flush()
            f.readline()


# Stops the VM: asks the guest to power off (QMP's system_powerdown), and ends QEMU if it has
# not stopped in ``grace`` seconds.
# Returns: Whether it was running.
def stop(grace: float = 20.0) -> bool:
    with _lock:
        return _end(grace)


# stop, without waiting for a start this program is in.
def _end(grace: float) -> bool:
    was, n = _pid_text(), pid()
    if n:
        # Recorded first: should this program end now, the next start waits for it to be gone.
        _save(stopping=n)
        with contextlib.suppress(OSError, ValueError):
            _qmp("system_powerdown")
        for sig, wait in ((None, grace), (signal.SIGTERM, 10.0), (signal.SIGKILL, 5.0)):
            if sig is not None:
                with contextlib.suppress(OSError):
                    os.kill(n, sig)
            end = time.monotonic() + wait
            while time.monotonic() < end and _runs(n):
                time.sleep(0.25)
            if not _runs(n):
                break
    _forget(was)
    return bool(n)


# Returns: The environment QEMU and its tools run with: a fixed PATH, HOME and locale, nothing
#   else (no credential, no SSH agent).
def subprocess_env() -> dict[str, str]:
    return {"PATH": TOOL_PATH, "HOME": str(Path.home()), "LANG": "C.UTF-8"}


# Stops the VM and removes it: its disk, image, state, keys, pinned host key and record.
# Returns: A line for the person.
def remove() -> str:
    with HOLDS.alone(wait=True) as free:
        if not free:
            raise MachineError("A step is using this PC's Linux VM now; stop it first.")
        stop()
        h = home()
        with contextlib.suppress(OSError):
            os.chmod(h / "base.qcow2", 0o600)
        file_lock.rmtree(h, ignore_errors=True)
        for name in ("id_ed25519", "id_ed25519.pub", "host_ed25519", "host_ed25519.pub"):
            with contextlib.suppress(OSError):
                (secrets_dir() / name).unlink()
        tunnel.unpin(HOST_ALIAS, 22)
        with contextlib.suppress(MachineError):
            registry.remove(ID)
    return kept(saying("This PC's Linux VM was removed, with everything installed in it."))


# ---------------------------------------------------------------- set up, check


# Reads the running VM as a machine reached by SSH alone (ssh_machine.read: its facts and
# remote's probe, as its user) and saves its record.
# Returns: The record as saved.
def _record_check(*, ssh_run=tunnel.run, prober=None) -> dict:
    rec = record()
    st, detail, facts = ssh_machine.read(rec, ssh_run=ssh_run, prober=prober)
    if st == "ready":
        detail = kept(saying("Ready. Steps run in a Debian VM on this PC, in Haskap's bubblewrap "
                             "sandbox there; it starts when a step needs it and stops by itself "
                             "afterwards."))
    saved = {**rec, "state": st, **registry.detail(detail),
             "facts": _sized(facts, settings()) if facts else facts,
             "checked": time.time()}
    try:
        return registry.update(ID, lambda r: r.update(saved))
    except MachineError:
        return registry.add({**saved, "added": time.time()})


# Checks the VM now (started for it when stopped).
# Returns: Its record as saved.
def check(*, ssh_run=tunnel.run, prober=None) -> dict:
    try:
        with use():
            return _record_check(ssh_run=ssh_run, prober=prober)
    except MachineError as exc:
        why = registry.detail(exc)
        return registry.update(ID, lambda r: r.update(state="unreachable", **why,
                                                      checked=time.time()))


# Sets the VM up from nothing, or finishes a setup that stopped: made, started, checked as a
# machine (refused, with why, when a step's sandbox cannot work there), added to the machines.
# ``progress(phase, done=0, total=0)`` is told each phase.
# Errors: MachineError with the reason, or while a step uses it.
def set_up(progress=None, *, ssh_run=tunnel.run, prober=None) -> dict:
    say = progress or (lambda *_a: None)
    watch()
    with HOLDS.alone(wait=True) as free:
        if not free:
            raise MachineError("A step is using this PC's Linux VM now; stop it first.")
        create(progress=say)
        say("boot")
        start()
        say("check")
        rec = _record_check(ssh_run=ssh_run, prober=prober)
        if rec.get("state") != "ready":
            if isinstance(rec.get("detail_say"), dict):
                raise MachineError(rec["detail_say"])
            raise MachineError(str(rec.get("detail") or "it could not take a step"))
    _save(ready=True, set_up=time.time())
    say("ready")
    return status()


# Starts ``set_up`` in the background (one at a time); its phase and any failure are in
# ``status``.
def set_up_in_background() -> None:
    global _setting_up
    with _lock:
        if _setting_up is not None and _setting_up.is_alive():
            return

        def work() -> None:
            try:
                _save(phase="starting", error="", error_say=None)
                set_up(lambda phase, done=0, total=0: _save(
                    phase=phase, phase_done=int(done), phase_total=int(total)))
                _save(phase="", error="", error_say=None)
            except Exception as exc:  # noqa: BLE001 - every failure is shown on the page
                # (Its saying too, when it keeps one: the page says it in the person's language.)
                say = getattr(exc, "say", None)
                _save(phase="", error=str(exc)[:600],
                      error_say=say if isinstance(say, dict) and len(str(exc)) <= 600 else None)

        _setting_up = threading.Thread(target=work, daemon=True, name="pc-linux-vm-setup")
        _setting_up.start()


# ---------------------------------------------------------------- use, idle, quit


# Holds the VM for one step: started when it is not running (again, when its memory or cores were
# changed while it ran and nothing else uses it), kept up while any step holds it, and stopped
# IDLE_S after the last one let go.
# Yields: Its machine record now (its port may have changed when it started).
# Errors: MachineError when it is not set up or does not start.
@contextlib.contextmanager
def use():
    if not state().get("ready"):
        raise MachineError("This PC's Linux VM is not set up yet (Settings, Machines: Set up "
                           "the Linux VM).")
    watch()
    with HOLDS.alone(wait=True) as free:
        if free and local_vm.outgrown(state(), settings()) and pid():
            stop()
    with HOLDS.using():
        start()
        yield record()


# Looks from now on whether the VM is idle (the app, from its start: a step's program ends with its
# run, and the VM stops IDLE_S after it).
def watch() -> None:
    HOLDS.watch(IDLE_S, pid, stop)


# Stops the VM when the app quits (called as the backend closes), unless a run still uses it: runs go
# on without the app. A setup of the app's own ends with it. Never raises.
def stop_on_quit() -> None:
    if not sys.platform.startswith("linux"):
        return
    with contextlib.suppress(Exception):
        if state().get("created"):
            with HOLDS.alone() as free:
                if free:
                    stop(grace=10.0)
                elif local_vm.setting_up(_setting_up) and not state().get("ready"):
                    _end(10.0)


# ---------------------------------------------------------------- what the page shows


# (Each said in the person's language on the Machines page: status.)
PHASES = {"starting": N_("Starting the setup"), "image": N_("Downloading Debian"),
          "disk": N_("Making its disk"),
          "boot": N_("Starting it for the first time (Debian installs its packages)"),
          "check": N_("Checking that a step's sandbox works in it"), "ready": N_("Ready")}

ABOUT = N_("A small Debian VM on this PC for steps you place on it. It starts when a step needs "
           "it and stops on its own. It needs KVM and QEMU.")
SETUP_ABOUT = N_("Haskap downloads Debian 13 (about {size}, checked against its pinned "
                 "fingerprints) and starts it with this PC's QEMU, where Debian installs its "
                 "packages. This takes several minutes and a few GB of disk. Nothing is "
                 "installed on this PC itself, and it does not ask for your password.")


# Returns: The VM as the Machines page shows it: "state" ("unavailable", "absent",
#   "setting-up", "failed", "stopped", "running"), a line in plain words, its settings and
#   their limits on this PC, the bytes its setup downloads, and the disk space it takes.
def status() -> dict:
    lim = limits()
    size = download_bytes()
    out = {"id": ID, "label": tr_known(LABEL), "where": tr("this PC"),
           "cores_word": tr("all its cores but one"),
           "settings": settings(), "limits": lim, "download_bytes": size, "idle_s": IDLE_S,
           "about": tr_known(ABOUT), "setup_about": tr_known(SETUP_ABOUT,
                                                             size=f"{size // MB} MB")}
    why = unavailable()
    s = state()
    busy = local_vm.setting_up(_setting_up)
    running = bool(pid()) if s.get("created") else False
    out["running"] = running
    if why and not s.get("created"):
        said = shown(why)
        return {**out, "state": "unavailable",
                "detail": tr("{why}.", why=said[:1].upper() + said[1:])}
    with contextlib.suppress(OSError):
        out["disk_bytes"] = _paths()["disk"].stat().st_blocks * 512
    if busy:
        phase = str(s.get("phase") or "starting")
        done, total = int(s.get("phase_done") or 0), int(s.get("phase_total") or 0)
        said = tr_known(PHASES[phase]) if phase in PHASES else phase
        return {**out, "state": "setting-up",
                "detail": tr("{phase} ({pct}%)…", phase=said, pct=done * 100 // total)
                if total else tr("{phase}…", phase=said)}
    if s.get("error") and not s.get("ready"):
        return {**out, "state": "failed",
                "detail": tr("The setup stopped: {error}",
                             error=saying_text(s["error_say"]) if isinstance(s.get("error_say"), dict)
                             else str(s["error"]))}
    if not s.get("ready"):
        return {**out, "state": "absent",
                "detail": tr("Steps can run on it once it’s set up.")}
    if why:
        return {**out, "state": "failed",
                "detail": tr("It cannot start here now: {why}.", why=shown(why))}
    if running:
        return {**out, "state": "running",
                "detail": tr("Running. It stops by itself {n} minutes after its last step.",
                             n=IDLE_S // 60)}
    return {**out, "state": "stopped",
            "detail": tr("Ready. It starts when a step placed on it runs and stops by itself "
                         "afterwards.")}
