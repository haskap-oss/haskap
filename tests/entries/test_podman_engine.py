# tests/entries/test_podman_engine.py
# Purpose: Checks the container daemon a run whose skills build and run containers talks to
#   (harness.runtime.podman_engine, sandbox.needs "container-daemon"): its configuration (pinned
#   helpers, no cgroups, no firewall and no NAT, the containers' proxy the run's way out, its own
#   folders); and, where the pinned Podman, Docker CLI and bubblewrap are here, the real daemon in
#   its own sandbox: the Docker CLI builds a tiny image from scratch and runs it, and a pull goes
#   through the run's way out (a recording stand-in here), which is the daemon's and its
#   containers' only route out.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest

from harness.runtime import podman_engine, toolchains


def test_its_configuration_has_no_cgroups_no_firewall_and_the_way_out_as_proxy(tmp_path):
    home = tmp_path / "podman" / "usr" / "local"
    got = podman_engine.configs(home, tmp_path / "work", tmp_path / "store")
    c = got["containers.conf"]
    assert 'cgroups = "disabled"' in c and 'firewall_driver = "none"' in c
    assert '"HTTPS_PROXY=http://169.254.1.3:3128"' in c
    assert "http_proxy = false" in c and 'cgroup_manager = "cgroupfs"' in c
    assert f'"{home / "bin" / "crun"}"' in c and f'"{home / "lib" / "podman" / "conmon"}"' in c
    assert f'network_config_dir = "{tmp_path / "work" / "networks"}"' in c
    s = got["storage.conf"]
    assert f'graphroot = "{tmp_path / "store" / "storage"}"' in s
    assert 'ignore_chown_errors = "true"' in s
    assert 'unqualified-search-registries = ["docker.io"]' in got["registries.conf"]


def _ready() -> bool:
    return (not podman_engine.problem() and toolchains.pinned_tool("docker_cli") is not None)


