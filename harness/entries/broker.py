# harness/entries/broker.py
# Purpose: The supervisor's side of running a catalog entry. A run executes inside Haskap's
#   outer sandbox, where no further bubblewrap can start; this broker runs outside it (as
#   a service of the run's supervisor, like the browser-session broker) and
#   starts each entry in its own jail (harness.runtime.jail) when the run asks, then
#   pauses, resumes or stops it and reports how it exited.
# Used by: harness.cli (started for a run whose workflow runs entries), harness.entries.run
#   (the client inside the run), tests/entries.
#
# The run is not trusted to say what the jail may reach. Every request is checked here:
# the entry must be listed and installed as pinned; what it may read is its installation,
# its upstream copy, its adapter folder, the shared in-jail helpers and the run's own
# writable places; what it may write is only the run's writable places; its two sockets
# (the proxy relay and the risk service) must be in the run's private /tmp; its command
# must start from what it may read or from the system's binaries. Anything else is refused
# and nothing starts. Whether a place is inside what is given, the covers over what it must
# not see or change, its ports and Haskap's grant tokens are decided in Rust (_RULES).
#
# A plan may also name folders inside what it may use that the entry must see empty and can
# never write (``hidden``: where a host agent would find skills Haskap does not offer it) and
# folders it may read but never change (``sealed``: a skill pack's folder of links). Both are
# mounted after every other bind (_covers), each folder on the way to one bound again so it
# cannot be moved aside, and with a hidden folder the jail's own root is read-only too.
#
# What an entry's manifest needs beyond that is added here from the manifest alone
# (harness.entries.needs), the same for every entry: a container's pinned image as the
# jail's root, the GPU's device nodes, a virtual display of its own (started before the
# jail, stopped after it), the proxy variables for its own hosts. A need this computer
# cannot give is refused, never left out.
#
# On macOS there is no bubblewrap and no namespace: the same jail is built as one
# deny-by-default Seatbelt policy instead (harness.platform.macos.macos_jail, from the same JailSpec),
# started by sandbox-exec as this user, with the places it is shown elsewhere (its /run, /tmp
# and empty home) named where they really are in its command and environment, its way out a
# relay in this broker on a loopback port of this launch's own, and its whole process group
# paused, resumed and stopped through libproc (harness.platform.macos.macos_process). What a Mac
# cannot give is refused with its reason before anything starts, never left out: a display,
# containers, a GPU, the public web, interception (harness.entries.needs), a live preview, a
# login shell, and commands checked at each exec (Linux seccomp's user notification).
#
# On Windows there is no bubblewrap either: the same jail is an AppContainer of the launch's own
# inside a job object (harness.platform.windows.windows_jail, from the same JailSpec), started by Haskap's
# trusted launcher (harness.platform.windows.windows_launch) as this user, with no administrator; the
# places it is shown elsewhere named where they really are, its way out the same Unix socket
# reached by a forwarder inside its container on a loopback port of the launch's own, and
# its whole job paused, resumed and stopped by name (harness.platform.windows.windows_sandbox). What
# Windows cannot give is refused with its reason before anything starts, as on a Mac.
#
# Protocol: one JSON object per line over a Unix socket, one connection per launch. The run
# sends {"op": "launch", ...}; the broker answers {"event": "started"} or {"event":
# "refused", "reason"}, before that {"event": "waits", "cache"} when its model cache takes a while (a "stop" ends that
# wait: "refused" with "stopped"); then the run may send {"op": "pause" | "resume" | "stop"}; the
# broker ends with {"event": "exited", "returncode", "stopped"}. A launch may ask for
# less than its manifest gives, never more: "no_way_out" starts it with no network at all
# (an orchestrator whose agents each have a jail and a way out of their own), "sender"
# starts it with none of its manifest's sandbox needs (a browser, a display: a sender of its
# own on this computer, harness.entries.senders), and
# "stream" sends its stdout and stderr as {"event": "out", "fd", "data" (base64)} while it
# runs and takes its stdin from {"op": "stdin", "data"} and {"op": "stdin_eof"} (one of
# those agents, its stdio relayed to the orchestrator: harness.entries.agent_jails; "leads" names
# that orchestrator).

from __future__ import annotations

import base64
import contextlib
import dataclasses
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from harness.entries import install, registry
from harness.entries import packs as packs_mod
from harness.platform import native
from harness.runtime import (
    anchored,
    execve_guard,
    file_lock,
    jail,
    jail_scope,
    no_core,
    served,
    sock_compat,
    winsock_unix,
)
from harness.runtime.run_env import subprocess_env

SOCKET_NAME = "haskap-entries.sock"
# The most log lines of an entry one launch sends the run (the lines its signal rules name).
LINES_SENT = 20000
SOCKET_ENV = "HASKAP_ENTRY_BROKER"
PROXY_INSIDE = "/run/haskap-proxy.sock"
RISK_INSIDE = "/run/haskap-risk.sock"
# Where a jail on a machine reaches the socket home its preview's bridge dials, for its live
# preview and its exposed port (preview_bridge.py --dial; harness.entries.inbound
# serve_machine_bridge).
PREVIEW_DIAL_INSIDE = "/run/haskap-preview.sock"
# The Docker-compatible socket Haskap serves an entry that starts containers of its own.
DOCKER_INSIDE = "/run/haskap-docker.sock"
# Where a jail with the container daemon has the socket its sandbox serves its loopback ports on
# (its containers' published ports: podman_engine.PodmanEngine.ports), for the kind shim's
# forwarder (adapters/_shared/injail/daemon_ports.py), named to it as HASKAP_DAEMON_PORTS.
DAEMON_PORTS_INSIDE = "/run/haskap-docker-ports.sock"
# The container engine's socket a skill pack's container tool asks (pack.container_tools),
# and the environment naming it and the pack's container tools to it
# (adapters/_shared/injail/container_tool.py).
CONTAINER_INSIDE = "/run/haskap-container.sock"
CONTAINER_SOCKET_ENV = "HASKAP_CONTAINER_SOCKET"
CONTAINER_TOOLS_ENV = "HASKAP_CONTAINER_TOOLS"
# The loopback port the forwarder listens on inside every entry's jail (the jail has a
# network namespace of its own, so the port is the same for every entry).
PROXY_PORT = 18080
# Windows: the variable telling a jail's programs where its way out listens ("127.0.0.1:PORT",
# rewritten by the jail to its forwarder's own port, as this computer's loopback is shared).
PROXY_ADDR_ENV = "HASKAP_PROXY_ADDR"
SYSTEM_BIN = (Path("/usr/bin"), Path("/bin"), Path("/usr/local/bin"))
# The stdlib forwarder run inside the jail (127.0.0.1:PROXY_PORT to the proxy relay).
FORWARDER = Path(__file__).resolve().parent.parent / "subscription" / "claude_forward.py"
STOP_GRACE = 10.0
# What a launch may see and use is decided in Rust
# (harness/platform/shared/native/src/entries/broker.rs); this module gathers its facts.
_RULES = native.part("broker")


class Refused(ValueError):
    pass


# Returns: ``path`` as the rules take a place: its text, its parts, what each part is compared by
#   (Windows' names in any case), and whether it is absolute.
def _place(path: Path) -> tuple[str, tuple[str, ...], tuple[str, ...], bool]:
    parts = path.parts
    same = tuple(p.lower() for p in parts) if os.name == "nt" else parts
    return str(path), parts, same, path.is_absolute()


def _pairs(named) -> list[tuple]:
    return [(_place(a), _place(b)) for a, b in named]


# Returns: Whether ``path`` is one of ``roots`` or inside one.
def _within(path: Path, roots: list[Path]) -> bool:
    return _RULES.within(_place(path), [_place(r) for r in roots])


def _real(raw: str) -> Path:
    p = Path(raw)
    if not p.is_absolute():
        raise Refused(f"not an absolute path: {raw}")
    return p.resolve()


# Returns: (the bwrap arguments covering a launch's ``hidden`` folders, each with an empty
#   read-only folder, and binding its ``sealed`` folders again read-only, all after its
#   binds (``ro_named`` and ``rw_named``: (named, real) pairs); the folders to make on this
#   computer first, in order). Each folder is inside one of its binds, reached through no
#   link. Inside a writable bind, each folder between the bind and it is bound again at
#   its own place, so it cannot be moved aside and a new one made in its stead; a hidden
#   folder that is not there, and the folders on the way to it, are made (empty) so they
#   can be covered, and removed after the run if still empty (_Launch.unmake). Inside a
#   read-only bind nothing can be made or moved, so a hidden folder that is not there is
#   left as it is, and a sealed one is already read-only. A folder inside another one
#   covered is covered by it. A sealed path may also be a single regular file. Each of its
#   ``swapped`` files ((Haskap's copy, the file it is seen as): a project's file Haskap gives
#   rewritten, LaunchPlan.swapped) has the copy bound read-only over the file, both regular
#   files reached through no link, the copy inside one of its sealed paths, the folders on the
#   way to the file bound again as for a cover, so neither can be moved aside (on Windows, which
#   cannot show one file in another's place, the file is covered by the empty device instead:
#   the jail cannot read it at all, and the adapter gives the copy where its program also reads
#   it); inside a sealed
#   folder (already read-only, where nothing can be moved) none is bound again, so it stays
#   read-only (GitHub Copilot CLI's unpacked package, its extension bootstrap swapped).
# Errors: Refused for a folder outside its binds, not absolute or normal, or reached
#   through a link or a file; or a sealed folder that is not there; or a swapped file or copy
#   that is not as above.
def _covers(hidden: list[Path], sealed: list[Path], ro_named, rw_named,
            swapped: list[tuple[Path, Path]] = ()) -> tuple[list[tuple[str, ...]], list[Path]]:
    why, made = _RULES.covers([_place(p) for p in hidden], [_place(p) for p in sealed],
                              _pairs(swapped), _pairs(ro_named), _pairs(rw_named),
                              sys.platform == "win32")
    if why is not None:
        raise Refused(why)
    args, make = made
    return [tuple(a) for a in args], [Path(p) for p in make]


# Returns: The bwrap arguments binding each of a launch's ``own_folders`` ((the run's own, the folder it has it
#   as): LaunchPlan.own_folders) over the folder, both folders inside its writable binds (``rw_named``).
# Errors: Refused for one that is not there, is reached through a link, or is, holds or is in one of its covers.
def _own_folders(pairs, rw_named, plan: dict) -> list[tuple[str, ...]]:
    covered = [p for said in (*(plan.get("hidden") or []), *(plan.get("sealed") or []),
                              *(p for pair in plan.get("swapped") or [] for p in pair))
               for p in {Path(str(said)), Path(str(said)).resolve()}]
    out: list[tuple[str, ...]] = []
    for pair in pairs:
        real = []
        for p in (Path(str(p)) for p in pair):
            named, there = max(((n, r) for n, r in rw_named if n in p.parents), key=lambda x: len(x[0].parts),
                               default=(None, None))
            way = [p, *p.parents][:len(p.parts) - len(named.parts)] \
                if named is not None and ".." not in p.parts else []
            if not way or not all(stat.S_ISDIR(_mode(there / q.relative_to(named))) for q in way):
                raise Refused(f"{p} is no folder of the run's to have to itself")
            real.append(there / p.relative_to(named))
        # (Neither: the first, bound after the covers, would open again what one of them closed.)
        for said, at in zip(pair, real, strict=True):
            if any(p == c or p in c.parents or c in p.parents for p in (Path(str(said)), at, at.resolve())
                   for c in covered):
                raise Refused(f"{said} is covered")
        out.append(("--bind", str(real[0]), str(pair[1])))
    return out


# Returns: The mode of ``path``, a link as itself; 0 when nothing is there.
def _mode(path: Path) -> int:
    try:
        return path.lstat().st_mode
    except OSError:
        return 0


# The computer's own build tools a plan may have hidden (LaunchPlan.system_build_tools False):
# programs by name in the system's program folders (and versioned or target-prefixed
# variants: gcc-15, x86_64-linux-gnu-g++-15), and the folders of its C headers, compilers
# (GCC's, LLVM's) and CMake's modules.
SYSTEM_BUILD_TOOLS = ("cc", "c++", "gcc", "g++", "cpp", "c89", "c99", "clang", "clang++",
                      "clang-cpp", "ld", "ld.bfd", "ld.gold", "ld.lld", "lld", "as", "ar",
                      "ranlib", "nm", "strip", "objcopy", "cmake", "ctest", "cpack", "make",
                      "gmake", "ninja", "meson", "zig", "tcc", "pcc")
SYSTEM_BUILD_TOOL_VARIANT = re.compile(
    r"^(?:[a-z0-9_]+-[a-z0-9_]+-[a-z0-9_]+-)?(?:gcc|g\+\+|cpp|c\+\+|cc|clang|clang\+\+|ld|as|"
    r"ar|ranlib|gcc-ar|gcc-nm|gcc-ranlib|lto-dump)(?:-\d+(?:\.\d+)*)?$")
SYSTEM_BUILD_FOLDERS = ("/usr/include", "/usr/local/include", "/usr/lib/gcc", "/usr/libexec/gcc",
                        "/usr/lib/gcc-cross", "/usr/lib/clang", "/usr/share/cmake")
# On macOS the compilers are not only in /usr/bin: /usr/bin/cc and friends are shims that load
# the active developer directory's own (Command Line Tools or an Xcode bundle), and Homebrew's
# are under /opt/homebrew, which every policy may read (macos_seatbelt.default_readable). The
# programs' real files are covered wherever they are (a shim's own file is covered too, so the
# shim cannot load what it points at), and the headers of each developer directory and of
# Homebrew with them: on a Mac a jail without build tools must have none of these either.
MAC_BUILD_BINS = ("/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/sbin")
MAC_BUILD_FOLDERS = ("/opt/homebrew/include", "/usr/local/Homebrew")


# Returns: This Mac's active developer directories (the Command Line Tools, an Xcode bundle's
#   Developer folder: what /usr/bin's shims load, macos_seatbelt.developer_readable).
def _mac_developer_bases() -> list[str]:
    from harness.platform.macos import macos_seatbelt

    out = []
    for root in macos_seatbelt.developer_readable():
        base = root if os.path.isdir(os.path.join(root, "usr", "bin")) \
            else os.path.join(root, "Contents", "Developer")
        if os.path.isdir(base):
            out.append(base)
    return out


# Returns: Each folder of this Mac's active developer tools a jail without build tools must not
#   read: its headers, its SDKs (which hold the system headers), its clang resources and its
#   toolchains.
def _mac_developer_build_folders() -> list[str]:
    out = []
    for base in _mac_developer_bases():
        for rel in ("SDKs", "usr/include", "usr/lib/clang", "Toolchains"):
            d = os.path.join(base, rel)
            if os.path.isdir(d) and not os.path.islink(d):
                out.append(d)
    return out


# The named Seatbelt grant of a run that drives Apple devices (macos_seatbelt.NAMED_GRANTS),
# given as "apple-devices:<its own folders' suffix>" (macos_seatbelt.apple_devices_grant).
APPLE_DEVICES_GRANT = "apple-devices"
# SwiftPM's setting for the module cache of the compiler it starts for a package manifest, and
# where such a run keeps that cache: in its own home (_apple_device_launch).
MODULE_CACHE_ENV = "SWIFTPM_MODULECACHE_OVERRIDE"
APPLE_MODULE_CACHE = "Library/Caches/org.swift.swiftpm/ModuleCache"
# What of the person's home such a run reads, each read-only and only where it is there: the
# provisioning profiles Xcode manages (Xcode 16 and later keep them in UserData, earlier ones in
# MobileDevice), which a signed build for a device names; the keychains folder holding the
# login keychain with the person's signing identity and its key, which codesign uses through
# the Security server; and the keychain search list, which names the keychains that hold
# identities (macos_seatbelt.APPLE_DEVICES says why each is needed).
APPLE_DEVICE_PLACES = ("Library/Developer/Xcode/UserData/Provisioning Profiles",
                       "Library/MobileDevice/Provisioning Profiles",
                       "Library/Keychains",
                       "Library/Preferences/com.apple.security.plist")


# Returns: Whether launch ``req`` runs an entry point of skill pack ``pack_m`` that drives Apple
#   devices with this Mac's Xcode (EntryPoint.apple_devices, the run naming it as
#   "entry_point"): False when it names none.
# Errors: Refused for an entry point the pack does not declare so, and off a Mac or on a
#   machine, where there is no Xcode and no device for it.
def _apple_devices_run(req: dict, pack_m, remote: bool) -> bool:
    name = str(req.get("entry_point") or "")
    if not name:
        return False
    point = next((p for p in (pack_m.entry_points if pack_m is not None else ())
                  if p.id == name), None)
    if point is None or not point.apple_devices:
        raise Refused(f"{name!r} is not an entry point of its skill pack that drives Apple "
                      "devices")
    if remote or sys.platform != "darwin":
        raise Refused(f"{pack_m.name}'s {name} builds and installs an app on an iPhone or iPad "
                      "with Xcode, which only a Mac with the device plugged in can do")
    return True


# Returns: (the jail arguments, the environment) a run that drives Apple devices is given, its
#   home being ``home`` and Haskap's in-jail helpers ``shared``: each of APPLE_DEVICE_PLACES this
#   user has, read-only where it is and linked at its place under ``home``, where Xcode and
#   codesign look (in a jail they find the home by $HOME, the account database not being
#   reachable there); this user's name as USER and LOGNAME (Xcode names its per-user project
#   data by it, and without the account database reads it from USER); Haskap's xcodebuild
#   (``shared``/xcode, read-only) first on PATH ("PATH" is the folder to put first); and SwiftPM's
#   manifest module cache in ``home`` (MODULE_CACHE_ENV). Nothing for a place this user does not
#   have.
def _apple_device_launch(home: Path, shared: Path) -> tuple[list[tuple[str, ...]], dict[str, str]]:
    import pwd

    me = pwd.getpwuid(os.getuid())
    real_home = Path(me.pw_dir).resolve()
    out: list[tuple[str, ...]] = []
    for rel in APPLE_DEVICE_PLACES:
        real = real_home / rel
        if real.exists() and not real.is_symlink():
            out += [("--ro-bind", str(real), str(real)), ("--symlink", str(real), str(home / rel))]
    import secrets

    from harness.platform.macos import macos_seatbelt

    xcode = str((shared / "xcode").resolve())
    out.append(("--ro-bind", xcode, xcode))
    return out, {"USER": me.pw_name, "LOGNAME": me.pw_name, "PATH": xcode,
                 # Temporary and cache folders of its own, inside this user's (libSystem's own
                 # setting): its tools' temporary files, never beside the person's own
                 # (macos_seatbelt.APPLE_DEVICES; removed when the run ends: apple_run_dirs).
                 macos_seatbelt.RUN_DIRS_ENV: f"haskap-{secrets.token_hex(6)}",
                 # The compiler SwiftPM starts for a package manifest keeps its modules in a
                 # cache of this run's own (SwiftPM's own setting), never in the person's shared
                 # clang module cache, which their own builds read (macos_seatbelt.APPLE_DEVICES).
                 MODULE_CACHE_ENV: str(home / APPLE_MODULE_CACHE)}


# Returns: The temporary and cache folders on this Mac of a run that drives Apple devices whose
#   folders are named ``suffix`` (macos_seatbelt.RUN_DIRS_ENV): T/<suffix> and C/<suffix> in this
#   user's own, which libSystem makes when the run's tools first ask; [] off a Mac.
def apple_run_dirs(suffix: str) -> list[Path]:
    out = []
    if sys.platform != "darwin":
        return out
    for name in ("DARWIN_USER_TEMP_DIR", "DARWIN_USER_CACHE_DIR"):
        # (Python's os.confstr does not know these names: getconf does.)
        try:
            base = subprocess.run(["/usr/bin/getconf", name], check=False, capture_output=True, text=True,
                                  timeout=10, env={"PATH": "/usr/bin:/bin"}).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if base.startswith("/"):
            out.append(Path(base) / suffix)
    return out


# Returns: The bwrap arguments hiding the computer's own build tools from a jail, after its
#   system binds: each such program's real file (reached through any links, so every name for
#   it goes) bound over with an empty device, and each such folder covered empty, read-only.
#   On macOS (where there is no bubblewrap) the same groups are read by
#   harness.platform.macos.macos_jail, which turns each into a deny: the program cannot be read, run
#   or written, and the folder cannot be read.
def _without_build_tools() -> list[tuple[str, ...]]:
    files: set[str] = set()
    folders: set[str] = set()
    mac = sys.platform == "darwin"
    roots = ["/usr/bin", "/usr/local/bin", "/usr/sbin"]
    if mac:
        roots += [*MAC_BUILD_BINS,
                  *(os.path.join(base, "usr", "bin") for base in _mac_developer_bases())]
    for d in dict.fromkeys(roots):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            if name in SYSTEM_BUILD_TOOLS or SYSTEM_BUILD_TOOL_VARIANT.match(name):
                at = os.path.join(d, name)
                # On macOS wherever it really is (Homebrew's Cellar, a developer bundle) and
                # the shim's own name as well, as a deny there needs no mount; on Linux the
                # real file under the host's /usr only, as before.
                for real in ({at, os.path.realpath(at)} if mac else {os.path.realpath(at)}):
                    if (mac or real.startswith("/usr/")) and os.path.isfile(real):
                        files.add(real)
    for d in (*SYSTEM_BUILD_FOLDERS,
              *(MAC_BUILD_FOLDERS + tuple(_mac_developer_build_folders()) if mac else ())):
        if os.path.isdir(d) and not os.path.islink(d):
            folders.add(d)
    for parent, prefix in (("/usr/share", "cmake-"), ("/usr/lib", "llvm-")):
        for d in os.listdir(parent) if os.path.isdir(parent) else ():
            if d.startswith(prefix) and os.path.isdir(f"{parent}/{d}") \
                    and not os.path.islink(f"{parent}/{d}"):
                folders.add(f"{parent}/{d}")
    out: list[tuple[str, ...]] = [("--ro-bind", "/dev/null", f) for f in sorted(files)]
    for d in sorted(folders):
        out += [("--tmpfs", d), ("--remount-ro", d)]
    return out


# Returns: The system Python the forwarder runs with inside the jail.
# Returns: The text of small file ``path`` (a token a stack's step left in its state folder),
#   stripped, or "" when it is not there, is a link, or is larger than 64 KB.
def _read_small(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | file_lock.NOFOLLOW)
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return ""
        data = f.read(65537)
    return "" if len(data) > 65536 else data.decode("utf-8", "replace").strip()


# The environment a jail's own processes start with (bubblewrap, the forwarder, the memory
# scope's systemd-run): no token, nothing of the run's; its program's environment reaches it
# through a descriptor (harness.runtime.env_exec, JailSpec.env_fd).
START_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


# Writes ``env`` as JSON to descriptor ``fd`` (a pipe's write end, then closed), from a thread
# of its own, so an environment larger than the pipe holds never blocks the launch.
def _write_env(fd: int, env: dict) -> None:
    data = json.dumps(env).encode()

    def write() -> None:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)

    threading.Thread(target=write, daemon=True, name="haskap-jail-env").start()


# Returns: Which protections keep a launch's grant token from its commands on this computer:
#   its environment reaches its program by a descriptor, never the jail's start environment
#   ("start_env"); and the Landlock ABI Haskap's command wrappers confine each command with,
#   0 where this kernel cannot ("landlock": adapters/_shared/injail/confine.py).
def _protections() -> dict:
    if sys.platform == "darwin":
        # Its whole jail is one Seatbelt policy (macOS applies no second policy inside one),
        # so a command it starts is confined by that policy and gets no domain of its own;
        # its environment still reaches it by descriptor only. Landlock is Linux's.
        return {"start_env": "descriptor", "landlock": 0, "jail": "seatbelt",
                "exec_record": False}
    if sys.platform == "win32":
        # Its whole jail is one AppContainer and job: a command it starts is in both; its
        # environment reaches it through an inherited handle only. Landlock is Linux's. Its
        # launcher records (and checks) every program the jail starts where it can
        # (harness.platform.windows.windows_exec_guard).
        from harness.platform.windows import windows_exec_guard

        return {"start_env": "descriptor", "landlock": 0, "jail": "appcontainer",
                "exec_record": not windows_exec_guard.problem()}
    from adapters._shared.injail import confine

    v = confine.abi()
    return {"start_env": "descriptor", "landlock": v if v >= confine.MIN_ABI else 0}


# Returns: Whether the run at the other end of ``conn`` asks for a stop before its program started, or went away. (What it
#   sent stays there to be read.)
def _asked_to_stop(conn: socket.socket) -> bool:
    if sys.platform == "win32":
        return False            # (Nothing there takes that long: entry_cache.)
    try:
        said = conn.recv(1 << 16, socket.MSG_PEEK | socket.MSG_DONTWAIT)
    except BlockingIOError:
        return False
    except OSError:
        return True
    return not said or b'"stop"' in said


# Closes each descriptor of ``fds`` still open.
def _close_fds(*fds: int) -> None:
    for fd in fds:
        with contextlib.suppress(OSError):
            os.close(fd)


# Returns: Whether ``program`` (a run's command) is one it may start: a full path inside
#   ``given`` (what it is given to read or write), or a system program (SYSTEM_BIN). A system
#   program is named as on Linux ("/usr/bin/python3"): on Windows such a name has no drive, and
#   the Windows jail gives it its own form there (windows_jail._build). On Windows Windows' own
#   system programs too, in its System32 folder (which every AppContainer may read and run, as
#   a Linux jail's /usr/bin).
def _command_allowed(program: str, given: list[Path]) -> bool:
    first = Path(program)
    if not (first.is_absolute() or program.startswith("/")):
        return False
    if sys.platform == "win32" and first.is_absolute():
        system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        if os.path.normcase(str(first.parent.resolve())) == os.path.normcase(
                str(system32.resolve())):
            return True
    return _within(first.parent.resolve(), given) or first.parent in SYSTEM_BIN


def _system_python() -> str:
    if sys.platform == "darwin":
        # macOS's /usr/bin/python3 may be the Command Line Tools' installer stub: Haskap's own
        # interpreter (readable in every policy: macos_seatbelt.default_readable).
        return sys.executable
    if sys.platform == "win32":
        # Haskap's own interpreter: its folder is granted read to the jail's container.
        return sys.executable
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise Refused("no system python3 for the network forwarder (/usr/bin/python3)")


