# tests/ui/test_settings_ui.py
# Purpose: Checks navigation and Settings in a real Chrome, on the stand-ins.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_usability_pass.py (TICKET), tests/ui/test_workflow_pages.py (TICKET).
#
# The sidebar keeps to the history, the Catalog, Workflows, Agent profiles, Library and Help pages,
# a compact repository switcher and one Settings entry.
# Settings has seven sections; merged pages use collapsible card groups.
# Workflows and Agent profiles are pages of their own, never inside the Settings layout,
# and the bare #settings address opens Models & usage.
# Gemini appears nowhere. Keyboard focus moves to the section that opened.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import spec_session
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


# The sidebar has the Catalog, Workflows, Agent profiles and Library pages, Help then Settings in a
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
    assert side["pages"] == [["Catalog", "#catalog"], ["Workflows", "#workflows"],
                             ["Agent profiles", "#agent-profiles"], ["Library", "#library"]]
    assert side["foot_links"] == ["nav-help", "nav-settings"], "Help beside Settings, in that order"
    assert "acme/widgets" in side["repo"] and "GitHub @" in side["repo"]
    assert side["foot"] <= 64, side
    # Everything but the top, the search box and the one-row footer is for what is
    # waiting, running and the history, which scroll together. The search box stays in
    # view while the list scrolls, and is one compact row.
    assert side["search"] <= 56, side
    # The history list takes all the room between the search box and the foot.
    assert all(abs(g) <= 2 for g in side["gaps"]) and side["scroll"] > 0, side
    # On a short window the history is still a list of several rows (the sidebar's top holds
    # the brand, New conversation and the pages above it).
    assert short >= 150, f"at 560px tall the history still has {short}px"


