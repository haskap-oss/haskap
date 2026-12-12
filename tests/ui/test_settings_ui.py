# tests/ui/test_settings_ui.py
# Purpose: Checks navigation and Settings in a real Chrome, on the stand-ins.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_usability_pass.py (TICKET), tests/ui/test_workflow_pages.py (TICKET).
#
# The sidebar keeps to the history, the Catalog, Agents and workflows, Library and Help pages,
# a compact repository switcher and one Settings entry.
# Settings has eight sections (Models, Machines and keys, Memory, Voice and look, Notifications, Access & devices, Crews,
# System), each
# a few cards of rows, long parts under a chevron.
# Agents and workflows is a page of its own, never inside the Settings layout,
# and the bare #settings address opens Models.
# Gemini appears nowhere. Keyboard focus moves to the section that opened.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder

SHOTS = shots_folder("settings-ui")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

TICKET = ("# T-1: total_pages drops the final partial page.\n\n"
          "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
          "## Problem\n\nsrc/paginate.py:total_pages floors where it must round up.\n\n"
          "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
          "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Opens a Chrome page signed in to the journey's UI
# (tests/ui/test_ui_conversation._signed_in).
# Returns: the Page; the caller closes it.
def _page(journey, tmp_path):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / "chrome")
    _signed_in(page, journey)
    return page


