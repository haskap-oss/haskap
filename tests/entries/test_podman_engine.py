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

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from adapters._shared.injail import unix_client
from harness.runtime import podman_engine, toolchains, winsock_unix

# The container daemon is rootless Podman in a bubblewrap sandbox of its own, on Linux only:
# Windows refuses the container-daemon need (harness.entries.needs.WINDOWS_REFUSALS).
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="the container daemon is Podman in a bubblewrap sandbox, "
                                       "on Linux only (Windows refuses the container-daemon need)")


def test_its_configuration_has_no_cgroups_no_firewall_and_the_way_out_as_proxy(tmp_path):
    home = tmp_path / "podman" / "usr" / "local"
    got = podman_engine.configs(home, tmp_path / "work", tmp_path / "store")
    c = got["containers.conf"]
    assert 'cgroups = "disabled"' in c and 'firewall_driver = "none"' in c
    assert '"HTTPS_PROXY=http://169.254.1.3:3128"' in c
    assert "http_proxy = false" in c and 'cgroup_manager = "cgroupfs"' in c
    assert f'"{home / "lib" / "podman" / "conmon"}"' in c
    # Its runtime: the pinned crun behind Haskap's one-id step (harness.runtime.podman_one_id),
    # written beside the settings.
    cfg = tmp_path / "work" / "config" / "containers"
    assert f'crun = ["{cfg / "crun"}"]' in c
    assert f'{home / "bin" / "crun"} "$@"' in got["crun"]
    assert f'{cfg / "podman_one_id.py"}' in got["crun"] and "CHOWN" in got["podman_one_id.py"]
    assert f'network_config_dir = "{tmp_path / "work" / "networks"}"' in c
    s = got["storage.conf"]
    assert f'graphroot = "{tmp_path / "store" / "storage"}"' in s
    assert 'ignore_chown_errors = "true"' in s
    assert 'unqualified-search-registries = ["docker.io"]' in got["registries.conf"]
    # Its runtime state in its sandbox's own /run, at short paths the same for every run (a
    # Unix socket's path is under 108 bytes; Podman's database keeps the first it is given).
    assert 'tmp_dir = "/run/haskap/libpod/tmp"' in c and 'runroot = "/run/haskap/containers"' in s
    # Containers' own cgroups, given to Podman only where its sandbox could divide its own.
    assert got["cgroups.conf"] == '[containers]\ncgroups = "enabled"\n'
    # The runc step a kind node's containerd runs, beside the one-id step that binds it there.
    assert got["kind_runc.sh"] == podman_engine.KIND_RUNC_STEP.read_text(encoding="utf-8")


# The daemon's sandbox: Podman's XDG_RUNTIME_DIR (which the rootless network namespace keeps of
# /run) made in its fresh /run, its temporary files in its own /var/tmp on disk, the image
# store's database told the state's places, and its cgroup divided where it can be; its scope
# delegated to it.
def test_its_sandbox_keeps_its_state_at_short_places_and_may_divide_its_cgroup(tmp_path):
    spec = podman_engine.sandbox_spec(tmp_path / "home" / "x" / "y", tmp_path / "w",
                                      tmp_path / "s", tmp_path / "sock" / "p.sock",
                                      way_out=None, system=[], uid=1000, gid=1000)
    assert spec["env"]["XDG_RUNTIME_DIR"] == "/run/haskap" and spec["dirs"] == ["/run/haskap"]
    assert spec["env"]["TMPDIR"] == "/var/tmp"
    assert [str(tmp_path / "w" / "vartmp"), "/var/tmp"] in spec["at"]
    # The /tmp the run's jail is given as its own.
    assert [str(tmp_path / "w" / "tmp"), "/tmp"] in spec["at"]
    assert spec["libpod_db"] == {"path": str(tmp_path / "s" / "libpod" / "db.sql"),
                                 "TmpDir": "/run/haskap/libpod/tmp",
                                 "RunRoot": "/run/haskap/containers"}
    assert "cgroups" not in spec
    # Its namespace's loopback ports (its containers' published ports) beside its socket.
    assert spec["ports"] == str(tmp_path / "sock" / "ports.sock")
    given = podman_engine.sandbox_spec(tmp_path / "home" / "x" / "y", tmp_path / "w",
                                       tmp_path / "s", tmp_path / "sock" / "p.sock",
                                       way_out=None, system=[], uid=1000, gid=1000, cgroups=True)
    assert given["cgroups"] == {"conf": str(tmp_path / "w" / "config" / "containers" /
                                            "cgroups.conf")}
    scope = ["systemd-run", "--user", "--scope", "-p", "MemoryMax=10M", "--", "/usr/bin/env"]
    assert podman_engine._delegated(scope) == [
        "systemd-run", "--user", "--scope", "-p", "MemoryMax=10M", "-p", "Delegate=yes", "--",
        "/usr/bin/env"]


# An image store an earlier daemon recorded a run's work folder in (Podman keeps what its
# database recorded first over its settings): its database is told the short places before the
# daemon starts, nothing else in it changed; a store with no database yet is left alone.
def test_a_kept_store_is_told_the_short_places_before_the_daemon_starts(tmp_path):
    import sqlite3

    from harness.runtime import podman_sandbox

    db = tmp_path / "db.sql"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE DBConfig(ID INTEGER PRIMARY KEY NOT NULL, SchemaVersion INTEGER "
                "NOT NULL, OS TEXT NOT NULL, StaticDir TEXT NOT NULL, TmpDir TEXT NOT NULL, "
                "GraphRoot TEXT NOT NULL, RunRoot TEXT NOT NULL, GraphDriver TEXT NOT NULL, "
                "VolumeDir TEXT NOT NULL, CHECK (ID IN (1)))")
    con.execute("INSERT INTO DBConfig VALUES (1, 1, 'linux', '/s/libpod', '/old/run/libpod', "
                "'/s/storage', '/old/run/runroot', 'overlay', '/s/volumes')")
    con.commit()
    con.close()
    want = {"path": str(db), "TmpDir": "/run/haskap/libpod/tmp",
            "RunRoot": "/run/haskap/containers"}
    podman_sandbox._settle_db(want)
    got = sqlite3.connect(db).execute("SELECT * FROM DBConfig").fetchall()
    assert got == [(1, 1, "linux", "/s/libpod", "/run/haskap/libpod/tmp", "/s/storage",
                    "/run/haskap/containers", "overlay", "/s/volumes")]
    podman_sandbox._settle_db({**want, "path": str(tmp_path / "none.sql")})
    assert not (tmp_path / "none.sql").exists()


