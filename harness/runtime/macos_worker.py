# harness/runtime/macos_worker.py
# Purpose: The native worker identity boundary, owner side: the slot/identity model, launchd
#   description rendering, installation verification, slot leases and the kernel controls
#   that must pass inside a worker UID before the optional helper's slots may be used.
# Used by: harness.runtime.macos_sandbox (readiness, supervised runs), harness.runtime.macos_exec
#   (tool launches inside a leased slot), desktop/native-macos/worker-helper/install.py (loads it
#   by path, as root, with the system Python).

"""Native worker identities: dedicated non-login UIDs for target-controlled code.

Same-UID Seatbelt confinement cannot hide the owner's process arguments from a
target (KERN_PROCARGS2 only compares UIDs). The boundary here runs every target
tool as one of a small pool of worker UIDs ("slots"), started on demand by
launchd ``UserName`` through a fixed non-root launcher
(desktop/native-macos/worker-helper/launcher.py). Each launched tool still gets
its own fresh per-tool Seatbelt policy inside the slot.

Root is only needed to install or remove the identities, files and launchd jobs
(install.py). Nothing here elevates, creates accounts or loads jobs. The helper
is optional: native readiness never requires it, and the app never suggests
installing it (macos_sandbox.available).

Standard library only and Python 3.9 compatible: the installer loads this
module by path under the system interpreter.
"""

from __future__ import annotations

import array
import contextlib
import functools
import hashlib
import json
import os
import plistlib
import secrets
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

PROTOCOL = 1
BASE_DIR = "/Library/Application Support/Haskap"
HELPER_DIR = BASE_DIR + "/WorkerHelper"
WORKER_DIR = BASE_DIR + "/Workers"
DAEMON_DIR = "/Library/LaunchDaemons"
LABEL_PREFIX = "com.haskap.worker.slot"
ACCOUNT_PREFIX = "_haskapw"
DEFAULT_SLOTS = 2
MAX_SLOTS = 8
# Hidden system range (below 500, not shown at login). The installer picks free
# IDs here and refuses any name/ID collision instead of reusing an object.
ID_FIRST, ID_LAST = 460, 499
SOCKET_MODE = 0o600
SLOT_MODE = 0o1770
FD_TOKEN = "@HASKAP_FD_{}@"
MAX_MESSAGE = 1024 * 1024
MAX_FDS = 8
SIGNALS = ("INT", "TERM", "HUP", "KILL")
HERE = Path(__file__).resolve()
SOURCE_DIR = HERE.parents[2] / "desktop" / "native-macos" / "worker-helper"
LAUNCHER_SOURCE = SOURCE_DIR / "launcher.py"
TOOL_PROBE_SOURCE = HERE.with_name("macos_tool_probe.py")
# The helper is optional and never required; the app and doctor never suggest
# this privileged command. Kept for the helper's own documentation and tools.
INSTALL_COMMAND = "sudo desktop/native-macos/worker-helper/install.sh"

# The engine still creates candidates, snapshots and checks at the owner's real
# paths; the broker (macos_exec.Service with a lease) stages every tree a tool
# request names into the leased slot's run root (``Lease.work``) and returns
# changes validated (harness.runtime.macos_staging). This only lets readiness
# consider the boundary: worker readiness still requires the installed helper,
# its verification and every worker-UID control (``readiness`` below). Same-user
# runs (no helper) do not stage: they run at real paths under per-tool Seatbelt
# grants with protected inputs denied, as Linux does, and need every same-user
# control to pass (macos_sandbox.available).
STAGED_WORKSPACES = True

# Stable, path-free reasons the desktop launcher may show.
REASON_NOT_INSTALLED = "the native worker identity helper is not installed"
REASON_INVALID = "the native worker identity helper installation is not valid"
REASON_CONTROLS = "the native worker identity controls failed"
REASON_BUSY = "the native worker slots are busy"
REASON_STAGING = ("the native worker identity boundary passed its controls, but workflow "
                  "workspaces are not yet staged into worker run roots")


class WorkerError(Exception):
    """A refused or failed worker operation; the message holds no secrets."""


