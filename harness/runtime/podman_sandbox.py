# harness/runtime/podman_sandbox.py
# Purpose: The sandbox the container daemon runs in (harness.runtime.podman_engine), made without
#   bubblewrap: on this kind of computer bubblewrap's sandboxed program runs under AppArmor's
#   unpriv_bwrap profile, which keeps every capability from it, so Podman could neither mount its
#   image layers nor make its containers' namespaces there. This standard-library program, started
#   by Haskap outside the run's jail, makes the same kind of sandbox itself: new user, mount,
#   network, PID, IPC and UTS namespaces, this account's one id mapped to root inside (so Podman
#   is root there, with every capability inside the namespace and none outside it), a fresh root
#   holding only the computer's system places read-only (harness.runtime.host_view's list, as
#   every jail sees them), the folders the plan names (read-only or read-write), fresh /proc,
#   /dev, /tmp and /run, and the cgroup tree read-only; then it brings up the loopback, serves
#   the run's one way out (a Unix socket bound in) on a port of that network namespace (nothing
#   else is reachable from it), and runs the daemon as its child, as PID 1 reaping what it leaves.
# Used by: harness.runtime.podman_engine. Standard library only; run as
#   ``python3 -I podman_sandbox.py PLAN.json`` where the plan is {"root": an empty folder for the
#   new root, "ro": [paths], "rw": [paths], "system": [[op, a, b]...] (host_view's bwrap
#   arguments: ro-bind, symlink, tmpfs, remount-ro), "env": {}, "chdir": path, "argv": [...],
#   "proxy": {"port": int, "socket": path} or null}.

import ctypes
import ctypes.util
import fcntl
import json
import os
import signal
import socket
import struct
import sys
import threading

_libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
_libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong,
                        ctypes.c_char_p]
_libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_REMOUNT, MS_BIND, MS_REC, MS_PRIVATE = 32, 4096, 16384, 1 << 18
MNT_DETACH = 2
SYS_PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}.get(os.uname().machine, 155)
PR_SET_PDEATHSIG = 1


def _mount(src, dst, fstype, flags, data=None) -> None:
    def b(v):
        return None if v is None else str(v).encode()

    if _libc.mount(b(src), b(dst), b(fstype), flags, b(data)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"mount {src} on {dst}: {os.strerror(e)}")


def _write(path: str, text: str) -> None:
    with open(path, "w") as fh:
        fh.write(text)


# Makes ``path`` (a folder, or a file when ``like`` is a file) in the new root.
def _place(root: str, path: str, like: str) -> str:
    dst = root + path
    if os.path.isdir(like):
        os.makedirs(dst, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.exists(dst):
            open(dst, "a").close()
    return dst


# Returns: The flags a read-only remount of ``path``'s mount keeps (in a user namespace the
#   flags its mount has are locked: nosuid, nodev, noexec and its access-time setting).
def _kept(path: str) -> int:
    st = os.statvfs(path).f_flag
    return (st & (MS_NOSUID | MS_NODEV | MS_NOEXEC | 1024 | 2048)) | (
        (1 << 21) if st & 4096 else 0)


def _bind(root: str, src: str, dst_path: str, ro: bool) -> None:
    if not os.path.lexists(src):
        return
    dst = _place(root, dst_path, src)
    _mount(src, dst, None, MS_BIND | MS_REC)
    if ro:
        _mount(None, dst, None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | _kept(dst))


def _build_root(plan: dict) -> None:
    root = plan["root"]
    _mount(None, "/", None, MS_REC | MS_PRIVATE)
    _mount("tmpfs", root, "tmpfs", MS_NOSUID | MS_NODEV, "mode=0755")
    # The computer's system places, as every jail sees them (host_view's list).
    later_ro = []
    for op, a, b in plan["system"]:
        if op == "ro-bind":
            _bind(root, a, b, ro=True)
        elif op == "symlink":
            d = root + b
            os.makedirs(os.path.dirname(d), exist_ok=True)
            if not os.path.lexists(d):
                os.symlink(a, d)
        elif op == "tmpfs":
            d = _place(root, a, "/")
            _mount("tmpfs", d, "tmpfs", MS_NOSUID | MS_NODEV, "mode=0755")
        elif op == "remount-ro":
            later_ro.append(a)
    for p in later_ro:
        try:
            _mount(None, root + p, None, MS_REMOUNT | MS_BIND | MS_RDONLY | _kept(root + p))
        except OSError:
            pass
    # Fresh /proc (its own PID namespace), /tmp and /run; /dev with the usual devices; the
    # cgroup tree read-only (Podman reads which version this computer has).
    os.makedirs(root + "/proc", exist_ok=True)
    _mount("proc", root + "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    for d in ("/tmp", "/run"):
        os.makedirs(root + d, exist_ok=True)
        _mount("tmpfs", root + d, "tmpfs", MS_NOSUID | MS_NODEV, "mode=1777")
    os.makedirs(root + "/dev", exist_ok=True)
    _mount("tmpfs", root + "/dev", "tmpfs", MS_NOSUID, "mode=0755")
    for dev in ("null", "zero", "full", "random", "urandom", "tty", "fuse", "net/tun"):
        if os.path.exists("/dev/" + dev):
            _bind(root, "/dev/" + dev, "/dev/" + dev, ro=False)
    os.makedirs(root + "/dev/pts", exist_ok=True)
    _mount("devpts", root + "/dev/pts", "devpts", MS_NOSUID | MS_NOEXEC,
           "newinstance,ptmxmode=0666,mode=0620")
    os.symlink("pts/ptmx", root + "/dev/ptmx")
    os.makedirs(root + "/dev/shm", exist_ok=True)
    _mount("tmpfs", root + "/dev/shm", "tmpfs", MS_NOSUID | MS_NODEV, "mode=1777")
    for name in ("fd", "stdin", "stdout", "stderr"):
        target = {"fd": "/proc/self/fd", "stdin": "/proc/self/fd/0",
                  "stdout": "/proc/self/fd/1", "stderr": "/proc/self/fd/2"}[name]
        os.symlink(target, root + "/dev/" + name)
    _bind(root, "/sys", "/sys", ro=True)
    for p in plan["ro"]:
        _bind(root, p, p, ro=True)
    for p in plan["rw"]:
        _bind(root, p, p, ro=False)
    for src, dst in plan.get("at") or ():
        # A folder of the plan's at another path (the daemon's own /var/tmp, on disk).
        _bind(root, src, dst, ro=False)
    if plan.get("proxy"):
        _bind(root, plan["proxy"]["socket"], plan["proxy"]["inside"], ro=False)
    old = root + "/.old-root"
    os.makedirs(old, exist_ok=True)
    if _libc.syscall(SYS_PIVOT_ROOT, root.encode(), old.encode()) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"pivot_root: {os.strerror(e)}")
    os.chdir("/")
    if _libc.umount2(b"/.old-root", MNT_DETACH) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"unmount the old root: {os.strerror(e)}")
    os.rmdir("/.old-root")
    _mount(None, "/", None, MS_REMOUNT | MS_BIND | MS_RDONLY | _kept("/"))


