# desktop/native-macos/worker-helper/launcher.py
# Purpose: The fixed, non-root worker slot launcher. launchd starts it on demand as one
#   dedicated non-login worker UID; it runs owner-built Seatbelt policies as that UID.
# Used by: the installed com.haskap.worker.slotN LaunchDaemons (a root-owned copy in
#   /Library/Application Support/Haskap/WorkerHelper); harness.runtime.macos_worker is
#   its only client. Tests load it by path.

"""Haskap native worker slot launcher (one per slot UID, never root).

launchd owns the slot's Unix socket (owner UID, mode 0600) and starts this
program with the slot's ``UserName`` when the owner connects. The program
refuses to run unless its real/effective UID and group are exactly the slot's
from the root-owned configuration, and never root or the owner.

Protocol: length-prefixed JSON frames; file descriptors travel with a frame
header as SCM_RIGHTS. Every connection must come from the owner UID
(LOCAL_PEERCRED). One connection holds the slot's only run lease:

- ``hello``  -> protocol, slot, uid, pid (no lease needed)
- ``begin``  -> a fresh private run root; refused while another lease exists or
  while any process of this UID from a previous run still exists
- ``launch`` -> runs ``sandbox-exec -p POLICY ARGV`` in a new session with the
  passed stdin/stdout/stderr (and extra fds, referenced as ``@HASKAP_FD_n@``).
  The policy must be a fresh deny-default child policy (setsid/setpgid denied).
- ``signal`` -> INT/TERM/HUP/KILL to an owned tool's process group only
- ``end``    -> revoke the lease first, kill every process of this UID, wait for
  none to remain, remove the run root, then release. Closing the connection
  does the same. Unresolved cleanup leaves the slot quarantined (refused).

Standard library only, Python 3.9 compatible: it runs on the root-owned system
interpreter, with -I -S, and never imports anything from an owner's checkout.
"""

from __future__ import annotations

import array
import ctypes
import json
import os
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

PROTOCOL = 1
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MAX_MESSAGE = 1024 * 1024
MAX_FDS = 8
MAX_TOOLS = 16
MAX_ARGV = 512
MAX_ARGV_BYTES = 262144
MAX_ENV = 256
FD_TOKEN = "@HASKAP_FD_{}@"
SIGNALS = {
    "INT": signal.SIGINT,
    "TERM": signal.SIGTERM,
    "HUP": signal.SIGHUP,
    "KILL": signal.SIGKILL,
}
# A launched policy must be a fresh deny-default child policy, as built by
# harness.runtime.macos_seatbelt.profile (never a trusted outer one).
POLICY_REQUIRED = (
    "(version 1)\n(deny default)\n",
    "(deny syscall-unix (syscall-number 147))",
    "(deny syscall-unix (syscall-number 82))",
    # Other processes' information (macos_seatbelt.PROCESS_INFO_RULES).
    "(deny process-info*)\n(allow process-info* (target self))\n",
    '(deny sysctl-read (sysctl-name-prefix "kern.proc.") (sysctl-name-prefix "kern.procargs"))',
)
POLICY_FORBIDDEN = ("(allow process-info*)", "(allow signal (target children))")
CLEANUP_SECONDS = 10.0
IDLE_SECONDS = 30.0
SOL_LOCAL, LOCAL_PEERCRED, XUCRED_VERSION = 0, 0x001, 0
PROC_UID_ONLY, PROC_PIDTBSDINFO, SZOMB = 4, 3, 5
HERE = Path(__file__).resolve()


class Refused(Exception):
    """A request that is refused without changing the slot."""


# ---------------------------------------------------------------- framing


def send_message(sock, body, fds=(), lock=None):
    data = json.dumps(body, separators=(",", ":")).encode()
    if len(data) > MAX_MESSAGE:
        raise ValueError("worker message is too large")
    header = struct.pack(">I", len(data))
    if lock is not None:
        lock.acquire()
    try:
        if fds:
            ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
            if sock.sendmsg([header], ancillary) != len(header):
                raise OSError("short worker frame header")
        else:
            sock.sendall(header)
        sock.sendall(data)
    finally:
        if lock is not None:
            lock.release()


def _close_all(fds):
    for fd in fds:
        try:
            os.close(fd)
        except OSError:
            pass


def _receive(sock, size, fds):
    """Exactly size bytes; descriptors may only arrive with a frame header."""
    chunks, got = [], 0
    space = socket.CMSG_SPACE(MAX_FDS * array.array("i").itemsize)
    while got < size:
        data, ancillary, flags, _ = sock.recvmsg(size - got, space)
        for level, kind, payload in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                items = array.array("i")
                items.frombytes(payload[: len(payload) - len(payload) % items.itemsize])
                fds.extend(items)
        if flags & getattr(socket, "MSG_CTRUNC", 0x20):
            raise ValueError("worker descriptors were truncated")
        if not data:
            raise EOFError("worker connection closed")
        chunks.append(data)
        got += len(data)
    return b"".join(chunks)