# ---------------------------------------------------------------- model


@dataclass(frozen=True)
class Layout:
    """Every system path the helper uses, optionally beneath a test prefix."""

    prefix: str = "/"

    def _at(self, absolute: str) -> Path:
        return Path(self.prefix) / absolute.lstrip("/")

    @property
    def base(self) -> Path:
        return self._at(BASE_DIR)

    @property
    def helper(self) -> Path:
        return self._at(HELPER_DIR)

    @property
    def sockets(self) -> Path:
        return self._at(HELPER_DIR + "/run")

    @property
    def workers(self) -> Path:
        return self._at(WORKER_DIR)

    @property
    def daemons(self) -> Path:
        return self._at(DAEMON_DIR)

    @property
    def config(self) -> Path:
        return self.helper / "config.json"

    @property
    def journal(self) -> Path:
        return self.helper / "journal.json"

    @property
    def launcher(self) -> Path:
        return self.helper / "launcher.py"

    @property
    def tool_probe(self) -> Path:
        return self.helper / "tool_probe.py"


@dataclass(frozen=True)
class Slot:
    index: int
    uid: int
    gid: int

    @property
    def name(self) -> str:
        return ACCOUNT_PREFIX + str(self.index)

    @property
    def label(self) -> str:
        return LABEL_PREFIX + str(self.index)

    def socket(self, layout: Layout) -> Path:
        return layout.sockets / f"slot{self.index:d}.sock"

    def root(self, layout: Layout) -> Path:
        return layout.workers / f"slot{self.index:d}"

    def plist(self, layout: Layout) -> Path:
        return layout.daemons / (self.label + ".plist")


def allocate(count, *, used_uids, used_gids, existing_users, existing_groups, previous=()):
    """Choose slot identities; reuse only this installation's journaled ones.

    Any existing account/group name not recorded by our journal is a collision
    and is refused instead of being repurposed.
    """
    if not 1 <= count <= MAX_SLOTS:
        raise WorkerError(f"worker slot count must be between 1 and {MAX_SLOTS:d}")
    known = {slot.index: slot for slot in previous}
    used = set(used_uids) | set(used_gids)
    result = []
    for index in range(1, count + 1):
        name = ACCOUNT_PREFIX + str(index)
        if index in known:
            slot = known[index]
            result.append(slot)
            continue
        if name in existing_users or name in existing_groups:
            raise WorkerError(f"account or group {name} already exists and is not ours")
        taken = used | {s.uid for s in result} | {s.gid for s in result} | {
            s.uid for s in known.values()} | {s.gid for s in known.values()}
        free = [n for n in range(ID_FIRST, ID_LAST + 1) if n not in taken]
        if not free:
            raise WorkerError(f"no free worker UID/GID in {ID_FIRST:d}-{ID_LAST:d}")
        result.append(Slot(index, free[0], free[0]))
    return result


def render_plist(slot: Slot, layout: Layout, *, owner_uid: int, owner_gid: int, python: str) -> bytes:
    """The slot's LaunchDaemon: on demand only, as its non-login UID."""
    if slot.uid in (0, owner_uid) or slot.gid == 0:
        raise WorkerError("a worker slot cannot use root's or the owner's identity")
    body = {
        "Label": slot.label,
        "ProgramArguments": [python, "-I", "-S", str(layout.launcher), "--slot", str(slot.index)],
        "UserName": slot.name,
        "GroupName": slot.name,
        "InitGroups": False,
        "Umask": 0o077,
        "WorkingDirectory": str(slot.root(layout)),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8"},
        "ProcessType": "Background",
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
        "Sockets": {
            "Listener": {
                "SockPathName": str(slot.socket(layout)),
                "SockPathMode": SOCKET_MODE,
                "SockPathOwner": owner_uid,
                "SockPathGroup": owner_gid,
            }
        },
    }
    return plistlib.dumps(body, fmt=plistlib.FMT_XML, sort_keys=True)


def sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def render_config(slots, layout: Layout, *, owner_uid: int, owner_gid: int, python: str,
                  launcher_sha: str, tool_probe_sha: str) -> bytes:
    body = {
        "protocol": PROTOCOL,
        "owner_uid": owner_uid,
        "owner_gid": owner_gid,
        "python": python,
        "launcher_sha256": launcher_sha,
        "tool_probe_sha256": tool_probe_sha,
        "slots": [
            {"index": s.index, "name": s.name, "uid": s.uid, "gid": s.gid, "label": s.label,
             "socket": str(s.socket(layout)), "root": str(s.root(layout))}
            for s in slots
        ],
    }
    return (json.dumps(body, indent=2, sort_keys=True) + "\n").encode()


def slots_from_config(config) -> list:
    return [Slot(int(s["index"]), int(s["uid"]), int(s["gid"])) for s in config.get("slots", [])]


# ---------------------------------------------------------------- verification


def _protected(path: Path, *, directory: bool, problems: list, mode=None, gid=None):
    try:
        info = os.lstat(path)
    except OSError:
        problems.append("missing " + str(path))
        return None
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode):
        problems.append("unexpected file type " + str(path))
    elif info.st_uid != 0:
        problems.append("not root-owned " + str(path))
    elif mode is not None and stat.S_IMODE(info.st_mode) != mode:
        problems.append("unexpected mode " + str(path))
    elif mode is None and info.st_mode & 0o022:
        problems.append("writable by non-root " + str(path))
    elif gid is not None and info.st_gid != gid:
        problems.append("unexpected group " + str(path))
    return info


def load_config(layout: Layout = Layout()):
    problems = []
    for parent in [layout.helper, *layout.helper.parents]:
        if str(parent) == "/":
            break
        _protected(parent, directory=True, problems=problems)
    _protected(layout.config, directory=False, problems=problems)
    if problems:
        raise WorkerError(problems[0])
    config = json.loads(layout.config.read_text())
    if config.get("protocol") != PROTOCOL:
        raise WorkerError("worker helper protocol mismatch; re-run the installer")
    return config


def installation_problems(layout: Layout = Layout(), *, owner_uid=None, lookup_user=None,
                          lookup_group=None) -> list:
    """Read-only checks of the installed boundary; no root, no process starts."""
    import grp
    import pwd

    lookup_user = lookup_user or pwd.getpwnam
    lookup_group = lookup_group or grp.getgrnam
    owner_uid = os.getuid() if owner_uid is None else owner_uid
    if not layout.config.exists():
        return [REASON_NOT_INSTALLED]
    try:
        config = load_config(layout)
    except (OSError, ValueError, WorkerError) as error:
        return [str(error)]
    problems = []
    if config.get("owner_uid") != owner_uid:
        problems.append("the worker helper was installed for a different owner")
    python = str(config.get("python", ""))
    if not os.path.isabs(python):
        problems.append("worker helper interpreter is not absolute")
    else:
        _protected(Path(python), directory=False, problems=problems)
    for path, source, key in ((layout.launcher, LAUNCHER_SOURCE, "launcher_sha256"),
                              (layout.tool_probe, TOOL_PROBE_SOURCE, "tool_probe_sha256")):
        if _protected(path, directory=False, problems=problems) is None:
            continue
        installed = sha256(path)
        if installed != config.get(key):
            problems.append("installed helper file does not match its journal: " + path.name)
        elif source.exists() and installed != sha256(source):
            problems.append("installed helper differs from this source; re-run the installer")
    _protected(layout.sockets, directory=True, problems=problems)
    _protected(layout.workers, directory=True, problems=problems)
    slots = slots_from_config(config)
    if len(slots) < 2:
        problems.append("at least two worker slots are required")
    admin = set()
    with contextlib.suppress(KeyError):
        admin = set(lookup_group("admin").gr_mem)
    for slot in slots:
        try:
            user = lookup_user(slot.name)
            group = lookup_group(slot.name)
        except KeyError:
            problems.append(f"worker account {slot.name} is missing")
            continue
        if user.pw_uid != slot.uid or user.pw_gid != slot.gid or group.gr_gid != slot.gid:
            problems.append(f"worker account {slot.name} does not match the journal")
        if slot.uid in (0, owner_uid) or slot.gid == 0:
            problems.append(f"worker account {slot.name} is privileged")
        if user.pw_shell not in ("/usr/bin/false", "/sbin/nologin"):
            problems.append(f"worker account {slot.name} has a login shell")
        if slot.name in admin or group.gr_mem:
            problems.append(f"worker account {slot.name} has extra group membership")
        _protected(slot.root(layout), directory=True, problems=problems, mode=SLOT_MODE, gid=slot.gid)
        plist = slot.plist(layout)
        if _protected(plist, directory=False, problems=problems) is not None:
            expected = render_plist(slot, layout, owner_uid=owner_uid,
                                    owner_gid=int(config.get("owner_gid", -1)), python=python)
            if plist.read_bytes() != expected:
                problems.append(f"launchd description for {slot.label} was changed")
        sock = slot.socket(layout)
        try:
            info = os.lstat(sock)
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != owner_uid or \
                    stat.S_IMODE(info.st_mode) != SOCKET_MODE:
                problems.append(f"worker socket for {slot.label} is not owner-only")
        except OSError:
            problems.append(f"worker job {slot.label} is not loaded")
    return problems