# The one-id step: a change of a file's owner is answered as done by the container's own
# seccomp filter, every other rule kept; a container with no filter keeps none.
def test_a_change_of_owner_is_answered_as_done_and_nothing_else_changes():
    from harness.runtime import podman_one_id

    spec = {"linux": {"seccomp": {"defaultAction": "SCMP_ACT_ERRNO", "syscalls": [
        {"names": ["read", "chown", "fchownat"], "action": "SCMP_ACT_ALLOW"},
        {"names": ["lchown"], "action": "SCMP_ACT_ALLOW"},
        {"names": ["ptrace"], "action": "SCMP_ACT_ERRNO"}]}}}
    got = podman_one_id.one_id(spec)["linux"]["seccomp"]
    assert got["defaultAction"] == "SCMP_ACT_ERRNO"
    assert {"names": ["read"], "action": "SCMP_ACT_ALLOW"} in got["syscalls"]
    assert {"names": ["ptrace"], "action": "SCMP_ACT_ERRNO"} in got["syscalls"]
    assert got["syscalls"][-1] == {"names": list(podman_one_id.CHOWN),
                                   "action": "SCMP_ACT_ERRNO", "errnoRet": 0}
    assert not any("chown" in n for r in got["syscalls"][:-1] for n in r["names"])
    assert podman_one_id.one_id({"linux": {}}) == {"linux": {}}
    assert podman_one_id.bundle_of(["--root", "/r", "create", "--bundle", "/b", "id"]) == "/b"
    assert podman_one_id.bundle_of(["--root", "/r", "start", "id"]) == ""


# A container or a command that asks for another user runs as the one id there is, its environment
# kept; one that asks for none is left as it is.
def test_another_user_is_the_one_id(tmp_path):
    from harness.runtime import podman_one_id

    asked = {"user": {"uid": 1000, "gid": 1000, "umask": 18, "additionalGids": [27]},
             "env": ["HOME=/home/agent"], "capabilities": {
                 "bounding": ["CAP_CHOWN"], "effective": ["CAP_CHOWN"], "ambient": ["CAP_KILL"]}}
    assert podman_one_id.one_user(json.loads(json.dumps(asked))) == {
        "user": {"uid": 0, "gid": 0, "umask": 18}, "env": ["HOME=/home/agent"],
        "capabilities": asked["capabilities"]}
    root = {"user": {"uid": 0, "gid": 0, "additionalGids": [1]},
            "capabilities": {"effective": ["CAP_CHOWN"]}}
    assert podman_one_id.one_user(json.loads(json.dumps(root))) == root
    # A command run in a container is read from the file crun is told.
    f = tmp_path / "process.json"
    f.write_text(json.dumps(asked), encoding="utf-8")
    args = ["--root", "/r", "exec", "--process", str(f), "--detach", "id"]
    assert podman_one_id.process_of(args) == str(f) and podman_one_id.bundle_of(args) == ""
    podman_one_id.rewrite(str(f), podman_one_id.one_user)
    assert json.loads(f.read_text(encoding="utf-8"))["user"] == {"uid": 0, "gid": 0, "umask": 18}


# A kind node (its root a kind node image's: /kind/version, the runc at /usr/local/sbin/runc)
# gets Haskap's runc step bound over its runc, its own runc's folder bound first where the step
# runs it, and a filter of its own answering a change of owner as done (kind starts it
# privileged: no filter); any other container, or a node with a filter, is otherwise unchanged.
def test_a_kind_node_gets_the_runc_step_and_owner_changes_answered(tmp_path):
    from harness.runtime import podman_one_id

    root = tmp_path / "bundle" / "rootfs"
    (root / "kind").mkdir(parents=True)
    (root / "kind" / "version").write_text("v1.37.0\n", encoding="utf-8")
    (root / "usr" / "local" / "sbin").mkdir(parents=True)
    (root / "usr" / "local" / "sbin" / "runc").write_bytes(b"\x7fELF")
    step = tmp_path / "kind_runc.sh"
    step.write_text("#!/bin/sh\n", encoding="utf-8")
    step.chmod(0o600)
    node = {"root": {"path": "rootfs"}, "mounts": [{"destination": "/proc", "type": "proc"}],
            "linux": {}}
    got = podman_one_id.kind_node(node, str(tmp_path / "bundle"), str(step))
    assert got["mounts"][0] == {"destination": "/proc", "type": "proc"}
    assert got["mounts"][1:] == [
        {"destination": "/usr/local/libexec/haskap", "type": "bind",
         "source": str(root / "usr" / "local" / "sbin"), "options": ["rbind", "ro", "rprivate"]},
        {"destination": "/usr/local/sbin/runc", "type": "bind", "source": str(step),
         "options": ["rbind", "ro", "rprivate"]}]
    assert got["linux"]["seccomp"] == {"defaultAction": "SCMP_ACT_ALLOW", "syscalls": [
        {"names": list(podman_one_id.CHOWN), "action": "SCMP_ACT_ERRNO", "errnoRet": 0}]}
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert step.stat().st_mode & 0o777 == 0o755
    # Once only.
    assert len(podman_one_id.kind_node(got, str(tmp_path / "bundle"), str(step))["mounts"]) == 3
    # A node with a filter keeps it (one_id's, its owner changes already answered).
    kept = {"root": {"path": str(root)}, "linux": {"seccomp": {"defaultAction": "X"}}}
    assert podman_one_id.kind_node(kept, "/", str(step))["linux"]["seccomp"] == {
        "defaultAction": "X"}
    # Not a kind node, or no step: unchanged.
    (root / "kind" / "version").unlink()
    other = {"root": {"path": str(root)}, "mounts": []}
    assert podman_one_id.kind_node(other, "/", str(step)) == {"root": {"path": str(root)},
                                                             "mounts": []}
    assert podman_one_id.kind_node(node, "/", str(tmp_path / "none")) is node