# The pids of ``root`` and every process below it (from /proc; on macOS from libproc,
#   macos_jail.process_tree, which adds every process still in its group).
def _tree(root: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    if sys.platform == "darwin":
        from harness.platform.macos import macos_jail

        return list(macos_jail.process_tree(root))
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                ppid = int(fh.read().rpartition(b")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


# Sends ``sig`` to ``root`` and every process below it: a pause, a resume or a stop of a whole
# jail. On macOS each is signalled through harness.platform.macos.macos_process, which checks the
# process is still the one that was read (its kernel start time) before signalling, as Darwin
# has no pidfd: a pid that has been reused in between is never signalled. There ``mark`` (the
# jail's policy mark, macos_jail.MacJail.mark) adds every process under it that the tree
# misses: one posix_spawned out of the jail's process group, whose parent may be gone.
def _signal_tree(root: int, sig: int, mark: str = "") -> None:
    if sys.platform == "win32":
        # On Windows every process of the jail is in its launcher's job, by name: a pause
        # suspends them all, a resume resumes them, anything else ends the whole job
        # (harness.platform.windows.windows_sandbox.job_signal). A pid with no job is the launcher
        # alone, ended as it is.
        from harness.platform.windows import windows_jail, windows_sandbox

        job = windows_jail.job_of(root)
        op = {SIGSTOP: "suspend", SIGCONT: "resume"}.get(sig, "kill")
        if job is not None:
            with contextlib.suppress(OSError):
                windows_sandbox.job_signal(job, op)
        elif op == "kill":
            with contextlib.suppress(OSError):
                os.kill(root, signal.SIGTERM)
        return
    if sys.platform == "darwin":
        from harness.platform.macos import macos_jail, macos_process

        tree = macos_jail.process_tree(root)
        for pid, row in tree.items():
            macos_process.send(pid, row["start"], sig)
        for pid, row in macos_jail.members(mark).items():
            if pid not in tree:
                macos_process.signal_member(pid, row["start"], mark, sig)
        return
    # The exec check's Rust supervisor, when it is the root, is left out (but of a kill): it
    # passes on to the jail what it is sent, and it keeps checking while the jail is paused.
    keep = root if sig != SIGKILL and execve_guard.supervisor(root) else 0
    for pid in _tree(root):
        if pid == keep:
            continue
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


# Windows Python has no SIGSTOP, SIGCONT or SIGKILL: the numbers stand for a pause, a resume and
# a stop of a jail's whole job there (_signal_tree), and are Linux's own everywhere else.
SIGSTOP = getattr(signal, "SIGSTOP", 19)
SIGCONT = getattr(signal, "SIGCONT", 18)
SIGKILL = getattr(signal, "SIGKILL", 9)

_NEED_WORDS = {"display": "a virtual display", "container": "a container sandbox"}


# Returns: Whose programs a launch's record of them says it started: its entry, and the plan's step it
#   works for (harness.entries.signals reads it: two steps may run one entry at the same time).
def _record_name(entry_id: str, req: dict) -> str:
    step = str(req.get("step") or "")
    return f"{entry_id}/{step}" if step else entry_id


# One checked launch (Broker._launch): the entry, its jail as built for this computer
# (``layout``), the command started in it, the environment asked for (credentials still to
# be stripped), the grant tokens that pass, the risk service's socket here and how it
# uses the GPU.
@dataclass
class _Launch:
    entry: registry.Entry
    layout: jail.JailSpec
    argv: list[str]
    env: dict[str, str]
    tokens: dict[str, str]
    risk: Path | None
    gpu: str
    # The empty folders made on this computer for its covers (_covers), removed when it
    # ends if still empty (unmake): each (the run's folder it is in, its place there).
    made: tuple[tuple[Path, str], ...] = ()
    # A container entry's memory limit in MB (its manifest's compute.memory_mb; 0 for an
    # entry that runs on this computer's own system places): its jail runs in a systemd
    # user scope held to it (harness.runtime.memory_limit).
    memory_mb: int = 0
    # Its process and thread limit for the same scope (compute.max_tasks), or 0 for none.
    tasks_max: int = 0
    # The container engine serving this entry's own containers (sandbox.needs
    # "container-engine"), or None: its socket is bound into the jail. Closed when the
    # launch ends, tearing down every container it started (harness.runtime.container_engine).
    engine: object = None
    # Sockets here of services its jail on a machine reaches through the tunnel home
    # (the skill check: harness.entries.rendered_skills).
    tunnels: tuple[Path, ...] = ()
    # On a machine, for an entry that needs the container daemon (sandbox.needs
    # "container-daemon"): what the machine starts it with there (remote.Launch.daemon:
    # the socket's stand-in path bound into its jail, its image store's name, its memory
    # limit, the pinned Podman release to ship), or None.
    daemon: dict | None = None
    # On a machine, for an entry (or its skill pack) that needs the container engine
    # (sandbox.needs "container-engine"): what the machine's agent starts it with there
    # (remote.Launch.engine: the socket's stand-in path bound into its jail, its image store's
    # name, its pinned images, its memory limit, and for a pack's container tools the run's
    # places and covers its containers are given), or None. Likewise its skill pack's service
    # stack (remote.Launch.stack), whose way out (``closers``: its egress gate) stays here.
    machine_engine: dict | None = None
    machine_stack: dict | None = None
    # On a machine, for an entry that needs a machine appliance (sandbox.needs
    # "machine-appliance"): what the machine's agent makes ready there (remote.Launch.appliance:
    # the images to pull on the machine's own Docker by digest, the stand-in path that daemon's
    # socket is bound where in its jail, its memory limit), or None.
    machine_appliance: dict | None = None
    # On a machine, for an entry or its skill pack with accounts (on this computer, those kept
    # out of its jail here too and those the person signed in to: Broker._kept_keys): what its
    # jail is given of them and the run's KeyGate (harness.entries.intercept.KeyPlan,
    # remote.Launch.keys), or None.
    machine_keys: object = None
    # On a machine, for a skill pack with programs of the person's own (pack.own_programs: its
    # own and its companions'): each folder as the person saved it, found and checked there by
    # the machine's agent and bound read-only in its jail (remote.Launch.own_programs).
    machine_own: tuple = ()
    # The home of its skill pack, when its scripts keep anything there (pack.keeps).
    pack_homes: tuple[Path, ...] = ()
    closers: tuple = ()
    # Its skill pack's service stack (sandbox.stack, harness.runtime.service_stack; started
    # by _serve before the host, torn down when it ends) and the gate to the stack's MCP
    # server (harness.entries.stack_gate), or None.
    stack: object = None
    gate: object = None
    # On the Claude plan's sign-in (harness.entries.signin_hold): the hold around its start
    # (StartHold: Claude Code itself, started as its jail starts) or the service its wrappers
    # ask before each Claude Code they start (Service: an orchestrator's jail), or None.
    signin: object = None
    # On a machine: its login shell (LaunchPlan.login_shell, Haskap's own, checked
    # by _login_shell), which the machine names in a passwd of its own; "" otherwise.
    login_shell: str = ""
    # Its hold on the model cache it keeps between runs (harness.entries.entry_cache.Session,
    # bound at entry_cache.INSIDE), or None; and what checking it found before the jail
    # started (or why it is not used: another run holds it), or None for an entry with none.
    cache: object = None
    cache_report: dict | None = None
    # On macOS: the jail as started here (harness.platform.macos.macos_jail.MacJail: its Seatbelt
    # policy, private folders and way-out relay), made by cmd() and ended by unmake(); None
    # on Linux and before cmd().
    mac: object = None
    # On Windows: the jail as built here (harness.platform.windows.windows_jail.WinJail: its plan,
    # private folder and the names of its container and job), made by cmd() and ended by
    # unmake(); None elsewhere and before cmd().
    win: object = None
    # On Windows: its live preview's folder and the ports not listed there ({"dir",
    # "exclude"}), for its launcher, which lists the ports its job's programs listen on (an
    # AppContainer may not read Windows' table of them); None for none.
    preview: dict | None = None
    # On macOS: the loopback endpoints of Haskap's own services its policy allows besides its
    # way out (its browser relay's, already listening when its jail is built).
    endpoints: tuple[str, ...] = ()

    # Ends its hold on its model cache (once): what is not of its pinned revisions removed, a
    # file changed during the run deleted, each new file's sha256 recorded.
    # Returns: What it did (entry_cache.Session.finish), or None.
    def finish_cache(self) -> dict | None:
        if self.cache is None:
            return None
        try:
            return self.cache.finish()
        except Exception as exc:  # noqa: BLE001 - the run's ending is recorded whatever happens
            self.cache.release()
            return {"phase": "unavailable", "what": self.cache.cache.what,
                    "why": f"what this run downloaded could not be recorded ({exc})"}

    # Runs its stack's end jobs (exporting what was made into the run's outputs folder) and
    # tears the stack down. Returns: A line for each end job that failed.
    def finish_stack(self) -> list[str]:
        if self.gate is not None:
            with contextlib.suppress(Exception):
                self.gate.close()
            self.gate = None
        if self.stack is None:
            return []
        try:
            return self.stack.finish()
        except Exception as exc:  # noqa: BLE001 - the stack is torn down whatever happens
            return [f"its stack could not finish: {exc}"]
        finally:
            with contextlib.suppress(Exception):
                self.stack.close()
            self.stack = None

    # Removes the empty folders made for its covers, deepest first; one that is not empty
    # any more is kept, and stops the container engine and the service stack if there are;
    # first ends its hold on its model cache, if it still has one (finish_cache).
    def unmake(self) -> None:
        self.finish_cache()
        if self.signin is not None:
            with contextlib.suppress(Exception):
                (self.signin.close if hasattr(self.signin, "close") else self.signin.release)()
            self.signin = None
        if self.gate is not None:
            with contextlib.suppress(Exception):
                self.gate.close()
            self.gate = None
        if self.stack is not None:
            with contextlib.suppress(Exception):
                self.stack.close()
            self.stack = None
        if self.engine is not None:
            with contextlib.suppress(Exception):
                self.engine.close()
            self.engine = None
        for close in self.closers:
            with contextlib.suppress(Exception):
                close()
        self.closers = ()
        self.layout = jail.release(self.layout)
        for root, rel in reversed(self.made):
            with contextlib.suppress(OSError):
                anchored.rmdir(root, rel)
        if self.mac is not None:
            with contextlib.suppress(Exception):
                self.mac.close()
            self.mac = None
        if self.win is not None:
            with contextlib.suppress(Exception):
                self.win.close()
            self.win = None

    # Holds each place its jail binds inside one of ``roots`` (jail.hold), so what is bound is what
    #   was checked, whatever a program of another jail puts in its place meanwhile. Linux only;
    #   ``unmake`` lets go of them.
    # Errors: Refused for one that is not what was checked any more.
    def hold(self, roots: list[Path]) -> None:
        try:
            self.layout = jail.hold(self.layout, roots)
        except OSError as exc:
            raise Refused(f"{self.entry.manifest.name} was given a folder that was changed while "
                          f"its sandbox was made ({exc})") from exc

    # Returns: ``env`` as the jail's program is given it: on macOS each place a jail shows
    #   elsewhere named where it really is (macos_jail.MacJail.rewrite_env); as it is on Linux.
    def program_env(self, env: dict[str, str]) -> dict[str, str]:
        if self.win is not None:
            return self.win.rewrite_env(env)
        return self.mac.rewrite_env(env) if self.mac is not None else env

    # Returns: The jail command on this computer (checked by confine_check.jailed); on macOS
    #   the same jail as a Seatbelt policy started by sandbox-exec (harness.platform.macos.macos_jail).
    #   apart: whether it begins with what gives it a control group of its own where it needs one (jail.JailSpec.apart).
    # Errors: Refused when bwrap is not installed, or (macOS) for what has no macOS form.
    def cmd(self, apart: bool = True) -> list[str]:
        if sys.platform == "darwin":
            from harness.platform.macos import macos_jail

            why = macos_jail.problem()
            if why:
                raise Refused(f"{self.entry.manifest.name} cannot be kept in a sandbox: {why}")
            if self.mac is not None:
                self.mac.close()
            try:
                self.mac = macos_jail.build(self.layout, self.argv,
                                            endpoints=self.endpoints)
            except macos_jail.Unsupported as exc:
                raise Refused(f"{self.entry.manifest.name} cannot run on this Mac yet: "
                              f"{exc}") from exc
            return list(self.mac.argv)
        if sys.platform == "win32":
            from harness.platform.windows import windows_jail

            why = windows_jail.problem()
            if why:
                raise Refused(f"{self.entry.manifest.name} cannot be kept in a sandbox: {why}")
            if self.win is not None:
                self.win.close()
            # What launches that died left behind (their grants and containers) is undone
            # first, so one crash never stops the next launch (only dead launchers' ledgers).
            with contextlib.suppress(OSError):
                windows_jail.sweep()
            try:
                # Its memory and process limits are its job's own (no systemd scope here).
                self.win = windows_jail.build(self.layout, self.argv,
                                              python=_system_python(),
                                              memory_mb=self.memory_mb or None,
                                              max_processes=self.tasks_max or None)
                if self.preview is not None:
                    # (Nor the ports its forwarder serves this computer's on: not a page.)
                    self.win.plan["preview"] = {**self.preview, "exclude": sorted(
                        {*self.preview.get("exclude", ()), *self.win.loopback.values()})}
            except windows_jail.Unsupported as exc:
                raise Refused(f"{self.entry.manifest.name} cannot run on this Windows PC yet: "
                              f"{exc}") from exc
            return list(self.win.argv)
        return jail.argv(dataclasses.replace(self.layout, apart=apart), self.argv, missing=Refused(
            "bubblewrap (bwrap) is not installed, so the entry cannot be kept in a sandbox "
            "of its own; not starting it"))


# Returns: The proxy variables of ``env`` (NO_PROXY, no_proxy; those it has) with ``hosts`` (the
#   model hosts Haskap stands in for in the jail) added, so its tools reach them directly, where
#   the in-jail forwarder answers. On the run's own plan sign-in (``signin``) the agent's own
#   client talks to its plan's host itself (support.NATIVE_HOSTS), which must stay the real one:
#   such a host is left out of the agent's variables, and its tools are given the whole list
#   under the tools' own prefix (harness.entries.run.TOOL_PREFIX: injail/tool_shell.py).
def stood_in_directly(env: dict, hosts, signin: bool) -> dict[str, str]:
    from harness.entries import support
    from harness.entries.run import TOOL_PREFIX

    own = {h for hs in support.NATIVE_HOSTS.values() for h in hs} if signin else set()
    proxies = [(name, env[name]) for name in ("NO_PROXY", "no_proxy") if name in env]
    return dict(_RULES.stood_in_directly(proxies, list(hosts), own, TOOL_PREFIX))


# Returns: The commands launch ``got`` of ``req`` starts in turn after its first, each Haskap's
#   own and exact: what each of Haskap's programs before the entry's starts (its browser's
#   forwarder, its preview's bridge: "... -- <the rest>"), down to the entry's own command, and
#   what that starts when it is a program of the entry's own adapter
#   (adapters/<id>_adapter/shim/<name> -- <the rest>: jcode's way to the person's Google account).
def _starts(got, req: dict) -> list[list[str]]:
    argv = [str(a) for a in got.argv]
    own = [str(a) for a in (req.get("plan") or {}).get("argv") or []]
    first = len(argv) - len(own)
    if first < 0 or argv[first:] != own:
        return []
    out = [argv[i:] for i in range(1, first + 1) if argv[i - 1] == "--"]
    # (One of its starters may start another.)
    while len(own) > 3 and own[2] == "--" and Path(own[1]).parent == Path(
            got.entry.adapter_dir) / "shim":
        own = own[3:]
        out.append(own)
    return out


# Starts entries for one run. ``private_tmp`` is the host folder the run sees as /tmp;
# ``writable`` are the run's writable places (its records, worktrees and scratch).
class Broker:

    # ``machines`` gives a stand-in machine's transport by its id, for tests (default: the
    # machine's Incus, harness.machines.placement); ``remote_root`` is Haskap's folder on a
    # stand-in (default ~/.cache/haskap-remote). ``dials_home``: this broker is Haskap's in a
    # Mac's Linux VM (harness.machines.vm_guest), whose jails' preview bridges dial home to the
    # Mac through the VM's SSH session (a launch's preview_socket), as a machine's do.
    # ``keys_ca``: on a saved machine run from Windows (harness.machines.machine_guest), the
    # folder of the run's KeyGate's authority (intercept.KeyGate.write_ca, made on the
    # computer the run belongs to, where the gate is): its jails hold placeholders for the
    # accounts' keys, and their way out goes home through that gate, so their TLS clients trust
    # its authority (bound at intercept.KEYS_CA_INSIDE), as a machine's jail does; "" for none.
    # ``own_docker``: this broker is Haskap's on a saved machine run from Windows (a session's
    # guest there): the machine is the sandbox boundary, so an entry's appliance (sandbox.needs
    # "machine-appliance") runs on the machine's own Docker as a machine's agent runs it for a
    # remote launch (_appliance_here).
    def __init__(self, path: Path, *, private_tmp: Path, writable: list[Path],
                 base: Path | None = None, machines=None, remote_root: str = "",
                 dials_home: bool = False, keys_ca: str = "", own_docker: bool = False) -> None:
        self.path = Path(path)
        self.dials_home = dials_home
        self.own_docker = own_docker
        self.keys_ca = keys_ca
        self.machines = machines
        self.remote_root = remote_root
        self.private_tmp = Path(private_tmp).resolve()
        self.writable = [Path(w).resolve() for w in writable]
        self.base = base
        self._srv: socket.socket | None = None
        self._closed = threading.Event()
        self._procs: set[subprocess.Popen] = set()
        # macOS: each running jail's policy mark (macos_jail.MacJail.mark), by its process.
        self._marks: dict = {}
        # The virtual displays of entries still running (harness.runtime.display).
        self._displays: set = set()
        # The launches command() built for a caller that runs the jail itself (tests, checks):
        # what they started (a container daemon, a stack) is torn down by stop().
        self._commanded: list = []
        # Folders made for this run's entries that hold the person's data (the chosen sites'
        # sign-ins: _browser_signins), removed by stop().
        self._scrub: list[Path] = []
        self._lock = threading.Lock()

    # Listens on the broker's socket (owner-only), made in a private 0700 folder beside it
    # and moved into place, so no process-wide umask is changed.
    def start(self) -> Broker:

        if sys.platform == "win32":
            srv = winsock_unix.unix_listen(str(self.path), 16)
        else:
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            with file_lock.temporary_folder(prefix=".hb-", dir=self.path.parent) as d:
                os.chmod(d, 0o700)
                made = Path(d) / "b.sock"
                srv.bind(str(made))
                os.chmod(made, 0o600)
                file_lock.replace(made, self.path)
            sock_compat.no_files(srv)
            srv.listen(16)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True, name="entry-broker").start()
        return self

    # Stops accepting, stops every entry still running, and tears down what command() started.
    def stop(self) -> None:
        self._closed.set()
        if self._srv is not None:
            # Shut down first: a closed listener does not wake a thread blocked in accept().
            served.close(self._srv)
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            self._end(p)
        with self._lock:
            screens = list(self._displays)
        for d in screens:
            self._close_display(d)
        with self._lock:
            built, self._commanded = self._commanded, []
        for launch in built:
            launch.unmake()
        with self._lock:
            scrub, self._scrub = self._scrub, []
        for d in scrub:
            file_lock.rmtree(d, ignore_errors=True)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    # Returns: A place, not yet made, for a folder of this run its entries must not find in their /tmp:
    #   beside the run's own; where that is the computer's own /tmp (a broker serving runs that share
    #   it: nothing may be made beside that), in a private folder there, which no jail shows. stop()
    #   removes it.
    def _beside_tmp(self, kind: str) -> Path:
        import secrets
        import tempfile

        parent = self.private_tmp.parent
        name = f"{self.private_tmp.name or 'tmp'}.{kind}-{secrets.token_hex(4)}"
        if os.access(parent, os.W_OK):
            out = made = parent / name
        else:
            made = Path(tempfile.mkdtemp(prefix=f"haskap-{kind}-", dir=self.private_tmp))
            out = made / name
        with self._lock:
            self._scrub.append(made)
        return out

    # Returns: (the jail arguments, the environment) giving pack ``pack`` the sign-ins the person
    #   chose for it (its adapter folder's browser_signins.prepare), made in a private folder
    #   beside the run's /tmp that stop() removes; ([], {}) when none were chosen or they cannot
    #   be read now.
    def _browser_signins(self, pack, home: Path) -> tuple[list[tuple[str, ...]], dict[str, str]]:
        import sqlite3

        from harness.entries import setup

        mod = setup.signins_module(pack)
        if mod.chosen(pack.id) is None:
            return [], {}
        out = self._beside_tmp("browser-signins")
        try:
            return mod.prepare(pack.id, out, home)
        except (OSError, ValueError, sqlite3.Error):
            # (The run goes on without them, as on a computer without that browser: its import
            # says it finds none. Its Setup says why when the person looks: choose() checks.)
            file_lock.rmtree(out, ignore_errors=True)
            return [], {}

    # Stops display ``d`` and forgets it.
    def _close_display(self, d) -> None:
        with self._lock:
            self._displays.discard(d)
        d.close()

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    # The host path of a socket the run named by its own view of /tmp.
    def _tmp_path(self, raw: str) -> Path:
        if not raw.startswith("/tmp/"):
            raise Refused(f"a socket must be in the run's private /tmp: {raw}")
        p = (self.private_tmp / raw[len("/tmp/"):]).resolve()
        if self.private_tmp not in p.parents:
            raise Refused(f"a socket must be in the run's private /tmp: {raw}")
        return p

    # Returns: The mounts that make ``login`` (a launch's LaunchPlan.login_shell) this user's
    #   login shell in its jail: Haskap's in-jail helpers read-only, and a passwd of the run's
    #   own (host_view.identity_files) naming it, bound over /etc/passwd.
    #   On a machine: the helpers only (shipped there like any tree); the passwd naming it is
    #   written there, for the machine's own user (_Launch.login_shell,
    #   harness.entries.remote_agent), and the checked shell asks the run's risk service
    #   through its tunnel home, as every hook there does.
    # Errors: Refused unless ``login`` is exactly Haskap's checked shell or its confined shell
    #   (adapters/_shared/host_agents.checked_shell_text, confined_shell_text), named "bash",
    #   in a folder the launch seals read-only, so nothing in the jail can change what it
    #   runs.
    def _login_shell(self, name: str, login: str, shared: Path, plan: dict,
                     remote: bool) -> list[tuple[str, str, str]]:

        from adapters._shared import host_agents
        from harness.runtime import host_view

        named = Path(login)
        if not named.is_absolute() or named.name != "bash" or any(c in login for c in ":\n"):
            raise Refused(f"{name}'s login shell {login!r} is not Haskap's checked shell")
        real = _real(login)
        sealed = [_real(str(s)) for s in plan.get("sealed") or []]
        if not _within(real, sealed):
            raise Refused(f"{name}'s login shell must be in a folder it seals read-only")
        try:
            text = real.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise Refused(f"{name}'s login shell {login} cannot be read") from None
        if text not in (host_agents.checked_shell_text(shared), host_agents.checked_shell_text(),
                        host_agents.confined_shell_text(shared),
                        host_agents.confined_shell_text()):
            raise Refused(f"{name}'s login shell {login} is not Haskap's checked shell")
        helpers = shared.resolve()
        if remote:
            return [("--ro-bind", str(helpers), str(helpers))]
        files = host_view.identity_files(self._beside_tmp("login"), shell=login)
        return [("--ro-bind", str(helpers), str(helpers)),
                ("--ro-bind", str(files["passwd"]), "/etc/passwd")]

    # Returns: The folders on this computer a program of some jail may be writing in now: the
    #   run's writable places, the /tmp it sees, and the homes Haskap keeps for entries (one the person moved
    #   elsewhere, with a link in its place, where it really is).
    def _shared_roots(self) -> list[Path]:
        from harness.entries import homes
        from harness.paths import data_dir

        kept, moved = (data_dir() / homes.FOLDER).resolve(), []
        with contextlib.suppress(OSError), os.scandir(kept) as found:
            for link in (e.path for e in found if e.is_symlink()):
                # (One that leads round to itself stands for no home.)
                with contextlib.suppress(OSError, RuntimeError):
                    moved.append(Path(link).resolve())
        return [*self.writable, self.private_tmp, kept, *moved]

    # Makes the empty folder ``d`` a cover needs in one of the shared folders or of the places ``rw``
    #   its jail writes: a program of another jail may be writing there, so no link is followed.
    # Returns: (that folder, d's place in it), as _Launch.made keeps it.
    # Errors: OSError when it is there, or cannot be made.
    def _make_cover(self, d: Path, rw: list[Path]) -> tuple[Path, str]:
        top = next((r for r in (*self._shared_roots(), *rw) if r in d.parents), d.parent)
        rel = d.relative_to(top).as_posix()
        with anchored.parent_of(top, rel) as (at, name):
            anchored.mkdir_at(at, name)
        return top, rel

    # Returns: The jail command, the environment it was asked for (credentials still to be
    #   stripped by the caller, subprocess_env) and the grant tokens in it that pass. An
    #   entry that needs a display is given ``display`` (made by ``display_for``, started by
    #   the caller before the jail).
    #   On macOS the environment is the one its program is given (each place its jail shows
    #   elsewhere named where it really is: macos_jail.MacJail.rewrite_env), and its way out
    #   carries any connection from this Mac's loopback: the caller starts the jail itself, so
    #   this broker cannot tell the jail's own processes from another program's (a launch over
    #   the broker's socket does, by the process it started).
    # Errors: Refused naming what is not allowed, or a need this computer cannot give.
    def command(self, req: dict, *, display=None, browser=None
                ) -> tuple[list[str], dict[str, str], dict[str, str]]:
        got = self._launch(req, display=display, browser=browser)
        with self._lock:
            self._commanded.append(got)
        cmd = got.cmd()
        if got.win is not None:
            # A requested exec record needs the same process tracking as a launch over
            # the socket. It also handles taskkill for tools stopping their own children.
            if req.get("exec_record"):
                self._exec_guard(got, req, cmd)
            else:
                self._windows_needs(got, req)
            got.win.plan["inherit_env"] = True
            got.win.plan["aliases"] = [list(a) for a in got.win.aliases]
            got.win.write_plan(None)
        if got.mac is not None and got.mac.relay is not None:
            got.mac.relay.open_to_this_mac()
        if browser is not None and got.mac is not None:
            browser.open_to_this_mac()
        return cmd, got.program_env(got.env), got.tokens

    # Returns: The checked launch of ``req`` (command's checks); ``remote`` for a run on a
    #   machine, where what only this computer can give is refused (a display, a
    #   container root, a plan's own sign-in) and the GPU is the machine's (added there). An
    #   entry that needs a browser is given ``browser`` (made by ``browser_for``, started by
    #   the caller before the jail): it runs on this computer, also for a run on a
    #   machine, whose jail reaches it through the tunnel home.
    # Errors: Refused, as command.
    def _launch(self, req: dict, *, display=None, remote: bool = False,
                browser=None, waits=lambda _report: None, stop=lambda: False) -> _Launch:
        entry = registry.get(str(req.get("entry") or ""), self.base)
        if entry is None:
            raise Refused(f"no catalog entry {req.get('entry')!r}")
        for one in (entry, registry.get(str(req["pack"]), self.base) if req.get("pack") else None):
            # One of the person's custom entries: only as they approved it, checked here too
            # whatever the run says.
            if getattr(one, "custom", False) and (why := one.source_refusal()):
                raise Refused(why)
        # What a custom entry sees as the home it keeps: its project's own (harness.entries.project_homes).
        kept_home = _given_home(entry, req)
        # Its adapter's own code in a sandbox (harness.custom_entries.confined): none of the
        # network, accounts and needs its runs have.
        helper = bool(req.get("helper") and req.get("sender") and getattr(entry, "custom", False))
        if helper:
            from harness.custom_entries import confined

            entry = confined.helper_entry(entry)
        installed = install.installed(entry)
        if installed is None and helper:
            # (Installed in this computer's Linux VM: only its adapter's code is asked here.)
            installed = entry.adapter_dir
        if installed is None:
            raise Refused(install.not_installed(entry))
        plan = req.get("plan") or {}
        if kept_home is not None and not sys.platform.startswith("linux") and not remote:
            # (No jail there shows a folder at another's place: what it names says where the folder is.)
            plan = kept_home.spelled(plan)
        argv = [str(a) for a in plan.get("argv") or []]
        if not argv:
            raise Refused("nothing to start")
        # (On a machine: its own programs' folders there, _Launch.machine_own.)
        machine_own: list[dict] = []
        pack_homes: list[Path] = []
        from harness.paths import harness_root

        shared = (self.base or harness_root()) / "adapters" / "_shared" / "injail"
        readable = [installed.resolve(), entry.adapter_dir.resolve(), shared.resolve(),
                    *self.writable]
        if entry.source_dir is not None:
            readable.append(entry.source_dir.resolve())
        if helper:
            readable += confined.helper_reads(entry)
        if getattr(entry, "custom", False):
            # (Haskap's pinned Node, for one that brings none of its own.)
            from harness.custom_entries import confined

            node = confined.shared_node(installed)
            readable += [node] if node is not None else []
        if (entry.adapter_dir / "extraction").is_dir():
            # What its extracted agent readies images with (harness.host.extracted): Haskap's own
            # Pillow and interpreter, read-only.
            from harness.extract import images

            readable += images.program(Path())[1]
        if req.get("pack"):
            # A skill pack run on this entry as its host: the pack's skill folders (and on
            # Claude Code its own plugin agents and hooks), read-only (harness.entries.packs),
            # only for a listed pack this entry hosts.
            readable += [p for _n, p in _pack_skills(str(req["pack"]), entry.id, self.base)]
        # An entry whose own client runs the person's local model in its process (manifest
        # models.local_inference): the local models Haskap installed, read-only.
        if getattr(getattr(entry.manifest, "models", None), "local_inference", False):
            from harness.local_llm import catalogue as local_catalogue
            from harness.runtime import toolchains as _toolchains

            root = _toolchains.install_root()
            if root.is_dir():
                readable += [p.resolve() for p in root.glob(f"{local_catalogue.MODEL_PREFIX}*")
                             if p.is_dir()]
        # An orchestrator's sub-agents (manifest ``agents``): each host agent's pinned
        # installation, read-only (adapters/_shared/host_agents.py).
        for host in getattr(entry.manifest, "agents", ()):
            sub = registry.get(host, self.base)
            sub_dir = install.installed(sub) if sub is not None else None
            if sub_dir is not None:
                readable.append(sub_dir.resolve())
                # Its adapter's own files its launch binds read-only (OpenCode's plugin,
                # pi's extension).
                readable.append(sub.adapter_dir.resolve())
                # The interpreter its environment was made from (its python is a link to it).
                sub_python = install.interpreter_root(sub_dir)
                if sub_python is not None:
                    readable.append(sub_python.resolve())
                # And what its pinned binary runs with on Windows (a hosted GitHub Copilot
                # CLI's PowerShell 7 and Node).
                readable += _windows_companions(sub)
        # And one of those in a jail of its own (harness.entries.agent_jails), the other way round:
        # the installation of the orchestrator that leads it, whose own command line it may report
        # with, and its pinned source, whose own hooks for that agent it may be given.
        lead = registry.get(str(req["leads"]), self.base) if req.get("leads") else None
        if lead is not None and entry.id in (getattr(lead.manifest, "agents", ()) or ()):
            lead_dir = install.installed(lead)
            readable += [d.resolve() for d in (lead.adapter_dir, lead.source_dir) if d is not None]
            if lead_dir is not None:
                lead_python = install.interpreter_root(lead_dir)
                readable += [lead_dir.resolve(), *([lead_python.resolve()] if lead_python else ())]
        # A pack that gives its host an engine's programs (harness.entries.packs.tools): its
        # installation read-only, and a link per program first on PATH.
        pack_entry, pack_mounts = _pack_tool_mounts(req, self.base)
        # (Windows: each tool that is no .exe of its name, a program of its own; by the path of
        # the tool's own file, for its settings that name it, below.)
        tool_programs: dict[str, str] = {}
        if sys.platform == "win32" and pack_entry is not None:
            pack_mounts = _windows_tool_programs(pack_entry, pack_mounts, self.private_tmp,
                                                 tool_programs)
        writable = list(self.writable)
        if req.get("signin") and entry.manifest.sandbox.signin and remote:
            raise Refused(f"{entry.manifest.name} uses the plan's own sign-in, which never "
                          "leaves this computer: it runs on this computer on that plan")
        if req.get("signin") and entry.manifest.sandbox.signin:
            # Its own plan sign-in, for the plan's own client on that plan (named here,
            # never by the run): the folder of Claude Code's stored sign-in alone. Never a
            # configuration folder: what one run wrote there would start in the next.
            writable.append(_signin_dir(entry.manifest.sandbox.signin).resolve())
        # The home it keeps across its runs (manifest sandbox.home: what it learns), named
        # here, never by the run.
        writable += _homes(entry, kept_home)
        # (And read-only where its run binds part of it so: the project's own dependencies
        # installed there, adapters/_shared/project_deps.py.)
        readable += _homes(entry, kept_home)
        # What Haskap put beside that home for it (harness.entries.homes.given): its runner says what
        # of it a run reads, and what it writes.
        writable += _kept_programs(entry)
        readable += _kept_programs(entry)
        # Its optional data sets that are here (install.optional_data: fetched when a run
        # asked for them), read-only.
        for name in getattr(getattr(entry.manifest, "install", None), "optional_data",
                            None) or {}:
            ready = install.optional_ready(entry, name)
            if ready is not None:
                readable.append(ready.resolve())
        # The stored sign-in it gets is the one every Claude Code of the account uses: it holds
        # it while it may renew it (harness.entries.signin_hold), as Haskap's own do.
        holds_signin = bool(req.get("signin") and entry.manifest.sandbox.signin == "claude-code"
                            and not remote)
        for name in getattr(getattr(entry.manifest, "install", None), "toolchains", ()) or ():
            # A pinned tool it names (install.toolchains), read-only.
            from harness.runtime import toolchains

            readable.append(toolchains.pinned_tool_home(name).resolve())
        # What its pinned binary runs with on Windows, read-only.
        readable += _windows_companions(entry)
        if getattr(getattr(entry.manifest, "install", None), "toolchain", "") == "claude-code":
            # On a Mac the pinned Claude Code is the native one (harness.subscription.
            # native_claude: Haskap's own copy, or the official install), read-only: the
            # folder its program really is in, which is what its adapter binds.
            from harness.subscription import native_claude

            found = native_claude.installed()
            if found and found.get("binary"):
                readable.append(Path(found["binary"]).resolve().parent)
        interpreter = install.interpreter_root(installed)
        if interpreter is not None:
            # The interpreter its installed environment was made from (its python is a
            # link to it), read-only.
            readable.append(interpreter.resolve())
        if sys.platform == "win32":
            # Windows' stand-ins for the system programs a Linux jail has in /bin and /usr/bin,
            # read-only: the pinned BusyBox (its sh) and this PC's git.
            readable += _windows_system_folders()
        # Each path is checked where it really is (links resolved), and bound there at the
        # path the run named, so links inside the entry's installation still lead to it.
        def real(path) -> Path:
            try:
                return _real(str(path if kept_home is None else kept_home.real(Path(os.path.normpath(str(path))))))
            except ValueError as exc:
                raise Refused(str(exc)) from exc

        ro_named = [(Path(str(p)), real(p)) for p in plan.get("ro") or []]
        rw_named = [(Path(str(p)), real(p)) for p in plan.get("rw") or []]
        home_covers: list[tuple[str, ...]] = []
        if kept_home is not None:
            ro_named, rw_named, home_covers = _home_mounts(kept_home, ro_named, rw_named)
        # Wherever the run binds Haskap's in-jail helpers, their native form too, read-only at
        # its own path (the commands adapters/_shared/injail/helper_bin.py builds start it).
        from adapters._shared.injail import helper_bin

        native = helper_bin.binary(shared / "pretooluse_hook.py")
        if native and any(r == shared.resolve() for _n, r in ro_named):
            readable.append(_real(native))
            ro_named.append((Path(native), _real(native)))
        ro, rw = [r for _n, r in ro_named], [r for _n, r in rw_named]
        why = _RULES.places(entry.manifest.name, *([_place(p) for p in places]
                                                   for places in (ro, readable, rw, writable)))
        if why is not None:
            raise Refused(why)
        chdir = real(plan.get("chdir") or "")
        if not _within(chdir, [*ro, *rw]):
            raise Refused(f"its working directory {chdir} is not one it may use")
        if not _command_allowed(argv[0] if kept_home is None else str(kept_home.real(Path(argv[0]))), [*ro, *rw]):
            raise Refused(f"its command {argv[0]} is not in what it may run")
        # Its one way out: the socket the run made (the proxy relay, or a gate), behind the
        # in-jail forwarder; none at all for an entry that calls no model and reaches no host
        # of its own (decided by its manifest, whatever socket the run names).
        offline = (getattr(getattr(entry.manifest, "models", None), "protocol", "") == "none"
                   and not _hosts(entry.manifest) and not _web(entry.manifest)
                   # (Nor one that reaches the person's app, network.target, or whose entry
                   # point reads the public web, EntryPoint.web: ZAP's scans and its proxy,
                   # each through the way out the run gives, by its rules.)
                   and getattr(getattr(entry.manifest, "network", None), "target",
                               "none") != "app"
                   # (Nor one that names servers on this computer, or hosts its inputs, its
                   # accounts or a look-up give: the way out holds it to exactly those.)
                   and not any(getattr(getattr(entry.manifest, "network", None), way, None)
                               for way in ("local_ports", "input_hosts", "on_request",
                                           "account_ports", "whois", "mail"))
                   and not any(getattr(p, "web", "") == "public"
                               for p in getattr(entry.manifest, "entry_points", ()) or ()))
        # (A run that names no socket gives it none: an entry point that calls no model,
        # EntryPoint.model, of an entry whose others do.)
        proxy_sock = (None if offline or req.get("no_way_out") or not req.get("proxy_socket")
                      else self._tmp_path(str(req.get("proxy_socket") or "")))
        mounts = ([("--ro-bind", str(there), str(named)) for named, there in ro_named]
                  + [("--bind", str(there), str(named)) for named, there in rw_named] + home_covers)
        # macOS only: loopback endpoints of Haskap's own services its policy is to allow
        # besides its way out (its browser relay's, which cannot be a socket bound in there).
        endpoints: list[str] = []
        login = str(plan.get("login_shell") or "")
        if login:
            # Its login shell (LaunchPlan.login_shell): Haskap's checked shell, named in a
            # passwd of its own bound over the jail's /etc/passwd, so the interactive Codex it
            # runs has every command line checked before it runs. On a machine the passwd is
            # the machine's own (a Linux one, written there), whatever this computer is.
            if sys.platform == "win32" and not remote:
                raise Refused(f"{entry.manifest.name} needs Haskap's checked shell as its login "
                              "shell, which Windows has no form for (a Windows program's shell "
                              "is not read from /etc/passwd)")
            if sys.platform == "darwin" and not remote:
                # The shell comes from a passwd shown over the system's own. macOS reads this
                # user's shell from Open Directory, not /etc/passwd, and a Seatbelt policy can
                # show no file at another place, so the program would keep the owner's shell
                # and run commands Haskap never checked.
                raise Refused(f"{entry.manifest.name} needs Haskap's checked shell as this "
                              "user's login shell, which macOS cannot be shown (its account "
                              "database is not /etc/passwd)")
            mounts += self._login_shell(entry.manifest.name, login, shared, plan, remote)
        # What its manifest needs beyond every entry's jail (harness.entries.needs), named
        # here from the manifest, never by the run: its image as the root, the GPU, a
        # display, a way out to its own hosts.
        # A skill pack's own needs (a display for its engine) are its host's run's too.
        pack_m = pack_entry.manifest if pack_entry is not None else None
        sandbox_needs = _needs(entry.manifest) + _needs(pack_m)
        # A skill pack's entry point that builds and installs an app on the person's iPhone or
        # iPad with this Mac's Xcode (EntryPoint.apple_devices), named by the run and read from
        # the pack's manifest: its Apple device grants below, and not the public web.
        apple = _apple_devices_run(req, pack_m, remote)
        if req.get("sender"):
            # A sender of its own (harness.entries.senders): none of its needs, only its plan's
            # places and the way out the run names.
            sandbox_needs = ()
        # Its optional needs (sandbox.optional_needs), given where this computer can give them,
        # else left out without refusing it.
        for x in () if req.get("sender") else (entry.manifest, pack_m):
            for need in getattr(getattr(x, "sandbox", None), "optional_needs", ()) or ():
                if need == "display":
                    if need not in sandbox_needs and _may_display(x, remote) \
                            and (remote or display is not None):
                        sandbox_needs += (need,)
                    continue
                if need in sandbox_needs or remote or not sys.platform.startswith("linux") \
                        or (x is entry.manifest and plan.get("no_container_daemon")):
                    continue
                from harness.entries import needs as opt_needs

                if not opt_needs.problem(need):
                    sandbox_needs += (need,)
        # On a machine a display is an X server of its own there (harness.entries
        # .remote); a container root is given only on this computer so far.
        if remote and "container" in sandbox_needs:
            raise Refused(f"{entry.manifest.name} needs {_NEED_WORDS['container']}, which "
                          "Haskap gives only on this computer so far")
        if sys.platform in ("darwin", "win32") and not remote:
            # On a Mac (and on Windows) every need is given only where this computer can give it
            # (harness.entries.needs.problem, "" when it can): a browser is (the verified
            # Chrome under Seatbelt's Chrome policy), and a need that gets a macOS form later
            # passes here and is then given below exactly as on Linux. Nothing is left out. A
            # launch on a machine is given its needs there (support._machine_gap said which a
            # machine gives), not this computer's.
            from harness.entries import needs as mac_needs

            for need in (*sandbox_needs, *(("gpu",) if mac_needs.gpu_mode(entry.manifest)
                                           == "required" else ())):
                if need in mac_needs.NEEDS and (why := mac_needs.problem(need)):
                    raise Refused(f"{entry.manifest.name} {why}")
            for m in (entry.manifest, *((pack_m,) if pack_m is not None else ())):
                if why := mac_needs.network_problem(m, web=not apple):
                    raise Refused(f"{m.name} {why}")
        root, image_env = _container_root(entry.manifest)
        env = {**image_env, **_time_zone(bool(remote)), **{str(k): str(v) for k, v in (plan.get("env") or {}).items()}}
        if "PATH" not in env and sys.platform == "win32" and not remote:
            # The system's program folders, as a Linux jail's /usr/bin and /bin are: on this
            # Windows PC its System32 (and BusyBox's POSIX names), so a shell that looks a
            # command up on PATH alone (PowerShell, as Claude Code's PowerShell tool runs every
            # command) finds cmd, where /usr/bin:/bin names nothing.
            from adapters._shared.jail_path import jail_path

            env["PATH"] = jail_path()
        env.setdefault("PATH", "/usr/bin:/bin")
        # ONNX Runtime's own telemetry (the 1DS upload its Linux wheels carry from 1.31, to
        # Microsoft's events host) off for every entry, by its own switch: an entry that reads
        # the public web would otherwise send it out through its way out.
        env.setdefault("ORT_DISABLE_TELEMETRY", "1")
        if sys.platform == "win32" and proxy_sock is not None and not remote:
            # Windows: where its way out listens, as the jail rewrites it in the environment
            # (its loopback is this computer's, so the port is the jail's pick): read by what
            # names the proxy in a file the jail does not rewrite (an orchestrator's agents'
            # wrappers, adapters/_shared/host_agents.PROXY_ADDR_ENV).
            env[PROXY_ADDR_ENV] = f"127.0.0.1:{PROXY_PORT}"
        # The third-party accounts its skill pack declares (manifest accounts: an itch.io key
        # for butler, a lab platform's token) that the person connected in the pack's Setup
        # (harness.entries.accounts), under each tool's own variable. They pass to the jail as
        # the grant tokens do, beside the stripped environment (never in argv or env, which
        # strip any credential), and only on this computer: they never go to a machine, whose
        # jail is given a placeholder for each (machine_keys, below).
        pack_secrets: dict[str, str] = {}
        if pack_m is not None and pack_m.pack is not None and pack_m.accounts and not remote:
            from harness.entries import accounts as entry_accounts

            pack_secrets = entry_accounts.env_for(pack_m)
            # (Not those its host's jail is given nothing of: pack.accounts_apart.)
            for a in pack_m.pack.accounts_apart:
                for f in entry_accounts.ACCOUNTS[a].fields:
                    pack_secrets.pop(f.env, None)
        # (One whose key stays out of the jail here too is given as on a machine: _kept_keys.)
        if pack_m is not None and pack_m.pack is not None:
            # Its tools' own settings (manifest pack.env, with this platform's platform_env,
            # checked to be none of Haskap's or a control's), never over one the host set; "{install}" in one is its read-only
            # installation, "{source}" its pinned source, "{home}" the run's home, for a file in a
            # folder it keeps there (a TeX tree of its own, TEXMFHOME). One that is a path in its
            # installation which this platform's installation does not have (a browser pinned
            # for Linux x86-64 only) is not set, so the tool looks where it always does.
            # Its optional data sets that are here (fetched on a run of it that needed them:
            # harness.entries.run), read-only at their own paths, for its tools to load.
            for name in getattr(pack_m.install, "optional_data", None) or {}:
                ready = install.optional_ready(pack_entry, name)
                if ready is not None:
                    mounts.append(("--ro-bind", str(ready.resolve()), str(ready.resolve())))
            inst = None
            common = _kept_common(pack_entry) if req.get("kept_common") and not remote else {}
            for k, v in packs_mod.settings(pack_m).items():
                optional = re.fullmatch(r"\{optional:([a-z0-9][a-z0-9_-]{0,63})\}(/.*)?", v)
                if optional:
                    # The folder of one of its optional data sets (install.optional_data),
                    # when it is here (fetched on a run that needed it: harness.entries.run,
                    # bound read-only below); not set while it is not.
                    ready = install.optional_ready(pack_entry, optional.group(1))
                    if ready is None:
                        continue
                    v = str(ready.resolve()) + (optional.group(2) or "")
                if "{home}" in v and remote:
                    continue    # (a folder kept on this computer: a machine's run has none)
                # (A folder every project's runs have, which the run's task asks for, is at its own path.)
                v = common.get(v.removeprefix("{home}/"), v) if v.startswith("{home}/") else v
                v = v.replace("{source}", str(pack_entry.source_dir)).replace(
                    "{home}", env.get("HOME") or os.path.expanduser("~"))
                if "{install}" in v:
                    inst = inst or install.installed(pack_entry)
                    if inst is None:
                        raise Refused(f"{pack_m.name} is not installed as pinned")
                    whole = v.startswith("{install}/") and v.count("{install}") == 1
                    v = v.replace("{install}", str(inst.resolve()))
                    if whole:
                        v = _windows_build(v)
                        # On Windows a setting naming one of its tools that is a script
                        # (Agent Skills' Chrome for axe's ChromeDriver and pa11y's Puppeteer,
                        # which start it as a program) names that tool's program instead.
                        v = tool_programs.get(_program_key(v), v)
                    if whole and not Path(v).exists():
                        continue
                env.setdefault(k, v)
            # The companion packs it uses where the person installed them (pack.companions:
            # the Android SDK for Game Dev Skills' Godot), their tools after its own and their
            # settings never over its own.
            # A companion's own account with its vendor (its pack.account: SteamCMD's Steam
            # folder) is given as its own runs are, on this computer only.
            # Programs of the person's own (pack.own_programs: Unity's editors, Unreal Engine),
            # the pack's and its companions', from the folders the person named, read-only at
            # their own paths; on a machine the machine's folders at those paths, checked and
            # bound there by its agent (machine_own).
            jail_home = Path(env.get("HOME") or os.path.expanduser("~"))
            own_path: list[str] = []
            more, companion_env = _companions(pack_entry, self.base, pack_mounts,
                                              home=None if remote else jail_home,
                                              path=own_path,
                                              machine_own=machine_own if remote else None,
                                              project=str(req.get("project") or ""))
            pack_mounts = [*pack_mounts, *more]
            for k, v in companion_env.items():
                env.setdefault(k, v)
            if pack_m.pack.home_links:
                # The folders of its installation its skills name by a path under the home
                # (pack.home_links: gstack's ~/.claude/skills/gstack), each a link there,
                # read-only with the installation its tools bind.
                pack_mounts = [*pack_mounts, *_home_links(pack_entry, jail_home)]
            if pack_m.pack.keeps:
                # What its scripts keep for a later run under the home (pack.keeps), from the
                # home Haskap keeps for the pack; a machine is sent it, and what the run there
                # changed is put in it (harness.entries.brought_home).
                mounts += _kept_mounts(pack_entry, jail_home, str(req.get("project") or ""))
                pack_homes = _homes(pack_entry)
                mounts += [("--bind", at, at) for at in common.values()]
            if pack_m.pack.own_programs and not remote:
                more, own_env, its_path = _own_program_mounts(pack_entry)
                pack_mounts = [*pack_mounts, *more]
                own_path[:0] = its_path
                for k, v in own_env.items():
                    env.setdefault(k, v)
            elif pack_m.pack.own_programs:
                given_there, own_env, its_path = _own_programs_for_machine(pack_entry)
                machine_own[:0] = given_there
                own_path[:0] = its_path
                for k, v in own_env.items():
                    env.setdefault(k, v)
            if own_path:
                env["PATH"] = os.pathsep.join([*dict.fromkeys(own_path), env["PATH"]])
            if pack_m.pack.browser_signins and not remote:
                # The sign-ins of the sites the person chose from a browser on this computer, as
                # its cookie import reads them (its adapter's browser_signins.py): a copy of
                # those cookies alone under the run's own key, read-only at that browser's place
                # under the home, removed when the run ends. A machine's run has none.
                more, signin_env = self._browser_signins(pack_entry, jail_home)
                pack_mounts = [*pack_mounts, *more]
                env.update(signin_env)
            if pack_m.pack.account is not None and not remote:
                # Its own account with its vendor (harness.entries.vendor_signins): Haskap's folder
                # for it, read-write in the jail at its own path, its tools pointed at it by
                # their own settings. The sign-in stays on this computer: a machine's run has
                # none, and its tools work signed out.
                more, account_env = _account_mounts(pack_m.id, pack_m.pack.account, jail_home,
                                                    project=str(req.get("project") or ""))
                mounts += more
                for k, v in account_env.items():
                    env.setdefault(k, v)
        if pack_m is not None and pack_m.pack is not None and pack_m.pack.libraries:
            # The libraries its tools' builds link against (manifest pack.libraries): their
            # pkg-config files and the libraries themselves, read-only in its installation
            # (bound below), searched after any the host's environment names.
            env.update(_library_paths(pack_entry, env))
        if pack_m is not None and pack_m.pack is not None and pack_m.pack.workdir \
                and pack_m.pack.workdir.links:
            # Its working copy's installed packages: bound read-only from its installation
            # at their places in the copy (named by its manifest; the copy is in a folder the
            # run may write), so nothing in the copy links out of it.
            mounts += _workdir_mounts(pack_entry, str(req.get("workdir") or ""), rw)
        if pack_m is not None and pack_m.pack is not None and pack_m.pack.clients:
            # The host agents' clients its scripts start as commands (pack.clients: skill-
            # creator's `claude -p`, second-opinion's `codex exec`), under Haskap's controls, on
            # the pack's tool route.
            if remote:
                raise Refused(f"{pack_m.name}'s scripts start a pinned host agent's client, "
                              "which Haskap gives only on this computer so far")
            more, client_env = _client_mounts(pack_entry, self.base, env=env,
                                              home=self._beside_tmp("nested-codex"))
            if sys.platform == "win32":
                # (Each a program of its name there, which runs its wrapper: Windows runs only
                # an .exe by name.)
                more = _windows_tool_programs(pack_entry, more, self.private_tmp)
            pack_mounts = [*pack_mounts, *more]
            env.update(client_env)
        if pack_mounts:
            from harness.entries.packs import TOOLS_INSIDE

            mounts += pack_mounts
            from harness.entries.packs import python_bin

            # Its own Python environment's bin (pack.python) first, then its tools before it.
            pybin = python_bin(pack_entry, install.installed(pack_entry))
            if pybin is not None:
                env["PATH"] = os.pathsep.join([pybin, env["PATH"]])
                if pack_entry.manifest.pack.python_source:
                    env["PYTHONPATH"] = str(pack_entry.source_dir.resolve())
                if sys.platform == "win32" and not remote:
                    # Its scripts' output in UTF-8, as in a Linux jail's C.UTF-8 locale: on
                    # Windows Python would write a pipe in the ANSI code page and stop at the
                    # first character it has not (a check mark, a CJK title).
                    env.setdefault("PYTHONUTF8", "1")
                # On this computer's NVIDIA GPU, when its manifest takes the GPU: each GPU
                # environment of its own (install.environments with gpu) installed on this
                # first run given the GPU when it is not yet, each layer of them (layered)
                # before it on PATH; the CPU one if that fails. One that is not a layer (a
                # skill's own CUDA stack, DiffDock's ESMFold) is where its brief names it.
                for gpu_env in (install.gpu_environments(pack_entry)
                                if not remote and _gpu_mounts(pack_entry.manifest) else ()):
                    try:
                        layer = install.gpu_environment(pack_entry,
                                                        install.installed(pack_entry), gpu_env)
                    except install.InstallError:
                        layer = None
                    if layer is not None and \
                            pack_entry.manifest.install.environments[gpu_env].layered:
                        env["PATH"] = os.pathsep.join([str(install.venv_bin(layer)), env["PATH"]])
            if any(m[0] == "--symlink" for m in pack_mounts):
                env["PATH"] = os.pathsep.join(_with_tools(env["PATH"].split(os.pathsep),
                                                          pack_mounts, pybin))
        if pack_m is not None and pack_m.pack is not None and pack_m.pack.checkout is not None \
                and not remote:
            # Its checkout kept across its runs (pack.checkout: godogen_assets' tools, made by
            # the run before its host starts), after its GPU environments were installed
            # above, so a link to one that is here now is bound.
            mounts += _checkout_mounts(pack_entry, env)
        if not remote:
            # On a machine its GPU is the machine's, found there (remote_agent).
            mounts += _gpu_mounts(entry.manifest) or (_gpu_mounts(pack_m) if pack_m else [])
        if "display" in sandbox_needs and remote:
            # Its X server is started on the machine, its socket bound in there.
            from harness.runtime import display as display_mod

            env["DISPLAY"] = f":{display_mod.NUMBER}"
        elif "display" in sandbox_needs:
            if display is None:
                raise Refused(f"{entry.manifest.name} needs a virtual display, and none was "
                              "started for it")
            mounts += display.mounts()
            env.update(display.env())
        if "browser" in sandbox_needs:
            # Its browser (harness.runtime.browser_relay): the relay's socket, served on
            # loopback inside the jail by a forwarder of its own, the entry's command behind it.
            if browser is None:
                raise Refused(f"{entry.manifest.name} needs a browser, and none was started "
                              "for it")
            # (Its forwarder to the browser natively where the binary is chosen for it; on a
            # machine, or in a container's root, its Python.)
            browser_native = helper_bin.binary(FORWARDER) if not remote and root is None else None
            if sys.platform == "darwin":
                # On a Mac a Seatbelt policy cannot hold a listener to loopback, so there is no
                # in-jail forwarder and nothing is bound in: the relay itself listens on a
                # loopback port of its own (it is up before this jail is built, so the policy
                # can name its port) and the jail is given that one endpoint besides its way
                # out. ``wrap`` is the command itself there.
                at = browser.address()
                if not at:
                    raise Refused(f"{entry.manifest.name}'s browser has no address yet: its "
                                  "relay must be started before its jail is built")
                endpoints.append(at)
            else:
                mounts += browser.mounts(browser_native)
            for k, v in browser.env().items():
                env.setdefault(k, v)
            argv = browser.wrap(argv, _system_python(), browser_native)
        # A confirmed target app on this computer's loopback (the run's network target: a
        # server the person runs here): a listener on its port in the jail's own loopback,
        # carried to the way out as a CONNECT to exactly it (injail/target_forward.py).
        # (Never one of Haskap's own in the jail: its proxy's, and the web forwarder's and DNS
        # answerer's of a jail that reads the public web, harness.platform.linux.netjail.)
        own_ports = (PROXY_PORT, jail.WEB_TCP_PORT, jail.WEB_DNS_PORT)
        forwarded: list[int] = []
        for t in req.get("target_forward") or ():
            host, port = str((t or [""])[0]), (t or [0, 0])[1]
            if host not in ("127.0.0.1", "localhost", "::1") or not _RULES.is_port(port, 1, own_ports):
                raise Refused(f"its target app to forward is not a loopback port: {t!r}")
            if not str(req.get("proxy_socket") or ""):
                raise Refused("its target app is reached through its way out, and it has none")
            forwarded.append(port)
        # A relay of its own natively where the binary is chosen for it (Linux, built and current:
        # adapters/_shared/injail/helper_bin.py), bound read-only at its own path; on a machine,
        # its Python.
        def relay_start(script: str) -> list[str]:
            native = helper_bin.binary(script) if not remote else None
            if native and ("--ro-bind", native, native) not in mounts:
                mounts.append(("--ro-bind", native, native))
            return [native] if native else [_system_python(), "-I"]

        if forwarded and sys.platform == "win32" and not remote:
            # Windows: a container shares this computer's ports, so the target's own is the
            # target's: the forwarder listens on another the jail picks for each
            # (JailSpec.loopback_ports, told to it by HASKAP_LOOPBACK_PORTS), and the launch's
            # debugger carries each connection its programs make to the target's own port there
            # (harness.platform.windows.windows_mail_calls), so they are told the target's real address,
            # as without Haskap; it CONNECTs to the target's own, through its way out by
            # host:port, which the jail rewrites to where its way out listens.
            fwd = str(shared / "target_forward.py")
            mounts.append(("--ro-bind", fwd, fwd))
            argv = [_system_python(), "-I", fwd, "--way-out", f"127.0.0.1:{PROXY_PORT}",
                    *(x for p in forwarded for x in ("--target", f"127.0.0.1:{p}")),
                    "--", *argv]
        elif forwarded:
            fwd = str(shared / "target_forward.py")
            mounts.append(("--ro-bind", fwd, fwd))
            argv = [*relay_start(fwd), fwd, "--way-out", str(PROXY_PORT),
                    *(x for t in req.get("target_forward") or ()
                      for x in ("--target", f"{'127.0.0.1' if t[0] == 'localhost' else t[0]}:{t[1]}")),
                    "--", *argv]
        preview_dir = str(req.get("preview_dir") or "")
        preview = None
        # On a machine, its live preview and the port its entry point exposes to this computer
        # (run.py's inbound.serve_machine_bridge): the bridge there opens connections home
        # through this socket, tunnelled home (remote.Launch.tunnels), each carrying one
        # connection in (or the ports listening there out).
        preview_sock = str(req.get("preview_socket") or "")
        preview_dial = self._tmp_path(preview_sock) if preview_sock else None
        away = remote or self.dials_home
        if preview_dial is not None and not (away and preview_dir):
            raise Refused("a preview's socket home is for a jail on a machine or in a Mac's "
                          "Linux VM, with its preview's bridge")
        if preview_dir and (not away or preview_dial is not None) and (
                entry.manifest.shows_preview() or (
                    pack_m is not None and pack_m.sandbox.preview)):
            # Its live preview (manifest sandbox.preview): the bridge in its jail, in a folder of
            # the run's it may write, bound at its own path (harness.ui.previews reads it).
            # (On Windows the page is served on its AppContainer's loopback, which only the
            # container's own processes reach, the bridge among them.)
            if sys.platform == "darwin" and not remote:
                # The bridge serves the page on a port inside the jail's own network. A Mac
                # jail has none: its port would be the whole Mac's, and a Seatbelt policy
                # cannot hold a listener to loopback (macos_seatbelt.inherited_listener_rules),
                # so the page would be served to every program on this Mac.
                raise Refused(f"{entry.manifest.name} shows a live preview, which needs a "
                              "network namespace of its own for the page it serves; macOS has "
                              "none, so Haskap does not give it there")
            where = _real(preview_dir)
            if not _within(where, writable):
                raise Refused(f"its preview folder must be one it may write: {where}")
            Path(where).mkdir(parents=True, exist_ok=True)
            mounts.append(("--bind", str(where), str(where)))
            # The bridge itself, read-only at its own path, whatever the entry binds.
            bridge = str(shared / "preview_bridge.py")
            mounts.append(("--ro-bind", bridge, bridge))
            # Its own plumbing's ports (LaunchPlan.preview_exclude) are not a page for the
            # person: neither listed nor served, as Haskap's own proxy port is not.
            own = [x for p in forwarded for x in ("--exclude", str(p))]
            for p in plan.get("preview_exclude") or ():
                if not _RULES.is_port(p, 1024, ()):
                    raise Refused(f"its preview's excluded port is not a port: {p!r}")
                own += ["--exclude", str(p)]
            # Haskap's own ports in the jail: its proxy's, and the web forwarder's and DNS
            # answerer's of a jail that reads the public web (harness.platform.linux.netjail).
            if preview_dial is not None:
                mounts.append(("--bind", str(preview_dial), PREVIEW_DIAL_INSIDE))
                own += ["--dial", PREVIEW_DIAL_INSIDE]
            if sys.platform == "win32" and not remote:
                # Windows' Python has no socket.AF_UNIX: the bridge makes its socket through
                # winsock_unix, and closes itself to the jail's other programs (it holds the
                # run's grant) through confine.py, each read-only at its own path.
                from harness.runtime import winsock_unix

                unix_py = str(Path(winsock_unix.__file__).resolve())
                confine_py = str(shared / "confine.py")
                mounts += [("--ro-bind", unix_py, unix_py), ("--ro-bind", confine_py, confine_py)]
                own += ["--unix-module", unix_py, "--confine-module", confine_py]
            argv = [*relay_start(bridge), bridge, str(where),
                    "--exclude", str(PROXY_PORT), "--exclude", str(jail.WEB_TCP_PORT),
                    "--exclude", str(jail.WEB_DNS_PORT), *own, "--", *argv]
            if sys.platform == "win32" and not remote:
                preview = {"dir": str(where), "exclude": sorted(
                    {PROXY_PORT, jail.WEB_TCP_PORT, jail.WEB_DNS_PORT,
                     *(int(own[k + 1]) for k in range(len(own) - 1) if own[k] == "--exclude")})}
        inbound_dir = str(req.get("inbound_dir") or "")
        if inbound_dir:
            # Its servers the person's own services call into (manifest network.inbound:
            # Hermes Agent's webhooks): the same bridge in a folder of its own, which Haskap's
            # listeners on this computer reach (harness.entries.inbound), only for its ports.
            if not getattr(getattr(entry.manifest, "network", None), "inbound", ()):
                raise Refused(f"{entry.manifest.name} runs no server for a service to call into")
            if remote or not (sys.platform.startswith("linux") or sys.platform == "win32"):
                raise Refused(f"{entry.manifest.name}'s webhooks are carried into its jail on "
                              "Linux and Windows on this computer only")
            ports = req.get("inbound_ports") or ()
            if not ports or not all(_RULES.is_port(p, 1024, own_ports) for p in ports):
                raise Refused(f"its webhook ports are not ports it may serve: {ports!r}")
            where = _real(inbound_dir)
            if not _within(where, writable):
                raise Refused(f"its webhooks' folder must be one it may write: {where}")
            Path(where).mkdir(parents=True, exist_ok=True)
            mounts.append(("--bind", str(where), str(where)))
            bridge = str(shared / "preview_bridge.py")
            if ("--ro-bind", bridge, bridge) not in mounts:
                mounts.append(("--ro-bind", bridge, bridge))
            unix: list[str] = []
            if sys.platform == "win32":
                # Windows' Python has no socket.AF_UNIX: the bridge makes its socket through
                # winsock_unix, and closes itself through confine.py, each read-only at its own
                # path (as its preview's does).
                from harness.runtime import winsock_unix

                unix_py = str(Path(winsock_unix.__file__).resolve())
                confine_py = str(shared / "confine.py")
                for f in (unix_py, confine_py):
                    if ("--ro-bind", f, f) not in mounts:
                        mounts.append(("--ro-bind", f, f))
                unix = ["--unix-module", unix_py, "--confine-module", confine_py]
            argv = [*relay_start(bridge), bridge, str(where),
                    "--exclude", str(PROXY_PORT), "--exclude", str(jail.WEB_TCP_PORT),
                    "--exclude", str(jail.WEB_DNS_PORT),
                    *(x for p in forwarded for x in ("--exclude", str(p))), *unix, "--", *argv]
        # Public web pages, for an entry (or a pack) that reads them itself: its jail's network
        # sends every connection to ports 80 and 443, and every DNS query, to its way out
        # (jail.Forward ``transparent``, harness.platform.linux.netjail), so its tools need no proxy
        # setting (some refuse one on loopback).
        from harness.entries.manifest import agent_web

        reads_web = (_web(entry.manifest) or (pack_m is not None and agent_web(pack_m))) \
            and not apple
        # On Windows an AppContainer has no network of its own and no transparent way out
        # (harness.platform.windows.windows_jail): its public web pages go through the way out's proxy,
        # which its proxy variables name (http:// and https://), and the same gate checks them.
        web_by_proxy = reads_web and sys.platform == "win32"
        # So are the model hosts its tools hard-code (manifest intercept), stood in for by the
        # forwarder when a client CONNECTs to one (harness.platform.windows.windows_forward): a client
        # that ignores the proxy variables reaches nothing at all.
        intercept_by_proxy = bool(req.get("intercept_dir")) and sys.platform == "win32"
        by_proxy = web_by_proxy or intercept_by_proxy
        if (_hosts(entry.manifest) or (pack_m is not None and _hosts(pack_m)) or by_proxy):
            # Its own hosts (or its skill pack's), through the same way out as the proxy
            # (harness.entries.way_out):
            # a client that honours the usual proxy variables CONNECTs through it.
            # (Its plain HTTP hosts too, network.http_hosts: only those pass on port 80.)
            plain = ("HTTP_PROXY", "http_proxy") if web_by_proxy or entry.manifest.network.http_hosts \
                or (pack_m is not None and pack_m.network.http_hosts) else ()
            for name in ("HTTPS_PROXY", "https_proxy", *plain):
                env.setdefault(name, f"http://127.0.0.1:{PROXY_PORT}")
            for name in ("NO_PROXY", "no_proxy"):
                env.setdefault(name, "127.0.0.1,localhost")
            if by_proxy:
                # Node's own fetch and https honour the proxy variables only when asked.
                env.setdefault("NODE_USE_ENV_PROXY", "1")
        risk = str(req.get("risk_socket") or "")
        if risk:
            mounts.append(("--bind", str(self._tmp_path(risk)), RISK_INSIDE))
            env["HASKAP_RISK_SOCKET"] = RISK_INSIDE
        tunnelled: list[Path] = [*((preview_dial,) if preview_dial is not None else ())]
        meter_sock = str(req.get("meter_socket") or "")
        if meter_sock:
            # Haskap's count of its agents' requests (harness.entries.meter_service), which
            # its sessions' hook reports to; on a machine, through the tunnel home.
            from harness.entries import meter_service

            sock = self._tmp_path(meter_sock)
            mounts.append(("--bind", str(sock), meter_service.SOCKET_INSIDE))
            if sys.platform == "win32":
                # A Windows jail has no /run: its sessions' hooks find the socket by this name,
                # which the jail's environment gives where it really is.
                env[meter_service.SOCKET_ENV] = meter_service.SOCKET_INSIDE
            if remote:
                tunnelled.append(sock)
        ask_sock = str(req.get("ask_socket") or "")
        if ask_sock:
            # The run's socket its tool asks the person through, waiting for the answer
            # (harness.entries.ask_person); on a machine, through the tunnel home.
            from harness.entries import ask_person

            sock = self._tmp_path(ask_sock)
            mounts.append(("--bind", str(sock), ask_person.SOCKET_INSIDE))
            env[ask_person.SOCKET_ENV] = ask_person.SOCKET_INSIDE
            if remote:
                tunnelled.append(sock)
        skills_sock = str(req.get("skills_socket") or "")
        if skills_sock:
            # Haskap's check of the skills an orchestrator renders for its agents
            # (harness.entries.rendered_skills); on a machine its client writes the
            # checked copy into ``skills_dir``, one of the run's writable places.
            from harness.entries import rendered_skills

            sock = self._tmp_path(skills_sock)
            mounts.append(("--bind", str(sock), rendered_skills.SOCKET_INSIDE))
            env[rendered_skills.SOCKET_ENV] = rendered_skills.SOCKET_INSIDE
            if remote:
                where = _real(str(req.get("skills_dir") or ""))
                if not _within(where, rw):
                    raise Refused(f"its skills folder must be one it may write: {where}")
                env["HASKAP_SKILLS_DIR"] = str(where)
                tunnelled.append(sock)
        agents = str(req.get("agents_socket") or "")
        if agents:
            # An orchestrator's agents that each run in a jail of their own are asked for
            # through this socket (harness.entries.agent_jails), never started here.
            from harness.entries.agent_jails import SOCKET_INSIDE

            if remote:
                raise Refused("agents in jails of their own run only on this computer so far")
            mounts.append(("--bind", str(self._tmp_path(agents)), SOCKET_INSIDE))
            env["HASKAP_AGENT_SOCKET"] = SOCKET_INSIDE
        # (Before the container daemon, which gives its containers this socket too.)
        signin = None
        if holds_signin:
            from harness.entries import signin_hold

            if entry.id == "claude-code":
                # The plan's own client: Claude Code starts as its jail does.
                # (Its transcripts, which tell when it is answered, are in its own folder.)
                signin = signin_hold.StartHold(env.get("CLAUDE_CONFIG_DIR"))
            else:
                # An orchestrator: Claude Code starts when it chooses, through Haskap's
                # wrapper, which asks this service first.
                signin = signin_hold.Service(self.private_tmp, rw)
                mounts.append(("--bind", str(signin.path), signin_hold.SOCKET_INSIDE))
                if sys.platform != "linux":
                    # A Mac or Windows jail has no /run: the wrapper and its hook find the
                    # socket by this name, which the jail's environment gives where it really is.
                    env[signin_hold.SOCKET_ENV] = signin_hold.SOCKET_INSIDE
        engine = None
        daemon_req = machine_engine = machine_stack = machine_appliance = None
        closers: list = []
        if "container-engine" in _needs(entry.manifest) and not remote:
            engine = self._engine_for(entry, risk, proxy_sock)
            mounts.append(("--bind", str(engine.path), DOCKER_INSIDE))
            env.setdefault("DOCKER_HOST", f"unix://{DOCKER_INSIDE}")
        elif "container-engine" in _needs(entry.manifest) and remote:
            # On a machine the same engine runs there, started by the machine's agent before
            # the jail (harness.entries.remote): its pinned images pulled there by digest into
            # the entry's own image store (kept between its runs), its containers' way out and
            # every exec's check the run's tunnels home; its socket there is bound where this
            # stand-in path is.
            machine_engine = _machine_engine(entry.manifest, self.private_tmp,
                                             way_out=proxy_sock is not None)
            mounts.append(("--bind", machine_engine["socket"], DOCKER_INSIDE))
            env.setdefault("DOCKER_HOST", f"unix://{DOCKER_INSIDE}")
        if "container-daemon" in sandbox_needs:
            # A real container daemon for the containers its skills build and run (sandbox.needs
            # "container-daemon": harness.runtime.podman_engine), a sandbox of its own outside
            # this jail: its socket bound in as the Docker socket, the pinned Docker CLI, kind
            # and Podman (as its client) on the PATH.
            owner = pack_m if pack_m is not None and "container-daemon" in (
                *_needs(pack_m), *(getattr(pack_m.sandbox, "optional_needs", ()) or ())) \
                else entry.manifest
            if engine is not None or machine_engine is not None:
                raise Refused(f"{entry.manifest.name} needs two container engines")
            if remote:
                # On a machine its daemon runs there, started by the machine's agent before the
                # jail (harness.entries.remote: the same sandbox and settings as here, its
                # image store the machine's own for this entry); its socket there is bound
                # where this stand-in path is.
                from harness.runtime import podman_engine

                try:
                    podman = podman_engine.podman_home().parent.parent
                except podman_engine.DaemonError as exc:
                    raise Refused(f"{owner.name} builds and runs containers, and {exc}") from exc
                stand = Path(self.private_tmp) / f"daemon-{os.urandom(6).hex()}.sock"
                # Its containers' published ports (kind's API server), for the jail's kubectl:
                # the daemon's sandbox there serves them on a socket beside its own, bound
                # where this stand-in path is.
                ports_stand = stand.with_name(stand.stem + "-ports.sock")
                daemon_req = {"socket": str(stand), "store": owner.id,
                              "memory_mb": int(owner.compute.memory_mb or 4096),
                              "podman": str(podman), "ports": str(ports_stand),
                              "tmp": str(stand.with_name(stand.stem + "-tmp"))}
                # Its /tmp is the jail's (see below), a folder there.
                mounts.insert(0, ("--bind", daemon_req["tmp"], "/tmp"))
                mounts.append(("--bind", str(stand), DOCKER_INSIDE))
                mounts.append(("--bind", str(ports_stand), DAEMON_PORTS_INSIDE))
                env.setdefault("HASKAP_DAEMON_PORTS", DAEMON_PORTS_INSIDE)
            else:
                try:
                    engine = self._daemon_for(owner, proxy_sock, rw, mounts)
                except Refused:
                    if signin is not None and hasattr(signin, "close"):
                        signin.close()
                    raise
                # One /tmp for the jail and the daemon, before every other place (some are in
                # it): a program that makes a folder there and binds it into a container reads
                # back what the container wrote.
                mounts.insert(0, ("--bind", str(engine.tmp), "/tmp"))
                mounts.append(("--bind", str(engine.path), DOCKER_INSIDE))
                # Its containers' published ports (kind's API server), for the jail's kubectl.
                mounts.append(("--bind", str(engine.ports), DAEMON_PORTS_INSIDE))
                env.setdefault("HASKAP_DAEMON_PORTS", DAEMON_PORTS_INSIDE)
            for k, v in _daemon_env().items():
                env.setdefault(k, v)
            more = _daemon_tools()
            mounts += more
            if any(m[0] == "--symlink" for m in more):
                from harness.entries.packs import TOOLS_INSIDE

                if TOOLS_INSIDE not in env["PATH"].split(os.pathsep):
                    env["PATH"] = os.pathsep.join([*_tools_path(more), env["PATH"]])
        if "machine-appliance" in sandbox_needs:
            # An appliance on the machine's OWN container daemon (sandbox.needs
            # "machine-appliance"): for an upstream project whose containers run as several
            # non-root users (a database that drops to its own user, workers that run as an
            # unprivileged uid), which Haskap's single-UID daemon here cannot give. Only on a
            # machine, which is the sandbox boundary: the machine's agent pulls the appliance's
            # pinned images there by digest (harness.entries.remote_agent._start_appliance), and
            # that daemon's socket is bound into the jail so the entry's launcher brings the
            # containers up on it and drives them. The launcher runs nothing not named here.
            if engine is not None or machine_engine is not None or daemon_req is not None:
                raise Refused(f"{entry.manifest.name} needs two container engines")
            if not remote and not self.own_docker:
                raise Refused(f"{entry.manifest.name} runs its appliance on a machine's own "
                              "Docker, which Haskap gives only on a machine you add in Machines")
            appliance_m = entry.manifest.sandbox.appliance
            if not remote:
                # This broker is on the machine itself (own_docker): the appliance there now.
                self._appliance_here(entry, proxy_sock, mounts, env, closers)
        if "machine-appliance" in sandbox_needs and remote:
            stand = Path(self.private_tmp) / f"appliance-{os.urandom(6).hex()}.sock"
            machine_appliance = {"images": {i.ref: i.digest for i in appliance_m.images},
                                 "socket": str(stand),
                                 # Its containers' way out: the agent relays this port on the
                                 # machine to the run's way out, which reaches it through a reverse
                                 # tunnel of its own (remote._run), kept separate from the
                                 # launcher's own jail so the launcher keeps the machine network it
                                 # needs to drive the appliance on the machine's loopback.
                                 "egress": bool(appliance_m.egress) and proxy_sock is not None,
                                 "proxy_port": PROXY_PORT,
                                 "way_out_here": str(proxy_sock) if proxy_sock is not None else ""}
            mounts.append(("--bind", str(stand), DOCKER_INSIDE))
            env.setdefault("DOCKER_HOST", f"unix://{DOCKER_INSIDE}")
        if reads_web and root is not None:
            raise Refused(f"{entry.manifest.name} reads the public web, which Haskap gives "
                          "only to an entry on this computer's system places so far")
        from harness.platform.linux import netjail_forward

        # Its tools' hard-coded model hosts (manifest intercept, its own or its pack's), stood
        # in for by the in-jail forwarder through the run's interception folder (in the run's
        # private /tmp, made by harness.entries.intercept): only the hosts its manifest names,
        # with the jail's network made transparent so their connections reach the forwarder.
        intercept_dir = None
        declared = set(_intercepted(entry.manifest)) | (set(_intercepted(pack_m))
                                                        if pack_m is not None else set())
        if req.get("intercept_dir") and proxy_sock is not None and not remote:
            from harness.entries import intercept as intercept_mod

            intercept_dir = self._tmp_path(str(req["intercept_dir"]))
            stray = sorted(set(intercept_mod.hosts_in(intercept_dir)) - declared)
            if stray or not declared:
                raise Refused(f"{entry.manifest.name} may not stand in for {stray or 'hosts'}: "
                              "its manifest does not name them")
            if root is not None:
                raise Refused(f"{entry.manifest.name}'s tools reach a model provider's own "
                              "address, which Haskap stands in for only on this computer's "
                              "system places so far")
            inside = jail.Forward.intercept_inside
            for k, v in intercept_mod.ca_env(PurePosixPath(inside)).items():
                env[k] = v
            # A client that honours the proxy variables (set above for an entry with hosts of
            # its own) would CONNECT through the way out to a host stood in for, which the way
            # out does not carry: it reaches those hosts directly, where the forwarder answers.
            if not intercept_by_proxy:
                env.update(stood_in_directly(env, intercept_mod.hosts_in(intercept_dir),
                                             signin=bool(req.get("signin"))))
        if web_by_proxy and proxy_sock is not None and not remote:
            # A Python program that ignores or refuses its proxy variables (claude-seo's
            # scripts take a proxy at a loopback address for an unsafe one) looks each page's
            # host up through the way out and reaches it there all the same, as a Linux jail's
            # transparent way out carries it (harness/platform/windows/windows_python: HASKAP_TUNNEL_WEB,
            # through its forwarder at HASKAP_TUNNEL_WAY_OUT, rewritten by the jail to where it
            # listens); the gate checks each look-up and connection as on Linux.
            env["HASKAP_TUNNEL_WEB"] = "80,443"
            env["HASKAP_TUNNEL_WAY_OUT"] = f"127.0.0.1:{PROXY_PORT}"
        # Its WHOIS look-ups (network.whois): port 43 redirected to its way out too.
        whois = _whois(entry.manifest) or (pack_m is not None and _whois(pack_m))
        # Its mail checks (network.mail): port 25 redirected to its way out too.
        mail = bool(getattr(getattr(entry.manifest, "network", None), "mail", False))
        # The person's own service hosts' ports its accounts name (network.account_ports):
        # redirected to its way out too, which reaches only those hosts on them.
        declared = {k: v for x in (entry.manifest, pack_m) if x is not None
                    for k, v in (getattr(getattr(x, "network", None), "account_ports", None)
                                 or {}).items()}
        # (Not for a run that drives Apple devices: on a Mac they would need the transparent
        # way out a Mac jail cannot be given, and its work on the device needs none of them.)
        asked = () if apple else req.get("service_ports") or ()
        if req.get("sender"):
            # Its sender's own hosts (network.sender_ports), on the ports declared alone, and the
            # person's own servers its connected accounts name (network.account_ports, or for it alone
            # network.sender_account_ports).
            from harness.entries.run import account_services

            named = getattr(getattr(entry.manifest, "network", None), "sender_ports", {}) or {}
            if not {*asked} <= {p for ports in (*named.values(),
                                                *account_services(entry.manifest, True).values())
                                for p in ports}:
                raise Refused(f"{entry.manifest.name}'s sender names no such ports")
        elif asked and not declared:
            raise Refused(f"{entry.manifest.name} names no service hosts of its accounts")
        if not all(_RULES.is_port(p, 1, (53,)) for p in asked):
            raise Refused("its service hosts' ports are not TCP ports")
        service_ports = tuple(sorted({*asked, *((25,) if mail else ())}))
        # On Windows, its mail checks are carried by the jail's mail relay instead
        # (jail.Forward mail).
        windows_mail = False
        if sys.platform == "win32" and not remote and proxy_sock is not None \
                and (whois or asked):
            # Windows has no transparent way out: its WHOIS look-ups and its service hosts'
            # ports are carried by name instead. A client that honours the proxy variables
            # CONNECTs through the way out to the host and port (the gate allows a service host
            # on its own ports, and a WHOIS server by its name on 43); a Python program's own
            # socket to one of those ports is made the same way by the jail's sitecustomize
            # (harness/platform/windows/windows_python: HASKAP_TUNNEL_PORTS, through its forwarder at
            # HASKAP_TUNNEL_WAY_OUT, rewritten by the jail to where it listens).
            for name in ("HTTPS_PROXY", "https_proxy"):
                env.setdefault(name, f"http://127.0.0.1:{PROXY_PORT}")
            for name in ("NO_PROXY", "no_proxy"):
                env.setdefault(name, "127.0.0.1,localhost")
            env["HASKAP_TUNNEL_PORTS"] = ",".join(
                str(p) for p in sorted({*asked, *((43,) if whois else ())}))
            env["HASKAP_TUNNEL_WAY_OUT"] = f"127.0.0.1:{PROXY_PORT}"
            whois, service_ports = False, ()
        if sys.platform == "win32" and not remote and proxy_sock is not None and mail:
            # Its mail checks (a native program's own MX look-ups and port-25 connections:
            # lychee's) are carried by the launch's debugger to the jail's mail relay, which asks
            # the gate for each as Linux's in-jail resolver and relay do
            # (harness.platform.windows.windows_mail_calls, harness.platform.windows.windows_forward --mail): the
            # gate allows and records each as on Linux.
            windows_mail, service_ports = True, ()
        # Its programs' own public web connections, for one that takes no proxy setting
        # (sandbox.windows_web_calls: SteamCMD's update downloads and Steam connections): their
        # look-ups and connections to ports 80 and 443 carried by the launch's debugger to the
        # jail's relay, and on to the gate, as Linux's transparent way out carries them
        # (harness.platform.windows.windows_mail_calls, jail.Forward web).
        windows_web = (sys.platform == "win32" and not remote and proxy_sock is not None
                       and reads_web and any(
                           m is not None and getattr(m.sandbox, "windows_web_calls", False)
                           for m in (entry.manifest, pack_m)))
        # (Its program's own connections to its run's hosts, where it takes no proxy setting:
        # LaunchPlan.direct.)
        direct = bool(plan.get("direct")) and sys.platform == "linux" and root is None
        transparent = ((reads_web and not web_by_proxy) or whois or bool(service_ports) or direct
                       or (intercept_dir is not None and not intercept_by_proxy))
        appliance_launch = "machine-appliance" in sandbox_needs
        # The way out's forwarder natively where the binary is chosen for it (Linux, built and
        # current: adapters/_shared/injail/helper_bin.py); on a machine, or in a container's
        # root (started through the host's loader), its Python.
        from harness.platform.linux import netjail

        relay_native = (helper_bin.binary(netjail_forward.__file__ if transparent else FORWARDER)
                        if not remote and root is None else None)
        # (The jail's network launcher, netjail.py, is started by the same binary: chosen for
        # both, or the Python runs both.)
        if transparent and relay_native and helper_bin.binary(netjail.__file__) != relay_native:
            relay_native = None
        # Accounts whose keys stay out of the jail on this computer too (accounts.yaml kept_out, or
        # all of them for a launch that says so: LaunchPlan.keys_outside): its way out goes through
        # the run's KeyGate, as a machine's does.
        kept_keys = None if remote else self._kept_keys(
            entry, pack_m, proxy_sock, intercept_dir, mounts, env, closers,
            renewed=sys.platform == "linux" and root is None and proxy_sock is not None
            and not self.keys_ca,
            outside="" if self.keys_ca else str(plan.get("keys_outside") or ""))
        if kept_keys is not None and kept_keys.gate is not None:
            proxy_sock = Path(kept_keys.gate.path)
        forward = None if proxy_sock is None else jail.Forward(
            socket=proxy_sock,
            forwarder=Path(netjail_forward.__file__) if transparent else FORWARDER,
            port=PROXY_PORT, python=_system_python(), inside=PROXY_INSIDE,
            transparent=transparent, intercept=intercept_dir, whois=whois,
            extra_ports=service_ports, mail=windows_mail, web=windows_web,
            helper=relay_native)
        if appliance_launch:
            # The appliance's launcher (trusted Haskap code) keeps the machine's own network: it
            # drives the appliance on the machine's loopback, and reads nothing from the public
            # web. Its untrusted part -- the appliance's containers -- reaches the run's way out
            # through the agent's egress relay instead (remote._run), and the appliance's own
            # controls (ARTEX's egress-proxy and scope gates) apply inside. So no jail way out and
            # no network namespace of its own here; the run's way-out socket still goes to the
            # appliance (machine_appliance "way_out_here") for that relay.
            forward = None
        elif forward is None:
            mounts.append(("--unshare-net",))
        # Its covers, after every other bind: folders it must see empty and cannot write
        # (with the jail's root read-only), and folders it may read but never change.
        covers, to_make = _covers([Path(str(p)) for p in plan.get("hidden") or []],
                                  [Path(str(p)) for p in plan.get("sealed") or []],
                                  ro_named, rw_named,
                                  [(Path(str(c)), Path(str(d)))
                                   for c, d in plan.get("swapped") or []])
        # What the containers of an entry that starts its own may ask to be given: its jail's own
        # places, no more writable than there and behind the same covers. (A container daemon,
        # podman_engine, has those places as its own, and is started below with what covers them.)
        from harness.runtime import container_engine

        given = [(str(n), str(r), ro) for of, ro in ((ro_named, True), (rw_named, False))
                 for n, r in of]
        if isinstance(engine, container_engine.Engine):
            engine.give(given, covers, self._shared_roots())
        elif machine_engine is not None:
            machine_engine.update(given=given, given_covers=[tuple(str(a) for a in g)
                                                            for g in covers])
        if pack_m is not None and "container-engine" in _needs(pack_m):
            # A pack whose programs run on its pinned images (pack.container_tools): an engine
            # of its own for this launch, its socket bound in for its container tool.
            if engine is not None or machine_engine is not None or daemon_req is not None:
                raise Refused(f"{entry.manifest.name} and {pack_m.name} each need a container "
                              "engine of their own")
            if remote:
                # On a machine its engine runs there (as the entry engine above), its containers
                # given the machine's copies of the same places and covers as here.
                machine_engine = self._pack_engine_remote(pack_entry, rw_named, covers)
                mounts.append(("--bind", machine_engine["socket"], CONTAINER_INSIDE))
            else:
                engine = self._pack_engine_for(pack_entry, risk, rw_named, covers)
                mounts.append(("--bind", str(engine.path), CONTAINER_INSIDE))
            env[CONTAINER_SOCKET_ENV] = CONTAINER_INSIDE
            env[CONTAINER_TOOLS_ENV] = json.dumps(packs_mod.container_tools(pack_entry))
        stack = gate = None
        if pack_m is not None and "service-stack" in _needs(pack_m):
            # A pack whose host drives a server of its own (sandbox.stack: Penpot's): its
            # stack for this launch (started by _serve before the host), and the gate to its
            # MCP server, the only way to it, bound in for the host's bridge.
            if remote:
                # On a machine its stack runs there, started by the machine's agent before the
                # jail (harness.entries.remote), with its gate there; its way out (its egress
                # gate) stays here, reached through the tunnel home.
                machine_stack, egress = self._stack_remote(pack_entry, req, rw_named)
                if egress is not None:
                    closers.append(egress.close)
                if machine_stack.get("gate"):
                    mounts.append(("--bind", machine_stack["gate"],
                                   packs_mod.STACK_MCP_INSIDE))
            else:
                stack, gate = self._stack_for(pack_entry, risk, req, rw_named)
                if gate is not None:
                    mounts.append(("--bind", str(gate.path), packs_mod.STACK_MCP_INSIDE))
        machine_keys = kept_keys
        if remote:
            # On a machine its accounts' keys (its pack's, its own, its pack's remote MCP
            # servers') stay here: its jail there holds a placeholder for each whose service
            # Haskap stands in for, and the run's KeyGate (harness.entries.intercept), between
            # the tunnel home and its way out, puts the key in each request to that service's
            # hosts; its jail there trusts the gate's authority (made for this run, its
            # certificate alone bound in). A key of any other service is not given there.
            machine_keys = self._machine_keys(entry, pack_m, proxy_sock, mounts, env, closers,
                                              reading=plan.get("keys_outside") == "read")
        elif self.keys_ca and proxy_sock is not None:
            # (Its keys' placeholders are its accounts here: harness.machines.vm_guest.)
            from harness.entries import intercept as intercept_mod

            mounts.append(("--ro-bind", str(Path(self.keys_ca).resolve()),
                           intercept_mod.KEYS_CA_INSIDE))
            env.update(intercept_mod.keys_env(Path(intercept_mod.KEYS_CA_INSIDE), env))
        cache, cache_report = self._cache_for(entry, pack_entry, remote, mounts, env,
                                              str(req.get("project") or ""), waits, stop)
        if plan.get("no_system_build_tools"):
            # Its builds use only the pinned toolchain it is given: the computer's own
            # compilers and build tools are not there.
            mounts += _without_build_tools()
        mac_grants = [str(g) for g in plan.get("mac_grants") or ()]
        if apple:
            # What Xcode's build, codesign with the person's signing identity, devicectl and
            # the device's tunnel need, and nothing more (macos_seatbelt.APPLE_DEVICES): the
            # person's provisioning profiles and keychains read-only where Xcode and codesign
            # look for them under the jail's home, which keeps Xcode's DerivedData, and Xcode's
            # xcodebuild told to leave Swift packages to the jail (_apple_device_launch).
            more, given = _apple_device_launch(
                Path(env.get("HOME") or os.path.expanduser("~")), shared)
            mounts += more
            for k, v in given.items():
                env[k] = f"{v}:{env['PATH']}" if k == "PATH" else env.get(k) or v
            from harness.platform.macos import macos_seatbelt

            # (Its own temporary and cache folders named in its grant, and gone when it ends.)
            suffix = env[macos_seatbelt.RUN_DIRS_ENV]
            mac_grants.append(f"{APPLE_DEVICES_GRANT}:{suffix}")
            with self._lock:
                self._scrub += apple_run_dirs(suffix)
        mounts += covers
        if sys.platform.startswith("linux") and not remote:
            # (After the covers, which bind a folder on the way to one again.)
            mounts += _own_folders(plan.get("own_folders") or [], rw_named, plan)
        layout = jail.JailSpec(chdir=chdir, mounts=tuple(mounts), forward=forward, root=root,
                               root_ro=bool(plan.get("hidden")),
                               mac_grants=tuple(dict.fromkeys(mac_grants)),
                               # Another machine's programs it is given (install.emulators:
                               # Google's x86-64 Android SDK on an ARM computer), here or on
                               # a machine of the same platform (remote.py ships each
                               # emulator and the machine's agent registers it there).
                               emulate=_emulators(entry, pack_entry, self.base),
                               emulate_python=_system_python(),
                               # (Windows: the target's ports, served on others in the jail.)
                               loopback_ports=tuple(forwarded) if sys.platform == "win32"
                               and not remote else ())
        # Credentials are stripped (subprocess_env), whatever variable holds them; a
        # Haskap grant token is not one (it is worth nothing outside the run's proxy, and
        # only until the grant is revoked), so a variable holding exactly one passes, under
        # whatever name the entry's client reads its key from.
        tokens = {k: v for k, v in env.items() if _RULES.is_grant_token(v)}
        # Its pack's connected accounts, never over a variable its host set (nor a key kept out).
        out_of_it = machine_keys.replacing() if machine_keys is not None else {}
        tokens.update({k: v for k, v in pack_secrets.items()
                       if k not in env and v not in out_of_it})
        if pack_m is not None and pack_m.pack is not None and pack_m.accounts and not remote:
            # And its pack's accounts' files (accounts Field.file: promptfoo MCP's Google
            # service account), which its run wrote as private files named by their variables
            # (run._write_account_files): such a variable where the file it names holds
            # exactly that account's content.
            from harness.entries import accounts as pack_accounts

            for k, content in pack_accounts.files_for(pack_m).items():
                try:
                    if env.get(k) and Path(env[k]).read_text(encoding="utf-8") == content:
                        tokens[k] = env[k]
                except OSError:
                    pass
        if machine_keys is not None:
            # On a machine: its pack's accounts as its jail there is given them (placeholders
            # for the keys), and every key its adapter put in its environment (its own
            # accounts', under their own variables or inside another value) replaced there by
            # its placeholder, or taken out when it is not given there.
            if pack_m is not None and pack_m.pack is not None:
                tokens.update({k: v for k, v in machine_keys.given.get(pack_m.id, {}).items()
                               if k not in env})
            # (On this computer, the accounts kept out of the jail alone: _kept_keys.)
            for k, v in list(env.items()):
                kept = machine_keys.scrub(v)
                if kept == v:
                    continue
                if kept:
                    env[k] = tokens[k] = kept
                else:
                    env.pop(k)
                    tokens.pop(k, None)
        # Its own connected accounts' keys (manifest accounts), where its adapter gave one to
        # its program under that account's own variable with exactly that account's value
        # (promptfoo's REPLICATE_API_TOKEN, Trivy's GITHUB_TOKEN): the person's, connected
        # for it, on this computer only.
        if getattr(entry.manifest, "accounts", ()) and not remote:
            from harness.entries import accounts as own_accounts

            mine = own_accounts.env_for(entry.manifest)
            tokens.update({k: v for k, v in env.items() if v and mine.get(k) == v})
            # Its accounts' files (a service account's JSON: accounts Field.file), which its
            # run wrote as private files named by their variables (run._write_account_files):
            # such a variable where the file it names holds exactly that account's content.
            for k, content in own_accounts.files_for(entry.manifest).items():
                try:
                    same = bool(env.get(k)) and Path(env[k]).read_text(
                        encoding="utf-8") == content
                except OSError:
                    same = False
                if same:
                    tokens[k] = env[k]
        if machine_keys is not None and not remote:
            # (A variable that holds a sign-in's token among other words, or one its adapter set.)
            for held in (tokens, env):
                held.update({k: machine_keys.scrub(v) for k, v in list(held.items())})
        from harness.entries import needs as entry_needs

        gpu = entry_needs.gpu_mode(entry.manifest)
        if gpu == "none" and pack_m is not None:
            gpu = entry_needs.gpu_mode(pack_m)
        made = []
        try:
            for d in to_make:
                made.append(self._make_cover(d, rw))
        except OSError as exc:
            _Launch(entry=entry, layout=layout, argv=argv, env=env, tokens=tokens, risk=None,
                    gpu=gpu, made=tuple(made), engine=engine, stack=stack, gate=gate,
                    signin=signin, cache=cache, closers=tuple(closers)).unmake()
            raise Refused(f"the empty folder {d} it must see could not be made: "
                          f"{exc.strerror}") from exc
        if engine is not None and not isinstance(engine, container_engine.Engine):
            try:
                engine.begin(daemon_covers(mounts, rw_named), self._shared_roots())
            except (RuntimeError, OSError) as exc:
                _Launch(entry=entry, layout=layout, argv=argv, env=env, tokens=tokens, risk=None,
                        gpu=gpu, made=tuple(made), engine=engine, stack=stack, gate=gate,
                        signin=signin, cache=cache, closers=tuple(closers)).unmake()
                raise Refused(f"{entry.manifest.name}'s container daemon could not start: {exc}") from exc
        memory_mb = 0
        tasks_max = int(getattr(getattr(entry.manifest, "compute", None), "max_tasks", 0) or 0)
        if (root is not None or tasks_max) and remote:
            # Set on the machine, which refuses the run when it cannot (harness.entries.remote).
            memory_mb = int(entry.manifest.compute.memory_mb)
        elif root is not None or tasks_max:
            from harness.runtime import memory_limit

            why = memory_limit.problem()
            if why:
                # Never started without its limit.
                _Launch(entry=entry, layout=layout, argv=argv, env=env, tokens=tokens,
                        risk=None, gpu=gpu, made=tuple(made), engine=engine, stack=stack,
                        gate=gate, signin=signin, cache=cache,
                        closers=tuple(closers)).unmake()
                what = "on its image with a memory limit" if root is not None else \
                    "with a memory and process limit"
                raise Refused(f"{entry.manifest.name} runs {what}, and {why}")
            memory_mb = int(entry.manifest.compute.memory_mb)
        return _Launch(entry=entry, layout=layout, argv=argv, env=env, tokens=tokens,
                       risk=self._tmp_path(risk) if risk else None, gpu=gpu,
                       made=tuple(made), memory_mb=memory_mb, tasks_max=tasks_max,
                       engine=engine, tunnels=tuple(tunnelled), stack=stack, gate=gate,
                       signin=signin, login_shell=login if remote else "",
                       cache=cache, cache_report=cache_report, endpoints=tuple(endpoints),
                       daemon=daemon_req, machine_engine=machine_engine,
                       machine_stack=machine_stack, machine_appliance=machine_appliance,
                       machine_keys=machine_keys,
                       machine_own=tuple(machine_own), pack_homes=tuple(pack_homes), closers=tuple(closers),
                       preview=preview)

    # Makes ``entry``'s appliance (sandbox.needs "machine-appliance") ready on the machine this
    # broker runs on (own_docker: a saved machine run from Windows, the session's guest there),
    # as the machine's agent makes it ready for a remote launch: its pinned images pulled by
    # digest on the machine's own Docker (remote_agent._start_appliance), that daemon's socket
    # bound into the jail at DOCKER_INSIDE, a home of the appliance's own beside the run's
    # private tmp bound at its own path (the daemon resolves its containers' -v against the
    # machine's files), and, when it has egress and the launch a way out (``proxy_sock``), its
    # containers' way out the run's: a relay on the machine's PROXY_PORT to that socket
    # (remote_agent._appliance_egress_relay), closed by ``closers``. ``mounts`` and ``env`` get
    # what the launcher is given (remote._run gives a remote launch's the same).
    # Errors: Refused when the machine has no Docker this user may use, or an image would not
    #   pull.
    def _appliance_here(self, entry, proxy_sock, mounts: list, env: dict,
                        closers: list) -> None:

        from harness.entries import remote_agent

        name = entry.manifest.name
        appliance_m = entry.manifest.sandbox.appliance
        docker = remote_agent._docker_socket()
        if not docker:
            raise Refused(f"{name} runs its appliance on the machine's own container daemon "
                          "(real Docker), and the machine has none this user may use (install "
                          "Docker Engine there and add the machine's user to the docker group)")
        try:
            remote_agent._start_appliance({"docker_host": docker, "images": {
                i.ref: i.digest for i in appliance_m.images}})
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            raise Refused(f"{name} could not be made ready: {exc}") from None
        home = self._beside_tmp("appliance-home")
        file_lock.mkdir_private(home)
        mounts.append(("--bind", str(home), str(home)))
        mounts.append(("--bind", docker, DOCKER_INSIDE))
        env.setdefault("DOCKER_HOST", f"unix://{DOCKER_INSIDE}")
        env.update({"HASKAP_APPLIANCE_HOME": str(home), "HASKAP_APPLIANCE_DOCKER": docker})
        if appliance_m.egress and proxy_sock is not None:
            relay = remote_agent._appliance_egress_relay(PROXY_PORT, str(proxy_sock))
            closers.append(relay.close)
            env["HASKAP_APPLIANCE_PROXY"] = f"host.docker.internal:{PROXY_PORT}"

    # Returns: The KeyPlan of a launch of ``entry`` (with skill pack ``pack_m``, or None) on a
    #   machine (harness.entries.intercept.plan), its KeyGate started (``gate``) when it gives a
    #   placeholder and its jail has a way out (``proxy_sock``, the gate's upstream): the gate's
    #   authority (its certificate and a bundle with this computer's, never a key) bound
    #   read-only in ``mounts`` at intercept.KEYS_CA_INSIDE, its TLS clients pointed at it in
    #   ``env``, and the gate closed and that folder removed by ``closers``. ``reading``: its keys
    #   are put only in requests that read. None when neither names an account.
    def _machine_keys(self, entry, pack_m, proxy_sock, mounts: list, env: dict,
                      closers: list, reading: bool = False):
        from harness.entries import intercept as intercept_mod

        pack = pack_m if pack_m is not None and pack_m.pack is not None else None
        if not getattr(entry.manifest, "accounts", ()) and not getattr(pack, "accounts", ()):
            return None
        keys = intercept_mod.plan(pack, entry.manifest,
                                  apart=pack.pack.accounts_apart if pack is not None else ())
        return self._key_gate(keys, proxy_sock, Path(intercept_mod.KEYS_CA_INSIDE), b"", mounts,
                              env, closers, "the machine", reading)

    # Starts the KeyGate of ``keys`` before ``proxy_sock`` when it gives a placeholder and there is a way
    #   out: its authority (with ``also``, another's the jail trusts) bound read-only at ``inside``
    #   (None: at its own folder's path), its TLS clients pointed at it in ``env``, and the gate closed
    #   and that folder removed by ``closers``. ``holder``: what holds only the placeholders;
    #   ``reading``: its keys are put only in requests that read.
    # Returns: ``keys``.
    def _key_gate(self, keys, proxy_sock, inside: Path | None, also: bytes, mounts: list, env: dict,
                  closers: list, holder: str, reading: bool):
        from harness.entries import intercept as intercept_mod

        if keys.swaps and proxy_sock is not None:
            gate = intercept_mod.KeyGate(proxy_sock, keys.swaps, parent=self.private_tmp,
                                         holder=holder, reading=reading)
            closers.append(gate.close)
            where = Path(self.private_tmp) / f"keys-ca-{os.urandom(6).hex()}"
            gate.write_ca(where, also)
            closers.append(lambda: file_lock.rmtree(where, ignore_errors=True))
            inside = inside or where
            mounts.append(("--ro-bind", str(where), str(inside)))
            env.update(intercept_mod.keys_env(inside, env))
            keys.gate = gate
            keys.ca_dir = where
        return keys

    # Returns: The KeyPlan of a launch of ``entry`` (with skill pack ``pack_m``, or None) on this
    #   computer (harness.entries.intercept.here): the connected accounts whose keys stay out of its
    #   jail and, with ``renewed`` (Linux), those the person signed in to, whose tokens its KeyGate
    #   renews as the run goes on; or, with ``outside`` (LaunchPlan.keys_outside), every one of them,
    #   used only in requests that read when it is "read". The gate's authority is trusted beside the run's interception's (``intercept_dir``,
    #   or None). None when it has neither. Without a way out the jail holds the placeholders alone.
    def _kept_keys(self, entry, pack_m, proxy_sock, intercept_dir, mounts: list, env: dict,
                   closers: list, renewed: bool, outside: str = ""):
        from harness.entries import intercept as intercept_mod

        pack = pack_m if pack_m is not None and pack_m.pack is not None else None
        keys = intercept_mod.here(
            pack, entry.manifest, renewed=renewed, every=bool(outside),
            apart=pack.pack.accounts_apart if pack is not None else ())
        if keys is None:
            return None
        also = (Path(intercept_dir) / intercept_mod.CA_FILE).read_bytes() \
            if intercept_dir is not None else b""
        return self._key_gate(keys, proxy_sock, None, also, mounts, env, closers,
                              "the run's sandbox", outside == "read")

    # The model cache a launch of ``entry`` (with skill pack ``pack``, or None) keeps between
    # runs (manifest cache, the pack's or its own: harness.entries.entry_cache), named here from
    # the manifest, never by the run: taken for this launch and checked against what Haskap
    # recorded, then bound read-write into ``mounts`` at entry_cache.INSIDE (the only writable
    # place it adds, beside none of the run's) with its settings in ``env`` over any the run
    # set. On a machine it is not given (the run there downloads its own copy: harness.entries
    # .run says so), nor while another launch of the entry holds it, nor when it cannot be
    # checked; the launch is never refused for it. What it keeps beside the pinned revisions is the
    # launch's ``project``'s alone. ``waits``: told when the launch waits for it a while; ``stop``:
    # whether the person stopped the run meanwhile.
    # Returns: (the entry_cache.Session held, or None; what was found, or None for no cache). Errors: entry_cache.Stopped.
    def _cache_for(self, entry, pack, remote: bool, mounts: list, env: dict, project: str = "",
                   waits=lambda _report: None, stop=lambda: False):
        from harness.entries import entry_cache

        holder = entry_cache.keeper(entry, pack)
        if holder is None or remote:
            return None, None
        what = holder.manifest.cache.what
        try:
            session = entry_cache.Session(holder, project)
            report = session.begin(waits, stop)
        except entry_cache.Busy:
            return None, {"phase": "busy", "what": what}
        except (OSError, ValueError) as exc:
            return None, {"phase": "unavailable", "what": what,
                          "why": f"it could not be checked ({exc}), so this run does not use "
                                 "it and downloads its own copy"}
        # (Keeping its other downloads too: their folder at entry_cache.INSIDE, each pinned
        # repository's checked files bound over its place in it: Session.binds.)
        mounts.extend(session.binds())
        env.update(entry_cache.env(holder.manifest.cache))
        return session, report

    # Returns: The entries of the host agents an orchestrator ``entry`` runs in this launch's
    #   own jail (its plan's "hosted": LaunchPlan.hosted), each one its manifest's ``agents``
    #   names; any other name the plan gives is left out.
    def _hosted_entries(self, entry, req: dict) -> list:
        offered = set(getattr(entry.manifest, "agents", ()) or ())
        named = [str(h) for h in (req.get("plan") or {}).get("hosted") or ()]
        return [registry.get(h, self.base) for h in dict.fromkeys(named) if h in offered]

    # The kernel-level exec check for one launch (harness.runtime.execve_guard), not yet
    # started: it refuses for an entry whose risky_commands delivery is execve-audit and
    # records every exec of any entry whose run names a record (in its writable places). ``cmd``: the jail's command as it
    # was built, whose own words are trusted (jail.starters).
    # Returns: The ExecGuard (its trusted launches set), or None when there is none to run.
    # Errors: Refused when it is needed and cannot run, or the record is outside the run's
    #   writable places. On macOS an entry whose commands are each checked at exec is refused
    #   (support.MAC_EXEC_CHECK: there is no unprivileged equivalent of seccomp user
    #   notification); a launch that only asked for a record of its execs runs without one,
    #   which the run is told ("exec_record" of _protections), as it is a record and not a
    #   protection. On Windows the jail's launcher is its check (harness.runtime.
    #   windows_exec_guard, asked for in its plan: "exec_check"), and None is returned. A
    #   launch whose plan has exec_check_marked (its processes marked for the
    #   check are checked at exec: a Roo Code project's MCP servers) has a guard that enforces
    #   for them alone, where the kernel can (execve_guard's marked), its risk service their
    #   check; where it cannot, they run confined only, as the plan's adapter says.
    def _exec_guard(self, got: _Launch, req: dict, cmd: tuple[str, ...] | list[str] = ()):
        enforce, record = self._guard_wanted(got, req)
        marked = bool((req.get("plan") or {}).get("exec_check_marked")) and got.risk is not None
        if not enforce and record is None and not marked and sys.platform != "win32":
            return None
        if sys.platform == "darwin":
            from harness.entries import support

            if enforce:
                raise Refused(f"{got.entry.manifest.name} {support.MAC_EXEC_CHECK}")
            return None
        if sys.platform == "win32":
            # Windows: the jail's launcher checks every program of the tree before it runs, as
            # its debugger (harness.platform.windows.windows_exec_guard), with this run's risk service
            # and record, named in its plan. A launch that only marks processes for the check
            # (exec_check_marked) runs them confined only, as its plan's adapter says.
            from harness.entries import support
            from harness.platform.windows import windows_exec_guard

            win = getattr(got, "win", None)
            self._windows_needs(got, req)
            if not enforce and record is None:
                return None
            if win is None or windows_exec_guard.problem():
                if enforce:
                    raise Refused(f"{got.entry.manifest.name} {support.WINDOWS_EXEC_CHECK}")
                return None
            win.plan["exec_check"] = {"enforce": enforce,
                                      "record": str(record) if record is not None else "",
                                      "risk": str(got.risk) if got.risk else "",
                                      "agent": _record_name(got.entry.id, req)}
            return None
        try:
            guard = execve_guard.ExecGuard(
                decide=execve_guard.service(str(got.risk)) if got.risk else None,
                record=record, agent=_record_name(got.entry.id, req), enforce=enforce, marked=marked)
        except execve_guard.Unavailable as exc:
            if not enforce and record is None:
                return None
            raise Refused(f"the exec check cannot run here: {exc}") from exc
        guard.trust(got.argv)
        for started in _starts(got, req):
            guard.trust(started)
        # And what the jail starts it behind (the forwarder, or env_exec), exactly.
        for starter in jail.starters(got.layout, got.argv, cmd):
            guard.trust(starter)
        return guard

    # Gives the Windows jail of ``got`` (built: _Launch.cmd) what the manifest of its entry, of
    #   the pack its host runs (``req``), or of a host agent its orchestrator runs in this jail
    #   (_hosted_entries: a hosted GitHub Copilot CLI's), says its programs need there:
    #   their named pipes by their own names (sandbox.windows_pipes: LibreOffice's
    #   \\.\pipe\OSL_PIPE_..., which it makes before anything else and, refused, waits for
    #   without end) and the folders above its places listed, empty
    #   (sandbox.windows_lists_above), and the names of MSYS2's runtime made its own
    #   (sandbox.windows_msys: a pack's pinned bash). For every launch on Windows,
    #   whoever starts it (a launch over the broker's socket, _exec_guard, or ``command``'s
    #   caller): the same jail either way. Nothing elsewhere, or with no Windows jail.
    def _windows_needs(self, got: _Launch, req: dict) -> None:
        win = getattr(got, "win", None)
        if sys.platform != "win32" or win is None:
            return
        pack = registry.get(str(req["pack"]), self.base) if req.get("pack") else None
        asking = (got.entry, pack, *self._hosted_entries(got.entry, req))
        if any(e is not None and e.manifest.sandbox.windows_pipes for e in asking):
            win.plan["pipe_names"] = True
        if any(e is not None and e.manifest.sandbox.windows_lists_above for e in asking):
            win.lists_above()
        if any(e is not None and e.manifest.sandbox.windows_msys for e in asking):
            win.plan["msys_names"] = True

    # Returns: (whether execs are refused, the record's path or None) for ``got``: refused
    #   for an entry whose risky_commands delivery is execve-audit, for an agent a custom entry
    #   starts in a jail of its own ("exec_check": its adapter wrote that agent's flags, so its
    #   hooks are not counted on), and for a host running a
    #   skill pack that asks for the exec check over its host's jail (manifest
    #   pack.exec_check), named from the pack's manifest, never by the run.
    # Errors: Refused for a record outside the writable places, an unknown pack, or an
    #   enforcing entry given no safety check.
    def _guard_wanted(self, got: _Launch, req: dict) -> tuple[bool, Path | None]:
        # (A sender's jail, harness.entries.senders, runs only upstream's own command with what
        # Haskap made and the person said yes to, never the model's: its entry's exec check is
        # for the model's commands in the entry's own runs.)
        # (A skill pack's own entry point says its own: EntryPoint.controls.)
        ways = {got.entry.manifest.controls["risky_commands"], *(
            p.controls["risky_commands"] for p in getattr(got.entry.manifest, "entry_points", ())
            if getattr(p, "controls", None) and p.id == str(req.get("own_point") or ""))}
        enforce = "execve-audit" in ways and not req.get("sender") or bool(req.get("exec_check"))
        if req.get("pack"):
            pack = registry.get(str(req["pack"]), self.base)
            if pack is None:
                raise Refused(f"no skill pack {req['pack']!r}")
            enforce = enforce or bool(pack.manifest.pack is not None
                                      and pack.manifest.pack.exec_check)
        raw = str(req.get("exec_record") or "")
        record = _real(raw) if raw else None
        if record is not None and not _within(record.parent, self.writable):
            raise Refused(f"its exec record must be in the run's writable places: {raw}")
        if enforce and got.risk is None:
            raise Refused(f"{got.entry.manifest.name} checks commands at exec; no safety "
                          "check was given")
        return enforce, record

    # Returns: A new folder for one launch's containers, in the run's own writable place: two
    #   steps of one run may have the same entry at work at the same time (harness.host.routes).
    def _launch_folder(self, kind: str, name: str) -> Path:
        import tempfile

        base = Path(self.writable[0]) / kind
        base.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=f"{name}-", dir=base))

    # Returns: The container engine for ``entry`` (sandbox.needs "container-engine"),
    #   serving a Docker-compatible socket that starts only its pinned engine_images as
    #   Haskap container sandboxes: each on its pinned image, no network but the run's single
    #   way out (``proxy_sock``, or none), every command checked by the run's risk service
    #   (``risk_raw`` is the run's view of its socket), and held to the manifest's memory
    #   limit. Its work is under the run's own writable place, thrown away with the run. What
    #   its containers may ask to be given is told it once the jail's places are known (give).
    # Errors: Refused when containers or a memory limit cannot run here, or no image is given.
    def _engine_for(self, entry, risk_raw: str, proxy_sock):
        from harness.runtime import container, container_engine, memory_limit

        why = container.problem() or memory_limit.problem()
        if why:
            raise Refused(f"{entry.manifest.name} starts containers of its own, and {why}")
        images = {img.ref: img.digest for img in entry.manifest.sandbox.engine_images}
        for ref, digest in images.items():
            if container.installed(container.Pin(ref=ref, digest=digest)) is None:
                raise Refused(f"{entry.manifest.name}'s pinned image {ref}@{digest} is not "
                              "pulled (install the entry)")
        work = self._launch_folder("container-engine", entry.id)
        risk_host = str(self._tmp_path(risk_raw)) if risk_raw else ""

        def check(command: str, cwd: str) -> tuple[bool, str]:
            if not risk_host:
                return False, "no safety check is connected"
            from adapters._shared.injail import risk_client

            return risk_client.ask(command, cwd, path=risk_host)

        way = (proxy_sock, PROXY_PORT) if proxy_sock is not None else None
        return container_engine.Engine(
            images, work, way_out=way, risk=check, socket_dir=self.private_tmp,
            memory_mb=int(entry.manifest.compute.memory_mb))

    # Returns: The container daemon for manifest ``m`` (sandbox.needs "container-daemon"):
    #   harness.runtime.podman_engine's, its work under the run's own writable place (thrown away
    #   with the run), its image store the entry's own (kept between its runs), its only route
    #   out the run's way out (``proxy_sock``, or none), the run's writable places (``rw``) the
    #   only files of the run its containers may bind, held to the manifest's memory limit.
    # Errors: Refused when it cannot run here or does not start (its log's end said).
    def _daemon_for(self, m, proxy_sock, rw, mounts=()):
        from harness import paths
        from harness.entries import (
            ask_person,
            meter_service,
            rendered_skills,
            signin_hold,
        )
        from harness.runtime import podman_engine

        # What a container of the run may be given beside the run's writable places: the
        # jail's own read-only places (bound at their own paths: its installations, adapter
        # helpers, pinned programs), read-only; the jail's other writable places at their own
        # paths (an agent's own sign-in folder); and the run's service sockets at the jail's
        # paths (an orchestrator's agents in containers check each command and skill there, ask
        # for the plan's sign-in and count their requests). Nothing the jail itself does not
        # have.
        sockets = {RISK_INSIDE, meter_service.SOCKET_INSIDE, ask_person.SOCKET_INSIDE,
                   rendered_skills.SOCKET_INSIDE, signin_hold.SOCKET_INSIDE}
        three = [x for x in mounts if len(x) == 3]
        readable = [x[1] for x in three if x[0] == "--ro-bind" and x[1] == x[2]]
        given = [(x[1], x[2]) for x in three if x[0] == "--bind" and x[2] in sockets]
        own = [Path(x[1]) for x in three if x[0] == "--bind" and x[1] == x[2]
               and os.path.isdir(x[1])]

        why = podman_engine.problem()
        if why:
            raise Refused(f"{m.name} builds and runs containers, and {why}")
        work = self._launch_folder("container-daemon", m.id)
        try:
            return podman_engine.PodmanEngine(
                work, paths.data_dir() / "container-storage" / m.id, way_out=proxy_sock,
                writable=list(dict.fromkeys(
                    [*(p for p in rw if _within(p, self.writable)), *own])),
                readable=readable, sockets=given, also_ports=(PROXY_PORT,),
                memory_mb=int(m.compute.memory_mb or 4096), socket_dir=self.private_tmp, begin=False,
                # The GPU for its containers when it takes one and this computer has one.
                devices=[g[1] for g in _gpu_mounts(m) if g[0] == "--dev-bind"])
        except podman_engine.DaemonError as exc:
            raise Refused(f"{m.name}'s container daemon could not start: {exc}") from exc

    # Returns: The container engine for skill pack ``pack``'s container tools
    #   (pack.container_tools), serving the socket its host's container tool asks: it starts
    #   only the pack's pinned engine_images, each container with no network at all, every
    #   command checked by the run's risk service (``risk_raw``, the run's view of its
    #   socket), held to the pack's memory limit, and seeing only what its host may write
    #   that is in the run's own places (``rw_named``: (path the host sees, real path)),
    #   behind the same covers as its host's jail (``covers``), and the pack's read-only
    #   folders its manifest names. Never a way out, and never the host's plan sign-in.
    # Errors: Refused when containers or a memory limit cannot run here, or an image or the
    #   pack is not installed as pinned.
    def _pack_engine_for(self, pack, risk_raw: str, rw_named, covers):
        from harness.runtime import container, container_engine, memory_limit

        m = pack.manifest
        why = container.problem() or memory_limit.problem()
        if why:
            raise Refused(f"{m.name}'s programs run on its pinned images, and {why}")
        images = {img.ref: img.digest for img in m.sandbox.engine_images}
        for ref, digest in images.items():
            if container.installed(container.Pin(ref=ref, digest=digest)) is None:
                raise Refused(f"{m.name}'s pinned image {ref}@{digest} is not pulled "
                              "(install the entry)")
        try:
            image_binds = packs_mod.container_mounts(pack)
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        binds = [(real, str(named), False) for named, real in rw_named
                 if _within(real, self.writable)]
        work = self._launch_folder("container-engine", pack.id)
        risk_host = str(self._tmp_path(risk_raw)) if risk_raw else ""

        def check(command: str, cwd: str) -> tuple[bool, str]:
            if not risk_host:
                return False, "no safety check is connected"
            from adapters._shared.injail import risk_client

            return risk_client.ask(command, cwd, path=risk_host)

        return container_engine.Engine(
            images, work, way_out=None, risk=check, socket_dir=self.private_tmp,
            memory_mb=int(m.compute.memory_mb), binds=binds, image_binds=image_binds,
            covers=covers, shared=self._shared_roots())

    # Returns: (the service stack of skill pack ``pack`` for this launch, not yet started;
    #   the gate to its MCP server, or None when it has none). Everything about the stack is
    #   from the pack's manifest, never the run's request: its pinned images, its steps, each
    #   step's read-only folders of the pack's adapter, its shared volumes and the state folder
    #   its steps hand on through (new for each launch, in the run's writable places), and for
    #   its end jobs the run's outputs folder, which must be one the launch may write
    #   (``rw_named``). Each "{secret}" in a step's settings is one new random secret. The
    #   gate checks every code call with the run's risk service (``risk_raw``, the run's view
    #   of its socket).
    # Errors: Refused when containers or a memory limit cannot run here, an image is not
    #   pulled as pinned, a folder is not the adapter's, or the outputs folder is not one the
    #   launch may write.
    def _stack_for(self, pack, risk_raw: str, req: dict, rw_named):
        from harness.entries import stack_gate
        from harness.entries.manifest import STACK_SECRET
        from harness.runtime import container, memory_limit, service_stack

        m = pack.manifest
        st = m.sandbox.stack
        why = container.problem() or memory_limit.problem()
        if why:
            raise Refused(f"{m.name} runs its own server stack, and {why}")
        risk_host = str(self._tmp_path(risk_raw)) if risk_raw else ""
        roots = {}
        for img in st.images:
            got = container.installed(container.Pin(ref=img.ref, digest=img.digest))
            if got is None:
                raise Refused(f"{m.name}'s pinned image {img.ref}@{img.digest} is not pulled "
                              "(install the entry)")
            roots[img.ref] = got
        outputs = None
        if any(s.outputs for s in st.end):
            raw = str(req.get("outputs") or "")
            if not raw:
                raise Refused(f"{m.name}'s stack exports into the run's outputs folder, and "
                              "none was named")
            outputs = _real(raw)
            if not any(outputs == real for _n, real in rw_named) or \
                    not _within(outputs, self.writable):
                raise Refused(f"its outputs folder {raw} is not one it may write")
        work = self._launch_folder("service-stack", pack.id)
        state = work / "state"
        state.mkdir()
        adapter = pack.adapter_dir.resolve()
        secret = service_stack.new_secret()

        def step(s) -> service_stack.Step:
            binds = []
            for inside, rel in sorted(s.mounts.items()):
                real = (adapter / rel).resolve()
                if adapter not in real.parents or not real.is_dir():
                    raise Refused(f"{m.name}: {rel} is not a folder of its adapter")
                binds.append((real, inside, True))
            for inside, vol in sorted(s.volumes.items()):
                shared = work / "volumes" / vol
                shared.mkdir(parents=True, exist_ok=True)
                binds.append((shared, inside, False))
            if s.state:
                binds.append((state, s.state, False))
            if s.outputs:
                binds.append((outputs, s.outputs, False))
            rootfs, cfg = roots[s.image]
            return service_stack.Step(
                name=s.name, rootfs=rootfs, image_env=cfg, argv=tuple(s.argv), user=s.user,
                workdir=s.workdir,
                env={k: v.replace(STACK_SECRET, secret) for k, v in s.env.items()},
                port=s.port, ready_file=s.ready_file, job=s.job, timeout_s=s.timeout_s,
                binds=tuple(binds))

        egress = None
        if st.egress:
            # Its services' one way out: the hosts its manifest names, on port 443, each
            # connection recorded with the stack's own events (and in its work folder).
            egress = _StackEgress(m.network.hosts, parent=self.private_tmp,
                                  record=work / "hosts.jsonl", entry_id=pack.id)
        try:
            stack = service_stack.Stack(
                [step(s) for s in st.steps], [step(s) for s in st.end], work=work,
                memory_mb=st.memory_mb, relays=(st.mcp.port,) if st.mcp else (),
                socket_dir=self.private_tmp, name=pack.id,
                egress=egress.path if egress is not None else None)
        except Refused:
            if egress is not None:
                egress.close()
            container._rmtree(work)
            raise
        if egress is not None:
            egress.emit = stack.records.append
            stack.closers.append(egress.close)
        if st.mcp is None:
            return stack, None

        def check(command: str, cwd: str) -> tuple[bool, str]:
            if not risk_host:
                return False, "no safety check is connected"
            from adapters._shared.injail import risk_client

            return risk_client.ask(command, cwd, path=risk_host)

        def token() -> str:
            if not st.mcp.token_file:
                return ""
            return _read_small(state / st.mcp.token_file)

        try:
            gate = stack_gate.Gate(
                stack.socket(st.mcp.port), path=st.mcp.path, tools=st.mcp.tools,
                code_tools=dict(st.mcp.code_tools), language=st.mcp.code_language,
                token=token, token_param=st.mcp.token_param, risk=check,
                emit=stack.records.append, socket_dir=self.private_tmp)
        except OSError as exc:
            stack.close()
            raise Refused(f"the gate to {m.name}'s MCP server could not be made: {exc}") \
                from exc
        return stack, gate

    # Returns: On a machine, what its agent starts skill pack ``pack``'s container tools'
    #   engine with there (remote.Launch.engine), from the same parts as _pack_engine_for
    #   here: its pinned images, its memory limit, no way out, the run's places its host may
    #   write (``rw_named``) and the pack's read-only folders (each mapped to the machine's
    #   copy there), and the same covers as its host's jail.
    # Errors: Refused when the pack is not installed as pinned.
    def _pack_engine_remote(self, pack, rw_named, covers) -> dict:
        m = pack.manifest
        try:
            image_binds = packs_mod.container_mounts(pack)
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        got = _machine_engine(m, self.private_tmp, way_out=False)
        got["binds"] = [(str(real), str(named), False) for named, real in rw_named
                        if _within(real, self.writable)]
        got["image_binds"] = {ref: [(str(s), str(t), bool(r)) for s, t, r in rows]
                              for ref, rows in image_binds.items()}
        got["covers"] = [tuple(str(a) for a in g) for g in covers]
        return got

    # Returns: (on a machine, what its agent starts skill pack ``pack``'s service stack with
    #   there (remote.Launch.stack), from the pack's manifest alone as _stack_for here: its
    #   pinned images, its steps and end jobs with their adapter folders (read-only), shared
    #   volumes, state folder and, for an end job, the run's outputs folder (which must be one
    #   the launch may write: ``rw_named``), one new secret for every "{secret}", its MCP gate's
    #   settings and the stand-in path its socket there is bound where; its egress gate here,
    #   reached through the tunnel home, or None).
    # Errors: Refused when a folder is not the adapter's, or the outputs folder is not one the
    #   launch may write.
    def _stack_remote(self, pack, req: dict, rw_named):
        from harness.entries.manifest import STACK_SECRET
        from harness.runtime import service_stack

        m = pack.manifest
        st = m.sandbox.stack
        outputs = None
        if any(s.outputs for s in st.end):
            raw = str(req.get("outputs") or "")
            if not raw:
                raise Refused(f"{m.name}'s stack exports into the run's outputs folder, and "
                              "none was named")
            outputs = _real(raw)
            if not any(outputs == real for _n, real in rw_named) or \
                    not _within(outputs, self.writable):
                raise Refused(f"its outputs folder {raw} is not one it may write")
        adapter = pack.adapter_dir.resolve()
        secret = service_stack.new_secret()

        def step(s) -> dict:
            binds = []
            for inside, rel in sorted(s.mounts.items()):
                real = (adapter / rel).resolve()
                if adapter not in real.parents or not real.is_dir():
                    raise Refused(f"{m.name}: {rel} is not a folder of its adapter")
                binds.append({"kind": "adapter", "src": str(real), "inside": inside})
            for inside, vol in sorted(s.volumes.items()):
                binds.append({"kind": "volume", "name": vol, "inside": inside})
            if s.state:
                binds.append({"kind": "state", "inside": s.state})
            if s.outputs:
                binds.append({"kind": "outputs", "src": str(outputs), "inside": s.outputs})
            return {"name": s.name, "image": s.image, "argv": list(s.argv), "user": s.user,
                    "workdir": s.workdir,
                    "env": {k: v.replace(STACK_SECRET, secret) for k, v in s.env.items()},
                    "port": s.port, "ready_file": s.ready_file, "job": s.job,
                    "timeout_s": s.timeout_s, "binds": binds}

        got = {"store": pack.id, "name": pack.id, "memory_mb": int(st.memory_mb),
               "images": {img.ref: img.digest for img in st.images},
               "assembled": _assembled_locks(st.images),
               "steps": [step(s) for s in st.steps], "end": [step(s) for s in st.end],
               "mcp": None, "gate": "", "egress": "", "records": []}
        if st.mcp is not None:
            got["mcp"] = {"port": st.mcp.port, "path": st.mcp.path, "tools": list(st.mcp.tools),
                          "code_tools": dict(st.mcp.code_tools),
                          "language": st.mcp.code_language, "token_file": st.mcp.token_file,
                          "token_param": st.mcp.token_param}
            got["gate"] = str(Path(self.private_tmp) / f"stack-gate-{os.urandom(6).hex()}.sock")
        egress = None
        if st.egress:
            # Its services' one way out, here: the hosts its manifest names, on port 443, each
            # connection given to the run with the stack's own events.
            egress = _StackEgress(m.network.hosts, parent=self.private_tmp, entry_id=pack.id)
            egress.emit = got["records"].append
            got["egress"] = str(egress.path)
        return got, egress

    # Returns: A virtual display (not yet started) for ``req``'s entry when its manifest
    #   needs one, else None.
    # Errors: Refused when this computer has no X server for it.
    def display_for(self, req: dict):
        entry = registry.get(str(req.get("entry") or ""), self.base)
        pack = registry.get(str(req.get("pack") or ""), self.base) if req.get("pack") else None
        pack_m = pack.manifest if pack is not None else None
        if entry is None or req.get("sender") or (
                "display" not in _needs(entry.manifest) + _needs(pack_m)
                and not any(_may_display(m, False) for m in (entry.manifest, pack_m))):
            return None
        from harness.runtime import display

        if sys.platform == "win32":
            # A desktop of its own, made with its AppContainer (display.WindowsDesktop).
            return display.WindowsDesktop()
        found = display.server()
        if found is None:
            raise Refused(f"{entry.manifest.name} {display.problem()}")
        return display.Display(found)

    # Returns: The browser (harness.runtime.browser_relay.BrowserService, not yet started) for
    #   ``req``'s entry when its manifest needs one, else None: the pinned browser of its
    #   installation (manifest sandbox.browser), its record and downloads folder where the run
    #   names them (each in the run's writable places), the folders a page may be given files
    #   from (the same), and the pages it may still visit. ``on_event`` gets its asks
    #   (browser_approval) and its stop (browser_limit).
    # Errors: Refused for a place outside the run's writable places, or no pinned browser.
    def browser_for(self, req: dict, on_event=None):
        entry = registry.get(str(req.get("entry") or ""), self.base)
        if entry is not None and "browser" not in _needs(entry.manifest) and req.get("pack"):
            # A skill pack that needs the browser (one whose MCP server drives it): its host's
            # run is given the pack's, as run._browser_of counts the pack's needs.
            pack = registry.get(str(req["pack"]), self.base)
            if pack is not None and "browser" in _needs(pack.manifest):
                entry = pack
        if entry is None or "browser" not in _needs(entry.manifest) or req.get("sender"):
            return None
        from harness.runtime import browser_relay

        installed = install.installed(entry)
        rel = str(getattr(entry.manifest.sandbox, "browser", "") or "")
        if rel:
            binary = (installed / rel).resolve() if installed is not None else None
            if binary is None or installed.resolve() not in binary.parents or \
                    not binary.is_file():
                raise Refused(f"{entry.manifest.name}'s pinned browser is not in its "
                              "installation")
        else:
            # The browser Haskap pins for its relay on every platform (relay_browser).
            from harness.runtime import toolchains

            binary = toolchains.pinned_tool("relay_browser")
            if binary is None:
                raise Refused(f"{entry.manifest.name}'s browser (Haskap's pinned relay browser) "
                              "is not installed: install the entry again")
        asked = req.get("browser") if isinstance(req.get("browser"), dict) else {}

        def place(raw, what: str) -> Path:
            p = Path(os.path.normpath(str(raw or "")))
            if not p.is_absolute() or not _within(p.parent.resolve(), self.writable) or \
                    p.is_symlink():
                raise Refused(f"its browser's {what} must be in the run's writable places: {raw}")
            return p

        record = place(asked.get("record"), "record") if asked.get("record") else None
        if not asked.get("downloads"):
            raise Refused("no folder was given for its browser's downloads")
        downloads = place(asked["downloads"], "downloads folder")
        uploads = tuple(place(u, "upload folder") for u in asked.get("uploads") or ())
        # A profile it keeps (LaunchPlan.browser_profile): a folder inside the home Haskap
        # keeps for the entry, never the home itself, never through a link.
        profile = None
        if asked.get("profile"):
            raw, kept_home = Path(os.path.normpath(str(asked["profile"]))), _given_home(entry, req)
            homes_of = _homes(entry, kept_home)
            if kept_home is not None:
                raw = kept_home.real(raw)
            profile = raw.resolve()
            if not raw.is_absolute() or raw.is_symlink() or profile in homes_of or not _within(profile, homes_of):
                raise Refused("its browser's profile must be a folder of the home Haskap "
                              f"keeps for it: {asked['profile']}")
            # (Its name is looked up this once: a run at work could put a link there afterwards.)
            home = next(h for h in homes_of if h in profile.parents)
            try:
                anchored.folder(home, profile.relative_to(home).as_posix(), mode=0o700)
            except OSError as exc:
                raise Refused(f"its browser's profile {profile.name} cannot be made: {exc}") from exc
        try:
            pages = int(asked.get("max_pages", browser_relay.PAGE_LIMIT))
        except (TypeError, ValueError):
            pages = browser_relay.PAGE_LIMIT
        return browser_relay.BrowserService(
            binary, record=record, downloads=downloads, uploads=uploads, max_pages=pages,
            on_event=on_event, entry_id=entry.id, parent=self.private_tmp, profile=profile,
            shared=tuple(self._shared_roots()))

    # Stops ``proc``'s whole jail: a resume and a stop to all of it, a kill after STOP_GRACE.
    #   On macOS also every process under its policy's mark, also once ``proc`` itself has
    #   ended (one spawned out of its group outlives its parent otherwise).
    def _end(self, proc: subprocess.Popen) -> None:
        with self._lock:
            mark = self._marks.get(proc, "")
        if proc.poll() is not None:
            self._sweep(mark)
            return
        _signal_tree(proc.pid, SIGCONT, mark)
        _signal_tree(proc.pid, signal.SIGTERM, mark)
        deadline = time.monotonic() + STOP_GRACE
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if proc.poll() is None:
            _signal_tree(proc.pid, SIGKILL, mark)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
        self._sweep(mark)

    # macOS: kills every process under policy mark ``mark`` until none is left
    #   (macos_process.sweep). Returns: the pids still running ([] off macOS, without a mark).
    @staticmethod
    def _sweep(mark: str) -> list[int]:
        if sys.platform != "darwin" or not mark:
            return []
        from harness.platform.macos import macos_process

        return macos_process.sweep(mark)

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            f = conn.makefile("rb")

            sending = threading.Lock()

            def send(obj: dict) -> None:
                with sending, contextlib.suppress(OSError):
                    conn.sendall(json.dumps(obj).encode() + b"\n")

            screen = guard = got = browser = None
            env_r = env_w = -1

            # Starts what its jail is given that runs beside it: its display, its browser, its
            # skill pack's servers.
            def beside() -> None:
                if screen is not None:
                    # Its own display, up before it starts, down when it ends.
                    with self._lock:
                        self._displays.add(screen)
                    screen.start()
                if browser is not None and sys.platform not in ("darwin", "win32"):
                    # Its own browser and relay, up before it starts, down when it ends.
                    browser.start()
                if got.stack is not None:
                    # Its skill pack's server stack, up and set up before its host starts.
                    got.stack.start()

            stream = False
            # What its browser asked for, and its stop at the run's page-visit limit
            # (harness.runtime.browser_relay): sent to the run as they come; at the limit the
            # entry is stopped, with the browser's reason.
            ended = {"proc": None, "why": ""}

            def from_browser(e: dict) -> None:
                send(e)
                if e.get("event") == "browser_limit" and not ended["why"]:
                    ended["why"] = str(e.get("why") or "stopped at the page-visit limit")
                    if ended["proc"] is not None:
                        threading.Thread(target=self._end, args=(ended["proc"],),
                                         daemon=True).start()

            try:
                req = json.loads(f.readline() or b"{}")
                stream = isinstance(req, dict) and bool(req.get("stream"))
                if not isinstance(req, dict) or req.get("op") != "launch":
                    raise Refused("the first message must be a launch")
                if req.get("machine"):
                    # On a machine (harness.entries.remote): the same checks, the jail
                    # built by the same code, run there.
                    return self._serve_remote(req, f, send)
                screen = self.display_for(req)
                browser = self.browser_for(req, from_browser)
                if browser is not None and sys.platform in ("darwin", "win32"):
                    # On a Mac the entry reaches the relay at a loopback port the relay takes
                    # when it starts, and its jail's policy must name that port; on Windows
                    # the relay's socket is granted to the jail (an ACL on the file), so it
                    # must be there: so its browser is up before its jail is built, not after.
                    browser.start()
                got = self._launch(req, display=screen, browser=browser,
                                   waits=lambda report: send({"event": "waits", "cache": report}),
                                   stop=lambda: _asked_to_stop(conn))
                # Its environment reaches its program through a descriptor (JailSpec.env_fd),
                # never through the start environment of bubblewrap or the forwarder.
                env_r, env_w = os.pipe()
                from adapters._shared.injail import helper_bin
                from harness.runtime import env_exec

                # (env_exec natively where the binary is chosen for it, but not in a container's
                # root, whose programs start through the host's loader.)
                got.layout = dataclasses.replace(
                    got.layout, env_fd=env_r, env_python=_system_python(),
                    env_helper=(helper_bin.binary(env_exec.__file__)
                                if got.layout.root is None else None))
                if sys.platform.startswith("linux"):
                    # (First: the sockets of these are among the places held.)
                    beside()
                    got.hold(self._shared_roots())
                cmd, asked, tokens = got.cmd(apart=False), got.env, got.tokens
                guard = self._exec_guard(got, req, cmd)
                if guard is not None:
                    try:
                        cmd = guard.wrap(cmd)
                    except execve_guard.Unavailable as exc:
                        raise Refused(f"the exec check cannot run here: {exc}") from exc
                if not sys.platform.startswith("linux"):
                    beside()
            except Exception as exc:  # noqa: BLE001 - every refusal is answered, nothing runs
                if screen is not None:
                    self._close_display(screen)
                if browser is not None:
                    browser.close()
                if guard is not None:
                    guard.close()
                if got is not None:
                    got.unmake()
                _close_fds(env_r, env_w)
                from harness.entries import entry_cache

                send({"event": "refused", "reason": str(exc),
                      **({"stopped": True} if isinstance(exc, entry_cache.Stopped) else {})})
                return
            if isinstance(got.signin, _start_hold()):
                # Waits for any other Claude Code of the account where it may renew the sign-in.
                got.signin.begin()
            watch = None
            # A launch made by Launch has its Windows jail here (None elsewhere).
            win = getattr(got, "win", None)
            scope = []
            if got.memory_mb and win is None:
                # Its whole jail in a scope of its own, held to its memory limit; systemd-run
                # runs it in place, so its pid, signals and descriptors are unchanged.
                from harness.runtime import memory_limit

                unit = memory_limit.unit_name(got.entry.id)
                scope = memory_limit.argv(got.memory_mb, unit, got.tasks_max or None)
                watch = memory_limit.Watch(unit, got.memory_mb)
            elif sys.platform.startswith("linux"):
                # One without a limit, where its jail would share a group with the person's own programs.
                scope = jail_scope.prefix()
            # Behind the exec check's helper: the scope holds the jail alone, never the
            # check's own supervisor (ExecGuard.under).
            cmd = guard.under(scope, cmd) if guard is not None else [*scope, *cmd]
            try:
                bus = {}
                if watch is not None:
                    from harness.runtime import memory_limit

                    bus = memory_limit.bus_env()
                # The jail itself starts with an environment of its own (START_ENV and the
                # memory scope's bus), holding no token; its program's is written to the
                # descriptor it inherits.
                if win is not None:
                    # Windows: its launcher reads the environment from the one handle it
                    # inherits (named in its plan), and holds the job every process of the
                    # jail is in (harness.platform.windows.windows_jail).
                    from harness.platform.windows import windows_jail

                    proc = windows_jail.popen(
                        win, env_r, env={**START_ENV, **bus},
                        stdin=subprocess.PIPE if stream else subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE if stream else subprocess.STDOUT)
                else:
                    proc = subprocess.Popen(cmd, env={**START_ENV, **bus},
                                            stdin=subprocess.PIPE if stream else subprocess.DEVNULL,
                                            stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE if stream else subprocess.STDOUT,
                                            start_new_session=True, preexec_fn=no_core.off,  # noqa: PLW1509 - see no_core
                                            pass_fds=(*(guard.pass_fds if guard else ()), env_r,
                                                      *jail.held_fds(got.layout)))
            except OSError as exc:
                if screen is not None:
                    self._close_display(screen)
                if browser is not None:
                    browser.close()
                if guard is not None:
                    guard.close()
                got.unmake()
                _close_fds(env_r, env_w)
                send({"event": "refused", "reason": str(exc)})
                return
            os.close(env_r)
            got.layout = jail.release(got.layout)
            mark = got.mac.mark if got.mac is not None else ""
            if mark:
                with self._lock:
                    self._marks[proc] = mark
            if got.mac is not None and got.mac.relay is not None:
                # macOS: the way out's relay carries this jail's connections only, now that
                # there is a process to recognise them by (macos_jail.LoopbackRelay).
                got.mac.relay.owned_by(proc.pid)
            if browser is not None and got.mac is not None:
                # macOS: its browser relay's loopback port serves this jail alone, too.
                browser.owned_by(proc.pid)
            # The bus is systemd-run's alone (memory_limit.BUS_VARS): never the program's.
            _write_env(env_w, got.program_env(
                {**subprocess_env(asked, harness_tools=False), **tokens}))
            if guard is not None:
                try:
                    guard.start()
                except execve_guard.Unavailable as exc:
                    # The helper exits 126 without running anything.
                    self._end(proc)
                    guard.close()
                    if screen is not None:
                        self._close_display(screen)
                    if browser is not None:
                        browser.close()
                    got.unmake()
                    send({"event": "refused", "reason": str(exc)})
                    return
            if isinstance(got.signin, _start_hold()):
                got.signin.follow(proc)
            with self._lock:
                self._procs.add(proc)
            ended["proc"] = proc
            if ended["why"]:
                self._end(proc)
            stopped = threading.Event()
            tail: list[bytes] = []

            # The project's own log lines the run's signal rules name (its manifest's
            # signals: harness.entries.signals), sent as they come, at most LINES_SENT of them.
            wanted = []
            for pat in (req.get("lines") or [])[:32] if isinstance(req.get("lines"), list) \
                    else []:
                with contextlib.suppress(re.error, TypeError):
                    wanted.append(re.compile(str(pat)[:400]))
            sent_lines = [0]

            def drain() -> None:
                assert proc.stdout is not None
                for line in proc.stdout:
                    tail.append(line)
                    del tail[:-40]
                    if wanted and sent_lines[0] < LINES_SENT:
                        text = line.decode("utf-8", "replace").rstrip()[:300]
                        if any(p.search(text) for p in wanted):
                            sent_lines[0] += 1
                            send({"event": "line", "text": text})

            # A streamed launch (an orchestrator's agent in a jail of its own,
            # harness.entries.agent_jails): its stdout and stderr are sent as they come, and
            # its stdin is what the run sends.
            def forward(pipe, fd: int) -> None:
                for chunk in iter(lambda: pipe.read1(1 << 16), b""):
                    send({"event": "out", "fd": fd,
                          "data": base64.b64encode(chunk).decode("ascii")})

            readers = ([threading.Thread(target=forward, args=(proc.stdout, 1), daemon=True),
                        threading.Thread(target=forward, args=(proc.stderr, 2), daemon=True)]
                       if stream else [threading.Thread(target=drain, daemon=True)])
            for r in readers:
                r.start()
            told = len(got.stack.records) if got.stack is not None else 0
            # Its accounts kept out of its jail here (_kept_keys), and the gate that uses them.
            kept_keys = got.machine_keys
            key_gate = getattr(kept_keys, "gate", None)
            send({"event": "started", "pid": proc.pid,
                  # Which accounts' keys stay outside its jail, and why (intercept.KeyPlan).
                  **({"key_events": list(kept_keys.said)} if kept_keys is not None else {}),
                  # Which protections keep the grant token from its commands here.
                  "protections": _protections(),
                  **({"memory": {"limit_mb": watch.limit_mb, "unit": watch.unit,
                                 **({"tasks_max": got.tasks_max} if got.tasks_max else {})}}
                     if watch is not None else {}),
                  **({"stack_events": got.stack.records[:told]}
                     if got.stack is not None else {}),
                  # Its model cache, checked before it started (harness.entries.entry_cache).
                  **({"cache": got.cache_report} if got.cache_report else {})})

            def controls() -> None:
                for line in served.lines(f):
                    try:
                        msg = json.loads(line)
                        op = msg.get("op")
                    except (ValueError, AttributeError):
                        continue
                    if stream and op in ("stdin", "stdin_eof") and proc.stdin is not None:
                        with contextlib.suppress(OSError, ValueError, TypeError):
                            if op == "stdin":
                                proc.stdin.write(base64.b64decode(str(msg.get("data") or "")))
                                proc.stdin.flush()
                            else:
                                proc.stdin.close()
                    elif op == "pause":
                        if browser is not None:
                            browser.hold(True)
                        _signal_tree(proc.pid, SIGSTOP, mark)
                    elif op == "resume":
                        _signal_tree(proc.pid, SIGCONT, mark)
                        if browser is not None:
                            browser.hold(False)
                    elif op == "browser_answer" and browser is not None:
                        # The person's answer to what its browser asked (only the run sends it).
                        browser.answer(str(msg.get("id") or ""), msg.get("approved") is True,
                                       by=str(msg.get("by") or "owner")[:60])
                    elif op == "stop":
                        stopped.set()
                        self._end(proc)
                # The run went away: nothing may keep running for it.
                stopped.set()
                self._end(proc)

            threading.Thread(target=controls, daemon=True).start()
            if watch is not None:
                while proc.poll() is None:
                    watch.sample()
                    time.sleep(0.5)
            code = proc.wait()
            # The jail's own process has ended: nothing of it may keep running (on macOS a
            # process posix_spawned out of its group is found by its policy's mark), and it
            # is reported as ended only once nothing is.
            left_running = self._sweep(mark)
            with self._lock:
                self._marks.pop(proc, None)
            for r in readers:
                r.join(timeout=10)
            memory = watch.ended() if watch is not None else None
            if guard is not None:
                guard.close()
            with self._lock:
                self._procs.discard(proc)
            if win is not None:
                from harness.platform.windows import windows_jail

                windows_jail.ended(proc.pid)
            if screen is not None:
                self._close_display(screen)
            browser_memory = None
            if browser is not None:
                browser.close()
                # On a Mac its browser is held to a memory and process limit Haskap's trusted
                # side polls (browser_relay, memory_limit.PolledLimit): what that limit saw is
                # recorded with the run, as a container entry's own limit is.
                browser_memory = getattr(browser, "limit_result", None) or None
            stack_events, stack_problems = [], []
            if got.stack is not None:
                # What its host made, exported by the stack's end jobs into the run's outputs
                # folder, before the stack is torn down (and before the run collects them).
                kept = got.stack
                stack_problems = got.finish_stack()
                stack_events = kept.records[told:]
                if stack_problems:
                    tail.append(("\n".join(["Its server stack's last steps:", *stack_problems])
                                 + "\n")
                                .encode())
            # Its model cache, recorded once nothing in its jail can change it any more.
            cache_done = got.finish_cache()
            # Each request one of its accounts' keys was put in outside its jail.
            key_gate = getattr(got.machine_keys, "gate", None)
            key_events = list(key_gate.records) if key_gate is not None else []
            got.unmake()
            send({"event": "exited", "returncode": code,
                  **({"cache": cache_done} if cache_done else {}),
                  "stopped": stopped.is_set() or bool(ended["why"]),
                  "output": b"".join(tail).decode("utf-8", "replace")[-4000:],
                  **({"stack_events": stack_events, "stack_problems": stack_problems}
                     if stack_events or stack_problems else {}),
                  **({"key_events": key_events} if key_events else {}),
                  **({"why": ended["why"]} if ended["why"] else {}),
                  **({"left_running": left_running} if left_running else {}),
                  **({"browser_memory": browser_memory} if browser_memory else {}),
                  **({"memory": memory} if memory is not None else {})})

    # Runs launch ``req`` on the machine it names (harness.machines.placement: an Incus
    # instance there, harness.entries.remote inside it): checked here exactly as a launch on
    # this computer, then its jail run there with the tunnels home; the run's pause, resume
    # and stop are relayed over the same session.
    # Every outcome is sent on ``f``'s connection (refused, or started then exited).
    def _serve_remote(self, req: dict, f, send) -> None:
        from harness.entries import pack_kept, remote

        got = browser = None
        sessions: list = []
        ended = {"why": ""}

        # Its browser's asks and its stop at the page-visit limit, as on this computer: the
        # stop goes to the machine over the same session.
        def from_browser(e: dict) -> None:
            send(e)
            if e.get("event") == "browser_limit" and not ended["why"]:
                ended["why"] = str(e.get("why") or "stopped at the page-visit limit")
                for sess in sessions:
                    with contextlib.suppress(OSError, ValueError, AttributeError):
                        sess.stdin.write(b"stop\n")
                        sess.stdin.flush()

        try:
            # Its browser runs on this computer; the jail there reaches the relay through
            # the tunnel home (remote.Launch.tunnels).
            browser = self.browser_for(req, from_browser)
            got = self._launch(req, remote=True, browser=browser)
            enforce, record = self._guard_wanted(got, req)
            # Its processes marked for the exec check (LaunchPlan.exec_check_marked: a Roo Code
            # project's MCP servers) checked at exec there too, as here (_exec_guard).
            marked = bool((req.get("plan") or {}).get("exec_check_marked")) \
                and got.risk is not None
            machine = str(req["machine"])
            # A stand-in machine's transport (tests), else the machine's Incus
            # (harness.machines.placement).
            transport = self.machines(machine) if self.machines is not None else None
            kept_home = _given_home(got.entry, req)
            pack = registry.get(str(req["pack"]), self.base) if got.pack_homes else None
            own = _homes(got.entry, kept_home)
            launch = remote.Launch(
                entry_name=got.entry.manifest.name, machine=machine, spec=got.layout, argv=got.argv,
                env={**subprocess_env(got.env, harness_tools=False), **got.tokens},
                writable=list(self.writable), project=Path(str(req["working_copy"])) if req.get("working_copy") else None,
                results=Path(str(req["results"])) if req.get("results") else None,
                shared=[*own, *_kept_programs(got.entry), *got.pack_homes],
                apart=kept_home is not None, locked=got.pack_homes,
                # (A key or a sign-in kept in a file there is never sent.)
                staying={**dict.fromkeys(own, pack_kept.staying(got.entry)),
                         **(dict.fromkeys(got.pack_homes, pack_kept.staying(pack)) if pack is not None else {})},
                names=dict.fromkeys(got.pack_homes, pack.manifest.name if pack is not None else ""),
                databases=_kept_databases(got.entry, (req.get("plan") or {}).get("kept_databases") or [], kept_home),
                risk=got.risk, gpu=got.gpu,
                proxy=got.layout.forward.socket if got.layout.forward else None,
                guard=({"enforce": enforce, "agent": got.entry.id,
                        "record": str(record) if record else "", "marked": marked,
                        "starts": _starts(got, req)}
                       if enforce or record or marked else None),
                display=any("display" in _needs(m) or _may_display(m, True) for m in (
                    got.entry.manifest, _pack_manifest(req, self.base))),
                display_pinned=_pinned_display(),
                memory_mb=got.memory_mb, tasks_max=got.tasks_max,
                need_mb=int(got.entry.manifest.compute.memory_mb),
                login_shell=got.login_shell, daemon=got.daemon, engine=got.machine_engine,
                stack=got.machine_stack, appliance=got.machine_appliance, keys=got.machine_keys,
                own_programs=list(got.machine_own),
                tunnels=(*((browser.socket,) if browser is not None else ()), *got.tunnels))
            if browser is not None:
                browser.start()
        except Exception as exc:  # noqa: BLE001 - every refusal is answered, nothing runs
            if browser is not None:
                browser.close()
            if got is not None:
                got.unmake()
            send({"event": "refused", "reason": str(exc)})
            return

        def ops():
            for line in served.lines(f):
                try:
                    msg = json.loads(line)
                    op = msg.get("op")
                except (ValueError, AttributeError):
                    continue
                if op == "browser_answer" and browser is not None:
                    browser.answer(str(msg.get("id") or ""), msg.get("approved") is True,
                                   by=str(msg.get("by") or "owner")[:60])
                    continue
                if op in ("pause", "resume") and browser is not None:
                    browser.hold(op == "pause")
                if op in ("pause", "resume", "stop"):
                    yield op

        def started(session) -> None:
            # Stopping the broker ends the session, which stops the jail there.
            sessions.append(session)
            with self._lock:
                self._procs.add(session)

        said: list[str] = []

        def tell(obj: dict) -> None:
            said.append(str(obj.get("event")))
            if obj.get("event") == "exited":
                got.unmake()
                if ended["why"]:
                    obj = {**obj, "stopped": True, "why": ended["why"]}
            send(obj)

        try:
            if transport is not None:
                # The stand-in may give a machine of its own (one in an instance), else a
                # transport to it.
                m = transport if isinstance(transport, remote.Machine) else remote.Machine(
                    transport, root=self.remote_root)
                remote.run(m, launch, tell, ops(), on_start=started)
            else:
                from harness.machines import placement

                placement.run(machine, launch, tell, ops(), on_start=started,
                              resumable=bool(req.get("resumable")))
        except Exception as exc:  # noqa: BLE001 - refused before anything ran there
            if "started" in said:
                # It ran there and something failed after: it ended, unsuccessfully.
                send({"event": "exited", "returncode": -1, "stopped": False,
                      "output": f"the run on the machine failed: {exc}"})
            else:
                send({"event": "refused", "reason": str(exc)})
        finally:
            got.unmake()
            if browser is not None:
                browser.close()
            with self._lock:
                for s in sessions:
                    self._procs.discard(s)


