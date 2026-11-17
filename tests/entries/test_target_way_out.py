# tests/entries/test_target_way_out.py
# Purpose: Checks the target-app way out of an entry that scans a person's web app (manifest
#   network.target: app; harness.entries.way_out.HostsGate with ``target``): connections to
#   exactly the target host:port are allowed (private/local addresses included), connections
#   to any other address are refused, and every connection is recorded in the run's hosts
#   record as an app_target connection.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import http.server
import socket
import threading

import pytest

from harness.entries import way_out


def _ask(gate: way_out.HostsGate, request: bytes, wait: float = 5.0) -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(wait)
        s.connect(str(gate.path))
        s.sendall(request)
        got = b""
        try:
            while b"\r\n\r\n" not in got:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
            if got.startswith(b"HTTP/1.1 200 Connection"):
                return got
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
        except TimeoutError:
            pass
        return got


class _Target(http.server.BaseHTTPRequestHandler):

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        body = b"target-ok"
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a):
        pass


@pytest.fixture
def target_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Target)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address
    server.shutdown()
    server.server_close()


def test_connect_to_the_target_is_allowed(tmp_path, target_server):
    host, port = target_server
    record = tmp_path / way_out.RECORD
    gate = way_out.HostsGate((), target=(host, port), parent=tmp_path,
                             record=record, entry_id="zaproxy")
    try:
        got = _ask(gate, f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode())
    finally:
        gate.close()
    assert got.startswith(b"HTTP/1.1 200 Connection established"), got
    rows = way_out.rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["allowed"] is True
    assert rows[0]["app_target"] is True
    assert rows[0]["entry_id"] == "zaproxy"


def test_plain_http_to_the_target_is_relayed(tmp_path, target_server):
    host, port = target_server
    record = tmp_path / way_out.RECORD
    gate = way_out.HostsGate((), target=(host, port), local=True, parent=tmp_path,
                             record=record, entry_id="zaproxy")
    try:
        got = _ask(gate, (f"GET http://{host}:{port}/check HTTP/1.1\r\n"
                          f"Host: {host}:{port}\r\n\r\n").encode())
    finally:
        gate.close()
    assert b"target-ok" in got, got
    rows = way_out.rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["allowed"] is True and rows[0]["app_target"] is True


def test_a_different_host_is_refused(tmp_path, target_server):
    host, port = target_server
    gate = way_out.HostsGate((), target=(host, port), parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="zaproxy")
    try:
        got = _ask(gate, b"CONNECT evil.example.com:443 HTTP/1.1\r\n\r\n")
    finally:
        gate.close()
    assert got.startswith(b"HTTP/1.1 403"), got


def test_the_same_host_on_a_different_port_is_refused(tmp_path, target_server):
    host, port = target_server
    other = port + 1
    gate = way_out.HostsGate((), target=(host, port), parent=tmp_path,
                             record=tmp_path / way_out.RECORD, entry_id="zaproxy")
    try:
        got = _ask(gate, f"CONNECT {host}:{other} HTTP/1.1\r\n\r\n".encode())
    finally:
        gate.close()
    assert got.startswith(b"HTTP/1.1 403"), got


def test_target_plus_model_proxy_on_the_same_gate(tmp_path, target_server):
    host, port = target_server
    proxy_port = 19999
    gate = way_out.HostsGate((), target=(host, port), relay_port=proxy_port,
                             parent=tmp_path, entry_id="strix")
    try:
        got = _ask(gate, f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode())
        assert got.startswith(b"HTTP/1.1 200 Connection established"), got
    finally:
        gate.close()
