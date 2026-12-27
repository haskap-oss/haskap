# tests/entries/test_engine_search.py
# Purpose: Tests web search on a search engine of the person's own (harness/providers/search/
#   engine_search.py): what each engine is asked and how its answer is read, against stand-in servers on
#   this computer; that a search of an entry goes there before any plan once it is chosen, through the
#   run's own proxy and record; and that no key is followed elsewhere or said in an error.
# Used by: pytest.

from __future__ import annotations

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.entries import accounts, search_service
from harness.providers.search import engine_search, helper_search
from harness.providers.search.search import (
    SearchError,
    SearchRateLimited,
    SearchUnavailable,
)
from harness.runtime import proxy, search_settings


# An engine that answers ``status`` and ``doc`` and keeps what it was asked.
class Engine:
    def __init__(self) -> None:
        self.status, self.doc, self.to, self.asked = 200, {}, "", []
        mine = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                n = int(self.headers.get("Content-Length") or 0)
                mine.asked.append((self.command, self.path, dict(self.headers),
                                   json.loads(self.rfile.read(n)) if n else None))
                body = json.dumps(mine.doc).encode()
                self.send_response(mine.status)
                if mine.to:
                    self.send_header("Location", mine.to)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "entry-accounts.json")
    monkeypatch.setattr(search_settings, "_path", lambda: tmp_path / "web-search.json")
    e = Engine()
    yield e
    e.srv.shutdown()


def _search(name, query="haskap jam", limit=5, most=None):
    return engine_search.EngineSearch(engine_search.route_for(name),
                                      helper_search.SearchCounter(limit=most)).search(query, limit)


def test_a_searxng_of_the_persons_is_asked_as_jcode_asks_it(engine):
    accounts.save("search-searxng", {"SEARXNG_URL": engine.url + "/"})
    engine.doc = {"results": [{"title": "Jam", "url": "https://a.example/jam", "content": "Boil it."},
                              {"title": "none", "url": ""}, {"url": "https://b.example/"}]}
    got = _search("search-searxng")
    _m, path, headers, _b = engine.asked[0]
    assert dict(urllib.parse.parse_qsl(path.partition("?")[2])) == {"q": "haskap jam", "format": "json"}
    assert path.startswith("/search?") and "Authorization" not in headers
    assert [(h.title, h.url, h.snippet) for h in got.hits] == [
        ("Jam", "https://a.example/jam", "Boil it."), ("https://b.example/", "https://b.example/", "")]
    engine.status = 403
    with pytest.raises(SearchError, match="allow the json format"):
        _search("search-searxng")


def test_kagi_is_asked_with_the_persons_key(engine, monkeypatch):
    monkeypatch.setattr(engine_search, "KAGI_URL", engine.url + "/api/v1/search")
    accounts.save("search-kagi", {"KAGI_API_KEY": "kagi-secret-key"})
    engine.doc = {"data": {"search": [{"title": "Jam", "url": "https://a.example/", "snippet": "s"}]}}
    assert [h.url for h in _search("search-kagi", limit=3).hits] == ["https://a.example/"]
    method, path, headers, body = engine.asked[0]
    assert (method, path) == ("POST", "/api/v1/search")
    assert headers["Authorization"] == "Bearer kagi-secret-key"
    assert body == {"query": "haskap jam", "workflow": "search", "limit": 3}
    # Its key is never taken elsewhere, and no error says it.
    engine.status, engine.to = 302, engine.url + "/other"
    with pytest.raises(SearchError) as said:
        _search("search-kagi")
    assert len(engine.asked) == 2 and "kagi-secret-key" not in str(said.value)
    engine.status, engine.to = 429, ""
    with pytest.raises(SearchRateLimited):
        _search("search-kagi")