# Returns: The manifest of the skill pack ``req`` names (its host's run), or None.
def _pack_manifest(req: dict, base: Path | None):
    pack = registry.get(str(req.get("pack") or ""), base) if req.get("pack") else None
    return pack.manifest if pack is not None else None


# Returns: The pinned Xvfb installed here (harness.runtime.display.pinned), or None.
def _pinned_display():
    from harness.runtime import display

    try:
        return display.pinned()
    except Exception:  # noqa: BLE001 - an unreadable pin is none
        return None


# Returns: The skills of skill pack ``pack_id`` as (name, folder) pairs, its source checked
#   unchanged (tree hash), when ``host_id`` is one of its hosts; the pack's own plugin hooks and
#   the folders its hooks run too (manifest pack.plugin, harness.entries.packs.plugin_parts),
#   and for Claude Code its plugin agents, which no other host reads as files.
# Errors: Refused for an unlisted pack, a pack this entry does not host, or a changed source.
def _pack_skills(pack_id: str, host_id: str, base: Path | None):
    from harness.entries import packs

    pack = registry.get(pack_id, base)
    if pack is None or pack.manifest.pack is None:
        raise Refused(f"no skill pack {pack_id!r}")
    if host_id not in pack.manifest.pack.hosts:
        raise Refused(f"{pack.manifest.name} does not run on {host_id}")
    why = pack.source_refusal()
    if why:
        raise Refused(f"{pack.manifest.name}: {why}")
    try:
        # (Its one plugin's agents are Claude Code's; its hooks run on every host.)
        parts = tuple(p for p in packs.plugin_parts(pack)
                      if host_id == "claude-code" or p[0] != "agents")
        # A pack of several plugins: each plugin's folder whole (its agents, commands, hooks,
        # Workflow scripts and what they use) for Claude Code, its agents (and commands) for
        # Codex and OpenCode, which are given them as agent roles and agents.
        plugins = tuple((p.name, p.root) for p in packs.pack_plugins(pack))
        more = (tuple(("agents", f.parent) for f in packs.more_agents(pack))
                if host_id == "claude-code" else ())
        return (*packs.skills(pack), *parts, *more, *plugins)
    except ValueError as exc:
        raise Refused(str(exc)) from exc


