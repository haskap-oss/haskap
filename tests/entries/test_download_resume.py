# tests/entries/test_download_resume.py
# Purpose: A catalog download that stops early is kept and continued, including on a later
#   try whose file is somewhere else, and the finished file is still accepted only when its
#   sha256 matches the pin.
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


def test_a_body_that_closes_early_is_continued_before_it_is_given_up(tmp_path):
    sent = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            sent["n"] += 1
            if sent["n"] == 1:
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                self.wfile.write(BODY[:1000])
                return
            assert self.headers.get("Range") == "bytes=1000-"
            rest = BODY[1000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and sent["n"] == 2


def test_a_download_that_keeps_closing_early_is_kept_for_the_next_try(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")

    class Short(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY[:1000])

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Short)
    first = tmp_path / "first.tgz"
    try:
        with pytest.raises(install.InstallError, match="kept"):
            install._fetch(url, SHA, first, "", len(BODY))
    finally:
        _stop(server, thread)
    part = tmp_path / "store" / "incoming" / f"{SHA}.part"
    assert part.read_bytes() == BODY[:1000] and not first.exists()

    class Rest(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.headers.get("Range") == "bytes=1000-"
            rest = BODY[1000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Rest)
    second = tmp_path / "second.tgz"
    try:
        # A different path: the kept bytes are found by the pin, which outlives the first file.
        install._fetch(url, SHA, second, "", len(BODY))
    finally:
        _stop(server, thread)
    assert second.read_bytes() == BODY
    assert not (tmp_path / "store" / "incoming" / SHA).exists()
    assert not part.exists()


def test_a_finished_part_the_server_will_not_pass_is_accepted(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(BODY)}")
            self.end_headers()

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY)
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY


def test_a_short_whole_file_answer_after_a_range_does_not_drop_what_was_kept(tmp_path):
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            if calls["n"] == 1:
                assert self.headers.get("Range") == "bytes=1000-"
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                self.wfile.write(BODY[:500])
                return
            assert self.headers.get("Range") == "bytes=1000-"
            rest = BODY[1000:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)

        def log_message(self, *_a):
            pass

    server, thread, url = _serve(Handler)
    dest = tmp_path / "pkg.tgz"
    (tmp_path / "pkg.tgz.part").write_bytes(BODY[:1000])
    try:
        install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert dest.read_bytes() == BODY and calls["n"] == 2


def test_a_range_the_server_rejects_is_read_from_the_start(tmp_path):
    calls = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls["n"] += 1
            if self.headers.get("Range"):
                self.send_response(416)
                self.end_headers()
                return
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
    assert dest.read_bytes() == BODY and calls["n"] == 2


def test_a_finished_file_of_the_wrong_size_is_not_kept(tmp_path):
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
        with pytest.raises(install.InstallError, match="not the pinned"):
            install._fetch_one(url, SHA, dest, len(BODY))
    finally:
        _stop(server, thread)
    assert not dest.exists() and not (tmp_path / "pkg.tgz.part").exists()