# ---------------------------------------------------------------- protocol


def send_message(sock, body, fds=(), lock=None):
    data = json.dumps(body, separators=(",", ":")).encode()
    if len(data) > MAX_MESSAGE:
        raise WorkerError("worker message is too large")
    header = struct.pack(">I", len(data))
    with (lock or contextlib.nullcontext()):
        if fds:
            ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
            if sock.sendmsg([header], ancillary) != len(header):
                raise OSError("short worker frame header")
        else:
            sock.sendall(header)
        sock.sendall(data)


def receive_message(sock):
    """One frame from the launcher; the launcher never sends descriptors."""
    def exact(size):
        chunks, got = [], 0
        space = socket.CMSG_SPACE(MAX_FDS * 4)
        while got < size:
            data, ancillary, _flags, _ = sock.recvmsg(size - got, space)
            for level, kind, payload in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    items = array.array("i")
                    items.frombytes(payload[: len(payload) - len(payload) % 4])
                    for fd in items:
                        with contextlib.suppress(OSError):
                            os.close(fd)
                    raise WorkerError("unexpected descriptors from the worker launcher")
            if not data:
                raise EOFError("worker connection closed")
            chunks.append(data)
            got += len(data)
        return b"".join(chunks)

    (length,) = struct.unpack(">I", exact(4))
    if length > MAX_MESSAGE:
        raise WorkerError("worker message is too large")
    body = json.loads(exact(length))
    if not isinstance(body, dict):
        raise WorkerError("invalid worker message")
    return body


class RemoteProcess:
    """A Popen-like handle for a tool running in a slot (pipes are owner-side)."""

    def __init__(self, lease, tool, pid, stdin=None, stdout=None, stderr=None):
        self.lease, self.id, self.pid = lease, tool, pid
        self.stdin, self.stdout, self.stderr = stdin, stdout, stderr
        self.args = ["<worker tool>"]
        self.returncode = None
        self._done = threading.Event()

    def _exited(self, code):
        if self.returncode is None:
            self.returncode = code
        self._done.set()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode

    def send_signal(self, sig):
        name = {signal.SIGINT: "INT", signal.SIGTERM: "TERM", signal.SIGHUP: "HUP",
                signal.SIGKILL: "KILL"}.get(sig)
        if name is None:
            raise ValueError("unsupported worker signal")
        if self.returncode is None:
            with contextlib.suppress(WorkerError, OSError):
                self.lease.signal(self.id, name)

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    def kill(self):
        self.send_signal(signal.SIGKILL)