# Returns: (the skill pack ``req`` names, or None; the jail arguments giving its host the
#   pack's tools: its installation read-only at its own path and, in packs.TOOLS_INSIDE, a
#   link per tool named by its command; for a pack with a brief, its pinned source
#   read-only, checked unchanged; for a pack with MCP servers, its adapter folder and its
#   environment's interpreter read-only), named from the pack's manifest alone. No pack, or
#   a pack with none of these: (that pack or None, []).
# Errors: Refused when its tools are not installed as pinned.
def _pack_tool_mounts(req: dict, base: Path | None):
    if not req.get("pack"):
        return None, []
    from harness.entries import packs

    pack = registry.get(str(req["pack"]), base)
    if pack is None:
        raise Refused(f"no skill pack {req['pack']!r}")
    pack = packs.for_host(pack)
    from harness.entries import licence_accept

    # A licence the person must accept first (install.accept) is accepted, as pinned, before
    # it runs, whatever is installed (harness.entries.licence_accept).
    try:
        licence_accept.require(pack)
    except licence_accept.NotAccepted as exc:
        raise Refused(str(exc)) from exc
    try:
        root, found = packs.tools(pack)
    except ValueError as exc:
        raise Refused(str(exc)) from exc
    out: list[tuple[str, ...]] = []
    if pack.manifest.pack is not None and pack.manifest.pack.brief \
            and pack.source_dir is not None:
        why = pack.source_refusal()
        if why:
            raise Refused(f"{pack.manifest.name}: {why}")
        src = pack.source_dir.resolve()
        out.append(("--ro-bind", str(src), str(src)))
    if pack.manifest.pack is not None and pack.manifest.pack.python and root is not None \
            and not pack.manifest.pack.mcp:
        # Its own Python environment, first on its host's PATH: the interpreter it was made
        # from, read-only where its python links to.
        # (and each of its other environments', install.environments).
        for interpreter in install.interpreter_roots(root.resolve()):
            out.append(("--ro-bind", str(interpreter.resolve()), str(interpreter)))
    if pack.manifest.pack is not None and pack.manifest.pack.mcp:
        # Its MCP servers run from its installation (its own Python environment, whose
        # interpreter is read where it was made from) and may start a shim of its adapter.
        root = install.installed(pack)
        if root is None:
            raise Refused(f"{pack.manifest.name}'s MCP server is not installed as pinned")
        root = root.resolve()
        adapter = pack.adapter_dir.resolve()
        out.append(("--ro-bind", str(adapter), str(adapter)))
        # Each interpreter its environments were made from (its own, and each of its other
        # environments', install.environments), bound where it really is, at the path its
        # environment's python links to.
        for interpreter in install.interpreter_roots(root):
            out.append(("--ro-bind", str(interpreter.resolve()), str(interpreter)))
    if root is not None:
        out += [("--ro-bind", str(root), str(root)),
                *(("--symlink", str(p), f"{packs.TOOLS_INSIDE}/{name}") for name, p in found)]
        # (Haskap's own shims among them, pack.adapter_tools and platform_adapter_tools: their folder in its
        # adapter, which is read above only for a pack with MCP servers.)
        if not pack.manifest.pack.mcp:
            out += [("--ro-bind", d, d) for d in dict.fromkeys(
                str(p.parent) for _n, p in found if root not in p.parents)]
    ctools = packs.container_tools(pack)
    if ctools:
        # Its programs that run on its pinned images: each a link to Haskap's container tool,
        # which asks the container engine started for this launch (Broker._pack_engine_for).
        tool = packs.CONTAINER_TOOL
        out += [("--ro-bind", str(tool), str(tool)),
                *(("--symlink", str(tool), f"{packs.TOOLS_INSIDE}/{name}") for name in ctools)]
    return pack, out


