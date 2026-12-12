# tests/entries/test_download_resume.py
# Purpose: A catalog download that stops early is kept and continued, and the finished file is
#   still accepted only when its sha256 matches the pin.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.entries import install

BODY = b"abcdefghij" * 500
SHA = hashlib.sha256(BODY).hexdigest()


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/pkg.tgz"
    return server, thread, url


def _stop(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_a_stopped_download_continues_from_the_bytes_already_kept(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.headers.get("Range") == "bytes=4000-"
            rest = BODY[4000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 4000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY[:4000])
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY
    assert not (tmp_path / "pkg.tgz.part").exists()


def test_a_server_that_ignores_range_is_read_from_the_start(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY[:10])
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY


def test_a_file_that_does_not_match_is_not_kept(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"nope")

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        with pytest.raises(install.InstallError, match="sha256"):
            install._fetch_one(url, SHA, dest, 0)
    finally:
        _stop(server, thread)
    assert not dest.exists() and not (tmp_path / "pkg.tgz.part").exists()
