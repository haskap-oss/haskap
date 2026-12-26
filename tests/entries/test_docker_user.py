# tests/entries/test_docker_user.py
# Purpose: Haskap's docker shim (adapters/_shared/injail/docker_user.sh), in front of the pinned
#   Docker CLI in a jail with the container daemon: this account's own --user (each form) is
#   given as 0:0, the daemon's root, which is this account; a build is given the way out as its
#   proxy build arguments; every other argument and user passes unchanged. Run as `kind`, `kind
#   create cluster` is given the way out as its proxy, and its API server's port is forwarded
#   into the jail. And, with the real daemon, a container started as upstream starts
#   AI-Scientist's agents (--user "$(id -u):$(id -g)") runs and writes the run's place as this account.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import broker
from harness.runtime import podman_engine, toolchains, winsock_unix

# The shim is a shell script in front of the Docker CLI in a jail with Haskap's container
# daemon, which runs only on Linux (harness.runtime.podman_engine.problem).
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason=(
    "the docker shim runs in a Linux jail beside Haskap's container daemon, which runs only on "
    "Linux"))

SHIM = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / "docker_user.sh"


def _through(tmp_path, *args: str) -> list[str]:
    echo = tmp_path / "docker"
    echo.write_text('#!/bin/sh\nfor a do printf "%s\\n" "$a"; done\n', encoding="utf-8")
    echo.chmod(0o755)
    done = subprocess.run([str(SHIM), *args], capture_output=True, text=True, timeout=30,
                          check=True, env={"PATH": "/usr/bin:/bin",
                                           "HASKAP_DOCKER_CLI": str(echo)})
    return done.stdout.splitlines()


def test_this_accounts_own_user_is_the_daemons_root(tmp_path):
    me, mine = str(os.getuid()), str(os.getgid())
    assert _through(tmp_path, "run", "--user", f"{me}:{mine}", "img", "sleep", "1") == [
        "run", "--user", "0:0", "img", "sleep", "1"]
    assert _through(tmp_path, "run", f"--user={me}", "img") == ["run", "--user=0:0", "img"]
    assert _through(tmp_path, "exec", "-u", me, "box", "id") == ["exec", "-u", "0:0", "box", "id"]
    assert _through(tmp_path, "run", f"-u{me}:{mine}", "img") == ["run", "-u0:0", "img"]
    # Another user, and every other argument, unchanged.
    assert _through(tmp_path, "run", "--user", "4242:4242", "-v", "/a:/b", "img") == [
        "run", "--user", "4242:4242", "-v", "/a:/b", "img"]


# A --tmpfs starts empty, as Docker's does, and is given without the options Podman refuses.
def test_a_tmpfs_is_given_as_docker_makes_one(tmp_path):
    assert _through(tmp_path, "create", "--tmpfs",
                    "/results:rw,size=144m,nr_inodes=20000,uid=1000,gid=1000,mode=0777",
                    "--tmpfs=/a/.venv:ro,noexec,size=64k,nr_inodes=16", "--tmpfs", "/tmp",
                    "--tmpfs", "/b:uid=5", "--tmpfs", "/c:tmpcopyup", "img", "true") == [
        "create", "--tmpfs", "/results:rw,size=144m,mode=0777,notmpcopyup",
        "--tmpfs=/a/.venv:ro,noexec,size=64k,notmpcopyup", "--tmpfs", "/tmp:notmpcopyup",
        "--tmpfs", "/b:notmpcopyup", "--tmpfs", "/c:tmpcopyup", "img", "true"]


# A build is given the way out as Docker's predefined proxy build arguments, after its
# subcommand; one the caller gives is kept, and nothing else is changed.
def test_a_build_is_given_the_way_out_as_its_proxy(tmp_path):
    echo = tmp_path / "docker"
    echo.write_text('#!/bin/sh\nfor a do printf "%s\\n" "$a"; done\n', encoding="utf-8")
    echo.chmod(0o755)

    def through(*args):
        return subprocess.run([str(SHIM), *args], capture_output=True, text=True, timeout=30,
                              check=True, env={"PATH": "/usr/bin:/bin",
                                               "HASKAP_DOCKER_CLI": str(echo),
                                               "HASKAP_CONTAINER_PROXY": "http://169.254.1.3:3128"}
                              ).stdout.splitlines()

    got = through("build", "-t", "x", ".")
    assert got[:3] == ["build", "--build-arg", "HTTP_PROXY=http://169.254.1.3:3128"]
    assert "NO_PROXY=localhost,127.0.0.1" in got and got[-3:] == ["-t", "x", "."]
    assert len([a for a in got if a == "--build-arg"]) == 6
    mine = through("image", "build", "--build-arg", "HTTPS_PROXY=http://mine", ".")
    assert mine[:2] == ["image", "build"] and "HTTPS_PROXY=http://mine" in mine
    assert "HTTPS_PROXY=http://169.254.1.3:3128" not in mine
    # Not a build: unchanged.
    assert through("run", "img", "build") == ["run", "img", "build"]