# Returns: The settings a jail with the container daemon gets: the Docker CLI and Podman (as its
#   remote client) pointed at its socket, the Docker CLI's classic builder (the daemon builds;
#   no BuildKit container is pulled), kind on Podman's provider, and the way out's address for
#   a build's steps.
def _daemon_env() -> dict[str, str]:
    from harness.runtime import podman_engine, toolchains

    cli = toolchains.pinned_tool("docker_cli")
    kind = toolchains.pinned_tool("kind")
    return {"DOCKER_HOST": f"unix://{DOCKER_INSIDE}", "CONTAINER_HOST": f"unix://{DOCKER_INSIDE}",
            "DOCKER_BUILDKIT": "0", "KIND_EXPERIMENTAL_PROVIDER": "podman",
            # The way out as its containers reach it, which Haskap's docker shim gives a
            # build's RUN steps as their proxy.
            "HASKAP_CONTAINER_PROXY": (f"http://{podman_engine.WAY_OUT_ADDRESS}:"
                                       f"{podman_engine.PROXY_PORT}"),
            # The pinned CLI behind Haskap's docker shim (DOCKER_SHIM).
            **({"HASKAP_DOCKER_CLI": str(cli.resolve())} if cli is not None else {}),
            # The pinned kind behind the same shim run as `kind` (its create cluster given the
            # way out as containers reach it as its proxy).
            **({"HASKAP_KIND_CLI": str(kind.resolve())} if kind is not None else {})}