def receive_message(sock):
    fds = []
    try:
        (length,) = struct.unpack(">I", _receive(sock, 4, fds))
        if length > MAX_MESSAGE:
            raise ValueError("worker message is too large")
        body_fds = []
        body = json.loads(_receive(sock, length, body_fds))
        if body_fds:
            _close_all(body_fds)
            raise ValueError("worker descriptors outside a frame header")
        if not isinstance(body, dict) or len(fds) > MAX_FDS:
            raise ValueError("invalid worker message")
        return body, fds
    except BaseException:
        _close_all(fds)
        raise


def peer_uid(sock):
    raw = sock.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, 76)
    version, uid = struct.unpack_from("=II", raw)
    if version != XUCRED_VERSION:
        raise ValueError("unknown peer credential version")
    return uid


# ---------------------------------------------------------------- configuration


def _root_owned(path, *, directory=False):
    info = os.lstat(path)
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("worker helper file is not root-owned and protected: " + str(path))


def load_config(path=None, *, check_owner=True):
    path = Path(path or HERE.with_name("config.json"))
    if check_owner:
        for parent in [path.parent, *path.parent.parents]:
            if str(parent) == "/":
                break
            _root_owned(parent, directory=True)
        _root_owned(path)
    config = json.loads(path.read_text())
    if config.get("protocol") != PROTOCOL:
        raise ValueError("worker helper protocol mismatch")
    return config


def slot_config(config, index):
    for slot in config.get("slots", []):
        if slot.get("index") == index:
            return slot
    raise ValueError("unknown worker slot")


def identity_problems(config, slot, *, uid=None, euid=None, gid=None, egid=None, groups=None):
    uid = os.getuid() if uid is None else uid
    euid = os.geteuid() if euid is None else euid
    gid = os.getgid() if gid is None else gid
    egid = os.getegid() if egid is None else egid
    groups = os.getgroups() if groups is None else groups
    problems = []
    if slot["uid"] in (0, config["owner_uid"]) or slot["gid"] == 0:
        problems.append("slot identity is privileged or the owner's")
    if uid != slot["uid"] or euid != slot["uid"]:
        problems.append("launcher is not running as its slot UID")
    if gid != slot["gid"] or egid != slot["gid"]:
        problems.append("launcher is not running as its slot group")
    if set(groups) - {slot["gid"]}:
        problems.append("launcher has supplementary groups")
    return problems


# ---------------------------------------------------------------- processes


def _libc():
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    lib.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    return lib