# Settings opens on Models & usage with provider cards and a folded Web search group,
# each section with its own lead; keyboard opening moves focus to the heading, the dark
# theme is stored, and Back returns to the new conversation.
def test_settings_has_a_section_per_purpose_and_returns_to_where_you_were(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("document.getElementById('nav-settings').click();"
                " await until(() => document.getElementById('settings-heading')); return 1")
        ai = page.js("""await until(() => document.querySelector('#provider-cards [data-part=provider-route]'), 15000);
            return {hash: location.hash, title: document.getElementById('settings-heading').innerText,
                    lead: document.querySelector('[data-part=settings-body] > [data-part=settings-lead]').innerText,
                    leads: Object.fromEntries(Object.entries(SETTINGS).map(([k, v]) => [k, v.lead])),
                    titles: SETTINGS_SECTIONS.map(id => SETTINGS[id].title),
                    nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText),
                    current: document.querySelector('[data-part=settings-nav] a[aria-current=page]').innerText,
                    cards: [...document.querySelectorAll('[data-part=provider-card]')].map(c => c.id),
                    unseen: [...document.querySelectorAll('[data-part=provider-card]')].filter(c => !c.offsetParent).map(c => c.id),
                    routes: Object.fromEntries([...document.querySelectorAll('[data-part=provider-card]')].map(c =>
                        [c.id, [...c.querySelectorAll('[data-part=provider-route] h4')].map(h => h.innerText)])),
                    disclosures: document.querySelectorAll('[data-part=settings] details').length,
                    text: document.querySelector('[data-part=settings]').innerText}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.size(1280, 1000)
            page.shot(SHOTS / "model-providers.png")
        # Keyboard: a section link takes Enter, and focus lands on its heading.
        page.js("document.getElementById('settings-nav-access').focus(); return 1")
        page.press("Enter")
        access = page.js("""await until(() => location.hash === '#settings/access'
                              && document.getElementById('access-devices'), 15000);
            await until(() => document.activeElement.id === 'settings-heading', 5000);
            return {lead: document.querySelector('[data-part=settings-body] > [data-part=settings-lead]').innerText,
                    focus: document.activeElement.id, text: document.querySelector('[data-part=settings]').innerText}""")
        page.js("document.getElementById('settings-nav-running').click();"
                " await until(() => document.getElementById('compute-local') && document.getElementById('ssh-connections'), 15000);"
                " return 1")
        execution = page.js("""return {lead: document.querySelector('[data-part=settings-body] > [data-part=settings-lead]').innerText,
            local: !!document.getElementById('host-local'),
            ssh: document.getElementById('ssh-connections').getAttribute('aria-labelledby'),
            ssh_heading: !!document.querySelector('#ssh-connections > #ssh-heading'),
            disclosures: document.querySelectorAll('[data-part=settings] details').length}""")
        # A dark look is a theme of Appearance's own (Smoke, Midnight, ...), kept in this browser.
        page.js("document.getElementById('settings-nav-appearance').click();"
                " await until(() => document.querySelector('[aria-label=\"Apply Smoke theme\"]')); "
                " document.querySelector('[aria-label=\"Apply Smoke theme\"]').click(); return 1")
        appearance = page.js("""const bg = getComputedStyle(document.body).backgroundColor.match(/\\d+/g).slice(0, 3).map(Number);
            return {dark: bg.reduce((a, b) => a + b, 0) < 3 * 96,
            stored: JSON.parse(localStorage.getItem('haskap.appearance.v1') || '{}').theme || '',
            hide: !!document.getElementById('hideUnreadable')}""")
        page.js("document.getElementById('settings-back').click();"
                " await until(() => !document.querySelector('[data-part=settings]')); return 1")
        back = page.js("return location.hash")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert ai["hash"] == "#settings/models" and ai["title"] == "Models & usage"
    # Each section opens with its own lead (the page's SETTINGS), under its heading.
    assert ai["lead"] == ai["leads"]["models"] and len(set(ai["leads"].values())) == len(ai["leads"])
    # The section opens on the provider cards, each with its routes (which cards and routes,
    # in which order, is test_provider_cards_ui's).
    assert ai["routes"] and all(ai["routes"].values()), ai["routes"]
    # Provider, search, usage and checker groups keep the merged page scannable; the Media
    # keys fold inside the provider group (closed on a phone).
    assert ai["disclosures"] == 5
    for gone in ("Technical information", "Check model", "Check connection", "Not checked"):
        assert gone not in ai["text"], gone
    # Settings holds settings only: no Library in its section list.
    assert ai["nav"] == ai["titles"] and len(ai["nav"]) == 7
    assert "Approval" in ai["nav"]
    assert "Sources" not in ai["nav"]
    assert ai["current"] == "Models & usage"
    assert ai["cards"] and set(ai["cards"]) == set(ai["routes"]), ai["cards"]
    assert "gemini" not in ai["text"].lower() and "google" not in ai["text"].lower()
    assert ai["unseen"] == [], "no hidden unused-provider card"
    assert access["lead"] == ai["leads"]["access"]
    assert access["focus"] == "settings-heading"
    for word in ("PC 1", "PC 2", "this computer", "sign-in link"):
        assert word not in access["text"], word
    assert "Signed-in browsers" in access["text"] and "This browser" in access["text"]
    assert "owner@example.org" in access["text"]
    assert execution["lead"] == ai["leads"]["running"]
    assert not execution["local"]
    assert execution["ssh"] == "ssh-heading" and execution["ssh_heading"] and execution["disclosures"] == 2
    assert appearance["dark"] and appearance["stored"] == "smoke" and appearance["hide"], appearance
    assert back == "", "back to the new conversation it was opened from"


# Older addresses, including the removed Sources section, open their new section and card.
@pytest.mark.parametrize("old,new", [
    ("#settings", "#settings/models"),
    ("#settings/providers", "#settings/models"),
    ("#settings/providers/claude-code", "#settings/models/claude-code"),
    ("#settings/search", "#settings/models/search"),
    ("#settings/sources", "#settings/models"),
    ("#settings/execution", "#settings/models/usage"),
    ("#settings/compute", "#settings/running/compute"),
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


# Workflows opens from a task setup as its own page with a task note and a back link,
# Agent profiles opens from the sidebar marked current, and Settings links to no
# Workflows page.
def test_the_library_is_its_own_pages_reached_from_the_sidebar_and_a_task_setup(journey, tmp_path):
    tickets = Path(journey["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix totals",
                             status="ready", ticket_path=str(tickets / "0001-T-1.md"))
    spec_session.save(s, tickets)
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#setup/{s.session_id}';"
                " await until(() => document.getElementById('browse-workflows'), 30000); return 1")
        link = page.js("const a = document.getElementById('browse-workflows');"
                       " return {text: a.innerText, inTeam: !!a.closest('#team')}")
        page.js("document.getElementById('browse-workflows').click();"
                " if (document.getElementById('nav-workflows').getAttribute('aria-current') !== 'page')"
                " throw Error('Navigation must be marked before asynchronous page loading');"
                f" await until(() => location.hash === '#workflows?task={s.session_id}'"
                " && document.getElementById('workflows-task-note') && document.getElementById('workflow-cards')); return 1")
        lib = page.js("""return {title: document.getElementById('title').innerText,
            back: document.getElementById('workflows-page-back').innerText,
            note: document.getElementById('workflows-task-note').innerText,
            inSettings: !!document.querySelector('[data-part=settings]'),
            current: document.querySelector('#nav-workflows').getAttribute('aria-current')}""")
        page.js("document.getElementById('workflows-page-back').click();"
                " await until(() => location.hash.startsWith('#setup/')); return 1")
        returned = page.js("return location.hash")
        # From the sidebar: the pages themselves, each marked as the current page.
        page.js("document.getElementById('nav-profiles').click();"
                " await until(() => location.hash === '#agent-profiles' && document.querySelector('#agent-profiles [data-part=profile-row]')); return 1")
        profiles = page.js("""return {current: document.getElementById('nav-profiles').getAttribute('aria-current'),
            workflows: document.getElementById('nav-workflows').getAttribute('aria-current'),
            settings: document.getElementById('nav-settings').getAttribute('aria-current'),
            note: !!document.getElementById('workflows-task-note'), heading: document.getElementById('profiles-heading').innerText,
            inSettings: !!document.querySelector('[data-part=settings], [data-part=settings-nav]')}""")
        page.js("document.getElementById('nav-settings').click();"
                " await until(() => document.getElementById('settings-heading')); return 1")
        settings_links = page.js("return [...document.querySelectorAll('[data-part=settings] a')].map(a => a.getAttribute('href'))"
                                 ".filter(h => h && h.startsWith('#workflows'))")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert link == {"text": "Workflows", "inTeam": True}
    assert lib == {"title": "Workflows", "back": "← Back to task setup", "inSettings": False, "current": "page",
                   "note": "Choosing workflows for the task you are setting up."}
    assert returned == f"#setup/{s.session_id}"
    assert profiles == {"current": "page", "workflows": None, "settings": None, "note": False, "heading": "Agent profiles",
                        "inSettings": False}
    assert settings_links == [], "Settings links to no Workflows page"


# At 390x844 the Settings section list is one row of tabs, nothing is wider than the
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
    assert got["navRows"] == 1, "the section list is one row of tabs"
    assert got["content"] <= 390 and got["widest"] <= 390, "long configuration scrolls inside its box"

    assert drawer == {"settings": True, "repo": True}
