# tests/providers/test_provider_cards_ui.py
# Purpose: Checks Settings, Models through the real page: Connected and Connect another are
#   for connecting, and nothing else.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/providers/test_api_credentials_ui.py, test_card_details_ui.py,
#   test_catalogue_refresh_ui.py and test_runtime_readiness_ui.py import its
#   cards fixture, INSTALLED, SIZES, open_page and shot.
#
# A card holds its billing type, one concise status, the way in (a key to
# paste, a sign-in to start), Use this connection, the models it serves (each
# only Available or Unavailable, with one short reason) and the few
# disclosures that change what an account costs. There is no Technical
# information panel, no variable name, file path or runtime version, no Check
# model or Check connection, and no "Not checked" anywhere. Disconnecting one
# connection changes what the page says of its models without a reload and
# leaves every other card as it was. Desktop and phone widths and the keyboard
# alone; HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import re
import time

import pytest

from harness.providers import accounts
from harness.runtime import provider_keys as pk
from harness.subscription import claude_code
from tests.providers.test_provider_keys import _call
from tests.support import settings_models, signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("provider-cards-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
INSTALLED = {"version": "2.1.285", "home": "/nonexistent", "binary": "/nonexistent/claude"}
ZAI_KEY = "b2c3d4e5f60718293a4b5c6d7e8f90a1.CodingPlanKey00002"
# What a person has no use for on a card.
NEVER = ("Technical information", "Not checked", "Tool use not checked", "Checked ", "Ready for", "Temporarily limited",
         "Check model", "Check connection", "_API_KEY", "ZAI_", ".env", "/home/", "/tmp/", "XDG_", "CLAUDE_CONFIG_DIR",
         "Refresh models")


# Provides the journey UI (with its Anthropic and OpenAI keys) with Claude Code
# reported as installed, so the runtime-backed routes can be connected;
# function scope.
@pytest.fixture
def cards(journey, monkeypatch):
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    return journey


# Saves a screenshot of the element with id `selector` when SHOTS names a
# folder; otherwise does nothing.
def shot(page, name, selector="models-connected"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{selector}')?.scrollIntoView({{block: 'start'}}); return 1")
    time.sleep(0.4)
    page.shot(SHOTS / name)


# Opens Settings, Models (optionally at an anchor) signed in at the given size, waits for the
# connections and returns the page.
def open_page(ui, tmp_path, size="desktop", anchor="", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / name, width=w, height=h)
    signin.open_signed_in(page, ui, "/#settings/providers" + (f"/{anchor}" if anchor else ""))
    page.js("await until(() => document.querySelector('#provider-cards [data-part=provider-route]')"
            " && document.querySelector('#provider-connect [data-part=connect-row]'), 30000); return 1")
    return page


# Returns the inner text of the first element matching `selector`, or "".
def text(page, selector):
    return page.js(f"return (document.querySelector({json.dumps(selector)}) || {{}}).innerText || ''")


# Returns the model state labels on the route's model list.
def chips(page, route):
    return page.js(f"return [...document.querySelectorAll('#models-{route} [data-part=model-state]')].map(c => c.textContent)")


# ----------------------------------------------------- what a card holds

# On desktop and phone: Connected (the keys saved, in the listing's order) and Connect another
# (every other connection, plans first), none of the NEVER texts, no technical panel, one
# Available or Unavailable status per connected row and model, no check or test button, nothing
# wider than the screen, and each opened row's first action before its Learn more.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_cards_hold_connecting_and_nothing_else(cards, tmp_path, size):
    assert _call(cards, "POST", "/api/providers/glm-coding/key", {"key": ZAI_KEY})[0] == 200
    page = open_page(cards, tmp_path, size)
    try:
        routes = settings_models.open_all(page)
        page_text = text(page, "[data-part=settings-body]")
        to_connect = page.js("return [...document.querySelectorAll('#provider-connect [data-part=connect-row]')].map(r => r.dataset.route)")
        statuses = page.js("""return [...document.querySelectorAll('#provider-cards [data-part=provider-route] [data-part=route-state]')].map(c => c.textContent)""")
        vocabulary = page.js("""return [...new Set([...document.querySelectorAll('#provider-cards [data-part=model-state]')].map(c => c.innerText))]""")
        technical = page.js("return !!document.getElementById('technical-info') || !!document.querySelector('#provider-cards [id*=technical]')")
        buttons = page.js("return [...document.querySelectorAll('[data-part=provider-route] button, [data-part=provider-route] a.button')].map(b => b.innerText.trim())")
        wide = page.js("""return {doc: document.documentElement.scrollWidth, win: innerWidth,
            over: [...document.querySelectorAll('[data-part=settings-body] *')].filter(e => e.getBoundingClientRect().right > innerWidth + 1)
              .map(e => e.id || e.className || e.tagName).slice(0, 6)}""")
        # Connecting comes before explaining: the first action precedes Learn more.
        order = page.js("""const notes = r => document.getElementById(r.id.replace(/^route-/, 'learn-more-'));
            return [...document.querySelectorAll('[data-part=provider-route]')].filter(r => notes(r))
            .map(r => { const act = r.querySelector('.pactions button, .pactions a, form button'); const n = notes(r);
              return !act || !!(act.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING) })""")
        shot(page, f"providers-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Connected in the Models list's order: plans first, then keys (harness.providers.CARDS).
    assert routes == ["route-glm-coding", "route-anthropic", "route-openai"], routes
    # The GLM API is its own line, a key paid per use, beside the GLM Coding Plan (connected here).
    # Connect another in the same order: plans, then keys with OpenRouter last, then a local
    # server (0bfdb66d).
    assert to_connect == ["claude-code", "chatgpt", "kimi-code", "copilot", "kimi", "glm", "gemini",
                          "qwen", "openrouter", "local"], to_connect
    for gone in NEVER:
        assert gone not in page_text, gone
    assert not technical
    # One main status each, Available or Unavailable; a model is only Available or Unavailable.
    assert len(statuses) == len(routes) and set(statuses) <= {"Available", "Unavailable"}, statuses
    assert set(vocabulary) <= {"Available", "Unavailable"} and vocabulary, vocabulary
    assert not any(re.search(r"check|test|verify", b, re.IGNORECASE) for b in buttons), buttons
    assert wide["doc"] <= wide["win"] and wide["over"] == [], wide
    assert all(order), "connecting comes before explaining"


# The /api/providers listing carries no key, variable name, file location or
# check fields, and every model state is Available or Unavailable.
def test_a_card_never_carries_a_key_a_variable_or_a_location_in_what_the_server_sends(cards):
    assert _call(cards, "POST", "/api/providers/glm-coding/key", {"key": ZAI_KEY})[0] == 200
    status, listing = _call(cards, "GET", "/api/providers")
    blob = json.dumps(listing)
    assert status == 200 and ZAI_KEY not in blob
    for gone in ("env_file", "ZAI_API_KEY", "ANTHROPIC_API_KEY", "file_also", "exported", "technical", "checked_at", "not_checked"):
        assert gone not in blob, gone
    for r in listing["providers"]:
        for m in r["models"]:
            assert m["state"] in ("Available", "Unavailable") and isinstance(m["available"], bool)


# --------------------------------------------- disconnecting one connection

# Disconnecting the Anthropic API (after a sheet saying the key is not revoked) moves it to
# Connect another at once, focus on its Connect; the OpenAI row is not redrawn and is still
# Available, and the key is removed. Connect opens its pop-up with the key field again.
def test_disconnecting_one_connection_is_seen_at_once_and_leaves_the_other_cards_alone(cards, tmp_path):
    page = open_page(cards, tmp_path)
    try:
        before = {"anthropic": chips(page, "anthropic"), "openai": chips(page, "openai")}
        # The very element of the other row: it must not be drawn again.
        page.js("document.getElementById('route-openai').dataset.same = 'yes'; return 1")
        settings_models.show(page, "anthropic")
        page.click("#disconnect-anthropic")
        sheet = text(page, "[role=dialog]")
        page.click("#disconnect-anthropic-yes")
        page.js("await until(() => document.getElementById('connect-row-anthropic') && !document.getElementById('route-anthropic')); return 1")
        after = page.js("""return {models: document.querySelectorAll('#models-anthropic').length,
            openai: [...document.querySelectorAll('#models-openai [data-part=model-state]')].map(c => c.textContent),
            same: document.getElementById('route-openai').dataset.same, openai_state: document.getElementById('state-openai').textContent,
            focus: document.activeElement.id}""")
        where = settings_models.show(page, "anthropic")
        form = page.js("return !document.getElementById('keyform-anthropic').hidden && document.activeElement.id")
        route = accounts.routes()
        shot(page, "providers-after-disconnect.png", "models-connect")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert before["anthropic"] and set(before["anthropic"]) == {"Available"} and before["openai"]
    assert "does not revoke the key" in sheet
    assert after["models"] == 0
    assert after["openai"] == before["openai"] and after["same"] == "yes" and after["openai_state"] == "Available"
    assert after["focus"] == "connect-anthropic", "back to the way to connect again"
    assert where == "connect" and form == "key-anthropic"
    # Nothing stale keeps the disconnected route usable; the other one is as it was.
    assert not route["anthropic"].usable and route["anthropic"].disconnected
    assert route["openai"].usable and pk.saved_key("ANTHROPIC_API_KEY") is None


# The page's poll draws no row again while nothing changed (a redraw under the pointer loses a
# click); after OpenAI is disconnected elsewhere, the next action on the page reads the listing
# again and OpenAI moves to Connect another.
def test_a_connection_changed_elsewhere_is_drawn_again_with_the_page_and_nothing_else(cards, tmp_path):
    page = open_page(cards, tmp_path)
    try:
        page.js("for (const c of document.querySelectorAll('[data-part=provider-route]')) c.dataset.same = 'yes'; return 1")
        # What the poll does every few seconds, twice, a second apart.
        redrawn = page.js("""for (let i = 0; i < 2; i++) { await new Promise(r => setTimeout(r, 1000)); await refreshRoutes('', null, true); }
            const all = [...document.querySelectorAll('[data-part=provider-route]')];
            return {n: all.length, redrawn: all.filter(c => c.dataset.same !== 'yes').map(c => c.id)}""")
        assert redrawn["n"] >= 2 and redrawn["redrawn"] == [], redrawn
        assert _call(cards, "POST", "/api/providers/openai/disconnect")[1]["ok"]
        # An action on the other row reads the listing again.
        page.click("#use-anthropic")
        page.js("await until(() => document.getElementById('connect-row-openai')); return 1")
        seen = page.js("""return {models: document.querySelectorAll('#models-openai').length,
            permit: document.getElementById('use-anthropic').getAttribute('aria-checked') === 'true'}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen["models"] == 0
    assert seen["permit"] is False and accounts.permissions().get("anthropic") is False


# Turning Use this connection off makes every OpenAI model Unavailable with the
# reason said once beside the status, says the key and saved profiles are
# kept, and turning it on again makes the models Available; the route stays
# connected.
def test_use_this_connection_off_makes_the_models_unavailable_and_keeps_the_key(cards, tmp_path):
    page = open_page(cards, tmp_path)
    try:
        page.click("#use-openai")
        page.js("await until(() => document.getElementById('use-openai')?.getAttribute('aria-checked') === 'false'); return 1")
        settings_models.show(page, "openai")
        off = chips(page, "openai")
        why = page.js("return [...document.querySelectorAll('#models-openai li')].map(li => li.innerText)")
        said_once = page.js("return (document.getElementById('state-why-openai') || {}).textContent || ''")
        again = page.js("return (document.getElementById('models-why-openai') || {}).innerText || ''")
        dot = page.js("return document.querySelector('#route-openai .set-dot').className")
        # The change is said in the Saved line above the message box; the switch's own box keeps its
        # shape (no note appears beside it, so nothing around the toggle moves).
        note = text(page, "#saved-line")
        shape = page.js("""return {note: document.getElementById('use-box-openai').children.length,
            height: document.getElementById('use-box-openai').getBoundingClientRect().height}""")
        page.click("#use-openai")
        page.js("await until(() => document.getElementById('use-openai')?.getAttribute('aria-checked') === 'true'); return 1")
        on = chips(page, "openai")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert set(off) == {"Unavailable"} and "Available" in on
    assert dot == "set-dot", "off: its dot is grey"
    # A card asks about no role, so every model has the one reason the connection gives (it is
    # turned off): said once, beside the row's status, not repeated over the list or in each row.
    assert "Turned off" in said_once and said_once.endswith("."), said_once
    assert again == "", again
    assert "Connection disabled" in note
    assert shape["note"] == 1 and shape["height"] > 0, "the switch's box keeps one shape on and off"
    assert len(why) >= 3 and all(len(w.split("\n")) == 2 for w in why), why
    # The key is kept: the card still shows it, and the connection is still connected.
    r = accounts.routes()["openai"]
    assert r.connected and r.usable


# ---------------------------------------------------------- the keyboard

# From the keyboard alone: the address opens the connection's pop-up with its key field
# focused, every field is labelled, messages are status regions, Tab moves from a key field to
# Save with a visible focus, Enter saves, the pop-up closes and focus moves to Replace key on the
# connection, now open in Connected.
def test_the_page_is_usable_from_the_keyboard_alone_and_no_box_stays_on_a_card(cards, tmp_path):
    page = open_page(cards, tmp_path, anchor="glm-coding")
    try:
        focus = page.js("await until(() => document.activeElement.id === 'key-glm-coding'); return document.activeElement.id")
        unlabelled = page.js("""return [...document.querySelectorAll('.modal input, .modal select')]
            .filter(i => !(i.labels && i.labels.length) && !i.getAttribute('aria-label')).map(i => i.id)""")
        regions = page.js("return [...document.querySelectorAll('.modal .pmsg')].every(m => m.getAttribute('role') === 'status')")
        settings_models.close_pop(page)
        # Tab from the key field to its Save, type a key, save with Enter; focus is shown.
        settings_models.show(page, "kimi")
        page.js("document.getElementById('key-kimi').focus(); return 1")
        page.type("sk-kimi-platform-test-key-00000003")
        page.press("Tab")
        order = page.js("return document.activeElement.id")
        ring = page.js("const s = getComputedStyle(document.activeElement); return [s.outlineStyle, s.outlineWidth]")
        shot(page, "providers-keyboard-focus.png", "models-connect")
        page.press("Enter")
        page.js("await until(() => !document.querySelector('.modal') && document.getElementById('state-kimi')?.textContent === 'Available'); return 1")
        back = page.js("await until(() => document.activeElement.id === 'replace-kimi', 5000); return document.activeElement.id")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert focus == "key-glm-coding" and unlabelled == [] and regions
    assert order == "save-kimi" and ring[0] != "none" and ring[1] != "0px"
    assert back == "replace-kimi", "after saving, focus is on the next control for that key"
    assert pk.saved_key("KIMI_API_KEY") == "sk-kimi-platform-test-key-00000003"


# On a phone every connection has its own action button at least 32 px tall (Connect, or the
# opened row's own), and no row or Warning line is clipped or wider than the screen.
def test_on_a_phone_the_cards_are_reachable_with_their_actions_above_the_fold_of_each_route(cards, tmp_path):
    page = open_page(cards, tmp_path, "phone")
    try:
        settings_models.open_all(page)
        seen = page.js("""const rows = [...document.querySelectorAll('#provider-cards [data-part=provider-route]')].map(r => {
            const own = '#actions-' + r.id.replace(/^route-/, '');
            const b = r.querySelector(own + ' button, ' + own + ' a, form button');
            const cond = r.querySelector('[data-part=warning]');
            return {id: r.id, btn_h: b ? b.getBoundingClientRect().height : 0,
                    clipped: r.scrollWidth > r.clientWidth + 1,
                    cond_over: !!cond && (cond.scrollWidth > cond.clientWidth + 1 || cond.getBoundingClientRect().right > innerWidth + 1)}});
            const more = [...document.querySelectorAll('#provider-connect [data-part=connect-row]')].map(r => {
              const b = r.querySelector('button');
              return {id: r.id, btn_h: b.getBoundingClientRect().height, clipped: r.scrollWidth > r.clientWidth + 1, cond_over: false}});
            return rows.concat(more)""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert len(seen) == 13 and all(s["btn_h"] for s in seen), seen
    assert all(not s["clipped"] and not s["cond_over"] for s in seen), seen
    assert all(s["btn_h"] >= 32 for s in seen if s["btn_h"]), seen
