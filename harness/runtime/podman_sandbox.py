# harness/runtime/podman_sandbox.py
# Purpose: The sandbox the container daemon runs in (harness.runtime.podman_engine), made without
#   bubblewrap: on this kind of computer bubblewrap's sandboxed program runs under AppArmor's
#   unpriv_bwrap profile, which keeps every capability from it, so Podman could neither mount its
#   image layers nor make its containers' namespaces there. This standard-library program, started
#   by Haskap outside the run's jail, makes the same kind of sandbox itself: new user, mount,
#   network, PID, IPC and UTS namespaces, this account's one id mapped to root inside (so Podman
#   is root there, with every capability inside the namespace and none outside it), a fresh root
#   holding only the computer's system places read-only (harness.runtime.host_view's list, as
#   every jail sees them), the folders the plan names (read-only or read-write; what is read-only is
#   made so in a namespace above this one, where nothing in here can undo it: _cover), fresh /proc,
#   /dev, /tmp and /run, and the cgroup tree read-only (or, where its cgroup is this account's
#   to divide, a cgroup namespace of its own rooted there, that tree writable: the daemon's
#   containers' cgroups); then it brings up the loopback, serves
#   the run's one way out (a Unix socket bound in) on a port of that network namespace (nothing
#   else is reachable from it), serves that namespace's loopback ports (where its containers'
#   ports are published, as on a Docker host's 127.0.0.1) on a Unix socket of its own for the
#   run's jail ("ports"), and runs the daemon as its child, as PID 1 reaping what it leaves.
# Used by: harness.runtime.podman_engine. Standard library only; run as
#   ``python3 -I podman_sandbox.py PLAN.json`` where the plan is {"root": an empty folder for the
#   new root, "ro": [paths], "rw": [paths], "at"/"at_ro": [[path, path inside]...] (read-write,
#   read-only), "system": [[op, a, b]...] (host_view's bwrap
#   arguments: ro-bind, symlink, tmpfs, remount-ro), "env": {}, "chdir": path, "argv": [...],
#   "proxy": {"port": int, "socket": path, "inside": path, "address": the way out's address
#   given to this namespace's loopback too, "also": [more ports it is served on]} or null,
#   "dirs": [folders made in the new root, this account's only], "cgroups": {"conf": a
#   containers.conf given to Podman (CONTAINERS_CONF_OVERRIDE) when its cgroup was divided} or
#   absent, "libpod_db": {"path": Podman's
#   database in the image store, "TmpDir": path, "RunRoot": path} or absent: the places that
#   database is made to name before the daemon starts, "ports": a Unix socket path (in a
#   folder the plan binds) or absent: each connection to it names a port ("PORT\n") and is
#   joined to 127.0.0.1:PORT of this namespace, "lifeline": true when standard input is a pipe
#   its starter holds: the sandbox ends when that is closed, also by its starter's being killed,
#   "covers": [[op, path, place, path in it]...] or absent: what the run's own jail has over parts of
#   those places (op "tmpfs", "remount-ro", or "bind" or "ro-bind" of ``path``), "same": {path: its
#   "device:inode"} or absent: the files and folders that were checked, no other being bound}.

import contextlib
import ctypes
import ctypes.util
import fcntl
import json
import os
import select
import signal
import socket
import stat
import struct
import sys
import threading
import time

_libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
_libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong,
                        ctypes.c_char_p]
_libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_REMOUNT, MS_BIND, MS_REC, MS_PRIVATE = 32, 4096, 16384, 1 << 18
MNT_DETACH = 2
SYS_PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}.get(os.uname().machine, 155)
PR_SET_PDEATHSIG = 1
# How long the daemon has to stop by itself, in seconds, once what started it is gone.
END_S = 15
CLONE_NEWCGROUP = getattr(os, "CLONE_NEWCGROUP", 0x02000000)


def _mount(src, dst, fstype, flags, data=None) -> None:
    def b(v):
        return None if v is None else str(v).encode()

    if _libc.mount(b(src), b(dst), b(fstype), flags, b(data)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"mount {src} on {dst}: {os.strerror(e)}")


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