# The pinned programs a jail with the container daemon is given, by command name, and the pinned
# tool each is (config/toolchains.yaml).
DAEMON_TOOLS = {"docker": "docker_cli", "kind": "kind", "podman": "podman"}


# Returns: The jail arguments giving the container daemon's pinned programs (DAEMON_TOOLS) by
#   name: each pinned tool's folder read-only, and a link in packs.TOOLS_INSIDE. A tool not
#   installed is left out (the daemon's own Podman always is: it would not have started).
def _daemon_tools() -> list[tuple[str, ...]]:
    from harness.entries.packs import TOOLS_INSIDE
    from harness.runtime import toolchains

    out: list[tuple[str, ...]] = []
    for name, tool in DAEMON_TOOLS.items():
        found = toolchains.pinned_tool(tool)
        if found is None:
            continue
        home = toolchains.pinned_tool_home(tool).resolve()
        if ("--ro-bind", str(home), str(home)) not in out:
            out.append(("--ro-bind", str(home), str(home)))
        # `docker` is Haskap's shim in front of the pinned CLI (injail/docker_user.sh: this
        # account's own --user given as the daemon's root, which is this account), and `kind`
        # the same shim in front of the pinned kind (its create cluster given the way out).
        shim = name in ("docker", "kind")
        target = DOCKER_SHIM if shim else found.resolve()
        if shim and ("--ro-bind", str(DOCKER_SHIM.parent),
                     str(DOCKER_SHIM.parent)) not in out:
            out.append(("--ro-bind", str(DOCKER_SHIM.parent), str(DOCKER_SHIM.parent)))
        out.append(("--symlink", str(target), f"{TOOLS_INSIDE}/{name}"))
    return out


