# tests/ui/test_glm_ui.py
# Purpose: Checks GLM (Z.ai) in the UI through the real page, with real clicks and keys:
#   the Model providers card for the GLM Coding Plan, keys, the team setup page and run
#   records.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_phone_layout.py (_glm_profiles, _task, glm, sandboxed).
#
# Desktop width, the card also at phone width (it must fit; the setup page's phone
# layout belongs to the phone sweep), and from the keyboard alone.
# The GLM API is no longer supported: it is offered nowhere, and a GLM API key saved by
# an earlier version is shown on the card as kept and unused, with Delete key.
# Covered: connecting comes before explaining on the card; the plan's one Warning,
# without a link, and a Learn more link to Help; a key saved, shown only masked,
# replaced and disconnected; connecting sends nothing to the provider and no Check model
# or Check connection is left; the Use this connection switch; Kimi staying its own card
# beside GLM; earlier runs' billing policy not read as this version's; teams with
# pictures and image-reading roles.
# Z.ai is never contacted: the server runs in this process on the stand-ins (the journey
# fixture) and no test here has a request path out. HASKAP_TEST_SHOTS names a directory
# for screenshots of each step.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import confine
from harness.runtime import provider_keys as pk
from harness.subscription import claude_code
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.providers.test_provider_keys import _call
from tests.support import kimi_standin, provider_standin, signin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
_NEEDS_SANDBOX = [pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
                  pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Decorator that skips a test where no sandbox or no Landlock ABI 6 is available: the
# setup page resolves a team the server checks against a sandbox.
def sandboxed(test):
    for mark in _NEEDS_SANDBOX:
        test = mark(test)
    return test


SHOTS = shots_folder("glm-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
# Two different Z.ai keys: the plan's, and a GLM API key an earlier version saved.
CODING_KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90.CodingPlanKey0001"
API_KEY = "b2c3d4e5f60718293a4b5c6d7e8f90a1.GeneralApiKey00002"
INSTALLED = {"version": "2.1.285", "home": "/nonexistent", "binary": "/nonexistent/claude"}
TICKET = ("# T-1: total_pages drops the final partial page.\n\n"
          "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
          "## Problem\n\nsrc/paginate.py:total_pages floors where it must round up.\n\n"
          "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
          "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Stand-in for a started process that has already exited with `code`.
class Exited:
    # Keeps the exit code that poll reports.
    def __init__(self, code=1):
        self.code = code

    # Returns the exit code, as Popen.poll does for an ended process.
    def poll(self):
        return self.code


# The journey's UI with Claude Code reported as installed and every process the page
# would start recorded instead of run.
# Returns: the journey dict plus "spawned", the list of recorded argv lists.
@pytest.fixture
def glm(journey, monkeypatch):
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    spawned: list[list[str]] = []
    monkeypatch.setattr(journey["state"], "spawn", lambda argv, **kw: spawned.append(argv) or Exited())
    return {**journey, "spawned": spawned}


# Scrolls the element `target` to the top and takes a screenshot named `name` when
# HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name, target="provider-glm"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}')?.scrollIntoView({{block: 'start'}}); return 1")
    page.shot(SHOTS / name)


# Opens a signed-in Chrome page at the given window size on the route's Model providers
# card and waits for the route to be drawn.
# Returns: the Page; the caller closes it.
def _open(journey, tmp_path, size, route="glm-coding", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / name, width=w, height=h)
    signin.open_signed_in(page, journey, f"/#settings/models/{route}")
    page.js(f"await until(() => document.getElementById('route-{route}'), 30000); return 1")
    return page


# Returns the innerText of the first element matching `selector`, or "" when there is
# none.
def _text(page, selector):
    return page.js(f"return (document.querySelector({json.dumps(selector)}) || {{}}).innerText || ''")


# Asserts that nothing is wider than the window: no sideways scrolling of the page or
# the GLM card, and no element of the card past the right edge.
def _fits(page):
    m = page.js("""const c = document.getElementById('provider-glm');
        return {doc: document.documentElement.scrollWidth, win: innerWidth, card: c.scrollWidth - c.clientWidth,
                wide: [...c.querySelectorAll('*')].filter(e => e.getBoundingClientRect().right > innerWidth + 1)
                       .map(e => e.id || e.tagName).slice(0, 5)}""")
    assert m["doc"] <= m["win"] and m["card"] <= 0 and not m["wide"], m


# Sends a real key press (keyDown, then keyUp) through the DevTools protocol to whatever
# has focus.
def _key(page, key, code=None, vk=0, text=""):
    extra = {"text": text} if text else {}
    page.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=code or key,
              windowsVirtualKeyCode=vk, **extra)
    page.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=code or key, windowsVirtualKeyCode=vk)


# Presses Escape.
def _escape(page):
    _key(page, "Escape", vk=27)


# Presses Space.
def _space(page):
    _key(page, " ", "Space", 32, " ")


# Moves focus to the first element matching `selector`.
def _focus(page, selector):
    page.js(f"document.querySelector({json.dumps(selector)}).focus(); return 1")


# Returns the id of the focused element, or its tag name when it has no id.
def _active(page):
    return page.js("return document.activeElement.id || document.activeElement.tagName")


# Saves a GLM API key as an earlier version would have, while the GLM API was supported
# (as tests/providers/test_glm_api_removed.py does), then restores this version's
# provider registry.
# Returns: the saved key.
@pytest.fixture
def earlier_api_key(monkeypatch):
    import dataclasses

    from harness import providers

    now = providers._ADAPTERS
    monkeypatch.setattr(providers, "_ADAPTERS", tuple(
        dataclasses.replace(a, unsupported="") if a.id == "glm" else a for a in now))
    pk.save("glm", API_KEY)
    monkeypatch.setattr(providers, "_ADAPTERS", now)
    assert providers.adapter("glm").unsupported
    return API_KEY


# Asserts that neither test key appears anywhere in the given objects, serialised as
# JSON.
def _no_secret(*things):
    blob = json.dumps(things, default=str)
    for k in (CODING_KEY, API_KEY):
        assert k not in blob


# ---------------------------------------------------------------- the card

# The GLM card offers only the Coding Plan: the key field before the disclosures, one
# linkless Warning naming unverified automatic recharge, Learn more last, no GLM API and
# no technical details; it fits at desktop and phone widths.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_card_has_the_coding_plan_only_and_leads_with_connecting(glm, tmp_path, size):
    page = _open(glm, tmp_path, size)
    try:
        heads = page.js("return [...document.querySelectorAll('#provider-glm h4')].map(h => h.innerText)")
        order = page.js("return [...document.querySelectorAll('#provider-glm [data-part=provider-route]')].map(r => r.id)")
        chip = _text(page, "#state-glm-coding")
        pwd = page.js("return document.getElementById('key-glm-coding').type")
        api = page.js("return ['route-glm', 'key-glm', 'state-glm', 'unused-key-glm'].filter(i => document.getElementById(i))")
        # Connecting comes before explaining: the key field precedes the disclosures.
        before = page.js("""return !!(document.getElementById('keyform-glm-coding').compareDocumentPosition(
            document.getElementById('learn-more-glm-coding')) & Node.DOCUMENT_POSITION_FOLLOWING)""")
        # The plan's one Warning, on the route, with no link inside it; the card's
        # one Learn more is the last line, a link to Z.ai's section of Help.
        cond = page.js("""const b = document.getElementById('warning-glm-coding'), r = document.getElementById('route-glm-coding');
            const lm = document.getElementById('learn-more-glm-coding');
            return {in_route: !!b.closest('#route-glm-coding'), part: b.dataset.part,
                    count: r.querySelectorAll('[data-part=warning]').length, links: b.querySelectorAll('a').length,
                    bold: (b.querySelector('b') || {}).innerText, text: b.innerText,
                    learn: [...r.querySelectorAll('[data-part=learn-more] a')].map(a => a.getAttribute('href')),
                    last: r.lastElementChild === lm}""")
        card = _text(page, "#provider-glm")
        served = {r["id"]: r for r in _call(glm, "GET", "/api/providers")[1]["providers"]}
        _fits(page)
        _shot(page, f"glm-card-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert heads == ["Subscription · GLM Coding Plan"] and order == ["route-glm-coding"]
    assert api == [] and "glm" not in served, "the GLM API is offered nowhere"
    assert chip == "Unavailable" and pwd == "password" and before is True
    assert cond["in_route"] and cond["part"] == "warning" and cond["count"] == 1 and cond["links"] == 0
    assert cond["bold"] == "Warning:" and cond["text"] == "Warning: " + served["glm-coding"]["warning"]
    # What Haskap cannot see is not hidden: automatic recharge is said to be not verified.
    assert "not verified" in cond["text"] and "automatic recharge" in cond["text"]
    assert cond["learn"] == ["#help/provider-glm-coding"] and cond["last"], cond
    # Nothing a person has no use for: no endpoint, variable, file, runtime internals or catalogue report.
    for gone in ("ZAI_", "api.z.ai", ".env", "Check connection", "Check model", "Not checked", "Ready for",
                 "Technical information", "pinned", "sandbox", "Claude Code 2.", "GLM API"):
        assert gone not in card, gone
    assert "kimi" not in card.lower() and "Continue with" not in card


# ------------------------------------------------------------ key handling

# A Coding Plan key is saved with Enter, shown only masked, replaced and disconnected
# through the confirmation, never appears in the page or browser storage, and starts no
# process.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_key_is_saved_masked_replaced_and_disconnected_without_ever_being_shown(glm, tmp_path, size):
    page = _open(glm, tmp_path, size)
    try:
        # Typed into a password field and saved with the keyboard: Enter submits.
        page.click("#key-glm-coding")
        page.type(CODING_KEY)
        _key(page, "Enter", vk=13, text="\r")
        page.js("await until(() => document.getElementById('who-glm-coding')); return 1")
        typed = page.js("return document.getElementById('key-glm-coding').value")
        masked = _text(page, "#who-glm-coding")
        chip = _text(page, "#state-glm-coding")
        say = _text(page, "#msg-glm-coding")
        models = page.js("""return [...document.querySelectorAll('#models-glm-coding li')].map(li =>
            [li.querySelector('[data-part=model-name]').innerText, li.querySelector('[data-part=model-state]').innerText])""")
        # No second connection appears on the card: the plan's key is the plan's only.
        api_route = page.js("return ['route-glm', 'state-glm', 'unused-key-glm'].filter(i => document.getElementById(i))")
        usage = page.js("const u = document.getElementById('usage-glm-coding'); return u ? !!u.closest('#route-glm-coding') : null")
        _fits(page)
        _shot(page, f"glm-key-saved-{size}.png")
        page.click("#replace-glm-coding")
        page.click("#key-glm-coding")
        page.type(CODING_KEY[:-4] + "0009")
        page.click("#save-glm-coding")
        page.js("await until(() => document.getElementById('who-glm-coding')?.innerText.includes('0009')); return 1")
        # Disconnect it, through the confirmation: the key is gone.
        page.click("#disconnect-glm-coding")
        sheet = _text(page, "[role=dialog]")
        page.click("#disconnect-glm-coding-yes")
        page.js("await until(() => document.getElementById('state-why-glm-coding')?.innerText === 'Disconnected.'); return 1")
        after = _text(page, "#route-glm-coding")
        html = page.js("return document.documentElement.outerHTML")
        stored = page.js("return JSON.stringify(Object.assign({}, localStorage, sessionStorage))")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert chip == "Available" and "…0001" in masked and CODING_KEY not in masked and typed == "" and "Saved." in say
    assert api_route == []
    assert usage in (True, None), "the plan's usage, where shown, is on its own route"
    assert [m[0] for m in models] == ["GLM-5.3 (Coding Plan)", "GLM-5.3-Flash (Coding Plan)"]
    assert {m[1] for m in models} == {"Available"}, "eligibility from the connection, never a claim that a call was tried"
    assert "does not revoke the key" in sheet
    assert "Disconnected" in after and "…0009" not in after and "Available" not in after
    for k in (CODING_KEY, CODING_KEY[:-4] + "0009"):
        assert k not in html and k not in stored
    assert pk.saved_key("ZAI_CODING_API_KEY") is None and pk.saved_key("ZAI_API_KEY") is None
    assert glm["spawned"] == [], "saving and removing a key starts no process and asks no model anything"


# A GLM API key saved earlier is refused replacement, shown masked on the plan's route
# as kept and unused with Delete key, and deleted through the confirmation while the
# plan's key stays.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_glm_api_key_saved_earlier_is_kept_unused_until_deleted_and_the_plan_key_stays(
        glm, tmp_path, size, earlier_api_key):
    status, r = _call(glm, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})
    assert status == 200 and r["ok"] and r["route"]["id"] == "glm-coding" and r["route"]["connected"]
    # A new GLM API key is refused, and the one saved earlier is not replaced.
    _, r2 = _call(glm, "POST", "/api/providers/glm/key", {"key": API_KEY[:-4] + "0003"})
    assert r2.get("ok") is False and "route" not in r2, r2
    assert pk.saved_key("ZAI_API_KEY") == API_KEY
    listing = _call(glm, "GET", "/api/providers")[1]
    _no_secret(r, r2, listing)
    page = _open(glm, tmp_path, size)
    try:
        line = page.js("""const p = document.getElementById('unused-key-glm');
            return p && {text: p.innerText, in_route: !!p.closest('#route-glm-coding'),
                         buttons: [...p.querySelectorAll('button')].map(b => [b.id, b.innerText.trim()])}""")
        api = page.js("return ['route-glm', 'key-glm', 'state-glm'].filter(i => document.getElementById(i))")
        html = page.js("return document.documentElement.outerHTML")
        _fits(page)
        _shot(page, f"glm-unused-api-key-{size}.png")
        # Delete key, through the confirmation: only the GLM API key goes.
        page.click("#unused-key-delete-glm")
        sheet = _text(page, "[role=dialog]")
        page.click("#unused-key-delete-glm-yes")
        page.js("await until(() => !document.getElementById('unused-key-glm')"
                " && !document.querySelector('[role=dialog]'), 30000); return 1")
        after = _text(page, "#route-glm-coding")
        html_after = page.js("return document.documentElement.outerHTML")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert line and line["in_route"] and "…0002" in line["text"] and API_KEY not in line["text"], line
    assert line["buttons"] == [["unused-key-delete-glm", "Delete key"]], line
    assert api == [], "the GLM API is not a connection of the card"
    assert CODING_KEY not in html and API_KEY not in html and API_KEY not in html_after
    assert "GLM Coding Plan" in sheet, "the dialog says the plan's key stays"
    assert pk.saved_key("ZAI_API_KEY") is None and pk.saved_key("ZAI_CODING_API_KEY") == CODING_KEY
    assert "…0001" in after and "…0002" not in after
    routes = {r["id"]: r for r in _call(glm, "GET", "/api/providers")[1]["providers"]}
    assert routes["glm-coding"]["connected"] and "unused_keys" not in routes["glm-coding"]
    assert glm["spawned"] == []