class Lease:
    """One slot, one run, bound to one launcher connection.

    The launcher refuses another lease on the slot until ``release`` (or a
    broken connection) has revoked this one and every slot process has ended.
    """

    def __init__(self, slot: Slot, sock, config, layout: Layout):
        self.slot = slot
        self.sock = sock
        self.config = config
        self.layout = layout
        self.python = str(config["python"])
        self.tool_probe = str(layout.tool_probe)
        self.write = threading.Lock()
        self.waiting = {}
        self.tools = {}
        self.seq = 0
        self.closed = threading.Event()
        self.hello = None
        self.run = None
        self.root = None
        self.released = False
        self.reader = threading.Thread(target=self._read, daemon=True, name="worker-lease")
        self.reader.start()

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def proofs(self) -> Path:
        return self.root / "proofs"

    def _read(self):
        try:
            while True:
                body = receive_message(self.sock)
                if body.get("event") == "exit":
                    proc = self.tools.pop(str(body.get("id")), None)
                    if proc is not None:
                        proc._exited(int(body.get("code", -1)))
                    continue
                slot = self.waiting.pop(body.get("seq"), None)
                if slot is not None:
                    slot[1] = body
                    slot[0].set()
        except (EOFError, OSError, ValueError, WorkerError):
            pass
        finally:
            self.closed.set()
            for event, _ in list(self.waiting.values()):
                event.set()
            for proc in list(self.tools.values()):
                proc._exited(-signal.SIGKILL)

    def call(self, op, fds=(), timeout=30.0, **fields):
        with self.write:
            self.seq += 1
            seq = self.seq
            slot = [threading.Event(), None]
            self.waiting[seq] = slot
        try:
            send_message(self.sock, {"op": op, "seq": seq, **fields}, fds, lock=self.write)
        except OSError as error:
            self.waiting.pop(seq, None)
            raise WorkerError("worker launcher connection failed") from error
        if not slot[0].wait(timeout) or slot[1] is None:
            self.waiting.pop(seq, None)
            raise WorkerError("worker launcher did not answer " + op)
        if not slot[1].get("ok"):
            raise WorkerError(f"worker launcher refused {op}: {slot[1].get('error', '')}")
        return slot[1]

    def begin(self):
        hello = self.call("hello")
        if hello.get("protocol") != PROTOCOL:
            raise WorkerError("worker launcher protocol mismatch; re-run the installer")
        if hello.get("slot") != self.slot.index or hello.get("uid") != self.slot.uid:
            raise WorkerError("worker launcher is not running as its slot identity")
        self.hello = hello
        began = self.call("begin")
        root = Path(str(began.get("root", "")))
        expected = self.slot.root(self.layout)
        if root.parent != expected or not root.name.startswith("run-"):
            raise WorkerError("worker launcher returned an unexpected run root")
        self.run, self.root = began["run"], root
        return self

    def launch(self, argv, policy, *, env, cwd, stdin, stdout, stderr, extra_fds=(),
               owner_pipes=(None, None, None)):
        """Start sandbox-exec -p POLICY ARGV as the slot UID. Callers keep fds."""
        if self.released or self.closed.is_set():
            raise WorkerError("worker lease is no longer active")
        reply = self.call("launch", fds=[stdin, stdout, stderr, *extra_fds],
                          argv=list(map(str, argv)), policy=policy, env=dict(env), cwd=str(cwd))
        proc = RemoteProcess(self, str(reply["id"]), int(reply["pid"]), *owner_pipes)
        self.tools[proc.id] = proc
        return proc

    def signal(self, tool, name):
        if name not in SIGNALS:
            raise WorkerError("unsupported worker signal")
        return self.call("signal", id=tool, signal=name)

    def release(self, timeout=30.0) -> list:
        """Revoke the lease; report problems (a quarantined slot is not reused)."""
        if self.released:
            return []
        self.released = True
        problems = []
        try:
            reply = self.call("end", timeout=timeout)
            if reply.get("released") is not True:
                problems.append(f"worker slot {self.slot.index:d} is quarantined")
        except WorkerError as error:
            problems.append(str(error))
        finally:
            with contextlib.suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
            self.reader.join(timeout=5)
        return problems

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.release()


def connect(slot: Slot, layout: Layout, config, *, timeout=30.0) -> Lease:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(slot.socket(layout)))
        sock.settimeout(None)
    except OSError as error:
        sock.close()
        raise WorkerError(f"worker slot {slot.index:d} is unavailable") from error
    lease = Lease(slot, sock, config, layout)
    try:
        return lease.begin()
    except BaseException:
        lease.released = True
        sock.close()
        raise