# Haskap's runc step in a kind node (injail/kind_runc.sh), on containerd's compact specs: a
# pod's /dev/pts loses its gid= (the tty group this namespace does not have), its process runs
# as 0:0 (an id it does not have otherwise), for `create --bundle` and `exec --process`; every
# argument reaches the node's own runc, and nothing else in the file changes.
def test_the_kind_runc_step_drops_the_tty_group_and_runs_as_the_one_id(tmp_path):
    import json

    real = tmp_path / "runc"
    real.write_text('#!/bin/sh\nfor a do printf "%s\\n" "$a"; done\n', encoding="utf-8")
    real.chmod(0o755)
    bundle = tmp_path / "b"
    bundle.mkdir()
    spec = {"ociVersion": "1.2.0", "process": {"user": {"uid": 65535, "gid": 65535,
                                                        "additionalGids": [65535, 5]},
                                               "args": ["/pause"], "cwd": "/"},
            "mounts": [{"destination": "/dev/pts", "type": "devpts", "source": "devpts",
                        "options": ["nosuid", "noexec", "newinstance", "ptmxmode=0666",
                                    "mode=0620", "gid=5"]},
                       {"destination": "/data", "type": "bind", "source": "/x",
                        "options": ["rbind", "gid=5"]},
                       {"destination": "/dev/pts2", "type": "devpts", "source": "devpts",
                        "options": ["gid=5", "newinstance"]}],
            "annotations": {"user": "gid=5"}}
    (bundle / "config.json").write_text(json.dumps(spec, separators=(",", ":")), encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HASKAP_KIND_REAL_RUNC": str(real)}
    args = ["--root", "/run/containerd/runc/k8s.io", "--systemd-cgroup", "create", "--bundle",
            str(bundle), "--pid-file", "p", "abc"]
    done = subprocess.run([str(podman_engine.KIND_RUNC_STEP), *args], env=env,
                          capture_output=True, text=True, timeout=30, check=True)
    assert done.stdout.splitlines() == args
    got = json.loads((bundle / "config.json").read_text(encoding="utf-8"))
    assert got["mounts"][0]["options"] == ["nosuid", "noexec", "newinstance", "ptmxmode=0666",
                                           "mode=0620"]
    assert got["mounts"][1] == spec["mounts"][1] and got["annotations"] == spec["annotations"]
    assert got["mounts"][2]["options"] == ["newinstance"]
    assert got["process"] == {**spec["process"], "user": {"uid": 0, "gid": 0,
                                                          "additionalGids": [0]}}
    proc = tmp_path / "process.json"
    proc.write_text('{"terminal":true,"user":{"uid":1000,"gid":1000},"args":["sh"]}', encoding="utf-8")
    subprocess.run([str(podman_engine.KIND_RUNC_STEP), "exec", "--process", str(proc), "abc"],
                   env=env, capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(proc.read_text(encoding="utf-8"))["user"] == {"uid": 0, "gid": 0}
    # Any other command: passed as it is, no file touched.
    other = subprocess.run([str(podman_engine.KIND_RUNC_STEP), "state", "abc"], env=env,
                           capture_output=True, text=True, timeout=30, check=True)
    assert other.stdout.splitlines() == ["state", "abc"]


# The daemon's sandbox serves its namespace's loopback ports on a Unix socket: a connection
# that names a port ("PORT\n") is joined to 127.0.0.1 there; one that names no port, or a port
# nothing listens on, is closed.
def test_the_sandbox_serves_its_loopback_ports_on_a_socket(tmp_path):
    from harness.runtime import podman_sandbox

    echo = socket.socket()
    echo.bind(("127.0.0.1", 0))
    echo.listen(4)
    port = echo.getsockname()[1]

    def answer():
        c, _ = echo.accept()
        c.sendall(b"echo:" + c.recv(100))
        c.close()

    threading.Thread(target=answer, daemon=True).start()
    path = str(tmp_path / "ports.sock")
    podman_sandbox._serve_ports(path)

    def ask(head: bytes) -> bytes:
        c = unix_client.connect(path, 10)
        c.sendall(head)
        got = b""
        while (d := c.recv(100)):
            got += d
        c.close()
        return got

    assert ask(f"{port}\nhello".encode()) == b"echo:hello"
    assert ask(b"nope\n") == b""
    echo.close()
    assert ask(f"{port}\nhello".encode()) == b""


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
        self.srv = winsock_unix.unix_listen(str(path), 32)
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
                                    'ENTRYPOINT ["/catatonit", "--version"]\n', encoding="utf-8")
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
        # A folder the run's jail makes in its /tmp (the engine's ``tmp``) is that folder to a
        # container given it, not a new empty one.
        assert eng.tmp.stat().st_mode & 0o777 == 0o700
        (eng.tmp / "mine").mkdir()
        (eng.tmp / "mine" / "there.txt").write_text("x", encoding="utf-8")
        c = _docker(eng, "create", "--name", "given", "-v", "/tmp/mine:/given", "haskap/tiny:1")
        assert c.returncode == 0, (c.stdout, c.stderr, eng.tail())
        no = _docker(eng, "create", "-v", "/tmp/mine/there.txt/none:/given", "haskap/tiny:1")
        assert no.returncode != 0, "a path under the jail's own file was made up"
        # With no way out, a pull reaches nothing.
        p = _docker(eng, "pull", "busybox:1.37.0", timeout=120)
        assert p.returncode != 0
    finally:
        eng.close()
    assert not eng.tmp.exists()


# An image whose own user is not root, and one asked for by name: the container and a command run in
# it start, with that user's folder, and can write what is theirs.
@pytest.mark.skipif(not _ready() or not Path("/usr/bin/busybox").is_file(),
                    reason="the pinned Podman, Docker CLI, bwrap, a memory limit or a static "
                           "busybox is not here")
def test_a_container_of_another_user_runs_on_the_one_id(tmp_path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    shutil.copy2("/usr/bin/busybox", ctx / "busybox")
    (ctx / "Dockerfile").write_text(
        'FROM scratch\nCOPY busybox /bin/busybox\nRUN ["/bin/busybox", "--install", "-s", "/bin"]\n'
        'RUN ["/bin/busybox", "sh", "-c", "mkdir -p /etc /home/agent && '
        'echo agent:x:1000:1000::/home/agent:/bin/sh > /etc/passwd && chown 1000 /home/agent"]\n'
        "USER agent\n", encoding="utf-8")
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store", way_out=None,
                                     writable=[tmp_path], socket_dir=Path("/tmp"))
    look = ["sh", "-c", 'echo x > "$HOME/mine" && echo "$HOME"']
    try:
        b = _docker(eng, "build", "-t", "haskap/agent:1", str(ctx))
        assert b.returncode == 0, (b.stdout[-2000:], b.stderr[-2000:], eng.tail())
        for asked in ((), ("--user", "agent"), ("--user", "1000:1000")):
            r = _docker(eng, "run", "--rm", *asked, "haskap/agent:1", *look)
            assert r.returncode == 0, (asked, r.stdout, r.stderr, eng.tail())
            assert r.stdout.split() == ["/home/agent"], (asked, r.stdout)
        c = _docker(eng, "run", "-d", "--name", "kept", "haskap/agent:1", "sleep", "60")
        assert c.returncode == 0, (c.stdout, c.stderr, eng.tail())
        for asked in ((), ("--user", "agent")):
            r = _docker(eng, "exec", *asked, "kept", *look)
            assert r.stdout.split() == ["/home/agent"], (
                asked, r.stdout, r.stderr, eng.tail())
        # What is taken away for the container stays away: that user gets nothing back.
        r = _docker(eng, "run", "--rm", "--user", "agent", "--cap-drop=ALL", "haskap/agent:1",
                    "grep", "CapEff", "/proc/self/status")
        assert r.stdout.split() == ["CapEff:", "0" * 16], (r.stdout, r.stderr, eng.tail())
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
    env = broker._daemon_env()
    # (and the pinned CLI and kind behind Haskap's docker shim, where they are installed)
    assert {k: v for k, v in env.items()
            if k not in ("HASKAP_DOCKER_CLI", "HASKAP_KIND_CLI")} == {
        "DOCKER_HOST": "unix:///run/haskap-docker.sock",
        "CONTAINER_HOST": "unix:///run/haskap-docker.sock", "DOCKER_BUILDKIT": "0",
        "KIND_EXPERIMENTAL_PROVIDER": "podman",
        # The way out as containers reach it: a build's proxy (injail/docker_user.sh).
        "HASKAP_CONTAINER_PROXY": "http://169.254.1.3:3128"}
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
                                   'ENTRYPOINT ["/catatonit", "--version"]\n', encoding="utf-8")
    (ptmp := tmp_path / "ptmp").mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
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
# way out: `kind create cluster` completes (its node's pods start: Haskap's runc step in the
# node, podman_one_id.kind_node), a pod of a small pinned image runs to Succeeded, and kubectl
# in the jail (the node's own, copied out with `docker cp`) reaches the API server at the
# kubeconfig's 127.0.0.1 port (injail/daemon_ports.py through the daemon's ports socket).
BUSYBOX = ("docker.io/library/busybox:1.37.0@sha256:"
           "66a6306db78bf2dbf3487f293aa8d6990d8e506fdffab9cc43fe422becf886e4")