# The sidebar has the Catalog, Agents and workflows and Library pages, Help then Settings in a
# one-row footer, the repository switcher and no standalone links; the search box stays
# above the list, and the history scrolls in the rest, still 250px at 560px tall.
def test_the_sidebar_is_history_a_repository_switcher_and_settings(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        side = page.js("""
            const s = document.getElementById('side');
            return {links: [...s.querySelectorAll('a')].map(a => a.textContent.trim()),
                    pages: [...s.querySelectorAll('[data-part=main-nav] a')].map(a => [a.textContent.trim(), a.getAttribute('href')]),
                    foot_links: [...s.querySelectorAll('[data-part=side-foot] a')].map(a => a.id),
                    gone: ['nav-agents', 'nav-hosts', 'nav-providers', 'nav-access', 'theme', 'hideUnreadable']
                      .filter(id => document.getElementById(id)),
                    repo: document.getElementById('target').innerText,
                    foot: s.querySelector('[data-part=side-foot]').offsetHeight,
                    top: s.querySelector('.top').offsetHeight, height: s.clientHeight,
                    search: document.getElementById('sidesearch').offsetHeight,
                    scroll: document.getElementById('sidescroll').clientHeight,
                    gaps: (() => { const sc = document.getElementById('sidescroll').getBoundingClientRect();
                      return [sc.top - document.getElementById('sidesearch').getBoundingClientRect().bottom,
                              s.querySelector('[data-part=side-foot]').getBoundingClientRect().top - sc.bottom]; })()}""")
        page.size(1280, 560)
        short = page.js("return document.getElementById('sidescroll').clientHeight")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert side["gone"] == [], "no standalone links, theme button or history checkbox in the sidebar"
    assert [x for x in side["links"] if "Settings" in x] == ["Settings"]
    assert side["pages"] == [["Catalog", "#catalog"], ["Agents and workflows", "#agent-profiles"],
                             ["Library", "#library"]]
    assert side["foot_links"] == ["nav-help", "nav-settings"], "Help beside Settings, in that order"
    assert "acme/widgets" in side["repo"] and "GitHub @" in side["repo"]
    # The footer is one row whose repository and account lines wrap rather than being cut.
    assert side["foot"] <= 96, side
    # Everything but the top, the search box and the footer is for what is
    # waiting, running and the history, which scroll together. The search box stays in
    # view while the list scrolls, and is one compact row.
    assert side["search"] <= 56, side
    # The history list takes all the room between the search box and the foot.
    assert all(abs(g) <= 2 for g in side["gaps"]) and side["scroll"] > 0, side
    # On a short window the history is still a list of several rows (the sidebar's top holds
    # the brand, New conversation and the pages above it).
    assert short >= 150, f"at 560px tall the history still has {short}px"


# Settings opens on Models: what is connected (one row each, opening to its details) and what
# can be connected (one line each, Connect opening a pop-up), each section with its own lead, in
# the order Models, Machines, Memory, Voice and look, Notifications, Access & devices, Crews, System; keyboard opening
# moves focus to the heading, a theme tile applies a theme kept in this browser; there is no
# back button, and the bar shows no second page name.
def test_settings_has_a_section_per_purpose_and_returns_to_where_you_were(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("document.getElementById('nav-settings').click();"
                " await until(() => document.getElementById('settings-heading')); return 1")
        ai = page.js("""await until(() => document.querySelector('#provider-connect [data-part=connect-row]')
              && document.getElementById('key-cap'), 15000);
            return {hash: location.hash, title: document.getElementById('settings-heading').innerText,
                    lead: document.querySelector('[data-part=settings-body] > [data-part=settings-lead]').innerText,
                    leads: Object.fromEntries(Object.entries(SETTINGS).map(([k, v]) => [k, v.lead])),
                    titles: SETTINGS_SECTIONS.map(id => SETTINGS[id].title),
                    nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText),
                    current: document.querySelector('[data-part=settings-nav] a[aria-current=page]').innerText,
                    cards: [...document.querySelectorAll('[data-part=settings-body] .set-card > h3')].map(h => h.innerText),
                    connected: [...document.querySelectorAll('#provider-cards > [data-part=provider-route]')].map(c => c.id),
                    toConnect: [...document.querySelectorAll('#provider-connect [data-part=connect-row]')].map(c => c.dataset.route),
                    triangles: [...document.querySelectorAll('[data-part=settings] summary')].filter(s => getComputedStyle(s).listStyleType !== 'none').length,
                    limits: !!document.querySelector('[data-part=request-ceiling], [data-part=token-limits], [data-part=run-help-settings]'),
                    text: document.querySelector('[data-part=settings]').innerText}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.size(1280, 1000)
            page.shot(SHOTS / "models.png")
        # Keyboard: a section link takes Enter, and focus lands on its heading.
        page.js("document.getElementById('settings-nav-access').focus(); return 1")
        page.press("Enter")
        access = page.js("""await until(() => location.hash === '#settings/access'
                              && document.getElementById('access-devices'), 15000);
            await until(() => document.activeElement.id === 'settings-heading', 5000);
            return {lead: document.querySelector('[data-part=settings-body] > [data-part=settings-lead]').innerText,
                    focus: document.activeElement.id, text: document.querySelector('[data-part=settings]').innerText}""")
        page.js("document.getElementById('settings-nav-machines').click();"
                " await until(() => document.getElementById('machine-this-pc') && document.getElementById('machine-add'), 15000);"
                " return 1")
        machines = page.js("""return {hash: location.hash, lead: document.querySelector('[data-part=settings-body] > [data-part=settings-lead]').innerText,
            local: !!document.getElementById('machine-this-pc'),
            add: !!document.getElementById('machine-add'), checker: !!document.getElementById('risk-checker-enabled'),
            limits: !!document.getElementById('machine-limits'),
            tools: /used by/.test(document.querySelector('[data-part=settings]').innerText),
            disclosures: document.querySelectorAll('[data-part=settings] details').length}""")
        # Voice and look: every theme as a tile drawn in its own style, Create a theme (a pop-up),
        # the speech model.
        page.js("document.getElementById('settings-nav-look').click();"
                " await until(() => document.getElementById('theme-terminal') && document.getElementById('voice-settings'), 15000); return 1")
        look = page.js("""return {hash: location.hash, title: document.getElementById('settings-heading').innerText,
            tiles: [...document.querySelectorAll('#theme-tiles .as-theme-tile')].map(b => b.querySelector('.as-theme-name').innerText),
            create: (document.getElementById('as-create-theme') || {}).textContent,
            fold: !!document.getElementById('appearance-customize'),
            voice: !!document.querySelector('#settings-group-voice [data-part=haskap-voice] select'),
            studio: !!document.querySelector('#settings-group-appearance .appearance-studio')}""")
        # A theme follows light and dark (every theme has both): Terminal in light mode is light,
        # kept in this browser.
        page.js("document.getElementById('theme-terminal').click(); return 1")
        appearance = page.js("""const bg = getComputedStyle(document.body).backgroundColor.match(/\\d+/g).slice(0, 3).map(Number);
            return {dark: bg.reduce((a, b) => a + b, 0) < 3 * 96,
            stored: JSON.parse(localStorage.getItem('haskap.appearance.v1') || '{}').theme || '',
            pressed: document.getElementById('theme-terminal').getAttribute('aria-pressed'),
            hide: !document.getElementById('hideUnreadable')}""")
        page.js("window.HaskapAppearance.choose('pearl'); return 1")
        # System: Conversations, Storage, This installation.
        page.js("document.getElementById('settings-nav-system').click();"
                " await until(() => document.getElementById('ask-before-delete') && document.getElementById('system-checks'), 15000); return 1")
        system = page.js("""return {hash: location.hash, title: document.getElementById('settings-heading').innerText,
            lead: document.querySelector('[data-part=settings-body] > [data-part=settings-lead]').innerText,
            cards: [...document.querySelectorAll('[data-part=settings-body] .set-card > h3')].map(h => h.innerText),
            look: !!document.querySelector('[data-part=settings] .appearance-studio')}""")
        if SHOTS.name:
            page.size(1280, 1000)
            page.shot(SHOTS / "system.png")
        # No back button (the sidebar is the way back), and no second, small page name in the bar.
        chrome = page.js("return {back: !!document.getElementById('settings-back'),"
                         " title: getComputedStyle(document.getElementById('title')).visibility,"
                         " tab: document.getElementById('title').textContent}")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert ai["hash"] == "#settings/models" and ai["title"] == "Models"
    # Each section opens with its own lead (the page's SETTINGS), under its heading.
    assert ai["lead"] == ai["leads"]["models"] and len(set(ai["leads"].values())) == len(ai["leads"])
    assert ai["cards"][:2] == ["Connected", "Connect another"], ai["cards"]
    # Every connection is in one of the two lists, once.
    assert ai["toConnect"] and not set(ai["connected"]) & {"route-" + r for r in ai["toConnect"]}
    # No filled triangle anywhere, and no usage limits or "Before and after a run".
    assert ai["triangles"] == 0 and not ai["limits"]
    for gone in ("Technical information", "Check model", "Check connection", "Not checked", "Usage limits",
                 "Before and after a run"):
        assert gone not in ai["text"], gone
    assert "Spending cap for pay-per-use keys" in ai["text"]
    # (The one of catalog runs, page/request_limit.js; the old engine's row of that name is gone.)
    assert ai["text"].count("Model requests per run") == 1
    # Settings holds settings only: no Library in its section list.
    assert ai["nav"] == ai["titles"] == ["Models", "Machines and keys", "Memory", "Voice and look", "Notifications",
                                         "Access & devices", "Crews", "System"]
    assert "Approval" not in ai["nav"] and "Appearance" not in ai["nav"]
    assert ai["current"] == "Models"
    # The Gemini API is a key connection (202d71e1): offered once, among the others to connect.
    assert ai["text"].count("Gemini API") == 1, ai["text"]
    assert access["lead"] == ai["leads"]["access"]
    assert access["focus"] == "settings-heading"
    for word in ("PC 1", "PC 2", "this computer", "sign-in link"):
        assert word not in access["text"], word
    assert "Signed-in browsers" in access["text"] and "This browser" in access["text"]
    assert "owner@example.org" in access["text"]
    assert machines["hash"] == "#settings/machines" and machines["lead"] == ai["leads"]["machines"]
    assert machines["local"] and machines["add"] and machines["checker"] and not machines["limits"]
    assert not machines["tools"] and machines["disclosures"] == 0
    assert look["hash"] == "#settings/look" and look["title"] == "Voice and look"
    assert look["tiles"][:3] == ["Opal", "Opal · Ocean", "Graphite"] and len(look["tiles"]) == 10, look
    assert look["create"] == "Create a theme" and not look["fold"] and look["studio"] and look["voice"], look
    assert system["hash"] == "#settings/system" and system["title"] == "System" and system["lead"] == ai["leads"]["system"]
    # (Installed entries comes last, and only when an installed entry has something to set up:
    # tests/ui/test_entry_setup_ui.py.)
    assert [c for c in system["cards"] if c != "Installed entries"] == [
        "Conversations", "Language", "Storage", "This installation"], system
    assert not system["look"], "the appearance studio moved to Voice and look"
    assert not appearance["dark"] and appearance["stored"] == "terminal" and appearance["pressed"] == "true" and appearance["hide"], appearance
    assert chrome == {"back": False, "title": "hidden", "tab": "Settings"}, chrome


# Older addresses, including the removed Sources section, open their new section and card.
@pytest.mark.parametrize("old,new", [
    ("#settings", "#settings/models"),
    ("#settings/providers", "#settings/models"),
    ("#settings/providers/claude-code", "#settings/models/claude-code"),
    ("#settings/search", "#settings/models"),
    ("#settings/sources", "#settings/models"),
    ("#settings/execution", "#settings/models"),
    ("#settings/compute", "#settings/machines"),
    ("#settings/running", "#settings/machines"),
    ("#settings/running/checker", "#settings/machines/checker"),
    ("#settings/models/usage", "#settings/models"),
    ("#settings/models/voice", "#settings/look/voice"),
    ("#settings/approval", "#settings/models"),
    ("#settings/appearance", "#settings/look"),
    ("#settings/appearance/trash", "#settings/system/trash"),
])
def test_an_address_an_earlier_version_used_opens_its_section(journey, tmp_path, old, new):
    page = _page(journey, tmp_path)
    try:
        got = page.js(f"location.hash = {json.dumps(old)};"
                      " await until(() => document.getElementById('settings-heading'), 15000);"
                      " await until(() => location.hash.startsWith('#settings/')); return location.hash")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got == new


# Agents and workflows opens from the sidebar as its own page marked current (never inside the
# Settings layout), and Settings links to no Workflows page (that page is gone).
def test_agent_profiles_is_its_own_page_reached_from_the_sidebar(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        # From the sidebar: the page itself, marked as the current page.
        page.js("document.getElementById('nav-profiles').click();"
                " await until(() => location.hash === '#agent-profiles' && document.querySelector('#aw-agents [data-part=agent-card]')); return 1")
        profiles = page.js("""return {current: document.getElementById('nav-profiles').getAttribute('aria-current'),
            workflows: !!document.getElementById('nav-workflows'),
            settings: document.getElementById('nav-settings').getAttribute('aria-current'),
            heading: document.getElementById('profiles-heading').innerText,
            inSettings: !!document.querySelector('[data-part=settings], [data-part=settings-nav]')}""")
        page.js("document.getElementById('nav-settings').click();"
                " await until(() => document.getElementById('settings-heading')); return 1")
        settings_links = page.js("return [...document.querySelectorAll('[data-part=settings] a')].map(a => a.getAttribute('href'))"
                                 ".filter(h => h && h.startsWith('#workflows'))")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert profiles == {"current": "page", "workflows": False, "settings": None, "heading": "Agents and workflows",
                        "inSettings": False}
    assert settings_links == [], "Settings links to no Workflows page"


# At 390x844 the Settings section list is tabs that wrap (at most two rows), nothing is wider than the
# screen, the sidebar is hidden and the menu drawer shows Settings and the repository
# switcher.
def test_settings_fit_a_phone_screen(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.size(390, 844)
        got = page.js("""location.hash = '#settings/access';
            await until(() => document.getElementById('access-devices'), 15000);
            const ul = document.querySelector('[data-part=settings-nav] ul');
            const pre = [...document.querySelectorAll('[data-part=settings-body] pre')].map(e => e.getBoundingClientRect().right);
            return {row: getComputedStyle(ul).flexDirection, wide: document.documentElement.scrollWidth,
                    side: getComputedStyle(document.getElementById('side')).display,
                    navRows: new Set([...ul.children].map(li => Math.round(li.getBoundingClientRect().top))).size,
                    content: document.querySelector('[data-part=settings]').getBoundingClientRect().right,
                    widest: Math.max(0, ...pre)}""")
        page.js("document.getElementById('menu').click(); await until(() => document.querySelector('#menu[aria-expanded=true]'));"
                " return 1")
        drawer = page.js("return {settings: !!document.getElementById('nav-settings').offsetParent,"
                         " repo: !!document.getElementById('target').offsetParent}")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["row"] == "row" and got["wide"] <= 390 and got["side"] == "none", got
    # The tabs wrap (none is hidden behind a sideways scroll): two rows at this width.
    assert got["navRows"] <= 2, "the section list is at most two rows of tabs"
    assert got["content"] <= 390 and got["widest"] <= 390, "long configuration scrolls inside its box"

    assert drawer == {"settings": True, "repo": True}
