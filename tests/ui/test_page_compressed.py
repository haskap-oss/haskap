# tests/ui/test_page_compressed.py
# Purpose: Checks that the page is sent gzip-compressed to a browser that accepts it, unchanged once
#   decompressed, and sent plain to a client that does not ask for compression; and that it
#   is kept by the browser and revalidated (no-cache, an ETag per variant, a bodyless 304
#   while unchanged), with the built page itself cached until one of its files changes.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import json
import os
import threading
import urllib.error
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
        assert headers["Vary"].startswith("Accept-Encoding")
        assert int(headers["Content-Length"]) == len(body)
        assert headers["Content-Security-Policy"] == plain_headers["Content-Security-Policy"]
        assert gzip.decompress(body) == plain
        assert len(body) < len(plain) // 2


# A client can refuse gzip even when it accepts other encodings. Revalidate only the
# representation it can use, including when a wildcard allows gzip.
def test_the_page_honours_gzip_preferences_when_revalidating(live):
    headers, plain = _page(live, {})
    compressed, body = _page(live, {"Accept-Encoding": "gzip"})
    assert gzip.decompress(body) == plain
    for refused in ("gzip;q=0", "gzip ;q=0, *;q=1", "notgzip"):
        status, got, body = _page_status(
            live, {"Accept-Encoding": refused, "If-None-Match": compressed["ETag"]})
        assert status == 200 and got.get("Content-Encoding") is None
        assert got["ETag"] == headers["ETag"] and body == plain

    status, got, body = _page_status(
        live, {"Accept-Encoding": "br, *;q=0.5", "If-None-Match": compressed["ETag"]})
    assert status == 304 and got["Content-Encoding"] == "gzip" and body == b""


def test_an_api_answer_is_never_compressed(live):
    # (Answers that can hold data stay uncompressed, so compression cannot leak them.)
    req = urllib.request.Request(live + "/healthz", headers={"Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.headers.get("Content-Encoding") is None
        assert r.read() == b'{"ok": true}'


# GETs the page with the given headers, a 304 answer included.
# Returns: (the status, the response headers, the body as sent).
def _page_status(live, headers):
    try:
        with urllib.request.urlopen(urllib.request.Request(live + "/", headers=headers),
                                    timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_the_page_revalidates_with_an_etag_per_variant(live):
    status, plain_headers, plain = _page_status(live, {"Accept-Language": "en"})
    assert status == 200 and plain_headers["Cache-Control"] == "no-cache"
    etag = plain_headers["ETag"]
    assert "Accept-Language" in plain_headers["Vary"]

    # Unchanged: a bodyless 304 carrying the same ETag, policy and cache rules.
    status, headers, body = _page_status(
        live, {"Accept-Language": "en", "If-None-Match": etag})
    assert status == 304 and body == b"" and headers["ETag"] == etag
    assert headers["Cache-Control"] == "no-cache"
    assert headers["Content-Security-Policy"] == plain_headers["Content-Security-Policy"]

    # A stale ETag gets the page again.
    status, _headers, body = _page_status(
        live, {"Accept-Language": "en", "If-None-Match": '"stale"'})
    assert status == 200 and body == plain

    # The gzip variant has its own ETag; the plain one does not revalidate it.
    _s, gz_headers, gz = _page_status(
        live, {"Accept-Language": "en", "Accept-Encoding": "gzip"})
    assert gz_headers["ETag"] != etag and gzip.decompress(gz) == plain
    status, _h, body = _page_status(
        live, {"Accept-Language": "en", "Accept-Encoding": "gzip",
               "If-None-Match": gz_headers["ETag"]})
    assert status == 304 and body == b""
    status, _h, _b = _page_status(
        live, {"Accept-Language": "en", "Accept-Encoding": "gzip",
               "If-None-Match": etag})
    assert status == 200

    # Another language is another page with another ETag, and the English ETag
    # does not revalidate it.
    _s, de_headers, de = _page_status(live, {"Accept-Language": "de"})
    assert de != plain and de_headers["ETag"] != etag
    status, _h, _b = _page_status(
        live, {"Accept-Language": "de", "If-None-Match": etag})
    assert status == 200
    status, _h, body = _page_status(
        live, {"Accept-Language": "de", "If-None-Match": de_headers["ETag"]})
    assert status == 304 and body == b""


def test_the_built_page_is_cached_until_one_of_its_files_changes(tmp_path, monkeypatch):
    from harness.ui import words

    index = tmp_path / "index.html"
    index.write_bytes(b'<html lang="en"><body><div class="app">one</div></body></html>')
    parts = tmp_path / "page"
    parts.mkdir()
    (parts / "a.js").write_text("window.one = 1;")
    catalogues = tmp_path / "words"
    catalogues.mkdir()
    (catalogues / "fr.json").write_text(json.dumps({"one": "un"}))
    monkeypatch.setattr(server, "INDEX", index)
    monkeypatch.setattr(server, "PAGE_PARTS", parts)
    monkeypatch.setattr(server, "ASSET_FILES", {})
    monkeypatch.setattr(words, "WORDS", catalogues)
    words._CACHE.clear()
    server._PAGE_CACHE.clear()

    first = server.page_bytes()
    assert b"one" in first and b"window.one" in server.page_script("parts")
    assert server.page_bytes() is first          # kept, not rebuilt

    index.write_bytes(b'<html lang="en"><body><div class="app">two, longer</div>'
                      b'</body></html>')
    second = server.page_bytes()
    assert b"two, longer" in second and second is not first

    (parts / "a.js").write_text("window.two = 22;")
    third = server.page_bytes()                  # (it names the script by its version)
    assert third != second and b"window.two" in server.page_script("parts")

    french = server.page_bytes(lang="fr")
    assert b"/page/words-fr.js" in french and b'"un"' in server.page_script("words-fr")
    # Even when a copy preserves the timestamp, both caches must see the size change.
    path = catalogues / "fr.json"
    before = path.stat()
    path.write_text(json.dumps({"one": "une, plus long"}))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert server.page_bytes(lang="fr") != french
    assert b"une, plus long" in server.page_script("words-fr")