# Run as `kind`: `kind create cluster` is given the way out as containers reach it as its proxy
# (kind gives its nodes that, with NO_PROXY extended by the cluster's own network); any other
# kind command keeps the environment it was given; every argument passes unchanged.
def test_kind_create_cluster_is_given_the_way_out_as_its_proxy(tmp_path):
    real = tmp_path / "real-kind"
    real.write_text('#!/bin/sh\nfor a do printf "%s\\n" "$a"; done\n'
                    'printf "proxy=%s,%s,%s,%s no=%s\\n" "$HTTP_PROXY" "$HTTPS_PROXY" '
                    '"$http_proxy" "$https_proxy" "$NO_PROXY"\n', encoding="utf-8")
    real.chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "kind").symlink_to(SHIM)

    def kind(*args, **env):
        return subprocess.run([str(tmp_path / "bin" / "kind"), *args], capture_output=True,
                              text=True, timeout=30, check=True,
                              env={"PATH": "/usr/bin:/bin", "HASKAP_KIND_CLI": str(real),
                                   "NO_PROXY": "example.org", **env}).stdout.splitlines()

    way = "http://169.254.1.3:3128"
    got = kind("create", "cluster", "--name", "k", "--wait", "60s",
               HASKAP_CONTAINER_PROXY=way, HTTPS_PROXY="http://127.0.0.1:18080")
    assert got == ["create", "cluster", "--name", "k", "--wait", "60s",
                   f"proxy={way},{way},{way},{way} no=example.org"]
    assert kind("-v", "1", "create", "cluster", HASKAP_CONTAINER_PROXY=way)[-1] == (
        f"proxy={way},{way},{way},{way} no=example.org")
    # Other commands, or no way out: the environment as given.
    assert kind("get", "clusters", HASKAP_CONTAINER_PROXY=way)[-1] == "proxy=,,, no=example.org"
    assert kind("create", "cluster")[-1] == "proxy=,,, no=example.org"
    assert kind("build", "node-image", HASKAP_CONTAINER_PROXY=way,
                HTTP_PROXY="http://mine")[-1] == "proxy=http://mine,,, no=example.org"


# After `kind create cluster` (and `kind export|get kubeconfig`) succeeds in a jail whose daemon
# serves its loopback ports ($HASKAP_DAEMON_PORTS), the port kind's node publishes on 127.0.0.1
# (asked of the daemon's Docker API by the node's label) is listened on in the jail and joined
# to that port of the daemon's (injail/daemon_ports.py: "PORT\n", then the bytes); kind's exit
# status is the shim's; with no ports socket nothing more is done.
def test_kind_create_cluster_forwards_its_api_servers_port_into_the_jail(tmp_path):
    import json
    import signal
    import socket
    import threading
    import time
    import urllib.parse

    real = tmp_path / "real-kind"
    real.write_text('#!/bin/sh\necho kind-ran; exit "${KIND_RC:-0}"\n', encoding="utf-8")
    real.chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "kind").symlink_to(SHIM)
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    asked: list[str] = []

    def serve_unix(path, one):
        srv = winsock_unix.unix_listen(str(path), 8)

        def loop():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=one, args=(c,), daemon=True).start()

        threading.Thread(target=loop, daemon=True).start()
        return srv

    def api(c):
        head = c.recv(65536).decode()
        asked.append(urllib.parse.unquote(head.split()[1]))
        body = json.dumps([{"Ports": [
            {"IP": "127.0.0.1", "PrivatePort": 6443, "PublicPort": port, "Type": "tcp"}]}])
        c.sendall(f"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{body}".encode())
        c.close()

    def ports(c):
        got = b""
        while b"ping" not in got:
            d = c.recv(100)
            if not d:
                break
            got += d
        c.sendall(b"daemon-got:" + got)
        c.close()

    a = serve_unix(tmp_path / "docker.sock", api)
    b = serve_unix(tmp_path / "ports.sock", ports)
    env = {"PATH": "/usr/bin:/bin", "HASKAP_KIND_CLI": str(real),
           "DOCKER_HOST": f"unix://{tmp_path / 'docker.sock'}"}

    def kind(*args, **more):
        return subprocess.run([str(tmp_path / "bin" / "kind"), *args], capture_output=True,
                              text=True, timeout=60, check=False, env={**env, **more})

    try:
        # No ports socket, or kind failed: kind's status, nothing asked.
        assert kind("create", "cluster").returncode == 0 and not asked
        failed = kind("create", "cluster", KIND_RC="3",
                      HASKAP_DAEMON_PORTS=str(tmp_path / "ports.sock"))
        assert failed.returncode == 3 and "kind-ran" in failed.stdout and not asked
        done = kind("create", "cluster", "--name", "k",
                    HASKAP_DAEMON_PORTS=str(tmp_path / "ports.sock"))
        assert done.returncode == 0 and done.stdout == "kind-ran\n", done
        assert asked and '"label": ["io.x-k8s.kind.cluster"]' in asked[0], asked
        got = b""
        for _ in range(50):
            try:
                c = socket.create_connection(("127.0.0.1", port), timeout=5)
            except OSError:
                time.sleep(0.1)
                continue
            c.sendall(b"ping")
            while (d := c.recv(100)):
                got += d
            c.close()
            break
        assert got == f"daemon-got:{port}\nping".encode(), got
        # A second call leaves the port's forwarder as it is.
        assert kind("export", "kubeconfig", HASKAP_DAEMON_PORTS=str(tmp_path / "ports.sock")
                    ).returncode == 0
    finally:
        a.close()
        b.close()
        # The forwarder goes on in a session of its own (until the jail ends); here it is
        # stopped by the socket it was given.
        for pid in _with_in_environment(str(tmp_path / "ports.sock")):
            if pid != os.getpid():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