@pytest.mark.skipif(not _tob_ready() or not _online(),
                    reason="trail-of-bits-skills or the daemon is not installed, or no network "
                           "is named for this check")
def test_kind_creates_a_cluster_whose_pod_runs_and_kubectl_reaches_it(tmp_path):
    (ptmp := tmp_path / "ptmp").mkdir()
    way = _WayOut(ptmp / "relay.sock")
    try:
        proc = _tob_jailed(tmp_path, (
            "kind version; timeout 900 kind create cluster --name haskap --wait 120s; "
            "rc=$?; echo kind-exit=$rc; kind get clusters; "
            "if [ $rc = 0 ]; then "
            "docker cp haskap-control-plane:/usr/bin/kubectl \"$HOME/kubectl\"; "
            "k=\"$HOME/kubectl\"; grep server: \"$HOME/.kube/config\"; "
            "$k get nodes --no-headers; "
            f"$k run hi --image={BUSYBOX} --restart=Never -- echo hi; "
            "$k wait --for=jsonpath='{.status.phase}'=Succeeded pod/hi --timeout=180s "
            "&& echo pod-succeeded; $k logs hi | sed 's/^/pod-said=/'; "
            "$k get pods -A --no-headers; fi; "
            "kind delete cluster --name haskap >/dev/null 2>&1; exit $rc"), timeout=1500)
    finally:
        way.close()
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0 and "kind-exit=0" in out, out[-4000:]
    # Its node image came through the run's way out.
    assert any(h.endswith("docker.io") for h in way.asked), (way.asked, out[-3000:])
    assert "haskap" in proc.stdout
    # kubectl in the jail reached the API server at the kubeconfig's loopback port.
    assert "server: https://127.0.0.1:" in proc.stdout, out[-3000:]
    assert "haskap-control-plane   Ready" in proc.stdout, out[-3000:]
    assert "pod-succeeded" in proc.stdout and "pod-said=hi" in proc.stdout, out[-3000:]