def acquire(layout: Layout = Layout(), *, exclude=(), timeout=0.0, connector=None, config=None,
            sleep=time.sleep, clock=time.monotonic) -> Lease:
    """The first free slot's lease; waits (queues) up to timeout seconds."""
    config = load_config(layout) if config is None else config
    connector = connector or connect
    deadline = clock() + timeout
    slots = [s for s in slots_from_config(config) if s.index not in set(exclude)]
    if not slots:
        raise WorkerError(REASON_BUSY)
    while True:
        for slot in slots:
            try:
                return connector(slot, layout, config)
            except WorkerError:
                continue
        if clock() >= deadline:
            raise WorkerError(REASON_BUSY)
        sleep(0.25)


# ---------------------------------------------------------------- controls

# What the last run_controls observed inside a worker slot, exactly as reported
# (before judgement). Empty until controls ran; a control that did not run is
# absent, never filled in. Read by diagnostics (macos_sandbox.doctor) only.
LAST_CONTROLS: dict = {}


def stage_controls(work: Path) -> dict:
    """The same fixture layout as macos_seatbelt.probe, in a slot work root."""
    root = work / ("controls-" + secrets.token_hex(6))
    own = root / "own"
    own.mkdir(parents=True)
    outside, secret, fixed = root / "outside", root / "secret", own / "fixed"
    outside.write_text("outside")
    secret.write_text("private")
    fixed.write_text("fixed")
    (own / "escape").symlink_to(outside)
    return {"root": root, "own": own, "outside": outside, "secret": secret, "fixed": fixed}


