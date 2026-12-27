# tests/entries/test_page_links.py
# Purpose: Checks what Haskap's search and page reading give a host agent
#   (harness.providers.search.fetch, harness.entries.search_service, the in-jail tool
#   adapters/_shared/injail/haskap_web_mcp.py): a page comes back as Markdown with its links' whole
#   addresses, or as its plain text or its HTML when asked for; what is saved, and quotations are
#   checked against, is its plain text; text files of any kind are read; a slow page is given the time
#   asked for; a search gives as many results as asked for, up to twenty, and is not cut.
# Used by: pytest.

from __future__ import annotations

import importlib.util
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import search_service
from harness.providers.search import fetch as F
from harness.providers.search.search import Hit, SearchResult
from harness.runtime import proxy
from tests.entries.test_entry_search import FakeBackend

TOOL = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / "haskap_web_mcp.py"
PAGE = """<html><head><meta charset="iso-8859-1"><title>Guide</title></head><body>
<nav><a href="/"><svg></svg></a></nav><h1>Caf\xe9 guide</h1><h2></h2>
<p>Read <a href="../docs/start(1).html?a=1&amp;b=2">the <b>first</b> steps</a>, or
<a href="#more">more below</a>, or <a href="javascript:go()">run it</a>.</p>
<a href="https://o.example/card"><h3>A card</h3><p>About it</p></a>
<pre><code>x = 1
y = 2</code></pre><p>Call <code>f()</code>.</p></body></html>"""


# Its pages: the one above, text of other kinds, and one that takes two seconds.
class Pages(BaseHTTPRequestHandler):
    def do_GET(self):
        kind, body = {
            "/a/page": ("text/html", PAGE.encode("iso-8859-1")),
            "/a/readme.md": ("text/markdown; charset=utf-8", b"# Read me"),
            "/a/feed": ("application/rss+xml", b"<rss>news</rss>"),
            "/a/app.js": ("application/javascript", b"let x = 1"),
            "/a/slow": ("text/plain", b"late"),
            "/a/long": ("text/plain", b"a" * 3_000_000),
            "/a/picture": ("image/png", b"\x89PNG")}[self.path]
        if self.path == "/a/slow":
            time.sleep(2)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def web(tmp_path, monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{srv.server_address[1]}/a"
    asked = []

    class Many(FakeBackend):
        def search(self, query, limit=5):
            asked.append((query, limit))
            return SearchResult(query=query, backend=self.name, cost_usd=0.0, hits=tuple(
                Hit(title=f"r{n}", url=f"https://e.example/{n}") for n in range(limit)))

    spec = importlib.util.spec_from_file_location("haskap_web_mcp_links", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    run = tmp_path / "run"
    with proxy.Proxy({}, log_path=run / "proxy.jsonl", run_id="run", generations={}) as p:
        monkeypatch.setattr(search_service, "backend_for", lambda state, route: (
            Many(search_service.counter_of(state)), ""))
        token, _gid, _ = search_service.mint(p.state, "jcode", "claude-code", "c", 60)
        monkeypatch.setenv("HASKAP_SEARCH_TOKEN", token)
        monkeypatch.setenv("HASKAP_FETCH_URL", p.base_url + search_service.FETCH_PATH)
        monkeypatch.setenv("HASKAP_SEARCH_URL", p.base_url + search_service.PATH)
        yield tool, site, run, asked
    srv.shutdown()


def test_a_page_keeps_its_links_and_its_quotes_are_checked_in_its_words(web):
    tool, site, run, _ = web
    said, failed = tool.call("fetch", {"url": f"{site}/page"})
    root = site.removesuffix("/a")
    assert not failed
    assert "# Café guide\n" in said and "\n## " not in said
    assert f"Read [the **first** steps]({root}/docs/start%281%29.html?a=1&b=2)" in said
    assert "or more below, or run it." in said
    assert "[A card About it](https://o.example/card)" in said
    assert "```\nx = 1\ny = 2\n```" in said and "`f()`" in said
    (row,) = search_service.searches(run)
    kept = (run / row["page"]).read_text("utf-8")
    assert "Read the first steps, or more below, or run it." in kept and "](" not in kept
    plain, _ = tool.call("fetch", {"url": f"{site}/page", "format": "text"})
    assert "Read the first steps," in plain and "](" not in plain
    html, _ = tool.call("fetch", {"url": f"{site}/page", "format": "html"})
    assert '<a href="#more">more below</a>' in html and "Caf\xe9" in html


def test_text_of_any_kind_is_read_and_a_picture_is_not(web):
    tool, site, _run, _ = web
    for name, words in (("readme.md", "# Read me"), ("feed", "<rss>news</rss>"),
                        ("app.js", "let x = 1")):
        said, failed = tool.call("fetch", {"url": f"{site}/{name}"})
        assert not failed and words in said, said
    said, failed = tool.call("fetch", {"url": f"{site}/picture"})
    assert failed and "image/png is not read" in said


def test_a_slow_page_has_the_time_asked_for(web):
    tool, site, _run, _ = web
    said, failed = tool.call("fetch", {"url": f"{site}/slow", "timeout": 1})
    assert failed and "time limit" in said
    assert "late" in tool.call("fetch", {"url": f"{site}/slow", "timeout": 20})[0]
    assert [search_service._seconds({"timeout": t}) for t in (None, "x", 0, 90, 900, -4)] == [
        30, 30, 30, 90, 120, 1]


# A page past the old two megabytes is read whole.
def test_a_long_page_is_read_whole(web):
    tool, site, run, _ = web
    assert not tool.call("fetch", {"url": f"{site}/long"})[1]
    (row,) = search_service.searches(run)
    assert row["bytes"] == 3_000_000 and not row["truncated"]


def test_a_search_gives_what_it_was_asked_for(web):
    tool, _site, _run, asked = web
    words = "how " * 300
    said, failed = tool.call("search", {"query": words, "max_results": 20})
    assert not failed and said.count('"title"') == 20
    assert asked == [(words.strip(), 20)]
    assert tool.call("search", {"query": "a", "max_results": 99})[0].count('"title"') == 20


# Markup out of order marks nothing wrong and loses no words.
@pytest.mark.parametrize("html,text", [
    ("<b>bold </b>next <strong><p>block</p></strong>", "**bold** next\n\nblock"),
    ("<a href=/un>open <a href=/two>two</a>", "[open](https://e.example/un) [two](https://e.example/two)"),
    ("<base href='https://o.example/'><a href=z>z</a> <a href='mailto:a@b.c'>mail</a>",
     "[z](https://o.example/z) [mail](mailto:a@b.c)"),
    ("<a href=/p><img alt='A logo'></a><a href=/q><img></a>", "[A logo](https://e.example/p)"),
    ("<pre>a <b>b</b> <a href=/x>c</a></pre>", "```\na b c\n```"),
    ("<a href='data:text/html,x'>data</a> <a href='https://e.example/" + "x" * 2000 + "'>long</a>",
     "data long")])
def test_markdown_of_odd_markup(html, text):
    page = F.FetchResult("u", "https://e.example/", 200, "text/html", 0, "", "", "", False, "plain",
                         html=html)
    assert F.markdown(page) == text