# Makes ``path`` (a folder, or a file when ``like`` is a file) in the new root.
def _place(root: str, path: str, like: str) -> str:
    dst = root + path
    if os.path.isdir(like):
        os.makedirs(dst, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.exists(dst):
            open(dst, "a", encoding="utf-8").close()
    return dst


# Returns: The flags a read-only remount of ``path``'s mount keeps (in a user namespace the
#   flags its mount has are locked: nosuid, nodev, noexec and its access-time setting).
def _kept(path: str) -> int:
    st = os.statvfs(path).f_flag
    return (st & (MS_NOSUID | MS_NODEV | MS_NOEXEC | 1024 | 2048)) | (
        (1 << 21) if st & 4096 else 0)


# Raises OSError unless ``at`` is the file or folder that ``same`` (the plan's) says ``path`` was as it was
#   checked: a program of another jail may have put a link to one of the person's in its place.
def _is_same(same: dict, path: str, at) -> None:
    st = os.stat(at)
    if path in same and same[path] != f"{st.st_dev}:{st.st_ino}":
        raise OSError(f"{path} was changed while the sandbox was made")


def _bind(root: str, src: str, dst_path: str, ro: bool, same: dict | None = None) -> None:
    if not os.path.lexists(src):
        return
    dst = _place(root, dst_path, src)
    _mount(src, dst, None, MS_BIND | MS_REC)
    _is_same(same or {}, src, dst)
    if ro:
        _mount(None, dst, None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | _kept(dst))


# Returns: ``rel`` in folder ``top`` as "/proc/self/fd/N", reached through no link; made when it is not there, a
#   file when ``like`` is one. The descriptor stays open.
# Errors: OSError.
def _inside(top: str, rel: str, like: str) -> str:
    fd = os.open(top, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    names = rel.split("/")
    for name in names:
        for _ in range(2):
            try:
                at = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                break
            except FileNotFoundError:
                if name is names[-1] and os.path.isfile(like):
                    os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd))
                else:
                    os.mkdir(name, dir_fd=fd)
        if stat.S_ISLNK(os.fstat(at).st_mode):
            raise OSError(f"{top}/{rel} is reached through a link")
        os.close(fd)
        fd = at
    return f"/proc/self/fd/{fd}"


# Returns: Whether ``p`` is inside one of ``places``.
def _in(p: str, places) -> bool:
    return any(p.startswith(x.rstrip("/") + "/") for x in places)


# Makes every place the plan binds read-only so, and puts the plan's covers over the others, as the run's own
#   jail has them: what that must not see, or change, no container it starts sees or changes. In a user and
#   mount namespace of their own above the daemon's: the kernel then lets nothing there, whatever its powers,
#   make one writable, take one off or bind a place without them. (In the daemon's own, where its containers'
#   runtime has every power over mounts, a container given a read-only place could write in it: one only has
#   to leave out ":ro".)
# Errors: OSError.
def _cover(plan: dict) -> None:
    uid, gid, same = os.getuid(), os.getgid(), plan.get("same") or {}
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"{uid} {uid} 1")
    _write("/proc/self/gid_map", f"{gid} {gid} 1")
    _mount(None, "/", None, MS_REC | MS_PRIVATE)
    rw = [*plan["rw"], *(src for src, _dst in plan.get("at") or ())]
    ro = [*plan["ro"], *(src for src, _dst in plan.get("at_ro") or ()), *(plan.get("cdi") or ()),
          # (Not the kernel's own files: a container with every power mounts them anew, which it may only where
          # they are not locked here. None of them is this account's.)
          *(a for op, a, _b in plan["system"] if op == "ro-bind" and not _in(a + "/", ("/sys", "/proc", "/dev")))]
    # (One in a writable place is as its jail has it there: the covers'.)
    ro = [p for p in dict.fromkeys(ro) if os.path.lexists(p) and p not in rw and not _in(p, rw)]
    for p in rw:
        if _in(p, ro) and os.path.lexists(p):
            _mount(p, p, None, MS_BIND | MS_REC)
    for p in ro:
        _mount(p, p, None, MS_BIND | MS_REC)
        _is_same(same, p, p)
        _mount(None, p, None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | _kept(p))
    for op, src, top, rel in plan.get("covers") or ():
        _is_same(same, top, top)
        at = _inside(top, rel, src)
        if op == "tmpfs":
            _mount("tmpfs", at, "tmpfs", MS_NOSUID | MS_NODEV, "mode=0755")
        elif op != "remount-ro":
            _mount(at if src == f"{top}/{rel}" else src, at, None, MS_BIND | MS_REC)
            at = _inside(top, rel, src)
            _is_same(same, src, at)
        if op in ("ro-bind", "remount-ro"):
            _mount(None, at, None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | _kept(at))


