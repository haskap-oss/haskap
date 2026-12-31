# harness/runtime/podman_engine.py
# Purpose: A real container daemon for a run whose skills build and run containers of their own
#   (sandbox.needs "container-daemon": Trail of Bits Skills' Docker and kind steps), beside
#   Haskap's own Docker-API subset for pinned images (harness.runtime.container_engine, Strix's).
#   It is the pinned rootless Podman (config/toolchains.yaml podman: podman-static, with crun,
#   conmon, netavark and aardvark-dns, pasta, fuse-overlayfs), run by Haskap as a separate
#   supervised sandbox outside the run's jail, and served to the run over a Unix socket bound into
#   the jail (Podman's Docker-compatible API: DOCKER_HOST and CONTAINER_HOST), with the pinned
#   Docker CLI and kind on the run's PATH:
#   * its sandbox (harness.runtime.podman_sandbox; not bubblewrap, whose sandboxed program
#     AppArmor's unpriv_bwrap profile keeps every capability from here) has user, mount,
#     network, PID, IPC and UTS namespaces of its own, in which Podman is root (this account's
#     one id mapped to 0: no setuid newuidmap is needed, so a container's files are all owned by
#     this account, other owners kept as ignored chown errors), with every capability inside
#     those namespaces and none outside them; Podman is told the namespace is already made
#     (_CONTAINERS_USERNS_CONFIGURED), so it runs its rootless code inside it;
#   * it sees the computer's system places read-only (as every jail does), its pinned
#     installation, its image store (one per entry, kept between runs; a daemon that starts while
#     another of the entry is at work has one of its own and reads the entry's) and its work folder, and
#     of the run's files only the places the run may write: a container's bind mount of anything
#     else finds nothing there;
#   * it has a network namespace of its own with nothing in it but the run's one way out
#     (the proxy relay or the public-web gate, the same socket the run's jail has), served on a
#     port of that namespace by the sandbox's own PID 1: Podman's image pulls go through it
#     (HTTPS_PROXY), so each is checked, recorded and counted like the run's own connections,
#     and every container (on pasta, in that namespace) is told it as its proxy
#     (WAY_OUT_ADDRESS, which pasta maps to the sandbox's loopback) and has no other route out,
#     as the namespace has none: the same egress as the run;
#   * it is held to the run's memory limit in a systemd scope of its own, delegated to it: its
#     sandbox has a cgroup namespace rooted at that scope, so each container gets a cgroup of
#     its own under it (its --memory and other limits applied there, a kind node's systemd
#     given a tree of its own), all inside the run's limit (where the scope cannot be
#     delegated, a machine's, Podman's cgroups are off and a container's limit is the
#     daemon's); and it is torn down with every container when the run ends, or when Haskap
#     itself does, however it ends (a pipe it reads the end of: podman_sandbox "lifeline").
# Used by: harness.entries.broker (Broker._daemon_for), tests/entries/test_podman_engine.py.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from harness.runtime import anchored, file_lock, memory_limit, podman_one_id, toolchains

