# tests/ui/test_search_connection_box.py
# Purpose: Checks the run's Search connection box and the conversation's page-read line,
#   in Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The box says the route each agent that may search will actually use, from the same
# resolutions as the agent cards (search_view.connection): with its own connection
# unable to search, Automatic routes Research to another subscription, and the box says
# so; it never says "cannot search" with Eligible-instead buttons for an agent that has
# a route. A task the Task Planner marked as needing search says so in the section, with
# its reason, once. A Task Planner turn that only read pages shows them in one line.
# The connections are SIMULATED (tests/ui/test_search_ui.py's world: Research on the
# Kimi Platform API, whose own search is paid and never automatic). Nothing is sent to
# any provider. HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.research import refusals
from harness.ui import search_view
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui import test_search_ui as search_ui
from tests.ui.test_search_ui import CONTROL, SETTLED, _page, _task

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

world = search_ui.world  # the search page's fixture: simulated connections, every search watched
SHOTS = shots_folder("search-connection-box")
CLAUDE = "Claude subscription search (Claude Code WebSearch)"
WHY = "The latest python-slugify release must be read from PyPI today."
JSON_URL = "https://pypi.org/pypi/python-slugify/json"


# Takes desktop and phone screenshots scrolled to selector when HASKAP_TEST_SHOTS is
# set, then restores the desktop size; does nothing otherwise.
def _shots(page, name, selector):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for label, size in (("desktop", (1440, 900)), ("phone", (390, 844))):
        page.size(*size)
        page.js(f"const e = document.querySelector({json.dumps(selector)}); if (e) e.scrollIntoView({{block: 'start'}});"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        time.sleep(0.2)
        page.shot(SHOTS / f"{name}-{label}-standin.png")
    page.size(1440, 900)


SECTION = """const s = document.getElementById('search');
  return {text: s.innerText, required: (document.getElementById('run-ws-required') || {}).innerText || '',
    task: (document.getElementById('run-ws-task') || {}).innerText || '',
    card: document.getElementById('agent-search-research').innerText,
    own: (document.querySelector('#run-search-opt-own') || {}).parentElement.innerText}"""


# With the ChatGPT plan's search refused, the box and Research's card name the Claude
# subscription search Automatic gives, never "cannot search", and the required search is
# said once with the planner's reason.
@pytest.mark.usefixtures("web_search_on")
def test_the_box_says_the_route_automatic_gives_and_the_required_search(world, tmp_path):
    # The ChatGPT plan refused search for this sign-in: Automatic gives
    # Research the next subscription that can search, Claude's.
    refusals.record("chatgpt", "http 401 Unauthorized: not authorized")
    # Research is the one agent that may search, so the box speaks of its
    # own connection, which cannot search: Automatic still serves it.
    from harness.runtime import search_settings

    search_settings.save_profile("dependency-check", "off")
    sid = _task(world, search_required=True, search={"use": True, "why": WHY, "members": []})
    page = _page(world, tmp_path, f"/#setup/{sid}")
    try:
        page.js(SETTLED, timeout=120)
        got = page.js(CONTROL % json.dumps("run-search"))
        sec = page.js(SECTION)
        # The box and the card name the same route; nothing says it cannot search.
        assert got["now"].startswith(f"Research: Automatic → {CLAUDE}"), got
        assert "Included in your Claude subscription usage." in got["now"], got
        assert f"Searches through {CLAUDE}." in sec["card"], sec
        assert got["limitation"] == "" and got["alts"] == [], got
        assert "cannot search" not in sec["text"], sec["text"]
        # The choice with nothing chosen says the same route.
        assert f"Research: Automatic → {CLAUDE}" in sec["own"], sec["own"]
        # Required: said once, with the planner's reason (not again as the Auto hint).
        assert sec["required"] == f"This task requires web search: {WHY}", sec
        assert sec["text"].count(WHY) == 1 and sec["task"] == "", sec
        _shots(page, "run-setup-search-connection-automatic", "#search")
        assert world["searches"] == [] and page.errors == [], page.errors
    finally:
        page.quit()


# With every subscription's search refused, the box says there is no search route (not
# Automatic), the card does not repeat it, and a task that does not need search shows no
# requirement line.
@pytest.mark.usefixtures("web_search_on")
def test_with_no_search_route_the_box_says_so_once_and_a_task_that_does_not_need_search_says_nothing(
        world, tmp_path):
    for c in ("chatgpt", "claude-code", "kimi-code"):
        refusals.record(c, "http 401 Unauthorized: not authorized")
    sid = _task(world)
    page = _page(world, tmp_path, f"/#setup/{sid}")
    try:
        page.js(SETTLED, timeout=120)
        got = page.js(CONTROL % json.dumps("run-search"))
        # No agent gets a route: the box says so, never "Automatic → …"; the
        # card does not repeat it.
        assert "no search route" in got["now"] and "Automatic" not in got["now"], got
        card = page.js("return document.getElementById('agent-search-research').innerText")
        assert "no search route" not in card and "Searches through" not in card, card
        assert page.js("return document.getElementById('run-ws-required')") is None
        assert world["searches"] == [] and page.errors == [], page.errors
    finally:
        page.quit()


# search_view.connection names only agents that may search, says a shared route once and
# differing routes per agent, and reports routed only when every one has a route.
def test_the_connection_line_comes_from_the_cards_resolutions(monkeypatch):
    # Returns an agent card entry with its route words and a resolution that is ok on
    # route rid, or not ok.
    def agent(aid, name, words, ok=True, rid="claude-code"):
        return {"agent": aid, "name": name, "route_words": words,
                "resolution": {"ok": ok, "route": {"id": rid} if ok else None}}

    pol = {"agents": [{"agent": "research", "search": True}, {"agent": "builder", "search": True},
                      {"agent": "security-reviewer", "search": False}]}
    a = [agent("research", "Research", f"Automatic → {CLAUDE}"),
         agent("builder", "Builder", f"Automatic → {CLAUDE}"),
         agent("security-reviewer", "Security reviewer", "no search route", ok=False)]
    from tests.support import team_world as tw

    rts = tw.routes(monkeypatch, connected=("claude-code", "chatgpt"))
    got = search_view.connection(a, pol, rts)
    assert got["line"] == f"Each agent that may search: Automatic → {CLAUDE}" and got["routed"]
    a[1] = agent("builder", "Builder", "its own connection, ChatGPT plan search (Codex)", rid="chatgpt")
    got = search_view.connection(a, pol, rts)
    assert got["line"] == (f"Research: Automatic → {CLAUDE}; Builder: its own connection, "
                           "ChatGPT plan search (Codex)") and got["billing"] == ""
    a[0] = agent("research", "Research", "no search route", ok=False)
    assert search_view.connection(a, pol, rts)["routed"] is False
    assert search_view.connection(a, {"agents": []}, rts) == {"line": "", "routed": False,
                                                            "billing": ""}


# A Task Planner turn whose research only read one page three times shows "Read: <url>
# (1 page, 3 reads)" in one line.
def test_a_planner_turn_that_only_read_pages_shows_them_in_one_line(world, tmp_path):
    state = world["state"]
    tickets = Path(state.tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    rid = "run-fixef0000001"
    run_dir = Path(state.runs_root) / rid
    run_dir.mkdir(parents=True)
    row = {"kind": "source", "agent": "spec", "via": "direct", "query": "", "status": 200,
           "requested_url": JSON_URL, "final_url": JSON_URL, "title": ""}
    (run_dir / "research.jsonl").write_text((json.dumps(row) + "\n") * 3)
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="Pin python-slugify to its latest release.", status="ready")
    spec_session.append(s, "human", s.objective)
    spec_session.append(s, "spec", "python-slugify 9.1.3 is the latest release.")
    s.run_ids = [rid]
    spec_session.save(s, tickets)
    page = _page(world, tmp_path, f"/#session/{s.session_id}")
    try:
        line = page.js("await until(() => document.querySelector('[data-part=turn-reads]'), 30000);"
                       " return document.querySelector('[data-part=turn-searches]').innerText")
        assert line == f"Read: {JSON_URL} (1 page, 3 reads)", line
        _shots(page, "conversation-read-line", "[data-part=turn-searches]")
        assert world["searches"] == [] and page.errors == [], page.errors
    finally:
        page.quit()