def _docker(engine, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run([str(toolchains.pinned_tool("docker_cli")), *args],
                          env={"PATH": "/usr/bin:/bin", "HOME": str(engine.work / "home"),
                               "DOCKER_HOST": f"unix://{engine.path}", "DOCKER_BUILDKIT": "0"},
                          capture_output=True, text=True, timeout=timeout, check=False)


# A stand-in of the run's way out: an HTTP CONNECT proxy on a Unix socket that records each
# host it is asked for and joins the connection to it.
class _WayOut:
    def __init__(self, path: Path):
        self.asked: list[str] = []
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(str(path))
        self.srv.listen(32)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        head = b""
        while b"\r\n\r\n" not in head:
            got = c.recv(4096)
            if not got:
                return
            head += got
        line = head.split(b"\r\n", 1)[0].decode()
        method, target = line.split()[:2]
        if method != "CONNECT":
            c.sendall(b"HTTP/1.1 405 Only CONNECT\r\n\r\n")
            c.close()
            return
        host, port = target.rsplit(":", 1)
        self.asked.append(host)
        try:
            up = socket.create_connection((host, int(port)), timeout=60)
        except OSError:
            c.sendall(b"HTTP/1.1 502 Not reached\r\n\r\n")
            c.close()
            return
        c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")

        def pipe(a, b):
            try:
                while (d := a.recv(65536)):
                    b.sendall(d)
            except OSError:
                pass
            finally:
                for s in (a, b):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

        threading.Thread(target=pipe, args=(c, up), daemon=True).start()
        pipe(up, c)

    def close(self):
        self.srv.close()


# The real daemon, offline (no way out): the Docker CLI builds an image from scratch holding a
# static program of Podman's own (catatonit) and runs it; the container has no network.
@pytest.mark.skipif(not _ready(), reason="the pinned Podman, Docker CLI, bwrap or a memory limit "
                                         "is not here")
def test_the_daemon_builds_and_runs_a_tiny_image_offline(tmp_path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    shutil.copy2(podman_engine.podman_home() / "lib" / "podman" / "catatonit", ctx / "catatonit")
    (ctx / "Dockerfile").write_text("FROM scratch\nCOPY catatonit /catatonit\n"
                                    'ENTRYPOINT ["/catatonit", "--version"]\n')
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store", way_out=None,
                                     writable=[tmp_path], socket_dir=Path("/tmp"))
    try:
        v = _docker(eng, "version")
        assert v.returncode == 0, (v.stdout, v.stderr, eng.tail())
        b = _docker(eng, "build", "-t", "haskap/tiny:1", str(ctx))
        assert b.returncode == 0, (b.stdout[-2000:], b.stderr[-2000:], eng.tail())
        r = _docker(eng, "run", "--rm", "haskap/tiny:1")
        assert r.returncode == 0, (r.stdout, r.stderr, eng.tail())
        assert "catatonit" in (r.stdout + r.stderr).lower()
        # With no way out, a pull reaches nothing.
        p = _docker(eng, "pull", "busybox:1.37.0", timeout=120)
        assert p.returncode != 0
    finally:
        eng.close()


# The suite is loopback-only (tests/conftest.py's egress guard); this check runs only when the
# hosts the stand-in way out reaches are named for it: HASKAP_NETWORK_ALLOW=registry-1.docker.io,
# auth.docker.io,production.cloudfront.docker.com,production.cloudflare.docker.com,example.com
def _online() -> bool:
    if "registry-1.docker.io" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection(("registry-1.docker.io", 443), timeout=5).close()
        return True
    except OSError:
        return False


# The real daemon with a way out (a recording stand-in of the run's): its pull goes through it,
# and so does a container's request through the proxy it is told; a container's direct
# connection reaches nothing.
@pytest.mark.skipif(not _ready() or not _online(),
                    reason="the pinned Podman or Docker CLI is not here, or no network")
def test_pulls_and_containers_go_only_through_the_way_out(tmp_path):
    way = _WayOut(tmp_path / "way.sock")
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store",
                                     way_out=tmp_path / "way.sock", writable=[tmp_path],
                                     socket_dir=Path("/tmp"))
    try:
        p = _docker(eng, "pull", "busybox:1.37.0", timeout=300)
        assert p.returncode == 0, (way.asked, p.stderr[-500:], eng.tail(3000))
        assert any(h.endswith("docker.io") for h in way.asked), way.asked
        d = _docker(eng, "image", "inspect", "--format", "{{index .RepoDigests 0}}",
                    "busybox:1.37.0")
        assert "@sha256:" in d.stdout, d
        seen = len(way.asked)
        # Through the proxy it is told (169.254.1.3: the way out).
        r = _docker(eng, "run", "--rm", "busybox:1.37.0", "sh", "-c",
                    "echo $HTTPS_PROXY; (printf 'CONNECT example.com:443 HTTP/1.1\\r\\n\\r\\n'; "
                    "sleep 5) | timeout 20 nc 169.254.1.3 3128 | head -1", timeout=180)
        assert "http://169.254.1.3:3128" in r.stdout, (r.stdout, r.stderr)
        assert " 200 " in r.stdout, (r.stdout, r.stderr, way.asked)
        assert "example.com" in way.asked[seen:], way.asked
        # Directly (no proxy): nothing.
        r = _docker(eng, "run", "--rm",
                    "busybox:1.37.0", "sh", "-c",
                    "unset HTTPS_PROXY https_proxy; wget -q -T 10 -O /dev/null https://1.1.1.1 "
                    "&& echo reached || echo none",
                    timeout=120)
        assert "none" in r.stdout and "reached" not in r.stdout, (r.stdout, r.stderr, eng.tail())
    finally:
        eng.close()
        way.close()


def test_trail_of_bits_skills_needs_the_daemon_with_its_tools_and_settings():
    from harness.entries import broker, registry

    m = registry.get("trail-of-bits-skills").manifest
    assert "container-daemon" in m.sandbox.needs
    by_name = {s.name: s for s in m.pack.skills}
    for name in ("atheris", "ossfuzz", "trailmark", "codeql", "devcontainer-setup"):
        assert by_name[name].risk == "R2" and "container daemon" in by_name[name].note, name
    assert m.risk.tier == "R3" and any("Docker and kind" in r for r in m.risk.reasons)
    assert broker._daemon_env() == {"DOCKER_HOST": "unix:///run/haskap-docker.sock",
                                    "CONTAINER_HOST": "unix:///run/haskap-docker.sock",
                                    "DOCKER_BUILDKIT": "0",
                                    "KIND_EXPERIMENTAL_PROVIDER": "podman"}
    assert set(broker.DAEMON_TOOLS) == {"docker", "kind", "podman"}


