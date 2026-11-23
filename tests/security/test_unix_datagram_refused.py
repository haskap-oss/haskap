# tests/security/test_unix_datagram_refused.py
# Purpose: Checks that a confined process with no network, registry-only network or the
#   public network an Open-downloads terminal has (HASKAP_CONFINE_NET=public=...) cannot
#   send a datagram to a Unix socket outside its places, through a datagram socket or an
#   AF_UNIX SOCK_RAW one (which Linux makes a datagram socket), under the real confinement
#   (harness.runtime.confine, harness.runtime.confine_net).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.runtime import confine

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")

# Run confined: tries each Unix socket type against the host socket argv[1] and prints what
# happened to each, as JSON.
_PROBE = r"""
import json, socket, sys
out = {}
for name, kind in (("dgram", socket.SOCK_DGRAM), ("raw", socket.SOCK_RAW),
                   ("stream", socket.SOCK_STREAM)):
    try:
        s = socket.socket(socket.AF_UNIX, kind)
    except OSError as e:
        out[name] = "socket refused: " + type(e).__name__
        continue
    try:
        s.sendto(name.encode(), sys.argv[1])
        out[name] = "sent"
    except OSError as e:
        out[name] = "send failed: " + type(e).__name__
print(json.dumps(out))
"""


# In both modes, no datagram reaches the host's socket and both datagram-capable types are
# refused at socket(); a stream socket can still be made.
@pytest.mark.parametrize("net,proxy", [(confine.NONE, ""),
                                       (confine.REGISTRIES, "http://127.0.0.1:9")])
def test_no_datagram_reaches_a_unix_socket_outside(tmp_path, net, proxy):
    host = Path(tempfile.mkdtemp(prefix="ud")) / "host.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(str(host))
    srv.settimeout(1)
    own = tmp_path / "own"
    own.mkdir()
    argv = confine.command([sys.executable, "-I", "-c", _PROBE, str(host)], [own], net=net,
                           proxy=proxy, parent=os.getpid())
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=own,
                              check=False)
        assert proc.returncode == 0, proc.stderr[-500:]
        said = json.loads(proc.stdout.strip().splitlines()[-1])
        got = []
        try:
            while True:
                got.append(srv.recv(64))
        except OSError:
            pass
    finally:
        srv.close()
    assert got == [], f"datagrams reached the host's socket: {got}"
    assert said["dgram"].startswith("socket refused"), said
    assert said["raw"].startswith("socket refused"), said
    assert not said["stream"].startswith("socket refused"), said


# The public network an Open-downloads terminal is given (terminal_net.confine_env(OPEN),
# read by confine.py --from-env) is registry-only to the internet; its Unix sockets are
# refused as registry-only's are: a Unix datagram's sendto is never checked, so neither
# datagram-capable type is made, and no datagram reaches the host's socket.
def test_the_public_network_sends_no_datagram_to_a_unix_socket_outside(tmp_path):
    host = Path(tempfile.mkdtemp(prefix="ud")) / "host.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(str(host))
    srv.settimeout(1)
    own = tmp_path / "own"
    own.mkdir()
    argv = [sys.executable, *confine.PYTHON_FLAGS, str(confine.CONFINE_PY),
            "--parent", str(os.getpid()), "--write", str(own), "--from-env", "--",
            sys.executable, "-I", "-c", _PROBE, str(host)]
    env = {**os.environ, confine.ENV_NET: "public=http://127.0.0.1:9"}
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=own,
                              env=env, check=False)
        assert proc.returncode == 0, proc.stderr[-500:]
        said = json.loads(proc.stdout.strip().splitlines()[-1])
        got = []
        try:
            while True:
                got.append(srv.recv(64))
        except OSError:
            pass
    finally:
        srv.close()
    assert got == [], f"datagrams reached the host's socket: {got}"
    assert said["dgram"].startswith("socket refused"), said
    assert said["raw"].startswith("socket refused"), said
    assert not said["stream"].startswith("socket refused"), said
