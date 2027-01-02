# harness/entries/remote_agent.py
# Purpose: The machine's side of running a catalog entry there (harness.entries.remote):
#   reports what the machine has for an entry's jail, keeps the pinned trees shipped from
#   home (each checked against the sha256 and tree digest home sent, before it is used and
#   again on every run), starts the jail home built with the machine's own system places
#   in it, passes pause, resume and stop to the jail's whole process tree, and packs what
#   the run wrote for home to take back.
# Used by: harness.entries.remote, which runs this file's text over SSH with the machine's
#   python3 (``python3 -I -c SOURCE COMMAND ...``); harness.entries.remote also imports
#   tree_digest (the same code computes a tree's digest at both ends). tests/entries.
#
# Standard library only, and nothing of Haskap is imported at the top: on the machine the
# only Haskap code is what home shipped in the run's kit (host_view, gpu, execve_guard),
# found through the kit folder named in a run's request.
#
# Commands (argv after the source):
#   probe ROOT              one JSON object: platform, python, bwrap, kernel features, home
#   have DIGEST PATH        exit 0 when the tree at PATH has digest DIGEST, 3 when missing,
#                           4 when it differs
#   unpack SHA DIGEST DEST  a tar on standard input: its sha256 must be SHA, its tree DIGEST,
#                           then it becomes DEST (a fresh folder, renamed into place)
#   run                     one JSON request line on standard input, then control lines
#                           ("pause", "resume", "stop"); JSON events on standard output.
#                           End of standard input (the connection gone) stops the jail.
#                           A request may name a display (its X server's jail, started
#                           first and stopped after), a container daemon (Podman in its own
#                           sandbox, as home's harness.runtime.podman_engine starts it, started
#                           first and stopped after), a container engine (Haskap's, from the
#                           kit, its pinned images pulled first through the pull gate home),
#                           a service stack (its steps, then its MCP gate; its end jobs run
#                           after the jail, before it is torn down) and a limit (memory and processes: the
#                           jail runs in a systemd user scope held to them, as at home).
#                           Bubblewrap starts with the request's "env" (home's START_ENV);
#                           the program's own ("program_env") is written to a pipe the jail
#                           inherits as "env_fd" (harness.runtime.env_exec), never in a start
#                           environment. A "login" shell (Haskap's own) is named in
#                           a passwd written here for this machine's user, bound over the
#                           jail's /etc/passwd. Its "own_programs" (the person's own
#                           programs' folders on this machine) are checked as home checks them
#                           and bound read-only at their paths. Its "emulate" pairs (machine, a shipped
#                           emulator) are registered in a binfmt_misc of the jail's own user
#                           namespace first (harness.runtime.binfmt_jail, from the kit), for
#                           another machine's programs. Its "started" event says which protections
#                           keep the grant from its commands (this kernel's Landlock ABI).
#   pack PATH...            a tar of each PATH (as "0", "1", ...) on standard output
#   packto DEST PATH...     the same tar written to the file DEST (for Incus's file pull),
#                           and one JSON line: its sha256 and each regular file's sha256 by
#                           its name in the tar (the fingerprints home checks after the pull)
#   clean PATH              removes a run's folder; exit 3, and all stays, while the run goes on there
#   strip PATH N...         removes a run's folder whose run is over but was not fetched, all but those of its places N that
#                           are not as they were when it began; one JSON object: "stay", these places, or "goes_on" (or
#                           nobody can tell) and nothing is removed
#   old-logins ROOT         removes the registry logins versions before kept in folders of runs that never ended well

import contextlib
import hashlib
import json
import os
import platform
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

# Folders never shipped nor digested: Python's byte-code caches (made again as needed; the
# jail reads its trees read-only, so none are written there).
SKIP = frozenset({b"__pycache__"})
STOP_GRACE = 10.0
# How long the run waits for the tunnelled sockets to appear on this machine.
SOCKET_WAIT = 15.0
# How long the run waits for its display's X server to answer.
DISPLAY_WAIT = 20.0
# What systemd-run needs to reach this user's manager; given to it alone, never the jail.
BUS_VARS = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
SYSTEM_XVFB = "/usr/bin/Xvfb"


# Returns: The sha256 of one regular file's contents.
def _file_sha(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Returns: The digest of the tree at ``path`` (a folder, or one file): every folder, file
#   (its contents and whether it is executable) and link (its target) by its relative name,
#   in byte order, __pycache__ and anything that is not a folder, file or link left out
#   (as home's archive leaves them out). The same at home and on the machine.
# Errors: OSError.
def tree_digest(path) -> str:
    h = hashlib.sha256()
    top = os.fsencode(path)

    def one(rel: bytes, full: bytes) -> None:
        st = os.lstat(full)
        if stat.S_ISLNK(st.st_mode):
            h.update(b"L\0" + rel + b"\0" + os.fsencode(os.readlink(full)) + b"\0")
        elif stat.S_ISDIR(st.st_mode):
            h.update(b"D\0" + rel + b"\0")
        elif stat.S_ISREG(st.st_mode):
            x = b"x" if st.st_mode & 0o111 else b"-"
            h.update(b"F\0" + rel + b"\0" + x + _file_sha(full).encode() + b"\0")
        # Anything else (a socket, a pipe, a device) is neither digested nor shipped.

    one(b".", top)
    if os.path.isdir(top) and not os.path.islink(top):
        for d, dirs, files in os.walk(top):
            dirs[:] = sorted(n for n in dirs if n not in SKIP)
            base = os.path.relpath(d, top)
            for name in sorted(dirs + files):
                rel = os.path.normpath(os.path.join(os.fsencode(base), name))
                one(rel, os.path.join(d, name))
    return h.hexdigest()


# Returns: This machine's platform as a release names it (harness.entries.install
#   .platform_key): "linux-x64", ...
def _platform() -> str:
    arch = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(arch, arch)
    return f"{platform.system().lower()}-{arch}"


# Returns: Whether the kernel offers seccomp user notification (the exec check needs it).
def _notify() -> bool:
    try:
        import ctypes

        nr = {"x86_64": 317, "aarch64": 277}.get(os.uname().machine)
        if nr is None:
            return False
        action = ctypes.c_uint32(0x7FC00000)
        return ctypes.CDLL(None, use_errno=True).syscall(
            ctypes.c_long(nr), 2, 0, ctypes.byref(action)) == 0
    except (OSError, AttributeError):
        return False


# Returns: This user's systemd manager's variables (the runtime folder found by uid when the
#   session has none).
def _bus_env() -> dict:
    out = {k: os.environ[k] for k in BUS_VARS if os.environ.get(k)}
    out.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return out


# Returns: systemd-run's option that leaves ``$`` in the command as it is, where it has one (as
#   harness.runtime.memory_limit.literal at home).
def _literal() -> tuple:
    global _LITERAL
    if _LITERAL is None:
        try:
            said = subprocess.run([shutil.which("systemd-run") or "systemd-run", "--help"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
                                  env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}).stdout
        except (OSError, subprocess.TimeoutExpired):
            said = ""
        _LITERAL = ("--expand-environment=no",) if "--expand-environment" in said else ()
    return _LITERAL


_LITERAL = None


# Returns: The command prefix that runs what follows in a systemd user scope ``unit`` held
#   to ``memory_mb`` and no swap (and ``tasks_max`` processes and threads when given), the
#   manager's variables removed again before the jail starts (as harness.runtime
#   .memory_limit.argv at home).
def _scope_argv(memory_mb: int, unit: str, tasks_max: int = 0, delegate: bool = False) -> list:
    tasks = ["-p", f"TasksMax={int(tasks_max)}"] if tasks_max else []
    # (Delegated: the container daemon divides its scope into a cgroup per container.)
    given = ["-p", "Delegate=yes"] if delegate else []
    return [shutil.which("systemd-run") or "systemd-run", "--user", "--scope", "--quiet",
            *_literal(), f"--unit={unit}", "-p", f"MemoryMax={int(memory_mb)}M", "-p", "MemorySwapMax=0",
            *tasks, *given, "--", "/usr/bin/env", *(x for k in BUS_VARS for x in ("-u", k))]


# Returns: (whether a memory limit can be set here, why not): a real scope of 64 MB.
def _scope_works() -> tuple:
    if not shutil.which("systemd-run") or not shutil.which("systemctl"):
        return False, "systemd-run and systemctl are not installed"
    try:
        p = subprocess.run([*_scope_argv(64, f"haskap-probe-{os.getpid()}"), "/bin/true"],
                           capture_output=True, timeout=30, check=False,
                           env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", **_bus_env()})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [
            f"exit {p.returncode}"]
        return False, err[0][:300]
    return True, ""


# Returns: (whether a user namespace here can mount a binfmt_misc of its own, why not): Linux
#   6.7 and later ("sandboxed" binfmt_misc), what harness.runtime.binfmt_jail needs to run
#   another machine's programs in a jail. Tried in a child process, nothing registered.
def _binfmt() -> tuple:
    if not os.path.isdir("/proc/sys/fs/binfmt_misc"):
        return False, "it has no /proc/sys/fs/binfmt_misc"
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        why = ""
        try:
            import ctypes

            uid, gid = os.getuid(), os.getgid()
            os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
            for name, text in (("setgroups", "deny"), ("uid_map", f"0 {uid} 1"),
                               ("gid_map", f"0 {gid} 1")):
                with open(f"/proc/self/{name}", "w", encoding="utf-8") as f:
                    f.write(text)
            libc = ctypes.CDLL(None, use_errno=True)
            libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
                                   ctypes.c_ulong, ctypes.c_void_p]
            if libc.mount(b"binfmt_misc", b"/proc/sys/fs/binfmt_misc", b"binfmt_misc",
                          2 | 4 | 8, None) != 0:
                why = os.strerror(ctypes.get_errno())
        except Exception as exc:  # noqa: BLE001 - said, then the child ends
            why = str(exc) or type(exc).__name__
        os.write(w, why.encode("utf-8", "replace")[:300])
        os._exit(0)
    os.close(w)
    chunks = []
    while True:
        got = os.read(r, 4096)
        if not got:
            break
        chunks.append(got)
    os.close(r)
    os.waitpid(pid, 0)
    why = b"".join(chunks).decode("utf-8", "replace")
    return not why, why