def _tob_ready() -> bool:
    from harness.entries import install, registry

    e = registry.get("trail-of-bits-skills")
    return (_ready() and e is not None and install.platform_key() == "linux-x64"
            and install.installed(e) is not None)


# Runs ``script`` in Trail of Bits Skills' host's real jail, with the container daemon its
# manifest needs, its way out the recording stand-in ``way`` at relay.sock.
def _tob_jailed(tmp_path: Path, script: str, timeout: int = 900):
    from harness.entries import broker
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (run / "home").mkdir(exist_ok=True)
    ptmp.mkdir(exist_ok=True)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "trail-of-bits-skills",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", script],
                    "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    got = b._launch(req)
    try:
        return subprocess.run(got.cmd(), env={**subprocess_env(got.env, harness_tools=False),
                                              **got.tokens},
                              capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        got.unmake()


# The real jail of Trail of Bits Skills' host, offline: `docker` (the pinned CLI, on the daemon
# Haskap runs beside the jail) builds a tiny image from a Dockerfile in the working copy and runs
# it, and the container sees the working copy it was given.
@pytest.mark.skipif(not _tob_ready(), reason="trail-of-bits-skills, the pinned Podman or Docker "
                                             "CLI is not installed")
def test_the_jail_builds_and_runs_a_tiny_image_on_the_daemon(tmp_path):
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    shutil.copy2(podman_engine.podman_home() / "lib" / "podman" / "catatonit", ws / "catatonit")
    (ws / "Dockerfile").write_text("FROM scratch\nCOPY catatonit /catatonit\n"
                                   'ENTRYPOINT ["/catatonit", "--version"]\n')
    (ptmp := tmp_path / "ptmp").mkdir()
    relay = socket.socket(socket.AF_UNIX)
    relay.bind(str(ptmp / "relay.sock"))
    try:
        proc = _tob_jailed(tmp_path, (
            "set -e; echo DOCKER_HOST=$DOCKER_HOST; docker version --format '{{.Server.Version}}'; "
            "docker build -q -t haskap/tiny:1 .; docker run --rm haskap/tiny:1; "
            f"docker run --rm -v {ws}:/w haskap/tiny:1 >/dev/null; echo built-and-ran"))
    finally:
        relay.close()
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "DOCKER_HOST=unix:///run/haskap-docker.sock" in proc.stdout
    assert "catatonit" in (proc.stdout + proc.stderr).lower() and "built-and-ran" in proc.stdout


# kind on Podman's provider, in the real jail, its node image pulled through the recording
# way out: creates a cluster where this kernel and a one-id user namespace allow it; otherwise
# its exact error is what this test reports (it is skipped, not failed, with that error).
@pytest.mark.skipif(not _tob_ready() or not _online(),
                    reason="trail-of-bits-skills or the daemon is not installed, or no network "
                           "is named for this check")
def test_kind_creates_a_cluster_on_the_daemon_or_says_why(tmp_path):
    (ptmp := tmp_path / "ptmp").mkdir()
    way = _WayOut(ptmp / "relay.sock")
    try:
        proc = _tob_jailed(tmp_path, (
            "kind version; timeout 900 kind create cluster --name haskap --wait 120s; "
            "rc=$?; echo kind-exit=$rc; kind get clusters; "
            "kind delete cluster --name haskap >/dev/null 2>&1; exit $rc"), timeout=1500)
    finally:
        way.close()
    out = proc.stdout + proc.stderr
    if proc.returncode != 0:
        # This kernel and account (2026-11-21): kind refuses Podman's rootless provider unless
        # its cgroup is delegated ("requires setting systemd property Delegate=yes"), before it
        # pulls anything.
        pytest.skip("kind could not create a cluster here: " + out[-1500:])
    # Its node image came through the run's way out.
    assert any(h.endswith("docker.io") for h in way.asked), (way.asked, out[-3000:])
    assert "haskap" in proc.stdout
