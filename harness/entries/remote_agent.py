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
#                           first and stopped after) and a limit (memory and processes: the
#                           jail runs in a systemd user scope held to them, as at home).
#                           Bubblewrap starts with the request's "env" (home's START_ENV);
#                           the program's own ("program_env") is written to a pipe the jail
#                           inherits as "env_fd" (harness.runtime.env_exec), never in a start
#                           environment. A "login" shell (Haskap's confined shell) is named in
#                           a passwd written here for this machine's user, bound over the
#                           jail's /etc/passwd. Its "started" event says which protections
#                           keep the grant from its commands (this kernel's Landlock ABI).
#   pack PATH...            a tar of each PATH (as "0", "1", ...) on standard output
#   packto DEST PATH...     the same tar written to the file DEST (for Incus's file pull),
#                           and one JSON line: its sha256 and each regular file's sha256 by
#                           its name in the tar (the fingerprints home checks after the pull)
#   clean PATH              removes a run's folder

import hashlib
import json
import os
import platform
import resource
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
                                  capture_output=True, text=True, timeout=30, check=False,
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
def _scope_argv(memory_mb: int, unit: str, tasks_max: int = 0) -> list:
    tasks = ["-p", f"TasksMax={int(tasks_max)}"] if tasks_max else []
    return [shutil.which("systemd-run") or "systemd-run", "--user", "--scope", "--quiet",
            *_literal(), f"--unit={unit}", "-p", f"MemoryMax={int(memory_mb)}M", "-p", "MemorySwapMax=0",
            *tasks, "--", "/usr/bin/env", *(x for k in BUS_VARS for x in ("-u", k))]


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


# Prints what this machine has for an entry's jail, as JSON.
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
    print(json.dumps({
        "platform": _platform(), "python": list(sys.version_info[:2]),
        "python_path": sys.executable, "system_python": os.access("/usr/bin/python3", os.X_OK),
        "tar_filter": hasattr(tarfile, "data_filter"), "bwrap": bwrap, "bwrap_works": works,
        "bwrap_problem": why, "notify": _notify(), "home": home, "root": root,
        "uid": os.getuid(), "scope": scope, "scope_problem": scope_why,
        "xvfb": os.access(SYSTEM_XVFB, os.X_OK)}))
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


# Removes ``path`` (a folder or a file), whatever its modes.
def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        for d, dirs, _files in os.walk(path):
            for n in dirs:
                p = os.path.join(d, n)
                if not os.path.islink(p):
                    os.chmod(p, 0o700)
        os.chmod(path, 0o700)
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.lexists(path):
        os.unlink(path)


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
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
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
    for pid in _tree(root):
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


# Returns: The jail command home built, with this machine's bwrap first and this machine's
#   system places (harness.runtime.host_view, from the kit) and GPU nodes (harness.runtime
#   .gpu) put where home's were taken out.
# Errors: RuntimeError naming what is missing here.
def _command(req: dict) -> list:
    from harness.runtime import gpu, host_view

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
    login = req.get("login") or None
    if login:
        # Its login shell (Haskap's confined shell, checked home), named for this machine's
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
    cmd = [bwrap, *argv[1:at], *extra, *opts[:cut]]
    hide = (["--unshare-net"] if req.get("netjail") else []) + cmd
    cmd += [*host_view.resolver_hidden(hide), *opts[cut:], *argv[end:]]
    # The same minimal checks home made (harness.runtime.confine_check.jailed).
    opts = cmd[:cmd.index("--")]
    for flag in ("--unshare-pid", "--unshare-ipc", "--die-with-parent"):
        if flag not in opts:
            raise RuntimeError(f"its sandbox lacks {flag}")
    net = req.get("netjail")
    if net:
        # Its network made first, as home makes it (harness.runtime.netjail, from the kit).
        from harness.runtime import netjail

        for tool in (netjail.IP, netjail.NFT):
            if not os.access(tool, os.X_OK):
                raise RuntimeError(f"{tool} is not installed on the machine, so its "
                                   "jail's network cannot be made")
        cmd = ["/usr/bin/python3", "-I", netjail.__file__, str(int(net["tcp"])),
               str(int(net["dns"])), "--", *cmd]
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
class _Watch:

    def __init__(self, unit: str, limit_mb: int) -> None:
        self.unit, self.limit_mb = unit, limit_mb
        self.peak, self.oom, self._cg = 0, False, ""

    def sample(self) -> None:
        if not self._cg:
            try:
                p = subprocess.run(["systemctl", "--user", "show", f"{self.unit}.scope", "-p",
                                    "ControlGroup", "--value"], capture_output=True, text=True,
                                   timeout=10, check=False,
                                   env={"PATH": "/usr/bin:/bin", **_bus_env()})
                self._cg = p.stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                return
        if not self._cg:
            return
        base = "/sys/fs/cgroup/" + self._cg.lstrip("/")
        try:
            with open(base + "/memory.peak") as fh:
                self.peak = max(self.peak, int(fh.read().strip() or 0))
        except (OSError, ValueError):
            try:
                with open(base + "/memory.current") as fh:
                    self.peak = max(self.peak, int(fh.read().strip() or 0))
            except (OSError, ValueError):
                pass
        try:
            with open(base + "/memory.events") as fh:
                for line in fh:
                    k, _, v = line.partition(" ")
                    if k == "oom_kill" and int(v or 0) > 0:
                        self.oom = True
        except (OSError, ValueError):
            pass

    def ended(self) -> dict:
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


