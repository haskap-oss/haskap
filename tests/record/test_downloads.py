# tests/record/test_downloads.py
# Purpose: Offline coverage for download provenance, cache reuse, redirects and safe paths.

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import sources
from harness.record import downloads
from harness.runtime import terminal_net


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.path)
        answer = self.server.answers.get(self.path)
        if answer is None:
            self.send_error(404)
            return
        status, headers, body = answer
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, _format, *_args):
        pass


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_LAYOUT", "custom")
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    return tmp_path


@pytest.fixture
def standin():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.answers = {}
    server.seen = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _url(server, path: str) -> str:
    return f"http://127.0.0.1:{server.server_port}{path}"


def _source(url: str, body: bytes) -> dict:
    return {
        "id": "publisher-fixture",
        "name": "Publisher fixture",
        "kind": "dataset",
        "url": url,
        "sha256": hashlib.sha256(body).hexdigest(),
        "licence": "CC-BY-4.0",
        "terms_url": "https://example.test/terms",
        "max_bytes": 4096,
        "hosts": ["127.0.0.1"],
    }


def test_provenance_and_matching_run_cache_work_offline(isolated_home, standin, monkeypatch):
    body = b"SPDX-License-Identifier: MIT\nfixture payload without page text\n"
    standin.answers["/data.txt"] = (200, {"Content-Type": "text/plain; charset=utf-8"}, body)
    url = _url(standin, "/data.txt")
    run_dir = isolated_home / "run"

    made = downloads.download(run_dir, url, slot="builder", mode=terminal_net.OPEN)
    assert made["id"].startswith("dl-")
    assert made["sha256"] == hashlib.sha256(body).hexdigest()
    assert made["size"] == len(body)
    assert made["content_type"] == "text/plain"
    assert made["requested_url"] == made["final_url"] == url
    assert made["fetched_at"] and made["cache_hit"] is False
    assert made["licence"] == "MIT" and made["verified"] is False
    assert Path(made["path"]).read_bytes() == body
    assert Path(made["path"]).parent == run_dir / "downloads"
    assert json.loads((run_dir / downloads.FILE).read_text())["sha256"] == made["sha256"]
    assert body.decode() not in (run_dir / downloads.FILE).read_text()

    def no_network(*_args, **_kwargs):
        raise AssertionError("a valid cache must not use the network")

    monkeypatch.setattr(downloads.egress_guard, "urlopen", no_network)
    cached = downloads.download(run_dir, url, slot="builder", mode=terminal_net.OPEN)
    assert cached["cache_hit"] is True
    assert cached["sha256"] == made["sha256"]
    assert len(standin.seen) == 1


def test_known_digest_uses_verified_source_cache_without_approval(isolated_home, monkeypatch):
    body = b"publisher pinned bytes"
    url = "http://127.0.0.1:1/publisher.bin"
    declaration = sources.register(_source(url, body))
    external = isolated_home / "external.bin"
    external.write_bytes(body)

    cached = sources.cache_verified(declaration["id"], external)
    assert sources.cached_path(declaration["id"]) == cached
    assert sources.mounts()[0]["path"] == str(cached)

    def no_call(*_args, **_kwargs):
        raise AssertionError("an offline publisher cache needs no approval or network")

    monkeypatch.setattr(downloads.egress_guard, "urlopen", no_call)
    made = downloads.download(isolated_home / "run", url, slot="builder",
                              mode=terminal_net.OPEN, approval=no_call)
    assert made["cache_hit"] is True and made["verified"] is True
    assert made["licence"] == "CC-BY-4.0"
    assert made["source_id"] == declaration["id"]
    assert made["sha256"] == declaration["sha256"]


def test_known_digest_is_verified_across_a_mirror(isolated_home):
    body = b"publisher pinned bytes"
    declaration = sources.register(_source("http://127.0.0.1:1/publisher.bin", body))
    made = downloads._provenance("https://mirror.example/publisher.bin", declaration["sha256"], b"")
    assert made["verified"] is True
    assert made["verification"] == "verified against the publisher"
    assert made["source_id"] == declaration["id"]