# The port the way out is served on inside the daemon's network namespace.
PROXY_PORT = 3128
# Where the way out's socket is bound in the daemon's sandbox.
PROXY_INSIDE = "/run/haskap-proxy.sock"
# The address containers reach the way out at (pasta's map of the daemon sandbox's loopback):
# link-local, so nothing else answers there.
WAY_OUT_ADDRESS = "169.254.1.3"
# The name of the Unix socket beside the daemon's socket where its sandbox serves the loopback
# ports of its network namespace (its containers' published ports: podman_sandbox "ports"), for
# the run's jail (adapters/_shared/injail/daemon_ports.py).
PORTS_SOCKET = "ports.sock"
# How long the daemon may take to make its socket, while it is still at work: under a second as a
# rule, but it writes its database first, and on a disk busy with something else (a large
# install) that alone has taken more than a minute. One that stopped is said at once.
START_TIMEOUT_S = 300
# How long one try of its socket may take.
PING_S = 10
# Podman's runtime state (its XDG_RUNTIME_DIR, tmp_dir under it, and the store's runroot), in
# the daemon sandbox's own /run (a tmpfs made fresh at each start, as Podman wants them: state
# that does not outlive a boot), laid out as Podman lays out a rootless user's. Short and the
# same for every run, for two reasons. Unix sockets are made under them, whose paths the kernel
# limits to 107 bytes: rootlessport (the port forwarder of a container on a network the run
# creates, with a published port) listens at tmp_dir/rootlessportNNNNNNNNN/.bp.sock, and on a
# longer path (a run's work folder) it fails unseen and the container never starts. And Podman
# records tmp_dir and runroot in the image store's database, kept between runs, and goes on
# using what it recorded first whatever its settings say later (a run's work folder, gone by the
# next run). Under XDG_RUNTIME_DIR, as the rootless network namespace keeps only that of /run
# (netavark's state is in runroot).
RUNTIME_DIR = "/run/haskap"
TMP_DIR = RUNTIME_DIR + "/libpod/tmp"
RUN_ROOT = RUNTIME_DIR + "/containers"
# The file in an entry's image store the daemon writing it holds locked.
LOCK = "in-use.lock"


# The runc step a kind node's containerd runs (podman_one_id.kind_node).
KIND_RUNC_STEP = (Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail"
                  / "kind_runc.sh")


class DaemonError(RuntimeError):
    pass


# Returns: Why the container daemon cannot run here, or "".
def problem() -> str:
    import sys

    if not sys.platform.startswith("linux"):
        return "the container daemon runs only on Linux so far"
    if not shutil.which("bwrap"):
        return "bubblewrap (bwrap) is not installed"
    if toolchains.pinned_tool("podman") is None:
        return "the pinned Podman is not installed (it is installed with the entry that needs it)"
    return memory_limit.problem()


# Returns: The pinned Podman's folder (its unpacked podman-static tree's usr/local).
def podman_home() -> Path:
    found = toolchains.pinned_tool("podman")
    if found is None:
        raise DaemonError(problem() or "the pinned Podman is not installed")
    return found.parent.parent


