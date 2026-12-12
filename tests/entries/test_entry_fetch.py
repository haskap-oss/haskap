# tests/entries/test_entry_fetch.py
# Purpose: Checks opening the pages behind search results for catalog entries
#   (harness.entries.search_service, FETCH_PATH), through a real Proxy and a page served on
#   loopback (the test suite's process fetches only local stand-ins): a page is fetched under
#   the research fetch's rules, its text saved in the run folder and recorded with its URL,
#   time and sha256 beside the searches; the run's fetch limit refuses a fetch past it before
#   anything is sent; a private or loopback address is refused (and given back) where the
#   rules apply; a search engine's results page is refused; the quote check finds a
#   quotation of a page only in the page as the run saved it before the report was written,
#   and says so of a page the run never fetched; GPT Researcher's retriever reads the full
#   pages until the fetches are used up; PaperQA's ask program adds the pages found as text
#   papers.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.checks import quotes
from harness.entries import registry, search_service
from harness.runtime import proxy
from tests.entries.test_entry_search import FakeBackend, _post

PAGE = ("<html><head><title>Haskap breeding</title></head><body><h1>Haskap</h1>"
        "<p>The University of Saskatchewan began breeding haskap for commercial growers "
        "in the 1990s.</p></body></html>")


class Pages(BaseHTTPRequestHandler):
    def do_GET(self):
        out = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.fixture
def site():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# A search backend whose results are pages of the stand-in site.
def _backend(site):
    class Site(FakeBackend):
        def search(self, query, limit=5):
            from harness.providers.search.search import Hit, SearchResult

            super().search(query, limit)          # takes one of the run's searches
            return SearchResult(query=query, backend=self.name, cost_usd=0.0, hits=(
                Hit(title="Haskap breeding", url=f"{site}/haskap", snippet="breeding"),
                Hit(title="Other", url=f"{site}/other", snippet="Another page.")))

    return Site


@pytest.fixture
def service(tmp_path, monkeypatch, site):
    run = tmp_path / "run"
    with proxy.Proxy({}, log_path=run / "proxy.jsonl", run_id="run", generations={}) as p:
        p.state.search_limit, p.state.fetch_limit = 3, 1
        cls = _backend(site)
        monkeypatch.setattr(search_service, "backend_for", lambda state, route: (
            cls(search_service.counter_of(state)), ""))
        token, _gid, _ = search_service.mint(p.state, "gpt-researcher", "claude-code", "c", 60)
        yield {"p": p, "token": token, "run": run, "site": site}


def test_a_page_is_fetched_saved_and_recorded_and_the_limit_holds(service, monkeypatch):
    p, token, run, site = service["p"], service["token"], service["run"], service["site"]
    status, doc = _post(p.base_url, search_service.FETCH_PATH, {"url": f"{site}/haskap#x"},
                        token)
    assert status == 200, doc
    assert "began breeding haskap" in doc["text"] and doc["title"] == "Haskap breeding"
    assert doc["left"] == 0 and "untrusted" in doc["note"]
    # Past the run's fetch limit: refused, nothing sent.
    status, doc = _post(p.base_url, search_service.FETCH_PATH, {"url": f"{site}/other"}, token)
    assert status == 429 and "used up" in doc["error"]["message"]
    (row,) = [r for r in search_service.searches(run) if r["status"] == "fetched"]
    assert row["url"] == f"{site}/haskap" and row["kind"] == "fetch"
    saved = run / row["page"]
    import hashlib

    assert hashlib.sha256(saved.read_bytes()).hexdigest() == row["text_sha256"]
    assert "began breeding" in saved.read_text(encoding="utf-8") and len(row["sha256"]) == 64
    assert row["ts"] and row["fetched_at"]
    pages = search_service.pages_for_check(run)
    assert set(pages) == {f"{site}/haskap"}
    # Fetched after the report: not what it could have quoted.
    assert search_service.pages_for_check(run, until=time.time() - 3600) == {}
    # A saved page changed since: not checked against.
    saved.write_text("something else", encoding="utf-8")
    assert search_service.pages_for_check(run) == {}


