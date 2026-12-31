# harness/machines/local_vm.py
# Purpose: This Mac's Linux VM: a small Debian 13 guest on Apple's Virtualization.framework,
#   started by the pinned vfkit as the person (no sudo, no root, no privileged helper, never
#   QEMU), in which the Mac app runs the catalog entries macOS cannot hold natively (a virtual
#   display, Linux containers, the per-command exec check, the public web and interception,
#   Linux-only builds: ``reason``). It is opt-in and light:
#   * nothing is downloaded or made until the person sets it up (Settings, Machines);
#   * it is never started when the app starts, only when such an entry runs (``use``), stopped
#     IDLE_S after the last one ended, and stopped when the app quits (``stop_on_quit``); the
#     guest also powers itself off when nothing has been logged in to it for GUEST_IDLE_MIN
#     minutes, so a VM whose app died does not stay up;
#   * its memory and CPU cores are the person's setting (``settings``), by default a quarter of
#     the Mac's memory (2 to 8 GB) and half its performance cores (1 to 4), never more than half
#     the memory or all the performance cores; its disk is one sparse file that takes space
#     only as the guest writes.
#   What is pinned (config/toolchains.yaml vfkit:, mac_vm_image:) is checked by sha256 and size
#   before use, and vfkit's code signature must carry the virtualization entitlement.
#   Haskap reaches the guest only over SSH carried on the VM's own socket (virtio-vsock, a Unix
#   socket in Haskap's folder, 0600): the guest's SSH server listens on no network address. The
#   login key and the guest's host key are made here for this VM alone, kept in Haskap's
#   settings folder (never ~/.ssh, never an SSH agent), the host key given to the guest by
#   cloud-init, so it is pinned before the first boot. No folder of the Mac is shared with the
#   guest: each run ships what it needs (harness.machines.vm_session).
# Used by: harness.machines.vm_session (a run in the VM), harness.entries.support (what a Mac
#   says of an entry that needs it), harness.ui.machines_routes and harness.machines.cli (set
#   up, start, stop, remove, settings), harness.ui.server (stopped when the app quits),
#   scripts/macos_vm_smoke.py, tests/machines/test_local_vm.py.

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

from harness.machines import vm_hold
from harness.machines.registry import MachineError
from harness.runtime import file_lock, run_control
from harness.runtime.language import kept, shown
from harness.ui.words import N_, known_saying, saying, saying_text, tr, tr_known

# (Said in the person's language on the Machines page: status.)
LABEL = N_("This Mac's Linux VM")
ID = "mac-linux-vm"
# The guest's unprivileged user, the only one that can log in.
USER = "haskap"
# The name the guest's host key is pinned under (ssh HostKeyAlias).
HOST_ALIAS = "haskap-vm"
# The guest's SSH server listens here on the VM's own socket (AF_VSOCK), on no network address.
VSOCK_PORT = 2222
# How vfkit's Unix socket reaches the guest's port: "connect" (vfkit listens on the Unix socket
# and connects each client to the guest's port). HASKAP_VM_VSOCK_MODE overrides it.
VSOCK_MODE = "connect"
# The VM is stopped this long after its last run ended (seconds), and the guest powers itself
# off after this many minutes with no login (a VM whose app went away).
IDLE_S = 300
GUEST_IDLE_MIN = 15
# Its disk: one sparse file of this size (the guest grows its file system into it on first
# boot); only what the guest writes takes space on the Mac.
DISK_GB = 48
# Where Haskap's Linux side keeps its data in the guest.
GUEST_HOME = "/home/haskap/haskap-data"
# The Mac's own top-level folders, made in the guest for its user, so every path of a run is
# the same there as here.
MAC_ROOTS = ("/Users", "/Volumes", "/Applications", "/Library", "/private", "/var/folders",
             "/opt/haskap")
# What the guest installs once from Debian's own archive: the sandbox's tools (bubblewrap,
# nftables and ip for a jail's network, Xvfb for a display), what Haskap's Linux setup needs
# (the Linux desktop package's own dependencies), and a user service manager for memory limits.
PACKAGES = ("bubblewrap", "ca-certificates", "curl", "dbus-user-session", "git", "gpgv",
            "iproute2", "libgl1", "nftables", "procps", "python3", "python3-venv", "tar",
            "uidmap", "xvfb", "xz-utils")
FIRST_BOOT_WAIT = 1200.0
BOOT_WAIT = 120.0
SETUP_TIMEOUT = 3600.0
MB = 1024 * 1024
# The folders of a checkout that are not Haskap's source, which a guest's copy goes without:
# what the person's work with it leaves there (what cargo made for this computer, "target", too:
# a guest cannot load it).
NOT_SOURCE = frozenset({".git", ".venv", "node_modules", "__pycache__", "haskap-data",
                        ".pytest_cache", ".ruff_cache", "dist", "target"})
# The Mac's own OpenSSH client.
SSH = "/usr/bin/ssh"

_lock = threading.RLock()
# Who uses it, in every program of Haskap's (harness.machines.vm_hold).
HOLDS = vm_hold.Holds(ID)
_setting_up: threading.Thread | None = None


# ---------------------------------------------------------------- places


# Returns: The VM's folder in Haskap's data (its disk, boot variables, console log, state).
def home() -> Path:
    from harness.paths import data_dir

    d = data_dir() / "linux-vm"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Returns: The folder of its keys and settings in Haskap's settings (0700).
def secrets_dir() -> Path:
    from harness.paths import config_dir

    d = config_dir() / "linux-vm"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Returns: The folder its two Unix sockets are in: the VM's folder, or a short one in the
#   person's home (0700) when that path is longer than macOS takes for a socket (named after the
#   VM's folder, so another Haskap's VM never has the same one).
def socket_dir() -> Path:
    from harness.runtime import socket_path

    d = home()
    if len(os.fsencode(str(d / "ssh.sock"))) > socket_path.DARWIN_MAX:
        d = Path.home() / f".haskap-vm-{hashlib.sha256(os.fsencode(str(d))).hexdigest()[:8]}"
        d.mkdir(exist_ok=True)
        os.chmod(d, 0o700)
    return d


def _state_path() -> Path:
    return home() / "vm.json"


# Returns: What is recorded of the VM ({} when it was never made).
def state() -> dict:
    try:
        got = json.loads(file_lock.read_text(_state_path()))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Records ``change`` of the VM, one program at a time (the app and a run may both).
