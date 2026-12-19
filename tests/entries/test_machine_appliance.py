# tests/entries/test_machine_appliance.py
# Purpose: The machine-appliance sandbox need (harness.entries.needs "machine-appliance"): an
#   entry whose upstream containers run as several non-root users (which Haskap's single-UID
#   daemon cannot give) runs its appliance on a MACHINE's own real Docker. The machine's agent
#   pulls the appliance's pinned images there by digest (remote_agent._start_appliance), and that
#   daemon's socket is bound into the entry's jail (remote._map_mounts) so the entry's launcher
#   drives it. Unit checks of the plumbing (the request the agent gets, the pull commands, the
#   socket remap), then one real end-to-end run through harness.entries.remote on this computer's
#   own Docker (LocalTransport), skipped where bubblewrap or Docker is not usable here.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from harness.entries import remote, remote_agent
from harness.runtime import jail
from tests.entries.test_run_entry import _bwrap_works

# A small image, pinned by its index digest (immutable: the digest names exactly this content).
ALPINE = "alpine"
ALPINE_DIGEST = "sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"


# ----------------------------------------------------------------------------- unit: the plumbing

def test_appliance_request_names_the_images_and_the_machine_daemon():
    # remote._appliance_request tells the agent which images to pull and on which daemon (the
    # machine's own, from its probe), and whether the appliance has egress (which needs the run to
    # have a way out). The way-out socket itself is filled by _run.
    launch = SimpleNamespace(
        appliance={"images": {ALPINE: ALPINE_DIGEST}, "socket": "/stand.sock",
                   "egress": True, "proxy_port": 18080, "way_out_here": "/home/proxy.sock"})
    machine = SimpleNamespace(probe=lambda: {"docker": "/run/docker.sock"})
    req = remote._appliance_request(machine, launch, "/r/runs/x")
    assert req == {"images": {ALPINE: ALPINE_DIGEST}, "docker_host": "/run/docker.sock",
                   "egress": True, "way_out": "", "proxy_port": 18080}
    # No way out from home => the appliance has no egress to relay, even if it asked for it.
    launch.appliance["way_out_here"] = ""
    assert remote._appliance_request(machine, launch, "/r/runs/x")["egress"] is False


def test_start_appliance_pulls_every_image_by_digest_on_the_machine_daemon(monkeypatch):
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw.get("env", {}).get("DOCKER_HOST")))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(remote_agent.subprocess, "run", fake_run)
    remote_agent._start_appliance({"images": {ALPINE: ALPINE_DIGEST,
                                              "ghcr.io/x/y": "sha256:" + "a" * 64},
                                   "docker_host": "/run/docker.sock"})
    # Each image pulled by "ref@digest", with DOCKER_HOST pointed at the machine's daemon.
    pulled = {argv[3] for argv, _host in calls if argv[:3] == ["docker", "pull", "--quiet"]}
    assert pulled == {f"{ALPINE}@{ALPINE_DIGEST}", "ghcr.io/x/y@sha256:" + "a" * 64}
    assert all(host == "unix:///run/docker.sock" for _argv, host in calls)