# Brings the loopback interface up (a new network namespace has it down).
def _loopback_up() -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        ifr = struct.pack("16sH14s", b"lo", 0, b"\0" * 14)
        flags = struct.unpack("16sH14s", fcntl.ioctl(s, 0x8913, ifr))[1]   # SIOCGIFFLAGS
        fcntl.ioctl(s, 0x8914, struct.pack("16sH14s", b"lo", flags | 0x1, b"\0" * 14))
    finally:
        s.close()


def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# Serves the way out (Unix socket ``path``) on ``0.0.0.0:port`` of this network namespace.
def _serve(port: int, path: str) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(128)

    def loop():
        while True:
            conn, _ = srv.accept()
            up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                up.connect(path)
            except OSError:
                conn.close()
                continue
            threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
            threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()


def _inner(plan: dict) -> int:
    _libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    _build_root(plan)
    _loopback_up()
    if plan.get("proxy"):
        _serve(int(plan["proxy"]["port"]), plan["proxy"]["inside"])
    os.chdir(plan["chdir"])
    pid = os.fork()
    if pid == 0:
        os.execve(plan["argv"][0], plan["argv"], plan["env"])
    # PID 1: pass a stop on to the daemon, reap everything, end with the daemon's status.
    signal.signal(signal.SIGTERM, lambda *_: os.kill(pid, signal.SIGTERM))
    signal.signal(signal.SIGINT, lambda *_: os.kill(pid, signal.SIGTERM))
    while True:
        try:
            got, status = os.wait()
        except ChildProcessError:
            return 0
        except InterruptedError:
            continue
        if got == pid:
            return os.waitstatus_to_exitcode(status)


def main(argv: list[str]) -> int:
    with open(argv[0]) as fh:
        plan = json.load(fh)
    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS | os.CLONE_NEWNET | os.CLONE_NEWIPC
               | os.CLONE_NEWUTS | os.CLONE_NEWPID)
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"0 {uid} 1")
    _write("/proc/self/gid_map", f"0 {gid} 1")
    pid = os.fork()
    if pid == 0:
        try:
            os._exit(_inner(plan))
        except BaseException as exc:  # noqa: BLE001 - said, then the sandbox ends
            print(f"the container daemon's sandbox could not be made: {exc}", file=sys.stderr)
            os._exit(125)
    signal.signal(signal.SIGTERM, lambda *_: os.kill(pid, signal.SIGTERM))
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