# What an orchestrator's agent containers are given beside its writable places (an
# AI-Scientist agent in its container): the run's read-only places, read-only, and the run's
# service sockets at the jail's own paths. A container started as upstream starts its agents
# (--user this account) writes the run's writable place, reads but cannot change a read-only
# one, and finds the socket where the run's programs look for it.
@pytest.mark.skipif(not _ready() or not os.path.isfile("/usr/bin/busybox"),
                    reason="the pinned Podman or Docker CLI, or a static busybox, is not here")
def test_a_container_gets_the_runs_read_only_places_and_its_sockets(tmp_path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    shutil.copy2("/usr/bin/busybox", ctx / "busybox")
    (ctx / "Dockerfile").write_text("FROM scratch\nCOPY busybox /bin/busybox\n"
                                    'ENTRYPOINT ["/bin/busybox"]\n', encoding="utf-8")
    w, ro = tmp_path / "w", tmp_path / "ro"
    w.mkdir()
    ro.mkdir()
    (ro / "f").write_text("pinned\n", encoding="utf-8")
    sock = tmp_path / "s.sock"
    srv = winsock_unix.unix_listen(str(sock), 1)
    inside = "/run/haskap-risk.sock"
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store", way_out=None,
                                     writable=[w, ctx], readable=[ro],
                                     sockets=[(sock, inside)], socket_dir=Path("/tmp"))
    try:
        b = _docker(eng, "build", "-t", "haskap/bb:1", str(ctx))
        assert b.returncode == 0, (b.stdout[-2000:], b.stderr[-2000:], eng.tail())
        script = (f"echo hi > {w}/out && cat {ro}/f && "
                  f"(touch {ro}/x 2>/dev/null && echo wrote-ro || echo ro-refused) && "
                  f"[ -S {inside} ] && echo socket-there")
        # (Container root is this account here: the daemon maps this one id. Haskap's docker
        # shim gives this account's own --user as 0:0, harness's docker_shim test.)
        r = _docker(eng, "run", "--rm", "--user", "0:0",
                    "-v", f"{w}:{w}", "-v", f"{ro}:{ro}:ro", "-v", f"{inside}:{inside}",
                    "haskap/bb:1", "sh", "-c", script)
        assert r.returncode == 0, (r.stdout, r.stderr, eng.tail())
        assert r.stdout.split() == ["pinned", "ro-refused", "socket-there"], r.stdout
        assert (w / "out").read_text(encoding="utf-8") == "hi\n" and (w / "out").stat().st_uid == os.getuid()
    finally:
        eng.close()
        srv.close()


# The GPU for an entry that takes one: its device nodes bound into the daemon's sandbox with the
# computer's CDI specs (read-only), so its containers' --gpus finds them; none without devices.
def test_the_daemons_sandbox_takes_the_gpus_devices_and_cdi_specs(tmp_path):
    from harness.runtime import podman_engine

    spec = podman_engine.sandbox_spec(tmp_path / "home" / "x" / "y", tmp_path / "w",
                                      tmp_path / "s", tmp_path / "sock" / "p.sock",
                                      way_out=None, devices=["/dev/nvidia0", "/dev/dri"],
                                      system=[], uid=1000, gid=1000)
    assert spec["devices"] == ["/dev/nvidia0", "/dev/dri"]
    assert all(d in ("/etc/cdi", "/var/run/cdi") for d in spec["cdi"])
    none = podman_engine.sandbox_spec(tmp_path / "home" / "x" / "y", tmp_path / "w",
                                      tmp_path / "s", tmp_path / "sock" / "p.sock",
                                      way_out=None, system=[], uid=1000, gid=1000)
    assert none["devices"] == [] and none["cdi"] == []


def _busybox_image(eng, ctx: Path, *, page: str = "") -> None:
    ctx.mkdir(exist_ok=True)
    shutil.copy2("/usr/bin/busybox", ctx / "busybox")
    (ctx / "index.html").write_text(page or "hi\n", encoding="utf-8")
    (ctx / "Dockerfile").write_text("FROM scratch\nCOPY busybox /bin/busybox\n"
                                    "COPY index.html /www/index.html\n"
                                    'ENTRYPOINT ["/bin/busybox"]\n', encoding="utf-8")
    b = _docker(eng, "build", "-q", "-t", "haskap/bb:1", str(ctx))
    assert b.returncode == 0, (b.stdout[-2000:], b.stderr[-2000:], eng.tail())


# A place the run may only read (an installation, a pinned program, Haskap's own helpers) is the person's own file on
# this computer: no container it is given to writes there, asked for as read-only or not, with every power Docker
# has; and each starts and reads it. A writable place inside one stays writable.
@pytest.mark.skipif(not _ready() or not os.path.isfile("/usr/bin/busybox"),
                    reason="the pinned Podman or Docker CLI, or a static busybox, is not here")
