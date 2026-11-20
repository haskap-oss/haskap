# tests/ui/test_previews.py
# Purpose: Checks an entry's live preview (manifest sandbox.preview): the in-jail bridge
#   (adapters/_shared/injail/preview_bridge.py) lists the loopback ports listening and joins a
#   connection to the port its first line names, refusing Haskap's own and ports under 1024; the
#   broker starts it in front of the entry's command with its folder bound; the run's previews
#   are read from its steps' folders; and a preview served on this computer's same port is
#   refused without its cookie, sets it from its one-time address, and with it reaches the
#   bridge for that port; a port in use is said plainly.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The bridge runs here outside a jail, against a local server; the in-jail side of a preview is
# a stand-in bridge on a Unix socket.

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.entries import broker, install
from harness.ui import previews

BRIDGE = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / \
    "preview_bridge.py"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _until(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError("timed out")


def test_the_bridge_lists_ports_and_joins_a_connection_to_the_one_named(tmp_path):
    port, other = _free_port(), _free_port()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("hello from the jail\n")
    where = tmp_path / "preview"
    where.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-I", str(BRIDGE), str(where), "--exclude", str(other), "--",
         sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
         "--directory", str(site)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _until(lambda: port in previews.ports_in(where))
        c = previews.connect(where)
        c.sendall(f"{port}\nGET /index.html HTTP/1.0\r\nHost: x\r\n\r\n".encode())
        got = b""
        while chunk := c.recv(65536):
            got += chunk
        assert b"200" in got.split(b"\r\n", 1)[0] and b"hello from the jail" in got
        # Haskap's own port and a port under 1024 are refused.
        for bad in (other, 80):
            c = previews.connect(where)
            c.sendall(f"{bad}\n".encode())
            assert c.recv(10) == b""
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_the_broker_starts_the_bridge_before_an_entrys_command(tmp_path, monkeypatch):
    from tests.entries.test_impeccable_pack import _standin_install

    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    _standin_install(inst)
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    where = tmp_path / "run" / "scratch" / previews.DIR
    req = {"op": "launch", "entry": "claude-code", "pack": "impeccable",
           "proxy_socket": "/tmp/relay.sock", "preview_dir": str(where),
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws)]}}
    cmd, _env, _tok = b.command(req)
    i = cmd.index(str(BRIDGE.resolve()))
    assert cmd[i + 1] == str(where.resolve()) and cmd[i + 2:i + 4] == [
        "--exclude", str(broker.PROXY_PORT)]
    assert cmd[i + 4:i + 6] == ["--", "/bin/true"]
    j = cmd.index(str(where.resolve()))
    assert cmd[j - 1] == "--bind" and where.is_dir()
    # A preview folder it may not write is refused.
    req["preview_dir"] = str(tmp_path / "elsewhere")
    with pytest.raises(broker.Refused, match="preview folder"):
        b.command(req)


class _StandinBridge:
    # A stand-in for the bridge in a jail: a Unix socket that answers each connection with the
    # port it was asked for and the request line it was given.
    def __init__(self, where: Path, ports):
        where.mkdir(parents=True, exist_ok=True)
        self.where = where
        (where / "ports.json").write_text(json.dumps({"ports": ports, "at": time.time()}))
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        fd = os.open(where, os.O_PATH | os.O_DIRECTORY)
        try:
            self.srv.bind(f"/proc/self/fd/{fd}/bridge.sock")
        finally:
            os.close(fd)
        self.srv.listen(8)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            data = b""
            while b"\r\n\r\n" not in data:
                got = conn.recv(4096)
                if not got:
                    break
                data += got
            port, _, rest = data.partition(b"\n")
            body = b"jail port " + port + b": " + rest.split(b"\r\n", 1)[0]
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                         + b"\r\nConnection: close\r\n\r\n" + body)
            conn.close()

    def close(self):
        self.srv.close()


def test_a_preview_is_served_only_to_the_browser_that_opened_it(tmp_path):
    port = _free_port()
    run = tmp_path / "run"
    stand = _StandinBridge(run / "host" / "nodes" / "impeccable-1" / "scratch" / previews.DIR,
                           [port])
    try:
        assert previews.of_run(run) == [{"step": "impeccable-1", "port": port, "open": False,
                                          "url": f"http://localhost:{port}/"}]
        assert previews.open_preview(run, "impeccable-1", port + 1)[0] == 404
        status, got = previews.open_preview(run, "impeccable-1", port)
        assert status == 200 and got["url"].startswith(f"http://localhost:{port}/?")
        token = got["url"].split(previews.QUERY + "=", 1)[1]
        assert previews.of_run(run)[0]["open"] is True

        def ask(path, cookie=""):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", path, headers={"Cookie": cookie} if cookie else {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()

        assert ask("/")[0] == 403
        assert ask(f"/?{previews.QUERY}=wrong")[0] == 403
        status, headers, _ = ask(f"/page?a=1&{previews.QUERY}={token}")
        assert status == 302 and headers["Location"] == "/page?a=1"
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        assert cookie == f"haskap_preview_{port}={token}" and "HttpOnly" in headers["Set-Cookie"]
        status, _, body = ask("/page?a=1", cookie)
        assert status == 200 and body == f"jail port {port}: GET /page?a=1 HTTP/1.1".encode()
        assert ask("/", f"haskap_preview_{port}=other")[0] == 403
        # Opened again: the same preview, its address given again.
        assert previews.open_preview(run, "impeccable-1", port)[1]["url"] == got["url"]
        assert previews.close_preview(port) and not previews.close_preview(port)
    finally:
        previews.close_preview(port)
        stand.close()


def test_a_port_in_use_on_this_computer_is_said_plainly(tmp_path):
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    port = busy.getsockname()[1]
    run = tmp_path / "run"
    stand = _StandinBridge(run / "host" / "nodes" / "s-1" / "scratch" / previews.DIR, [port])
    try:
        status, got = previews.open_preview(run, "s-1", port)
        assert status == 409 and "in use on this computer" in got["error"]
    finally:
        busy.close()
        stand.close()


def test_an_old_list_of_ports_is_a_run_that_is_gone(tmp_path):
    where = tmp_path / "p"
    where.mkdir()
    (where / "bridge.sock").write_text("")
    (where / "ports.json").write_text(json.dumps({"ports": [5173], "at": time.time() - 60}))
    assert previews.ports_in(where) == []