# With a key saved, the GLM card has no check, test or verify control, nothing is
# spawned, and POST /api/models/check answers 404.
def test_connecting_is_never_a_request_to_the_provider_and_no_check_flow_is_left(glm, tmp_path):
    _call(glm, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})
    page = _open(glm, tmp_path, "desktop")
    try:
        left = page.js("""return [...document.querySelectorAll('#provider-glm button, #provider-glm a')]
            .map(b => b.innerText.trim()).filter(t => /check|test|verify/i.test(t))""")
        ids = page.js("return [...document.querySelectorAll('#provider-glm [id^=check]')].map(e => e.id)")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert left == [] and ids == [] and glm["spawned"] == []
    assert _call(glm, "POST", "/api/models/check", {"provider": "glm", "route": "glm-coding", "model": "glm-5.3"})[0] == 404


# Without Claude Code installed, the plan's route is Unavailable, names `./setup.sh
# install claude-code`, and offers no model as available.
def test_a_plan_without_claude_code_says_so_with_the_exact_command(glm, tmp_path, monkeypatch):
    _call(glm, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})
    monkeypatch.setattr(claude_code, "installed", lambda: None)
    page = _open(glm, tmp_path, "desktop")
    try:
        runtime = _text(page, "#runtime-glm-coding")
        chip = _text(page, "#state-glm-coding")
        models = page.js("return document.querySelectorAll('#models-glm-coding [data-part=model-state][data-state=available]').length")
    finally:
        page.close()
    assert "./setup.sh install claude-code" in runtime and chip == "Unavailable"
    assert models == 0, "a plan that cannot run is not offered as Available"