# Prints what this machine has for an entry's jail, as JSON.
# Returns: The machine's own container daemon socket this user can reach (a real Docker, for an
#   entry whose appliance needs each container its own user, sandbox.needs "machine-appliance"),
#   or "" when there is none this user may use. From DOCKER_HOST (a unix:// socket) or the usual
#   /run/docker.sock, when docker is on PATH and the socket is readable and writable here.
def _docker_socket() -> str:
    if not shutil.which("docker"):
        return ""
    host = os.environ.get("DOCKER_HOST", "")
    sock = host[len("unix://"):] if host.startswith("unix://") else ""
    for cand in ([sock] if sock else ["/run/docker.sock", "/var/run/docker.sock"]):
        if cand and os.access(cand, os.R_OK | os.W_OK):
            return os.path.realpath(cand)
    return ""


def probe(root: str) -> int:
    bwrap = shutil.which("bwrap") or ""
    works, why = False, "bubblewrap (bwrap) is not installed"
    if bwrap:
        try:
            p = subprocess.run([bwrap, "--die-with-parent", "--unshare-pid", "--unshare-ipc",
                                "--unshare-uts", "--unshare-net", "--ro-bind", "/", "/",
                                "--proc", "/proc", "--dev", "/dev", "true"],
                               capture_output=True, timeout=20, check=False,
                               env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"})
            works = p.returncode == 0
            why = "" if works else ("bubblewrap cannot start a sandbox here: "
                                    + p.stderr.decode("utf-8", "replace").strip()[:300])
        except (OSError, subprocess.TimeoutExpired) as exc:
            why = f"bubblewrap could not run: {exc}"
    home = os.path.expanduser("~")
    root = os.path.expanduser(root) if root else os.path.join(home, ".cache", "haskap-remote")
    scope, scope_why = _scope_works()
    binfmt, binfmt_why = _binfmt()
    print(json.dumps({
        "platform": _platform(), "python": list(sys.version_info[:2]),
        "python_path": sys.executable, "system_python": os.access("/usr/bin/python3", os.X_OK),
        "tar_filter": hasattr(tarfile, "data_filter"), "bwrap": bwrap, "bwrap_works": works,
        "bwrap_problem": why, "notify": _notify(), "home": home, "root": root,
        # (None on a computer without them, Windows: its probe says no bwrap, and Haskap
        # refuses it with that.)
        "uid": getattr(os, "getuid", lambda: None)(),
        "gid": getattr(os, "getgid", lambda: None)(), "scope": scope, "scope_problem": scope_why,
        "xvfb": os.access(SYSTEM_XVFB, os.X_OK), "binfmt": binfmt,
        "binfmt_problem": binfmt_why, "docker": _docker_socket()}))
    return 0


# Checks the tree at ``path`` against ``digest``.
def have(digest: str, path: str) -> int:
    if not os.path.lexists(path):
        return 3
    try:
        return 0 if tree_digest(path) == digest else 4
    except OSError:
        return 4


# Takes a tar from standard input, checks its sha256 and its tree's digest, and puts it at
# ``dest`` (replacing a tree there that no longer matches).
def unpack(sha: str, digest: str, dest: str) -> int:
    parent = os.path.dirname(dest)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    part = f"{dest}.part-{os.getpid()}"
    h = hashlib.sha256()
    try:
        with open(part + ".tar", "wb") as fh:
            for chunk in iter(lambda: sys.stdin.buffer.read(1 << 20), b""):
                h.update(chunk)
                fh.write(chunk)
        if h.hexdigest() != sha:
            print("the shipped archive's sha256 does not match what home sent", file=sys.stderr)
            return 5
        with tarfile.open(part + ".tar", "r:") as tar:
            tar.extractall(part, filter="tar")
        got = os.path.join(part, "t")
        if tree_digest(got) != digest:
            print("the unpacked tree's digest does not match what home sent", file=sys.stderr)
            return 6
        if os.path.lexists(dest):
            _remove(dest)
        os.rename(got, dest)
        return 0
    finally:
        _remove(part)
        _remove(part + ".tar")


# Removes ``path`` (a folder or a file), whatever its modes; what cannot be removed stays. The entry may have put folders in
#   one another for ever: each one's own folders are moved up to ``path``, so no more than one is ever gone into
#   (shutil.rmtree keeps the whole path of each, which took gigabytes; harness.runtime.file_lock is not here).
def _remove(path: str) -> None:
    if not os.path.isdir(path) or os.path.islink(path):
        if os.path.lexists(path):
            os.unlink(path)
        return
    top, moved, mark = _own_folder(path), 0, f".{os.urandom(8).hex()}-"
    try:
        left = os.listdir(top)
        while left:
            name = left.pop()
            with contextlib.suppress(OSError):
                if not _is_folder(name, top):
                    os.unlink(name, dir_fd=top)
                    continue
                inner = _own_folder(name, top)
                try:
                    for below in os.listdir(inner):
                        with contextlib.suppress(OSError):
                            if not _is_folder(below, inner):
                                os.unlink(below, dir_fd=inner)
                                continue
                            # (A folder is only moved by who may write in it.)
                            os.close(_own_folder(below, inner))
                            moved += 1
                            os.rename(below, f"{mark}{moved}", src_dir_fd=inner, dst_dir_fd=top)
                            left.append(f"{mark}{moved}")
                finally:
                    os.close(inner)
                os.rmdir(name, dir_fd=top)
    finally:
        os.close(top)
    with contextlib.suppress(OSError):
        os.rmdir(path)


# Returns: Whether ``name`` in the folder open as ``at`` is a folder, not a link to one.
def _is_folder(name: str, at: int) -> bool:
    return stat.S_ISDIR(os.stat(name, dir_fd=at, follow_symlinks=False).st_mode)


# Returns: The folder ``name`` (in the one open as ``at``), open, its mode 0700 first, which an entry may have taken
#   from it; never through a link. Errors: OSError.
def _own_folder(name: str, at: int | None = None) -> int:
    held = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=at)
    try:
        os.chmod(f"/proc/self/fd/{held}", 0o700)
        return os.open(f"/proc/self/fd/{held}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    finally:
        os.close(held)


# Writes a tar of each path (named "0", "1", ...) to standard output; a path that does not
# exist is left out.
def pack(paths: list[str]) -> int:
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for i, p in enumerate(paths):
            if os.path.lexists(p):
                tar.add(p, arcname=str(i))
    sys.stdout.buffer.flush()
    return 0


# Writes the tar ``pack`` writes to the file ``dest`` (0600) and prints its fingerprints: the
# archive's sha256 and each regular file's, by its name in the tar.
def packto(dest: str, paths: list[str]) -> int:
    files = {}
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh, tarfile.open(fileobj=fh, mode="w") as tar:
        for i, p in enumerate(paths):
            if not os.path.lexists(p):
                continue
            tar.add(p, arcname=str(i))
            if os.path.isfile(p) and not os.path.islink(p):
                files[str(i)] = _file_sha(p)
                continue
            for d, dirs, names in os.walk(p):
                dirs.sort()
                for n in names:
                    full = os.path.join(d, n)
                    if os.path.isfile(full) and not os.path.islink(full):
                        rel = os.path.relpath(full, p)
                        files[f"{i}/{rel}"] = _file_sha(full)
    print(json.dumps({"sha256": _file_sha(dest), "files": files}))
    return 0


# The pids of ``root`` and every process below it (from /proc).
def _tree(root: int) -> list:
    kids: dict = {}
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


def _signal_tree(root: int, sig: int) -> None:
    # The exec check's Rust supervisor, when it is the root, is left out (but of a kill), as
    # at home (harness.entries.broker._signal_tree); a kit has only the Python one today.
    keep = 0
    if sig != signal.SIGKILL:
        try:
            if os.path.basename(os.readlink(f"/proc/{root}/exe")).startswith("haskap-exec-guard"):
                keep = root
        except OSError:
            pass
    for pid in _tree(root):
        if pid == keep:
            continue
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


# Ends ``proc`` and everything below it: continue, terminate, then kill after the grace.
def _end(proc) -> None:
    if proc.poll() is not None:
        return
    _signal_tree(proc.pid, signal.SIGCONT)
    _signal_tree(proc.pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_GRACE
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    if proc.poll() is None:
        _signal_tree(proc.pid, signal.SIGKILL)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _say(obj: dict) -> None:
    try:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()
    except OSError:
        pass


# System folders a program of the person's own is never in, nor is one of them itself (as
# harness.entries.own_programs._SYSTEM at home).
_SYSTEM = ("/", "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/proc",
           "/root", "/run", "/sbin", "/sys", "/tmp", "/usr", "/var", "/home", "/mnt", "/media",
           "/srv", "/opt", "/snap")


def _inside(a: str, b: str) -> bool:
    return a == b or a.startswith(b.rstrip("/") + "/")


# Returns: The bwrap arguments binding the person's own programs' folders on this machine
#   (``spec``: {"programs": [{"name", "path", "marks", "bin", "writes", "field"}],
#   "secret_rel": [secret places under a home]}, home's harness.entries.own_programs), each
#   checked as home checks one: an absolute plain path with no link on it, a folder, neither a
#   system folder nor a home, outside this machine's Haskap folder and every secret place under
#   its homes and holding none of them, holding the program (one of its marks); bound read-only
#   at its own path, its writes folders that are there read-write over it.
# Errors: RuntimeError, in words for the person, naming what is wrong on the machine.
def _own_programs(spec) -> list:
    if not spec:
        return []
    import glob
    import pwd

    homes = {os.path.realpath(os.path.expanduser("~"))}
    try:
        homes.add(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    except KeyError:
        pass
    guarded = [os.path.realpath(str(spec.get("root") or os.path.expanduser(
        "~/.cache/haskap-remote")))]
    guarded += [os.path.realpath(os.path.join(h, rel)) for h in homes
                for rel in spec.get("secret_rel") or ()]
    out = []
    for prog in spec.get("programs") or ():
        name, path = str(prog.get("name") or "its program"), str(prog.get("path") or "")
        if not os.path.isabs(path) or os.path.normpath(path) != path.rstrip("/"):
            raise RuntimeError(f"{name}: {path!r} is not a full plain path")
        if path in _SYSTEM or path in homes:
            raise RuntimeError(f"{name}: {path} is a system or home folder on the machine, not "
                               "the program's own")
        try:
            st = os.lstat(path)
        except OSError:
            raise RuntimeError(f"{name}: the machine has no folder {path} (install it there at "
                               "the same path as on this computer)") from None
        if stat.S_ISLNK(st.st_mode) or os.path.realpath(path) != path:
            raise RuntimeError(f"{name}: {path} leads through a link on the machine")
        if not stat.S_ISDIR(st.st_mode):
            raise RuntimeError(f"{name}: {path} is not a folder on the machine")
        for g in guarded:
            if _inside(path, g) or _inside(g, path):
                raise RuntimeError(f"{name}: {path} is or holds one of Haskap's own or private "
                                   "folders on the machine, which no run is given")
        if not any(os.path.isfile(m) for mark in prog.get("marks") or ()
                   for m in glob.glob(os.path.join(glob.escape(path), mark))):
            raise RuntimeError(f"{name}: {path} on the machine does not hold it "
                               f"({' or '.join(prog.get('marks') or ())} is not there)")
        out += ["--ro-bind", path, path]
        for rel in prog.get("writes") or ():
            d = os.path.join(path, rel)
            if os.path.isdir(d) and not os.path.islink(d) and os.path.realpath(d) == d:
                out += ["--bind", d, d]
    return out


# Returns: The jail command home built, with this machine's bwrap first and this machine's
#   system places (harness.runtime.host_view, from the kit) and GPU nodes (harness.runtime
#   .gpu) put where home's were taken out.
# Errors: RuntimeError naming what is missing here.
def _command(req: dict) -> list:
    from harness.runtime import gpu, host_view, jail_tie

    outside = host_view.outside_tools()
    if outside:
        name, where = outside[0]
        raise RuntimeError(f"{name} is installed at {where}, outside the system places a "
                           "sandbox shows on the machine")
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bubblewrap (bwrap) is not installed on the machine")
    argv = [str(a) for a in req["argv"]]
    at = int(req["view_at"])
    extra = list(host_view.runtime_args())
    mode = req.get("gpu") or "none"
    if mode != "none":
        found = gpu.devices()
        if not found.nodes and mode == "required":
            raise RuntimeError(gpu.problem(found) + " (on the machine)")
        extra += [a for group in found.mounts() for a in group]
    # Programs of the person's own (their folders on this machine), checked and bound
    # read-only at their own paths, after the jail's own places (as home binds them among the
    # jail's mounts, over what those hide).
    own = _own_programs(req.get("own_programs") or None)
    login = req.get("login") or None
    if login:
        # Its login shell (Haskap's own, checked home), named for this machine's
        # own user in a passwd of the run's own, over the one this machine's view binds.
        files = host_view.identity_files(Path(str(login["prefix"])), shell=str(login["shell"]))
        extra += ["--ro-bind", str(files["passwd"]), "/etc/passwd"]
    # The resolver hidden as this machine's own view has it (home's folders may differ): home's
    # covers are taken out of the jail's options (never its command, after "--") and this
    # machine's put back, for a jail with no network of its own or a transparent way out.
    end = argv.index("--", at)
    opts, i = [], at
    while i < end:
        if argv[i] == "--tmpfs" and i + 1 < end and argv[i + 1] in host_view.RESOLVER:
            i += 2
            continue
        opts.append(argv[i])
        i += 1
    cut = opts.index("--chdir") if "--chdir" in opts else len(opts)
    cmd = [bwrap, *argv[1:at], *extra, *opts[:cut], *own, *jail_tie.bind()]
    hide = (["--unshare-net"] if req.get("netjail") else []) + cmd
    cmd += [*host_view.resolver_hidden(hide), *opts[cut:], "--", *jail_tie.started(argv[end + 1:])]
    # The same minimal checks home made (harness.runtime.confine_check.jailed).
    opts = cmd[:cmd.index("--")]
    for flag in ("--unshare-pid", "--unshare-ipc", "--die-with-parent"):
        if flag not in opts:
            raise RuntimeError(f"its sandbox lacks {flag}")
    net = req.get("netjail")
    if net:
        # Its network made first, as home makes it (harness.platform.linux.netjail, from the kit).
        from harness.platform.linux import netjail

        for tool in (netjail.IP, netjail.NFT):
            if not os.access(tool, os.X_OK):
                raise RuntimeError(f"{tool} is not installed on the machine, so its "
                                   "jail's network cannot be made")
        cmd = ["/usr/bin/python3", "-I", netjail.__file__, str(int(net["tcp"])),
               str(int(net["dns"])), *(("--whois",) if net.get("whois") is True else ()),
               *(("--ports", ",".join(str(int(p)) for p in net["ports"]))
                 if net.get("ports") else ()),
               "--", *cmd]
    emulate = req.get("emulate") or []
    if emulate:
        # Another machine's programs through its emulators (shipped trees, checked there),
        # registered in a binfmt_misc of the jail's own user namespace before its network and
        # bubblewrap start (harness.runtime.binfmt_jail, from the kit), as home does
        # (harness.runtime.jail.emulated).
        from harness.runtime import binfmt_jail

        pairs = []
        for machine, program in emulate:
            if str(machine) not in binfmt_jail.MAGIC:
                raise RuntimeError(f"no emulation for {machine} programs")
            if not (os.path.isfile(str(program)) and os.access(str(program), os.X_OK)):
                raise RuntimeError(f"the {machine} emulator {program} is not on the machine")
            pairs.append(f"{machine}={program}")
        cmd = ["/usr/bin/python3", "-I", binfmt_jail.__file__, *pairs, "--", *cmd]
    return cmd


# Starts the X server a request's display names (its jail as home built it, with this
#   machine's system places) and waits until its socket accepts a connection.
# Returns: The X server's Popen.
# Errors: RuntimeError (nothing left running) when it exits or does not answer in time.
def _start_display(spec: dict):
    import socket

    os.makedirs(spec["dir"], mode=0o700, exist_ok=True)
    os.chmod(spec["dir"], 0o700)
    cmd = _command({"argv": spec["argv"], "view_at": spec["view_at"], "gpu": "none"})
    proc = subprocess.Popen(cmd, env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True)
    tail: list = []

    def drain() -> None:
        for line in proc.stdout:
            tail.append(line)
            del tail[:-20]

    threading.Thread(target=drain, daemon=True).start()
    deadline = time.monotonic() + DISPLAY_WAIT
    while time.monotonic() < deadline and proc.poll() is None:
        if os.path.exists(spec["socket"]):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                try:
                    s.connect(spec["socket"])
                    return proc
                except OSError:
                    pass
        time.sleep(0.05)
    _end(proc)
    said = b"".join(tail).decode("utf-8", "replace").strip()[-500:]
    raise RuntimeError("the virtual display did not start on the machine"
                       + (f": {said}" if said else ""))


# Watches one scope while its jail runs: the most it used and whether the kernel ended a
# process in it for going over its limit (as harness.runtime.memory_limit.Watch at home).
# The scope's cgroup goes as soon as its last process ends, which can be before any sample
# reads it (a step that used its memory and ended at once), so a holder is started in the scope
# beside the jail (``holding``: a shell that waits on a pipe from this agent, outside the jail,
# using next to no memory) and keeps it until ``ended`` has read it. A kernel OOM kill makes
# systemd stop the whole scope, holder included; such a scope stays as a failed unit, its result
# ("oom-kill") and memory peak kept by systemd, which ``ended`` reads, then clears
# (reset-failed), so no failed unit is left on the machine.
class _Watch:
    # How often the scope is read while it runs (s).
    INTERVAL = 0.1

    def __init__(self, unit: str, limit_mb: int) -> None:
        self.unit, self.limit_mb = unit, limit_mb
        self.peak, self.oom, self._cg = 0, False, ""
        # The holder's pipe: it reads ``hold_r`` (passed to it) until this agent closes
        # ``hold_w`` (or ends).
        self.hold_r, self.hold_w = os.pipe()

    # Returns: The command that goes between the scope's prefix and the jail's: the holder
    #   started in the background on the pipe, then the jail exec'd in place (same pid), the
    #   pipe not passed on to it.
    def holding(self) -> list:
        fd = self.hold_r
        return ["/bin/sh", "-c", f'/bin/sh -c "read x" <&{fd} & exec "$@" {fd}<&-', "sh"]

    # Closes this agent's copy of the holder's end, once the jail has started with it.
    def started(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self.hold_r)

    # Lets the holder go (its pipe closed): the scope ends once the jail has too.
    def release(self) -> None:
        for fd in (self.hold_r, self.hold_w):
            with contextlib.suppress(OSError):
                os.close(fd)

    # Returns: systemctl's output for ``args`` on this user's manager ("" when it failed).
    def _ctl(self, *args: str) -> str:
        try:
            return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
                                  env={"PATH": "/usr/bin:/bin", **_bus_env()}).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""

    # Reads the scope's figures now (nothing when it is gone or not yet made).
    def sample(self) -> None:
        if not self._cg:
            self._cg = self._ctl("show", f"{self.unit}.scope", "-p", "ControlGroup",
                                 "--value").strip()
        if not self._cg:
            return
        base = "/sys/fs/cgroup/" + self._cg.lstrip("/")
        try:
            with open(base + "/memory.peak", encoding="utf-8") as fh:
                self.peak = max(self.peak, int(fh.read().strip() or 0))
        except (OSError, ValueError):
            try:
                with open(base + "/memory.current", encoding="utf-8") as fh:
                    self.peak = max(self.peak, int(fh.read().strip() or 0))
            except (OSError, ValueError):
                pass
        try:
            with open(base + "/memory.events", encoding="utf-8") as fh:
                for line in fh:
                    k, _, v = line.partition(" ")
                    if k == "oom_kill" and int(v or 0) > 0:
                        self.oom = True
        except (OSError, ValueError):
            pass

    # Returns: After the jail ended, what to record: {"limit_mb", "peak_mb", "oom", "unit"}: the
    #   samples and a last one while the holder keeps the scope, with what systemd kept of a
    #   scope that did not end well (its result "oom-kill", its MemoryPeak), which is then
    #   cleared (reset-failed). The holder is let go.
    def ended(self) -> dict:
        self.sample()
        self.release()
        said = dict(line.partition("=")[::2] for line in self._ctl(
            "show", f"{self.unit}.scope", "-p", "Result", "-p", "MemoryPeak").splitlines())
        result = said.get("Result", "")
        if result == "oom-kill":
            self.oom = True
        if said.get("MemoryPeak", "").isdigit():
            self.peak = max(self.peak, int(said["MemoryPeak"]))
        if result and result != "success":
            self._ctl("reset-failed", f"{self.unit}.scope")
        return {"limit_mb": self.limit_mb, "peak_mb": self.peak // (1 << 20), "oom": self.oom,
                "unit": self.unit}


# Returns: The Landlock ABI this machine's kernel offers a command wrapper (the kit's
#   adapters/_shared/injail/confine.py), 0 where it offers none Haskap uses.
def _landlock() -> int:
    try:
        from adapters._shared.injail import confine

        v = confine.abi()
        return v if v >= confine.MIN_ABI else 0
    except Exception:  # noqa: BLE001 - a kit without it, or no Landlock: none
        return 0


# Writes ``env`` as JSON to descriptor ``fd`` (then closed), from a thread of its own, so an
# environment larger than the pipe holds never blocks the start.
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
            try:
                os.close(fd)
            except OSError:
                pass

    threading.Thread(target=write, daemon=True).start()


# Waits for each socket the run names (the tunnels home) to exist.
def _wait_sockets(paths: list) -> str:
    deadline = time.monotonic() + SOCKET_WAIT
    for p in paths:
        while not os.path.exists(p):
            if time.monotonic() >= deadline:
                return f"the tunnel home ({p}) did not open on the machine"
            time.sleep(0.05)
    return ""


# How long the run waits for its container daemon to answer.
DAEMON_WAIT = 60.0


# Returns: bwrap system-place arguments (host_view.runtime_args) as [op, a, b] rows for the
#   container daemon's sandbox (as harness.runtime.podman_engine._system at home).
def _daemon_system(args: list) -> list:
    out, i = [], 0
    while i < len(args):
        op = args[i].lstrip("-")
        if op in ("ro-bind", "symlink", "bind"):
            out.append(["ro-bind" if op == "bind" else op, args[i + 1], args[i + 2]])
            i += 3
        elif op in ("tmpfs", "remount-ro", "dir"):
            out.append(["tmpfs" if op == "dir" else op, args[i + 1], ""])
            i += 2
        else:
            i += 1
    return out


# Starts the container daemon a request names (its settings and sandbox as home built them;
# this machine's system places and account filled in), in a scope of its own held to its
# memory limit when the run has one here, and waits until it answers on its socket.
# Returns: Its process. Errors: RuntimeError with the end of its log.
def _start_daemon(spec: dict, kit: str, limit) -> subprocess.Popen:
    from harness.runtime import host_view

    work = Path(spec["work"])
    for d in ("config/containers", "networks", "libpod", "runroot", "home", "vartmp", "root"):
        (work / d).mkdir(parents=True, exist_ok=True)
    # The /tmp the daemon and the run's jail share.
    (work / "tmp").mkdir(mode=0o700, exist_ok=True)
    for name, text in spec["files"].items():
        (work / "config" / "containers" / name).write_text(text, encoding="utf-8")
    (work / "config" / "containers" / "crun").chmod(0o755)
    (Path(spec["storage"]) / "storage").mkdir(parents=True, exist_ok=True)
    sock = Path(spec["socket"])
    sock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    plan = dict(spec["spec"])
    plan["system"] = _daemon_system(host_view.runtime_args())
    plan["env"] = {**plan["env"], "_CONTAINERS_ROOTLESS_UID": str(os.getuid()),
                   "_CONTAINERS_ROOTLESS_GID": str(os.getgid())}
    (work / "sandbox.json").write_text(json.dumps(plan), encoding="utf-8")
    cmd = [sys.executable, "-I", os.path.join(kit, "harness", "runtime", "podman_sandbox.py"),
           str(work / "sandbox.json")]
    # Its own environment, nothing inherited (systemd-run alone is given the user's bus).
    env = {"PATH": "/usr/bin:/bin", **(_bus_env() if limit else {})}
    if limit:
        unit = f"haskap-daemon-remote-{os.getpid()}-{int(time.time() * 1000) % 100000}"
        cmd = [*_scope_argv(int(spec["memory_mb"]), unit, delegate=True), *cmd]
    log = open(work / "daemon.log", "ab")  # noqa: SIM115 - the daemon's for its life
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + DAEMON_WAIT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if sock.exists():
            try:
                import socket as socket_mod

                with socket_mod.socket(socket_mod.AF_UNIX) as s:
                    s.settimeout(5)
                    s.connect(str(sock))
                    s.sendall(b"GET /_ping HTTP/1.0\r\n\r\n")
                    if s.recv(64).startswith(b"HTTP/"):
                        return proc
            except OSError:
                pass
        time.sleep(0.2)
    _end(proc)
    tail = (work / "daemon.log").read_bytes()[-1500:].decode("utf-8", "replace")
    raise RuntimeError(f"the container daemon did not start on the machine: {tail}")


# Returns: A fetch for harness.runtime.container.pull (url, headers) -> (status, headers, body)
#   through the run's pull gate home (harness.entries.remote.PullGate) at socket ``path``.
def _pull_fetch(path: str):
    import socket as socket_mod

    def fetch(url: str, headers: dict):
        s = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
        s.settimeout(300)
        try:
            s.connect(path)
            s.sendall(json.dumps({"url": url, "headers": dict(headers)}).encode() + b"\n")
            body = s.makefile("rb")
            head = json.loads(body.readline(64 * 1024) or b"{}")
        except (OSError, ValueError):
            s.close()
            raise OSError("the pull gate home did not answer") from None
        finally:
            # The body (a file of the socket) keeps it open until it is closed.
            s.close()
        return int(head.get("status") or 502), dict(head.get("headers") or {}), body

    return fetch


# Returns: The check every container exec (or stack code call) is shown first: the run's risk
#   service through its tunnel home at ``path`` (none: every one refused, as at home).
def _risk_check(path: str):
    def check(command: str, cwd: str):
        if not path:
            return False, "no safety check is connected"
        from adapters._shared.injail import risk_client

        return risk_client.ask(command, cwd, path=path)

    return check


# Pulls each pinned image of ``spec`` (by digest, every blob checked, through the run's pull
# gate home) into its image store here, the entry's own (kept between its runs), unless it is
# there as pinned; containers must be able to run here (as harness.runtime.container.problem
# checks at home) and, with a memory limit, a scope must be settable.
# Errors: RuntimeError naming what is missing or refused.
def _images(spec: dict) -> None:
    from harness.runtime import container

    container.IMAGES_ROOT = Path(spec["store"])
    why = container.problem()
    if why:
        raise RuntimeError(f"it {why} (on the machine)")
    if int(spec.get("memory_mb") or 0) and not _scope_works()[0]:
        raise RuntimeError("a memory limit cannot be set on the machine for its containers")
    fetch = _pull_fetch(str(spec["pull"]))
    assembled = spec.get("assembled") or {}
    for ref, digest in sorted(spec["images"].items()):
        try:
            pin = container.Pin(ref=ref, digest=digest)
            if ref in assembled:
                # Assembled here from its lock (harness.runtime.deb_image, from the kit): its
                # base pulled through the pull gate home, its Debian packages those home
                # fetched and shipped (each checked again by its sha256).
                from harness.runtime import deb_image

                deb_image.assemble(pin, Path(assembled[ref]["lock"]), fetch=fetch,
                                   cache=Path(assembled[ref]["debs"]))
            else:
                container.pull(pin, fetch=fetch)
        except (container.ImageError, OSError, ValueError) as exc:
            raise RuntimeError(f"its pinned image {ref}@{digest} could not be pulled on the "
                               f"machine: {exc}") from None


# Returns: systemd-run's prefix for harness.runtime.container_engine and service_stack here
#   ((memory_mb, unit) -> argv): a user scope held to the limit, as at home.
def _scope_for(memory_mb: int, unit: str) -> list:
    return _scope_argv(int(memory_mb), unit)


# Starts the container engine a request names (harness.runtime.container_engine, from the kit,
# with its settings as home made them), its pinned images pulled first.
# Returns: The engine. Errors: RuntimeError naming what is missing or refused.
def _start_engine(spec: dict):
    _images(spec)
    from harness.runtime import container_engine

    def rows(items) -> list:
        return [(Path(s), str(t), bool(r)) for s, t, r in items]

    way = (Path(spec["way_out"]), int(spec["port"])) if spec.get("way_out") else None
    try:
        return container_engine.Engine(
            dict(spec["images"]), Path(spec["work"]), way_out=way,
            risk=_risk_check(str(spec.get("risk") or "")),
            memory_mb=int(spec.get("memory_mb") or 0), socket_path=Path(spec["socket"]),
            forwarder=Path(spec["forwarder"]) if spec.get("forwarder") else None,
            scope_argv=_scope_for, binds=rows(spec.get("binds") or ()),
            image_binds={k: rows(v) for k, v in (spec.get("image_binds") or {}).items()},
            covers=[tuple(g) for g in spec.get("covers") or ()],
            env=dict(spec.get("env") or {}), given=spec.get("given") or (),
            given_covers=[tuple(g) for g in spec.get("given_covers") or ()])
    except OSError as exc:
        raise RuntimeError(f"its container engine could not start on the machine: {exc}") \
            from None


# Pulls every image an appliance names (sandbox.needs "machine-appliance") on the machine's OWN
# container daemon (its real Docker), by digest, so each is present and content-verified before the
# entry's launcher brings them up there — the launcher runs nothing this did not pull. The daemon's
# digest pull is the check: a digest names exactly one content, so even over the machine's own
# network the daemon gets that content or fails. Nothing long-running is started here; the daemon is
# already up and the launcher (in the jail, with the daemon's socket bound) brings up and tears down
# the containers. Errors: RuntimeError naming an image that would not pull.
def _start_appliance(spec: dict) -> None:
    host = spec["docker_host"]
    env = {**os.environ, "DOCKER_HOST": "unix://" + host if not host.startswith("unix://")
           else host}
    for ref, digest in (spec.get("images") or {}).items():
        p = subprocess.run(["docker", "pull", "--quiet", f"{ref}@{digest}"],
                           capture_output=True, text=True, timeout=1800, env=env, check=False)
        if p.returncode != 0:
            raise RuntimeError(f"the machine's Docker could not pull {ref}@{digest}: "
                               + (p.stderr or p.stdout or "").strip()[:300])
    # When the appliance has egress, give its containers the run's one way out: a TCP relay on the
    # machine (reachable from the daemon's containers through the host gateway) to the way-out
    # socket (the reverse tunnel home). ARTEX's containers cannot see the launcher jail's own
    # loopback, so the model proxy and the recorded egress ride this relay. The way-out socket
    # appears only once the jail's session brings its tunnels up, so each connection connects to it
    # lazily. The listener is a daemon thread; it ends when the run's agent process does.
    if spec.get("egress") and spec.get("way_out") and spec.get("proxy_port"):
        _appliance_egress_relay(int(spec["proxy_port"]), str(spec["way_out"]))


# Relays TCP on ``listen_port`` (all interfaces, so the machine's Docker containers reach it at the
# host gateway) to the way-out Unix socket ``way_out`` (the run's one way out, tunnelled home).
# Returns: Its listening socket (closing it ends the relay: Haskap's broker on a saved machine
#   run from Windows closes it when the launch is undone, harness.entries.broker._appliance_here).
def _appliance_egress_relay(listen_port: int, way_out: str):
    import socket

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", listen_port))
    srv.listen(128)

    def pipe(a, b) -> None:
        try:
            while (data := a.recv(65536)):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def serve(conn) -> None:
        up = None
        for _ in range(120):  # the way-out tunnel may not be up at the first container call
            cand = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                cand.connect(way_out)
                up = cand
                break
            except OSError:
                cand.close()
                time.sleep(1)
        if up is None:
            conn.close()
            return
        threading.Thread(target=pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=pipe, args=(up, conn), daemon=True).start()

    def loop() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv


# Starts the service stack a request names (harness.runtime.service_stack, from the kit, its
# steps as home built them, their binds the copies here), its pinned images pulled first, and
# its MCP gate (harness.entries.stack_gate) at the socket the jail binds.
# Returns: (the stack, its gate or None). Errors: RuntimeError naming the step that failed.
def _start_stack(spec: dict):
    from harness.entries import stack_gate
    from harness.runtime import container, service_stack

    # (A container engine's store, when the run has one too, is the one its engine goes on
    # finding its images in: the stack's are found once, here.)
    engine_store = container.IMAGES_ROOT
    _images(spec)

    work = Path(spec["work"])
    state = work / "state"
    state.mkdir(parents=True, exist_ok=True)
    Path(spec["sockets"]).mkdir(mode=0o700, parents=True, exist_ok=True)

    def step(d: dict):
        binds = []
        for b in d.get("binds") or ():
            if b["kind"] == "path":
                binds.append((Path(b["src"]), str(b["inside"]), bool(b["ro"])))
            elif b["kind"] == "volume":
                shared = work / "volumes" / str(b["name"])
                shared.mkdir(parents=True, exist_ok=True)
                binds.append((shared, str(b["inside"]), False))
            elif b["kind"] == "state":
                binds.append((state, str(b["inside"]), False))
        pin = container.Pin(ref=d["image"], digest=spec["images"][d["image"]])
        rootfs, cfg = container.installed(pin)
        return service_stack.Step(
            name=d["name"], rootfs=rootfs, image_env=cfg, argv=tuple(d["argv"]),
            user=int(d.get("user") or 0), workdir=d.get("workdir") or "/",
            env=dict(d.get("env") or {}), port=int(d.get("port") or 0),
            ready_file=d.get("ready_file") or "", job=bool(d.get("job")),
            timeout_s=int(d.get("timeout_s") or 120), binds=tuple(binds))

    mcp = spec.get("mcp") or None
    steps, end = [step(d) for d in spec["steps"]], [step(d) for d in spec["end"]]
    if engine_store is not None:
        container.IMAGES_ROOT = engine_store
    stack = service_stack.Stack(
        steps, end, work=work,
        memory_mb=int(spec.get("memory_mb") or 0), relays=(int(mcp["port"]),) if mcp else (),
        socket_dir=Path(spec["sockets"]), name=str(spec["name"]),
        egress=Path(spec["egress"]) if spec.get("egress") else None, scope_argv=_scope_for)
    try:
        stack.start()
    except service_stack.StackError as exc:
        raise RuntimeError(f"its server stack did not start on the machine: {exc}") from None
    if mcp is None:
        return stack, None

    def token() -> str:
        if not mcp.get("token_file"):
            return ""
        try:
            with open(state / mcp["token_file"], "rb") as fh:
                return fh.read(64 * 1024).decode("utf-8", "replace").strip()
        except OSError:
            return ""

    try:
        gate = stack_gate.Gate(
            stack.socket(int(mcp["port"])), path=mcp["path"], tools=mcp["tools"],
            code_tools=dict(mcp.get("code_tools") or {}), language=mcp.get("language") or "",
            token=token, token_param=mcp.get("token_param") or "",
            risk=_risk_check(str(spec.get("risk") or "")), emit=stack.records.append,
            socket_path=Path(spec["gate"]))
    except OSError as exc:
        stack.close()
        raise RuntimeError(f"the gate to its stack's MCP server could not be made: {exc}") \
            from None
    return stack, gate


# Ends what a run started beside its jail (each that is not None): its X server, its container
# daemon, engine, service stack and that stack's gate.
def _down(screen=None, daemon=None, engine=None, stack=None, gate=None) -> None:
    for proc in (screen, daemon):
        if proc is not None:
            _end(proc)
    for thing in (gate, stack, engine):
        if thing is not None:
            try:
                thing.close()
            except Exception:  # noqa: BLE001, S110 - torn down whatever happens
                pass


# Starts the jail a request describes, relays controls to its tree, reports how it ended.
def run() -> int:
    line = sys.stdin.buffer.readline()
    try:
        req = json.loads(line or b"{}")
        if req.get("run_dir"):
            # (Held for as long as this process lives, with which its jail dies.)
            alive = _alive(str(req["run_dir"]), make=True)
            if alive is None:
                raise RuntimeError("its folder on the machine is in use")
        kit = str(req["kit"])
        sys.path.insert(0, kit)
        missing = _wait_sockets([str(s) for s in req.get("sockets") or []])
        if missing:
            raise RuntimeError(missing)
        cmd = _command(req)
        limit = req.get("limit") or None
        if limit and not _scope_works()[0]:
            raise RuntimeError("a memory limit cannot be set on the machine")
    except Exception as exc:  # noqa: BLE001 - every refusal is answered, nothing runs
        _say({"event": "refused", "reason": str(exc)})
        return 0
    screen = None
    if req.get("display"):
        try:
            screen = _start_display(req["display"])
        except Exception as exc:  # noqa: BLE001 - every refusal is answered, nothing runs
            _say({"event": "refused", "reason": str(exc)})
            return 0
    daemon = None
    if req.get("daemon"):
        try:
            daemon = _start_daemon(req["daemon"], kit, limit)
        except Exception as exc:  # noqa: BLE001 - every refusal is answered, nothing runs
            if screen is not None:
                _end(screen)
            _say({"event": "refused", "reason": str(exc)})
            return 0
    engine = stack = gate = None
    try:
        if req.get("engine"):
            engine = _start_engine(req["engine"])
        if req.get("stack"):
            stack, gate = _start_stack(req["stack"])
        if req.get("appliance"):
            _start_appliance(req["appliance"])
    except Exception as exc:  # noqa: BLE001 - every refusal is answered, nothing runs
        _down(screen, daemon, engine, stack, gate)
        _say({"event": "refused", "reason": str(exc)})
        return 0
    if req.get("run_dir"):
        # (One that cannot be written is missing later, and everything stays then.)
        with contextlib.suppress(OSError):
            _note_start(str(req["run_dir"]), [str(n) for n in req.get("work") or ()])
    told = len(stack.records) if stack is not None else 0
    guard = watch = None
    spec = req.get("guard")
    try:
        if spec:
            from harness.runtime import execve_guard, jail_tie

            guard = execve_guard.ExecGuard(
                decide=execve_guard.service(spec["risk"]) if spec.get("risk") else None,
                record=spec.get("record") or None, agent=str(spec.get("agent") or ""),
                enforce=bool(spec.get("enforce")), marked=bool(spec.get("marked")))
            for t in spec.get("trust") or []:
                guard.trust(t)
            guard.trust(cmd)
            guard.trust(cmd[cmd.index(jail_tie.SCRIPT) - 2:])
            cmd = guard.wrap(cmd, python=sys.executable)
        env = {str(k): str(v) for k, v in req["env"].items()}
        env_fd = req.get("env_fd")
        passed = tuple(guard.pass_fds if guard else ())
        if env_fd is not None:
            # The program's environment through a pipe the jail inherits as ``env_fd``.
            env_fd = int(env_fd)
            r, w = os.pipe()
            if r != env_fd:
                os.dup2(r, env_fd)
                os.close(r)
            _write_env(w, {str(k): str(v) for k, v in (req.get("program_env") or {}).items()})
            passed = (*passed, env_fd)
        if limit:
            # Its whole jail in a scope of its own, held to its limits; systemd-run runs it in
            # place, so its pid, signals and descriptors are unchanged.
            unit = f"haskap-entry-remote-{os.getpid()}-{int(time.time() * 1000) % 100000}"
            watch = _Watch(unit, int(limit["memory_mb"]))
            scope = [*_scope_argv(int(limit["memory_mb"]), unit, int(limit.get("tasks_max") or 0)),
                     *watch.holding()]
            # Behind the exec check's helper, as at home (ExecGuard.under).
            cmd = guard.under(scope, cmd) if guard is not None else [*scope, *cmd]
            passed = (*passed, watch.hold_r)
            env = {**env, **_bus_env()}
        proc = subprocess.Popen(cmd, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, start_new_session=True,
                                pass_fds=passed)
        if env_fd is not None:
            os.close(env_fd)
        if watch is not None:
            watch.started()
    except Exception as exc:  # noqa: BLE001
        if watch is not None:
            watch.release()
        _down(screen, daemon, engine, stack, gate)
        _say({"event": "refused", "reason": f"the jail could not start: {exc}"})
        return 0
    if guard is not None:
        try:
            guard.start()
        except Exception as exc:  # noqa: BLE001 - the helper exits 126; nothing ran
            _end(proc)
            guard.close()
            _down(screen, daemon, engine, stack, gate)
            _say({"event": "refused", "reason": str(exc)})
            return 0
    tail: list = []
    stopped = threading.Event()

    def drain() -> None:
        for out in proc.stdout:
            tail.append(out)
            del tail[:-40]

    def controls() -> None:
        # (sshd may give a socket here, which ends with an error where home went without a word.)
        with contextlib.suppress(OSError):
            for raw in iter(sys.stdin.buffer.readline, b""):
                op = raw.strip().decode("ascii", "replace")
                if op == "pause":
                    _signal_tree(proc.pid, signal.SIGSTOP)
                elif op == "resume":
                    _signal_tree(proc.pid, signal.SIGCONT)
                elif op == "stop":
                    stopped.set()
                    _end(proc)
        # Home went away: nothing may keep running for it.
        stopped.set()
        _end(proc)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    _say({"event": "started", "pid": proc.pid,
          # Which protections keep the grant from its commands here.
          "protections": {"start_env": "descriptor" if req.get("env_fd") is not None
                          else "inherited", "landlock": _landlock(),
                          **({"login_shell": str(req["login"].get("kind") or "confined")}
                             if req.get("login") else {})},
          **({"memory": {"limit_mb": watch.limit_mb, "unit": watch.unit,
                         **({"tasks_max": int(limit["tasks_max"])}
                            if limit.get("tasks_max") else {})}} if watch else {}),
          # Its stack's events so far (each step up), as home's broker gives them.
          **({"stack_events": stack.records[:told]} if stack is not None else {})})
    threading.Thread(target=controls, daemon=True).start()
    if watch is not None:
        while proc.poll() is None:
            watch.sample()
            time.sleep(watch.INTERVAL)
    code = proc.wait()
    reader.join(timeout=5)
    if guard is not None:
        guard.close()
    stack_events, stack_problems = [], []
    if stack is not None:
        # Its stack's end jobs (exporting what was made into the run's outputs folder here,
        # which goes home with the rest), then the stack torn down, as at home.
        if gate is not None:
            gate.close()
            gate = None
        try:
            stack_problems = stack.finish()
        except Exception as exc:  # noqa: BLE001 - the stack is torn down whatever happens
            stack_problems = [f"its stack could not finish: {exc}"]
        stack_events = stack.records[told:]
        if stack_problems:
            tail.append(("\n".join(["Its server stack's last steps:", *stack_problems]) + "\n")
                        .encode())
    # The daemon or the engine, and with it every container it started.
    _down(screen, daemon, engine, stack, gate)
    _say({"event": "exited", "returncode": code, "stopped": stopped.is_set(),
          "output": b"".join(tail).decode("utf-8", "replace")[-4000:],
          **({"memory": watch.ended()} if watch is not None else {}),
          **({"stack_events": stack_events, "stack_problems": stack_problems}
             if stack_events or stack_problems else {})})
    return 0


# In a run's folder: what its agent holds locked while it lives, and the marks of its places of work as its jail was about to
#   start ({the place's number: _mark}).
ALIVE, BEGAN = "alive", "began"
# How long the folder of a run waits for its agent to end (s): of one just over, and of one cut off before.
ENDS, LONG_OVER = 10, 1


# What _alive gives where the disk knows no locks (some clusters' homes): nobody can tell whether a run goes on there.
NO_LOCKS = -2


# Returns: The descriptor of run folder ``run_dir``'s lock, held now; -1 when it has none and is not to be given one
#   (``make``: no agent ever began there); None when another process, its agent, still holds it after ``wait`` seconds;
#   NO_LOCKS.
def _alive(run_dir: str, wait: float = 0, make: bool = False):
    import fcntl

    try:
        fd = os.open(os.path.join(run_dir, ALIVE), os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_CREAT if make else 0), 0o600)
    except FileNotFoundError:
        if make:
            raise
        return -1
    until = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= until:
                os.close(fd)
                return None
            time.sleep(0.2)
        except OSError:
            os.close(fd)
            return NO_LOCKS


# Returns: What ``place`` and all in it are now, in one digest: another one once anything there changed, came or went, whatever
#   the machine's clock says. Errors: OSError for what cannot be looked at.
def _mark(place: str) -> str:
    out = hashlib.sha256()

    def unseen(exc):
        raise exc

    def look(path: str) -> None:
        s = os.lstat(path)
        out.update(repr((path, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)).encode("utf-8", "surrogateescape"))

    look(place)
    if os.path.isdir(place) and not os.path.islink(place):
        for d, dirs, files in os.walk(place, onerror=unseen):
            dirs.sort()
            for n in sorted((*dirs, *files)):
                look(os.path.join(d, n))
    return out.hexdigest()


# Notes, in run folder ``run_dir``, what its places ``numbers`` are as its jail is about to start. Errors: OSError.
def _note_start(run_dir: str, numbers: list) -> None:
    marks = {n: _mark(os.path.join(run_dir, "places", n)) for n in numbers}
    with open(os.path.join(run_dir, BEGAN + ".new"), "w", encoding="utf-8") as fh:
        json.dump(marks, fh)
    os.replace(os.path.join(run_dir, BEGAN + ".new"), os.path.join(run_dir, BEGAN))


# Returns: The marks that _note_start noted in ``run_dir``; None when there are none to go by.
def _marks(run_dir: str):
    try:
        with open(os.path.join(run_dir, BEGAN), encoding="utf-8") as fh:
            marks = json.load(fh)
    except (OSError, ValueError):
        return None
    return marks if isinstance(marks, dict) else None


# Removes run folder ``run_dir`` but for what its run may have changed in its places ``numbers``, work that nobody has
#   fetched; in doubt it stays.
def strip(run_dir: str, numbers: list) -> int:
    places, stay = os.path.join(run_dir, "places"), []
    alive = _alive(run_dir, LONG_OVER)
    if alive is None or alive == NO_LOCKS:
        print(json.dumps({"goes_on": True}))
        return 0
    marks = _marks(run_dir)
    # (With no lock there, no agent began: what is there is what was sent.)
    for n in numbers if alive >= 0 and not os.path.islink(places) else ():
        place = os.path.join(places, n)
        try:
            if os.path.lexists(place) and (marks is None or _mark(place) != marks.get(n)):
                stay.append(n)
        except OSError:
            stay.append(n)
    if not stay:
        _remove(run_dir)
    else:
        for name in os.listdir(places):
            if name not in stay:
                _remove(os.path.join(places, name))
        for name in os.listdir(run_dir):
            if name not in ("places", ALIVE, BEGAN):
                _remove(os.path.join(run_dir, name))
    print(json.dumps({"stay": stay}))
    return 0


# How long a run's folder is not touched for before it is taken for one that is over (s), by old_logins.
OVER = 3 * 24 * 3600


# Removes from the folders of runs in ``root`` that are long over each registry login as Haskap's own Trivy adapter wrote it
#   (docker/config.json, its owner's alone, one registry's login and nothing else), which versions before sent there. Any
#   other file, a project's own docker/config.json among them, stays.
def old_logins(root: str) -> int:
    runs = os.path.join(root, "runs")
    for run_dir in [os.path.join(runs, n) for n in (os.listdir(runs) if os.path.isdir(runs) else ())]:
        places = os.path.join(run_dir, "places")
        try:
            if time.time() - os.lstat(run_dir).st_ctime < OVER or os.path.islink(places):
                continue
            for n in os.listdir(places):
                folder = os.path.join(places, n, "docker")
                file = os.path.join(folder, "config.json")
                if os.path.islink(os.path.dirname(folder)) or os.path.islink(folder) or os.path.islink(file) \
                        or not os.path.isfile(file):
                    continue
                is_ = os.stat(file)
                if is_.st_mode & 0o777 != 0o600 or is_.st_size > 16384:
                    continue
                with open(file, encoding="utf-8") as fh:
                    doc = json.load(fh)
                logins = doc.get("auths") if isinstance(doc, dict) and set(doc) == {"auths"} else None
                if isinstance(logins, dict) and len(logins) == 1 and all(
                        isinstance(v, dict) and set(v) == {"auth"} for v in logins.values()):
                    os.unlink(file)
        except (OSError, ValueError):
            continue
    return 0


def main(argv: list) -> int:
    # No core dump, from this agent or anything it starts (the jail and its X server inherit
    # the limit, soft and hard): one would hold the memory of a run and its tokens. A computer
    # without POSIX limits (Windows) is answered only its probe, which says it has no
    # bubblewrap (Haskap refuses it as a machine with that); nothing else runs there.
    cmd, args = (argv[0], argv[1:]) if argv else ("", [])
    try:
        import resource
    except ImportError:
        if cmd == "probe":
            return probe(args[0] if args else "")
        print("remote_agent.py runs only on a Linux machine (this one has no POSIX limits)",
              file=sys.stderr)
        return 2
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if cmd == "probe":
        return probe(args[0] if args else "")
    if cmd == "have" and len(args) == 2:
        return have(*args)
    if cmd == "unpack" and len(args) == 3:
        return unpack(*args)
    if cmd == "run":
        # Ends at once, without the interpreter's shutdown: the control thread is still
        # blocked reading standard input, and closing its buffer at shutdown would abort
        # (Python's "could not acquire lock ... possibly due to daemon threads").
        code = 1
        try:
            code = run()
        except Exception:  # noqa: BLE001 - shown, then the same immediate end
            import traceback

            traceback.print_exc()
        for out in (sys.stdout, sys.stderr):
            try:
                out.flush()
            except (OSError, ValueError):
                pass
        os._exit(code)
    if cmd == "pack":
        return pack(args)
    if cmd == "packto" and args:
        return packto(args[0], args[1:])
    if cmd == "clean" and len(args) == 1:
        if _alive(args[0], ENDS) is None:
            return 3
        _remove(args[0])
        return 0
    if cmd == "strip" and args:
        return strip(args[0], args[1:])
    if cmd == "old-logins" and len(args) == 1:
        return old_logins(args[0])
    print("usage: remote_agent.py probe|have|unpack|run|pack|packto|clean|strip|old-logins ...",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
