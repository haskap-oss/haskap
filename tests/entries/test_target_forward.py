# tests/entries/test_target_forward.py
# Purpose: Checks the in-jail forwarder for a confirmed target app on this computer's loopback
#   (adapters/_shared/injail/target_forward.py): it listens on the target's own port before the
#   command starts, carries each connection to the way out as a CONNECT to exactly that
#   host:port, and pipes both ways; a way out that refuses ends the connection; a port it cannot
#   listen on stops the command, saying so. Here the "jail's loopback" is IPv6's ::1 and the
#   target behind the stand-in way out is 127.0.0.1, so both can listen on one computer. On
#   Windows (no fork) it listens on threads while the command runs as its child; with --as on
#   a port of its own for the target's (and, told by the jail, on the port it serves the
#   target's on: tests/native_runtime/test_windows_loopback_calls.py).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

FORWARD = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / \
    "target_forward.py"


def _ipv6() -> bool:
    try:
        s = socket.socket(socket.AF_INET6)
        s.bind(("::1", 0))
        s.close()
        return True
    except OSError:
        return False


# A server on 127.0.0.1 that answers each line with "echo: <line>".
def _echo() -> socket.socket:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            data = c.recv(1024)
            c.sendall(b"echo: " + data)
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    return srv


# A stand-in way out: a CONNECT to [::1]:PORT is opened to 127.0.0.1:PORT (where the target
# is), anything else refused; ``seen`` records each CONNECT line.
def _way_out(seen: list[str]) -> socket.socket:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def pipe(a, b):
        try:
            while (chunk := a.recv(65536)):
                b.sendall(chunk)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(1024)
            line = head.split(b"\r\n", 1)[0].decode()
            seen.append(line)
            target = line.split(" ")[1]
            host, _, port = target.rpartition(":")
            if host != "::1":
                c.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                c.close()
                continue
            up = socket.create_connection(("127.0.0.1", int(port)))
            c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            threading.Thread(target=pipe, args=(c, up), daemon=True).start()
            threading.Thread(target=pipe, args=(up, c), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    return srv


@pytest.mark.skipif(not _ipv6(), reason="no IPv6 loopback here")
def test_a_loopback_target_is_reached_through_the_way_out(tmp_path):
    echo = _echo()
    port = echo.getsockname()[1]
    seen: list[str] = []
    way = _way_out(seen)
    client = (f"import socket; s = socket.create_connection(('::1', {port})); "
              f"s.sendall(b'hello'); print(s.recv(100).decode())")
    done = subprocess.run(
        [sys.executable, "-I", str(FORWARD), "--way-out", str(way.getsockname()[1]),
         "--target", f"[::1]:{port}", "--", sys.executable, "-c", client],
        capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "echo: hello"
    assert seen == [f"CONNECT ::1:{port} HTTP/1.1"]
    echo.close()
    way.close()


# With --as (Windows: a container shares this computer's ports, so the jail listens on another
# port of its own), it listens on the port --target names and CONNECTs to the target's own;
# the way out may be named as host:port (rewritten by the Windows jail to its forwarder's).
def test_it_listens_on_another_port_for_the_targets_own(tmp_path):
    seen: list[str] = []
    way = _way_out(seen)
    listen = socket.socket()
    listen.bind(("127.0.0.1", 0))
    there = listen.getsockname()[1]
    listen.close()
    client = (f"import socket; s = socket.create_connection(('127.0.0.1', {there})); "
              f"print(repr(s.recv(100)))")
    done = subprocess.run(
        [sys.executable, "-I", str(FORWARD), "--way-out", f"127.0.0.1:{way.getsockname()[1]}",
         "--target", f"127.0.0.1:{there}", "--as", "9880", "--", sys.executable, "-c", client],
        capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert seen == ["CONNECT 127.0.0.1:9880 HTTP/1.1"]
    way.close()


@pytest.mark.skipif(not _ipv6(), reason="no IPv6 loopback here")
def test_a_port_it_cannot_listen_on_stops_the_command(tmp_path):
    taken = socket.socket(socket.AF_INET6)
    taken.bind(("::1", 0))
    taken.listen(1)
    port = taken.getsockname()[1]
    done = subprocess.run(
        [sys.executable, "-I", str(FORWARD), "--way-out", "1", "--target", f"[::1]:{port}",
         "--", sys.executable, "-c", "print('ran')"],
        capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 70 and "ran" not in done.stdout
    assert "could not listen for the target app" in done.stderr
    taken.close()


# In the real jail through the broker: a program that connects to the person's server on this
# computer's loopback (127.0.0.1:PORT, the run's confirmed target) reaches it through the way
# out (a HostsGate with that target), the connection recorded as the target's.
def test_in_the_jail_a_loopback_target_is_this_computers(tmp_path):
    import json
    import shutil
    import tempfile

    from harness.entries import broker, install, registry, way_out
    from harness.entries import run as entry_run
    from tests.entries.test_run_entry import _bwrap_works

    # (Any installed entry with no network of its own: D2, or Ruff where D2 is not.)
    entry = next((e for e in map(registry.get, ("d2", "ruff"))
                  if e is not None and install.installed(e) is not None), None)
    if entry is None or not _bwrap_works():
        pytest.skip("D2 or Ruff (the entry this launches as) or bubblewrap is missing")
    echo = _echo()
    port = echo.getsockname()[1]
    ptmp = Path(tempfile.mkdtemp(prefix="hxtf-", dir="/tmp"))
    gate = way_out.HostsGate((), parent=ptmp, target=("127.0.0.1", port))
    run_dir = tmp_path / "run"
    (run_dir / "out").mkdir(parents=True)
    # (Named as host:port, as a URL names it: on Windows the jail serves it on another port of
    # its own, and says so where it is named.)
    client = (f"import socket; h, _, p = '127.0.0.1:{port}'.rpartition(':'); "
              f"s = socket.create_connection((h, int(p))); "
              f"s.sendall(b'from the jail'); print(s.recv(100).decode())")
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": ["/usr/bin/python3", "-c", client], "env": {},
                            "chdir": str(run_dir), "ro": [str(install.installed(entry))],
                            "rw": [str(run_dir)]},
                   "proxy_socket": "/tmp/" + gate.path.relative_to(ptmp).as_posix(),
                   "signin": False, "risk_socket": "",
                   "target_forward": [["127.0.0.1", port]]}
        got: list = []
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            type("G", (), {"extend": lambda *a, **k: None})(),
                                            "", entry_run.Controls(), 60, got.append)
    finally:
        b.stop()
        gate.close()
        echo.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited" and exited["returncode"] == 0, (exited, got)
    out = "".join(str(e.get("text") or e.get("line") or "") for e in got) + json.dumps(exited)
    assert "echo: from the jail" in out, (exited, got)
