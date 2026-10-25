# tests/planning/test_planner_fetch_sources.py
# Purpose: Checks how the Task Planner shows the pages it reads and keeps the web sources its
#   answer relied on.
# Used by: pytest (scripts/run_tests.py collects it).
# A turn that reads pages (`fetch_url`) shows them in one conversation line; the pages its
# answer names are kept as web sources with how they were obtained (searched or fetched); a
# page it read is named by its own title, and a source known only from a search listing says
# so. Turns run on the production path of tests/planning/test_planner_search.py
# (`spec.metered_run` through the SDK and the egress proxy, against the OpenAI API stand-in);
# the search backend and the fetched pages are stand-ins, so nothing reaches a provider.

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from harness.decide import ticket_doc
from harness.research import planner_search as ps
from harness.research import tools as research_tools
from harness.research.fetch import FetchResult
from harness.research.search import Hit, SearchResult
from tests.planning import test_planner_search as base
from tests.planning.test_planner_search import apis, home  # noqa: F401 - fixtures

SLUG = "Pin python-slugify to its latest release: which is the latest version on PyPI?"
JSON_URL = "https://pypi.org/pypi/python-slugify/json"
LIBIO = "https://libraries.io/pypi/python-slugify"
OTHER = "https://example.org/slugify-notes"
STALE = "python-slugify 8.0.4 on PyPI - Libraries.io"
FRESH = "python-slugify 9.1.3 - Libraries.io"
TICKET = {**base.TICKET, "problem": "requirements.txt pins python-slugify 8.0.4; pin the latest.",
          "definition_of_done": "1. requirements.txt pins python-slugify==9.1.3.",
          "acceptance_criteria": ["requirements.txt pins python-slugify==9.1.3"]}


# Replaces research.tools.fetch with a stand-in that serves `pages` ({url: title}), each page
# saying its latest release is 9.1.3.
# Returns: the list of URLs fetched, appended to on every read.
# Side effects: monkeypatches harness.research.tools.fetch.
def _pages(monkeypatch, pages: dict[str, str]) -> list[str]:
    read: list[str] = []

    # Stand-in fetch: records the URL and returns a 200 HTML FetchResult titled from `pages`.
    def fetch(url, **_k):
        read.append(url)
        text = f"{pages[url]}\nLatest release 9.1.3."
        return FetchResult(requested_url=url, final_url=url, status=200,
                           content_type="text/html", byte_count=len(text),
                           sha256=hashlib.sha256(text.encode()).hexdigest(), title=pages[url],
                           fetched_at="2026-10-15T14:00:00+00:00", truncated=False, text=text)

    monkeypatch.setattr(research_tools, "fetch", fetch)
    return read


# Returns: the planner's finished answer from test_planner_search.READY with this module's
#   python-slugify ticket, the given notes and a fixed reply.
def _ready(notes: str) -> dict:
    return {**base.READY, "ticket": TICKET, "notes": notes,
            "reply": "The task pins python-slugify 9.1.3."}


# Returns: the Notes section of the session's saved ticket.
def _notes(s) -> str:
    return ticket_doc.parse(Path(s.ticket_path).read_text())[0].notes


# A turn that only calls fetch_url (three reads of one page, no search) shows one Read line
# with page and read counts, and keeps the cited page as fetched and read in the ticket notes.
@pytest.mark.usefixtures("web_search_on")
def test_a_turn_that_only_fetches_shows_its_reads_and_keeps_the_page_it_relied_on(
        home, apis, tmp_path, monkeypatch):  # noqa: F811
    read = _pages(monkeypatch, {JSON_URL: ""})
    apis.replies["openai"] = [{"tool": "fetch_url", "args": {"url": JSON_URL}}] * 3 + [
        {"tool": "finish", "args": _ready(f"python-slugify 9.1.3 is the latest ({JSON_URL}).")}]
    s, backend = base._turn(tmp_path, monkeypatch, base._session(SLUG))
    assert s.status == "ready", (s.status, s.problems)
    assert read == [JSON_URL] * 3 and backend.queries == []
    run_dir = tmp_path / "runs" / "spec-turn-1"
    # No search: no "Searched" line, but one line for the pages it read.
    assert ps.turn_lines(run_dir) == []
    assert ps.turn_reads(run_dir) == {"line": f"Read: {JSON_URL} (1 page, 3 reads)", "pages": 1,
                                      "reads": 3, "urls": [JSON_URL]}
    # The page the answer relied on is kept, as fetched (not searched) and read.
    assert s.web_sources == [{"url": JSON_URL, "title": "", "query": "", "via": "fetched",
                              "read": True}]
    notes = _notes(s)
    assert "untrusted pages from the web" in notes and f"- {JSON_URL} (fetched directly)" in notes


