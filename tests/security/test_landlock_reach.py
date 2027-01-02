# tests/security/test_landlock_reach.py
# Purpose: Checks, from inside, that a program confined by Landlock alone (harness.runtime.confine, no bubblewrap) reaches no
#   service on this computer, whichever way it asks: such programs are told from the person's by nothing but this
#   (harness.access.peers), so Haskap's own port is closed to them here. A stand-in listens in the place of Haskap's server.
# Used by: pytest (scripts/run_tests.py collects it).
from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from harness.runtime import confine

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Landlock is Linux's")

# Tries each way to the services named in argv[1] and prints what came of it.
TRIES = """
import ctypes, errno, json, socket, sys
at, out = json.loads(sys.argv[1]), {}
def to(name, family, where, kind=socket.SOCK_STREAM):
    try:
        with socket.socket(family, kind) as s:
            s.settimeout(5)
            s.connect(where) if kind == socket.SOCK_STREAM else s.sendto(b"x", where)
        out[name] = "reached"
    except OSError as exc:
        out[name] = errno.errorcode.get(exc.errno, str(exc))
I, S, U = socket.AF_INET, socket.AF_INET6, socket.AF_UNIX
to("ipv4", I, ("127.0.0.1", at["every"]))
to("ipv4, by 0.0.0.0", I, ("0.0.0.0", at["every"]))
to("ipv4, another of loopback", I, ("127.9.9.9", at["every"]))
to("ipv4, this computer's own", I, (at["own"], at["every"]))
to("ipv4 in ipv6", S, ("::ffff:127.0.0.1", at["every"]))
if at["v6"]:
    to("ipv6", S, ("::1", at["v6"]))
to("unix, by name", U, at["name"])
to("unix, abstract", U, "\\0" + at["abstract"])
to("udp", I, ("127.0.0.1", at["udp"]), socket.SOCK_DGRAM)
ring = ctypes.CDLL(None, use_errno=True).syscall(425, 8, ctypes.create_string_buffer(120))
out["io_uring"] = "reached" if ring >= 0 else errno.errorcode[ctypes.get_errno()]
print(json.dumps(out))
"""


# The stand-in: what it listens on, and what came.
@pytest.fixture
def service(tmp_path):
    came, sockets = [], []

    def listen(what, s):
        s.listen(50)
        sockets.append(s)

        def serve():
            while True:
                try:
                    s.accept()[0].close()
                except OSError:
                    return
                came.append(what)

        threading.Thread(target=serve, daemon=True).start()

    every = socket.create_server(("0.0.0.0", 0))
    listen("ipv4", every)
    at = {"every": every.getsockname()[1], "v6": 0, "name": str(tmp_path / "out" / "s"), "abstract": f"haskap-test-{os.getpid()}-{time.time_ns()}"}
    try:
        six = socket.create_server(("::1", 0), family=socket.AF_INET6)
    except OSError:
        pass
    else:
        listen("ipv6", six)
        at["v6"] = six.getsockname()[1]
    (tmp_path / "out").mkdir()
    for what, where in (("unix, by name", at["name"]), ("unix, abstract", "\0" + at["abstract"])):
        s = socket.socket(socket.AF_UNIX)
        s.bind(where)
        listen(what, s)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sockets.append(udp)
    udp.bind(("127.0.0.1", 0))
    udp.setblocking(False)
    at["udp"] = udp.getsockname()[1]
    # (The address this computer has in its network, where it is in one. Nothing is sent.)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            at["own"] = s.getsockname()[0]
        except OSError:
            at["own"] = "127.0.0.2"
    yield at, came, udp
    for s in sockets:
        # (What waits in accept goes on holding it otherwise.)
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_RDWR)
        s.close()


@pytest.mark.parametrize("net", [confine.NONE, confine.REGISTRIES, confine.LOOPBACK])
def test_a_program_confined_by_landlock_reaches_no_service_here(service, tmp_path, net):
    at, came, udp = service
    work = tmp_path / "work"
    work.mkdir()
    run = [sys.executable, "-I", "-c", TRIES, json.dumps(at)]
    # Without the confinement each way is open: these tries can tell.
    got = json.loads(subprocess.run(run, capture_output=True, text=True, timeout=60, check=True).stdout)
    assert {k for k, v in got.items() if v != "reached"} <= {"io_uring"} and udp.recv(9)
    until = time.monotonic() + 10
    while len(came) < len(got.keys() - {"udp", "io_uring"}):
        assert time.monotonic() < until, came
        time.sleep(0.01)
    came.clear()
    held = confine.command(run, [work], net=net, proxy="http://127.0.0.1:9" if net == confine.REGISTRIES else "", parent=os.getpid())
    said = subprocess.run(held, capture_output=True, text=True, timeout=60, check=False, cwd=work)
    assert said.returncode == 0, said.stderr
    got = json.loads(said.stdout)
    assert len(got) >= 9 and not {k: v for k, v in got.items() if v not in ("EACCES", "EPERM")}
    assert came == []
    with pytest.raises(BlockingIOError):
        udp.recv(9)