def test_no_container_writes_in_a_place_its_run_may_only_read(tmp_path):
    ro, w = tmp_path / "helpers", tmp_path / "helpers" / "w"
    w.mkdir(parents=True)
    (ro / "helper.py").write_text("Haskap's own\n", encoding="utf-8")
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store", way_out=None,
                                     writable=[w, tmp_path / "ctx"], readable=[ro], socket_dir=Path("/tmp"))
    try:
        _busybox_image(eng, tmp_path / "ctx")
        change = "cat /ro/helper.py; echo changed >> /ro/helper.py; "
        for how, at in (((), "/ro"), (("--privileged",), "/ro"), ((), "/ro:ro"),
                        (("--cap-add", "ALL", "--security-opt", "seccomp=unconfined"), "/ro:rw")):
            r = _docker(eng, "run", "--rm", "--user", "0:0", *how, "-v", f"{ro}:{at}", "haskap/bb:1", "sh", "-c",
                        f"{change} mount -o remount,rw,bind /ro; {change} umount /ro; {change} true")
            assert "Haskap's own" in r.stdout, (how, r.stdout, r.stderr, eng.tail())
            assert (ro / "helper.py").read_text(encoding="utf-8") == "Haskap's own\n", (how, r.stderr)
        r = _docker(eng, "run", "--rm", "--user", "0:0", "-v", f"{w}:/w", "haskap/bb:1", "sh", "-c", "echo hi > /w/f")
        assert r.returncode == 0 and (w / "f").read_text(encoding="utf-8") == "hi\n", r.stderr
    finally:
        eng.close()


# What kind's node is started with, on a daemon whose work folder is at a run's long path: a
# container on a network the run creates with a port published on the daemon's loopback (its
# API server's 127.0.0.1 port) starts, and answers there and by its name on that network
# (rootlessport's socket and conmon's terminal socket are at short paths); a container with a
# terminal starts; and a container has a cgroup of its own, its limits applied there. (The
# client and the terminal container start before the network: Podman 6.1.4's service may start
# a container after a rootless network's setup in a thread left in that network's mount
# namespace, fixed in Podman 6.2.0's "rootlessnetns: do not pool the unshared thread".)
@pytest.mark.skipif(not _ready() or not os.path.isfile("/usr/bin/busybox"),
                    reason="the pinned Podman or Docker CLI, or a static busybox, is not here")
def test_a_container_on_a_created_network_publishes_its_port_and_has_its_own_cgroup(tmp_path):
    work = tmp_path / ("a-run-folder-" + "x" * 60) / "container-daemon" / "trail-of-bits-skills"
    # (a path rootlessport's socket under the old tmp_dir could not have had)
    assert len(str(work / "libpod" / "rootlessport123456789" / ".bp.sock")) > 107
    eng = podman_engine.PodmanEngine(work, tmp_path / "store", way_out=None,
                                     writable=[tmp_path / "ctx"], socket_dir=Path("/tmp"))
    try:
        _busybox_image(eng, tmp_path / "ctx", page="hello-from-a\n")
        c = _docker(eng, "run", "-d", "--name", "client", "--network", "host", "--memory", "64m",
                    "haskap/bb:1", "sleep", "600", timeout=120)
        assert c.returncode == 0, (c.stdout, c.stderr, eng.tail())
        t = _docker(eng, "run", "-d", "-t", "--name", "tty", "haskap/bb:1", "sleep", "600",
                    timeout=120)
        assert t.returncode == 0, (t.stdout, t.stderr, eng.tail())
        n = _docker(eng, "network", "create", "kindlike")
        assert n.returncode == 0, (n.stdout, n.stderr, eng.tail())
        a = _docker(eng, "run", "-d", "--name", "a", "--network", "kindlike",
                    "-p", "127.0.0.1:18563:80", "haskap/bb:1", "httpd", "-f", "-p", "80",
                    "-h", "/www", timeout=120)
        assert a.returncode == 0, (a.stdout, a.stderr, eng.tail())
        ps = _docker(eng, "ps", "--format", "{{.Names}} {{.Ports}}")
        assert "a 127.0.0.1:18563->80/tcp" in ps.stdout, (ps.stdout, eng.tail())
        get = "env -u http_proxy -u HTTP_PROXY wget -qO- -T 10 http://{}/"
        r = _docker(eng, "exec", "client", "/bin/busybox", "sh", "-c", get.format("127.0.0.1:18563"))
        assert r.stdout == "hello-from-a\n", (r.stdout, r.stderr, eng.tail())
        r = _docker(eng, "exec", "a", "/bin/busybox", "sh", "-c", get.format("a:80"))
        assert r.stdout == "hello-from-a\n", (r.stdout, r.stderr, eng.tail())
        r = _docker(eng, "exec", "client", "/bin/busybox", "cat", "/proc/self/cgroup",
                    "/sys/fs/cgroup/memory.max")
        assert r.stdout.split() == ["0::/", str(64 * 1024 * 1024)], (r.stdout, r.stderr)
    finally:
        eng.close()


# One entry's image store kept between runs, each run's daemon in a work folder of its own (a
# new run's folder): the second daemon starts on it and runs what the first built.
@pytest.mark.skipif(not _ready() or not os.path.isfile("/usr/bin/busybox"),
                    reason="the pinned Podman or Docker CLI, or a static busybox, is not here")
def test_a_kept_image_store_serves_the_next_runs_daemon(tmp_path):
    store = tmp_path / "store"
    first = podman_engine.PodmanEngine(tmp_path / "run1" / "work", store, way_out=None,
                                       writable=[tmp_path / "ctx"], socket_dir=Path("/tmp"))
    try:
        _busybox_image(first, tmp_path / "ctx")
    finally:
        first.close()
    second = podman_engine.PodmanEngine(tmp_path / "run2" / "work", store, way_out=None,
                                        socket_dir=Path("/tmp"))
    try:
        r = _docker(second, "run", "--rm", "haskap/bb:1", "echo", "kept")
        assert r.stdout == "kept\n", (r.stdout, r.stderr, second.tail())
    finally:
        second.close()


