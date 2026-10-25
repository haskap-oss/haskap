# tests/support/ssh_tunnel.py
# Purpose: A real SSH tunnel to the UI, for the tests: OpenSSH's own sshd and ssh with throwaway keys.
# Used by: tests/journeys/test_journey_ssh_tunnel.py.
# The key, host key and configuration live in the test's own directory. A person reaches Haskap
# from another computer with `ssh -N -L <port>:127.0.0.1:<port> <user>@<execution computer>`: the
# sshd of the execution computer opens each forwarded connection to 127.0.0.1 there. Here the
# execution computer's sshd is the OpenSSH server of the image the SSH journeys use
# (lscr.io/linuxserver/openssh-server), run unprivileged in this computer's network and pid
# namespaces (`--network host --pid host`), as a system sshd would be: a forwarded connection
# reaches the UI over loopback, from a process in the UI's own pid namespace. Only public-key
# sign-in, only local forwarding, and only to 127.0.0.1.
# Nothing here reads or writes ~/.ssh or the real SSH configuration: the client runs with
# `-F /dev/null`, the test's own key (IdentitiesOnly, no agent), a known-hosts file of its own
# holding the server's pinned key, strict checking and a HOME under the test's directory.
# Without HASKAP_SSH_TESTS the tests that need it skip; HASKAP_SSH_TESTS=required makes a missing
# ssh, Docker or image a failure.

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

IMAGE = "lscr.io/linuxserver/openssh-server:latest"
REQUIRED = os.environ.get("HASKAP_SSH_TESTS", "")
USER = "owner"


# Skips the test where a real tunnel cannot be made, and always when HASKAP_SSH_TESTS is unset.
# Errors: pytest's failure instead of a skip when HASKAP_SSH_TESTS=required and ssh, ssh-keygen,
#   Docker or the image is missing.
def require() -> None:
    why = ""
    if not REQUIRED:
        pytest.skip("the SSH tunnel journey runs a throwaway OpenSSH server in Docker; "
                    "set HASKAP_SSH_TESTS=required")
    if not shutil.which("ssh") or not shutil.which("ssh-keygen"):
        why = "the OpenSSH client (ssh, ssh-keygen) is not installed"
    elif not shutil.which("docker") or subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode:
        why = f"docker or the {IMAGE} image is not available (docker pull {IMAGE})"
    if why:
        if REQUIRED == "required":
            pytest.fail(f"HASKAP_SSH_TESTS=required: {why}")
        pytest.skip(why)


# A free loopback port (testroot.free_port).
def free_port() -> int:
    from tests.support import testroot

    return testroot.free_port("127.0.0.1")


# Makes an ed25519 key pair without a passphrase at `path`.
# Returns: the private key path.
# Errors: subprocess.CalledProcessError from ssh-keygen.
def _keygen(path: Path, comment: str) -> Path:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)],
                   check=True)
    return path