def test_an_address_of_the_persons_is_asked_as_they_say(engine):
    accounts.save("search-custom", {
        "SEARCH_URL": engine.url + "/find?lang=en&q=old", "SEARCH_COUNT_NAME": "n",
        "SEARCH_PARAMS": '{"lang": "de"}', "SEARCH_HEADERS": '{"X-Key": "secret-one"}',
        "SEARCH_RESULTS_POINTER": "/web/0/hits", "SEARCH_TITLE_POINTER": "/na~1me", "SEARCH_URL_POINTER": "/at/href",
        "SEARCH_SNIPPET_POINTER": "/lines/1"})
    engine.doc = {"web": [{"hits": [{"na/me": "Jam", "at": {"href": "https://a.example/"},
                                     "lines": ["x", "Boil it."]}]}]}
    (hit,) = _search("search-custom", limit=4).hits
    assert (hit.title, hit.url, hit.snippet) == ("Jam", "https://a.example/", "Boil it.")
    method, path, headers, _b = engine.asked[0]
    assert method == "GET" and headers["X-Key"] == "secret-one"
    assert dict(urllib.parse.parse_qsl(path.partition("?")[2])) == {"lang": "de", "q": "haskap jam", "n": "4"}
    accounts.save("search-custom", {"SEARCH_METHOD": "post", "SEARCH_BODY": '{"deep": true}',
                                    "SEARCH_QUERY_NAME": "text"})
    _search("search-custom", limit=4)
    method, path, _h, body = engine.asked[1]
    assert (method, body) == ("POST", {"deep": True, "text": "haskap jam", "n": 4})
    # What cannot be used is said before anything is sent.
    for bad in ({"SEARCH_PARAMS": "[1]"}, {"SEARCH_PARAMS": "", "SEARCH_URL": "ftp://a.example/"},
                {"SEARCH_URL": "https://me:pw@a.example/"}):
        accounts.save("search-custom", bad)
        with pytest.raises(SearchUnavailable):
            _search("search-custom")
    assert len(engine.asked) == 2


# Chosen, it answers an entry's searches before any plan, on the run's count and in its record; not
# connected any more, it is passed over.
def test_an_entrys_searches_go_to_the_chosen_engine(engine, tmp_path, monkeypatch):
    from tests.entries.test_entry_search import _post

    refused = search_settings.save({"engine": "search-searxng"})
    assert not refused["ok"] and "SearXNG" in refused["error"]
    assert not search_settings.save({"engine": "search-other"})["ok"]
    accounts.save("search-searxng", {"SEARXNG_URL": engine.url})
    before, _why = search_service.route_for("anthropic", {})
    assert before is None
    assert search_settings.save({"engine": "search-searxng"})["settings"]["engine"] == "search-searxng"
    engine.doc = {"results": [{"title": "Jam", "url": "https://a.example/jam", "content": "Boil it."}]}
    runs = tmp_path / "runs" / "r-1"
    with proxy.Proxy({}, log_path=runs / "proxy.jsonl", run_id="r-1", generations={}) as p:
        token, gid, why = search_service.mint(p.state, "gpt-researcher", "anthropic", "c1", 60)
        assert token and gid and not why
        status, got = _post(p.base_url, search_service.PATH, {"query": "haskap jam"}, token)
    assert status == 200 and [r["url"] for r in got["results"]] == ["https://a.example/jam"], got
    (row,) = search_service.searches(runs)
    assert row["connection"] == "search-searxng" and row["status"] == "searched"
    assert engine.url not in json.dumps(got) + json.dumps(row)
    accounts.save("search-searxng", {"SEARXNG_URL": ""})
    assert engine_search.chosen() is None and search_service.route_for("anthropic", {})[0] is None


# A run started with a limit of its own keeps it, and what is not a question for the web is not sent.
def test_the_runs_own_limit_holds(engine):
    accounts.save("search-searxng", {"SEARXNG_URL": engine.url})
    with pytest.raises(helper_search.SearchLimitReached):
        _search("search-searxng", most=0)
    with pytest.raises(SearchError):
        _search("search-searxng", query="  ")
    assert not engine.asked