# Returns: The configuration files of a daemon whose work folder is ``work`` and image store
#   ``storage``, by name: containers.conf (its pinned helpers, no cgroups, the containers' proxy,
#   its own folders), cgroups.conf (containers' cgroups on, where its sandbox can give them),
#   storage.conf, registries.conf (Docker Hub as the unqualified search
#   registry, as Docker's own), policy.json (images accepted as pulled; their digests are
#   recorded, and a skill that names one is pulled by it), and the runtime it starts every
#   container with: the pinned crun behind harness.runtime.podman_one_id (one id here: a
#   change of a file's owner answered as done, another user run as that id), written beside them as "crun", run by
#   ``python`` (this computer's: _python()), and the runc step it binds into a kind node
#   (KIND_RUNC_STEP, as podman_one_id.KIND_RUNC_FILE). ``env`` and ``volumes`` (folders of the
#   daemon's sandbox, each given read-only at its own path) are given to every container too
#   (a machine's run whose jail holds account keys' placeholders: the run's authority,
#   harness.entries.remote._daemon_request).
#   ``images``: another image store whose images it has too, read-only (a daemon beside another of
#   the entry: PodmanEngine).
def configs(home: Path, work: Path, storage: Path, port: int = PROXY_PORT, *,
            python: str = "", env: dict | None = None, volumes=(),
            images: Path | None = None) -> dict[str, str]:
    lib, bin_ = home / "lib" / "podman", home / "bin"
    cfg = work / "config" / "containers"
    proxy = f"http://{WAY_OUT_ADDRESS}:{port}"
    given = dict(env or {})
    env = [f"{k}={proxy}" for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")]
    env += ["NO_PROXY=localhost,127.0.0.1", "no_proxy=localhost,127.0.0.1"]
    env += [f"{k}={v}" for k, v in given.items()]

    def toml_list(items) -> str:
        return "[" + ", ".join(json.dumps(str(i)) for i in items) + "]"

    containers = "\n".join([
        "[containers]",
        'cgroups = "disabled"',
        "http_proxy = false",
        f"env = {toml_list(env)}",
        *([f"volumes = {toml_list(f'{v}:{v}:ro' for v in volumes)}"] if volumes else []),
        'netns = "pasta"',
        "",
        "[network]",
        'firewall_driver = "none"',
        # Containers reach the daemon's sandbox (where the way out is served) only at this
        # address, which pasta maps to that sandbox's loopback; the sandbox has no other route.
        f'pasta_options = ["--map-host-loopback", "{WAY_OUT_ADDRESS}"]',
        f'network_config_dir = "{work / "networks"}"',
        "",
        "[engine]",
        'cgroup_manager = "cgroupfs"',
        'events_logger = "file"',
        f'events_logfile_path = "{work / "events.log"}"',
        f"helper_binaries_dir = {toml_list([lib, bin_])}",
        f"conmon_path = {toml_list([lib / 'conmon'])}",
        f'tmp_dir = "{TMP_DIR}"',
        f'static_dir = "{storage / "libpod"}"',
        f'volume_path = "{storage / "volumes"}"',
        'runtime = "crun"',
        "no_pivot_root = false",
        "",
        "[engine.runtimes]",
        f"crun = {toml_list([cfg / 'crun'])}",
        f"runc = {toml_list([bin_ / 'runc'])}",
        "",
    ])
    storage_conf = "\n".join([
        "[storage]",
        'driver = "overlay"',
        f'graphroot = "{storage / "storage"}"',
        f'runroot = "{RUN_ROOT}"',
        "",
        "[storage.options]",
        *([f"additionalimagestores = {toml_list([images / 'storage'])}"] if images else []),
        "",
        "[storage.options.overlay]",
        'ignore_chown_errors = "true"',
        'mountopt = "nodev"',
        "",
    ])
    registries = 'unqualified-search-registries = ["docker.io"]\nshort-name-mode = "permissive"\n'
    policy = json.dumps({"default": [{"type": "insecureAcceptAnything"}]}, indent=2) + "\n"
    # Containers with cgroups of their own, where the daemon's sandbox could divide its cgroup
    # (podman_sandbox: given to Podman as CONTAINERS_CONF_OVERRIDE then; containers.conf's
    # "disabled" otherwise).
    cgroups = '[containers]\ncgroups = "enabled"\n'
    return {"containers.conf": containers, "storage.conf": storage_conf,
            "registries.conf": registries, "policy.json": policy, "cgroups.conf": cgroups,
            "podman_one_id.py": Path(podman_one_id.__file__).read_text(encoding="utf-8"),
            # Haskap's runc step for a kind node, which podman_one_id binds into it.
            podman_one_id.KIND_RUNC_FILE: KIND_RUNC_STEP.read_text(encoding="utf-8"),
            "crun": (f"#!/bin/sh\nexec {python or _python()} -I {cfg / 'podman_one_id.py'} "
                     f"{bin_ / 'crun'} \"$@\"\n")}


# The container daemon for one run: started at construction, its socket at ``path`` (its
# namespace's loopback ports at ``ports``, its /tmp the folder ``tmp``, which the run's jail is
# given as its own /tmp), closed (with every container it started) by
# ``close``. ``work_root``: a folder for this run (its sockets,
# runtime state and configuration, removed when it closes); ``storage``: the entry's image store,
# kept between runs; ``way_out``: the run's way out's socket (on this computer), or None for no
# network at all; ``writable``: the run's writable places, the only files of the run its
# containers may bind writable; ``readable``: the run's read-only places (its installations,
# its adapter's helpers, the pinned programs its jail reads), which its containers may bind
# only read-only; ``sockets``: (path here, path inside) of the run's own service sockets (its
# command check, its skill check, its meter, its questions to the person), at the paths the
# run's jail has them, so a container can be given them where a program of the run looks for
# them; ``also_ports``: the loopback ports the run's programs reach the way out at in their jail
# (a container on --network host shares the daemon's namespace, where the way out is served on
# those too, and at WAY_OUT_ADDRESS); ``memory_mb``: its limit; ``emit``: what it did, as events;
# ``devices``: this computer's GPU device nodes (harness.runtime.gpu) for an entry that takes
# the GPU, bound into its sandbox with the computer's CDI device specs (/etc/cdi, /var/run/cdi,
# read-only), so its containers get the GPU by Podman's own --gpus / --device where the
# computer has its GPU's container toolkit set up; ``begin``: False for one that ``begin`` starts
# later, once what covers the run's places is known (its sockets' paths are known before).
class PodmanEngine:

    def __init__(self, work_root: Path, storage: Path, *, way_out: Path | None,
                 writable=(), readable=(), sockets=(), also_ports=(), memory_mb: int = 4096,
                 emit=None, socket_dir: Path | None = None, devices=(), begin: bool = True) -> None:
        why = problem()
        if why:
            raise DaemonError(why)
        self.emit = emit or (lambda _e: None)
        self.home = podman_home()
        self.work = Path(work_root)
        self.work.mkdir(parents=True, exist_ok=True)
        self.storage, kept = Path(storage), None
        self.storage.mkdir(parents=True, exist_ok=True)
        # One daemon at a time writes the entry's store, whose database names its containers. One
        # that starts beside it (two routes, two runs) has a store of its own, gone with it, and
        # the entry's images read-only.
        self._lock = _own_lock(self.storage)
        try:
            file_lock.flock(self._lock, file_lock.LOCK_EX | file_lock.LOCK_NB)
        except OSError:
            self.storage, kept = self.work / "store", self.storage
        anchored.folder(self.storage, "storage")
        cfg = self.work / "config"
        (cfg / "containers").mkdir(parents=True, exist_ok=True)
        for d in ("networks", "libpod", "runroot", "home", "vartmp", "root"):
            (self.work / d).mkdir(exist_ok=True)
        # The /tmp its containers' folders are bound from, for the run's jail to have as its own.
        self.tmp = self.work / "tmp"
        self.tmp.mkdir(mode=0o700, exist_ok=True)
        files = configs(self.home, self.work, self.storage, images=kept)
        for name, text in files.items():
            (cfg / "containers" / name).write_text(text, encoding="utf-8")
        (cfg / "containers" / "crun").chmod(0o755)
        (cfg / "containers" / podman_one_id.KIND_RUNC_FILE).chmod(0o755)
        # The socket in a short-pathed folder of its own (an AF_UNIX path is under ~108 bytes).
        self._dir = Path(tempfile.mkdtemp(prefix="hpd-", dir=socket_dir))
        os.chmod(self._dir, 0o700)
        self.path = self._dir / "podman.sock"
        # Its namespace's loopback ports (its containers' published ports), for the run's jail.
        self.ports = self._dir / PORTS_SOCKET
        self.way_out = way_out
        self.writable = [Path(p) for p in writable]
        self.readable = [Path(p) for p in (*readable, *([kept] if kept else []))
                         if Path(p) not in self.writable]
        self.sockets = [(Path(a), str(b)) for a, b in sockets]
        self.also_ports = tuple(int(p) for p in also_ports)
        self.memory_mb = int(memory_mb)
        self.devices = [str(d) for d in devices]
        self.unit = memory_limit.unit_name("podman")
        self.log = self.work / "daemon.log"
        self.proc = None
        if begin:
            self.begin()

    # Starts the daemon. ``covers``: what the run's own jail has over parts of its places, in turn, as
    #   bubblewrap's argument groups with real paths: its containers have the same there. ``shared``: the
    #   folders a program of another jail may be writing in meanwhile (jail.hold).
    # Errors: DaemonError when it does not start, or a place is not what was checked any more.
    def begin(self, covers=(), shared=()) -> None:
        from harness.runtime import jail

        rows = cover_rows(covers, (*self.writable, *self.readable))
        binds = [*(("--ro-bind", str(p), str(p)) for p in self.readable),
                 *(("--bind", str(p), str(p)) for p in self.writable),
                 *(("--ro-bind", r[1], f"{r[2]}/{r[3]}") for r in rows if r[0] in ("bind", "ro-bind"))]
        try:
            held = jail.hold(jail.JailSpec(chdir=self.work, mounts=tuple(
                b for b in binds if os.path.lexists(b[1]))), shared)
        except OSError as exc:
            self.close()
            raise DaemonError(f"a folder it was given was changed meanwhile ({exc})") from exc
        # (Not one that something else is put over.)
        over = [f"{top}/{rel}" for _op, src, top, rel in rows if src != f"{top}/{rel}"]
        argv = self._argv(self.work / "config", covers=rows, same={
            h.source: h.ident for h in held.held
            if not any(h.source == o or h.source.startswith(f"{o}/") for o in over)})
        try:
            self.proc = subprocess.Popen(
                [*_delegated(memory_limit.argv(self.memory_mb, self.unit)), *argv],
                env={"PATH": "/usr/bin:/bin", **memory_limit.bus_env()},
                stdin=subprocess.PIPE, stdout=self.log.open("ab"), stderr=subprocess.STDOUT)
            self._wait()
        except DaemonError:
            self.close()
            raise
        finally:
            jail.release(held)
        self.emit({"event": "adapter_control", "control": "container_daemon_started",
                   "podman": toolchains.declared().get("podman", {}).get("version", ""),
                   "memory_mb": self.memory_mb, "way_out": self.way_out is not None})

    # Returns: The command running the daemon in its own sandbox (harness.runtime.podman_sandbox,
    #   see the header), its spec (sandbox_spec, with ``more`` in it) written in the work folder.
    def _argv(self, cfg: Path, **more) -> list[str]:
        from harness.runtime import host_view, podman_sandbox

        spec = sandbox_spec(
            self.home, self.work, self.storage, self.path, way_out=self.way_out,
            readable_at=[(p, p) for p in self.readable],
            writable_at=[(p, p) for p in self.writable],
            sockets_at=self.sockets, also_ports=self.also_ports, devices=self.devices,
            system=_system(host_view.runtime_args()), uid=os.getuid(), gid=os.getgid(),
            cgroups=True)
        # It ends with this Haskap, also one that is killed (self.proc's standard input).
        spec.update(more, lifeline=True)
        path = self.work / "sandbox.json"
        path.write_text(json.dumps(spec, indent=1), encoding="utf-8")
        return [_python(), "-I", str(Path(podman_sandbox.__file__)), str(path)]

    # Waits until the daemon answers on its socket. Errors: DaemonError with its log's end.
    def _wait(self) -> None:
        import socket

        deadline = time.monotonic() + START_TIMEOUT_S
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise DaemonError(f"the container daemon stopped as it started: {self.tail()}")
            if self.path.exists():
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(PING_S)
                try:
                    s.connect(str(self.path))
                    s.sendall(b"GET /_ping HTTP/1.0\r\n\r\n")
                    if b"OK" in s.recv(4096):
                        return
                except OSError:
                    pass
                finally:
                    s.close()
            time.sleep(0.2)
        raise DaemonError(f"the container daemon did not start in {START_TIMEOUT_S} s: "
                          f"{self.tail()}")

    # Returns: The end of the daemon's log, for a refusal.
    def tail(self, n: int = 2000) -> str:
        try:
            return self.log.read_text(encoding="utf-8", errors="replace")[-n:].strip()
        except OSError:
            return "no output"

    # Stops the daemon and every container it started, and removes its work folder (its
    # containers' writable layers); the entry's image store is kept.
    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            with contextlib.suppress(Exception):
                self.proc.terminate()
                self.proc.wait(timeout=20)
        if self.proc is not None and self.proc.poll() is None:
            with contextlib.suppress(Exception):
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self.proc is not None:
            with contextlib.suppress(OSError):
                self.proc.stdin.close()
        with contextlib.suppress(Exception):
            subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True,
                           timeout=20, check=False,
                           env={"PATH": "/usr/bin:/bin", **memory_limit.bus_env()})
        _rmtree(self.work / "runroot")
        _rmtree(self.work / "libpod")
        _rmtree(self.work / "store")
        _rmtree(self.tmp)
        self._lock.close()
        file_lock.rmtree(self._dir, ignore_errors=True)
        self.emit({"event": "adapter_control", "control": "container_daemon_stopped"})