def _build_root(plan: dict) -> None:
    same = plan.get("same") or {}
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
    if plan.get("cgroup_tree"):
        # Its own cgroup tree (its cgroup namespace's: the cgroup it was given), writable, over
        # the computer's (on a tmpfs first: the kernel refuses a cgroup2 mount straight over
        # one of the same file system).
        cg = root + "/sys/fs/cgroup"
        _mount("tmpfs", cg, "tmpfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, "mode=0755")
        _mount("cgroup2", cg, "cgroup2", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    for d in plan.get("devices") or ():
        # The GPU's device nodes (an entry that takes the GPU), as they are.
        if os.path.exists(d):
            _bind(root, d, d, ro=False)
    for d in plan.get("cdi") or ():
        _bind(root, d, d, ro=True)
    named = [*plan["ro"], *plan["rw"]]
    over = [(src, dst) for src, dst in plan.get("at") or ()
            if any(p.startswith(dst + "/") for p in named)]
    for src, dst in over:
        # The daemon's own /var/tmp, for a run kept in a folder under it: before the run's places,
        # which it would cover.
        _bind(root, src, dst, ro=False)
    for p in plan["ro"]:
        _bind(root, p, p, ro=True, same=same)
    for p in plan["rw"]:
        _bind(root, p, p, ro=False, same=same)
    for src, dst in plan.get("at") or ():
        if (src, dst) in over:
            continue
        # A folder of the plan's at another path (the daemon's own /var/tmp, on disk; on a
        # machine, its copy of a place of the run, at the path the run names it by).
        _bind(root, src, dst, ro=False)
    for src, dst in plan.get("at_ro") or ():
        _bind(root, src, dst, ro=True)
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


# Gives this network namespace's loopback the address ``address`` too (IPv4, /32), so a
# container sharing the namespace (--network host) reaches the way out where every container is
# told it is (podman_engine.WAY_OUT_ADDRESS).
def _loopback_address(address: str) -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        def ifr(addr: str) -> bytes:
            sin = struct.pack("HH4s8s", socket.AF_INET, 0, socket.inet_aton(addr), b"\0" * 8)
            return struct.pack("16s16s", b"lo:1", sin)
        fcntl.ioctl(s, 0x8916, ifr(address))           # SIOCSIFADDR
        fcntl.ioctl(s, 0x891C, ifr("255.255.255.255"))  # SIOCSIFNETMASK
        flags = struct.unpack("16sH14s", fcntl.ioctl(
            s, 0x8913, struct.pack("16sH14s", b"lo:1", 0, b"\0" * 14)))[1]
        fcntl.ioctl(s, 0x8914, struct.pack("16sH14s", b"lo:1", flags | 0x1, b"\0" * 14))
    finally:
        s.close()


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


# Serves this namespace's loopback ports on Unix socket ``path``: each connection's first line
# is a port number, and the connection is joined to 127.0.0.1 at that port (closed when it is
# not a port or nothing listens there). Only loopback: what the daemon publishes its containers'
# ports on (rootlessport), and the way out, which the run's jail has already.
def _serve_ports(path: str) -> None:
    if os.path.lexists(path):
        os.unlink(path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    os.chmod(path, 0o600)
    # (As harness.runtime.sock_compat.no_files, which says why. 83: SO_PASSRIGHTS.)
    with contextlib.suppress(OSError):
        srv.setsockopt(socket.SOL_SOCKET, 83, 0)
    srv.listen(128)

    def one(conn: socket.socket) -> None:
        head = b""
        try:
            conn.settimeout(10)
            while b"\n" not in head and len(head) < 16:
                got = conn.recv(16 - len(head))
                if not got:
                    break
                head += got
            line, _, rest = head.partition(b"\n")
            port = int(line) if line.strip().isdigit() else 0
            if not 0 < port < 65536:
                raise OSError("not a port")
            # A numeric address, connected to directly: socket.create_connection's getaddrinfo
            # encodes the host with the "idna" codec, imported on first use, and this sandbox's
            # root may not hold the interpreter's standard library (a machine's agent's Python
            # outside the system places): its LookupError ended the handler, leaving the
            # connection open and unanswered.
            up = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                up.settimeout(10)
                up.connect(("127.0.0.1", port))
            except OSError:
                up.close()
                raise
            conn.settimeout(None)
            up.settimeout(None)
            if rest:
                up.sendall(rest)
        except Exception:  # noqa: BLE001 - any failure closes the connection, never leaves it
            conn.close()
            return
        threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()
        _pipe(conn, up)

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()


def _inner(plan: dict) -> int:
    _libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    _build_root(plan)
    for d in plan.get("dirs") or ():
        # Folders the daemon needs in its fresh /run (its XDG_RUNTIME_DIR), its own only.
        os.makedirs(d, mode=0o700, exist_ok=True)
    _settle_db(plan.get("libpod_db"))
    _loopback_up()
    if plan.get("proxy"):
        proxy = plan["proxy"]
        if proxy.get("address"):
            _loopback_address(str(proxy["address"]))
        # Its own port, and the ports a run's programs reach it at in their jail (a container
        # on --network host shares this namespace: the same address, the same way out).
        for port in dict.fromkeys((int(proxy["port"]), *map(int, proxy.get("also") or ()))):
            _serve(port, proxy["inside"])
    if plan.get("ports"):
        _serve_ports(str(plan["ports"]))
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


# Makes Podman's database at ``db["path"]`` (an image store kept between runs) name
# ``db["TmpDir"]`` and ``db["RunRoot"]`` as its state's places. Podman records them when it makes
# the database and then uses what it recorded over its settings (libpod mergeDBConfig), so a
# store an earlier daemon recorded other places in (a run's work folder, gone since, and too long
# for the sockets made under it) would otherwise keep them. Its containers, images and volumes
# are kept; nothing else is changed. No database yet, or no sqlite3 here: nothing to do. Only in the
# daemon's own sandbox: a run's containers can write the store, and SQLite, opening a database whose
# writer was cut off, removes the file its journal names, wherever that is.
def _settle_db(db) -> None:
    if not db or not os.path.isfile(str(db.get("path") or "")):
        return
    try:
        import sqlite3
    except ImportError:
        return
    con = sqlite3.connect(db["path"], timeout=30)
    try:
        con.execute("UPDATE DBConfig SET TmpDir = ?, RunRoot = ? "
                    "WHERE TmpDir != ? OR RunRoot != ?",
                    (db["TmpDir"], db["RunRoot"], db["TmpDir"], db["RunRoot"]))
        con.commit()
    except sqlite3.Error:
        pass
    finally:
        con.close()


# Returns: This process's cgroup folder (cgroup v2) when it is this account's to divide (a
#   systemd scope with Delegate=yes: harness.runtime.podman_engine), else "".
def _own_cgroup() -> str:
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as fh:
            line = next((x for x in fh.read().splitlines() if x.startswith("0::")), "")
    except OSError:
        return ""
    path = "/sys/fs/cgroup" + line[3:].rstrip("/")
    if not line or not os.path.isfile(path + "/cgroup.controllers"):
        return ""
    if not all(os.access(path + f, os.W_OK)
               for f in ("", "/cgroup.procs", "/cgroup.subtree_control")):
        return ""
    # Only a cgroup this process is alone in (its own scope): one it shares (a session's, its
    # caller's) is not its to divide.
    try:
        with open(path + "/cgroup.procs", encoding="utf-8") as fh:
            if fh.read().split() != [str(os.getpid())]:
                return ""
    except OSError:
        return ""
    return path


# Divides cgroup folder ``path`` (this process's alone, delegated) for the daemon: this process
# moved to a leaf of it (LEAF), and each controller it has given to its children, so the daemon
# can make a cgroup of its own for each container under it (cgroup v2 lets a cgroup with
# processes of its own give its children none).
LEAF = "haskap-daemon"


def _split_cgroup(path: str) -> None:
    os.makedirs(path + "/" + LEAF, exist_ok=True)
    _write(path + "/" + LEAF + "/cgroup.procs", str(os.getpid()))
    with open(path + "/cgroup.controllers", encoding="utf-8") as fh:
        have = fh.read().split()
    if have:
        _write(path + "/cgroup.subtree_control", " ".join("+" + c for c in have))


# Waits for the sandbox's PID 1 (``pid``), ending it when what started this ends without a word
# (plan "lifeline": standard input is a pipe only that holds, so its end is read here however it
# ended): asked first, then killed with everything in the sandbox. Not the kernel's parent-death
# signal, which is sent when the one thread that started this ends, while its Haskap goes on.
# Returns: Its exit status.
def _with_starter(pid: int) -> int:
    asked = 0.0
    while True:
        got, status = os.waitpid(pid, os.WNOHANG)
        if got:
            return os.waitstatus_to_exitcode(status)
        if asked:
            if time.monotonic() - asked > END_S:
                os.kill(pid, signal.SIGKILL)
            time.sleep(0.1)
        elif select.select([0], [], [], 0.5)[0] and not os.read(0, 1):
            os.kill(pid, signal.SIGTERM)
            asked = time.monotonic()


def main(argv: list[str]) -> int:
    with open(argv[0], encoding="utf-8") as fh:
        plan = json.load(fh)
    if plan.get("libpod_db"):
        # (Read now: the sandbox may not hold the interpreter's standard library.)
        try:
            import sqlite3  # noqa: F401
        except ImportError:
            pass
    try:
        _cover(plan)
    except OSError as exc:
        print(f"the container daemon's sandbox could not be made: {exc}", file=sys.stderr)
        return 125
    uid, gid = os.getuid(), os.getgid()
    # Its cgroup, where it is this account's to divide (plan "cgroups"): a cgroup namespace of
    # its own rooted there, so the daemon sees that cgroup as the whole tree and gives each
    # container a cgroup of its own in it, as a Docker host does (kind's nodes need theirs).
    # Elsewhere its containers share the daemon's (Podman's cgroups off).
    cgroup = _own_cgroup() if plan.get("cgroups") else ""
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS | os.CLONE_NEWNET | os.CLONE_NEWIPC
               | os.CLONE_NEWUTS | os.CLONE_NEWPID | (CLONE_NEWCGROUP if cgroup else 0))
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"0 {uid} 1")
    _write("/proc/self/gid_map", f"0 {gid} 1")
    if cgroup:
        try:
            _split_cgroup(cgroup)
            plan["cgroup_tree"] = True
            plan["env"] = {**plan["env"], "CONTAINERS_CONF_OVERRIDE": plan["cgroups"]["conf"]}
        except OSError as exc:
            print(f"the container daemon's cgroup could not be divided ({exc}); its containers "
                  "share its own", file=sys.stderr)
    pid = os.fork()
    if pid == 0:
        try:
            if plan.get("lifeline"):
                nothing = os.open("/dev/null", os.O_RDONLY)
                os.dup2(nothing, 0)
                os.close(nothing)
            os._exit(_inner(plan))
        except BaseException as exc:  # noqa: BLE001 - said, then the sandbox ends
            print(f"the container daemon's sandbox could not be made: {exc}", file=sys.stderr)
            os._exit(125)
    signal.signal(signal.SIGTERM, lambda *_: os.kill(pid, signal.SIGTERM))
    if plan.get("lifeline"):
        return _with_starter(pid)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