def uid_processes(uid):
    """Live (non-zombie) pids of uid other than this launcher, from the kernel."""
    lib = _libc()
    needed = lib.proc_listpids(PROC_UID_ONLY, uid, None, 0)
    if needed < 0:
        raise OSError("process listing failed")
    buf = (ctypes.c_int * (needed // 4 + 256))()
    count = lib.proc_listpids(PROC_UID_ONLY, uid, buf, ctypes.sizeof(buf))
    info = (ctypes.c_uint32 * 64)()  # struct proc_bsdinfo is 136 bytes
    live = []
    for pid in buf[: max(0, count) // 4]:
        if pid <= 0 or pid == os.getpid():
            continue
        size = lib.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, info, 136)
        if size == 136 and info[1] == SZOMB:
            continue
        if size == 136 and info[5] != uid:
            continue
        live.append(int(pid))
    return live


def kill_every_slot_process(config, slot):
    """kill(-1) as the slot UID: every process of this UID except ourself.

    Refuses unless this process is exactly the slot UID, and that UID is
    neither root nor the owner, so it can never reach anyone else's processes.
    """
    uid = slot["uid"]
    if uid in (0, config["owner_uid"]) or os.getuid() != uid or os.geteuid() != uid:
        raise RuntimeError("refusing a UID-wide signal outside the slot identity")
    try:
        os.kill(-1, signal.SIGKILL)
    except ProcessLookupError:
        pass


# ---------------------------------------------------------------- slot state


def _string_list(value, limit, total):
    if (
        not isinstance(value, list)
        or not value
        or len(value) > limit
        or not all(isinstance(x, str) and "\0" not in x for x in value)
        or sum(map(len, value)) > total
    ):
        raise Refused("invalid worker argument list")
    return list(value)


def check_policy(policy):
    if not isinstance(policy, str) or len(policy) > MAX_MESSAGE or "\0" in policy:
        raise Refused("invalid worker policy")
    if not policy.startswith(POLICY_REQUIRED[0]) or not all(p in policy for p in POLICY_REQUIRED[1:]):
        raise Refused("worker policy is not a fresh deny-default child policy")
    if any(p in policy for p in POLICY_FORBIDDEN):
        raise Refused("worker policy contains trusted-outer grants")
    return policy


class SlotState:
    """One slot's lease, tools and revocation. Process access is injected for tests."""

    def __init__(self, config, slot, *, processes=None, kill_all=None, spawn=None,
                 clock=time.monotonic, sleep=time.sleep):
        if (processes is None or kill_all is None) and slot["uid"] in (0, config["owner_uid"]):
            raise ValueError("UID-wide slot cleanup is only for a dedicated worker UID")
        self.config = config
        self.slot = slot
        self.root = Path(slot["root"])
        self.processes = processes or (lambda: uid_processes(slot["uid"]))
        self.kill_all = kill_all or (lambda: kill_every_slot_process(config, slot))
        self.spawn = spawn or subprocess.Popen
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.RLock()
        self.holder = None
        self.run = None
        self.run_root = None
        self.revoked = False
        self.quarantined = ""
        self.tools = {}

    # A lease is bound to one connection object; nothing else can use it.
    def begin(self, holder):
        with self.lock:
            if self.quarantined:
                raise Refused("worker slot is quarantined: " + self.quarantined)
            if self.holder is not None:
                raise Refused("worker slot is busy")
            # A crashed previous launcher may have left processes: revoke them
            # (they have no lease) and refuse if any survive.
            if self.processes():
                self._kill_until_gone()
                if self.quarantined:
                    raise Refused("worker slot is quarantined: " + self.quarantined)
            self._remove_stale_runs()
            run = secrets.token_hex(16)
            root = self.root / ("run-" + run)
            os.mkdir(root, 0o700)
            for name in ("work", "proofs"):
                os.mkdir(root / name, 0o700)
            self.holder, self.run, self.run_root = holder, run, root
            self.revoked = False
            self.tools = {}
            return {"run": run, "root": str(root)}

    def _remove_stale_runs(self):
        if not self.root.is_dir():
            raise Refused("worker slot root is missing")
        for child in self.root.iterdir():
            if child.name.startswith("run-") and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            if child.exists() or child.is_symlink():
                raise Refused("worker slot root has unremovable entries")

    def _owned(self, holder):
        if self.holder is None or holder is not self.holder or self.revoked:
            raise Refused("no active worker lease for this connection")

    def launch(self, holder, body, fds, on_exit):
        with self.lock:
            self._owned(holder)
            if len(self.tools) >= MAX_TOOLS:
                raise Refused("worker slot has too many tools")
            argv = _string_list(body.get("argv"), MAX_ARGV, MAX_ARGV_BYTES)
            policy = check_policy(body.get("policy"))
            env = body.get("env", {})
            if (
                not isinstance(env, dict)
                or len(env) > MAX_ENV
                or not all(isinstance(k, str) and isinstance(v, str) and "\0" not in k + v and "=" not in k
                           for k, v in env.items())
            ):
                raise Refused("invalid worker environment")
            cwd = Path(str(body.get("cwd", "")))
            if not cwd.is_absolute() or ".." in cwd.parts:
                raise Refused("invalid worker directory")
            if cwd != self.run_root and self.run_root not in cwd.parents:
                raise Refused("worker directory is outside this run")
            if len(fds) < 3:
                raise Refused("worker tool needs stdin, stdout and stderr")
            extra = list(fds[3:])
            argv = [self._fd_tokens(arg, extra) for arg in argv]
            tool = secrets.token_hex(12)
            proc = self.spawn(
                [SANDBOX_EXEC, "-p", policy, *argv],
                stdin=fds[0], stdout=fds[1], stderr=fds[2], pass_fds=tuple(extra),
                env=dict(env), cwd=str(cwd), start_new_session=True, close_fds=True,
            )
            self.tools[tool] = proc
        threading.Thread(target=self._watch, args=(holder, tool, proc, on_exit), daemon=True).start()
        return {"id": tool, "pid": proc.pid}

    @staticmethod
    def _fd_tokens(arg, extra):
        for index, fd in enumerate(extra):
            arg = arg.replace(FD_TOKEN.format(index), str(fd))
        return arg

    def _watch(self, holder, tool, proc, on_exit):
        code = proc.wait()
        # The group cannot be left (setsid/setpgid are denied by policy); kill
        # whatever remains of it when its leader ends, as the supervisor does.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        with self.lock:
            if self.holder is holder:
                self.tools.pop(tool, None)
        on_exit(tool, code)

    def signal(self, holder, tool, name):
        with self.lock:
            self._owned(holder)
            proc = self.tools.get(tool)
            if proc is None or name not in SIGNALS:
                raise Refused("unknown worker tool or signal")
            if proc.poll() is not None:
                return {"sent": False}
            try:
                os.killpg(proc.pid, SIGNALS[name])
            except (ProcessLookupError, PermissionError):
                return {"sent": False}
            return {"sent": True}

    def end(self, holder):
        """Revoke first, end every slot process, then release (or quarantine)."""
        with self.lock:
            if self.holder is None or holder is not self.holder:
                return {"released": False, "problem": "no active worker lease"}
            self.revoked = True
            for proc in list(self.tools.values()):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            self._kill_until_gone()
            root = self.run_root
            if root is not None:
                shutil.rmtree(root, ignore_errors=True)
                if root.exists():
                    self.quarantined = self.quarantined or "run files could not be removed"
            self.holder = self.run = self.run_root = None
            self.tools = {}
            if self.quarantined:
                return {"released": False, "problem": self.quarantined}
            return {"released": True}

    def _kill_until_gone(self):
        deadline = self.clock() + CLEANUP_SECONDS
        while True:
            for proc in list(self.tools.values()):
                proc.poll()
            remaining = self.processes()
            if not remaining:
                return
            if self.clock() >= deadline:
                self.quarantined = "worker processes did not end"
                return
            self.kill_all()
            self.sleep(0.05)


# ---------------------------------------------------------------- service


def activate_socket(name="Listener"):
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    fds = ctypes.POINTER(ctypes.c_int)()
    count = ctypes.c_size_t(0)
    rc = lib.launch_activate_socket(name.encode(), ctypes.byref(fds), ctypes.byref(count))
    if rc != 0:
        raise OSError(rc, "launch_activate_socket failed")
    result = [fds[i] for i in range(count.value)]
    lib.free(fds)
    return result


class Server:
    def __init__(self, config, slot, state):
        self.config = config
        self.slot = slot
        self.state = state
        self.active = 0
        self.lock = threading.Lock()
        self.last = time.monotonic()

    def handle(self, conn):
        holder = object()
        write = threading.Lock()

        def reply(body):
            try:
                send_message(conn, body, lock=write)
            except OSError:
                pass

        try:
            if peer_uid(conn) != self.config["owner_uid"]:
                return
            while True:
                try:
                    body, fds = receive_message(conn)
                except (EOFError, OSError, ValueError):
                    return
                seq = body.get("seq")
                try:
                    op = body.get("op")
                    if op == "hello":
                        result = {"protocol": PROTOCOL, "slot": self.slot["index"],
                                  "uid": os.getuid(), "pid": os.getpid()}
                    elif op == "begin":
                        result = self.state.begin(holder)
                    elif op == "launch":
                        def on_exit(tool, code):
                            reply({"event": "exit", "id": tool, "code": code})
                        try:
                            result = self.state.launch(holder, body, fds, on_exit)
                        finally:
                            _close_all(fds)
                            fds = []
                    elif op == "signal":
                        result = self.state.signal(holder, str(body.get("id")), body.get("signal"))
                    elif op == "end":
                        result = self.state.end(holder)
                    else:
                        raise Refused("unknown worker operation")
                    reply({"seq": seq, "ok": True, **result})
                except (Refused, OSError, ValueError, TypeError) as error:
                    reply({"seq": seq, "ok": False,
                           "error": str(error) if isinstance(error, Refused) else type(error).__name__})
                finally:
                    _close_all(fds)
        finally:
            # A broken connection takes the same revocation path as end.
            self.state.end(holder)
            try:
                conn.close()
            except OSError:
                pass
            with self.lock:
                self.active -= 1
                self.last = time.monotonic()

    def serve(self, listener):
        listener.settimeout(1.0)
        while True:
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                with self.lock:
                    idle = self.active == 0 and time.monotonic() - self.last > IDLE_SECONDS
                if idle and self.state.holder is None:
                    return 0
                continue
            conn.setblocking(True)
            with self.lock:
                self.active += 1
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()


def main(argv):
    if len(argv) != 2 or argv[0] != "--slot" or not argv[1].isdigit():
        return 64
    try:
        config = load_config()
        slot = slot_config(config, int(argv[1]))
    except (OSError, ValueError):
        return 78
    if identity_problems(config, slot) or not os.path.isfile(SANDBOX_EXEC):
        return 77
    os.umask(0o077)
    state = SlotState(config, slot)
    fds = activate_socket()
    if len(fds) != 1:
        return 78
    listener = socket.socket(fileno=fds[0])
    return Server(config, slot, state).serve(listener)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
