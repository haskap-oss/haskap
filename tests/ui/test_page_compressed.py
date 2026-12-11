# tests/ui/test_page_compressed.py
# Purpose: Checks that the page is sent gzip-compressed to a browser that accepts it (a phone
#   or another computer on a slow link loads about 0.7 MB instead of 2.5 MB), unchanged once
#   decompressed, and sent plain to a client that does not ask for compression.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import threading
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]


# A UI server on a free port over a scratch runs folder.
# Returns: yields its base URL; shuts it down afterwards.
@pytest.fixture
def live(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


# GETs the page with the given headers.
# Returns: (the response headers, the body as sent).
def _page(live, headers):
    with urllib.request.urlopen(urllib.request.Request(live + "/", headers=headers),
                                timeout=20) as r:
        return r.headers, r.read()


def test_the_page_is_compressed_for_a_browser_that_accepts_gzip(live):
    plain_headers, plain = _page(live, {})
    assert plain_headers.get("Content-Encoding") is None
    assert plain.startswith(b"<!DOCTYPE html>") or plain.lstrip().lower().startswith(b"<!doctype")

    for _ in range(2):                       # the second answer comes from the cache
        headers, body = _page(live, {"Accept-Encoding": "gzip, deflate, br"})
        assert headers["Content-Encoding"] == "gzip"
        assert headers["Vary"] == "Accept-Encoding"
        assert int(headers["Content-Length"]) == len(body)
        assert headers["Content-Security-Policy"] == plain_headers["Content-Security-Policy"]
        assert gzip.decompress(body) == plain
        assert len(body) < len(plain) // 2


def test_an_api_answer_is_never_compressed(live):
    # (Answers that can hold data stay uncompressed, so compression cannot leak them.)
    req = urllib.request.Request(live + "/healthz", headers={"Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.headers.get("Content-Encoding") is None
        assert r.read() == b'{"ok": true}'