def test_every_redirect_is_followed_and_registry_checked(isolated_home, standin, monkeypatch):
    standin.answers["/start"] = (302, {"Location": "/next"}, b"")
    standin.answers["/next"] = (307, {"Location": "/final"}, b"")
    standin.answers["/final"] = (200, {"Content-Type": "application/octet-stream"}, b"payload")

    made = downloads.download(isolated_home / "run", _url(standin, "/start"),
                              slot="builder", mode=terminal_net.OPEN)
    assert made["final_url"] == _url(standin, "/final")
    assert standin.seen == ["/start", "/next", "/final"]

    other = isolated_home / "other-run"
    standin.seen.clear()
    standin.answers["/start"] = (
        302, {"Location": f"http://localhost:{standin.server_port}/final"}, b"")
    monkeypatch.setattr(terminal_net, "allowed",
                        lambda: {("127.0.0.1", standin.server_port)})
    with pytest.raises(downloads.DownloadRefused, match="registry-only"):
        downloads.download(other, _url(standin, "/start"), slot="builder",
                           mode=terminal_net.REGISTRIES)
    assert standin.seen == ["/start"]


def test_open_download_charges_the_shared_limit_while_streaming(isolated_home, standin, monkeypatch):
    monkeypatch.setattr(terminal_net, "RUN_DOWNLOAD_BYTES", 3)
    standin.answers["/large"] = (200, {}, b"four")
    run_dir = isolated_home / "run"
    with pytest.raises(downloads.DownloadSizeError, match="Open-download byte limit"):
        downloads.download(run_dir, _url(standin, "/large"), slot="builder",
                           mode=terminal_net.OPEN)
    assert not list((run_dir / "downloads").glob("*"))


def test_storage_limit_pauses_before_network_download(isolated_home, monkeypatch):
    from harness.record import storage

    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 2**31)
    with pytest.raises(storage.StorageLimitReached):
        downloads.download(isolated_home / "run", "https://example.test/data", slot="builder",
                           mode=terminal_net.OPEN, interrupts="silent")
    with pytest.raises(storage.interruptions.PersonPaused):
        downloads.download(isolated_home / "run", "https://example.test/data", slot="builder",
                           mode=terminal_net.OPEN, interrupts="approval")


def test_download_directory_symlink_is_refused_before_network(isolated_home, standin):
    outside = isolated_home / "outside"
    outside.mkdir()
    run_dir = isolated_home / "run"
    run_dir.mkdir()
    (run_dir / "downloads").symlink_to(outside, target_is_directory=True)
    standin.answers["/data"] = (200, {}, b"must not be fetched")

    with pytest.raises(downloads.DownloadError, match="safely"):
        downloads.download(run_dir, _url(standin, "/data"), slot="builder",
                           mode=terminal_net.OPEN)
    assert list(outside.iterdir()) == []
    assert standin.seen == []


def test_public_download_vets_every_redirect_without_real_network(isolated_home, monkeypatch):
    from harness.research import fetch as research

    start = "https://example.test/start"
    final = "https://example.test/final"
    vetted = []

    class Response:
        def __init__(self, status, headers, body=b""):
            self.status, self.headers, self.body = status, headers, body

        def read1(self, _size):
            body, self.body = self.body, b""
            return body

    @contextlib.contextmanager
    def exchange(target, **_kwargs):
        response = Response(302, {"Location": final}) if target == start else Response(
            200, {"Content-Type": "application/octet-stream"}, b"public bytes")
        yield response, type("Watchdog", (), {"fired": False})(), "93.184.216.34"

    monkeypatch.setattr(downloads, "local_only", lambda: False)
    monkeypatch.setattr(research, "_vet", lambda url, **_kwargs: vetted.append(url) or url)
    monkeypatch.setattr(research, "_exchange", exchange)
    made = downloads.download(isolated_home / "run", start, slot="builder",
                              mode=terminal_net.OPEN)
    assert vetted == [start, final]
    assert made["final_url"] == final and made["sha256"] == hashlib.sha256(b"public bytes").hexdigest()