# Returns: The lock file of image store ``storage``, open. An earlier run's containers could write there:
#   anything but a file in its place (a link to one of the person's) is replaced, never opened.
# Errors: OSError when it cannot be.
def _own_lock(storage: Path):
    with anchored.own_way(storage, LOCK) as (d, name):
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(anchored.lstat_at(d, name).st_mode):
                anchored.remove_at(d, name)
        return os.fdopen(os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                                 dir_fd=d), "r+b")


# Returns: The "covers" of a daemon's sandbox (podman_sandbox's plan) for ``covers`` (PodmanEngine.begin's), what of
#   them is in one of ``places``, the run's.
def cover_rows(covers, places) -> list[list[str]]:
    rows = []
    for g in covers:
        tops = [str(p) for p in places if g[-1].startswith(f"{p}/")]
        if tops:
            top = min(tops, key=len)
            rows.append([g[0].lstrip("-"), g[1], top, g[-1][len(top) + 1:]])
    return rows


# Returns: The spec of the daemon's sandbox (harness.runtime.podman_sandbox's plan) for a daemon
#   whose pinned Podman is at ``home`` (its release's usr/local), its work folder ``work``
#   (holding config/ as ``configs`` wrote it), image store ``storage`` and socket ``socket_path``:
#   its pinned release, store, work and socket folder at their own paths; its way out
#   (``way_out``, a socket, or None for none) served in its network namespace; the run's
#   read-only and writable places as (path here, path its containers name) pairs (the same
#   path on this computer; a machine's copy of it there); the run's service sockets likewise;
#   ``system``: the computer's system places (_system of host_view's list; None for the machine
#   to fill in its own); ``uid``/``gid``: the account it runs as; ``cgroups``: its scope is
#   delegated to it (Delegate=yes), so its containers may have cgroups of their own under it.
def sandbox_spec(home, work, storage, socket_path, *, way_out, readable_at=(), writable_at=(),
                 sockets_at=(), also_ports=(), system=None, uid: int, gid: int,
                 devices=(), cgroups: bool = False) -> dict:
    home, work, cfg = Path(home), Path(work), Path(work) / "config"
    env = {
        "PATH": f"{home / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(work / "home"),
        "CONTAINERS_CONF": str(cfg / "containers" / "containers.conf"),
        "CONTAINERS_STORAGE_CONF": str(cfg / "containers" / "storage.conf"),
        "CONTAINERS_REGISTRIES_CONF": str(cfg / "containers" / "registries.conf"),
        "XDG_CONFIG_HOME": str(cfg),
        # Its temporary files (image copies, and conmon's console socket for a container with a
        # terminal, which crun opens by its path: a short one) in its /var/tmp, on disk.
        "TMPDIR": "/var/tmp",
        "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": RUNTIME_DIR,
        # Podman is root in a user namespace Haskap made, with one id mapped: it is told so,
        # so it neither makes one of its own (which this sandbox cannot nest) nor asks the
        # kernel for what only a real root has (devpts' tty group, cgroups).
        "_CONTAINERS_USERNS_CONFIGURED": "done",
        "_CONTAINERS_ROOTLESS_UID": str(uid),
        "_CONTAINERS_ROOTLESS_GID": str(gid),
    }
    proxy = None
    if way_out is not None:
        url = f"http://127.0.0.1:{PROXY_PORT}"
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[k] = url
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
        proxy = {"port": PROXY_PORT, "socket": str(way_out), "inside": PROXY_INSIDE,
                 "address": WAY_OUT_ADDRESS, "also": [int(p) for p in also_ports]}
    ro = [(str(a), str(b)) for a, b in readable_at]
    rw = [(str(a), str(b)) for a, b in writable_at]
    rw_named = {b for _a, b in rw}
    ro = [(a, b) for a, b in ro if b not in rw_named]
    return {"root": str(work / "root"), "system": system,
            "ro": [str(home.parent.parent), *(a for a, b in ro if a == b)],
            "rw": [str(storage), str(work), str(Path(socket_path).parent),
                   *(a for a, b in rw if a == b)],
            # Its /var/tmp (where image copies and builds stage their layers) on disk, in its
            # work folder, not in memory; the /tmp the run's jail has too, so a folder a program
            # of the run makes there and gives to a container is that folder, as with any Docker
            # on a computer, not an empty one; a place at another path than its own (a machine's
            # copy), and the run's sockets, where the run's programs name them.
            "at": [[str(work / "vartmp"), "/var/tmp"], [str(work / "tmp"), "/tmp"],
                   *([a, b] for a, b in rw if a != b),
                   *([str(a), str(b)] for a, b in sockets_at)],
            "at_ro": [[a, b] for a, b in ro if a != b],
            "env": env, "chdir": str(work), "proxy": proxy, "dirs": [RUNTIME_DIR],
            # Its namespace's loopback ports (where its containers' ports are published), served
            # beside its socket for the run's jail.
            "ports": str(Path(socket_path).parent / PORTS_SOCKET),
            # Its containers' cgroups, under its own, when that is delegated to it (``cgroups``:
            # a scope with Delegate=yes, PodmanEngine's) and it is alone in it.
            **({"cgroups": {"conf": str(cfg / "containers" / "cgroups.conf")}} if cgroups
               else {}),
            # The places Podman's database in the image store must name for its state (it uses
            # what it recorded over its settings): a store an earlier Haskap gave a run's work
            # folder there is told TMP_DIR and RUN_ROOT before the daemon starts.
            "libpod_db": {"path": str(Path(storage) / "libpod" / "db.sql"),
                          "TmpDir": TMP_DIR, "RunRoot": RUN_ROOT},
            # The GPU's device nodes, and the computer's CDI specs its --gpus reads.
            "devices": [str(d) for d in devices],
            "cdi": [d for d in ("/etc/cdi", "/var/run/cdi") if devices and os.path.isdir(d)],
            "argv": [str(home / "bin" / "podman"), "--log-level", "warn", "system",
                     "service", "--time", "0", f"unix://{socket_path}"]}


