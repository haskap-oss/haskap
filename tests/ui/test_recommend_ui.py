# tests/ui/test_recommend_ui.py
# Purpose: Checks in Chrome that the Agent profiles page and a task's team offer no
#   "Recommend a balanced setup" action, that the team's tool buttons are bordered, and
#   that paid web search is chosen, never included by default.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The profiles page keeps only Apply recommended setup and Restore previous profiles
# (tests/ui/test_profile_defaults_ui.py).
# The connections are simulated: accounts.routes answers from a fixed state (Claude
# subscription, ChatGPT plan, Kimi Code whose plan refused Kimi for Coding HighSpeed,
# GLM Coding Plan, and OpenAI and Kimi Platform API keys). Nothing is sent to any
# provider.
# HASKAP_TEST_SHOTS names a directory for screenshots at desktop size.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("recommend-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HS = "kimi-code/kimi-for-coding-highspeed"
REFUSED = {"kimi-for-coding-highspeed": {
    "problem": "plan", "limited": True,
    "reason": "Not included in your Kimi Code plan: Kimi refused it for this account."}}
FULL = ("claude-code", "chatgpt", "kimi-code", "glm-coding", "openai", "kimi")
# Every agent on the Claude subscription, as a person who connected it first
# might have saved them; Research on Kimi for Coding HighSpeed, saved before
# Kimi refused it for this account.
OPUS = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
LOPSIDED = {"spec": OPUS, "research": {"route": "kimi-code", "model": HS},
            "builder": OPUS, "lead-builder": OPUS, "builder-helper": OPUS,
            "reviewer-security": OPUS, "reviewer-architecture": OPUS, "coordinator": OPUS,
            "test-engineer": OPUS}


# Makes accounts.routes answer with `connected` connected; Kimi Code, when connected and
# `refused` is true, reports HighSpeed refused by its plan.
# Returns: what tests.support.team_world.routes returns.
def _routes(monkeypatch, connected, *, refused=True):
    over = {}
    if "kimi-code" in connected and refused:
        r = tw.route("kimi-code")
        over["kimi-code"] = accounts.Route(adapter=r.adapter, connected=True, permitted=True,
                                           state="ready", model_limits=REFUSED)
    return tw.routes(monkeypatch, connected=connected, **over)


# Returns the saved agent profiles file's bytes, or b"" when there is none.
def _stored() -> bytes:
    p = ap._path()
    return p.read_bytes() if p.exists() else b""


# The journey's UI with the simulated connections and the lopsided profiles: every agent
# saved on the Claude subscription and Research on Kimi for Coding HighSpeed, saved
# before Kimi refused it.
@pytest.fixture
def world(journey, monkeypatch):
    for d in ap.PROFILES:
        ap.clear(d.id)
    _routes(monkeypatch, FULL, refused=False)
    for pid, sel in LOPSIDED.items():
        ap.save(pid, sel, [])
    _routes(monkeypatch, FULL)            # now Kimi has refused HighSpeed for this account
    return {**journey, "monkeypatch": monkeypatch}