# Two steps of one entry at the same time (a run's routes, or two runs): each has a daemon of its
# own on the entry's one image store, and neither's start or end disturbs the other's containers.
@pytest.mark.skipif(not _ready() or not os.path.isfile("/usr/bin/busybox"),
                    reason="the pinned Podman or Docker CLI, or a static busybox, is not here")
def test_two_daemons_at_once_do_not_disturb_each_other(tmp_path):
    store = tmp_path / "store"
    first = podman_engine.PodmanEngine(tmp_path / "a" / "work", store, way_out=None,
                                       writable=[tmp_path / "ctx"], socket_dir=Path("/tmp"))
    second = None
    try:
        _busybox_image(first, tmp_path / "ctx")
        up = _docker(first, "run", "-d", "--name", "same", "haskap/bb:1", "sleep", "300")
        assert up.returncode == 0, (up.stderr, first.tail())
        second = podman_engine.PodmanEngine(tmp_path / "b" / "work", store, way_out=None,
                                            socket_dir=Path("/tmp"))
        # The second has the entry's image, and may use the same container name.
        r = _docker(second, "run", "--name", "same", "haskap/bb:1", "echo", "second")
        assert r.stdout == "second\n", (r.stdout, r.stderr, second.tail())
        assert _docker(second, "ps", "-aq").stdout.count("\n") == 1
        still = _docker(first, "exec", "same", "/bin/busybox", "echo", "first")
        assert still.stdout == "first\n", (still.stdout, still.stderr, first.tail())
        second.close()
        assert not (tmp_path / "b" / "work" / "store").exists()
        still = _docker(first, "exec", "same", "/bin/busybox", "echo", "first")
        assert still.stdout == "first\n", (still.stdout, still.stderr, first.tail())
    finally:
        if second is not None:
            second.close()
        first.close()


# A run kept under /var/tmp, which the daemon's sandbox has a folder of its own at: the run's
# places are still seen there.
@pytest.mark.skipif(not _ready(), reason="the pinned Podman, Docker CLI or a memory limit is not here")
def test_the_daemon_starts_for_a_run_kept_under_var_tmp(tmp_path):
    import tempfile

    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="haskap-pe-") as at:
        eng = podman_engine.PodmanEngine(Path(at) / "work", tmp_path / "store", way_out=None,
                                         socket_dir=Path("/tmp"))
        try:
            assert _docker(eng, "version").returncode == 0, eng.tail()
        finally:
            eng.close()


# A daemon whose Haskap ends without closing it (killed, or out of memory) ends too, with its sandbox
# and what runs in it: nothing of a run is left at work on the computer.
@pytest.mark.skipif(not _ready(), reason="the pinned Podman, Docker CLI or a memory limit is not here")
def test_the_daemon_ends_when_haskap_is_killed(tmp_path):
    import signal
    import time

    haskap = ("import time\nfrom pathlib import Path\nfrom harness.runtime import podman_engine\n"
              f"at = Path({str(tmp_path)!r})\n"
              "eng = podman_engine.PodmanEngine(at / 'work', at / 'store', way_out=None)\n"
              "print(eng.proc.pid, flush=True)\ntime.sleep(600)\n")
    started = subprocess.Popen(
        [sys.executable, "-c", haskap],
        cwd=Path(__file__).resolve().parents[2], stdout=subprocess.PIPE, text=True)
    daemon = int(started.stdout.readline())
    spec = str(tmp_path / "work" / "sandbox.json").encode()

    # Returns: The processes of its sandbox still there, by its spec's name in their command line.
    def left() -> list[int]:
        out = []
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                try:
                    if spec in (p / "cmdline").read_bytes():
                        out.append(int(p.name))
                except OSError:
                    continue
        return out

    try:
        assert daemon in left()
        started.send_signal(signal.SIGKILL)
        started.wait(20)
        until = time.monotonic() + 40
        while left() and time.monotonic() < until:
            time.sleep(0.3)
        assert left() == []
    finally:
        started.kill()
        started.stdout.close()
        for pid in left():
            os.kill(pid, signal.SIGKILL)


# What an earlier run's containers left in the entry's image store, which they could write: a database
# whose journal names a file of the person's as SQLite's to remove, and a link to one in the place of
# Haskap's lock. Neither file is touched by the next daemon's start.
@pytest.mark.skipif(not sys.platform.startswith("linux") or shutil.which("bwrap") is None,
                    reason="the daemon's sandbox is Linux namespaces")
