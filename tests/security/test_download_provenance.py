# tests/security/test_download_provenance.py
# Purpose: Checks Open-proxy connection accounting and terminal file provenance helpers.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import urllib.request
from types import SimpleNamespace

from harness.record import jsonl
from harness.runtime import command_files, terminal_net
from tests.security.test_terminal_egress import _server
from tests.support.research_standin import PUBLIC, resolve, route_to


def test_open_proxy_records_connection_metadata_without_intercepting_tls(tmp_path):
    with terminal_net.recording(tmp_path, "builder-a"):
        mode = terminal_net.MODE.set(terminal_net.OPEN)
        try:
            assert terminal_net.confine_env(terminal_net.OPEN).startswith("public=")
            proxy = terminal_net.proxy()
            assert proxy.public and not proxy.private
            entry = proxy._note("CONNECT", "example.test:443", True, host="example.test",
                                port=443, address="93.184.216.34")
            entry["tls_server_name"] = "example.test"
            proxy._finish(entry, sent=12, received=34)
        finally:
            terminal_net.MODE.reset(mode)
    rows = jsonl.read_jsonl(tmp_path / "network.jsonl")
    assert len(rows) == 1
    row = rows[0]
    assert row["event"] == "network_connection" and row["agent"] == "builder-a"
    assert row["host"] == "example.test" and row["port"] == 443
    assert row["tls_server_name"] == "example.test"
    assert (row["bytes_sent"], row["bytes_received"]) == (12, 34)
    assert row["url"] == "unknown" and "target" not in row


def test_public_proxy_forwards_a_public_host(monkeypatch):
    server = _server("127.0.0.1", b"WEB")
    proxy = terminal_net.AllowListProxy(public=True, private_ok=frozenset())
    try:
        resolve(monkeypatch, {"web.haskap.test": [PUBLIC]})
        route_to(monkeypatch, SimpleNamespace(port=server.server_port), PUBLIC)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy.url}))
        assert opener.open(f"http://web.haskap.test:{server.server_port}/",
                           timeout=5).read() == b"WEB"
        assert proxy.requests[-1]["host"] == "web.haskap.test"
    finally:
        proxy.stop()
        server.shutdown()
        server.server_close()


def test_run_byte_ceiling_is_shared_and_relays_count_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(terminal_net, "RUN_DOWNLOAD_BYTES", 5)
    assert terminal_net.charge_bytes(tmp_path, 3)
    assert not terminal_net.charge_bytes(tmp_path, 3)
    assert terminal_net.charge_bytes(tmp_path, 2)
    class Upstream:
        def __init__(self):
            self.chunks = iter((b"abcd", b""))

        def settimeout(self, _seconds):
            return None

        def recv(self, _size):
            return next(self.chunks)

        def close(self):
            return None

    class Client:
        def __init__(self):
            self.data = b""

        def sendall(self, data):
            self.data += data

    client = Client()
    assert terminal_net._relay_back(Upstream(), client) == 4
    assert client.data == b"abcd"


def test_command_file_snapshot_hashes_new_and_changed_regular_files(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    before = command_files.snapshot([root])
    (root / "new.bin").write_bytes(b"new")
    (root / "link").symlink_to(root / "new.bin")
    after = command_files.snapshot([root])
    assert command_files.changed(before, after) == [str(root / "new.bin")]
    assert command_files.sha256(str(root / "new.bin")) == (
        hashlib.sha256(b"new").hexdigest(), 3)
    before = after
    (root / "new.bin").write_bytes(b"changed")
    after = command_files.snapshot([root])
    assert command_files.changed(before, after) == [str(root / "new.bin")]