# The `docker` a jail with the container daemon runs, in front of the pinned CLI.
DOCKER_SHIM = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" \
    / "docker_user.sh"


# Returns: (the jail arguments, the environment) giving pack ``pack``’s runs the vendor programs
#   it needs (manifest pack.requires) and its companion packs (pack.companions) that are here:
#   each one installed as pinned and, when it asks for a licence to be accepted (install.accept),
#   accepted as pinned (harness.entries.licence_accept); its installation read-only at its own
#   path, each of its tools a link in packs.TOOLS_INSIDE unless ``taken`` (the pack’s own jail
#   arguments) already links that name, and its settings (its pack.env, "{install}" filled in).
#   A companion not installed or not accepted is left out, so the pack runs as it does without
#   it (a companion that itself only brings a vendor program, Android Skills’ SDK, gives that
#   program alone). With ``home`` (the jail's home; None on a machine, where a sign-in never
#   goes), a companion given here that has its own account with its vendor (its pack.account:
#   SteamCMD's Steam folder) is given that account as its own runs are (_account_mounts), so
#   its tools are signed in where the person signed it in; a folder under the home the pack's
#   own account also keeps is the pack's. ([], {}) for a pack with none.
# Errors: Refused when a program it needs is not installed as pinned or its licence not accepted.
# Returns: The emulators (install.emulators, harness.runtime.binfmt_jail) a jail of ``entry``
#   (and of ``pack``, the pack it hosts, with the vendor programs it needs and its companions
#   given: _companions) is given on this computer's platform, as (machine, emulator program)
#   pairs, each in an installation here as pinned; () for none (every entry but those whose
#   vendor publishes its programs for another machine alone).
def _emulators(entry, pack, base: Path | None) -> tuple[tuple[str, str], ...]:
    from harness.entries import licence_accept

    here = install.platform_key()
    found: list = [entry] if entry is not None else []
    p = pack.manifest.pack if pack is not None else None
    if pack is not None:
        found.append(pack)
    if p is not None:
        found += [registry.requirement(rid, base) for rid in p.requires]
        for cid in p.companions:
            other = registry.get(cid, base)
            if other is not None:
                found += [o for o in (registry.requirements_of(other, base) or (other,))
                          if licence_accept.accepted(o)]
    out: dict[str, str] = {}
    for e in found:
        # (getattr: an entry's stand-in in tests, or a manifest with no install, has none.)
        emulators = getattr(getattr(getattr(e, "manifest", None), "install", None),
                            "emulators", None) or {}
        wants = emulators.get(here)
        root = install.installed(e) if wants else None
        if root is None:
            continue
        for machine, program in sorted(wants.items()):
            target = (root / program).resolve()
            if target.is_file() and target.is_relative_to(root.resolve()):
                out.setdefault(machine, str(target))
    return tuple(sorted(out.items()))


def _companions(pack, base: Path | None, taken: list[tuple[str, ...]], *,
                home: Path | None = None, path: list[str] | None = None,
                machine_own: list | None = None, project: str = ""
                ) -> tuple[list[tuple[str, ...]], dict[str, str]]:
    p = pack.manifest.pack if pack is not None else None
    if p is None or not (p.companions or p.requires):
        return [], {}
    from harness.entries import licence_accept, packs

    names = {Path(m[2]).name for m in taken if m[0] == "--symlink"}
    out: list[tuple[str, ...]] = []
    env: dict[str, str] = {}
    from harness.entries import vendor_signins

    own = vendor_signins.homes_of(p.account) if p.account is not None else ()
    accounts_given: set[str] = {pack.id}

    def given(other, root, found) -> None:
        if home is not None and other.id not in accounts_given:
            accounts_given.add(other.id)
            acct = other.manifest.pack.account
            if acct is not None:
                more, acct_env = _account_mounts(other.id, acct, home, skip=own, project=project)
                out.extend(more)
                for k, v in acct_env.items():
                    env.setdefault(k, v)
            if other.manifest.pack.own_programs:
                more, own_env, its_path = _own_program_mounts(other)
                out.extend(more)
                if path is not None:
                    path.extend(its_path)
                for k, v in own_env.items():
                    env.setdefault(k, v)
        elif machine_own is not None and other.id not in accounts_given \
                and other.manifest.pack.own_programs:
            # On a machine: its own programs' folders there, checked and bound by its agent.
            accounts_given.add(other.id)
            there, own_env, its_path = _own_programs_for_machine(other)
            machine_own.extend(there)
            if path is not None:
                path.extend(its_path)
            for k, v in own_env.items():
                env.setdefault(k, v)
        if root is None:
            return
        out.append(("--ro-bind", str(root), str(root)))
        for name, prog in found:
            if name not in names:
                names.add(name)
                out.append(("--symlink", str(prog), f"{packs.TOOLS_INSIDE}/{name}"))
        for k, v in packs.settings(other.manifest).items():
            v = v.replace("{install}", str(root))
            if v.startswith(str(root) + "/"):
                v = _windows_build(v)
            if not (v.startswith(str(root) + "/") and not Path(v).exists()):
                env.setdefault(k, v)

    for rid in p.requires:
        other = registry.requirement(rid, base)
        if other is None or other.manifest.pack is None:
            raise Refused(f"{pack.manifest.name} needs {rid}, which this catalog does not have")
        try:
            licence_accept.require(other)
            root, found = packs.tools(other)
        except (licence_accept.NotAccepted, ValueError) as exc:
            raise Refused(str(exc)) from exc
        why = other.source_refusal()
        if why:
            raise Refused(f"{other.manifest.name}: {why}")
        if root is not None:
            given(other, root, found)
    for cid in p.companions:
        entry = registry.get(cid, base)
        more = (() if entry is None or entry.manifest.pack is None
                else registry.requirements_of(entry, base) or (entry,))
        for other in more:
            if not licence_accept.accepted(other):
                continue
            try:
                root, found = packs.tools(other)
            except ValueError:
                continue
            if other.source_refusal():
                continue
            if root is None:
                # A companion with no programs of its own to give (Unreal Engine's, which is the
                # person's own install): its account and own programs alone, where it is
                # installed (its terms record restored) and its terms accepted.
                if install.installed(other) is not None:
                    given(other, None, ())
                continue
            given(other, root, found)
    return out, env


# Returns: (the jail arguments, the environment, the folders for PATH) giving ``entry``'s own
#   programs (pack.own_programs) that the person named (harness.entries.own_programs.mounts).
# Errors: Refused when a folder the person named fails its checks.
def _own_program_mounts(entry) -> tuple[list[tuple[str, ...]], dict[str, str], list[str]]:
    from harness.entries import own_programs

    try:
        return own_programs.mounts(entry)
    except own_programs.Refused as exc:
        raise Refused(f"{entry.manifest.name}: {exc}") from exc


# Returns: (what a machine's agent finds, checks and binds of ``entry``'s own programs, their
#   environment, their PATH folders): harness.entries.own_programs.for_machine.
# Errors: Refused for a saved path that is not an absolute plain path.
def _own_programs_for_machine(entry) -> tuple[list[dict], dict[str, str], list[str]]:
    from harness.entries import own_programs

    try:
        return own_programs.for_machine(entry)
    except own_programs.Refused as exc:
        raise Refused(f"{entry.manifest.name}: {exc}") from exc


# Returns: The jail arguments putting each of ``pack``'s home links (manifest pack.home_links) in
#   a jail whose home is ``home``: a link at its place under the home to its folder of the
#   pack's installation (bound read-only with the installation, _pack_tool_mounts).
# Errors: Refused when the pack is not installed as pinned, or a folder is not in it.
def _home_links(pack, home: Path) -> list[tuple[str, ...]]:
    root = install.installed(pack)
    if root is None:
        raise Refused(f"{pack.manifest.name} is not installed as pinned")
    root = root.resolve()
    out: list[tuple[str, ...]] = []
    for where, rel in sorted(pack.manifest.pack.home_links.items()):
        src = (root / rel).resolve()
        if root not in src.parents or not src.is_dir():
            raise Refused(f"{pack.manifest.name}: {rel} is not in its installation")
        out.append(("--symlink", str(src), str(home / where)))
    return out


# Returns: {folder pack ``pack`` keeps: where the one that every project's runs have is} (harness.entries.pack_kept
#   in_common), for a run whose task asks for it.
# Errors: Refused when one cannot be made.
def _kept_common(pack) -> dict[str, str]:
    from harness.entries import pack_kept

    try:
        return {rel: str(at.resolve()) for rel, at in pack_kept.common_folders(pack)}
    except (OSError, ValueError) as exc:
        raise Refused(f"what {pack.manifest.name} keeps cannot be given to this run: {exc}") from exc


# Returns: The jail arguments giving pack ``pack`` the folders it keeps across its runs (manifest
#   pack.keeps) in a jail whose home is ``home``: each from the home Haskap holds for the pack
#   (harness.entries.homes, made when missing), read-write at its place under ``home`` (on
#   Windows a junction there, made now: vendor_signins.link_home); one its adapter keeps by project
#   from the folder of the run's own ``project`` there (harness.entries.pack_kept).
# Errors: Refused when one cannot be put there.
def _kept_mounts(pack, home: Path, project: str = "") -> list[tuple[str, ...]]:
    from harness.entries import pack_kept, vendor_signins

    out: list[tuple[str, ...]] = []
    (top,) = _homes(pack)
    places = pack_kept.apart(pack)
    try:
        apart = pack_kept.folder(pack, project).resolve() if places else top
    except (OSError, ValueError) as exc:
        raise Refused(f"what {pack.manifest.name} keeps cannot be given to this run: {exc}") from exc
    for rel in pack.manifest.pack.keeps:
        held = apart if rel in places else top
        # (A link an earlier run left in its place is replaced by a folder.)
        kept = anchored.folder(held, rel)
        if held not in kept.resolve().parents:
            raise Refused(f"{pack.manifest.name}: what it keeps in {rel} leads out of its home")
        if sys.platform == "win32" and home != Path.home():
            try:
                vendor_signins.link_home(kept, home / rel)
            except (OSError, ValueError) as exc:
                raise Refused(f"what {pack.manifest.name} keeps cannot be given to this run: "
                              f"{exc}") from exc
            out.append(("--bind", str(kept), str(kept)))
        else:
            out.append(("--bind", str(kept), str(home / rel)))
    return out


# Returns: (the jail arguments, the environment) giving entry ``entry_id``'s own account with
#   its vendor (pack.account, harness.entries.vendor_signins) to a jail whose home is ``home``:
#   the account's settings for its tools; Haskap's folder for it read-write at its own path, when
#   those settings name it; and the vendor's own folders under a home (pack.account home) from
#   that folder, read-write at their places under ``home``, except those named in ``skip`` (on
#   Windows each at its own path, a junction to it there, made now: vendor_signins.link_home); the
#   vendor's programs among them are ``project``'s own (vendor_signins.programs_home).
#   The folder is kept for the next run, which is given those folders again: no jail may put a
#   link in the place of one of them or on the way to it, so one that needs no more is given them
#   alone, and one given the whole folder is given each of those again at its own place
#   (vendor_signins.held).
# Errors: Refused when one cannot be put there, or a link is in its place already.
def _account_mounts(entry_id: str, account, home: Path, *, skip: tuple[str, ...] = (),
                    project: str = "") -> tuple[list[tuple[str, ...]], dict[str, str]]:
    from harness.entries import vendor_signins as accounts

    where = accounts.ensure(entry_id).resolve()
    out: list[tuple[str, ...]] = []
    try:
        mine = accounts.programs_home(entry_id, account, project) if account.programs else None
        binds = accounts.home_binds(account, where, home, mine)
        if accounts.names_folder(account):
            out = [("--bind", str(p), str(p)) for p in (where, *accounts.held(account, where))]
    except (OSError, ValueError) as exc:
        raise Refused(f"{entry_id}'s own account cannot be given to this run: {exc}") from exc
    for kept, at in binds:
        if any(at.relative_to(home).is_relative_to(rel) for rel in skip):
            continue
        if sys.platform == "win32" and home != Path.home():
            try:
                accounts.link_home(kept, at)
            except (OSError, ValueError) as exc:
                raise Refused(f"{entry_id}'s own account cannot be given to this run: "
                              f"{exc}") from exc
            out.append(("--bind", str(kept), str(kept)))
        else:
            out.append(("--bind", str(kept), str(at)))
    return out, {**accounts.home_env(account, home), **accounts.env(account, where)}


# Returns: (the jail arguments, the environment) giving pack ``pack``'s scripts the host
#   agents' clients its manifest names (pack.clients): for "claude-code", the pinned Claude
#   Code's folder read-only at its own path, its sha256 checked first, and `claude` in
#   packs.TOOLS_INSIDE a link to adapters/_shared/injail/nested_claude.py, told the binary,
#   the pack's anthropic tool route's variables and Haskap's quiet settings for it
#   (harness.subscription.claude_code.QUIET); for "codex", the pinned Codex the same way
#   (_codex_client_mounts); ([], {}) for a pack with none. ``env`` is the host's environment
#   so far (read, never changed) and ``home`` a folder of the run's own, not yet made, for the
#   nested Codex's placeholder home. On Windows each is also told Haskap's command check as the
#   line PowerShell runs (NESTED_HOOK_ENV: _windows_nested_hook), which each runs its hooks in
#   there.
# Errors: Refused when a pinned client is not installed, or is not the published build.
def _client_mounts(pack, base: Path | None = None, env: dict | None = None,
                   home: Path | None = None) -> tuple[list[tuple[str, ...]], dict[str, str]]:
    p = pack.manifest.pack if pack is not None else None
    if p is None or not p.clients:
        return [], {}
    mounts, out = [], {}
    if "claude-code" in p.clients:
        mounts, out = _claude_client_mounts(pack, base)
    if "codex" in p.clients:
        more, more_env = _codex_client_mounts(pack, base, env or {}, home)
        mounts, out = [*mounts, *more], {**out, **more_env}
    if "gemini-cli" in p.clients:
        more, more_env = _gemini_client_mounts(pack, base)
        mounts, out = [*mounts, *more], {**out, **more_env}
    if "antigravity" in p.clients:
        more, more_env = _agy_client_mounts(pack, base)
        mounts, out = [*mounts, *more], {**out, **more_env}
    if sys.platform == "win32" and mounts:
        out[NESTED_HOOK_ENV] = _windows_nested_hook(base)
    return mounts, out


# On Windows, the variable telling a nested client's wrapper (injail/nested_claude.py,
# nested_codex.py, nested_gemini.py) Haskap's command check as the line PowerShell runs.
NESTED_HOOK_ENV = "HASKAP_NESTED_HOOK"


# Returns: Haskap's PreToolUse hook (injail/pretooluse_hook.py) as the line Windows PowerShell
#   runs it, on the jail's trusted interpreter (claude_code_adapter.runner.hook_line): what each
#   nested client runs its hooks in on Windows.
def _windows_nested_hook(base: Path | None = None) -> str:
    from adapters.claude_code_adapter import runner as claude
    from harness.paths import harness_root

    shared = ((base or harness_root()) / "adapters" / "_shared" / "injail").resolve()
    return claude.hook_line(shared / "pretooluse_hook.py", shared)


# Returns: (the jail arguments, the environment) giving pack ``pack``'s scripts `gemini`
#   (_client_mounts): the gemini-cli entry's installation read-only at its own path (its pinned
#   Node and @google/gemini-cli's bundle), `gemini` in packs.TOOLS_INSIDE a link to
#   adapters/_shared/injail/nested_gemini.py, told those two files and the pack's gemini tool
#   route's variables; ([], {}) while that entry is not installed (its scripts then say Gemini
#   CLI is not here, as they do without it).
def _gemini_client_mounts(pack, base: Path | None = None) -> tuple[list[tuple[str, ...]],
                                                                   dict[str, str]]:
    from adapters.gemini_cli_adapter.runner import CLI, NODE
    from harness.entries import packs
    from harness.paths import harness_root

    gemini = registry.get("gemini-cli", base)
    root = install.installed(gemini) if gemini is not None else None
    if root is None or not (root / NODE).is_file() or not (root / CLI).is_file():
        return [], {}
    root = root.resolve()
    route = next(r for r in pack.manifest.pack.tool_routes if r.provider == "gemini")
    wrapper = (base or harness_root()) / "adapters" / "_shared" / "injail" / "nested_gemini.py"
    shared = wrapper.parent.resolve()
    env = {"HASKAP_NESTED_GEMINI_NODE": str(root / NODE),
           "HASKAP_NESTED_GEMINI_CLI": str(root / CLI),
           "HASKAP_NESTED_GEMINI_ROUTE": json.dumps([route.base_url_env, route.key_env])}
    return [("--ro-bind", str(root), str(root)), ("--ro-bind", str(shared), str(shared)),
            ("--symlink", str(wrapper.resolve()), f"{packs.TOOLS_INSIDE}/gemini")], env


# Returns: (the jail arguments, the environment) giving pack ``pack``'s scripts `agy`
#   (_client_mounts): a link in packs.TOOLS_INSIDE to adapters/_shared/injail/nested_agy.py, told
#   the pack's antigravity tool route's variables, the pinned CLI's version and the models the
#   person's sign-in lists. The CLI itself stays outside the jail, with its sign-in.
def _agy_client_mounts(pack, base: Path | None = None) -> tuple[list[tuple[str, ...]],
                                                                dict[str, str]]:
    from harness.entries import packs
    from harness.paths import harness_root
    from harness.subscription import antigravity_cli, antigravity_signin

    route = next(r for r in pack.manifest.pack.tool_routes if r.provider == "antigravity")
    wrapper = (base or harness_root()) / "adapters" / "_shared" / "injail" / "nested_agy.py"
    models = (antigravity_signin.account() or {}).get("models") or []
    env = {"HASKAP_NESTED_AGY_ROUTE": json.dumps([route.base_url_env, route.key_env]),
           "HASKAP_NESTED_AGY_VERSION": antigravity_cli.pinned_version(),
           "HASKAP_NESTED_AGY_MODELS": json.dumps([str(m) for m in models])}
    shared = str(wrapper.parent.resolve())
    return [("--ro-bind", shared, shared),
            ("--symlink", str(wrapper.resolve()), f"{packs.TOOLS_INSIDE}/agy")], env


# Returns: (the jail arguments, the environment) giving pack ``pack``'s scripts `claude`
#   (_client_mounts).
def _claude_client_mounts(pack, base: Path | None = None) -> tuple[list[tuple[str, ...]],
                                                                   dict[str, str]]:
    p = pack.manifest.pack
    from harness.entries import packs
    from harness.paths import harness_root
    from harness.subscription import claude_code as cc

    found = cc.installed()
    if found is None:
        raise Refused(f"{pack.manifest.name}'s scripts run the pinned Claude Code, which is not "
                      "installed (install Claude Code from the Catalog)")
    why = cc.binary_refusal(found)
    if why:
        raise Refused(why)
    home = Path(found.get("home") or Path(found["binary"]).parent).resolve()
    wrapper = (base or harness_root()) / "adapters" / "_shared" / "injail" / "nested_claude.py"
    route = next(r for r in p.tool_routes if r.provider == "anthropic")
    quiet = {k: v for k, v in cc.QUIET.items()}
    env = {"HASKAP_NESTED_CLAUDE": str(Path(found["binary"]).resolve()),
           "HASKAP_NESTED_CLAUDE_ROUTE": json.dumps([route.base_url_env, route.key_env]),
           "HASKAP_NESTED_CLAUDE_ENV": json.dumps(quiet)}
    return [("--ro-bind", str(home), str(home)),
            ("--ro-bind", str(wrapper.parent.resolve()), str(wrapper.parent.resolve())),
            ("--symlink", str(wrapper.resolve()), f"{packs.TOOLS_INSIDE}/claude")], env


