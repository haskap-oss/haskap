# tests/subscriptions/test_kimi_signin_ui.py
# Purpose: Checks Continue with Kimi through the real page with real clicks at desktop
#   and phone widths, and each way a person meets the Kimi Code card's sign-in.
# Used by: pytest (scripts/run_tests.py collects it).
# The path is Settings, Model providers, the Kimi Code card; Kimi's page (the stand-in,
# tests/support/kimi_world.py) is approved from a second browser, as from another
# device, and the card then shows the account. Also covered: Cancel, a refusal on Kimi's
# page, an expired code, Disconnect, a CLI Haskap cannot use, and the membership key as
# a second way. Signing in sends the model nothing: the stand-in CLI sees no model call,
# and the models read Available (eligible under the sign-in), never "checked". The UI
# server and the stand-in Kimi Code CLI it starts are the product's; the Kimi account is
# the stand-in. HASKAP_TEST_SHOTS names a folder for screenshots of each step.

from __future__ import annotations

import pytest

from tests.support import settings_models, signin
from tests.support.browser import CHROME

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("kimi-signin-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# Saves a screenshot of the Kimi Code card when a shots folder is set.
def _shot(page, name):
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        # Kimi's page opened in a tab of its own; a tab in the background
        # draws nothing to capture.
        page.call("Page.bringToFront")
        page.js("document.getElementById('route-kimi-code')?.scrollIntoView({block: 'start'}); return 1")
        page.shot(SHOTS / name)


# Returns the Kimi Code card's visible text.
def _card(page) -> str:
    return page.js("return (document.getElementById('route-kimi-code') || {}).innerText || ''")


# Opens the signed-in page at the Kimi Code card in a browser of the given size and
# waits for Continue with Kimi.
# Returns: The Page.
def _open(journey, tmp_path, size, name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / name, width=w, height=h, extra_args=("--disable-popup-blocking",))
    signin.open_signed_in(page, journey, "/#settings/providers/kimi-code")
    page.js("await until(() => document.getElementById('kimi-connect'), 30000); return 1")
    return page


# Opens Kimi's stand-in page in another browser, as on another device, and clicks button
# (approve or deny).
# Returns: The code the page showed and its final message.
def _kimi_page(tmp_path, url: str, button: str):
    from tests.support.browser import Page

    other = Page(tmp_path / "other-device", width=390, height=844)
    try:
        other.goto(url)
        shown = other.js("return (await until(() => document.getElementById('code'), 15000)).textContent")
        other.click("#" + button)
        other.js("await until(() => document.getElementById('done'), 15000); return 1")
        return shown, other.js("return document.getElementById('done').textContent")
    finally:
        other.close()


# Checks the full sign-in at each size: the code and waiting state, approval from
# another device, the signed-in card with account, usage and model states, no model
# request, and no token or credential in the page.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_continue_with_kimi_signs_the_account_in_from_another_device(journey, kimi, tmp_path, size):
    from harness.subscription import kimi_server

    page = _open(journey, tmp_path, size)
    try:
        before = _card(page)
        # Opened at its address: its Connect pop-up, with the sign-in.
        assert page.js("return !!document.querySelector('.modal #route-kimi-code')") and "Continue with Kimi" in before
        assert "Use a membership key instead" in before
        _shot(page, f"kimi-{size}-1-not-connected.png")

        page.click("#kimi-connect")
        code = page.js("return (await until(() => document.getElementById('kimi-code'), 30000)).textContent")
        text = _card(page)
        assert "Kimi’s page opened in a new tab. It shows this code:" in text
        assert page.js("return document.getElementById('state-kimi-code').dataset.state") == "signing_in"
        assert "Waiting for you to approve on Kimi’s page." in text
        href = page.js("return document.getElementById('kimi-open').href")
        assert href.startswith(kimi.world.base + "/device?user_code=")
        assert page.js("return document.getElementById('kimi-connect').disabled") is True
        _shot(page, f"kimi-{size}-2-code.png")

        shown, done = _kimi_page(tmp_path, href, "approve")
        assert shown == code and done.startswith("Device authorized")
        page.js("await until(() => document.getElementById('who-kimi-code'), 30000); return 1")
        # Signed in: the pop-up closed and the row is open in Connected.
        assert page.js("return !document.querySelector('.modal') && !!document.querySelector('#provider-cards > #route-kimi-code')")
        text = _card(page)
        assert "moonwalker" in text and "Signed in" in text
        assert "Check model" not in text and "Not checked" not in text and "Disconnect" in text
        assert page.js("return !!document.getElementById('usage-refresh-kimi-code')"), "the usage Refresh"
        states = page.js("return [...document.querySelectorAll('#models-kimi-code li')].map(li => [li.querySelector('[data-part=model-state]').innerText, li.innerText])")
        assert states and {x[0] for x in states} <= {"Available", "Unavailable"} and any(x[0] == "Available" for x in states)
        assert kimi.world.chat_requests() == [], "signing in asks no model anything"
        assert "5-hour window: 42% used, 58% left" in text, "usage, read for the account at sign-in"
        _shot(page, f"kimi-{size}-3-signed-in.png")

        dom = page.js("return document.documentElement.outerHTML")
        assert kimi_server.token() not in dom
        for f in (kimi_server.cli_home() / "credentials").glob("*.json"):
            assert f.read_text()[20:60] not in dom
        assert page.errors == []
    finally:
        page.close()


# Checks that Cancel and a refusal on Kimi's page each leave the card Not connected with
# plain messages.
def test_cancel_and_a_refusal_on_kimis_page_connect_nothing(journey, kimi, tmp_path):
    page = _open(journey, tmp_path, "desktop")
    try:
        page.click("#kimi-connect")
        page.js("await until(() => document.getElementById('kimi-cancel'), 30000); return 1")
        page.click("#kimi-cancel")
        page.js("await until(() => document.getElementById('msg-kimi-code')?.textContent === 'Sign-in cancelled.', 15000); return 1")
        assert "Continue with Kimi" in _card(page) and not page.js("return !!document.getElementById('kimi-code')")

        page.click("#kimi-connect")
        href = page.js("return (await until(() => document.getElementById('kimi-open'), 30000)).href")
        _kimi_page(tmp_path, href, "deny")
        page.js("await until(() => (document.getElementById('msg-kimi-code')?.textContent || '').includes('not approved'), 30000); return 1")
        text = _card(page)
        assert "Kimi says the sign-in was not approved. Nothing was connected." in text
        assert page.js("return !!document.querySelector('.modal #route-kimi-code')"), "still to connect"
        assert page.js("return document.getElementById('kimi-connect').disabled") is False
        _shot(page, "kimi-desktop-4-denied.png")
    finally:
        page.close()


# Checks that a code that expires before approval says to start again.
def test_an_expired_code_says_to_start_again(journey, kimi, tmp_path):
    kimi.world.expires_in = 2
    page = _open(journey, tmp_path, "phone")
    try:
        page.click("#kimi-connect")
        page.js("await until(() => (document.getElementById('msg-kimi-code')?.textContent || '').includes('expired'), 40000); return 1")
        assert "The code expired before it was approved. Start again." in _card(page)
        _shot(page, "kimi-phone-5-expired.png")
    finally:
        page.close()


# Checks that Disconnect asks for confirmation, names Kimi's Device Management, and then
# disconnects.
def test_disconnect_asks_first_and_names_kimis_device_management(journey, kimi, tmp_path):
    kimi.sign_in()
    page = _open_signed(journey, tmp_path)
    try:
        page.click("#kimi-disconnect")
        sheet = page.js("""const d = await until(() => document.querySelector('[role=dialog]'), 15000);
            return {text: d.innerText, confirm: !!d.querySelector('#kimi-disconnect-yes')}""")
        assert sheet["confirm"] and "Device Management" in sheet["text"], sheet
        _shot(page, "kimi-desktop-6-disconnect.png")
        page.click("#kimi-disconnect-yes")
        page.js("await until(() => (document.getElementById('msg-kimi-code')?.textContent || '').startsWith('Disconnected.'), 30000); return 1")
        # It moved to Connect another, said on its line; its pop-up offers the sign-in again.
        assert page.js("return !!document.querySelector('#connect-row-kimi-code #msg-kimi-code')")
        settings_models.show(page, "kimi-code")
        assert "Continue with Kimi" in _card(page)
    finally:
        page.close()


# Opens the page at the Kimi Code card for an account already signed in and waits for
# Disconnect.
# Returns: The Page.
def _open_signed(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900, extra_args=("--disable-popup-blocking",))
    signin.open_signed_in(page, journey, "/#settings/providers/kimi-code")
    page.js("await until(() => document.getElementById('kimi-disconnect'), 30000); return 1")
    return page


# Checks that a CLI whose schema differs from the pinned version's (the stand-in's
# schema-drift switch) is reported on the card with the install command and a Help link,
# and shows no code.
def test_a_cli_haskap_cannot_use_is_said_on_the_card_with_help(journey, kimi, tmp_path):
    (kimi.switches / "schema-drift").write_text("1")
    page = _open(journey, tmp_path, "desktop")
    try:
        page.click("#kimi-connect")
        msg = page.js("await until(() => (document.getElementById('msg-kimi-code')?.textContent || '').includes('setup.sh install kimi-code'), 30000);"
                      " return document.getElementById('msg-kimi-code').innerText")
        assert msg.startswith("Haskap needs Kimi Code CLI 2.1.1. Run ./setup.sh install kimi-code on this computer.")
        assert page.js("return !!document.querySelector('#msg-kimi-code a')"), "a link to Help"
        assert not page.js("return !!document.getElementById('kimi-code')")
    finally:
        page.close()


# Checks that a saved membership key stays usable beside the sign-in, collapsed once
# signed in, with a note that model calls use the sign-in, and that the key is kept.
def test_the_membership_key_stays_a_second_way(journey, kimi, tmp_path):
    from harness.runtime import provider_keys

    provider_keys.save("kimi-code", "sk-kimi-code-standin-key-000000001")
    page = _open(journey, tmp_path, "desktop")
    try:
        text = _card(page)
        assert "Membership key" in text and "Continue with Kimi" in text
        assert page.js("return !document.getElementById('kimi-key-body').hidden") is True
        kimi.sign_in()
        page.js("window.__beforeReload = true; location.reload(); return 1")
        page.js("await until(() => !window.__beforeReload && document.getElementById('who-kimi-code') "
                "&& document.getElementById('kimi-key-body'), 30000); return 1")
        text = _card(page)
        assert page.js("return !document.getElementById('kimi-key-body').hidden") is False
        assert page.js("return document.getElementById('kimi-key-toggle').getAttribute('aria-expanded')") == "false"
        page.click("#kimi-key-toggle")
        assert "Model calls use the Kimi sign-in while it is connected." in _card(page)
        assert provider_keys.effective_key("kimi-code")[0], "the key is kept"
    finally:
        page.close()


# Checks that after sign-in the card shows Available and each model Available or
# Unavailable, never "not checked", and that no model call was made.
def test_a_signed_in_account_is_connected_with_its_models_available_and_nothing_was_asked(journey, kimi, tmp_path):
    kimi.sign_in()
    page = _open_signed(journey, tmp_path)
    try:
        page.js("await until(() => document.getElementById('state-kimi-code')?.textContent === 'Available', 30000); return 1")
        text = _card(page)
        names = page.js("return [...document.querySelectorAll('#models-kimi-code li')].map(li => li.querySelector('[data-part=model-state]').innerText)")
        assert names and set(names) <= {"Available", "Unavailable"} and "Available" in names
        for gone in ("Check model", "Not checked", "not checked yet", "Ready for"):
            assert gone not in text, gone
        _shot(page, "kimi-desktop-7-connected.png")
    finally:
        page.close()
    assert kimi.world.chat_requests() == []
