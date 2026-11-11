"""Interrupted setup downloads retry without accepting partial or unpinned bytes."""
from __future__ import annotations

import hashlib
import http.client
import io
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.runtime import toolchain_install as installer
from harness.writing import install as writing


class Interrupted(io.BytesIO):
    def read(self, size=-1):
        raise http.client.IncompleteRead(b"partial", 100)


def test_interrupted_transfer_restarts_and_closes_each_response(monkeypatch):
    responses = [Interrupted(), Interrupted(), io.BytesIO(b"complete")]
    opened = []

    def open_url(url, timeout):
        assert url == "https://example.invalid/archive" and timeout == 120
        response = responses[len(opened)]
        opened.append(response)
        return response

    monkeypatch.setattr(installer.urllib.request, "urlopen", open_url)
    assert installer._fetch("https://example.invalid/archive", limit=8) == b"complete"
    assert len(opened) == 3 and all(response.closed for response in opened)


@pytest.mark.parametrize("error", [http.client.IncompleteRead(b"partial", 10),
                                  ConnectionResetError("reset"), TimeoutError("timeout")])
def test_retry_exhaustion_preserves_failure(monkeypatch, error):
    calls = []

    def open_url(*args, **kwargs):
        calls.append(1)
        raise error

    monkeypatch.setattr(installer.urllib.request, "urlopen", open_url)
    with pytest.raises(type(error)):
        installer._fetch("https://example.invalid/archive", limit=8)
    assert len(calls) == 3


def test_oversized_body_is_not_retried(monkeypatch):
    response = io.BytesIO(b"oversized")
    calls = []

    def open_url(*args, **kwargs):
        calls.append(1)
        return response

    monkeypatch.setattr(installer.urllib.request, "urlopen", open_url)
    with pytest.raises(installer.InstallError, match="larger than expected"):
        installer._fetch("https://example.invalid/archive", limit=3)
    assert len(calls) == 1 and response.closed


def test_http_refusal_is_not_retried(monkeypatch):
    calls = []

    def open_url(*args, **kwargs):
        calls.append(1)
        raise urllib.error.HTTPError("https://example.invalid", 403, "Forbidden", {}, None)

    monkeypatch.setattr(installer.urllib.request, "urlopen", open_url)
    with pytest.raises(urllib.error.HTTPError):
        installer._fetch("https://example.invalid/archive", limit=8)
    assert len(calls) == 1


def test_retry_success_still_requires_pinned_digest(monkeypatch):
    responses = iter([Interrupted(), io.BytesIO(b"wrong")])
    monkeypatch.setattr(installer.urllib.request, "urlopen", lambda *a, **k: next(responses))
    with pytest.raises(installer.InstallError, match="has sha256"):
        writing._download("https://example.invalid/archive",
                          hashlib.sha256(b"expected").hexdigest(), 100)


def test_real_truncated_chunked_response_is_retried():
    class Handler(BaseHTTPRequestHandler):
        attempts = 0

        def log_message(self, *args):
            pass

        def do_GET(self):
            type(self).attempts += 1
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if self.attempts == 1:
                self.wfile.write(b"10\r\npartial")
            else:
                self.wfile.write(b"8\r\ncomplete\r\n0\r\n\r\n")
            self.close_connection = True

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/archive"
        expected = hashlib.sha256(b"complete").hexdigest()
        assert writing._download(url, expected, 100) == b"complete"
        assert Handler.attempts == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)