# Returns: The pids of this user's processes whose environment holds ``text``: read from /proc
# on Linux; macOS has no /proc, and its ps -E shows each process's environment after its
# command.
def _with_in_environment(text: str) -> list[int]:
    if os.path.isdir("/proc"):
        found = []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                environ = Path(f"/proc/{pid}/environ").read_bytes()
            except OSError:
                continue
            if text.encode() in environ:
                found.append(int(pid))
        return found
    listed = subprocess.run(["ps", "-axwwE", "-o", "pid=,command="], capture_output=True,
                            text=True, timeout=30, check=False).stdout
    return [int(line.split(None, 1)[0]) for line in listed.splitlines()
            if text in line and line.split(None, 1)[0].isdigit()]


def test_the_jail_runs_the_shim_as_docker():
    links = [m for m in broker._daemon_tools() if m[0] == "--symlink" and m[2].endswith("/docker")]
    if not links:
        pytest.skip("the pinned Docker CLI is not here")
    assert links[0][1] == str(SHIM)
    assert broker._daemon_env()["HASKAP_DOCKER_CLI"].endswith("/docker")


# (A bool: a reason string given as the condition would be read as Python to evaluate.)
@pytest.mark.skipif(bool(podman_engine.problem()) or toolchains.pinned_tool("docker_cli") is None
                    or not os.path.isfile("/usr/bin/busybox"),
                    reason="the pinned Podman or Docker CLI, or a static busybox, is not here")
def test_a_container_started_as_this_account_runs_on_the_daemon(tmp_path):
    ctx, w = tmp_path / "ctx", tmp_path / "w"
    ctx.mkdir()
    w.mkdir()
    shutil.copy2("/usr/bin/busybox", ctx / "busybox")
    (ctx / "Dockerfile").write_text("FROM scratch\nCOPY busybox /bin/busybox\n"
                                    'ENTRYPOINT ["/bin/busybox"]\n', encoding="utf-8")
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store", way_out=None,
                                     writable=[w, ctx], socket_dir=Path("/tmp"))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(eng.work / "home"),
           "DOCKER_HOST": f"unix://{eng.path}", "DOCKER_BUILDKIT": "0",
           "HASKAP_DOCKER_CLI": str(toolchains.pinned_tool("docker_cli"))}
    try:
        b = subprocess.run([str(SHIM), "build", "-t", "haskap/bb:1", str(ctx)], env=env,
                           capture_output=True, text=True, timeout=300, check=False)
        assert b.returncode == 0, (b.stderr[-2000:], eng.tail())
        r = subprocess.run([str(SHIM), "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                            "-v", f"{w}:{w}", "haskap/bb:1", "sh", "-c", f"echo hi > {w}/out"],
                           env=env, capture_output=True, text=True, timeout=300, check=False)
        assert r.returncode == 0, (r.stderr, eng.tail())
        assert (w / "out").read_text(encoding="utf-8") == "hi\n" and (w / "out").stat().st_uid == os.getuid()
    finally:
        eng.close()
