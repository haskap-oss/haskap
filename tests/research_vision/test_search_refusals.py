# tests/research_vision/test_search_refusals.py
# Purpose: Checks search that a provider refused for a subscription's sign-in, kept as the
#   route's status (harness.providers.search.refusals): a new pinned runtime clears it, its
#   reason is the provider's words cut short, a sandboxed run is told it; also how citations
#   are read from a search and the GLM plan's search results.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/research_vision/test_search_refusal_words.py imports its REASON.
#
# Stand-ins only: no request leaves this machine. The pinned Codex's own refusal is tested in
# tests/subscriptions/test_codex_search_refusal.py.

from __future__ import annotations

import json
from pathlib import Path

from harness.providers.search import native, refusals, routes
from harness.providers.search.search import Hit
from tests.research_vision.test_search_routes import (
    rts_of,
)

ROOT = Path(__file__).resolve().parents[2]
REASON = ("http 401 Unauthorized: This ChatPass credential is not authorized for the requested "
          "operation. (type rejected_by_hardened_oauth_boundary, code hardened_oauth_rule_missing)")


# ------------------------------------------------------------------ the record


# A new pinned Codex version clears the refusal and makes the route available again.
def test_a_new_pinned_runtime_version_clears_the_refusal(monkeypatch):
    rts = rts_of(monkeypatch)
    refusals.record("chatgpt", REASON)
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED
    from harness.runtime import toolchains

    real = toolchains.declared()
    monkeypatch.setattr(toolchains, "declared", lambda: {
        **real, "codex": {**real["codex"], "version": "0.161.0"}})
    assert refusals.current("chatgpt") is None
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE


# The reason is extracted from Codex's log as the provider's words, classified by kind,
# cleaned of tokens and kept within MAX_REASON.
def test_the_reason_is_the_providers_words_cut_short_without_tokens():
    lines = [("\x1b[2m2026-10-14T20:25:43Z\x1b[0m \x1b[31mERROR\x1b[0m codex_core::tools::router: "
              'error=Fatal error: http 401 Unauthorized: Some("{\\n  \\"error\\": {\\n    '
              '\\"message\\": \\"This ChatPass credential is not authorized for the requested '
              'operation.\\",\\n    \\"type\\": \\"rejected_by_hardened_oauth_boundary\\",\\n    '
              '\\"code\\": \\"hardened_oauth_rule_missing\\",\\n    \\"param\\": null\\n  }')]
    assert refusals.reason_from(lines) == REASON
    assert refusals.kind_of(REASON) == "refused"
    assert refusals.kind_of("http 403 Forbidden") == "refused"
    assert refusals.kind_of("http 429 Too Many Requests: slow down") == "quota"
    assert refusals.kind_of("the turn exceeded its time limit") == "timeout"
    said = refusals.clean("Bearer abc.def.ghi " + "x" * 1000)
    assert "abc.def" not in said and len(said) <= refusals.MAX_REASON
    assert refusals.reason_from(["no status here"]) == ""


# ------------------------------------------------------------------ choosing a route


# A sandboxed run reads the refusals its supervisor handed in.
def test_a_sandboxed_run_says_the_refusals_its_supervisor_knew(monkeypatch):
    rts = rts_of(monkeypatch)
    _name, version = refusals.runtime_of("chatgpt")
    monkeypatch.setenv(refusals.ENV, json.dumps({"chatgpt": {
        "runtime": "Codex", "runtime_version": version, "reason": REASON}}))
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED
    monkeypatch.setenv(refusals.ENV, "{}")
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE


# ------------------------------------------------------------------ Check again, only


# ------------------------------------------------------------------ citations, and GLM's results

# Returns: Hits with only the given URLs.
def _hits(*urls):
    return [Hit(title="", url=u, snippet="", date="", site_name="") for u in urls]


# Citations are the returned URLs an answer names (plain or as Markdown links, in any
# case), never a URL the search did not return, and none when the answer names none.
def test_citations_are_the_results_the_answer_names_and_none_when_it_names_none():
    hits = _hits("https://pypi.org/project/httpx/",
                 "https://en.wikipedia.org/wiki/Python_(programming_language)",
                 "https://github.com/encode/httpx/releases")
    # Plain URLs and markdown links, with trailing punctuation and case.
    answer = ("1. httpx [PyPI](https://PyPI.org/project/httpx) - the package.\n"
              "2. [Python](https://en.wikipedia.org/wiki/Python_(programming_language)).")
    assert native.cited(answer, hits) == [
        "https://pypi.org/project/httpx/",
        "https://en.wikipedia.org/wiki/Python_(programming_language)"]
    # A URL the search did not return is never a citation.
    assert native.cited("see https://made-up.example/x", hits) == []
    # An answer that names none: an honest empty list.
    assert native.cited("The latest release is 0.28.", hits) == []
    # Claude Code's own cited summary after its links (not the links list itself).
    item = {"text": 'Links: [{"title": "a", "url": "https://pypi.org/project/httpx/"}, '
                    '{"title": "b", "url": "https://github.com/encode/httpx/releases"}]\n\n'
                    "The newest is listed at https://github.com/encode/httpx/releases."}
    assert native.cited("", hits, *native.cited_texts(item)) == [
        "https://github.com/encode/httpx/releases"]
    assert native.cited("", hits, *native.cited_texts({"text": item["text"].split("\n\n")[0]})) \
        == []


# The GLM plan's search results are read from their documented fields in every JSON
# shape it sends.
def test_the_glm_plans_search_results_are_read_in_their_documented_fields():
    rows = [{"title": "Haskap", "link": "https://example.org/haskap", "content": "a berry",
             "media": "example", "icon": "https://example.org/i.ico",
             "publish_date": "2026-10-01"}]
    for text in (json.dumps(rows), json.dumps(json.dumps(rows)),
                 json.dumps({"search_result": rows})):
        [h] = native.hits_of({"type": "webSearch", "text": text})
        assert (h.title, h.url, h.snippet, h.site_name, h.date) == (
            "Haskap", "https://example.org/haskap", "a berry", "example", "2026-10-01")
    assert routes.GLM_TOOL == "mcp__web-search-prime__web_search_prime"