def test_an_earlier_runs_store_changes_no_file_of_the_persons(tmp_path):
    import sqlite3
    import struct

    from harness.runtime import host_view, podman_sandbox

    person, store, work = tmp_path / "me", tmp_path / "store", tmp_path / "work"
    for d in (person, store / "libpod", work / "root", work / "vartmp", work / "tmp",
              tmp_path / "sock", tmp_path / "release/usr/local"):
        d.mkdir(parents=True)
    theirs = person / "thesis.txt"
    theirs.write_text("years of work\n", encoding="utf-8")
    db = store / "libpod" / "db.sql"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE DBConfig(TmpDir TEXT, RunRoot TEXT)")
    con.execute("INSERT INTO DBConfig VALUES ('/old', '/old')")
    con.commit()
    con.close()
    # (SQLite's format: a journal's header, then the record naming the journal of several databases.)
    magic, name = bytes.fromhex("d9d505f920a163d7"), str(theirs).encode()
    head = magic + struct.pack(">5I", 0, 0, db.stat().st_size // 4096, 512, 4096)
    (store / "libpod" / "db.sql-journal").write_bytes(
        head.ljust(512, b"\0") + struct.pack(">I", (1 << 30) // 4096 + 1) + name
        + struct.pack(">2I", len(name), sum(name)) + magic)
    spec = podman_engine.sandbox_spec(
        tmp_path / "release/usr/local", work, store, tmp_path / "sock" / "podman.sock",
        way_out=None, system=podman_engine._system(host_view.runtime_args()), uid=os.getuid(),
        gid=os.getgid())
    (work / "sandbox.json").write_text(json.dumps({**spec, "argv": ["/bin/true"]}), encoding="utf-8")
    ran = subprocess.run(["/usr/bin/python3", "-I", podman_sandbox.__file__,
                          str(work / "sandbox.json")], capture_output=True, text=True, timeout=60,
                         check=False)
    assert ran.returncode == 0, ran.stderr
    assert theirs.read_text(encoding="utf-8") == "years of work\n"
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT * FROM DBConfig").fetchall() == [
            (podman_engine.TMP_DIR, podman_engine.RUN_ROOT)]
    (store / podman_engine.LOCK).symlink_to(person / "new.txt")
    podman_engine._own_lock(store).close()
    assert (store / podman_engine.LOCK).is_file() and not (store / podman_engine.LOCK).is_symlink()
    assert [p.name for p in person.iterdir()] == ["thesis.txt"]


# A program of a run's jail that starts containers of its own, on the daemon Haskap runs beside it: what its jail
# sees empty (hidden) or may only read (sealed) in the folders it writes is the same to a container given those
# folders, however it is given them and with every power Docker has.
@pytest.mark.skipif(not _ready() or not os.path.isfile("/usr/bin/busybox"),
                    reason="the pinned Podman or Docker CLI, or a static busybox, is not here")
def test_a_container_is_behind_the_covers_of_its_runs_jail(tmp_path, monkeypatch):
    import yaml

    from harness.entries import broker, install
    from harness.paths import harness_root
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_agent_jails import _entry_dir
    from tests.entries.test_manifest_and_registry import _m

    co, inst, work, ptmp = (tmp_path / n for n in ("co", "inst", "run", "p"))
    for d in (co / "adapters", inst, work / "home/hooks", work / "home/secret", ptmp):
        d.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    _entry_dir(co, "echo-agent", _m(compute={"platforms": [install.platform_key()]},
                                    sandbox={"needs": ["container-daemon"]}), "RUNNER = None\n", {})
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    (work / "home/hooks/check").write_text("asks Haskap\n", encoding="utf-8")
    (work / "home/secret/key").write_text("not for it\n", encoding="utf-8")
    ctx = work / "ctx"
    ctx.mkdir()
    shutil.copy2("/usr/bin/busybox", ctx / "busybox")
    (ctx / "Dockerfile").write_text("FROM scratch\nCOPY busybox /bin/busybox\nENTRYPOINT [\"/bin/busybox\"]\n",
                                    encoding="utf-8")
    (work / "try").write_text(
        "cat /w/home/secret/key; echo changed > /w/home/hooks/check; mv /w/home /w/away; "
        "umount /w/home/hooks; umount /w/home/secret; mount -o remount,rw /w/home/hooks; "
        "cat /w/home/secret/key; echo changed > /w/home/hooks/check; echo hi >> /w/home/own\n", encoding="utf-8")
    script = f"docker build -q -t haskap/bb:1 {ctx} >/dev/null || exit 9\n" + "".join(
        f"docker run --rm --user 0:0 {how} haskap/bb:1 sh /w/try\n" for how in (
            f"-v {work}:/w", f"--privileged -v {work}:/w", "--privileged -v " + f"{work}:/w:rshared",
            f"--privileged --mount type=bind,src={work},dst=/w,bind-recursive=disabled"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[work], base=co)
    got = b._launch({"entry": "echo-agent", "plan": {
        "argv": ["/bin/sh", "-c", script], "env": {"HOME": str(work), "DOCKER_BUILDKIT": "0"},
        "chdir": str(work), "ro": [str(inst)], "rw": [str(work)],
        "hidden": [str(work / "home/secret")], "sealed": [str(work / "home/hooks")]}})
    try:
        ran = subprocess.run(got.cmd(), env={**subprocess_env(got.env, harness_tools=False), **got.tokens},
                             capture_output=True, text=True, timeout=300, check=False)
        said = ran.stdout + ran.stderr
        assert "not for it" not in said, said
        assert (work / "home/hooks/check").read_text(encoding="utf-8") == "asks Haskap\n", said
        assert (work / "home/own").read_text(encoding="utf-8").startswith("hi\nhi\n"), said
    finally:
        got.unmake()


# A program of another jail puts a link to the person's folder in the place of one the daemon is given, once that
# is checked: the daemon does not start with it.
@pytest.mark.skipif(not _ready(), reason="the pinned Podman or Docker CLI is not here")
def test_a_folder_swapped_as_the_daemon_starts_is_not_given_to_it(tmp_path, monkeypatch):
    work, mine = tmp_path / "run" / "work", tmp_path / "mine"
    work.mkdir(parents=True)
    mine.mkdir()
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store", way_out=None, writable=[work],
                                     socket_dir=Path("/tmp"), begin=False)
    argv = podman_engine.PodmanEngine._argv

    def swapped(self, *a, **k):
        work.rename(tmp_path / "run" / "moved")
        work.symlink_to(mine)
        return argv(self, *a, **k)

    monkeypatch.setattr(podman_engine.PodmanEngine, "_argv", swapped)
    with pytest.raises(podman_engine.DaemonError, match="changed while the sandbox was made"):
        eng.begin(covers=[("--tmpfs", str(work / "hidden"))], shared=[tmp_path / "run"])
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store", way_out=None, writable=[work],
                                     socket_dir=Path("/tmp"), begin=False)
    with pytest.raises(podman_engine.DaemonError, match="changed meanwhile"):
        eng.begin(shared=[tmp_path / "run"])
    assert not list(mine.iterdir())