# The execution computer's sshd in Docker, listening on 127.0.0.1:`port`, and the client side of
# the tunnel. Lifecycle: configured at construction, start() runs the container, open_tunnel and
# close_tunnel run ssh, close() ends both.
class ExecutionSSHD:
    # Writes the keys, the passwd and group files for the one account, the sshd configuration and the
    # client's pinned known-hosts file under `root`.
    def __init__(self, root: Path, port: int | None = None) -> None:
        self.root = Path(root)
        self.port = port or free_port()
        self.name = f"haskap-tunnel-sshd-{self.port}"
        self.conf = self.root / "sshd"
        self.client = self.root / "client"
        for d in (self.conf, self.client / "home"):
            d.mkdir(parents=True, exist_ok=True)
        self.host_key = _keygen(self.conf / "host_ed25519", "haskap-test-host")
        self.key = _keygen(self.client / "id_ed25519", "haskap-test-owner")
        shutil.copy(self.key.with_suffix(".pub"), self.conf / "authorized_keys")
        uid, gid = os.getuid(), os.getgid()
        # The one account this sshd serves: the user it runs as (an unprivileged
        # sshd can sign in only its own user).
        (self.root / "passwd").write_text(f"root:x:0:0:root:/root:/bin/sh\n"
                                          f"{USER}:x:{uid}:{gid}:{USER}:/sshd:/bin/sh\n")
        (self.root / "group").write_text(f"root:x:0:\n{USER}:x:{gid}:\n")
        (self.conf / "sshd_config").write_text("\n".join([
            f"Port {self.port}", "ListenAddress 127.0.0.1", "HostKey /sshd/host_ed25519",
            "PidFile none", "AuthorizedKeysFile /sshd/authorized_keys",
            "PubkeyAuthentication yes", "PasswordAuthentication no",
            "KbdInteractiveAuthentication no", "UsePAM no", "StrictModes no",
            # Local forwarding to this computer's loopback only.
            "AllowTcpForwarding local", "PermitOpen 127.0.0.1:*", "GatewayPorts no",
            "X11Forwarding no", "AllowAgentForwarding no", "PermitTTY no",
            # DEBUG1 logs each forwarded connection (server_request_direct_tcpip).
            "LogLevel DEBUG1", ""]))
        self.known_hosts = self.client / "known_hosts"
        pub = self.host_key.with_suffix(".pub").read_text().split()
        # The server's key, pinned: never trusted on first use.
        self.known_hosts.write_text(f"[127.0.0.1]:{self.port} {pub[0]} {pub[1]}\n")
        self.tunnel: subprocess.Popen | None = None
        self.tunnels_opened = 0
        self._logs = ""

    # ---- the server

    # Runs the sshd container and waits up to 30 s for it to listen.
    # Returns: self.
    # Errors: subprocess.CalledProcessError from docker; RuntimeError when it does not start.
    def start(self) -> ExecutionSSHD:
        subprocess.run(["docker", "run", "-d", "--rm", "--name", self.name,
                        "--network", "host", "--pid", "host",
                        "--user", f"{os.getuid()}:{os.getgid()}",
                        "-v", f"{self.conf}:/sshd:ro",
                        "-v", f"{self.root / 'passwd'}:/etc/passwd:ro",
                        "-v", f"{self.root / 'group'}:/etc/group:ro",
                        "--entrypoint", "/usr/sbin/sshd.pam", IMAGE,
                        "-D", "-e", "-f", "/sshd/sshd_config"],
                       check=True, capture_output=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if f"Server listening on 127.0.0.1 port {self.port}" in self._docker_logs():
                return self
            time.sleep(0.2)
        raise RuntimeError("the test sshd did not start:\n" + self._docker_logs())

    # Removes the container (every tunnel through it ends), keeping its logs.
    def stop(self) -> None:
        self._logs += self._docker_logs()
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=False)

    # The container's current logs.
    def _docker_logs(self) -> str:
        p = subprocess.run(["docker", "logs", self.name], capture_output=True, text=True,
                           check=False)
        return (p.stdout or "") + (p.stderr or "")

    # What this sshd logged, across restarts.
    def logs(self) -> str:
        return self._logs + self._docker_logs()

    # The number of connections this sshd opened to 127.0.0.1:`target_port` for a tunnel (from its
    # DEBUG1 log).
    def forwarded(self, target_port: int) -> int:
        return self.logs().count(f"target 127.0.0.1 port {target_port}")

    # ---- the person's side

    # The ssh client's environment: PATH, a HOME under the test's directory and LANG.
    def client_env(self) -> dict:
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(self.client / "home"), "LANG": "C.UTF-8"}

    # The person's tunnel command, with this test's own key and known-hosts file named.
    def ssh_argv(self, local_port: int, target_port: int, bind: str = "127.0.0.1") -> list[str]:
        listen = f"[{bind}]" if ":" in bind else bind
        return ["ssh", "-F", "/dev/null", "-N",
                "-L", f"{listen}:{local_port}:127.0.0.1:{target_port}",
                "-p", str(self.port), "-i", str(self.key),
                "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                "-o", f"UserKnownHostsFile={self.known_hosts}",
                "-o", "GlobalKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=yes",
                "-o", "UpdateHostKeys=no", "-o", "BatchMode=yes",
                "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=5",
                f"{USER}@127.0.0.1"]

    # Runs `ssh -N -L` until its local port answers.
    # Inputs: bind is the local end (`::1` lets a test on one computer give the tunnel Haskap's own
    #   port, as the documented command does on the person's computer, while Haskap holds that port on
    #   127.0.0.1).
    # Errors: AssertionError when a tunnel is already open; RuntimeError when ssh exits or the port
    #   does not open within `timeout`.
    def open_tunnel(self, local_port: int, target_port: int, bind: str = "127.0.0.1",
                    timeout: float = 30) -> None:
        import socket

        assert self.tunnel is None or self.tunnel.poll() is not None, "a tunnel is open already"
        err = self.client / f"ssh-{self.tunnels_opened}.err"
        self.tunnel = subprocess.Popen(self.ssh_argv(local_port, target_port, bind),
                                       env=self.client_env(), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=err.open("w"),
                                       start_new_session=True)
        self.tunnels_opened += 1
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.tunnel.poll() is not None:
                raise RuntimeError(f"ssh exited {self.tunnel.returncode}: {err.read_text()}")
            family = socket.AF_INET6 if ":" in bind else socket.AF_INET
            with socket.socket(family) as s:
                s.settimeout(1)
                if s.connect_ex((bind, local_port)) == 0:
                    return
            time.sleep(0.1)
        raise RuntimeError("the tunnel's local port never opened: " + err.read_text())

    # Drops the tunnel as the person's laptop would (SIGTERM to ssh's process group, through a
    # pidfd taken while ssh is still this process's child: testroot.signal_child).
    def close_tunnel(self) -> None:
        from tests.support import testroot

        if self.tunnel is not None and self.tunnel.poll() is None:
            testroot.signal_child(self.tunnel, signal.SIGTERM)
            self.tunnel.wait(timeout=10)

    # Closes the tunnel and stops the server.
    def close(self) -> None:
        self.close_tunnel()
        self.stop()
