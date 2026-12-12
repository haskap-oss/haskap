# tests/haskap_agents/test_tool_answer_size.py
# Purpose: Checks that no answer of a Haskap agent's tool is larger than every connection's client
#   passes on whole (harness.haskap_agents.tools RESULT_TOKENS): Codex drops the middle of a tool
#   output past 10,000 tokens without saying so, and Claude Code saves one past about 25,000 to a
#   file the agent cannot read. list_entries answers a page at a time (every entry on some page,
#   none twice, a query narrowing it); any other answer past the limit is cut with a line saying
#   so, counting Chinese, Japanese or Korean text about a token a character.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.haskap_agents import catalog_view, tools


def _pages(rows, query=""):
    out, offset = [], 0
    while True:
        page = tools.entries_page(rows, query, offset)
        out.append(page)
        if "more" not in page:
            return out
        offset = page["to"]


def test_the_catalog_list_comes_in_pages_each_within_the_limit():
    rows = catalog_view.listing("claude-code")
    pages = _pages(rows)
    assert len(pages) > 1, "the whole catalog is past one page"
    seen = [r["id"] for p in pages for r in p["entries"]]
    assert seen == [r["id"] for r in rows], "every entry once, in order"
    for p in pages:
        text = json.dumps(p, ensure_ascii=False, separators=(",", ":"))
        assert tools.result_tokens(text) <= tools.RESULT_TOKENS, (p["from"], len(text))
        assert p["total"] == len(rows)
    assert "offset" in pages[0]["more"] and "more" not in pages[-1]


def test_a_query_narrows_the_list_to_entries_with_every_word():
    rows = catalog_view.listing("claude-code")
    got = tools.entries_page(rows, "game")
    assert got["total"] == len(got["entries"]) > 0 and "more" not in got
    assert all("game" in " ".join(str(r.get(k) or "") for k in (
        "id", "name", "kind", "outcome", "summary")).lower() for r in got["entries"])
    assert tools.entries_page(rows, "game nothing-has-this")["entries"] == []


def test_an_answer_past_the_limit_is_cut_and_says_so():
    short = "fine " * 100
    assert tools.fit_result(short) == short
    long = "x" * 100_000
    cut = tools.fit_result(long)
    assert "[Cut here: this answer was 100,000 characters" in cut and len(cut) < 30_000
    # Chinese text is about a token a character: cut far sooner than ASCII.
    han = "汉" * 20_000
    cut = tools.fit_result(han)
    assert cut.count("汉") <= tools.RESULT_TOKENS and "Ask for less" in cut


def test_every_tool_answer_passes_the_limit():
    big = tools.Spec("big", "A tool with a large answer.", tools._obj({}),
                     lambda a: ("y" * 200_000, False))
    server = tools.Server([big])
    try:
        out = server.call("big", {})
    finally:
        server.close()
    text = out["content"][0]["text"]
    assert not out["isError"] and tools.result_tokens(text) <= tools.RESULT_TOKENS + 100
    assert "Cut here" in text