def _save(**change) -> dict:
    with HOLDS.saving():
        s = {**state(), **change}
        tmp = _state_path().with_name("vm.json.new")
        tmp.write_text(json.dumps(s, indent=1, sort_keys=True), encoding="utf-8")
        os.chmod(tmp, 0o600)
        file_lock.replace(tmp, _state_path())
        return s


# ---------------------------------------------------------------- memory and cores


def _sysctl(name: str) -> int:
    try:
        p = subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=10, check=False, env=subprocess_env())
        return int(p.stdout.strip()) if p.returncode == 0 else 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


# Returns: This Mac's memory in MB and its performance cores (hw.memsize;
#   hw.perflevel0.physicalcpu, else hw.physicalcpu), each 0 when it cannot be read.
def host_facts(read=_sysctl) -> dict:
    cores = read("hw.perflevel0.physicalcpu") or read("hw.physicalcpu")
    return {"memory_mb": read("hw.memsize") // MB, "cores": cores}


# Returns: What the VM may be given on a Mac with ``facts``: for memory (MB) and cores, the
#   least, the most (half the Mac's memory; all its performance cores) and the default (a
#   quarter of the memory, 2 to 8 GB; half the performance cores, 1 to 4), the default never
#   above the most. A Mac whose facts cannot be read gets 2 GB and 2 cores at most 2 GB and 2.
def limits(facts: dict | None = None) -> dict:
    facts = host_facts() if facts is None else facts
    ram, cores = int(facts.get("memory_mb") or 0), int(facts.get("cores") or 0)
    mem_max = max(1024, (ram // 2) // 512 * 512) if ram else 2048
    mem_default = min(mem_max, max(2048, min(8192, (ram // 4) // 512 * 512))) if ram else 2048
    cpu_max = max(1, cores) if cores else 2
    cpu_default = min(cpu_max, max(1, min(4, cores // 2))) if cores else 2
    return {"memory_mb": {"min": 1024, "max": mem_max, "default": mem_default, "step": 512},
            "cpus": {"min": 1, "max": cpu_max, "default": cpu_default, "step": 1},
            "host": {"memory_mb": ram, "cores": cores}}


def _settings_path() -> Path:
    return secrets_dir() / "settings.json"


# Returns: The VM's memory (MB) and cores: what the person saved, held to this Mac's limits,
#   else the defaults for this Mac; "custom" says which were saved. ``path`` is another VM's
#   settings file (harness.machines.kvm_vm's, with its own computer's ``facts``).
def settings(facts: dict | None = None, *, path: Path | None = None) -> dict:
    lim = limits(facts)
    try:
        saved = json.loads(file_lock.read_text(path or _settings_path()))
    except (OSError, ValueError):
        saved = {}
    out, custom = {}, []
    for key in ("memory_mb", "cpus"):
        v = saved.get(key) if isinstance(saved, dict) else None
        if isinstance(v, int) and not isinstance(v, bool):
            out[key] = max(lim[key]["min"], min(lim[key]["max"], v))
            custom.append(key)
        else:
            out[key] = lim[key]["default"]
    return {**out, "custom": custom}


# Saves the VM's memory (``memory_mb``) and cores (``cpus``) from ``values``; a value of None
# (or "default") goes back to this Mac's default. They apply the next time the VM starts: one
# running with others is started again for the next run once nothing uses it (``use``).
# Returns: The settings as saved.
# Errors: MachineError naming the value that is not a whole number within this Mac's limits.
#   ``path`` and ``where`` are another VM's settings file and computer (harness.machines.kvm_vm).
def save_settings(values: dict, facts: dict | None = None, *, path: Path | None = None,
                  where: str = "this Mac") -> dict:
    lim = limits(facts)
    path = path or _settings_path()
    try:
        saved = json.loads(file_lock.read_text(path))
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    words = {"memory_mb": (N_("Memory{#a computer's RAM}"), lambda v: f"{v / 1024:g} GB"),
             "cpus": (N_("CPU cores"), lambda v: str(v))}
    # (This Mac or this PC said in the person's language too; another place as it is.)
    place = known_saying(where) if where in (N_("this Mac"), N_("this PC")) else where
    for key, (name, say) in words.items():
        if key not in values:
            continue
        v = values[key]
        if v in (None, "", "default"):
            saved.pop(key, None)
            continue
        if isinstance(v, bool) or not isinstance(v, int):
            raise MachineError("{name} for the Linux VM must be a whole number.",
                               name=known_saying(name))
        lo, hi = lim[key]["min"], lim[key]["max"]
        if not lo <= v <= hi:
            raise MachineError("{name} for the Linux VM must be from {low} to {high} on "
                               "{place}.", name=known_saying(name), low=say(lo), high=say(hi),
                               place=place)
        saved[key] = v
    tmp = path.with_name("settings.json.new")
    tmp.write_text(json.dumps({k: saved[k] for k in ("memory_mb", "cpus") if k in saved}),
                   encoding="utf-8")
    os.chmod(tmp, 0o600)
    file_lock.replace(tmp, path)
    return settings(facts, path=path)


# Returns: What of settings ``conf`` a running VM was started with.
def size(conf: dict) -> dict:
    return {k: int(conf[k]) for k in ("memory_mb", "cpus")}


# Returns: Whether the VM of state ``s`` was started with a memory or cores other than its
#   settings' (``conf``) now.
def outgrown(s: dict, conf: dict) -> bool:
    return bool(s.get("started_with")) and s["started_with"] != size(conf)


# Returns: Whether the VM of state ``s`` was started for its first boot and never finished it.
def half_booted(s: dict) -> bool:
    return bool(s.get("created") and s.get("started_with") and not s.get("booted"))


# ---------------------------------------------------------------- pins


# Returns: The pinned runner's and guest image's declarations for this computer.
def pins() -> dict:
    from harness.runtime import toolchains

    d = toolchains.declared()
    return {"vfkit": dict(d.get("vfkit") or {}), "image": dict(d.get("mac_vm_image") or {})}


# Returns: Why the VM cannot be set up on this computer ("" when it can): not a Mac, or a pin
#   that is missing or incomplete. Its English, keeping its saying (language.kept) when it is
#   Haskap's own: the page says it in the person's language.
def unavailable() -> str:
    if sys.platform != "darwin":
        return kept(saying("the Linux VM is for the Mac app; this computer runs Linux entries "
                           "itself"))
    from harness.runtime import toolchains

    for name, d in pins().items():
        why = toolchains.unavailable(d)
        if why:
            return why
        if not (d.get("url") and d.get("sha256") and d.get("size")):
            return kept(saying("config/toolchains.yaml has no complete pin of the VM's {name}",
                               name=name))
    return ""


# Returns: The bytes the first setup downloads (the runner and the guest image), 0 if unpinned.
def download_bytes() -> int:
    return sum(int(d.get("size") or 0) for d in pins().values())


# Downloads ``url`` to ``dest`` and keeps it only when its size and sha256 are the pinned ones.
# Errors: MachineError naming what differed (nothing is kept); OSError from the network.
def download(url: str, sha256: str, size: int, dest: Path, *, opener=urllib.request.urlopen,
             progress=None) -> None:
    if not str(url).startswith("https://"):
        raise MachineError("refused: {url} is not an https address", url=str(url))
    part = dest.with_name(dest.name + ".part")
    h, got = hashlib.sha256(), 0
    try:
        with opener(url, timeout=120) as resp, open(part, "wb") as fh:
            for chunk in iter(lambda: resp.read(1 << 20), b""):
                got += len(chunk)
                if got > int(size):
                    raise MachineError("refused: {url} is larger than the pinned {size} bytes",
                                       url=str(url), size=str(size))
                h.update(chunk)
                fh.write(chunk)
                if progress:
                    progress(got, int(size))
        if got != int(size) or h.hexdigest() != sha256:
            raise MachineError("refused: {url} has sha256 {got_sha256} and {got} bytes, not the "
                               "pinned {sha256} and {size}; nothing was kept", url=str(url),
                               got_sha256=h.hexdigest(), got=str(got), sha256=str(sha256),
                               size=str(size))
        file_lock.replace(part, dest)
    finally:
        with contextlib.suppress(OSError):
            part.unlink()


def _tool(argv: list[str], timeout: int = 120) -> tuple[int, str]:
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
                       env=subprocess_env())
    return p.returncode, (p.stdout or "") + (p.stderr or "")


ENTITLEMENT = "com.apple.security.virtualization"
_ENTITLEMENTS_PLIST = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
    f"<key>{ENTITLEMENT}</key><true/></dict></plist>\n")


# Checks the installed runner ``binary``: its code signature verifies and carries the
# virtualization entitlement. A published file without the entitlement (its sha256 already
# checked) is signed ad hoc with that one entitlement, with the Mac's own codesign, as the
# person: Apple gives that entitlement to any ad-hoc signed program.
# Returns: "published" or "ad-hoc" (how its signature carries the entitlement).
# Errors: MachineError when the signature does not verify or the entitlement cannot be had.
def check_signature(binary: Path, tool=_tool) -> str:
    def entitled() -> bool:
        code, out = tool(["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", str(binary)])
        return code == 0 and ENTITLEMENT in out

    code, out = tool(["/usr/bin/codesign", "--verify", "--strict", str(binary)])
    how = "published"
    if code != 0 or not entitled():
        plist = binary.with_name("vz.entitlements")
        plist.write_text(_ENTITLEMENTS_PLIST, encoding="utf-8")
        code, out = tool(["/usr/bin/codesign", "--force", "--sign", "-", "--entitlements",
                          str(plist), str(binary)])
        if code != 0:
            raise MachineError("The VM's runner (vfkit) could not be given Apple's "
                               "virtualization entitlement: {why}", why=out.strip()[:300])
        how = "ad-hoc"
        code, out = tool(["/usr/bin/codesign", "--verify", "--strict", str(binary)])
    if code != 0 or not entitled():
        raise MachineError("The VM's runner (vfkit) has no valid code signature with Apple's "
                           "virtualization entitlement: {why}", why=out.strip()[:300])
    return how


# Returns: The folder the pinned runner is installed in.
def runner_home() -> Path:
    from harness.runtime import toolchains

    d = pins()["vfkit"]
    return toolchains.install_root() / f"vfkit-{d.get('version', '')}-{toolchains.platform_tag()}"


# Returns: The installed runner when its marker is the pinned sha256, else None.
def runner() -> Path | None:
    from harness.runtime import toolchains

    d = pins()["vfkit"]
    binary = runner_home() / str(d.get("binary") or "vfkit")
    try:
        marker = (runner_home() / toolchains.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return binary if d.get("sha256") and marker == d["sha256"] and binary.is_file() else None


# Installs the pinned runner (downloaded, its sha256 and size checked, its signature and
# entitlement checked) unless it is installed.
# Returns: Its path.
def install_runner(*, opener=urllib.request.urlopen, tool=_tool, progress=None) -> Path:
    from harness.runtime import toolchains

    found = runner()
    if found is not None:
        return found
    why = unavailable()
    if why:
        raise MachineError(f"The Linux VM cannot be set up: {why}.")
    d = pins()["vfkit"]
    dest = runner_home()
    work = dest.with_name(dest.name + ".new")
    file_lock.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        binary = work / str(d.get("binary") or "vfkit")
        download(d["url"], d["sha256"], int(d["size"]), binary, opener=opener,
                 progress=progress)
        os.chmod(binary, 0o755)
        how = check_signature(binary, tool)
        (work / "SIGNATURE").write_text(how + "\n", encoding="utf-8")
        (work / toolchains.MARKER).write_text(d["sha256"] + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        work.rename(dest)
    finally:
        file_lock.rmtree(work, ignore_errors=True)
    return dest / str(d.get("binary") or "vfkit")


# Writes the guest's disk ``dest`` from the pinned image archive ``archive`` (a tar.xz holding
# one disk.raw): written sparse (runs of zeros are skipped), then grown, sparse, to DISK_GB.
# Errors: MachineError when the archive does not hold the disk.
def write_disk(archive: Path, dest: Path, *, member: str = "disk.raw",
               size_gb: int = DISK_GB) -> None:
    part = dest.with_name(dest.name + ".part")
    try:
        with tarfile.open(archive, mode="r:*") as tar:
            info = next((m for m in tar if m.name.lstrip("./") == member and m.isreg()), None)
            if info is None:
                raise MachineError("The guest image does not hold {member}.",
                                   member=str(member))
            src = tar.extractfile(info)
            with open(part, "wb") as out:
                zero = bytes(1 << 20)
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    if chunk == zero[:len(chunk)]:
                        out.seek(len(chunk), os.SEEK_CUR)
                    else:
                        out.write(chunk)
                out.truncate(max(info.size, int(size_gb) << 30))
        os.chmod(part, 0o600)
        file_lock.replace(part, dest)
    finally:
        with contextlib.suppress(OSError):
            part.unlink()


# ---------------------------------------------------------------- keys and cloud-init


def _keygen(path: Path, comment: str) -> None:
    if path.exists():
        return
    p = subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment,
                        "-f", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                       check=False, env=subprocess_env())
    if p.returncode != 0:
        raise MachineError("A key for the Linux VM could not be made: {why}",
                           why=p.stderr.strip()[:200])
    os.chmod(path, 0o600)


# Makes this VM's own keys when missing (the login key and the guest's host key, both
# ed25519, in Haskap's settings folder, 0600) and pins the host key in the VM's own
# known-hosts file.
# Returns: {"login": private key path, "login_pub": its public line, "host": the host
#   private key's text, "host_pub": its public line}.
def keys(keygen=_keygen) -> dict:
    d = secrets_dir()
    keygen(d / "id_ed25519", "haskap-vm-login")
    keygen(d / "host_ed25519", "haskap-vm-host")
    host_pub = (d / "host_ed25519.pub").read_text(encoding="utf-8").strip()
    kh = d / "known_hosts"
    kh.write_text(f"{HOST_ALIAS} {' '.join(host_pub.split()[:2])}\n", encoding="utf-8")
    os.chmod(kh, 0o600)
    return {"login": d / "id_ed25519", "login_pub": (d / "id_ed25519.pub").read_text(encoding="utf-8").strip(),
            "host": (d / "host_ed25519").read_text(encoding="utf-8"), "host_pub": host_pub}


_SSHD_CONFIG = f"""# Haskap's SSH server in this VM: reached only over the VM's own socket, by Haskap's key.
HostKey /etc/ssh/ssh_host_ed25519_key
PermitRootLogin no
AllowUsers {USER}
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
# Its account has no password (locked, "!"): without PAM, sshd refuses every login to a
# locked account, its key too. PAM only checks the account here (no password, no prompts).
UsePAM yes
LogLevel VERBOSE
AllowAgentForwarding no
X11Forwarding no
# sshd gates Unix-socket forwards behind AllowTcpForwarding too ("no" refuses them, and
# PermitOpen none refuses the local ones), so it is on, with no TCP port it may listen on.
# Only Haskap's own ssh asks for forwards, and only Unix-socket ones.
AllowTcpForwarding yes
PermitListen none
GatewayPorts no
AllowStreamLocalForwarding yes
StreamLocalBindUnlink yes
StreamLocalBindMask 0177
PrintMotd no
"""

_SSH_SOCKET = f"""[Unit]
Description=Haskap's SSH server on the VM's own socket
[Socket]
ListenStream=vsock::{VSOCK_PORT}
Accept=yes
[Install]
WantedBy=sockets.target
"""

_SSH_SERVICE = """[Unit]
Description=Haskap's SSH server (one connection)
[Service]
ExecStart=-/usr/sbin/sshd -i -f /etc/ssh/haskap_sshd_config
StandardInput=socket
# Never on the connection itself (its standard output is the socket): a log line there
# would break the SSH stream. To the journal and the VM's console (console.log on the Mac).
StandardError=journal+console
RuntimeDirectory=sshd
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
"""

_IDLE_SCRIPT = f"""#!/bin/sh
# Powers this VM off when nobody has been logged in for {GUEST_IDLE_MIN} minutes.
f=/run/haskap-idle
if pgrep -u {USER} -f 'sshd' >/dev/null 2>&1; then echo 0 > "$f"; touch /run/haskap-used; exit 0; fi
# Not during its first start (packages installing), which is Haskap's to time out, not this
# check's. (Whether a login was ever seen here says nothing: one can end between two checks.)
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
#   sudo) with Haskap's login key, the host key made here, Debian's packages (PACKAGES), the
#   Mac's top-level folders for that user, an SSH server on the VM's own socket alone (the
#   network one is turned off), and the idle power-off. The SSH server is turned on last, so a
#   guest that answers is one that finished.
def cloud_init(k: dict) -> tuple[str, str]:
    import yaml

    files = [("/etc/ssh/haskap_sshd_config", _SSHD_CONFIG, "0600"),
             ("/etc/systemd/system/haskap-ssh.socket", _SSH_SOCKET, "0644"),
             ("/etc/systemd/system/haskap-ssh@.service", _SSH_SERVICE, "0644"),
             ("/usr/local/sbin/haskap-idle", _IDLE_SCRIPT, "0755"),
             ("/etc/systemd/system/haskap-idle.service", _IDLE_SERVICE, "0644"),
             ("/etc/systemd/system/haskap-idle.timer", _IDLE_TIMER, "0644")]
    doc = {
        "hostname": HOST_ALIAS,
        # Its first start's output on the VM's console too (console.log on the Mac).
        "output": {"all": "| tee -a /var/log/cloud-init-output.log /dev/hvc0"},
        "users": [{"name": USER, "shell": "/bin/bash", "lock_passwd": True,
                   "ssh_authorized_keys": [k["login_pub"]]}],
        "ssh_deletekeys": True,
        "ssh_keys": {"ed25519_private": k["host"], "ed25519_public": k["host_pub"]},
        "package_update": True,
        "packages": list(PACKAGES),
        "write_files": [{"path": p, "content": c, "permissions": mode, "owner": "root:root"}
                        for p, c, mode in files],
        "runcmd": [
            ["install", "-d", "-o", USER, "-g", USER, "-m", "0755", *MAC_ROOTS],
            ["install", "-d", "-o", USER, "-g", USER, "-m", "0700", GUEST_HOME],
            ["loginctl", "enable-linger", USER],
            ["systemctl", "disable", "--now", "ssh.service", "ssh.socket"],
            ["systemctl", "daemon-reload"],
            ["systemctl", "enable", "--now", "haskap-idle.timer"],
            ["systemctl", "enable", "--now", "haskap-ssh.socket"],
        ],
    }
    user = ("#cloud-config\n# Made by Haskap for this Mac's Linux VM.\n"
            + yaml.safe_dump(doc, sort_keys=False, width=1000))
    meta = f"instance-id: {ID}\nlocal-hostname: {HOST_ALIAS}\n"
    return user, meta


# ---------------------------------------------------------------- the VM's process


def _paths() -> dict:
    h, s = home(), socket_dir()
    return {"disk": h / "disk.raw", "efi": h / "efi-vars", "console": h / "console.log",
            "user_data": h / "user-data", "meta_data": h / "meta-data", "pid": h / "vfkit.pid",
            "ssh": s / "ssh.sock", "rest": s / "rest.sock", "log": h / "vfkit.log"}


# Returns: The runner's command for the VM with ``conf`` (memory_mb, cpus): EFI boot, the one
#   disk, a NAT network card (the guest's way to Debian's archive; nothing is forwarded in),
#   entropy, a memory balloon, the console to a log file, the SSH socket, and its own control
#   socket. Nothing of the Mac's is shared with it.
# Errors: MachineError for a path the runner's option syntax cannot carry (a comma).
def argv(binary: Path, conf: dict, *, mac: str, first_boot: bool = False) -> list[str]:
    p = _paths()
    for v in p.values():
        if "," in str(v):
            raise MachineError("The Linux VM's folder has a comma in its path ({path}), which "
                               "its runner cannot take.", path=str(v))
    mode = os.environ.get("HASKAP_VM_VSOCK_MODE") or VSOCK_MODE
    return [str(binary), "--cpus", str(int(conf["cpus"])), "--memory", str(int(conf["memory_mb"])),
            "--bootloader", f"efi,variable-store={p['efi']},create",
            "--device", f"virtio-blk,path={p['disk']}",
            "--device", f"virtio-net,nat,mac={mac}",
            "--device", "virtio-rng",
            "--device", "virtio-balloon",
            "--device", f"virtio-serial,logFilePath={p['console']}",
            "--device", f"virtio-vsock,port={VSOCK_PORT},socketURL={p['ssh']},{mode}",
            *(["--cloud-init", f"{p['user_data']},{p['meta_data']}"] if first_boot else []),
            "--restful-uri", f"unix://{p['rest']}"]


# Returns: What the VM's process file holds ("" when there is none).
def _pid_text() -> str:
    try:
        return _paths()["pid"].read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# Returns: Whether process ``n`` runs and is this VM's runner, by its arguments (its own
#   disk): never another vfkit (Podman's machine, another Haskap's VM) that has its number now,
#   nor one that ended and is not reaped yet by the program that started it.
def _runs(n: int) -> bool:
    if n <= 1:
        return False
    with contextlib.suppress(ChildProcessError, OSError):
        # Reaped first when it is an ended child of this process.
        if os.waitpid(n, os.WNOHANG)[0] == n:
            return False
    disk = os.fsencode(f"virtio-blk,path={_paths()['disk']}")
    return run_control.runs(n, lambda args: disk in args)


# Returns: The runner's process id when the VM is running, else 0.
def pid() -> int:
    n = _pid_text()
    return int(n) if n.isdigit() and _runs(int(n)) else 0


# Forgets the VM's process, when its file still holds ``was``: another program may have started the
# VM again meanwhile, and that one's file and sockets stay.
def _forget(was: str) -> None:
    if was and _pid_text() == was:
        for f in ("pid", "ssh", "rest"):
            with contextlib.suppress(OSError):
                _paths()[f].unlink()


# Makes the VM (nothing is started): the runner installed, the image downloaded and checked,
# the disk written, its keys and first-boot data made.
# Errors: MachineError with the reason.
def create(*, progress=None, opener=urllib.request.urlopen, tool=_tool) -> dict:
    say = progress or (lambda *_a: None)
    why = unavailable()
    if why:
        raise MachineError(f"The Linux VM cannot be set up: {why}.")
    p = _paths()
    say("runner")
    install_runner(opener=opener, tool=tool)
    if half_booted(state()) and not pid():
        # A first boot that was cut short (Haskap quit, a restart of the Mac) never goes on: its disk
        # is made again.
        for f in (p["disk"], p["efi"]):
            with contextlib.suppress(OSError):
                f.unlink()
    if not p["disk"].is_file():
        img = pins()["image"]
        archive = home() / "image.tar.xz"
        say("image")
        download(img["url"], img["sha256"], int(img["size"]), archive, opener=opener,
                 progress=lambda got, total: say("image", got, total))
        say("disk")
        write_disk(archive, p["disk"], member=str(img.get("member") or "disk.raw"))
        archive.unlink()
        user, meta = cloud_init(keys())
        for path, text in ((p["user_data"], user), (p["meta_data"], meta)):
            path.write_text(text, encoding="utf-8")
            os.chmod(path, 0o600)
        mac = "52:54:00:" + ":".join(f"{b:02x}" for b in os.urandom(3))
        _save(created=time.time(), mac=mac, booted=False, ready=False, started_with={},
              image=str(img.get("url") or ""))
    return state()


# Starts the VM when it is not running and waits until it answers over SSH: one that a program
# which ended meanwhile had started is waited for, and one that is going off is ended and started
# again.
# Returns: {"pid", "boot_s"} (boot_s 0.0 when it was running already).
# Errors: MachineError when it was never made, the runner ends at once, or it does not answer.
def start(*, popen=subprocess.Popen, wait=None) -> dict:
    with _lock, HOLDS.starting():
        running, s = pid(), state()
        if running and s.get("stopping") == running:
            stop()
            running = 0
        if running and s.get("answered") == running:
            return {"pid": running, "boot_s": 0.0}
        binary = runner()
        p = _paths()
        if not s.get("created") or binary is None or not p["disk"].is_file():
            raise MachineError("This Mac's Linux VM is not set up yet (Settings, Machines: Set "
                               "up the Linux VM).")
        first = not s.get("booted")
        began = time.monotonic()
        if running:
            proc = Running(running, pid)
        else:
            for f in (p["pid"], p["ssh"], p["rest"]):
                with contextlib.suppress(OSError):
                    f.unlink()
            conf = settings()
            cmd = argv(binary, conf, mac=str(s["mac"]), first_boot=first)
            _save(started_with=size(conf), answered=0, stopping=0)
            with open(p["log"], "ab") as log:
                proc = popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True,
                             env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
            p["pid"].write_text(str(proc.pid), encoding="utf-8")
            # Other runs use it too: ending the run that starts it leaves it.
            run_control.set_apart(ID, proc.pid)
        try:
            (wait or wait_ssh)(FIRST_BOOT_WAIT if first else BOOT_WAIT, proc)
        except MachineError:
            stop()
            raise
        if first:
            # The first-boot data held the guest's host key: not kept once it has booted.
            p["user_data"].write_text("#cloud-config\n{}\n", encoding="utf-8")
        _save(booted=True, answered=proc.pid)
        HOLDS.used()
        return {"pid": proc.pid, "boot_s": round(time.monotonic() - began, 1)}


# A VM's process ``pid`` that another program started, with what start's wait asks of a Popen;
# ``running`` returns the VM's process id now.
class Running:
    def __init__(self, pid: int, running) -> None:
        self.pid, self._running = pid, running

    # Returns: None while it runs, else 0.
    def poll(self) -> int | None:
        return None if self._running() == self.pid else 0


# Waits until the guest answers a command over SSH.
# Errors: MachineError when the runner ended (its last line) or ``seconds`` passed.
def wait_ssh(seconds: float, proc=None) -> None:
    end = time.monotonic() + seconds
    last = ""
    while time.monotonic() < end:
        if proc is not None and proc.poll() is not None:
            tail = ""
            with contextlib.suppress(OSError):
                tail = _paths()["log"].read_text(errors="replace", encoding="utf-8").strip().splitlines()[-1]
            ended = tail[:300] or known_saying(N_("its runner ended"))
            if last:
                raise MachineError("The Linux VM did not start: {why} (its last SSH answer: "
                                   "{last})", why=ended,
                                   last=last if len(last) <= 200 else last[:200])
            raise MachineError("The Linux VM did not start: {why}", why=ended)
        if _paths()["ssh"].exists():
            try:
                r = run("true", timeout=20)
                if r.returncode == 0:
                    return
                last = (r.stderr or "").strip().splitlines()[-1:] or [""]
                last = last[0]
            except MachineError as exc:
                last = kept(exc.say)
        time.sleep(2)
    if last:
        raise MachineError("The Linux VM did not answer in time ({why}).",
                           why=last if len(last) <= 200 else last[:200])
    raise MachineError("The Linux VM did not answer in time.")


def _rest(method: str, path: str, body: dict | None = None, timeout: float = 5.0) -> dict:
    class Conn(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect(str(_paths()["rest"]))

    c = Conn("localhost", timeout=timeout)
    try:
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers={"Content-Type": "application/json"})
        raw = c.getresponse().read()
        return json.loads(raw) if raw.strip().startswith(b"{") else {}
    finally:
        c.close()


# Stops the VM: asks the guest to shut down through the runner, and ends the runner if it has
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
        with contextlib.suppress(OSError, ValueError, http.client.HTTPException):
            _rest("POST", "/vm/state", {"state": "Stop"})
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


# Stops the VM and removes it: its disk, state and keys. The pinned runner stays installed.
def remove() -> str:
    with HOLDS.alone(wait=True) as free:
        if not free:
            raise MachineError("A run is using the Linux VM now; stop it first.")
        stop()
        for d in {socket_dir(), home()}:
            file_lock.rmtree(d, ignore_errors=True)
        for name in ("id_ed25519", "id_ed25519.pub", "host_ed25519", "host_ed25519.pub",
                     "known_hosts"):
            with contextlib.suppress(OSError):
                (secrets_dir() / name).unlink()
    return kept(saying("This Mac's Linux VM was removed, with everything installed in it."))


# ---------------------------------------------------------------- SSH


# Returns: The ssh options every connection to the guest has: over the VM's own socket, this
#   VM's key alone (no agent, no other identity), its pinned host key alone, no configuration
#   file, no agent or X forwarding.
def ssh_options() -> list[str]:
    d = secrets_dir()
    proxy = f"/usr/bin/nc -U {shlex.quote(str(_paths()['ssh']))}"
    opts = {"BatchMode": "yes", "StrictHostKeyChecking": "yes",
            # In double quotes: ssh reads this option as a list of files split at spaces.
            "UserKnownHostsFile": f'"{d / "known_hosts"}"', "GlobalKnownHostsFile": "/dev/null",
            "HostKeyAlias": HOST_ALIAS, "UpdateHostKeys": "no", "IdentitiesOnly": "yes",
            "IdentityAgent": "none", "PasswordAuthentication": "no",
            "KbdInteractiveAuthentication": "no", "ForwardAgent": "no", "ForwardX11": "no",
            "ControlMaster": "no", "ControlPath": "none", "ConnectTimeout": "10",
            "ServerAliveInterval": "5", "ServerAliveCountMax": "3",
            "ExitOnForwardFailure": "yes", "StreamLocalBindMask": "0177",
            "StreamLocalBindUnlink": "yes", "ProxyCommand": proxy}
    out = ["-F", "/dev/null", "-i", str(d / "id_ed25519")]
    for k, v in opts.items():
        out += ["-o", f"{k}={v}"]
    return out


# Returns: The ssh argv for the guest: ``local`` (socket here, socket there) and ``reverse``
#   (socket there, socket here) Unix-socket tunnels, and ``command`` run there (none: -N).
def ssh_argv(command: str | None = None, *, local: tuple[tuple[str, str], ...] = (),
             reverse: tuple[tuple[str, str], ...] = ()) -> list[str]:
    out = [SSH, *ssh_options(), "-l", USER]
    for here, there in local:
        out += ["-L", f"{here}:{there}"]
    for there, here in reverse:
        out += ["-R", f"{there}:{here}"]
    if command is None:
        out.append("-N")
    out += ["--", HOST_ALIAS]
    if command is not None:
        out.append(command)
    return out


# Returns: The environment every program this module starts runs with: a fixed PATH, HOME and
#   locale, nothing else (no credential, no SSH agent).
def subprocess_env() -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "C.UTF-8"}


ssh_env = subprocess_env


# Runs ``command`` in the guest.
# Returns: The CompletedProcess (text unless ``binary``).
# Errors: MachineError when the guest could not be reached.
def run(command: str, *, timeout: float = 120.0, input=None, stdin=None, stdout=None,
        binary: bool = False) -> subprocess.CompletedProcess:
    # (Nothing given: never what this program itself is being given.)
    kw = {"input": input} if input is not None else {"stdin": stdin or subprocess.DEVNULL}
    outs = ({"stdout": stdout, "stderr": subprocess.PIPE} if stdout is not None
            else {"capture_output": True})
    try:
        p = subprocess.run(ssh_argv(command), timeout=timeout, env=subprocess_env(), check=False,
                           text=not binary, **outs, **kw)
    except subprocess.TimeoutExpired:
        raise MachineError("The Linux VM did not answer in time.") from None
    if p.returncode == 255 and not binary:
        from harness.machines import tunnel

        raise MachineError("The Linux VM could not be reached: {why}", why=tunnel.reason(p.stderr))
    return p


# ---------------------------------------------------------------- Haskap's Linux side there


# Returns: What of Haskap's checkout ``root`` is never sent to the guest, as paths relative to
#   it: Haskap's own data, settings and state folders wherever they are inside it (HASKAP_HOME,
#   HASKAP_DATA_HOME: provider keys, sign-ins, runs), the backups a move of them leaves beside
#   them (haskap-data.*), and its top-level dotenv files (credentials.dotenv_files_in, which
#   the run's sandbox masks too). Nothing of the person's is the guest's.
def _private_parts(root: Path) -> set[str]:
    from harness import paths
    from harness.runtime.credentials import dotenv_files_in

    real = Path(os.path.realpath(root))
    out = {p.name for p in dotenv_files_in(real)}
    out |= {n for n in os.listdir(real) if n.startswith("haskap-data")}
    for where in (paths.haskap_home, paths.data_dir, paths.config_dir, paths.state_dir):
        try:
            place = Path(os.path.realpath(where()))
        except Exception:  # noqa: BLE001, S112 - a folder that cannot be named is not in it
            continue
        if place == real:
            raise MachineError("Haskap's own data folder is its checkout itself, so its copy "
                               "cannot be sent to the Linux VM without the person's data.")
        if real in place.parents:
            out.add(place.relative_to(real).as_posix())
    return out


@contextlib.contextmanager
def _source_archive(root: Path):
    import tempfile

    skip = NOT_SOURCE | {".DS_Store"}
    private = _private_parts(root)

    def keep(info: tarfile.TarInfo):
        rel = Path(info.name)
        if set(rel.parts) & skip:
            return None
        rel_s = rel.as_posix().removeprefix("./")
        if any(rel_s == p or rel_s.startswith(p + "/") for p in private):
            return None
        return info

    with tempfile.TemporaryFile() as fh:
        with tarfile.open(fileobj=fh, mode="w:gz", compresslevel=1) as tar:
            tar.add(str(root), arcname=".", filter=keep)
        fh.seek(0)
        yield fh


# Returns: A fingerprint of Haskap's own files here (their names, sizes and change times), so
#   the guest's copy is sent again after an update.
def source_stamp(root: Path) -> str:
    h = hashlib.sha256()
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in NOT_SOURCE)
        for n in sorted(names):
            with contextlib.suppress(OSError):
                st = os.lstat(os.path.join(d, n))
                h.update(f"{os.path.relpath(os.path.join(d, n), root)}\0{st.st_size}\0"
                         f"{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


# Returns: The guest command prefix running Haskap's Linux side there: in its copy of Haskap
#   (the same path as here), its own data folder, never sudo.
def guest_env() -> str:
    from harness.paths import harness_root

    root = shlex.quote(str(harness_root()))
    return (f"cd {root} && HASKAP_HOME={shlex.quote(GUEST_HOME)} HASKAP_LINUX_DESKTOP=1 "
            "PATH=/usr/local/bin:/usr/bin:/bin ")


# Returns: The guest's Python of Haskap's environment there.
def guest_python() -> str:
    from harness.paths import harness_root

    return shlex.quote(str(harness_root() / ".venv" / "bin" / "python"))


# Returns: Whether the guest's copy of Haskap is not the one here (``stamp``: source_stamp's).
def stale(stamp: str | None = None) -> bool:
    from harness.paths import harness_root

    s = state()
    return not s.get("ready") or s.get("source") != (stamp or source_stamp(harness_root()))


# Makes the guest's copy of Haskap the one here (sent as an archive when it differs) and runs
# Haskap's own Linux setup there (its pinned Python environment and tools; no catalog entry),
# as the guest's user without sudo. The VM must be running, and nothing else use it.
# Errors: MachineError with the setup's last lines.
def provision(*, progress=None, runner_=None) -> None:
    from harness.paths import harness_root

    say = progress or (lambda *_a: None)
    call = runner_ or run
    root = harness_root()
    stamp = source_stamp(root)
    if not stale(stamp):
        return
    if not (root / "setup.sh").is_file():
        raise MachineError("This copy of Haskap does not hold its Linux setup (setup.sh), so "
                           "the Linux VM cannot be given Haskap's Linux side.")
    say("source")
    _save(source="")            # what is there is no whole copy until this ends
    q = shlex.quote(str(root))
    # The Python environment made there (.venv) is kept across a new copy of the source.
    unpack = (f"mkdir -p {q} && cd {q} && find . -mindepth 1 -maxdepth 1 ! -name .venv "
              "-exec rm -rf {} + && tar -xzf - && chmod +x setup.sh")
    with _source_archive(root) as fh:
        p = call(unpack, stdin=fh, timeout=900)
    if p.returncode != 0:
        raise MachineError("Haskap could not be copied into the Linux VM: {why}",
                           why=str(p.stderr or "")[-300:])
    say("setup")
    p = call(guest_env() + "./setup.sh --required-only --no-start --no-browser 2>&1 | tail -n 40",
             timeout=SETUP_TIMEOUT)
    check = call(guest_env() + f"{guest_python()} -c 'import harness.entries.broker'", timeout=120)
    if check.returncode != 0:
        tail = "\n".join(str(p.stdout or "").strip().splitlines()[-8:])
        raise MachineError("Haskap's Linux setup did not finish in the VM:\n{tail}", tail=tail)
    _save(source=stamp, ready=True, set_up=time.time())


# Sets the VM up from nothing, or finishes a setup that stopped: made, started, provisioned.
# ``progress(phase, done=0, total=0)`` is told each phase.
# Errors: MachineError with the reason, or while a run uses it.
def set_up(progress=None) -> dict:
    say = progress or (lambda *_a: None)
    HOLDS.watch(IDLE_S, pid, stop)
    with HOLDS.alone(wait=True) as free:
        if not free:
            raise MachineError("A run is using the Linux VM now; stop it first.")
        create(progress=say)
        say("boot")
        start()
        provision(progress=say)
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

        _setting_up = threading.Thread(target=work, daemon=True, name="linux-vm-setup")
        _setting_up.start()


# ---------------------------------------------------------------- use, idle, quit


# Holds the VM for one run: started when it is not running (its copy of Haskap brought up to date
# first, and started again when its memory or cores were changed while it ran: each only while
# nothing else uses it), kept up while any run holds it, and stopped IDLE_S after the last one let go.
# Errors: MachineError when it is not set up, does not start, or still runs a step of the Haskap
#   from before an update.
@contextlib.contextmanager
def use():
    if not state().get("ready"):
        raise MachineError("This Mac's Linux VM is not set up yet (Settings, Machines: Set up "
                           "the Linux VM).")
    HOLDS.watch(IDLE_S, pid, stop)
    with HOLDS.alone(wait=True) as free:
        if free and outgrown(state(), settings()) and pid():
            stop()
        if stale():
            if not free:
                raise MachineError(BEFORE_UPDATE)
            start()
            provision()
    with HOLDS.using():
        start()
        yield


# What a run is told while the VM still runs one that Haskap started before it was updated (the
# guest has one copy of Haskap, which that run is using).
BEFORE_UPDATE = N_("The Linux VM still runs a step that started before Haskap was updated. Try again "
                   "once that step has ended.")


# Looks from now on whether the VM is idle (the app, from its start: a run's program ends with the
# run, and the VM stops IDLE_S after it).
def watch() -> None:
    HOLDS.watch(IDLE_S, pid, stop)


# Stops the VM when the app quits (called as the backend closes), unless a run still uses it: runs go
# on without the app. A setup of the app's own ends with it. Never raises.
def stop_on_quit() -> None:
    if sys.platform != "darwin":
        return
    with contextlib.suppress(Exception):
        if state().get("created"):
            with HOLDS.alone() as free:
                if free:
                    stop(grace=10.0)
                elif setting_up(_setting_up) and not state().get("ready"):
                    _end(10.0)


# Returns: Whether setup thread ``t`` is at work.
def setting_up(t: threading.Thread | None) -> bool:
    return t is not None and t.is_alive()


# ---------------------------------------------------------------- what the page shows


# (Each said in the person's language on the Machines page: status.)
PHASES = {"starting": N_("Starting the setup"), "runner": N_("Downloading the VM's runner"),
          "image": N_("Downloading Debian"), "disk": N_("Writing its disk"),
          "boot": N_("Starting it for the first time (Debian installs its packages)"),
          "source": N_("Copying Haskap into it"),
          "setup": N_("Installing Haskap's Linux tools in it"), "ready": N_("Ready")}


# Returns: The VM as the Machines page shows it: "state" ("unavailable", "absent",
#   "setting-up", "failed", "stopped", "running"), a line in plain words, its settings and
#   their limits on this Mac, the bytes its setup downloads, and the disk space it takes.
def status() -> dict:
    lim = limits()
    out = {"id": ID, "label": tr_known(LABEL), "settings": settings(), "limits": lim,
           "download_bytes": download_bytes(), "idle_s": IDLE_S}
    why = unavailable()
    s = state()
    busy = setting_up(_setting_up)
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
                "detail": tr("Not set up. Entries that need Linux (a virtual display, "
                             "containers, commands checked one by one, the public web) run in it "
                             "once it is.")}
    if running:
        return {**out, "state": "running",
                "detail": tr("Running. It stops by itself {n} minutes after its last step.",
                             n=IDLE_S // 60)}
    return {**out, "state": "stopped",
            "detail": tr("Ready. It starts when a step needs it and stops by itself "
                         "afterwards.")}


# ---------------------------------------------------------------- which entries need it


# Returns: The platform of this computer's Linux VM: Linux on this computer's own processor
#   (linux-arm64 on an Apple silicon Mac, linux-x64 on an x86-64 Windows PC).
def guest_platform() -> str:
    from harness.entries import install

    return "linux-" + install.platform_key().split("-", 1)[-1]


# Returns: Whether this computer's Linux VM (a Mac's, or Windows': harness.machines.windows_vm) can
#   hold entry ``m`` at all: it has a Linux build for the VM's processor, does not require a GPU
#   (the VM has none), and is not one that runs only on a machine the person adds (compute.local
#   false: ARTEX, whose appliance needs a Docker of the machine's own).
def holds(m) -> bool:
    from harness.entries import needs

    return (m is not None and guest_platform() in m.platforms
            and needs.gpu_mode(m) != "required"
            and bool(getattr(getattr(m, "compute", None), "local", True)))


# Returns: Why ``m`` cannot run natively on a Mac for a reason the VM takes away ("" when it
#   runs natively, or is refused for a reason the VM does not help: ``holds``): it runs only on
#   Linux, a sandbox need macOS has no form for, the public web or interception, or the exec
#   check. A clause after the entry's name, its English keeping its saying (language.kept), so
#   refusal's sentence is said in the person's language on the page.
def reason(m) -> str:
    from harness.entries import install

    if not holds(m):
        return ""
    if install.platform_key() not in m.platforms:
        return kept(saying("runs only on Linux"))
    words = {"display": N_("needs a virtual display"),
             "container": N_("needs its Linux container image as its sandbox"),
             "container-engine": N_("starts Linux containers"),
             "container-daemon": N_("builds and runs Linux containers"),
             "service-stack": N_("needs a server stack on Linux container images")}
    for need in getattr(m.sandbox, "needs", ()) or ():
        if need in words:
            return kept(known_saying(words[need]))
    if getattr(getattr(m, "network", None), "web", "none") == "public":
        return kept(saying("reads public web pages itself through Haskap's checks"))
    if (tuple(getattr(getattr(m, "models", None), "intercept", ()) or ())
            or tuple(getattr(getattr(m, "pack", None), "intercept", ()) or ())):
        return kept(saying("has Haskap stand in for model hosts its tools name"))
    if (m.controls.get("risky_commands") == "execve-audit"
            or (m.pack is not None and m.pack.exec_check)):
        return kept(saying("has every command checked before it runs"))
    return ""


# Returns: What a Mac says of an entry that needs the VM for ``why`` (``reason``): "" when the
#   VM is set up (the entry runs there), else that it runs in the VM and how to set it up. Its
#   English, keeping its saying (language.kept), ``why`` (and the VM's own reason) said within
#   it: the page says it in the person's language.
def refusal(name: str, why: str) -> str:
    if state().get("ready"):
        return ""
    cannot = unavailable()
    if cannot:
        return kept(saying("{name} {why}, which on a Mac runs in this Mac's Linux VM, and that VM "
                           "cannot be set up here: {cannot}", name=name, why=_said(why),
                           cannot=_said(cannot)))
    return kept(saying("{name} {why}, which on a Mac runs in this Mac's Linux VM, and that VM is "
                       "not set up yet (Settings, Machines: Set up the Linux VM)", name=name,
                       why=_said(why)))


# Returns: v's saying when it keeps one (a SaidStr: language.kept), else v as it is.
def _said(v):
    say = getattr(v, "say", None)
    return say if isinstance(say, dict) else v
