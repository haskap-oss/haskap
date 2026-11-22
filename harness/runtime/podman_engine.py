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
#     installation, its image store (one per entry, kept between runs) and its work folder, and
#     of the run's files only the places the run may write: a container's bind mount of anything
#     else finds nothing there;
#   * it has a network namespace of its own with nothing in it but the run's one way out
#     (the proxy relay or the public-web gate, the same socket the run's jail has), served on a
#     port of that namespace by the sandbox's own PID 1: Podman's image pulls go through it
#     (HTTPS_PROXY), so each is checked, recorded and counted like the run's own connections,
#     and every container (on pasta, in that namespace) is told it as its proxy
#     (WAY_OUT_ADDRESS, which pasta maps to the sandbox's loopback) and has no other route out,
#     as the namespace has none: the same egress as the run;
#   * it is held to the run's memory limit in a systemd scope of its own (cgroups inside are
#     off: a container's limit is the daemon's), and torn down with every container when the
#     run ends.
# Used by: harness.entries.broker (Broker._daemon_for), tests/entries/test_podman_engine.py.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from harness.runtime import memory_limit, toolchains

# The port the way out is served on inside the daemon's network namespace.
PROXY_PORT = 3128
# Where the way out's socket is bound in the daemon's sandbox.
PROXY_INSIDE = "/run/haskap-proxy.sock"
# The address containers reach the way out at (pasta's map of the daemon sandbox's loopback):
# link-local, so nothing else answers there.
WAY_OUT_ADDRESS = "169.254.1.3"
# How long the daemon may take to make its socket.
START_TIMEOUT_S = 60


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
#   its own folders), storage.conf, registries.conf (Docker Hub as the unqualified search
#   registry, as Docker's own) and policy.json (images accepted as pulled; their digests are
#   recorded, and a skill that names one is pulled by it).
def configs(home: Path, work: Path, storage: Path, port: int = PROXY_PORT) -> dict[str, str]:
    lib, bin_ = home / "lib" / "podman", home / "bin"
    proxy = f"http://{WAY_OUT_ADDRESS}:{port}"
    env = [f"{k}={proxy}" for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")]
    env += ["NO_PROXY=localhost,127.0.0.1", "no_proxy=localhost,127.0.0.1"]

    def toml_list(items) -> str:
        return "[" + ", ".join(json.dumps(str(i)) for i in items) + "]"

    containers = "\n".join([
        "[containers]",
        'cgroups = "disabled"',
        "http_proxy = false",
        f"env = {toml_list(env)}",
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
        f'tmp_dir = "{work / "libpod"}"',
        f'static_dir = "{storage / "libpod"}"',
        f'volume_path = "{storage / "volumes"}"',
        'runtime = "crun"',
        "no_pivot_root = false",
        "",
        "[engine.runtimes]",
        f"crun = {toml_list([bin_ / 'crun'])}",
        f"runc = {toml_list([bin_ / 'runc'])}",
        "",
    ])
    storage_conf = "\n".join([
        "[storage]",
        'driver = "overlay"',
        f'graphroot = "{storage / "storage"}"',
        f'runroot = "{work / "runroot"}"',
        "",
        "[storage.options]",
        "",
        "[storage.options.overlay]",
        'ignore_chown_errors = "true"',
        'mountopt = "nodev"',
        "",
    ])
    registries = 'unqualified-search-registries = ["docker.io"]\nshort-name-mode = "permissive"\n'
    policy = json.dumps({"default": [{"type": "insecureAcceptAnything"}]}, indent=2) + "\n"
    return {"containers.conf": containers, "storage.conf": storage_conf,
            "registries.conf": registries, "policy.json": policy}


# The container daemon for one run: started at construction, its socket at ``path``, closed (with
# every container it started) by ``close``. ``work_root``: a folder for this run (its sockets,
# runtime state and configuration, removed when it closes); ``storage``: the entry's image store,
# kept between runs; ``way_out``: the run's way out's socket (on this computer), or None for no
# network at all; ``writable``: the run's writable places, the only files of the run its
# containers may bind; ``memory_mb``: its limit; ``emit``: what it did, as events.
class PodmanEngine:

    def __init__(self, work_root: Path, storage: Path, *, way_out: Path | None,
                 writable=(), memory_mb: int = 4096, emit=None,
                 socket_dir: Path | None = None) -> None:
        why = problem()
        if why:
            raise DaemonError(why)
        self.emit = emit or (lambda _e: None)
        self.home = podman_home()
        self.work = Path(work_root)
        self.work.mkdir(parents=True, exist_ok=True)
        self.storage = Path(storage)
        (self.storage / "storage").mkdir(parents=True, exist_ok=True)
        cfg = self.work / "config"
        (cfg / "containers").mkdir(parents=True, exist_ok=True)
        for d in ("networks", "libpod", "runroot", "home", "vartmp"):
            (self.work / d).mkdir(exist_ok=True)
        files = configs(self.home, self.work, self.storage)
        for name, text in files.items():
            (cfg / "containers" / name).write_text(text, encoding="utf-8")
        # The socket in a short-pathed folder of its own (an AF_UNIX path is under ~108 bytes).
        self._dir = Path(tempfile.mkdtemp(prefix="hpd-", dir=socket_dir))
        os.chmod(self._dir, 0o700)
        self.path = self._dir / "podman.sock"
        self.way_out = way_out
        self.writable = [Path(p) for p in writable]
        self.memory_mb = int(memory_mb)
        self.unit = memory_limit.unit_name("podman")
        self.log = self.work / "daemon.log"
        argv = self._argv(cfg)
        self.proc = subprocess.Popen(
            [*memory_limit.argv(self.memory_mb, self.unit), *argv],
            env={"PATH": "/usr/bin:/bin", **memory_limit.bus_env()},
            stdin=subprocess.DEVNULL, stdout=self.log.open("ab"), stderr=subprocess.STDOUT)
        try:
            self._wait()
        except DaemonError:
            self.close()
            raise
        self.emit({"event": "adapter_control", "control": "container_daemon_started",
                   "podman": toolchains.declared().get("podman", {}).get("version", ""),
                   "memory_mb": self.memory_mb, "way_out": way_out is not None})

    # Returns: The command running the daemon in its own sandbox (harness.runtime.podman_sandbox,
    #   see the header), its spec written in the work folder.
    def _argv(self, cfg: Path) -> list[str]:
        from harness.runtime import host_view, podman_sandbox

        home = self.home
        env = {
            "PATH": f"{home / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.work / "home"),
            "CONTAINERS_CONF": str(cfg / "containers" / "containers.conf"),
            "CONTAINERS_STORAGE_CONF": str(cfg / "containers" / "storage.conf"),
            "CONTAINERS_REGISTRIES_CONF": str(cfg / "containers" / "registries.conf"),
            "XDG_CONFIG_HOME": str(cfg),
            "TMPDIR": str(self.work / "libpod"),
            "LANG": "C.UTF-8",
            # Podman is root in a user namespace Haskap made, with one id mapped: it is told so,
            # so it neither makes one of its own (which this sandbox cannot nest) nor asks the
            # kernel for what only a real root has (devpts' tty group, cgroups).
            "_CONTAINERS_USERNS_CONFIGURED": "done",
            "_CONTAINERS_ROOTLESS_UID": str(os.getuid()),
            "_CONTAINERS_ROOTLESS_GID": str(os.getgid()),
        }
        proxy = None
        if self.way_out is not None:
            url = f"http://127.0.0.1:{PROXY_PORT}"
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                env[k] = url
            env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
            proxy = {"port": PROXY_PORT, "socket": str(self.way_out), "inside": PROXY_INSIDE}
        root = self.work / "root"
        root.mkdir(exist_ok=True)
        spec = {"root": str(root), "system": _system(host_view.runtime_args()),
                "ro": [str(home.parent.parent)],
                "rw": [str(self.storage), str(self.work), str(self._dir),
                       *(str(p) for p in self.writable)],
                # Its /var/tmp (where image copies and builds stage their layers) on disk, in its
                # work folder, not in memory.
                "at": [[str(self.work / "vartmp"), "/var/tmp"]],
                "env": env, "chdir": str(self.work), "proxy": proxy,
                "argv": [str(home / "bin" / "podman"), "--log-level", "warn", "system",
                         "service", "--time", "0", f"unix://{self.path}"]}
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
        if self.proc.poll() is None:
            with contextlib.suppress(Exception):
                self.proc.terminate()
                self.proc.wait(timeout=20)
        if self.proc.poll() is None:
            with contextlib.suppress(Exception):
                self.proc.kill()
                self.proc.wait(timeout=5)
        with contextlib.suppress(Exception):
            subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True,
                           timeout=20, check=False,
                           env={"PATH": "/usr/bin:/bin", **memory_limit.bus_env()})
        _rmtree(self.work / "runroot")
        _rmtree(self.work / "libpod")
        shutil.rmtree(self._dir, ignore_errors=True)
        self.emit({"event": "adapter_control", "control": "container_daemon_stopped"})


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


# Removes ``path``, whose files the daemon's root wrote as this account (so it can), making
# read-only folders writable first.
def _rmtree(path: Path) -> None:
    def fix(func, p, _exc):
        with contextlib.suppress(OSError):
            os.chmod(Path(p).parent, 0o700)
            os.chmod(p, 0o700)
            func(p)

    shutil.rmtree(path, onexc=fix)


# Returns: The computer's own python3 (the forwarder is standard library only).
def _python() -> str:
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise DaemonError("no python3 for the container daemon's way out")