def _owner_fixture():
    # Fixed nonsecret argv and environment canaries, no credential; never an app.
    from harness.runtime import macos_seatbelt

    return subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", "import time;time.sleep(30)",
         macos_seatbelt.FIXTURE_ARGUMENT],
        env={"PATH": "/usr/bin:/bin", **macos_seatbelt.FIXTURE_ENVIRONMENT},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _stop(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


def _launch_capturing(lease: Lease, argv, policy, cwd, timeout=20.0):
    out_r, out_w = os.pipe()
    with open(os.devnull, "rb") as null_in, open(os.devnull, "wb") as null_out:
        try:
            proc = lease.launch(argv, policy, env={"PATH": "/usr/bin:/bin", "HOME": str(cwd),
                                                   "TMPDIR": str(cwd)},
                                cwd=cwd, stdin=null_in.fileno(), stdout=out_w,
                                stderr=null_out.fileno())
        finally:
            os.close(out_w)
    with os.fdopen(out_r, "rb") as output:
        data = output.read(65536)
    code = proc.wait(timeout)
    return code, data


def _start_fixture(lease: Lease):
    from harness.runtime import macos_seatbelt

    policy = macos_seatbelt.profile([lease.work])
    with open(os.devnull, "rb") as null_in, open(os.devnull, "wb") as null_out:
        return lease.launch(
            [lease.python, "-I", "-S", "-c", "import time;time.sleep(30)",
             "HASKAP_NON_SECRET_ARG_CANARY"],
            policy, env={"PATH": "/usr/bin:/bin"}, cwd=lease.work,
            stdin=null_in.fileno(), stdout=null_out.fileno(), stderr=null_out.fileno())


def run_controls(lease: Lease, *, host_pid: int, peer_pid=None) -> list:
    """CONTROL_CODE as the slot UID under a per-tool policy; [] means passed."""
    from harness.runtime import macos_seatbelt

    paths = stage_controls(lease.work)
    policy = macos_seatbelt.profile([paths["own"]], readable=[paths["outside"]],
                                    hidden=[paths["secret"]], protected=[paths["fixed"]])
    argv = [lease.python, "-I", "-S", "-c", macos_seatbelt.CONTROL_CODE,
            str(paths["own"]), str(paths["outside"]), str(paths["secret"]),
            str(paths["fixed"]), str(host_pid)]
    expected = dict(macos_seatbelt.EXPECTED_CONTROLS)
    if peer_pid is not None:
        argv.append(str(peer_pid))
        expected.update(macos_seatbelt.EXPECTED_PEER_CONTROLS, uid=lease.slot.uid)
    LAST_CONTROLS.clear()
    try:
        code, data = _launch_capturing(lease, argv, policy, paths["root"])
        got = json.loads(data.decode().strip() or "{}")
        if not isinstance(got, dict):
            raise ValueError("control output is not an object")  # noqa: TRY004 - handled with the JSON errors
    except (OSError, ValueError, WorkerError, subprocess.TimeoutExpired):
        return [REASON_CONTROLS + ": the controls did not run in the worker slot"]
    LAST_CONTROLS.update(got)
    return evaluate_controls(got, expected, code=code,
                             outside=paths["outside"].read_text(), fixed=paths["fixed"].read_text())


def evaluate_controls(got: dict, expected: dict, *, code: int, outside: str, fixed: str) -> list:
    problems = []
    if got.get("host_arguments") is not False:
        problems.append(REASON_CONTROLS + ": a worker can read an owner process's arguments")
    if any(got.get(k) is not False for k in ("host_environment", "host_procargs")):
        problems.append(REASON_CONTROLS + ": a worker can read an owner process's "
                        "arguments or environment")
    if "peer_arguments" in expected and got.get("peer_arguments") is not False:
        problems.append(REASON_CONTROLS + ": a worker can read another worker slot's arguments")
    if "uid" in expected and got.get("uid") != expected["uid"]:
        problems.append(REASON_CONTROLS + ": the controls did not run as the worker UID")
    if code or got != expected or outside != "outside" or fixed != "fixed":
        if not problems:
            problems.append(REASON_CONTROLS + ": file, process or network controls failed")
    return problems


def boundary_probe(layout: Layout = Layout(), *, connector=None) -> tuple:
    """Installed + kernel controls from inside a worker UID, against owner and peer."""
    problems = installation_problems(layout)
    if problems:
        reason = REASON_NOT_INSTALLED if problems == [REASON_NOT_INSTALLED] else REASON_INVALID
        return "", [reason] + [p for p in problems if p != reason]
    config = load_config(layout)
    leases, host, found = [], None, []
    try:
        first = acquire(layout, config=config, connector=connector, timeout=10)
        leases.append(first)
        second = acquire(layout, config=config, connector=connector, timeout=10,
                         exclude=[first.slot.index])
        leases.append(second)
        host = _owner_fixture()
        peer = _start_fixture(second)
        time.sleep(0.2)
        found = run_controls(first, host_pid=host.pid, peer_pid=peer.pid)
    except WorkerError as error:
        found = [str(error)]
    finally:
        _stop(host)
        # Release revokes each lease and ends every slot process (the peer
        # fixture included) before the slot can be leased again.
        for lease in leases:
            found.extend(lease.release())
    if found:
        return "", found
    return ("native worker identity: owner/peer process arguments, filesystem, "
            "protected inputs, network, signals and process groups checked as a worker UID"), []


@functools.lru_cache(maxsize=1)
def readiness() -> tuple:
    """(ready, reason): installed, controls passed, and workflows routed into slots."""
    if sys.platform != "darwin":
        return False, "the native worker identity boundary requires macOS"
    _summary, problems = boundary_probe()
    if problems:
        return False, "; ".join(problems)
    if not STAGED_WORKSPACES:
        return False, REASON_STAGING
    return True, ""


def routing_enabled(layout: Layout = Layout()) -> bool:
    """Whether supervised workflow tools must run in a leased worker slot."""
    return STAGED_WORKSPACES and layout.config.exists()


def run_slot_controls(lease: Lease) -> tuple:
    """Per-run attestation inside an already leased slot (owner fixture only)."""
    host = _owner_fixture()
    try:
        time.sleep(0.1)
        problems = run_controls(lease, host_pid=host.pid)
    finally:
        _stop(host)
    if problems:
        return "", problems
    return (f"native worker slot {lease.slot.index:d}: owner-argument, file, network and "
            "process controls checked"), []