def test_private_loopback_and_search_pages_are_refused(service, monkeypatch):
    from harness.providers.search import fetch as research_fetch

    p, token, site = service["p"], service["token"], service["site"]
    # As in a real run, where only public addresses are fetched.
    monkeypatch.setattr(research_fetch, "_local_only_process", lambda: False)
    for url in (f"{site}/haskap", "http://10.0.0.1/x", "http://169.254.169.254/latest"):
        status, doc = _post(p.base_url, search_service.FETCH_PATH, {"url": url}, token)
        assert status == 403, (url, doc)
    status, doc = _post(p.base_url, search_service.FETCH_PATH,
                        {"url": "https://www.google.com/search?q=haskap"}, token)
    assert status == 403 and "web search" in doc["error"]["message"]
    # None of them used the run's one fetch.
    assert search_service.fetch_counter_of(p.state).left == 1
    other, _ = p.state.mint(role="entry:x", entry_id="x", ttl=60, adapter="anthropic")
    assert _post(p.base_url, search_service.FETCH_PATH, {"url": site}, other)[0] == 403


def test_the_quote_check_reads_only_the_pages_the_run_fetched(service):
    p, token, run, site = service["p"], service["token"], service["run"], service["site"]
    assert _post(p.base_url, search_service.FETCH_PATH, {"url": f"{site}/haskap"}, token)[0] \
        == 200
    report = (f'Its program "began breeding haskap for commercial growers" '
              f"([Haskap breeding]({site}/haskap)).\n\n"
              f'It says "haskap is grown on every continent today" ([Other]({site}/other)).\n\n'
              f'And "breeding haskap for the moon landing" ([Haskap breeding]({site}/haskap)).\n')
    got = quotes.check(report, {}, pages=quotes.pages_of(search_service.pages_for_check(run)))
    assert got["found"] == [{"quote": "began breeding haskap for commercial growers",
                             "source": f"{site}/haskap"}]
    why = {m["quote"]: m["why"] for m in got["missing"]}
    assert "did not fetch" in why["haskap is grown on every continent today"]
    assert why["breeding haskap for the moon landing"] == "not found in the page this run fetched"
    # A quotation citing no link is looked for in the pages the run fetched too.
    plain = 'Bors aimed for "began breeding haskap for commercial growers" (Saskatchewan, n.d.).'
    got = quotes.check(plain, {}, pages=quotes.pages_of(search_service.pages_for_check(run)))
    assert got["passed"] and got["found"][0]["source"] == f"{site}/haskap"
    # With no pages given, a web citation fails as before, saying the run fetched none.
    assert all("did not fetch" in m["why"] for m in quotes.check(report, {})["missing"])


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gpt_researchers_retriever_reads_the_pages_until_the_fetches_are_used_up(
        service, monkeypatch, tmp_path):
    p, token = service["p"], service["token"]
    shim = Path(registry.entries()["gpt-researcher"].adapter_dir) / "shim"
    mod = _module(shim / "haskap_gptr_retriever.py", "gptr_fetch_t")
    monkeypatch.setenv("HASKAP_SEARCH_URL", p.base_url + search_service.PATH)
    monkeypatch.setenv("HASKAP_FETCH_URL", p.base_url + search_service.FETCH_PATH)
    monkeypatch.setenv("HASKAP_SEARCH_TOKEN", token)
    monkeypatch.setenv("HASKAP_SEARCH_NOTES", str(tmp_path / "notes.jsonl"))
    got = mod.HaskapSearch("haskap breeding").search(5)
    assert "began breeding haskap" in got[0]["raw_content"]       # the page itself
    assert "began breeding" not in got[1]["raw_content"]          # fetches used up: snippet
    assert "Another page." in got[1]["raw_content"]
    note = json.loads((tmp_path / "notes.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert note["read"] == [got[0]["url"]]


def test_paperqa_adds_the_pages_one_search_finds_as_text_papers(service, monkeypatch, tmp_path):
    p, token = service["p"], service["token"]
    search_service.fetch_counter_of(p.state).limit = 2
    shim = Path(registry.entries()["paper-qa"].adapter_dir) / "shim"
    mod = _module(shim / "haskap_pqa_ask.py", "pqa_ask_t")
    monkeypatch.setenv("HASKAP_SEARCH_URL", p.base_url + search_service.PATH)
    monkeypatch.setenv("HASKAP_FETCH_URL", p.base_url + search_service.FETCH_PATH)
    monkeypatch.setenv("HASKAP_SEARCH_TOKEN", token)
    papers = tmp_path / "papers"
    papers.mkdir()
    web = mod.web_papers("Who bred the haskap?", papers)
    assert sorted(web) == ["web-1.txt", "web-2.txt"] and all(w["read"] for w in web.values())
    text = (papers / "web-1.txt").read_text(encoding="utf-8")
    assert text.startswith("Haskap breeding\nURL: ") and "began breeding haskap" in text
    rows = search_service.searches(service["run"])
    assert [r.get("kind", "search") for r in rows] == ["search", "fetch", "fetch"]
