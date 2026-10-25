# tests/research_vision/test_own_citations.py
# Purpose: Checks that searches a research agent's own runtime ran get their citations
#   from the agent's recorded answer.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The helper path's rule (native.cited: the URLs an answer names that the
# search returned) applies to the agent's own answer when it is recorded: its
# findings' text and the pages it reports (the sources its findings cite). A URL
# the search did not return is never a citation, and a helper's search keeps
# its own citations. Synthetic records only.

from __future__ import annotations

import json
from pathlib import Path

from harness.agents.schemas import ApproachOut, CompareOut
from harness.research import evidence, native, own_citations
from harness.research.records import ResearchLog
from harness.research.run import RunResearch
from harness.research.search import Hit, SearchResult

PYPI = "https://pypi.org/project/Flask/"
ARGS = "https://flask.palletsprojects.com/en/stable/api/#flask.Request.args"
CHANGES = "https://flask.palletsprojects.com/en/stable/changes/"
OTHER = "https://example.org/flask-tutorial"


# Returns: The rows of run/research.jsonl.
def _rows(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "research.jsonl").read_text().splitlines()]


# Records an own-runtime search with three hits, a helper's search with one hit, and a
# fetched source from the first search.
# Returns: The research log.
def _world(run: Path) -> ResearchLog:
    log = ResearchLog(run, agent="rnd_compare")
    log.add_search(SearchResult(query="flask latest release", backend="claude-websearch",
                                hits=(Hit("Flask · PyPI", PYPI), Hit("Changes", CHANGES),
                                      Hit("A tutorial", OTHER)), cost_usd=0.0),
                   via="own", connection="claude-code", citations=[])
    log.add_search(SearchResult(query="flask request args", backend="claude-websearch",
                                hits=(Hit("API", ARGS),), cost_usd=0.0),
                   via="helper", connection="glm", citations=[])
    log._write("source", {"id": "src-0000000001", "via": "search", "query": "flask latest release",
                          "requested_url": CHANGES, "final_url": CHANGES})
    return log


# Returns: A CompareOut whose first approach names one hit and cites the fetched source,
#   and whose second names a URL no search returned.
def _answer() -> CompareOut:
    a = ApproachOut(id="A1", overview=f"Flask 3.1.3 is the latest release (per {PYPI}); request.args "
                                      f"is documented at {ARGS}.", tradeoffs="t",
                    sources=["src-0000000001"])
    b = ApproachOut(id="A2", overview="As A1; see https://not-returned.example/page.", tradeoffs="t")
    c = ApproachOut(id="A3", overview="As A1.", tradeoffs="t")
    return CompareOut(approaches=[a, b, c])


# Recording the answer gives the own-runtime search exactly the named hit and the cited
# source as citations, once, while the helper's search keeps none.
def test_the_agents_answer_gives_its_own_runtime_searches_their_citations(tmp_path):
    _world(tmp_path)
    rr = RunResearch(run_dir=tmp_path, roles={}, backend=None)
    assert rr.note_findings("rnd_compare", _answer()) >= 1
    [row] = [r for r in _rows(tmp_path) if r["kind"] == own_citations.KIND]
    # PYPI named in the finding, CHANGES reported as the source it cites; OTHER
    # is not named, and a URL the search did not return is never a citation.
    assert row["citations"] == [PYPI, CHANGES]
    assert (row["query"], row["agent"]) == ("flask latest release", "rnd_compare")
    found = {s["query"]: s for s in evidence.searches(tmp_path)}
    assert found["flask latest release"]["citations"] == [PYPI, CHANGES]
    # A helper's search keeps the citations its helper's answer gave (none here),
    # even though the agent's answer names ARGS.
    assert found["flask request args"]["citations"] == []
    # Recorded once: a second answer recorded adds nothing for the same search.
    rr.note_findings("rnd_compare", _answer())
    assert len([r for r in _rows(tmp_path) if r["kind"] == own_citations.KIND]) == 1


# An answer that names none of the results records no citations.
def test_an_answer_that_names_none_of_the_results_cites_nothing(tmp_path):
    _world(tmp_path)
    plain = CompareOut(approaches=[ApproachOut(id=f"A{i}", overview="No links.", tradeoffs="t")
                                   for i in (1, 2, 3)])
    RunResearch(run_dir=tmp_path, roles={}, backend=None).note_findings("rnd_compare", plain)
    assert not [r for r in _rows(tmp_path) if r["kind"] == own_citations.KIND]
    assert {s["query"]: s["citations"] for s in evidence.searches(tmp_path)}[
        "flask latest release"] == []


# The URL Claude Code's summary cites after its Links block counts as a citation, as the
# helper path reads it.
def test_the_runtimes_own_cited_summary_counts_when_the_search_is_recorded():
    item = {"type": "webSearch", "query": "q",
            "text": f'Links: [{{"title": "PyPI", "url": "{PYPI}"}}]\nFlask 3.1.3, see {PYPI}'}
    hits = native.result_of(item, "claude-websearch").hits
    assert native.cited("", hits, *native.cited_texts(item)) == [PYPI]


# A native search noted from Claude Code is recorded with only the link its summary
# cites.
def test_an_own_runtime_search_is_recorded_with_what_its_runtimes_summary_cites(tmp_path):
    from harness.research.tools import ResearchSetup, install, note_native, uninstall

    setup = ResearchSetup(log=ResearchLog(tmp_path, agent="rnd_compare"), charge=lambda u, d: None,
                          permit=lambda t, u: None, web=frozenset({"fetch_url"}))
    handle = install(setup)
    try:
        note_native(handle, {"type": "webSearch", "id": "ws1", "query": "flask", "status": "completed",
                             "text": f'Links: [{{"title": "PyPI", "url": "{PYPI}"}}, '
                                     f'{{"title": "Tutorial", "url": "{OTHER}"}}]\n'
                                     f"Flask 3.1.3 is current ({PYPI})."}, "claude-code")
    finally:
        uninstall(handle)
    [row] = _rows(tmp_path)
    assert row["kind"] == "search" and row["citations"] == [PYPI]