# Returns: (the jail arguments, the environment) giving pack ``pack``'s scripts `codex`
#   (_client_mounts): the pinned Codex's folder read-only at its own path (only the declared
#   build, its marker checked: harness.runtime.toolchains.codex), `codex` in
#   packs.TOOLS_INSIDE a link to adapters/_shared/injail/nested_codex.py, told the binary, the
#   pack's openai tool route's variables and the settings Haskap gives it
#   (adapters/codex_adapter/runner.nested_settings: its provider Haskap's proxy, its hook, its
#   features); and a placeholder home (packs.NESTED_CODEX_HOME, read-only, written in ``home``)
#   holding only the placeholder sign-in for the way the run reaches OpenAI's models
#   (HASKAP_NESTED_CODEX_ACCOUNT in ``env``, set by harness.entries.run: "chatgpt" when the
#   route is answered by the ChatGPT plan), named as CODEX_HOME unless the host has its own.
#   On Windows its hook is the line PowerShell runs and it has no login shell, as the Codex
#   entry there; the Codex entry's shim that serves its MCP servers over HTTP is copied beside
#   that home, read-only (HASKAP_NESTED_CODEX_MCP), with the interpreter that runs it.
# Errors: Refused when the pinned Codex is not installed, or its home cannot be written.
def _codex_client_mounts(pack, base: Path | None, env: dict,
                         home: Path | None) -> tuple[list[tuple[str, ...]], dict[str, str]]:
    from adapters._shared.injail import nested_codex
    from adapters.codex_adapter.runner import nested_settings
    from harness.entries import packs
    from harness.paths import harness_root
    from harness.runtime import toolchains
    from harness.subscription import native_codex

    if native_codex.enabled():
        # Its wrapper (nested_codex.py) and the hook it gives the nested Codex run on
        # /usr/bin/python3, which on a Mac may be the Command Line Tools' installer stub.
        raise Refused(f"{pack.manifest.name}'s scripts start a nested Codex, which Haskap "
                      "does not give on macOS yet")
    found = toolchains.codex()
    if found is None:
        raise Refused(f"{pack.manifest.name}'s scripts run the pinned Codex, which is not "
                      "installed (install Codex from the Catalog)")
    if home is None:
        raise Refused(f"{pack.manifest.name}'s scripts run the pinned Codex, and no folder was "
                      "given for its home")
    route = next(r for r in pack.manifest.pack.tool_routes if r.provider == "openai")
    wrapper = (base or harness_root()) / "adapters" / "_shared" / "injail" / "nested_codex.py"
    shared = wrapper.parent.resolve()
    from adapters._shared.injail import helper_bin

    windows = sys.platform == "win32"
    hook = _windows_nested_hook(base) if windows \
        else helper_bin.command(shared / "pretooluse_hook.py", shared)
    account = "chatgpt" if env.get("HASKAP_NESTED_CODEX_ACCOUNT") == "chatgpt" else "apikey"
    try:
        file_lock.mkdir_private(home)
        fd = os.open(home / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.NOFOLLOW,
                     0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(nested_codex.placeholder_auth(account), fh)
    except OSError as exc:
        raise Refused(f"the nested Codex's home could not be made: {exc.strerror}") from exc
    settings = nested_settings(f"http://127.0.0.1:{PROXY_PORT}", route.key_env, hook)
    served: list[tuple[str, ...]] = []
    if windows:
        # Its settings there as the Codex entry's (no login shell), and the Codex entry's shim
        # that serves its MCP servers over HTTP, copied with the bridge it runs beside the home
        # (nested_codex._served), on the jail's trusted interpreter.
        from adapters.codex_adapter.runner import MCP_HTTP_SHIM, WINDOWS_SETTINGS
        from harness.subscription import codex_mcp_http, codex_runtime, mcp_bridge

        settings["after"] += list(WINDOWS_SETTINGS)
        mcp = home.with_name(home.name + "-mcp")
        try:
            file_lock.mkdir_private(mcp)
            for src in (MCP_HTTP_SHIM, Path(codex_mcp_http.__file__), Path(mcp_bridge.__file__)):
                shutil.copyfile(src, mcp / src.name)
        except OSError as exc:
            raise Refused(f"the nested Codex's tools could not be set up: {exc.strerror}") \
                from exc
        served = [("--ro-bind", str(mcp.resolve()), str(mcp.resolve()))]
    out = {"HASKAP_NESTED_CODEX": str(Path(found["binary"]).resolve()),
           "HASKAP_NESTED_CODEX_ROUTE": json.dumps([route.base_url_env, route.key_env]),
           "HASKAP_NESTED_CODEX_ACCOUNT": account,
           "HASKAP_NESTED_CODEX_CONFIG": json.dumps(settings),
           **({"HASKAP_NESTED_CODEX_MCP": str(mcp.resolve()),
               "HASKAP_NESTED_PYTHON": codex_runtime.system_python()} if windows else {})}
    if "CODEX_HOME" not in env:
        out["CODEX_HOME"] = packs.NESTED_CODEX_HOME
    codex_home = Path(found["home"]).resolve()
    return [("--ro-bind", str(codex_home), str(codex_home)),
            ("--ro-bind", str(shared), str(shared)),
            ("--ro-bind", str(home.resolve()), packs.NESTED_CODEX_HOME), *served,
            ("--symlink", str(wrapper.resolve()), f"{packs.TOOLS_INSIDE}/codex")], out


# Returns: What of a jail's ``mounts`` a container daemon given the jail's writable places (``rw_named``: (named,
#   real) pairs) must have over them too, in turn, at its real path: folders it sees empty, those it may only
#   read, and what is bound inside them. (PodmanEngine.begin leaves out what is in none of them.)
def daemon_covers(mounts, rw_named) -> list[tuple[str, ...]]:
    out = []
    for g in mounts:
        if g[0] not in ("--bind", "--ro-bind", "--tmpfs", "--remount-ro"):
            continue
        at = str(g[-1])
        n, r = max(((str(n), str(r)) for n, r in rw_named if at.startswith(f"{n}/")),
                   key=lambda x: len(x[0]), default=("", ""))
        at = r + at[len(n):]
        if g[0] != "--remount-ro":
            # (What was put there before is under this one.)
            out = [x for x in out if x[-1] != at and not x[-1].startswith(f"{at}/")]
        out.append((g[0], *(str(p) for p in g[1:-1]), at))
    return out


# Returns: The jail arguments binding each of pack ``pack``'s working-copy packages
#   (manifest pack.workdir.links) from its installation, read-only, at its place in the copy
#   ``workdir`` (the folder its run named, which must be a folder named pack.workdir.name
#   inside one of the places ``rw`` it may write).
# Errors: Refused when the copy is not named, not such a folder, or a package is not in its
#   installation.
def _workdir_mounts(pack, workdir: str, rw: list[Path]) -> list[tuple[str, ...]]:
    w = pack.manifest.pack.workdir
    if not workdir:
        raise Refused(f"{pack.manifest.name} works in a copy of its tree, and none was named")
    real = _real(workdir)
    if real.name != w.name or not _within(real, rw) or real in rw:
        raise Refused(f"{pack.manifest.name}'s working copy {workdir} is not one it may use")
    root = install.installed(pack)
    if root is None:
        raise Refused(f"{pack.manifest.name} is not installed as pinned")
    root = root.resolve()
    out: list[tuple[str, ...]] = []
    for where, rel in sorted(w.links.items()):
        src = (root / rel).resolve()
        if root not in src.parents or not src.is_dir():
            raise Refused(f"{pack.manifest.name}: {rel} is not in its installation")
        out.append(("--ro-bind", str(src), str(real / where)))
    return out


# Returns: The mounts of ``pack``'s checkout (manifest pack.checkout, made before the run by
#   harness.entries.packs.prepare_checkout): the checkout read-write at its own path, then each
#   of its links' installation folders read-only over it where the installation has that
#   folder (an environment installed only with an NVIDIA GPU); and, when one of its links is
#   bound (or it has none), sets in ``env`` its variable, its PATH folders first, and for one
#   with a hub HF_HUB_CACHE and HF_HUB_OFFLINE; nothing when it is not made or its source is
#   not here now (packs.checkout_source: an optional data set not fetched). The optional data
#   sets its links lead to are bound read-only at their own paths with the pack's others.
# Errors: Refused when the pack is not installed as pinned, or a program of another of its runs, which
#   work in the same checkout, has put a link on the way to a part since it was made ready: bubblewrap
#   would make the part's folder where that leads. (The folders on the way are not bound themselves,
#   which would hold them in place: a program could then move nothing from one part to another.)
def _checkout_mounts(pack, env: dict) -> list[tuple[str, ...]]:
    from harness.entries import packs

    c = pack.manifest.pack.checkout
    where = packs.checkout_dir(pack)
    if where is None or not (where / packs.CHECKOUT_MARK).is_file():
        # Not made for this run (its installation has no such folder): nothing of it.
        return []
    try:
        source = packs.checkout_source(pack)
    except ValueError as exc:
        raise Refused(str(exc)) from exc
    if source is None:
        # Its source is not here now (an optional data set the person has not said yes to,
        # or one removed since the copy was made): nothing of it.
        return []
    root = install.installed(pack)
    if root is None:
        raise Refused(f"{pack.manifest.name} is not installed as pinned")
    real, root = where.resolve(), root.resolve()
    out: list[tuple[str, ...]] = [("--bind", str(real), str(real))]
    for at, rel in sorted(c.links.items()):
        src = (root / rel).resolve()
        if root not in src.parents:
            raise Refused(f"{pack.manifest.name}: {rel} is not in its installation")
        if src.is_dir():
            if sys.platform.startswith("linux"):
                try:
                    os.close(anchored.hold(real, at))
                except OSError as exc:
                    raise Refused(f"another run of {pack.manifest.name} changed {at} in the copy of its tools "
                                  f"they share as this one started: start it again ({exc})") from exc
            out.append(("--ro-bind", str(src), str(real / at)))
    if c.links and len(out) == 1:
        # None of its parts is installed here (each only with an NVIDIA GPU): the host is told
        # nothing of it, so it works as without a checkout.
        return out
    env[c.env] = str(real)
    for name in c.env_also:
        env[name] = str(real)
    if c.path:
        env["PATH"] = os.pathsep.join([*(str(real / p) for p in c.path), env["PATH"]])
    if c.hub:
        env.setdefault("HF_HUB_CACHE", str(real / c.hub))
        env.setdefault("HF_HUB_OFFLINE", "1")
    return out


# A service stack's way out (manifest sandbox.stack.egress): the run's hosts gate for the
# hosts its manifest names, each connection it allows or refuses also given to the run as an
# event of the stack's (``emit``, the stack's records once it is made).
def _StackEgress(hosts, **kw):
    from harness.entries import way_out

    class Egress(way_out.HostsGate):
        emit = None

        def _note(self, target, allowed, why="", web=False, app_target=False):
            super()._note(target, allowed, why, web, app_target)
            if self.emit is not None:
                self.emit({"event": "adapter_control", "control": "stack_egress",
                           "target": target, "allowed": bool(allowed),
                           **({"why": why} if why else {})})

    return Egress(tuple(hosts), **kw)


# Returns: {ref: the lock here} of each of ``images`` that Haskap assembles for this computer's
#   platform (manifest Image.assembled, harness.runtime.deb_image: MLT's arm64 image), which a
#   machine of the same platform assembles there from that lock (harness.entries.remote).
def _assembled_locks(images) -> dict[str, str]:
    from harness.runtime import deb_image

    out = {}
    for img in images:
        lock = deb_image.lock_for(img, install.platform_key())
        if lock is not None:
            out[img.ref] = str(lock)
    return out


# Returns: What a machine's agent starts the container engine of manifest ``m`` with there
#   (remote.Launch.engine): the stand-in path (in ``tmp``) its socket there is bound where, its
#   image store's name there (the entry's own, kept between its runs), its pinned images, its
#   memory limit, and whether its containers have the run's way out (``way_out``).
def _machine_engine(m, tmp, *, way_out: bool) -> dict:
    return {"socket": str(Path(tmp) / f"engine-{os.urandom(6).hex()}.sock"), "store": m.id,
            "images": {img.ref: img.digest for img in m.sandbox.engine_images},
            "assembled": _assembled_locks(m.sandbox.engine_images),
            "memory_mb": int(m.compute.memory_mb), "way_out": bool(way_out),
            "binds": [], "image_binds": {}, "covers": []}


# Returns: {"PKG_CONFIG_PATH", "LIBRARY_PATH"} for skill pack ``pack``'s libraries (manifest
#   pack.libraries, folders of its installation): each folder's pkgconfig/ and the folder,
#   after those ``env`` already names; a folder this computer's installation lacks (another
#   platform's) is left out, and {} when it has none of them.
# Errors: Refused when it is not installed as pinned, or a folder leads out of its
#   installation.
def _library_paths(pack, env: dict) -> dict[str, str]:
    root = install.installed(pack)
    if root is None:
        raise Refused(f"{pack.manifest.name} is not installed as pinned")
    root = root.resolve()
    found = []
    for rel in pack.manifest.pack.libraries:
        lib = (root / rel).resolve()
        if root not in lib.parents:
            raise Refused(f"{pack.manifest.name}: {rel} is not in its installation")
        if lib.is_dir():
            # A folder of another computer's libraries (aarch64-linux-gnu on an x86-64 one,
            # none on a Mac) is not in this installation, and not named.
            found.append(lib)
    if not found:
        return {}
    out = {}
    for name, dirs in (("PKG_CONFIG_PATH", [d / "pkgconfig" for d in found]),
                       ("LIBRARY_PATH", found)):
        out[name] = ":".join([*([env[name]] if env.get(name) else []), *map(str, dirs)])
    return out


# Returns: The sandbox needs manifest ``m`` names (none for a manifest without them).
def _needs(m) -> tuple[str, ...]:
    return tuple(getattr(getattr(m, "sandbox", None), "needs", ()) or ())


# Returns: Whether manifest ``m`` asks for a virtual display where there can be one
#   (sandbox.optional_needs) and there can: here, an X server on Linux; on a machine (``remote``)
#   the pinned one, which is sent there.
def _may_display(m, remote: bool) -> bool:
    if "display" not in (getattr(getattr(m, "sandbox", None), "optional_needs", ()) or ()) \
            or not sys.platform.startswith("linux"):
        return False
    if remote:
        return _pinned_display() is not None
    from harness.entries import needs

    return not needs.problem("display")


# Returns: ``path`` (a program or file of an installation), or on Windows, where the
#   installation has none by that name, its Windows build there: the name with .exe, or for a
#   Python environment's bin/<program> its Scripts\<program>.exe (bin/python its python.exe).
def _windows_build(path: str) -> str:
    if sys.platform != "win32" or os.path.exists(path):
        return path
    p = Path(path)
    if p.parent.name == "bin" and (p.parent.parent / "pyvenv.cfg").is_file():
        env = p.parent.parent
        alt = install.venv_python(env) if p.name in ("python", "python3") else \
            install.venv_bin(env) / (p.name + ".exe")
        if alt.is_file():
            return str(alt)
    if os.path.isfile(path + ".exe"):
        return path + ".exe"
    return path


# What an entry's pinned binary runs with on Windows, installed with it (GitHub Copilot CLI's
# PowerShell 7 and Node: install.WINDOWS_COMPANIONS), and its own package where Haskap unpacked
# it (install.WINDOWS_UNPACKED): the folders an entry, or an orchestrator hosting it, may read.
# Nothing elsewhere. Used by Broker's check of what a run binds.
def _windows_companions(entry) -> list[Path]:
    binary_tool = getattr(getattr(entry.manifest, "install", None), "toolchain", "")
    if sys.platform != "win32" or binary_tool not in install.WINDOWS_COMPANIONS:
        return []
    found = [install.companion_folder(name) for name in install.WINDOWS_COMPANIONS[binary_tool]]
    out = [f.resolve() for f in found if f is not None]
    if binary_tool in install.WINDOWS_UNPACKED:
        from harness.runtime import toolchains

        out.append((toolchains.install_root() / install.WINDOWS_UNPACKED[binary_tool]).resolve())
    return out


# Returns: On Windows the folders standing in for a Linux jail's system programs (/bin/sh,
#   /usr/bin/git) that a launch may read: the pinned BusyBox's and this PC's git's, as installed.
def _windows_system_folders() -> list[Path]:
    from adapters._shared.jail_path import git_folder
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    return [*((busybox.parent.resolve(),) if busybox is not None else ()),
            *(p.resolve() for p in git_folder())]


# Returns: ``mounts`` (the jail arguments giving ``pack``'s host its tools: _pack_tool_mounts)
#   where, on Windows, each tool link whose program a host could not run by the tool's name
#   (a script, or a program of another name: Windows runs only an .exe by name) leads instead to
#   a program of the tool's name (harness.platform.windows.windows_launcher) that runs it as its #! line
#   says (packs.windows_command), written in a folder beside ``private_tmp`` for that pack,
#   read-only in the jail.
#   ``made_for``, when given, is filled with each program written, by its tool's file
#   (_program_key).
# Errors: Refused when a tool has no Windows form.
def _windows_tool_programs(pack, mounts, private_tmp: Path,
                           made_for: dict[str, str] | None = None) -> list[tuple[str, ...]]:
    from harness.entries import packs
    from harness.platform.windows import windows_launcher

    links = [m for m in mounts if m[0] == "--symlink" and len(m) == 3
             and m[2].startswith(packs.TOOLS_INSIDE + "/")]
    root = install.installed(pack)
    found = tuple((m[2].rsplit("/", 1)[1], Path(m[1])) for m in links)
    folder = Path(private_tmp).with_name(f"{Path(private_tmp).name}.pack-tools") / pack.id
    out, made = [], False
    for m in mounts:
        if m not in links:
            out.append(m)
            continue
        name, program = m[2].rsplit("/", 1)[1], Path(m[1])
        if program.name.lower() == f"{name}.exe".lower() or program == packs.CONTAINER_TOOL:
            out.append(m)
            continue
        alias = program.with_name(f"{name}.exe")
        if program.suffix.lower() == ".exe" and alias.is_file():
            # Its copy under the tool's name, which install made (a program that acts by the
            # name it is started by, as Bun's bunx).
            out.append((m[0], str(alias), m[2]))
            continue
        try:
            command = packs.windows_command(pack, root, program, found)
            exe = windows_launcher.write_command(folder / f"{name}.exe", command, sys.executable)
        except (ValueError, windows_launcher.LauncherMissing) as exc:
            raise Refused(str(exc)) from exc
        out.append(("--symlink", str(exe), m[2]))
        if made_for is not None:
            made_for[_program_key(str(program))] = str(exe)
        made = True
    if made:
        out.append(("--ro-bind", str(folder), str(folder)))
        # (Each interpreter's folder too: BusyBox's and Node's, where a tool runs on one.)
        from harness.runtime import toolchains

        java = [packs.JAVA_BAT] if any(p.suffix.lower() == ".bat" for _n, p in found) else []
        for extra in (toolchains.busybox(), (toolchains.node() or {}).get("bin"), *java):
            if extra is not None:
                d = Path(extra) if Path(extra).is_dir() else Path(extra).parent
                out.append(("--ro-bind", str(d), str(d)))
    return out


# Returns: How a program's path is compared with another's: its real path, case folded as
#   Windows compares names.
def _program_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


# Returns: The folders a jail's PATH names for the tools ``mounts`` link (each a "--symlink"
#   into packs.TOOLS_INSIDE): that one folder, or on Windows, where a jail makes no link (each
#   link's place is only renamed, harness.platform.windows.windows_jail), the folder each tool really
#   is in, in their order.
def _tools_path(mounts) -> list[str]:
    from harness.entries.packs import TOOLS_INSIDE

    if sys.platform != "win32":
        return [TOOLS_INSIDE]
    return list(dict.fromkeys(os.path.dirname(m[1]) for m in mounts
                              if m[0] == "--symlink" and len(m) == 3
                              and m[2].startswith(TOOLS_INSIDE + "/")))


# Returns: ``path`` (a jail's PATH, as a list) with the folders of the tools ``mounts`` link
#   (_tools_path) first, as a pack's tools are before everything else on Linux. On Windows,
#   where each is the folder the tool really is in, that folder holds every other program beside
#   it too (LibreOffice's program folder its own python.exe, a Python with none of the pack's
#   packages), which there would stand in for the pack's own Python (``pybin``, its
#   environment's bin, on ``path``) that a Linux jail's tools folder, holding only the tools,
#   leaves first after them: so a folder is put after ``pybin`` instead, unless a tool of it
#   has a program of its name in ``pybin`` (a tool comes first, as on Linux).
def _with_tools(path: list[str], mounts, pybin: str | None) -> list[str]:
    folders = _tools_path(mounts)
    if sys.platform != "win32" or pybin is None or pybin not in path:
        return [*folders, *path]
    from harness.entries.packs import TOOLS_INSIDE

    # (A tool in the pack's Python bin itself is found there already.)
    folders = [f for f in folders if os.path.normcase(f) != os.path.normcase(pybin)]
    named: dict[str, set[str]] = {}
    for m in mounts:
        if m[0] == "--symlink" and len(m) == 3 and m[2].startswith(TOOLS_INSIDE + "/"):
            named.setdefault(os.path.dirname(m[1]), set()).add(m[2].rsplit("/", 1)[1])
    first = [f for f in folders if any(
        os.path.isfile(os.path.join(pybin, n + ext)) for n in named.get(f, ())
        for ext in ("", ".exe", ".com"))]
    at = path.index(pybin) + 1
    return [*first, *path[:at], *[f for f in folders if f not in first], *path[at:]]


# Returns: The model hosts manifest ``m`` has Haskap stand in for (models.intercept, or a
#   pack's pack.intercept); () for none.
def _intercepted(m) -> tuple[str, ...]:
    if m is None:
        return ()
    models = getattr(m, "models", None)
    pack = getattr(m, "pack", None)
    return tuple(getattr(models, "intercept", ()) or ()) + tuple(
        getattr(pack, "intercept", ()) or ())


# Returns: The hosts of its own manifest ``m`` names in network.hosts (none without them).
def _hosts(m) -> tuple[str, ...]:
    return tuple(getattr(getattr(m, "network", None), "hosts", ()) or ())


# Returns: Whether manifest ``m`` reads public web pages itself (network.web: public).
def _web(m) -> bool:
    return getattr(getattr(m, "network", None), "web", "none") == "public"


# Returns: Whether manifest ``m`` looks domains up with WHOIS itself (network.whois).
def _whois(m) -> bool:
    return bool(getattr(getattr(m, "network", None), "whois", False))


# Returns: The jail root of an entry that needs a container (its pinned image, pulled and
#   unpacked: harness.runtime.container) and the image's environment; (None, {}) for any
#   other entry.
# Errors: Refused when the image is not pulled as pinned or containers cannot run here.
def _container_root(m) -> tuple[jail.Root | None, dict[str, str]]:
    if "container" not in _needs(m) or m.sandbox.image is None:
        return None, {}
    from harness.runtime import container

    why = container.problem()
    if why:
        raise Refused(f"{m.name} {why}")
    got = container.installed(container.pin_of(m.sandbox.image))
    if got is None:
        raise Refused(f"{m.name}'s image {m.sandbox.image.ref}@{m.sandbox.image.digest} is "
                      "not pulled as pinned (install the entry)")
    rootfs, config = got
    try:
        return container.root_for(rootfs, _system_python()), container.image_env(config)
    except container.ImageError as exc:
        raise Refused(f"{m.name}: {exc}") from exc


# Returns: The jail arguments giving an entry this computer's GPU (harness.runtime.gpu)
#   when its manifest asks for it and there is one; none otherwise. On Windows the jail's GPU
#   group (windows_jail.GPU_MOUNT) when this PC has a hardware display adapter
#   (harness.platform.windows.windows_gpu): an AppContainer reaches it through the graphics kernel with
#   nothing granted, so the group only records that the run was given it.
# Errors: Refused when it requires a GPU and there is none it may use.
def _gpu_mounts(m) -> list[tuple[str, ...]]:
    from harness.entries import needs

    mode = needs.gpu_mode(m)
    if mode == "none":
        return []
    if sys.platform == "win32":
        from harness.platform.windows import windows_gpu, windows_jail

        why = windows_gpu.problem()
        if why:
            if mode == "required":
                raise Refused(f"{m.name} {why}")
            return []
        return [(windows_jail.GPU_MOUNT,)]
    from harness.runtime import gpu

    found = gpu.devices()
    if not found.nodes and mode == "required":
        raise Refused(f"{m.name} {gpu.problem(found)}")
    found, more = _nvidia(found)
    return [*found.mounts(), *more]


# The setuid helper NVIDIA's driver ships to make its device nodes (nvidia-modprobe), where
# the driver's packages install it.
NVIDIA_MODPROBE = ("/usr/bin/nvidia-modprobe", "/bin/nvidia-modprobe")


# Returns: (``found`` again, the more read-only /sys arguments) for an NVIDIA GPU among
#   ``found``'s nodes (its /dev/nvidiactl), as NVIDIA's container toolkit gives a container
#   one: /dev/nvidia-uvm made first when it is not there yet, by running the driver's
#   nvidia-modprobe as CUDA itself does (nvidia-modprobe -u -c=0) on its first use, which it
#   cannot do from inside a jail (no new privileges there: a setuid helper does not gain root),
#   and the nodes found again (``reprobe``); then each NVIDIA GPU's PCI device folder in /sys
#   (/proc/driver/nvidia/gpus names them; NVML and CUDA read them), read-only, when the
#   folders harness.runtime.gpu gives do not hold it already (it gives a DRM card's only).
#   The driver's libraries (libcuda, libnvidia-ml, ...) need nothing more: the jail shows the
#   host's /usr and /lib read-only (harness.runtime.host_view), the driver's own install
#   places, with the loader's cache; /proc/driver/nvidia is in the jail's own /proc. Nothing
#   for a GPU other than NVIDIA's (([], found) unchanged).
def _nvidia(found, *, dev: Path = Path("/dev"), proc: Path = Path("/proc"),
            sys_root: Path = Path("/sys"), modprobe: tuple[str, ...] = NVIDIA_MODPROBE,
            reprobe=None) -> tuple:
    if not any(n.name == "nvidiactl" for n in found.nodes):
        return found, []
    if not (dev / "nvidia-uvm").exists():
        program = next((p for p in modprobe if os.path.isfile(p) and os.access(p, os.X_OK)),
                       None)
        if program is not None:
            try:
                made = subprocess.run([program, "-u", "-c=0"], env={"PATH": "/usr/bin:/bin"},
                                      stdin=subprocess.DEVNULL, capture_output=True,
                                      timeout=30, check=False).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                made = False
            if made:
                from harness.runtime import gpu

                found = (reprobe or gpu.devices)()
    more: list[tuple[str, ...]] = []
    given = [*found.sys]
    gpus = proc / "driver" / "nvidia" / "gpus"
    for g in sorted(gpus.iterdir()) if gpus.is_dir() else ():
        real = Path(os.path.realpath(sys_root / "bus" / "pci" / "devices" / g.name))
        if not real.is_dir() or not str(real).startswith(str(sys_root) + "/") \
                or any(real == s or s in real.parents for s in given):
            continue
        given.append(real)
        more.append(("--ro-bind", str(real), str(real)))
    return found, more


# Returns: harness.entries.signin_hold.StartHold (imported when first needed).
def _start_hold():
    from harness.entries.signin_hold import StartHold

    return StartHold


# Returns: The time zone Haskap counts its days in, for a run that would count in another: the one Haskap was started
#   with (TZ), where it is a zone's name; on a machine (``remote``) else this computer's own. {} when it is the same.
def _time_zone(remote: bool) -> dict[str, str]:
    name = os.environ.get("TZ", "")
    if not name and remote:
        name = os.path.realpath("/etc/localtime").partition("/zoneinfo/")[2]
    return {"TZ": name} if re.fullmatch(r":?[A-Za-z0-9_+<>-][A-Za-z0-9_+<>/,.:-]{0,99}", name) else {}


# Returns: What launch ``req`` of custom entry ``entry`` sees as the home it keeps (harness.entries.project_homes), by
#   the project its run works on; None for every other entry, and one that keeps none.
# Errors: Refused when it cannot be made.
def _given_home(entry, req: dict):
    if not getattr(entry, "custom", False):
        return None
    from harness.entries import project_homes

    try:
        return project_homes.given(entry, str(req.get("project") or ""))
    except (OSError, ValueError) as exc:
        raise Refused(f"what {entry.manifest.name} keeps cannot be given to this run: {exc}") from exc


# Returns: (the folders a launch reads and those it writes, (named, real) as in _launch, with the folders it sees at
#   places of their own in its home ``kept`` after the home; what covers those of it that it sees empty).
def _home_mounts(kept, ro_named, rw_named) -> tuple[list, list, list]:
    homes_named = {kept.home, kept.home.resolve()}

    def under(rel: str, named_in: list) -> list[Path]:
        return [top / rel for top in homes_named
                if any(n == top / rel or n in (top / rel).parents for n, _r in named_in)]

    def more(named_in: list) -> list:
        had = {n for n, _r in named_in}
        return [*named_in, *((p, there.resolve()) for place, there in kept.over
                             for p in under(place, named_in) if p not in had)]

    return more(ro_named), more(rw_named), [
        x for rel in kept.hidden for p in under(rel, [*ro_named, *rw_named])
        for x in (("--tmpfs", str(p)), ("--remount-ro", str(p)))]


# Returns: [the home entry ``entry`` keeps across its runs (harness.entries.homes)] when its
#   manifest keeps one (sandbox.home), else []; what of it ``kept`` gives (_given_home) when that is not None.
def _homes(entry, kept=None) -> list[Path]:
    if kept is not None:
        return kept.places()
    if not getattr(entry.manifest.sandbox, "home", False):
        return []
    from harness.entries import homes

    return [homes.home(entry.id).resolve()]


# Returns: The folders beside that home a run of ``entry`` may be given (harness.entries.homes.given).
def _kept_programs(entry) -> list[Path]:
    from harness.entries import homes

    return [p.resolve() for p in homes.given(entry.id)] if _homes(entry) else []


# Returns: The databases a plan names (LaunchPlan.kept_databases, as its request has them) in ``entry``'s home; what
#   ``kept`` gives of it (_given_home) says where each one is.
# Errors: Refused for one that is not there, or not said as it must be.
def _kept_databases(entry, rows: list, kept=None) -> list:
    from harness.entries import homes
    from harness.entries.contract import KeptDatabase

    out = []
    for row in rows:
        try:
            s = KeptDatabase(**row)
            names = [*s.columns, *s.columns.values(), *s.counted, *s.links,
                     *(c for cs in s.links.values() for c in cs)]
            if any(n != "*" and not re.fullmatch(r"\w+", n) for n in names):
                raise ValueError("a table or column is not named as one")
            db = Path(os.path.normpath(s.db))
            tops = [*([homes.home(entry.id)] if kept is None else ()), *_homes(entry, kept)]
            db = db if kept is None else kept.real(db)
            home = next(h for h in tops if h in db.parents)
        except (TypeError, ValueError, AttributeError, StopIteration) as exc:
            raise Refused(f"{entry.manifest.name} names a database it keeps that is none of its home's: "
                          f"{exc or row.get('db')}") from None
        out.append(dataclasses.replace(s, db=home.resolve() / db.relative_to(home)))
    return out


# Returns: The folder holding plan sign-in ``kind`` (manifest Sandbox.signin).
def _signin_dir(kind: str) -> Path:
    if kind == "claude-code":
        from harness.subscription import claude_code

        return claude_code.signin_dir()
    raise Refused(f"no plan sign-in {kind!r}")


# A broker for one run, its socket in ``private_tmp`` (the run sees it at /tmp/SOCKET_NAME).
# Returns: (the environment naming the socket inside the run, the stop function).
def start(private_tmp: Path, writable: list[Path], *, base: Path | None = None):
    b = Broker(Path(private_tmp) / SOCKET_NAME, private_tmp=private_tmp,
               writable=writable, base=base).start()
    return {SOCKET_ENV: "/tmp/" + SOCKET_NAME}, b.stop