# Returns: bwrap system-place arguments (host_view.runtime_args) as [op, a, b] rows for the
#   daemon's sandbox: ro-bind src dst, symlink target link, tmpfs path, remount-ro path.
def _system(args: list[str]) -> list[list[str]]:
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


# Removes ``path``, whose files the daemon's root wrote as this account (so it can), opening its
# folders first (overlay leaves some with no permission at all; a link is never followed).
def _rmtree(path: Path) -> None:
    todo = [path] if path.is_dir() and not path.is_symlink() else []
    while todo:
        at = todo.pop()
        with contextlib.suppress(OSError):
            os.chmod(at, 0o700)
            todo += [Path(e.path) for e in os.scandir(at) if e.is_dir(follow_symlinks=False)]
    shutil.rmtree(path, ignore_errors=True)


# Returns: systemd-run arguments ``scope`` (memory_limit.argv) with the scope's cgroup given to
#   what runs in it (Delegate=yes), so the daemon's sandbox can make its containers' cgroups
#   under it (podman_sandbox), all still held to the scope's limits.
def _delegated(scope: list[str]) -> list[str]:
    if "--" not in scope:
        return scope
    i = scope.index("--")
    return [*scope[:i], "-p", "Delegate=yes", *scope[i:]]


# Returns: The computer's own python3 (the forwarder is standard library only).
def _python() -> str:
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise DaemonError("no python3 for the container daemon's way out")