def test_start_appliance_refuses_when_an_image_will_not_pull(monkeypatch):
    monkeypatch.setattr(remote_agent.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no such tag"))
    with pytest.raises(RuntimeError, match="could not pull"):
        remote_agent._start_appliance({"images": {ALPINE: ALPINE_DIGEST},
                                       "docker_host": "/run/docker.sock"})


@pytest.mark.skipif(sys.platform == "win32", reason="an appliance runs on a Linux machine")
def test_map_mounts_binds_the_machines_own_docker_socket(monkeypatch):
    # The jail's stand-in for the appliance socket is remapped to the machine's real daemon socket
    # (what its probe reports), not shipped as a tree.
    stand = "/tmp/appliance-stand.sock"
    launch = SimpleNamespace(
        entry_name="A", daemon=None, engine=None, stack=None, risk=None, tunnels=(),
        writable=[], keys=None,
        appliance={"images": {}, "socket": stand},
        spec=SimpleNamespace(mounts=(("--bind", stand, "/run/haskap-docker.sock"),)))
    machine = SimpleNamespace(probe=lambda: {"docker": "/var/run/docker.sock", "root": "/r"})
    plan = remote._map_mounts(machine, launch, "/r/runs/x")
    assert ("--bind", "/var/run/docker.sock", "/run/haskap-docker.sock") in plan.mounts


@pytest.mark.skipif(sys.platform == "win32", reason="an appliance runs on a Linux machine")
def test_appliance_egress_relay_carries_tcp_to_the_way_out_socket(tmp_path):
    # The relay (what the agent starts for an appliance with egress) carries a container's TCP
    # connection to the run's way-out Unix socket, so its model calls and egress ride the run's one
    # way out. Here a stand-in way out answers on the Unix socket; a client reaches it through the
    # relay's TCP port.
    import socket

    way = str(tmp_path / "way.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(way)
    srv.listen(8)
    seen = []

    def answer() -> None:
        conn, _ = srv.accept()
        seen.append(conn.recv(4096))
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        conn.close()

    threading.Thread(target=answer, daemon=True).start()
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    remote_agent._appliance_egress_relay(port, way)
    client = socket.create_connection(("127.0.0.1", port), timeout=10)
    client.sendall(b"POST /chat/completions HTTP/1.1\r\nHost: haskap\r\n\r\n")
    reply = client.recv(4096)
    client.close()
    assert b"200 OK" in reply
    assert seen and b"/chat/completions" in seen[0]


# ---------------------------------------------------------------------- end-to-end on this Docker

def _docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        p = subprocess.run(["docker", "pull", "--quiet", f"{ALPINE}@{ALPINE_DIGEST}"],
                           capture_output=True, timeout=300, check=False)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.mark.skipif(not _docker_ok(), reason="Docker is not usable here")
@pytest.mark.skipif(sys.platform == "win32", reason="an appliance runs on a Linux machine")
def test_a_container_reaches_the_egress_relay_through_the_host_gateway(tmp_path):
    # An appliance's container reaches the run's way out through the machine's host gateway, where
    # the agent's relay carries it to the way-out socket. Here a stand-in way out answers on the
    # Unix socket; a real Alpine container reaches it at host.docker.internal:<relay port>.
    import socket
    import threading

    way = str(tmp_path / "way.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(way)
    srv.listen(8)
    hit = threading.Event()

    def answer() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\npong\n")
            conn.close()
            hit.set()

    threading.Thread(target=answer, daemon=True).start()
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("0.0.0.0", 0))
    port = probe.getsockname()[1]
    probe.close()
    remote_agent._appliance_egress_relay(port, way)
    out = subprocess.run(
        ["docker", "run", "--rm", "--add-host", "host.docker.internal:host-gateway",
         f"{ALPINE}@{ALPINE_DIGEST}", "wget", "-qO-", "-T", "20",
         f"http://host.docker.internal:{port}/chat/completions"],
        capture_output=True, text=True, timeout=120, check=False)
    assert hit.is_set(), f"the relay never reached the way out: {out.stderr}"
    assert "pong" in out.stdout, out


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")
@pytest.mark.skipif(not _docker_ok(), reason="Docker is not usable here")
@pytest.mark.skipif(sys.platform == "win32", reason="an appliance runs on a Linux machine")
def test_an_appliance_runs_on_this_computers_docker_through_the_remote_path(tmp_path):
    # The whole backend, for real: harness.entries.remote ships the jail and runs the agent
    # (LocalTransport = this computer), the agent pulls the pinned image on this computer's Docker
    # by digest and binds its socket into the jail, and the jailed launcher drives Docker through
    # it -- inspecting the pulled image and running a container on it.
    src, out, rroot = tmp_path / "src", tmp_path / "out", tmp_path / "root"
    for d in (src, out, rroot):
        d.mkdir(parents=True)
    (src / "check.py").write_text(
        "import os, subprocess\n"
        f"REF = {ALPINE + '@' + ALPINE_DIGEST!r}\n"
        "def d(*a):\n"
        "    return subprocess.run(['docker', *a], capture_output=True, text=True, timeout=120)\n"
        "insp = d('image', 'inspect', REF, '--format', '{{.Id}}')\n"
        "run = d('run', '--rm', REF, 'echo', 'hello-from-appliance')\n"
        "ok = insp.returncode == 0 and run.returncode == 0 and 'hello-from-appliance' in run.stdout\n"
        "open(os.environ['OUT'] + '/result.txt', 'w').write('OK' if ok else 'FAIL')\n"
        "raise SystemExit(0 if ok else 1)\n", encoding="utf-8")
    stand = str(tmp_path / "appliance-stand.sock")
    launch = remote.Launch(
        entry_name="Appliance test",
        argv=["/usr/bin/python3", "-I", str(src / "check.py")],
        env={"PATH": "/usr/bin:/bin", "OUT": str(out), "DOCKER_HOST": "unix:///run/haskap-docker.sock"},
        writable=[out],
        appliance={"images": {ALPINE: ALPINE_DIGEST}, "socket": stand},
        spec=jail.JailSpec(chdir="/tmp", mounts=(
            ("--ro-bind", str(src), str(src)), ("--bind", str(out), str(out)),
            ("--bind", stand, "/run/haskap-docker.sock"), ("--unshare-net",))))
    events, done = [], threading.Event()

    def send(e: dict) -> None:
        events.append(e)
        if e.get("event") == "exited":
            done.set()

    def ops():
        done.wait(300)
        yield from ()

    m = remote.Machine(remote.LocalTransport(), root=str(rroot))
    remote.run(m, launch, send, ops())
    exited = next(e for e in events if e["event"] == "exited")
    assert exited["returncode"] == 0, exited
    assert (out / "result.txt").read_text() == "OK"