# Opens a signed-in Chrome page at `path` in the given size.
def _page(ui, tmp_path, size, path="/#agent-profiles", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"{name}-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# Scrolls `selector` to the top of the page's own scroller (#chat) and takes a
# screenshot, only when HASKAP_TEST_SHOTS is set.
def _shot(page, name, selector="#chat"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    # The page's own scroller (#chat), so the header and sidebar stay put.
    page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
            " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 8;"
            " await new Promise(r => setTimeout(r, 400)); return 1")
    time.sleep(0.2)
    page.shot(SHOTS / name)


# The profiles page's setup actions are only Apply recommended setup and Restore previous
# profiles (after Create agent and Import), with no recommend panel or defaults map.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_profiles_page_offers_only_apply_and_restore(world, tmp_path, size):
    page = _page(world, tmp_path, size)
    try:
        page.js("await until(() => document.getElementById('defaults-apply')"
                " && document.querySelector('#agent-profiles [data-part=profile-row]'), 30000); return 1")
        seen = page.js("""return {
            actions: [...document.querySelectorAll('#profiles-actions button')].map(b => b.id),
            rec: !!document.querySelector('#recommend-open, #recommend-panel, .rec-open'),
            panel: !!document.querySelector('#defaults-panel, #defaults-map'),
            text: document.getElementById('profiles-page').innerText}""")
        # Create agent and Import (custom agents) come first; the setup actions are only Apply
        # and Restore, then the Spread reviewers across connections switch and its note.
        assert seen["actions"] == ["agent-create", "agent-import", "defaults-apply",
                                   "defaults-restore-open", "spread-reviewers", "spread-reviewers-info"], seen["actions"]
        assert not seen["rec"] and not seen["panel"]
        assert "Web search is left out" not in seen["text"]
        _shot(page, f"profiles-actions-{size}.png", "#profiles-heading")
    finally:
        page.quit()


TICKET = ("# T-1: Add a CSV export.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nNo export.\n\n"
          "## Expected files\n\n- src/export.py\n- tests/test_export.py\n\n"
          "## Definition of done\n\n1. Export writes a CSV. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Writes ticket T-1 and a ready spec session recommending a stack for it.
# Returns: the session id.
def _task(ui) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export",
                             status="ready", recommendation={"stack": [
                                 "prepare", "test-design", "implement-delegated", "independent-review"]})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


BORDERED = """return Object.fromEntries([...document.querySelectorAll(%s)].map(e => {
    const c = getComputedStyle(e);
    return [e.id || e.textContent.trim(), parseFloat(c.borderTopWidth) > 0 && c.borderTopStyle !== 'none'
      && !/rgba\\(0, 0, 0, 0\\)|transparent/.test(c.borderTopColor)]; }))"""


# A task's team page has no recommend action, its four tool buttons are bordered, and
# opening it leaves the saved profiles unchanged.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_team_has_no_recommend_action_and_its_tools_are_bordered_buttons(world, tmp_path, size):
    sid = _task(world)
    before = _stored()
    page = _page(world, tmp_path, size, f"/#setup/{sid}")
    try:
        page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector("
                "'ul.agent-tree[aria-busy=true]'), 90000); return 1", timeout=120)
        assert not page.js("return !!document.querySelector('#recommend-open, #recommend-panel, .rec-open')")
        tools = page.js(BORDERED % json.dumps("#browse-workflows, #browse-profiles, #saved-teams, #customise"))
        assert set(tools) == {"browse-workflows", "browse-profiles", "saved-teams", "customise"}, tools
        assert all(tools.values()), tools
        assert _stored() == before
        _shot(page, f"team-tools-{size}.png", "#team")
    finally:
        page.quit()


# Returns the text of the possible-routing rows that mention Web search.
def _web_search_rows(page) -> list[str]:
    return page.js("""return [...document.querySelectorAll('#routing-possible [data-route]')]
        .map(li => li.innerText).filter(t => t.includes('Web search'))""")


# A team on subscriptions includes no paid route by default; paid Kimi Platform search,
# once chosen in the run's search control, becomes a paid route with its warning and
# Start waits for the API spending limit; saved profiles are untouched.
@pytest.mark.usefixtures("web_search_on")
def test_on_a_team_paid_web_search_is_never_included_until_selected(world, tmp_path):
    # Paid search is offered for a run only with Settings' paid
    # search on, and Research searches here by its profile (On).
    from harness.runtime import search_settings

    search_settings.save({"paid_enabled": True})
    search_settings.save_profile("research", "on")
    sid = _task(world)
    before = _stored()
    page = _page(world, tmp_path, "desktop", f"/#setup/{sid}")
    try:
        page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector("
                "'ul.agent-tree[aria-busy=true]') && document.getElementById('run-search'), 90000); return 1",
                timeout=120)
        assert page.js("return document.getElementById('routing').hidden"), "no paid route: no limit"
        assert _web_search_rows(page) == []
        assert not page.js("return !!document.getElementById('run-search-paid-warning')")
        page.click("#run-search-change")
        page.click("#run-search-opt-kimi")
        page.js("await until(() => [...document.querySelectorAll('#routing-possible [data-route]')]"
                ".some(li => li.innerText.includes('Web search')), 30000); return 1")
        paid = page.js("return {limit: !document.getElementById('routing').hidden,"
                       " why: document.getElementById('start-blocked').innerText,"
                       " start: document.getElementById('start').disabled,"
                       " warning: !!document.getElementById('run-search-paid-warning')}")
        assert paid["limit"] and paid["start"] and paid["warning"], paid
        assert "Set the API spending limit" in paid["why"], paid
        assert _stored() == before
    finally:
        page.quit()
