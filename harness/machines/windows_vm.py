# harness/machines/windows_vm.py
# Purpose: This PC's Linux VM on Windows: a small Debian 13 guest in which Haskap runs the
#   catalog entries that have no Windows build (jcode, Gas City, Rust Anything) or run Linux
#   container images (sandbox.needs "container", "container-engine", "container-daemon",
#   "service-stack": Strix, AI Scientist v3, Penpot), and once it is set up the skill packs
#   whose skills run containers there (``reason``), each with every Linux control, by Haskap's own Linux code there, the run itself staying on Windows
#   (harness.machines.vm_session, as for the Mac's VM: harness.machines.local_vm). Never with
#   administrator rights, on one of two backends:
#   * "wsl": where Windows has WSL 2, a WSL distribution of Haskap's own, imported by
#     `wsl --import` (no administrator) from the pinned Debian root file system
#     (config/toolchains.yaml wsl_rootfs: debuerreotype's Debian 13 "slim" build, by size and
#     sha256), its packages from Debian's archive as of that build's snapshot (apt through
#     snapshot.debian.org at the pinned date, checked by Debian's signatures). The person's own
#     distributions, their default one and their .wslconfig are never used or changed: Haskap
#     names only its own (DISTRO_PREFIX), and stops only it (`wsl --terminate`, never
#     `--shutdown`). Its /etc/wsl.conf, written into the file system before it is imported,
#     mounts none of this PC's drives (automount off) and runs no Windows program (interop
#     off, no Windows PATH); WSLENV is emptied for every wsl.exe Haskap starts, so no variable
#     of Windows reaches it. Its memory is held by its own systemd: every command Haskap runs
#     there is in its user's slice, whose MemoryMax and MemorySwapMax=0 Haskap writes at each
#     start (a drop-in of that slice: the person's .wslconfig, which holds the whole WSL VM's
#     memory, is left as it is);
#   * "qemu": on a PC without WSL 2, the pinned QEMU for Windows (config/toolchains.yaml
#     qemu_windows: Stefan Weil's build, by size, sha256 and the sha512 he publishes; its files
#     taken out of the installer by the pinned 7-Zip in Windows' sandbox, the installer never
#     run) emulating the guest in software (TCG: no hypervisor, no administrator), its disk a
#     qcow2 overlay on the same pinned Debian image as a Linux PC's VM (linux_vm_image), its
#     memory and cores QEMU's -m and -smp. Reached by SSH alone (Windows' own OpenSSH client)
#     on a port of this PC's loopback, by a login key and a host key made for it alone and
#     pinned before its first boot (its first-boot data on a read-only FAT drive QEMU makes from
#     a folder of Haskap's, deleted after); the guest is told to refuse this PC's own address
#     (10.0.2.2), so it reaches the internet for its packages and installs but not this PC.
#   Either way: one unprivileged user (USER) with no sudo; a copy of Haskap's own files (never
#   its data, settings or keys: local_vm._source_archive) and a small Python environment of the
#   pinned wheels its Linux side imports there (GUEST_WHEELS, from requirements.lock with their
#   hashes); a run's places at their Windows paths under GUEST_DRIVES (guest_path), shipped
#   there and back by digest; the run's sockets reached through the link
#   (harness.machines.vm_link), never a network port. It is opt-in: nothing is downloaded or
#   made until the person sets it up (Settings, Machines), it starts only when such an entry
#   runs, and stops IDLE_S after the last one ended and when Haskap quits (the QEMU guest also
#   powers itself off when nobody was logged in for a while, as the Mac's does). Where the backend
#   or a control cannot be set up, the entry is refused with the reason; nothing falls back to
#   something weaker.
# Used by: harness.machines.vm_session (a run there), harness.entries.support (what Windows says
#   of an entry that needs it), harness.ui.machines_routes and harness.machines.cli (set up,
#   stop, remove, settings), harness.ui.server (stopped when Haskap quits),
#   tests/machines/test_windows_vm.py, tests/machines/test_real_windows_vm.py.

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from harness.machines import local_vm, vm_hold
from harness.machines.registry import MachineError
from harness.platform import native
from harness.runtime import file_lock, run_control
from harness.runtime.language import kept, shown
from harness.ui.words import N_, known_saying, saying, tr, tr_known

# (Said in the person's language on the Machines page: status.)
LABEL = N_("This PC's Linux VM")
ID = "win-linux-vm"
# The guest's one unprivileged user (uid 1000), the only one Haskap runs anything as after setup.
USER = "haskap"
UID = 1000
# Haskap's WSL distributions are named this and a short digest of Haskap's data folder, so two
# Haskap installations never share one and no other distribution is ever touched.
DISTRO_PREFIX = "haskap-vm-"
# Where Haskap's copy, its Python environment and its data are in the guest.
GUEST_ROOT = "/home/haskap/haskap"
GUEST_VENV = "/home/haskap/haskap-env"
# The Python version Haskap's own environment has on Linux (setup.sh's PY_VERSION), which uv
# installs in the guest at setup as ./setup.sh has it do on Linux: the entries of that version
# find it there (installs never download one).
GUEST_ENTRY_PYTHON = "3.12"
GUEST_HOME = "/home/haskap/haskap-data"
# The command Haskap runs everything through there (made at setup, root's): as USER, in a scope
# of USER's systemd manager, under the slice the VM's memory limit holds.
ENTER = "/usr/local/lib/haskap/enter"
# A run's places on this PC's drives are at these paths there: C:\Users\x at /hx/c/Users/x.
GUEST_DRIVES = "/hx"
# The link's guest side (its copy of harness/machines/vm_link.py).
GUEST_LINK = f"{GUEST_ROOT}/harness/machines/vm_link.py"
# Stopped this long after its last run ended (seconds).
IDLE_S = 300
# The QEMU guest's disk grows to at most this (a qcow2 overlay takes only what it writes).
DISK_GB = 32
# The wheels Haskap's Linux side there imports (harness.machines.vm_guest, its broker, its
#   installer: test_windows_vm checks the closure), taken from requirements.lock with their hashes.
GUEST_WHEELS = ("annotated-types", "pydantic", "pydantic-core", "pyyaml", "typing-extensions",
                "typing-inspection", "zstandard")
# Debian's packages the guest installs (from the pinned snapshot): the sandbox's tools
# (bubblewrap; nftables and ip for a jail's network), systemd and a user manager (memory limits,
# the container daemon's scope), Python with venv, and what installs use.
PACKAGES = ("bubblewrap", "ca-certificates", "curl", "dbus-user-session", "git", "iproute2",
            "libpam-systemd", "nftables", "procps", "python3", "python3-venv", "systemd",
            "systemd-sysv", "xz-utils", "zstd")
# What the guest needs besides to build Haskap's native library, which it does where Haskap here
# does not carry it for Linux (a checkout: harness.platform.native.carried_for_linux).
COMPILER = ("gcc", "libc6-dev")
FIRST_BOOT_WAIT = 2400.0
BOOT_WAIT = 300.0
SETUP_TIMEOUT = 3600.0
MB = 1024 * 1024

_lock = threading.RLock()
# Who uses it, in every program of Haskap's (harness.machines.vm_hold).
HOLDS = vm_hold.Holds(ID)
_setting_up: threading.Thread | None = None
_qemu_proc: subprocess.Popen | None = None


# ---------------------------------------------------------------- places and state


# Returns: The VM's folder in Haskap's data (its WSL distribution's disk, or QEMU's disk,
#   console log and first-boot data; its downloads; its state).
def home() -> Path:
    from harness.paths import data_dir

    d = data_dir() / "windows-linux-vm"
    d.mkdir(parents=True, exist_ok=True)
    return d


# Returns: The folder of its keys and settings in Haskap's settings.
def secrets_dir() -> Path:
    from harness.paths import config_dir

    d = config_dir() / "windows-linux-vm"
    d.mkdir(parents=True, exist_ok=True)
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
        file_lock.replace(tmp, _state_path())
        return s


# Returns: Haskap's own WSL distribution's name (DISTRO_PREFIX and a digest of its data folder).
def distro() -> str:
    return DISTRO_PREFIX + hashlib.sha256(str(home()).lower().encode()).hexdigest()[:10]


# ---------------------------------------------------------------- memory and cores


