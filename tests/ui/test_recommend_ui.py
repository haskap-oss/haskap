# tests/ui/test_recommend_ui.py
# Purpose: Checks in Chrome that Agents and workflows offers no "Recommend a balanced
#   setup" action: its setup actions are Apply recommended setup and Restore previous models.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Their own flows are tests/ui/test_profile_defaults_ui.py's.
# The connections are simulated: accounts.routes answers from a fixed state (Claude
# subscription, ChatGPT plan, Kimi Code whose plan refused Kimi for Coding HighSpeed,
# GLM Coding Plan, and OpenAI and Kimi Platform API keys). Nothing is sent to any
# provider.
# HASKAP_TEST_SHOTS names a directory for screenshots at desktop size.

from __future__ import annotations

import json
import time

import pytest

from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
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


# The page's one split button is New agent, and its ▾ holds Import an agent and Export all
# agents, then the only setup actions, Apply recommended setup and Restore previous models; no
# recommend panel, no defaults map and no Spread reviewers switch (that is a run's modifier now).
@pytest.mark.parametrize("size", ["desktop"])
def test_the_profiles_page_offers_only_apply_and_restore(world, tmp_path, size):
    page = _page(world, tmp_path, size)
    try:
        # Once the setup is read (Restore is offered only when a backup exists).
        page.js("await until(() => defState.data && document.querySelector('#defaults-apply:not([disabled])')"
                " && document.querySelector('#aw-agents [data-part=agent-card]'), 30000); return 1")
        page.click("#agents-new-more")
        seen = page.js("""return {
            main: document.getElementById('agents-new-main').textContent,
            actions: [...document.querySelectorAll('[data-part=agents-menu] [role=menuitem]')].map(b => [b.dataset.action, b.textContent, b.disabled]),
            rec: !!document.querySelector('#recommend-open, #recommend-panel, .rec-open'),
            panel: !!document.querySelector('#defaults-panel, #defaults-map'),
            spread: !!document.querySelector('#spread-reviewers, #spread-reviewers-row'),
            text: document.getElementById('profiles-page').innerText}""")
        assert seen["main"] == "New agent", seen
        assert seen["actions"] == [["import", "Import an agent", False],
                                   ["export-all", "Export all agents", False],
                                   ["apply", "Apply recommended setup", False],
                                   ["restore", "Restore previous models", not pd.backups()]], seen["actions"]
        assert not seen["rec"] and not seen["panel"] and not seen["spread"]
        assert "Web search is left out" not in seen["text"]
        _shot(page, f"profiles-actions-{size}.png", "#profiles-heading")
    finally:
        page.quit()


BORDERED = """return Object.fromEntries([...document.querySelectorAll(%s)].map(e => {
    const c = getComputedStyle(e);
    return [e.id || e.textContent.trim(), parseFloat(c.borderTopWidth) > 0 && c.borderTopStyle !== 'none'
      && !/rgba\\(0, 0, 0, 0\\)|transparent/.test(c.borderTopColor)]; }))"""


# Returns the text of the possible-routing rows that mention Web search.
def _web_search_rows(page) -> list[str]:
    return page.js("""return [...document.querySelectorAll('#routing-possible [data-route]')]
        .map(li => li.innerText).filter(t => t.includes('Web search'))""")