# ------------------------------------------------------------- the switch

# Use this connection is a switch that Space turns off and on again with focus kept on
# it; turned off, the route is not permitted, its models say Unavailable, and the key is
# kept.
def test_use_this_connection_is_a_switch_that_keeps_the_key_and_works_from_the_keyboard(glm, tmp_path):
    from harness.providers import accounts

    _call(glm, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})
    page = _open(glm, tmp_path, "desktop")
    try:
        sw = page.js("""const b = document.getElementById('use-glm-coding');
            return {role: b.getAttribute('role'), on: b.getAttribute('aria-checked'), label: b.innerText.trim(),
                    in_actions: !!b.closest('#actions-glm-coding')}""")
        _focus(page, "#use-glm-coding")
        _space(page)
        # The card is drawn again from the server's answer, and focus returns to the switch.
        page.js("await until(() => document.getElementById('use-glm-coding')?.getAttribute('aria-checked') === 'false'"
                " && document.activeElement.id === 'use-glm-coding' && !document.activeElement.disabled); return 1")
        off_note = _text(page, "#toasts")
        off = accounts.permissions().get("glm-coding")
        route = {r["id"]: r for r in _call(glm, "GET", "/api/providers")[1]["providers"]}["glm-coding"]
        models_off = page.js("return [...document.querySelectorAll('#models-glm-coding [data-part=model-state]')].map(c => c.innerText)")
        _space(page)
        page.js("await until(() => document.getElementById('use-glm-coding')?.getAttribute('aria-checked') === 'true'"
                " && document.activeElement.id === 'use-glm-coding' && !document.activeElement.disabled); return 1")
        back = accounts.permissions().get("glm-coding", True)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert sw == {"role": "switch", "on": "true", "label": "Use this connection", "in_actions": True}
    assert off is False and "Connection disabled" in off_note
    assert route["state"] == "not_permitted" and route["switch"] is False
    assert set(models_off) == {"Unavailable"}, "turned off: the models say Unavailable"
    assert back is True and pk.saved_key("ZAI_CODING_API_KEY") == CODING_KEY