# A page fetched after a search is kept and noted under its own fetched title, never the stale
# listing title, and an uncited listing result is left out.
@pytest.mark.usefixtures("web_search_on")
def test_a_page_read_after_a_search_is_named_by_its_own_title_never_the_stale_listing(
        home, apis, tmp_path, monkeypatch):  # noqa: F811
    # Stand-in search: records the query and lists the stale Libraries.io entry and one other page.
    def search(self, query, limit):
        self.queries.append(query)
        return SearchResult(query=query, backend="stand-in", cost_usd=0.0, hits=(
            Hit(title=STALE, url=LIBIO, snippet="8.0.4"), Hit(title="Notes", url=OTHER)))

    monkeypatch.setattr(base.Backend, "search", search)
    _pages(monkeypatch, {LIBIO: FRESH})
    apis.replies["openai"] = [
        {"tool": "web_search", "args": {"query": "python-slugify latest release"}},
        {"tool": "fetch_url", "args": {"url": LIBIO}},
        {"tool": "finish", "args": _ready(f"9.1.3 is the latest release ({LIBIO}).")}]
    s, _backend = base._turn(tmp_path, monkeypatch, base._session(SLUG))
    assert s.status == "ready", (s.status, s.problems)
    run_dir = tmp_path / "runs" / "spec-turn-1"
    assert ps.turn_reads(run_dir)["line"] == f"Read: {LIBIO} (1 page)"
    assert s.web_sources == [{"url": LIBIO, "query": "python-slugify latest release",
                              "via": "searched", "read": True, "title": FRESH}]
    notes = _notes(s)
    assert (f"- {LIBIO} — page title: {FRESH} (searched: python-slugify latest release; "
            "page read)") in notes, notes
    assert "8.0.4" not in notes and OTHER not in notes


# Writes `rows` as the run directory's research.jsonl.
# Side effects: creates run_dir and overwrites research.jsonl.
def _record(run_dir: Path, rows: list[dict]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "research.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


# Returns: a research.jsonl source row (a page read) for `url` with the given title.
def _source(url, title, *, via="direct", query="", agent="spec", status=200):
    return {"kind": "source", "agent": agent, "via": via, "query": query, "requested_url": url,
            "final_url": url, "status": status, "title": title}


# A source known only from a listing is marked as such in the evidence block and takes the
# page's own title once a later turn reads it; uncited, failed and other agents' reads are not
# kept, and a turn with no reads gives no Read line.
def test_a_source_known_only_from_a_listing_says_so_and_is_upgraded_once_read(tmp_path):
    turn1, turn2 = tmp_path / "t1", tmp_path / "t2"
    _record(turn1, [{"kind": "search", "agent": "spec", "query": "slugify latest", "at": "a",
                     "results": [{"title": STALE, "url": LIBIO}, {"title": "x", "url": OTHER}]}])
    answer = {"notes": f"see {LIBIO}"}
    [only] = ps.cited(turn1, answer)
    assert only == {"url": LIBIO, "query": "slugify latest", "via": "searched", "read": False,
                    "title": STALE}
    line = ps.evidence_block([only]).splitlines()[1]
    assert line == (f"- {LIBIO} — search listing title, not the page's: {STALE} "
                    "(searched: slugify latest; page not read)"), line
    # A later turn reads the page: the kept source takes the page's own title.
    _record(turn2, [_source(LIBIO, FRESH), _source(OTHER, "not named by the answer"),
                    _source("https://e.org/gone", "gone", status=404),
                    _source(LIBIO, "another agent's", agent="research")])
    s = type("S", (), {"web_sources": []})()
    ps.keep(s, [only])
    ps.keep(s, ps.cited(turn2, {"notes": f"9.1.3 per {LIBIO}; https://e.org/gone"}))
    assert s.web_sources == [{"url": LIBIO, "query": "slugify latest", "via": "searched",
                              "read": True, "title": FRESH}]
    assert ps.turn_reads(turn2)["line"] == f"Read: {LIBIO} and 1 other (2 pages)"
    assert ps.turn_reads(turn1) == {}
    # An older record (no `read` field): its title came from a listing, and the block says so.
    old = ps.evidence_block([{"url": LIBIO, "title": STALE, "query": "q"}])
    assert "search listing title, not the page's" in old and "page title" not in old