# Starts the jail a request describes, relays controls to its tree, reports how it ended.
def run() -> int:
    line = sys.stdin.buffer.readline()
    try:
        req = json.loads(line or b"{}")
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
    guard = None
    spec = req.get("guard")
    try:
        if spec:
            from harness.runtime import execve_guard

            guard = execve_guard.ExecGuard(
                decide=execve_guard.service(spec["risk"]) if spec.get("risk") else None,
                record=spec.get("record") or None, agent=str(spec.get("agent") or ""),
                enforce=bool(spec.get("enforce")))
            for t in spec.get("trust") or []:
                guard.trust(t)
            guard.trust(cmd)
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
        watch = None
        if limit:
            # Its whole jail in a scope of its own, held to its limits; systemd-run runs it in
            # place, so its pid, signals and descriptors are unchanged.
            unit = f"haskap-entry-remote-{os.getpid()}-{int(time.time() * 1000) % 100000}"
            cmd = [*_scope_argv(int(limit["memory_mb"]), unit, int(limit.get("tasks_max") or 0)),
                   *cmd]
            env = {**env, **_bus_env()}
            watch = _Watch(unit, int(limit["memory_mb"]))
        proc = subprocess.Popen(cmd, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, start_new_session=True,
                                pass_fds=passed)
        if env_fd is not None:
            os.close(env_fd)
    except Exception as exc:  # noqa: BLE001
        if screen is not None:
            _end(screen)
        _say({"event": "refused", "reason": f"the jail could not start: {exc}"})
        return 0
    if guard is not None:
        try:
            guard.start()
        except Exception as exc:  # noqa: BLE001 - the helper exits 126; nothing ran
            _end(proc)
            guard.close()
            if screen is not None:
                _end(screen)
            _say({"event": "refused", "reason": str(exc)})
            return 0
    tail: list = []
    stopped = threading.Event()

    def drain() -> None:
        for out in proc.stdout:
            tail.append(out)
            del tail[:-40]

    def controls() -> None:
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
                          **({"login_shell": "confined"} if req.get("login") else {})},
          **({"memory": {"limit_mb": watch.limit_mb, "unit": watch.unit,
                         **({"tasks_max": int(limit["tasks_max"])}
                            if limit.get("tasks_max") else {})}} if watch else {})})
    threading.Thread(target=controls, daemon=True).start()
    if watch is not None:
        while proc.poll() is None:
            watch.sample()
            time.sleep(0.5)
    code = proc.wait()
    reader.join(timeout=5)
    if guard is not None:
        guard.close()
    if screen is not None:
        _end(screen)
    _say({"event": "exited", "returncode": code, "stopped": stopped.is_set(),
          "output": b"".join(tail).decode("utf-8", "replace")[-4000:],
          **({"memory": watch.ended()} if watch is not None else {})})
    return 0


def main(argv: list) -> int:
    # No core dump, from this agent or anything it starts (the jail and its X server inherit
    # the limit, soft and hard): one would hold the memory of a run and its tokens.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    cmd, args = (argv[0], argv[1:]) if argv else ("", [])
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
        _remove(args[0])
        return 0
    print("usage: remote_agent.py probe|have|unpack|run|pack|packto|clean ...",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