# ------------------------------------------------------------- the keyboard

# Every input of the card is labelled, its messages are status regions, Tab moves from
# the key to Save with a visible outline, Space saves, and the disconnect dialog keeps
# focus inside until Escape returns it to its button.
def test_the_card_is_usable_from_the_keyboard_alone_with_labels_and_visible_focus(glm, tmp_path):
    page = _open(glm, tmp_path, "desktop")
    try:
        unlabeled = page.js("""return [...document.querySelectorAll('#provider-glm input, #provider-glm select, #provider-glm textarea')]
            .filter(i => !(i.labels && i.labels.length) && !i.getAttribute('aria-label')).map(i => i.id)""")
        live = page.js("return [...document.querySelectorAll('#provider-glm .pmsg')].map(m => m.getAttribute('role'))")
        # Tab order: from the coding key field to its Save button.
        _focus(page, "#key-glm-coding")
        order = [_active(page)]
        page.press("Tab")
        order.append(_active(page))
        focus = page.js("const s = getComputedStyle(document.activeElement);"
                        " return {outline: s.outlineStyle, width: s.outlineWidth}")
        # Space activates the focused Save button.
        page.js("document.getElementById('key-glm-coding').focus(); return 1")
        page.type(CODING_KEY)
        page.press("Tab")
        _space(page)
        page.js("await until(() => document.getElementById('who-glm-coding')); return 1")
        # The disconnect dialog: focus stays inside it, and Escape ends it and returns to its button.
        _focus(page, "#disconnect-glm-coding")
        _space(page)
        opened = page.js("return !!(await until(() => document.querySelector('[role=dialog]'), 30000))")
        assert page.js("return !!document.activeElement.closest('[role=dialog]')"), "dialog must own focus immediately"
        for _ in range(8):
            page.press("Tab")
        inside = page.js("return !!document.activeElement.closest('[role=dialog]')")
        _escape(page)
        closed = page.js("await until(() => !document.querySelector('[role=dialog]')); return 1")
        back = _active(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert unlabeled == [], f"inputs without a label: {unlabeled}"
    assert set(live) == {"status"}
    assert order == ["key-glm-coding", "save-glm-coding"], order
    assert focus["outline"] != "none" and focus["width"] != "0px"
    assert opened and inside and closed == 1 and back == "disconnect-glm-coding"


# After opening the card from its address, the brief highlight leaves no box shadow on
# the GLM card or its routes.
def test_no_box_stays_around_a_card_opened_from_its_address(glm, tmp_path):
    page = _open(glm, tmp_path, "desktop", route="glm-coding")
    try:
        page.js("await until(() => !document.querySelector('[data-part=provider-route].focus, [data-part=provider-card].focus'), 8000); return 1")
        shadows = page.js("""return [...document.querySelectorAll('#provider-glm, #provider-glm [data-part=provider-route]')]
            .map(e => getComputedStyle(e).boxShadow)""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert set(shadows) == {"none"}


# ------------------------------------------------- Kimi stays beside GLM

# The providers page lists Anthropic, OpenAI, Kimi and GLM cards in that order, and the
# Kimi card has its own sign-in, not connected.
def test_kimi_is_still_its_own_card_beside_glm_with_its_own_sign_in(glm, tmp_path):
    page = _open(glm, tmp_path, "desktop")
    try:
        cards = page.js("return [...document.querySelectorAll('[data-part=provider-card]')].map(c => c.id).filter(i => i.startsWith('provider-'))")
        kimi = _text(page, "#provider-kimi")
        page.js("location.hash = '#settings/models/kimi-code'; await until(() => document.getElementById('kimi-connect'), 30000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Kimi has a card of its own, right before GLM's (the whole order is test_provider_cards_ui's).
    assert cards.index("provider-glm") == cards.index("provider-kimi") + 1, cards
    assert "Continue with Kimi" in kimi and "Not connected" in kimi


# --------------------------------------------- earlier versions' run records

# Writes a finished run as an earlier version recorded it on the Kimi Code route
# (billing policy, one plan call, a move to the API fallback), through the event
# classes.
# Returns: the run directory.
def _write_kimi_run(runs_root: Path, run_id: str) -> Path:
    from harness.record import events
    from tests.support import audit_fixture as F

    run_dir = runs_root / run_id
    F.write(
        run_dir, F.run_start(),
        events.BillingRoutes(policy="subscription_first", provider="kimi-code", fallback_usd=2.0,
                             fallback_on=["usage_limit"], plan_roles=[["builder", "kimi-code/k3"]],
                             kimi_via="signin"),
        events.PlanCall(call_id="c1", stage="build", role="builder", model="kimi-code/k3",
                        provider="kimi-code-signin", outcome="completed", requests=3,
                        input_tokens=1200, output_tokens=300),
        events.BillingTransition(billed_from="plan", billed_to="api_fallback", reason="allowance_exhausted",
                                 role="builder", model="kimi-code/k3", policy="subscription_first",
                                 allowance_usd=2.0),
        F.outcome("ready_for_pr"), F.run_end())
    return run_dir


# Writes a finished run as an earlier version recorded it on the GLM Coding Plan, with
# that version's billing policy only.
# Returns: the run directory.
def _write_glm_run(runs_root: Path, run_id: str) -> Path:
    from harness.record import events
    from tests.support import audit_fixture as F

    run_dir = runs_root / run_id
    F.write(
        run_dir, F.run_start(),
        events.BillingRoutes(policy="subscription_first", provider="glm-coding", fallback_usd=2.0,
                             fallback_on=[], plan_roles=[["builder", "glm-coding/glm-5.3"]]),
        events.PlanCall(call_id="c1", stage="build", role="builder", model="glm-coding/glm-5.3",
                        provider="glm-coding", outcome="completed", requests=4,
                        input_tokens=5000, output_tokens=700),
        F.outcome("ready_for_pr"), F.run_end())
    return run_dir


# A run recorded by an earlier version with only its billing policy (no agents' chains)
# opens with no billing view made up from that policy, in the live view or the page.
@pytest.mark.parametrize(("write", "size"), [(_write_kimi_run, "desktop"), (_write_glm_run, "desktop")])
def test_an_earlier_builds_policy_billing_is_not_read_as_this_builds(glm, tmp_path, write, size):
    from tests.support.browser import Page

    run_id = "run-" + write.__name__.split("_")[2] + "-history"
    write(glm["tmp"] / "runs", run_id)
    view = _call(glm, "GET", f"/api/run/{run_id}/live")[1]
    assert view.get("billing") is None, view.get("billing")
    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, glm, f"/#run/{run_id}")
        page.js("await until(() => document.querySelector('[data-part=run-summary]')"
                " && document.querySelector('[role=tab][aria-selected=true]'), 30000);"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        billing = page.js("return !!document.getElementById('billing-details')"
                          " || !!document.querySelector('[data-part=run-billing]')")
        _shot(page, f"glm-historical-{run_id}-{size}.png", target="thread")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert not billing


# ------------------------------------------------------- team and task setup

# Returns a new spec session in the ready state with a fixed objective.
def _ready_session():
    return spec_session.Session(session_id=spec_session.new_session_id(), objective="fix totals", status="ready")


# Writes the ticket and a ready spec session pointing to it in the journey's tickets
# folder.
# Returns: the session id.
def _task(glm):
    tickets = Path(glm["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = _ready_session()
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


# Saves the GLM Coding Plan key, stand-in keys for Kimi, Anthropic and OpenAI, and every
# agent profile from tests/planning/test_team_tree_ui.py; `replace` overrides profiles.
def _glm_profiles(glm, **replace):
    from tests.planning.test_team_tree_ui import PROFILES, _save_profiles

    _call(glm, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("openai", provider_standin.GOOD["openai"])
    from harness.runtime import agent_profiles as ap

    for d in ap.PROFILES:
        ap.clear(d.id)
    _save_profiles(glm, **{**PROFILES, **replace})


# On the setup page the builder is on the GLM Coding Plan, named as a subscription; the
# paid routes listed are the other companies' APIs (Kimi Platform as the builder's
# backup), never GLM, and the page fits.
@sandboxed
@pytest.mark.parametrize("size", ["desktop"])
def test_a_mixed_team_names_each_route_by_what_pays_for_it(glm, tmp_path, size):
    from tests.support.browser import Page

    _glm_profiles(glm)
    sid = _task(glm)
    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, glm, f"/#setup/{sid}")
        page.js("await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])') && document.getElementById('routing'), 60000); return 1")
        team = page.js("return document.getElementById('team').innerText")
        routing = page.js("return document.getElementById('routing').innerText")
        # The one API spending limit section lists each paid route once.
        paid = page.js("return [...document.querySelectorAll('#routing-possible .paid-route')].map(s => [s.dataset.route, s.innerText])")
        wide = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        _shot(page, f"glm-team-{size}.png", target="routing")
        assert not page.errors, page.errors
    finally:
        page.close()
    # The builder is on the plan, named as a subscription; the paid routes are the
    # other companies' APIs, each in its own words (the builder's Kimi Platform
    # backup among them), and neither the plan nor the GLM API is one of them.
    assert "GLM-5.3 (Coding Plan)\n· GLM Coding Plan\nSubscription" in team, team
    routes = {r for r, _ in paid}
    assert "kimi" in routes and not routes & {"glm", "glm-coding"}, paid
    assert any(r == "kimi" and "Kimi Platform API" in t and "Builder, backup" in t for r, t in paid), paid
    assert "GLM API" not in team + routing
    assert "Anthropic API" in routing or "OpenAI API" in routing
    assert "first, then API keys" not in routing and "GLM Coding Plan only" not in routing
    assert wide[0] <= wide[1]


# The visual inspector's model picker lists every GLM model as disabled, with one reason
# naming the role and image input, and the saved choice stays on Anthropic.
@sandboxed
@pytest.mark.parametrize("size", ["desktop"])
def test_roles_that_read_images_grey_glm_out_with_the_reason(glm, tmp_path, size):
    from harness.runtime import agent_profiles as ap
    from tests.support.browser import Page

    _glm_profiles(glm, **{"visual-inspector": ({"route": "anthropic", "model": "anthropic/claude-sonnet-5"}, [])})
    sid = _task(glm)
    tickets = Path(glm["state"].tickets_root)
    session = spec_session.load(tickets, sid)
    session.recommendation = {"stack": ["prepare", "implement", "browser-validation", "browser-screenshots",
                                        "independent-review"]}
    spec_session.save(session, tickets)
    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, glm, f"/#setup/{sid}")
        page.js("await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])') && document.getElementById('edit-visual-inspector'), 60000); return 1")
        # The visual role's picker lists every GLM model as not selectable, each with why.
        page.js("document.getElementById('edit-visual-inspector').click();"
                " (await until(() => document.getElementById('pick-visual-inspector-0'))).click();"
                " await until(() => document.querySelector('#pick-visual-inspector-0-list [role=option][data-key^=\"glm\"]')); return 1")
        glm_options = page.js("""return [...document.querySelectorAll('#pick-visual-inspector-0-list [role=option]')]
            .filter(o => o.dataset.key.includes('::glm')).map(o => o.getAttribute('aria-disabled'))""")
        # One reason, said once at the head of the GLM connection (the Coding Plan's).
        reasons = page.js("""return [...document.querySelectorAll('#pick-visual-inspector-0-list [role=group]')]
            .filter(g => document.getElementById(g.getAttribute('aria-labelledby')).innerText.startsWith('GLM'))
            .map(g => (g.querySelector('[data-part=pick-group-reason]') || {}).innerText)""")
        _shot(page, f"glm-vision-picker-{size}.png", target="team")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert glm_options and set(glm_options) == {"true"}, glm_options
    # The reason names the role and the missing capability (image input).
    assert len(reasons) == 1 and all(
        "image input" in (r or "").lower() and "visual inspector" in (r or "").lower()
        for r in reasons), reasons
    assert ap.get("visual-inspector").primary["model"].startswith("anthropic/")


# ------------------------------------------------------------ pictures

# Writes a ready task whose conversation has a picture attached (the Task Planner sees it
# itself: tests/research_vision/test_planner_sees_attachments.py); the task records the
# picture's digest unless `recorded` is false.
# Returns: the session id.
def _picture_task(glm, *, recorded: bool = True):
    from harness.decide import attachments as att
    from tests.support.vision_world import picture, send, upload

    tickets = Path(glm["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Fix the layout in my screenshot",
                             status="ready", ticket_path=str(tickets / "0001-T-1.md"),
                             planner={"model": "anthropic/claude-sonnet-5", "route": "anthropic",
                                      "allowance_usd": 2.0})
    spec_session.save(s, tickets)
    rec = upload(tickets, "layout.png", picture("PNG", (640, 360), text="banner"))
    # The task records the picture by digest, as the Task Planner writes it.
    (tickets / "0001-T-1.md").write_text(TICKET.replace("(none)", (
        f"layout.png (sha256 {rec['sha256'][:16]}): a red banner." if recorded else "a red banner.")))
    send(tickets, s, "The banner overflows, see the picture.", rec)
    assert att.load(tickets, rec["id"])["kind"] == "image"
    return s.session_id


# A task with a picture gives a mixed team (GLM for text, Claude Sonnet 5 for the roles that
# read images), and the full task's picture card says the Task Planner saw it and builders
# and reviewers get text.
@sandboxed
@pytest.mark.parametrize("size", ["desktop"])
def test_a_task_with_a_picture_is_a_mixed_team_and_says_the_planner_saw_the_picture(
        glm, tmp_path, size):
    from tests.support.browser import Page

    _glm_profiles(glm)
    sid = _picture_task(glm)
    setup = _call(glm, "GET", f"/api/setup?session={sid}")[1]
    assert setup["images"] is True
    # Text and code roles are on GLM; whoever reads images is not.
    team = setup["team"]
    assert any(a["chain"][0]["model"].startswith("glm") for a in team["agents"])
    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, glm, f"/#setup/{sid}")
        page.js("await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
        page.js("await until(() => document.getElementById('mixed-team'), 60000); return 1")
        mixed = _text(page, "#mixed-team")
        # The picture's record is in the full task, one click away.
        page.js("[...document.querySelectorAll('button')].find(b => b.textContent === 'Read the full task').click();"
                " await until(() => document.querySelector('[data-part=task-picture]')); return 1")
        picture_card = _text(page, "[data-part=task-picture]")
        picture_state = page.js("return document.querySelector('[data-part=task-picture]').dataset.state")
        wide = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        _shot(page, f"glm-mixed-team-picture-{size}.png", target="team")
        assert not page.errors, page.errors
    finally:
        page.close()
    # The split names both sides: the GLM models on the text work, the vision model on the pictures.
    assert "GLM-5.3" in mixed and "Claude Sonnet 5" in mixed
    assert "layout.png" in picture_card and picture_state == "seen"
    assert "Seen by the Task Planner" in picture_card and "not the picture" in picture_card
    assert wide[0] <= wide[1]


# The workflow check refuses a task that does not record its conversation's picture, while
# the same team without the task checks ok.
@sandboxed
def test_start_is_refused_for_a_picture_the_task_does_not_record(glm):
    _glm_profiles(glm)
    sid = _picture_task(glm, recorded=False)
    params = _call(glm, "GET", f"/api/setup?session={sid}")[1]["parameters"]
    params["allowance_approved"] = True        # this team has API routes: the person approved them
    out = _call(glm, "POST", "/api/workflow/check", {"version": 4, "parameters": params, "session": sid})[1]
    assert out["ok"] is False and any(p["path"] == "attachments" for p in out["problems"]), out
    # Without the task named, the same team checks ok.
    assert _call(glm, "POST", "/api/workflow/check", {"version": 4, "parameters": params})[1]["ok"] is True


# With no connection that reads images, the visual inspector is missing with no
# credentials, and the setup page shows one recovery box linking to Model providers and
# the profile's page.
@sandboxed
@pytest.mark.parametrize("size", ["desktop"])
def test_a_role_that_reads_images_with_no_suitable_connection_says_what_would_help(glm, tmp_path, size):
    from tests.support.browser import Page

    _call(glm, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})
    for route in ("openai", "anthropic"):         # the journey's own stand-in keys: none reads images now
        _call(glm, "POST", f"/api/providers/{route}/disconnect", {})
    sid = _task(glm)
    tickets = Path(glm["state"].tickets_root)
    session = spec_session.load(tickets, sid)
    session.recommendation = {"stack": ["browser-validation", "browser-screenshots"]}
    spec_session.save(session, tickets)
    team = _call(glm, "GET", f"/api/setup?session={sid}")[1]["team"]
    gone = next(m for m in team["missing"] if m["profile"] == "visual-inspector")
    assert gone["recovery"]["state"] == "no_credentials"
    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, glm, f"/#setup/{sid}")
        page.js("await until(() => document.getElementById('vision-recovery'), 60000); return 1")
        recovery = page.js("""const b = document.getElementById('vision-recovery');
            return {state: b.dataset.state, links: [...b.querySelectorAll('a')].map(a => a.getAttribute('href'))}""")
        count = page.js("return document.querySelectorAll('#vision-recovery').length")
        missing = page.js("return [...document.querySelectorAll('#setup-missing a')].map(a => a.getAttribute('href'))")
        wide = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        _shot(page, f"glm-vision-recovery-{size}.png", target="recommendation")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert count == 1 and recovery["state"] == "no_credentials"
    assert any(h.startswith("#settings/models") for h in recovery["links"]), recovery
    assert "#agent-profiles/visual-inspector" in missing and wide[0] <= wide[1]


# The server's unresolved-call count for a conversation treats any costed model span (here a
# visual_inspector's) as covering its proxied call.
def test_the_conversation_s_unresolved_calls_count_any_costed_span(glm):
    import types as _types

    state = glm["state"]
    run = state.runs_root / "run-conv-1"
    run.mkdir(parents=True, exist_ok=True)
    (run / "proxy.jsonl").write_text(json.dumps({"status": 200}) + "\n")
    (run / "spans.jsonl").write_text(json.dumps({"role": "visual_inspector", "tokens_in": 1200, "cost_usd": 0.01}) + "\n")
    session = _types.SimpleNamespace(run_ids=["run-conv-1"])
    assert state._unresolved_calls(session) == 0, "the reader's costed span covers its call"
    (run / "spans.jsonl").write_text("")
    assert state._unresolved_calls(session) == 1