# Returns: This PC's memory in MB and its logical cores.
def host_facts() -> dict:
    mem = 8192
    if sys.platform == "win32":
        import ctypes

        class _Status(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ("tp", "ap", "tpf", "apf", "tv", "av", "ax")]

        st = _Status()
        st.len = ctypes.sizeof(_Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            mem = int(st.tp // MB)
    return {"memory_mb": mem, "cores": os.cpu_count() or 2}


# Returns: The memory (MB) and cores the VM may be given on a PC with ``facts``, and their
#   defaults: by default 2 GB (an eighth of the PC's memory when that is less, never under 1 GB)
#   and 2 cores; at most half the memory and all the cores but one.
def limits(facts: dict | None = None) -> dict:
    f = facts or host_facts()
    mem_max = max(1024, f["memory_mb"] // 2)
    cpu_max = max(1, f["cores"] - 1)
    return {"memory_mb": {"min": 1024, "max": mem_max,
                          "default": max(1024, min(2048, f["memory_mb"] // 8))},
            "cpus": {"min": 1, "max": cpu_max, "default": min(2, cpu_max)}}


def _settings_path() -> Path:
    return secrets_dir() / "settings.json"


# Returns: The person's settings (memory_mb, cpus, backend: "auto", "wsl" or "qemu"), each the
#   default when unset or outside this PC's limits.
def settings(facts: dict | None = None) -> dict:
    lim = limits(facts)
    try:
        got = json.loads(file_lock.read_text(_settings_path()))
    except (OSError, ValueError):
        got = {}
    out = {}
    for k in ("memory_mb", "cpus"):
        v = got.get(k) if isinstance(got, dict) else None
        ok = isinstance(v, int) and not isinstance(v, bool) and lim[k]["min"] <= v <= lim[k]["max"]
        out[k] = v if ok else lim[k]["default"]
    b = got.get("backend") if isinstance(got, dict) else None
    out["backend"] = b if b in ("auto", "wsl", "qemu") else "auto"
    return out


# Saves ``values`` (memory_mb, cpus, backend), each checked against this PC's limits; a value of
# None goes back to this PC's default. Applied the next time the VM starts: one running with others
# is started again for the next run once nothing uses it (``use``). Returns: The settings now.
# Errors: MachineError naming the setting refused (nothing is saved then).
def save_settings(values: dict, facts: dict | None = None) -> dict:
    lim = limits(facts)
    cur = settings(facts)
    for k, v in values.items():
        if v is None and k in ("memory_mb", "cpus", "backend"):
            v = "auto" if k == "backend" else lim[k]["default"]
        if k == "backend":
            if v not in ("auto", "wsl", "qemu"):
                raise MachineError("Choose WSL, QEMU or automatic for this PC's Linux VM.")
        elif k in lim:
            if not isinstance(v, int) or isinstance(v, bool) or not (
                    lim[k]["min"] <= v <= lim[k]["max"]):
                if k == "memory_mb":
                    raise MachineError("Memory for this PC's Linux VM must be from {lo} GB to "
                                       "{hi} GB.", lo=str(lim[k]["min"] // 1024),
                                       hi=str(lim[k]["max"] // 1024))
                raise MachineError("Cores for this PC's Linux VM must be from {lo} to {hi}.",
                                   lo=str(lim[k]["min"]), hi=str(lim[k]["max"]))
        else:
            continue
        cur[k] = v
    tmp = _settings_path().with_name("settings.json.new")
    tmp.write_text(json.dumps(cur, indent=1, sort_keys=True), encoding="utf-8")
    file_lock.replace(tmp, _settings_path())
    return cur


# ---------------------------------------------------------------- pins and backends


# Returns: The pins it is made from, resolved for this PC: the WSL root file system, QEMU for
#   Windows and the QEMU guest's disk image.
def pins() -> dict:
    from harness.runtime import toolchains

    return {"rootfs": toolchains.declared_one("wsl_rootfs"),
            "qemu": toolchains.declared_one("qemu_windows"),
            "image": toolchains.declared_one("linux_vm_image")}


# Returns: Why pin ``name`` of pins() cannot be used ("" when it can).
def _pin_problem(name: str) -> str:
    from harness.runtime import toolchains

    d = pins()[name]
    why = toolchains.unavailable(d)
    if why:
        return why
    if not (d.get("url") and d.get("sha256") and d.get("size")):
        return kept(saying("config/toolchains.yaml has no complete pin of the VM's {name}",
                           name=name))
    return ""


# Returns: The environment every Windows program this module starts runs with: the system's
#   folders, the person's profile folders wsl.exe and ssh.exe read, UTF-8 from wsl.exe, and
#   WSLENV empty (no variable of Windows is passed into the guest).
def subprocess_env() -> dict[str, str]:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    env = {"SystemRoot": root, "windir": root, "WSL_UTF8": "1", "WSLENV": "",
           "PATH": os.pathsep.join([str(Path(root) / "System32"),
                                    str(Path(root) / "System32" / "OpenSSH"), root])}
    for k in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH",
              "SystemDrive", "USERNAME", "ProgramData"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


# Returns: Windows' own wsl.exe (System32), whether or not it is there.
def wsl_exe() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wsl.exe"


# Returns: Windows' own OpenSSH client and key maker (System32\OpenSSH).
def ssh_exe(name: str = "ssh") -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / (
        name + ".exe")


# Runs wsl.exe with ``args``. Returns: The CompletedProcess (bytes).
def _wsl(args: list[str], *, input: bytes | None = None, stdin=None, stdout=None,
         timeout: float = 120.0) -> subprocess.CompletedProcess:
    # (Nothing given: never what this program itself is being given.)
    kw = {"input": input} if input is not None else {"stdin": stdin or subprocess.DEVNULL}
    outs = ({"stdout": stdout, "stderr": subprocess.PIPE} if stdout is not None
            else {"capture_output": True})
    return subprocess.run([str(wsl_exe()), *args], timeout=timeout, env=subprocess_env(),
                          check=False, **outs, **kw)


# Returns: Why WSL 2 cannot hold the VM here ("" when it can): no wsl.exe, or a WSL that does
#   not answer `wsl --status` (not installed, or without its WSL 2 kernel), or whose default
#   version is 1 and cannot run version 2 (no virtualization). ``call`` stands in for _wsl.
#   (Without ``call``, the answer is kept for WSL_PROBE_S: the catalog asks it per entry.)
def wsl_problem(call=None) -> str:
    if sys.platform != "win32":
        return kept(saying("WSL is part of Windows"))
    if call is None:
        at, said = _wsl_probe
        if said is not None and time.monotonic() - at < WSL_PROBE_S:
            return said
        if not wsl_exe().is_file():
            return kept(saying("WSL is not installed on this PC"))
        said = _wsl_status(_wsl)
        _wsl_probe[:] = [time.monotonic(), said]
        return said
    return _wsl_status(call)


# How long wsl_problem keeps its answer (seconds), and the answer kept: [when, text or None].
WSL_PROBE_S = 120
_wsl_probe: list = [0.0, None]


# Returns: wsl_problem's answer from `wsl --status` run through ``call``.
def _wsl_status(call) -> str:
    try:
        p = (call or _wsl)(["--status"], timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return kept(saying("WSL did not answer"))
    text = (p.stdout or b"").decode("utf-8", "replace") + (p.stderr or b"").decode(
        "utf-8", "replace")
    if p.returncode != 0:
        return kept(saying("WSL 2 is not ready on this PC: {why}",
                           why=" ".join(text.split())[:200] or f"exit {p.returncode}"))
    if re.search(r"WSL\s*2\s+is\s+not\s+supported|virtualization", text, re.IGNORECASE) and \
            not re.search(r"Default Version:\s*2", text):
        return kept(saying("WSL 2 is not ready on this PC: {why}", why=" ".join(text.split())[:200]))
    return ""


# Returns: Why QEMU cannot hold the VM here ("" when it can): a missing pin, or no OpenSSH
#   client in Windows.
def qemu_problem() -> str:
    for name in ("qemu", "image"):
        why = _pin_problem(name)
        if why:
            return why
    if sys.platform == "win32" and not ssh_exe().is_file():
        return kept(saying("Windows' OpenSSH client is not installed (Settings, System, "
                           "Optional features: OpenSSH Client)"))
    return ""


# Returns: The backend the VM is (or would be) made on: the one it was made on, else the
#   person's choice, else WSL 2 where it works and QEMU otherwise; "" when neither can.
def backend() -> str:
    made = state().get("backend")
    if made in ("wsl", "qemu") and state().get("created"):
        return made
    chosen = settings()["backend"]
    if chosen in ("wsl", "qemu"):
        return chosen
    if not wsl_problem() and not _pin_problem("rootfs"):
        return "wsl"
    if not qemu_problem():
        return "qemu"
    return ""


# Returns: Why the VM cannot be set up on this PC ("" when it can): not Windows, or neither
#   backend (each one's reason). Its English, keeping its saying.
def unavailable() -> str:
    if sys.platform != "win32":
        return kept(saying("this PC's Linux VM on Windows is for Windows"))
    chosen = backend()
    if chosen == "wsl":
        return wsl_problem() or _pin_problem("rootfs")
    if chosen == "qemu":
        return qemu_problem()
    return kept(saying("neither WSL 2 ({wsl}) nor QEMU ({qemu}) can hold it",
                       wsl=wsl_problem() or _pin_problem("rootfs"), qemu=qemu_problem()))


# Returns: The bytes its setup downloads on ``which`` backend (this PC's when not given).
def download_bytes(which: str | None = None) -> int:
    which = which or backend()
    p = pins()
    names = ("rootfs",) if which == "wsl" else ("qemu", "image") if which == "qemu" else ()
    return sum(int(p[n].get("size") or 0) for n in names)


# Downloads pin ``name`` into the VM's downloads folder (kept there only with its pinned size and
# sha256: local_vm.download), unless it is there already and checks out.
# Returns: Its path.
def fetch(name: str, *, opener=urllib.request.urlopen, progress=None) -> Path:
    why = _pin_problem(name)
    if why:
        raise MachineError("This PC's Linux VM cannot be set up: {why}.", why=why)
    d = pins()[name]
    folder = home() / "downloads"
    folder.mkdir(exist_ok=True)
    dest = folder / Path(str(d["url"])).name
    if dest.is_file() and dest.stat().st_size == int(d["size"]) and \
            _sha256(dest) == d["sha256"]:
        return dest
    local_vm.download(str(d["url"]), str(d["sha256"]), int(d["size"]), dest, opener=opener,
                      progress=progress)
    if d.get("sha512"):
        h = hashlib.sha512()
        with open(dest, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != d["sha512"]:
            dest.unlink()
            raise MachineError("refused: {url} does not have its pinned sha512; nothing was kept",
                               url=str(d["url"]))
    return dest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- what the guest is given


# The WSL distribution's /etc/wsl.conf, in its file system before it is imported: none of this
# PC's drives mounted, no Windows program run from it and no Windows PATH, systemd as its init
# (memory limits, the user manager), its one user by default, its own host name.
WSL_CONF = """# Haskap (harness/machines/windows_vm.py): this PC's Linux VM.
[automount]
enabled = false
mountFsTab = false
[interop]
enabled = false
appendWindowsPath = false
[boot]
systemd = true
[user]
default = root
[network]
hostname = haskap-vm
generateHosts = true
generateResolvConf = true
"""

# Runs one command of Haskap's as USER in a scope of USER's systemd manager (in the slice whose
# memory limit is the VM's), with a fixed environment; it waits for the manager after a start.
ENTER_SCRIPT = f"""#!/bin/sh
# Haskap (harness/machines/windows_vm.py): one command in this PC's Linux VM, as {USER}.
[ "$(id -u)" = {UID} ] || {{ echo "only {USER} runs Haskap's commands here" >&2; exit 126; }}
export HOME=/home/{USER} USER={USER} LOGNAME={USER} LANG=C.UTF-8 \\
  XDG_RUNTIME_DIR=/run/user/{UID} PATH=/usr/local/bin:/usr/bin:/bin
unset DBUS_SESSION_BUS_ADDRESS
i=0
while [ ! -S "$XDG_RUNTIME_DIR/bus" ]; do
  i=$((i+1)); [ $i -le 1200 ] || {{
    echo "its user manager did not start ($(systemctl is-active user@{UID}.service 2>&1))" >&2
    exit 125; }}
  sleep 0.1
done
exec systemd-run --user --scope --quiet --collect --slice=haskap.slice -- /bin/sh -c "$1"
"""


# Returns: The drop-in of USER's slice holding everything Haskap runs there to ``memory_mb``
#   (no swap), ``tasks`` processes and, when given, ``cpus`` cores' time (WSL gives a distribution
#   all of the PC's; QEMU's guest has only the cores it was started with).
def slice_limit(memory_mb: int, tasks: int = 8192, cpus: int = 0) -> str:
    cores = f"CPUQuota={int(cpus) * 100}%\n" if cpus else ""
    return ("# Haskap (harness/machines/windows_vm.py): this PC's Linux VM's limit.\n[Slice]\n"
            f"MemoryMax={int(memory_mb)}M\nMemorySwapMax=0\nTasksMax={int(tasks)}\n{cores}")


# The QEMU guest's memory setting as QEMU gives it at each start (-fw_cfg: harness/machines/
#   windows_vm.py qemu_argv), read by BOOT_LIMIT at each boot.
FW_CFG_MEMORY = "opt/haskap/memory_mb"
BOOT_LIMIT = "/usr/local/lib/haskap/slice-limit"
BOOT_UNIT = "/etc/systemd/system/haskap-slice-limit.service"

# The QEMU guest's root script, run by BOOT_UNIT at each boot before USER's manager starts:
#   USER's slice held to the memory setting this start of QEMU gives (a change in Settings
#   applies at the next start, though nothing runs as root there after setup). Without it (an
#   older QEMU command, no fw_cfg in the kernel), the first boot's limit stays.
BOOT_LIMIT_SCRIPT = f"""#!/bin/sh
# Haskap (harness/machines/windows_vm.py): USER's slice held to this VM's memory setting.
set -eu
modprobe qemu_fw_cfg 2>/dev/null || true
f=/sys/firmware/qemu_fw_cfg/by_name/{FW_CFG_MEMORY}/raw
if [ ! -r "$f" ]; then
  echo "haskap: QEMU gave no memory setting; the first boot's limit stays" >&2
  exit 0
fi
mb=$(tr -dc 0-9 < "$f" | head -c 7)
if [ -z "$mb" ] || [ "$mb" -lt 256 ]; then
  echo "haskap: QEMU's memory setting ($mb) is not one; the first boot's limit stays" >&2
  exit 0
fi
systemctl set-property --runtime user-{UID}.slice MemoryMax="${{mb}}M" MemorySwapMax=0
"""

BOOT_UNIT_TEXT = f"""# Haskap (harness/machines/windows_vm.py): this VM's memory setting, at each boot.
[Unit]
Description=Haskap: hold {USER}'s slice to this VM's memory setting
After=systemd-modules-load.service
Before=user@{UID}.service systemd-user-sessions.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart={BOOT_LIMIT}

[Install]
WantedBy=multi-user.target
"""


# Returns: The apt sources of Debian's archive as of ``snapshot`` (snapshot.debian.org, a
#   "YYYYMMDDTHHMMSSZ" date: the pinned root file system's), checked by Debian's keys. (Over
#   plain HTTP, as Debian's own images fetch it: the slim root file system has no CA
#   certificates, and apt checks every list by its signature and every package by the
#   lists' digests either way.)
def apt_sources(snapshot: str) -> str:
    if not re.fullmatch(r"\d{8}T\d{6}Z", snapshot or ""):
        raise MachineError("refused: the VM's pin names no Debian snapshot date")
    keyring = "/usr/share/keyrings/debian-archive-keyring.gpg"
    return (f"Types: deb\nURIs: http://snapshot.debian.org/archive/debian/{snapshot}\n"
            "Suites: trixie trixie-updates\nComponents: main\n"
            f"Signed-By: {keyring}\nCheck-Valid-Until: no\n\n"
            f"Types: deb\nURIs: http://snapshot.debian.org/archive/debian-security/{snapshot}\n"
            "Suites: trixie-security\nComponents: main\n"
            f"Signed-By: {keyring}\nCheck-Valid-Until: no\n")


# Returns: The script (run as the guest's root once, at setup) that makes it what Haskap needs:
#   Debian's PACKAGES (and COMPILER where it is needed) from the pinned snapshot, USER with no password and no sudo, ENTER, the
#   folders of a run's places (GUEST_DRIVES) and Haskap's data, USER's manager kept running
#   (linger) and, on QEMU, this PC's own address refused (``qemu``) and USER's slice held to
#   ``memory_mb``, then at each boot to the setting QEMU gives (BOOT_UNIT; WSL sets it at each
#   start instead: wsl_start).
def first_boot_script(snapshot: str, qemu: bool = False, memory_mb: int = 0) -> str:
    files = {"/etc/apt/sources.list.d/debian.sources": apt_sources(snapshot), ENTER: ENTER_SCRIPT}
    if qemu and memory_mb:
        files[f"/etc/systemd/system/user-{UID}.slice.d/50-haskap.conf"] = slice_limit(memory_mb)
    if qemu:
        files[BOOT_LIMIT] = BOOT_LIMIT_SCRIPT
        files[BOOT_UNIT] = BOOT_UNIT_TEXT
        # Powered off when nobody has been logged in for a while, as the Mac's: a run that goes on
        # after Haskap closed leaves nothing that would stop it.
        files["/usr/local/sbin/haskap-idle"] = local_vm._IDLE_SCRIPT
        files["/etc/systemd/system/haskap-idle.service"] = local_vm._IDLE_SERVICE
        files["/etc/systemd/system/haskap-idle.timer"] = local_vm._IDLE_TIMER
    lines = ["set -eu", "export DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8",
             "rm -f /etc/apt/sources.list",
             # (An install a stop cut short last time is finished first.)
             "dpkg --configure -a"]
    for path, text in files.items():
        lines.append(f"mkdir -p {shlex.quote(str(Path(path).parent.as_posix()))}")
        lines.append(f"cat > {shlex.quote(path)} <<'HASKAP_EOF'\n{text}HASKAP_EOF")
    lines += [f"chmod 0755 {ENTER}",
              "apt-get -o Acquire::Retries=5 update",
              "apt-get -o Acquire::Retries=5 install -y --no-install-recommends "
              + " ".join(PACKAGES if native.carried_for_linux() else PACKAGES + COMPILER),
              f"id -u {USER} >/dev/null 2>&1 || useradd -m -u {UID} -U -s /bin/sh {USER}",
              f"passwd -l {USER} >/dev/null",
              f"install -d -o {USER} -g {USER} -m 0755 {GUEST_DRIVES}",
              f"install -d -o {USER} -g {USER} -m 0700 {GUEST_HOME}",
              f"mkdir -p /var/lib/systemd/linger && touch /var/lib/systemd/linger/{USER}",
              "mkdir -p /etc/systemd/system/user-.slice.d",
              "apt-get clean", "rm -rf /var/lib/apt/lists/*"]
    if qemu:
        lines += ["mkdir -p /etc/nftables.d",
                  ("cat > /etc/nftables.conf <<'HASKAP_EOF'\n#!/usr/sbin/nft -f\n"
                   "# Haskap: this PC's own address (QEMU's 10.0.2.2) is refused: nothing\n"
                   "# here opens a connection to it (the replies of Haskap's SSH, which QEMU\n"
                   "# brings in from that address, go out).\nflush ruleset\n"
                   "table inet haskap {\n chain out {\n  type filter hook output priority 0;\n"
                   "  ct state established,related accept\n"
                   "  ip daddr 10.0.2.2 reject\n }\n}\nHASKAP_EOF"),
                  # (In force now, not only from the next boot: setup goes on in this one.)
                  "systemctl enable nftables.service", "systemctl restart nftables.service",
                  # USER's slice held to the memory setting at each boot, this one too.
                  f"chmod 0755 {BOOT_LIMIT}", "systemctl daemon-reload",
                  "systemctl enable haskap-slice-limit.service",
                  "systemctl start haskap-slice-limit.service",
                  # USER's manager running from now on (its login over SSH needs it), started
                  # again: Haskap's SSH probes during this boot started it before its bus
                  # (dbus-user-session) was installed, and it would run on without one.
                  f"loginctl enable-linger {USER}", f"systemctl restart user@{UID}.service",
                  # (Last: a slow first boot is never taken for an idle one.)
                  "chmod 0755 /usr/local/sbin/haskap-idle",
                  "systemctl enable --now haskap-idle.timer"]
    return "\n".join(lines) + "\n"


# Returns: ``src`` (the pinned root file system, gzipped tar) written to ``dst`` with WSL_CONF as
#   its /etc/wsl.conf, every other member as it is.
def bake_rootfs(src: Path, dst: Path) -> None:
    conf = WSL_CONF.encode()
    with tarfile.open(src, "r|gz") as a, gzip.open(dst, "wb", compresslevel=1) as raw, \
            tarfile.open(fileobj=raw, mode="w|", format=tarfile.PAX_FORMAT) as b:
        for m in a:
            if m.name.lstrip("./") == "etc/wsl.conf":
                continue
            b.addfile(m, a.extractfile(m) if m.isreg() else None)
        info = tarfile.TarInfo("etc/wsl.conf")
        info.size, info.mode, info.mtime = len(conf), 0o644, int(time.time())
        b.addfile(info, io.BytesIO(conf))


# ---------------------------------------------------------------- the guest's paths


# Returns: Where ``p`` (a path on this PC) is in the guest: C:\a\b at /hx/c/a/b; a path with no
#   drive (one the guest gave, read back on Windows as \home\...) as the guest's /home/...; any
#   other text as it is. ``drives``: the guest's folder of this PC's drives (a saved machine's:
#   harness.machines.machine_guest).
def guest_path(p, drives: str = GUEST_DRIVES) -> str:
    s = str(p)
    m = re.fullmatch(r"([A-Za-z]):(?:[\\/](.*))?", s, re.DOTALL)
    if m:
        rest = (m.group(2) or "").replace("\\", "/").strip("/")
        return f"{drives}/{m.group(1).lower()}" + (f"/{rest}" if rest else "")
    if s.startswith("\\") and not s.startswith("\\\\"):
        return s.replace("\\", "/")
    return s


# Returns: The path on this PC of guest path ``s`` (guest_path's inverse): /hx/c/a/b is C:\a\b;
#   any other text as it is. ``drives`` as for guest_path.
def host_path(s: str, drives: str = GUEST_DRIVES) -> str:
    m = re.fullmatch(rf"{re.escape(drives)}/([a-z])(/.*)?", str(s), re.DOTALL)
    if not m:
        return str(s)
    rest = (m.group(2) or "").strip("/").replace("/", "\\")
    return f"{m.group(1).upper()}:\\{rest}"


# Returns: ``value`` with every text in it that is an absolute path of this PC (C:\... or a
#   drive-less \...) given as the guest's (guest_path), through lists, tuples and dicts.
#   ``drives`` as for guest_path.
def guest_data(value, drives: str = GUEST_DRIVES):
    if isinstance(value, str):
        return (guest_path(value, drives) if re.match(r"[A-Za-z]:[\\/]|\\(?!\\)", value)
                else value)
    if isinstance(value, Path):
        return guest_path(value, drives)
    if isinstance(value, dict):
        return {k: guest_data(v, drives) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(guest_data(v, drives) for v in value) if isinstance(value, tuple) \
            else [guest_data(v, drives) for v in value]
    return value


# ---------------------------------------------------------------- commands in the guest


# Returns: The argv running shell command ``command`` in the guest as USER through ENTER:
#   wsl.exe on Haskap's own distribution, or Windows' ssh client on the QEMU guest. With
#   ``root``, as the guest's root with /bin/sh (setup only, WSL only).
def command_argv(command: str, *, root: bool = False) -> list[str]:
    if backend() == "qemu":
        if root:
            raise MachineError("refused: nothing runs as root in the QEMU guest after its setup")
        return [*ssh_argv_base(), f"{ENTER} {shlex.quote(command)}"]
    if root:
        return [str(wsl_exe()), "-d", distro(), "-u", "root", "--cd", "/", "--exec",
                "/bin/sh", "-c", command]
    return [str(wsl_exe()), "-d", distro(), "-u", USER, "--cd", "/", "--exec", ENTER, command]


# Runs ``command`` in the guest.
# Returns: The CompletedProcess (text unless ``binary``).
# Errors: MachineError when the guest could not be reached or did not answer in time.
def run(command: str, *, timeout: float = 120.0, input=None, stdin=None, stdout=None,
        binary: bool = False, root: bool = False) -> subprocess.CompletedProcess:
    # (Nothing given: never what this program itself is being given.)
    kw = {"input": input} if input is not None else {"stdin": stdin or subprocess.DEVNULL}
    outs = ({"stdout": stdout, "stderr": subprocess.PIPE} if stdout is not None
            else {"capture_output": True})
    try:
        p = subprocess.run(command_argv(command, root=root), timeout=timeout,
                           env=subprocess_env(), check=False, text=not binary,
                           encoding=None if binary else "utf-8",
                           errors=None if binary else "replace", **outs, **kw)
    except subprocess.TimeoutExpired:
        raise MachineError("This PC's Linux VM did not answer in time.") from None
    except OSError as exc:
        raise MachineError("This PC's Linux VM could not be reached: {why}",
                           why=str(exc)) from None
    return p


# Returns: The argv of one session in the guest (harness.machines.vm_link): ``command`` run there
#   with its standard input and output here, each (here, there) of ``local`` a Unix socket here
#   joined to one there, each (there, here) of ``reverse`` one there joined to one here. (The
#   name and arguments are the Mac's VM's, whose sessions are SSH's own.)
def ssh_argv(command: str | None = None, *, local: tuple[tuple[str, str], ...] = (),
             reverse: tuple[tuple[str, str], ...] = ()) -> list[str]:
    from harness.machines import vm_link

    spec = {"command": command or "true", "local": [list(x) for x in local],
            "reverse": [list(x) for x in reverse]}
    return [_python(), "-I", str(Path(vm_link.__file__).resolve()), "client",
            json.dumps(spec), "--", *command_argv(f"exec python3 -I {GUEST_LINK} serve")]


# Returns: This PC's Python for the link's side here (the interpreter Haskap runs on).
def _python() -> str:
    return getattr(sys, "_base_executable", "") or sys.executable


# Returns: The guest command prefix running Haskap's Linux side there: in its copy of Haskap,
#   its own data folder, never sudo.
def guest_env() -> str:
    return (f"cd {GUEST_ROOT} && HASKAP_HOME={GUEST_HOME} HASKAP_LINUX_DESKTOP=1 "
            "PATH=/usr/local/bin:/usr/bin:/bin ")


# Returns: The guest's Python of Haskap's environment there.
def guest_python() -> str:
    return f"{GUEST_VENV}/bin/python"


# Returns: The command that builds, in a guest whose Haskap ``python`` runs (after ``env``, its
#   command prefix), the native library it cannot start without: at once where its copy of Haskap
#   brought it, else with the pinned Rust and the guest's C compiler, saying what is lacking.
def guest_library(env: str, python: str) -> str:
    return f"{env}{shlex.quote(python)} -m harness.platform.native_build needed 2>&1"


# Returns: The lines of requirements.lock (``lock``'s text) for GUEST_WHEELS, each with its
#   hashes, for pip's --require-hashes.
# Errors: MachineError when one of them is not in it.
def guest_requirements(lock: str) -> str:
    blocks, cur = {}, []
    for line in lock.splitlines():
        if line and not line[0].isspace() and not line.startswith("#"):
            cur = [line]
            name = re.split(r"[=<>; \\]", line, maxsplit=1)[0].lower().replace("_", "-")
            blocks[name] = cur
        elif line.startswith((" ", "\t")) and cur and "--hash=" in line:
            cur.append(line)
    out = []
    for name in GUEST_WHEELS:
        if name not in blocks or len(blocks[name]) < 2:
            raise MachineError("refused: requirements.lock pins no {name} with its hashes",
                               name=name)
        lines = [blocks[name][0].rstrip(" \\")] + [x.strip().rstrip(" \\")
                                                   for x in blocks[name][1:]]
        out.append(" \\\n    ".join(lines))
    return "\n".join(out) + "\n"


# Returns: Whether the guest's copy of Haskap is not the one here (``stamp``: source_stamp's).
def stale(stamp: str | None = None) -> bool:
    from harness.paths import harness_root

    s = state()
    return (not s.get("ready")
            or s.get("source") != (stamp or local_vm.source_stamp(harness_root())))


# Makes the guest's copy of Haskap the one here (sent as an archive when it differs) and its
# small Python environment (GUEST_WHEELS, pinned by hash), its native library (guest_library), and the pinned uv that installs
# entries there with the Python GUEST_ENTRY_PYTHON. The VM must be running, and nothing else use it.
# Errors: MachineError with what failed.
def provision(*, progress=None, runner_=None) -> None:
    from harness.paths import harness_root

    say = progress or (lambda *_a: None)
    call = runner_ or run
    root = harness_root()
    stamp = local_vm.source_stamp(root)
    if not stale(stamp):
        return
    say("source")
    _save(source="")            # what is there is no whole copy until this ends
    q = shlex.quote(GUEST_ROOT)
    unpack = (f"mkdir -p {q} && cd {q} && find . -mindepth 1 -maxdepth 1 -exec rm -rf {{}} + "
              "&& tar -xzf -")
    with local_vm._source_archive(root) as fh:
        p = call(unpack, stdin=fh, timeout=900)
    if p.returncode != 0:
        raise MachineError("Haskap could not be copied into this PC's Linux VM: {why}",
                           why=str(p.stderr or "")[-300:])
    say("setup")
    reqs = guest_requirements((root / "requirements.lock").read_text(encoding="utf-8"))
    venv = shlex.quote(GUEST_VENV)
    p = call(f"[ -x {venv}/bin/python ] || python3 -m venv {venv}; cat > {venv}/wheels.txt && "
             f"{venv}/bin/python -m pip install --quiet --disable-pip-version-check "
             f"--no-deps --require-hashes --only-binary :all: -r {venv}/wheels.txt 2>&1 "
             "| tail -n 20", input=reqs, timeout=SETUP_TIMEOUT)
    check = call(guest_library(guest_env(), guest_python()), timeout=SETUP_TIMEOUT)
    if check.returncode == 0:
        check = call(guest_env() + f"{guest_python()} -c 'import harness.machines.vm_guest, "
                     "harness.entries.broker' 2>&1", timeout=300)
    if check.returncode != 0:
        tail = "\n".join((str(p.stdout or "") + str(check.stdout or "")).strip()
                         .splitlines()[-8:])
        raise MachineError("Haskap's Linux side did not finish in this PC's Linux VM:\n{tail}",
                           tail=tail)
    # The pinned uv, which installs entries' Python environments there (checked by its sha256,
    # as ./setup.sh does on Linux), then by it Python GUEST_ENTRY_PYTHON (fails when either
    # is not in place).
    then_python = ("from harness.runtime import toolchains; import subprocess, sys; "
                   "uv = toolchains.pinned_uv(); sys.exit(1 if uv is None else subprocess.call("
                   f"[str(uv), \"python\", \"install\", \"{GUEST_ENTRY_PYTHON}\"]))")
    uv = call(guest_env() + f"{guest_python()} -c 'from harness.runtime.toolchain_install "
              "import install_uv; print(install_uv())' 2>&1 | tail -n 8; "
              + guest_env() + f"{guest_python()} -c '{then_python}' 2>&1",
              timeout=SETUP_TIMEOUT)
    if uv.returncode != 0:
        raise MachineError("Haskap's Linux side did not finish in this PC's Linux VM:\n{tail}",
                           tail=str(uv.stdout or "").strip()[-600:])
    _save(source=stamp, ready=True, set_up=time.time())


# ---------------------------------------------------------------- WSL


# Returns: Whether Haskap's distribution is listed by WSL (``running``: and running now).
def wsl_listed(running: bool = False) -> bool:
    try:
        p = _wsl(["--list", "--quiet", *(["--running"] if running else [])], timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    names = (p.stdout or b"").decode("utf-8", "replace").replace("\0", "").split()
    return distro() in names


# Imports Haskap's distribution from the pinned root file system (WSL_CONF baked in), then runs
# its first-boot script as its root and starts it again with systemd as its init.
# Errors: MachineError with WSL's or the script's reason.
def wsl_create(*, progress=None, opener=urllib.request.urlopen) -> None:
    say = progress or (lambda *_a: None)
    if not wsl_listed():
        say("image")
        src = fetch("rootfs", opener=opener,
                    progress=lambda done, total: say("image", done, total))
        say("disk")
        where = home() / "wsl"
        where.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=home()) as tmp:
            baked = Path(tmp) / "rootfs.tar.gz"
            bake_rootfs(src, baked)
            p = _wsl(["--import", distro(), str(where), str(baked), "--version", "2"],
                     timeout=900)
        if p.returncode != 0:
            raise MachineError("WSL could not import this PC's Linux VM: {why}",
                               why=_said_by_wsl(p))
        _save(backend="wsl", created=time.time(), first_boot=False, ready=False)
    if not state().get("first_boot"):
        say("boot")
        snap = str(pins()["rootfs"].get("snapshot") or "")
        p = run(first_boot_script(snap), root=True, timeout=FIRST_BOOT_WAIT)
        if p.returncode != 0:
            raise MachineError("This PC's Linux VM's first start failed: {why}",
                               why=(str(p.stdout or "") + str(p.stderr or ""))[-1500:])
        _wsl(["--terminate", distro()], timeout=120)
        _save(first_boot=True)


# Returns: What wsl.exe said, on one line.
def _said_by_wsl(p: subprocess.CompletedProcess) -> str:
    text = (p.stdout or b"") + (p.stderr or b"")
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return " ".join(text.replace("\0", "").split())[:300] or f"exit {p.returncode}"


# Starts Haskap's distribution (its systemd as init), writes its limits (the person's memory and
# cores) into USER's slice and waits for USER's manager. One that runs keeps the limits it was
# started with: another run may be using them. Errors: MachineError.
def wsl_start() -> None:
    conf, s = settings(), state()
    if local_vm.outgrown(s, conf) and wsl_listed(running=True):
        conf.update(s["started_with"])
    limit = slice_limit(conf["memory_mb"], cpus=conf["cpus"])
    drop = f"/etc/systemd/system/user-{UID}.slice.d/50-haskap.conf"
    script = (f"mkdir -p /etc/systemd/system/user-{UID}.slice.d && cat > {drop} <<'HASKAP_EOF'\n"
              f"{limit}HASKAP_EOF\n"
              "i=0; until systemctl is-system-running --quiet 2>/dev/null || "
              "[ \"$(systemctl is-system-running 2>/dev/null)\" = degraded ]; do "
              "i=$((i+1)); [ $i -le 600 ] || break; sleep 0.2; done\n"
              f"systemctl daemon-reload && systemctl start user@{UID}.service && "
              f"systemctl show -p MemoryMax --value user-{UID}.slice\n")
    _save(started_with=local_vm.size(conf))
    p = run(script, root=True, timeout=BOOT_WAIT)
    want = str(int(conf["memory_mb"]) * MB)
    if p.returncode != 0 or (p.stdout or "").strip().splitlines()[-1:] != [want]:
        raise MachineError("This PC's Linux VM's memory limit could not be set: {why}",
                           why=(str(p.stdout or "") + str(p.stderr or "")).strip()[-300:])
    p = run("true", timeout=BOOT_WAIT)
    if p.returncode != 0:
        raise MachineError("This PC's Linux VM did not start: {why}",
                           why=str(p.stderr or "").strip()[-300:])
    _save(started=time.time())


# ---------------------------------------------------------------- QEMU


# The files of the QEMU installer Haskap uses (7-Zip's wildcards; the rest is never written).
QEMU_FILES = ("qemu-system-x86_64.exe", "qemu-img.exe", "*.dll", "share\\bios-256k.bin",
              "share\\kvmvapic.bin", "share\\linuxboot_dma.bin", "share\\vgabios-bochs-display.bin",
              "share\\efi-virtio.rom")


def _qemu_dir() -> Path:
    return home() / "qemu" / str(pins()["qemu"].get("sha256") or "none")


# Returns: The pinned qemu-system-x86_64.exe, its files taken out of the pinned installer by the
#   pinned 7-Zip in Windows' sandbox (the installer never run), the installer then deleted.
# Errors: MachineError when it cannot be had.
def install_qemu(*, opener=urllib.request.urlopen, progress=None) -> Path:
    exe = _qemu_dir() / "qemu-system-x86_64.exe"
    if exe.is_file():
        return exe
    from harness.runtime import toolchain_install

    got = fetch("qemu", opener=opener, progress=progress)
    seven = toolchain_install.install_seven_zip()
    with tempfile.TemporaryDirectory(dir=home()) as tmp:
        given, out = Path(tmp) / "given", Path(tmp) / "out"
        given.mkdir()
        out.mkdir()
        packed = given / "installer.exe"
        shutil.copyfile(got, packed)
        toolchain_install.run_confined(
            [str(seven), "x", "-y", "-bd", "-snl-", "-r-", f"-o{out}", str(packed),
             *QEMU_FILES], [out], [given], "unpacking QEMU")
        if not (out / "qemu-system-x86_64.exe").is_file():
            raise MachineError("refused: the pinned QEMU installer holds no qemu-system-x86_64")
        _qemu_dir().parent.mkdir(parents=True, exist_ok=True)
        # (Copies, never the sandbox's own files: those carry the low integrity label.)
        shutil.copytree(out, _qemu_dir())
    with contextlib.suppress(OSError):
        got.unlink()
    return exe


def _qpaths() -> dict:
    h = home() / "qemu-vm"
    h.mkdir(exist_ok=True)
    return {"disk": h / "disk.qcow2", "base": h / "base.qcow2", "seed": h / "seed",
            "console": h / "console.log", "pid": h / "qemu.pid"}


# Makes this VM's own keys when missing (its login key and the guest's host key, ed25519, in its
# settings folder) with Windows' ssh-keygen, and pins the host key under the VM's name.
# Returns: {"login": path, "login_pub", "host": its private key's text, "host_pub"}.
def keys() -> dict:
    d = secrets_dir()
    for name, comment in (("id_ed25519", "haskap-win-vm-login"),
                          ("host_ed25519", "haskap-win-vm-host")):
        if not (d / name).exists():
            p = subprocess.run([str(ssh_exe("ssh-keygen")), "-q", "-t", "ed25519", "-N", "",
                                "-C", comment, "-f", str(d / name)], capture_output=True,
                               text=True, timeout=60, check=False, env=subprocess_env())
            if p.returncode != 0:
                raise MachineError("A key for this PC's Linux VM could not be made: {why}",
                                   why=(p.stderr or "").strip()[:200])
    host_pub = (d / "host_ed25519.pub").read_text(encoding="utf-8").strip()
    (d / "known_hosts").write_text(f"haskap-win-vm {' '.join(host_pub.split()[:2])}\n",
                                   encoding="utf-8")
    return {"login": d / "id_ed25519",
            "login_pub": (d / "id_ed25519.pub").read_text(encoding="utf-8").strip(),
            "host": (d / "host_ed25519").read_text(encoding="utf-8"), "host_pub": host_pub}


# Returns: The ssh command (no remote command yet) reaching the QEMU guest as USER: its own key
#   alone, its pinned host key alone, no configuration file, agent or forwarding.
def ssh_argv_base() -> list[str]:
    d = secrets_dir()
    port = int(state().get("port") or 0)
    return [str(ssh_exe()), "-F", "none", "-T", "-p", str(port), "-i", str(d / "id_ed25519"),
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={d / 'known_hosts'}",
            "-o", "HostKeyAlias=haskap-win-vm", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
            "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=20",
            "-o", "ServerAliveInterval=15", f"{USER}@127.0.0.1"]


# Returns: (user-data, meta-data) of the QEMU guest's first boot: USER with Haskap's login key
#   alone (no password, no sudo), the host key made here, sshd for USER alone with no forwarding,
#   and the first-boot script (packages from the pinned snapshot, ENTER, this PC's address
#   refused).
def cloud_init(k: dict) -> tuple[str, str]:
    import yaml

    snap = str(pins()["rootfs"].get("snapshot") or pins()["image"].get("snapshot") or "")
    sshd = (f"# Haskap: this PC's Linux VM.\nPermitRootLogin no\nAllowUsers {USER}\n"
            "PasswordAuthentication no\nKbdInteractiveAuthentication no\n"
            "PubkeyAuthentication yes\nAllowAgentForwarding no\nAllowTcpForwarding no\n"
            "AllowStreamLocalForwarding no\nX11Forwarding no\nPermitTunnel no\nPrintMotd no\n")
    doc = {
        "hostname": "haskap-vm",
        "users": [{"name": USER, "uid": UID, "shell": "/bin/sh", "lock_passwd": True,
                   "ssh_authorized_keys": [k["login_pub"]]}],
        "disable_root": True, "ssh_pwauth": False, "ssh_deletekeys": True,
        "ssh_genkeytypes": [],
        "ssh_keys": {"ed25519_private": k["host"], "ed25519_public": k["host_pub"]},
        "write_files": [{"path": "/etc/ssh/sshd_config.d/40-haskap.conf", "content": sshd,
                         "permissions": "0644", "owner": "root:root"},
                        {"path": "/var/lib/haskap/first-boot.sh",
                         "content": first_boot_script(snap, qemu=True,
                                                      memory_mb=settings()["memory_mb"]),
                         "permissions": "0700", "owner": "root:root"}],
        "runcmd": [["sh", "/var/lib/haskap/first-boot.sh"],
                   ["sh", "-c", "sshd -t && systemctl try-reload-or-restart ssh"],
                   ["touch", "/var/lib/haskap-ready"]],
    }
    user = ("#cloud-config\n# Made by Haskap for this PC's Linux VM.\n"
            + yaml.safe_dump(doc, sort_keys=False, width=1000))
    return user, f"instance-id: {ID}\nlocal-hostname: haskap-vm\n"


# The QEMU guest's translated-code cache (MB), counted against this PC's memory with the guest's.
TCG_CACHE_MB = 128


# Returns: QEMU's command for the guest with ``conf`` (memory_mb, cpus) and SSH on loopback
#   ``port``: software emulation (TCG, its code cache TCG_CACHE_MB), no default devices or
#   configuration file, its one disk
#   (and on the first boot the first-boot data, a read-only FAT drive labelled "cidata"), a
#   user-mode network whose only way in is SSH on that loopback port, entropy, the console to a
#   log file. Nothing of this PC's is shared with it.
# Errors: MachineError for a path QEMU's option syntax would read otherwise (a comma).
def qemu_argv(qemu: str, conf: dict, *, port: int, first_boot: bool = False) -> list[str]:
    p = _qpaths()
    for v in p.values():
        if "," in str(v):
            raise MachineError("This PC's Linux VM's folder has a comma in its path ({path}), "
                               "which QEMU cannot take.", path=str(v))
    return [qemu, "-name", "haskap-vm", "-nodefaults", "-no-user-config",
            # (TCG's code cache held to 128 MB: QEMU's own default is 1 GB of this PC's
            # memory, on top of the guest's.)
            "-machine", "q35", "-accel", f"tcg,tb-size={TCG_CACHE_MB}", "-cpu", "max",
            "-m", str(int(conf["memory_mb"])), "-smp", str(int(conf["cpus"])),
            "-L", str(Path(qemu).parent / "share"),
            "-device", "bochs-display", "-display", "none",
            "-serial", f"file:{p['console']}", "-no-reboot",
            "-drive", f"file={p['disk']},if=virtio,format=qcow2,discard=unmap",
            *(["-drive", (f"if=virtio,format=raw,readonly=on,file.driver=vvfat,"
                          f"file.dir={p['seed']},file.label=cidata")] if first_boot else []),
            "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{int(port)}-:22",
            "-device", "virtio-net-pci,netdev=n0,romfile=",
            "-device", "virtio-rng-pci",
            # Its memory setting, read by the guest at each boot (BOOT_LIMIT_SCRIPT).
            "-fw_cfg", f"name={FW_CFG_MEMORY},string={int(conf['memory_mb'])}"]


# Returns: A free port of this PC's loopback.
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# Makes the QEMU guest: QEMU and the pinned image downloaded and checked, its overlay disk,
# its keys and first-boot data, then its first boot (Debian's packages installed) waited for.
# Errors: MachineError.
def qemu_create(*, progress=None, opener=urllib.request.urlopen) -> None:
    say = progress or (lambda *_a: None)
    p, s = _qpaths(), state()
    if local_vm.half_booted({**s, "booted": s.get("first_boot")}) and not qemu_pid():
        # A first boot that was cut short (Haskap ended, a restart of this PC) never goes on: its disk
        # is made again.
        with contextlib.suppress(OSError):
            p["disk"].unlink()
    if not p["disk"].is_file():
        say("runner")
        exe = install_qemu(opener=opener, progress=lambda d, t: say("runner", d, t))
        say("image")
        if not p["base"].is_file():
            file_lock.replace(fetch("image", opener=opener,
                                    progress=lambda d, t: say("image", d, t)), p["base"])
        say("disk")
        made = subprocess.run([str(exe.with_name("qemu-img.exe")), "create", "-q", "-f", "qcow2",
                               "-F", "qcow2", "-b", str(p["base"]), str(p["disk"]),
                               f"{DISK_GB}G"], capture_output=True, text=True, timeout=120,
                              check=False, env=subprocess_env())
        if made.returncode != 0:
            raise MachineError("This PC's Linux VM's disk could not be made: {why}",
                               why=(made.stderr or "").strip()[-300:])
        _save(backend="qemu", created=time.time(), first_boot=False, ready=False,
              started_with={})
    if not state().get("first_boot"):
        if not qemu_pid():       # (else a setup that ended in its first boot: waited for again)
            user, meta = cloud_init(keys())
            file_lock.rmtree(p["seed"], ignore_errors=True)
            p["seed"].mkdir()
            (p["seed"] / "user-data").write_text(user, encoding="utf-8", newline="\n")
            (p["seed"] / "meta-data").write_text(meta, encoding="utf-8", newline="\n")
        say("boot")
        try:
            qemu_start(first_boot=True)
            _wait_ssh(FIRST_BOOT_WAIT, ready_file=True)
        finally:
            file_lock.rmtree(p["seed"], ignore_errors=True)
        _save(first_boot=True, answered=qemu_pid())


# Starts QEMU when it is not running and (but on the first boot) waits until the guest answers: one
# that a program which ended meanwhile had started is waited for, and one that is being stopped is
# ended and started again. Errors: MachineError when it does not come up.
def qemu_start(*, first_boot: bool = False, popen=subprocess.Popen) -> None:
    global _qemu_proc
    n, s = qemu_pid(), state()
    if n and s.get("stopping") == n:
        stop()
        n = 0
    if n:
        if not first_boot and s.get("answered") != n:
            _answers()
        return
    exe = _qemu_dir() / "qemu-system-x86_64.exe"
    if not exe.is_file():
        raise MachineError("This PC's Linux VM's QEMU is not installed; set the VM up again.")
    port, conf = _free_port(), settings()
    with contextlib.suppress(OSError):
        _qpaths()["pid"].unlink()
    _save(port=port, started_with=local_vm.size(conf), answered=0, stopping=0)
    # (QEMU keeps its own copy of the log's handle; this side's closes once it started.)
    with open(_qpaths()["console"].with_name("qemu.log"), "ab") as log:
        _qemu_proc = popen(qemu_argv(str(exe), conf, port=port, first_boot=first_boot),
                           stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                           env=subprocess_env(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    _qpaths()["pid"].write_text(str(_qemu_proc.pid), encoding="utf-8")
    # Other runs use it too: ending the run that starts it leaves it.
    run_control.set_apart(ID, _qemu_proc.pid)
    if not first_boot:
        _answers()


# Waits until the QEMU guest answers, and records that it did; one that does not is stopped.
# Errors: MachineError when it does not.
def _answers() -> None:
    try:
        _wait_ssh(BOOT_WAIT)
    except MachineError:
        stop()
        raise
    _save(answered=qemu_pid())


# Waits until the guest answers over SSH (``ready_file``: and its first boot finished).
# Errors: MachineError when QEMU ended or the time ran out.
def _wait_ssh(seconds: float, *, ready_file: bool = False) -> None:
    deadline = time.monotonic() + seconds
    probe = "test -e /var/lib/haskap-ready" if ready_file else "true"
    while time.monotonic() < deadline:
        if not qemu_pid():
            raise MachineError("This PC's Linux VM stopped as it started (its console log is "
                               "{log}).", log=str(_qpaths()["console"]))
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            p = subprocess.run([*ssh_argv_base(), probe], capture_output=True, timeout=60,
                               stdin=subprocess.DEVNULL,
                               check=False, env=subprocess_env())
            if p.returncode == 0:
                return
        time.sleep(3)
    raise MachineError("This PC's Linux VM did not start in time (its console log is {log}).",
                       log=str(_qpaths()["console"]))


# Returns: What the QEMU guest's process file holds ("" when there is none).
def _pid_text() -> str:
    try:
        return file_lock.read_text(_qpaths()["pid"]).strip()
    except OSError:
        return ""


# Returns: Whether process ``n`` runs and is QEMU on this VM's disk, by its arguments: never another
#   QEMU (an Android emulator's, another Haskap's VM) that has its number now.
def _runs(n: int) -> bool:
    if _qemu_proc is not None and _qemu_proc.pid == n and _qemu_proc.poll() is not None:
        return False
    disk = os.path.normcase(f"file={_qpaths()['disk']},")
    return run_control.runs(n, lambda args: any(
        os.path.normcase(os.fsdecode(a)).startswith(disk) for a in args))


# Returns: QEMU's process id when it is running, whichever program of Haskap's started it, else 0.
def qemu_pid() -> int:
    n = _pid_text()
    return int(n) if n.isdigit() and _runs(int(n)) else 0


# ---------------------------------------------------------------- start, stop, remove


# Returns: Whether the VM is running now.
def running() -> bool:
    if not state().get("created"):
        return False
    return bool(qemu_pid()) if state().get("backend") == "qemu" else wsl_listed(running=True)


# Starts the VM (its memory limit set) when it is not running. Errors: MachineError.
def start() -> None:
    if not state().get("created"):
        raise MachineError("This PC's Linux VM is not set up yet (Settings, Machines: Set up "
                           "the Linux VM).")
    with HOLDS.starting():
        if state().get("backend") == "qemu":
            qemu_start()
        else:
            wsl_start()
    HOLDS.used()


# Stops the VM: Haskap's own WSL distribution alone (`wsl --terminate`, never `--shutdown`,
# which would stop the person's), or the QEMU process Haskap started.
# Returns: Whether it was running.
def stop() -> bool:
    global _qemu_proc
    if not state().get("created"):
        return False
    if state().get("backend") == "qemu":
        was, n = _pid_text(), qemu_pid()
        if not n:
            return False
        # Recorded first: should this program end now, the next start ends it and starts it again.
        _save(stopping=n)
        # (QEMU is ended as a power cut ends a PC: what the guest wrote is on its disk first.)
        with contextlib.suppress(Exception):
            run("sync; systemctl --user exit >/dev/null 2>&1; true", timeout=15)
        with contextlib.suppress(OSError):
            os.kill(n, signal.SIGTERM)          # (TerminateProcess)
        # Until it is gone its disk is open, and the next start would fail on it.
        end = time.monotonic() + 20
        while time.monotonic() < end and _runs(n):
            time.sleep(0.1)
        if _qemu_proc is not None and _qemu_proc.poll() is not None:
            _qemu_proc = None
        # (Another program may have started it again meanwhile: that one's file stays.)
        if _pid_text() == was:
            with contextlib.suppress(OSError):
                _qpaths()["pid"].unlink()
        return True
    was = wsl_listed(running=True)
    if was:
        _wsl(["--terminate", distro()], timeout=120)
    return was


# Removes the VM and everything of it (Haskap's own distribution unregistered, its disks and
# downloads deleted); the person's settings are kept. Returns: What was done, in plain words.
# Errors: MachineError while a run uses it.
def remove() -> str:
    with HOLDS.alone(wait=True) as free:
        if not free:
            raise MachineError("A run is using the Linux VM now; stop it first.")
        stop()
        if wsl_listed():
            _wsl(["--unregister", distro()], timeout=300)
        file_lock.rmtree(home(), ignore_errors=True)
    for name in ("id_ed25519", "id_ed25519.pub", "host_ed25519", "host_ed25519.pub",
                 "known_hosts"):
        with contextlib.suppress(OSError):
            (secrets_dir() / name).unlink()
    return tr("This PC's Linux VM was removed.")


# Sets the VM up from nothing, or finishes a setup that stopped: made on its backend, started,
# provisioned. ``progress(phase, done=0, total=0)`` is told each phase. Errors: MachineError, or
# while a run uses it.
def set_up(progress=None) -> dict:
    say = progress or (lambda *_a: None)
    why = unavailable()
    if why:
        raise MachineError("This PC's Linux VM cannot be set up: {why}.", why=why)
    watch()
    with HOLDS.alone(wait=True) as free:
        if not free:
            raise MachineError("A run is using the Linux VM now; stop it first.")
        if backend() == "qemu":
            qemu_create(progress=say)
        else:
            wsl_create(progress=say)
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
                say = getattr(exc, "say", None)
                _save(phase="", error=str(exc)[:600],
                      error_say=say if isinstance(say, dict) and len(str(exc)) <= 600 else None)

        _setting_up = threading.Thread(target=work, daemon=True, name="windows-linux-vm-setup")
        _setting_up.start()


# Holds the VM for one run: started when it is not running (its copy of Haskap brought up to date
# first, and started again when its memory or cores were changed while it ran: each only while
# nothing else uses it), kept up while any run holds it, and stopped IDLE_S after the last one let go.
# Errors: MachineError when it is not set up, does not start, or still runs a step of the Haskap
#   from before an update.
@contextlib.contextmanager
def use():
    if not state().get("ready"):
        raise MachineError("This PC's Linux VM is not set up yet (Settings, Machines: Set up "
                           "the Linux VM).")
    watch()
    with HOLDS.alone(wait=True) as free:
        if free and local_vm.outgrown(state(), settings()) and running():
            stop()
        if stale():
            if not free:
                raise MachineError(local_vm.BEFORE_UPDATE)
            start()
            provision()
    with HOLDS.using():
        start()
        yield


# Looks from now on whether the VM is idle (Haskap's window, from its start: a run's program ends
# with the run, and the VM stops IDLE_S after it).
def watch() -> None:
    HOLDS.watch(IDLE_S, running, stop)


# Stops the VM when Haskap quits (called as the backend closes), unless a run still uses it: runs go
# on without the app. A setup of the app's own ends with it. Never raises.
def stop_on_quit() -> None:
    if sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        if state().get("created"):
            with HOLDS.alone() as free:
                if free or (local_vm.setting_up(_setting_up) and not state().get("ready")):
                    stop()


# ---------------------------------------------------------------- what the page shows


# (Each said in the person's language on the Machines page: status.)
PHASES = {"starting": N_("Starting the setup"), "runner": N_("Downloading QEMU"),
          "image": N_("Downloading Debian"), "disk": N_("Writing its disk"),
          "boot": N_("Starting it for the first time (Debian installs its packages)"),
          "source": N_("Copying Haskap into it"),
          "setup": N_("Installing Haskap's Linux tools in it"), "ready": N_("Ready")}


ABOUT = N_("A small Debian VM on this PC for the entries that need Linux: in WSL 2 "
           "where Windows has it, else emulated by QEMU (much slower). It starts when a step "
           "needs it and stops on its own.")
SETUP_ABOUT = N_("Haskap downloads Debian 13 (about {size}, checked against its pinned "
                 "fingerprints) and sets it up as a WSL distribution of its own, or, without WSL "
                 "2, in QEMU, where Debian installs its packages. This takes several minutes and "
                 "a few GB of disk. Your own WSL distributions and settings are not touched, and "
                 "it does not ask for an administrator.")


# Returns: The disk space the VM takes now, in bytes.
def disk_bytes() -> int:
    total = 0
    for d, _dirs, files in os.walk(home()):
        for f in files:
            with contextlib.suppress(OSError):
                total += os.path.getsize(os.path.join(d, f))
    return total


# Returns: The VM as the Machines page shows it: "state" ("unavailable", "absent",
#   "setting-up", "failed", "stopped", "running"), a line in plain words, its backend, settings
#   and their limits on this PC, the bytes its setup downloads, and the disk space it takes.
def status() -> dict:
    size = download_bytes()
    out = {"id": ID, "label": tr_known(LABEL), "where": tr("this PC"),
           "settings": settings(), "limits": limits(), "backend": backend(),
           "download_bytes": size, "idle_s": IDLE_S, "about": tr_known(ABOUT),
           "setup_about": tr_known(SETUP_ABOUT, size=f"{size // MB} MB")}
    why = unavailable()
    s = state()
    busy = local_vm.setting_up(_setting_up)
    is_running = running() if s.get("created") else False
    out["running"] = is_running
    if why and not s.get("created"):
        said = shown(why)
        return {**out, "state": "unavailable",
                "detail": tr("{why}.", why=said[:1].upper() + said[1:])}
    out["disk_bytes"] = disk_bytes()
    if busy:
        phase = str(s.get("phase") or "starting")
        done, total = int(s.get("phase_done") or 0), int(s.get("phase_total") or 0)
        said = tr_known(PHASES[phase]) if phase in PHASES else phase
        return {**out, "state": "setting-up",
                "detail": tr("{phase} ({pct}%)…", phase=said, pct=done * 100 // total)
                if total else tr("{phase}…", phase=said)}
    if s.get("error") and not s.get("ready"):
        from harness.ui.words import saying_text

        return {**out, "state": "failed",
                "detail": tr("The setup stopped: {error}",
                             error=saying_text(s["error_say"]) if isinstance(s.get("error_say"),
                                                                             dict)
                             else str(s["error"]))}
    if not s.get("ready"):
        return {**out, "state": "absent",
                "detail": tr("Not set up. Entries that need Linux run in it once it is.")}
    if is_running:
        return {**out, "state": "running",
                "detail": tr("Running. It stops by itself {n} minutes after its last step.",
                             n=IDLE_S // 60)}
    return {**out, "state": "stopped",
            "detail": tr("Ready. It starts when a step needs it and stops by itself "
                         "afterwards.")}


# ---------------------------------------------------------------- which entries need it


# The needs that are Linux containers, each as said of an entry that has it.
CONTAINER_WORDS = {"container": N_("needs its Linux container image as its sandbox"),
                   "container-engine": N_("starts Linux containers"),
                   "container-daemon": N_("builds and runs Linux containers"),
                   "service-stack": N_("needs a server stack on Linux container images")}


# Returns: Why ``m`` runs in this PC's Linux VM on Windows ("" when it runs natively, or is
#   refused for a reason the VM does not take away: local_vm.holds): it runs Linux containers
#   (sandbox.needs); it has no Windows build, as on a Mac one without a Mac build (jcode, Gas
#   City, Rust Anything); or, once the VM is set up, it is a skill pack whose skills that run
#   Linux containers (sandbox.optional_needs container-daemon, or the container daemon among
#   its Linux needs where Windows' leave it out: sandbox.platform_needs) are offered only on
#   Linux. A clause after the entry's name, its English keeping its saying.
def reason(m) -> str:
    from harness.entries import install

    if not local_vm.holds(m):
        return ""
    here, there = install.platform_key(), local_vm.guest_platform()
    for need in getattr(m.sandbox, "needs", ()) or ():
        if need in CONTAINER_WORDS:
            return kept(known_saying(CONTAINER_WORDS[need]))
    if here not in m.platforms:
        return kept(saying("runs only on Linux"))
    linux_needs = (getattr(m.sandbox, "platform_needs", None) or {}).get(there) or ()
    if (getattr(m, "kind", "") == "skill-pack" and state().get("ready")
            and ("container-daemon" in (getattr(m.sandbox, "optional_needs", ()) or ())
                 or "container-daemon" in linux_needs)
            and any(there in (getattr(s, "platforms", ()) or ())
                    and here not in (getattr(s, "platforms", ()) or ())
                    for s in (getattr(getattr(m, "pack", None), "skills", ()) or ()))):
        return kept(saying("has skills that run Linux containers"))
    return ""


# Returns: What Windows says of an entry that needs the VM for ``why`` (``reason``): "" when
#   the VM is set up (the entry runs there), else that it runs in the VM and how to set it up.
#   Its English, keeping its saying, ``why`` (and the VM's own reason) said within it.
def refusal(name: str, why: str) -> str:
    if state().get("ready"):
        return ""
    cannot = unavailable()
    if cannot:
        return kept(saying("{name} {why}, which on Windows runs in this PC's Linux VM, and that "
                           "VM cannot be set up here: {cannot}", name=name,
                           why=local_vm._said(why), cannot=local_vm._said(cannot)))
    return kept(saying("{name} {why}, which on Windows runs in this PC's Linux VM, and that VM is "
                       "not set up yet (Settings, Machines: Set up the Linux VM)", name=name,
                       why=local_vm._said(why)))
