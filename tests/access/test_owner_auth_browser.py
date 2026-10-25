# tests/access/test_owner_auth_browser.py
# Purpose: Checks the owner's setup and sign-in as a person sees them, in a real
#   browser at desktop (1440x900) and phone (390x844) widths, by keyboard and by
#   touch.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Covered: ./setup.sh's link; the first run's three fields (Gmail address, Haskap
# password, Gmail app password: a refused app password first, beside its field,
# then the right one); the emailed code with its spam-folder hint and a
# rate-limited Resend; the app; signing out and in again; a phone repairing a
# revoked app password at sign-in; a phone through the HTTPS gateway; changing
# the password and address; and the recovery link's form. The real page and server run with the Gmail-like SMTP
# stand-in as the mail service; codes are read from what it received, and the
# server's state is checked after each step. HASKAP_TEST_SHOTS names a folder for
# screenshots of each screen.

from __future__ import annotations

import json
import time

import pytest

from harness.access import login, owner, passwords
from harness.access import web as access_web
from tests.support import owner_auth_world, signin
from tests.support.owner_auth_world import APP_PASSWORD, EMAIL, GMAIL, PASSWORD, REMOTE
from tests.support.shots import shots_folder

SHOTS = shots_folder("owner-auth-browser")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HINT = "If the code hasn’t arrived, check your spam folder."
pytestmark = pytest.mark.browser

auth = owner_auth_world.auth
gmail = owner_auth_world.gmail


# Skips the test when no headless Chrome is available.
def _chrome():
    from tests.support.browser import CHROME

    if CHROME is None:
        pytest.skip("no headless Chrome here")


# Saves a screenshot of the page at `size`, or at both sizes when none is given
# (then returns to desktop size). Does nothing without a screenshot folder.
def _shot(page, name: str, size: str = "") -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for s in [size] if size else list(SIZES):
        if not size:
            page.size(*SIZES[s])
        time.sleep(0.4)
        page.shot(SHOTS / f"auth-{name}-{s}.png")
    if not size:
        page.size(*SIZES["desktop"])


# Polls a JavaScript condition on the page until it is true.
# Errors: AssertionError after `timeout` seconds, with the start of the visible
# text.
def _until(page, condition: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if page.js(f"try {{ return !!({condition}); }} catch (e) {{ return false; }}"):
                return
        except AssertionError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {condition}; on screen: "
                         + str(page.js("return document.body ? document.body.innerText.slice(0, 900) : ''")))


# Returns the innerText of the first element matching `selector`, or "".
def _text(page, selector: str = ".locked") -> str:
    return page.js(f"const e = document.querySelector({json.dumps(selector)}); "
                   "return e ? e.innerText : ''")


# Returns the id of the focused element, or "".
def _focus(page) -> str:
    return page.js("return document.activeElement ? document.activeElement.id : ''")


# Fixture (per test): shortens the resend wait to 3 seconds.
@pytest.fixture
def fast_resend(monkeypatch):
    # A person waits 30 seconds; the test waits 3 (the same rule, shorter).
    monkeypatch.setattr(login, "RESEND_SECONDS", 3)


# Checks the desktop journey by keyboard: the locked page names ./setup.sh; the
# link shows three fields; a refused app password is marked on its field with
# nothing granted and the valid fields kept; a wrong then right code enrolls; sign
# out ends the session; sign-in by password and code, with a resend, works again.
def test_gmail_setup_by_keyboard_a_refused_app_password_the_code_and_sign_in_again(
        gmail, tmp_path, fast_resend):
    from tests.support.browser import Page

    _chrome()
    w = gmail
    desk = Page(tmp_path / "desk", *SIZES["desktop"])
    try:
        # 1. No owner and no link: what to run, nothing else.
        desk.goto(w.base + "/")
        _until(desk, "document.getElementById('signin-setup')")
        assert "./setup.sh" in _text(desk)
        assert desk.js("return document.querySelector('.app').inert") is True

        # 2. The link ./setup.sh opens: three fields, no mail service to choose.
        desk.goto(f"{w.base}/#setup={w.grant()}")
        _until(desk, "document.getElementById('wz-email')")
        _until(desk, "document.activeElement && document.activeElement.id === 'wz-email'")
        assert desk.js("return [...document.querySelectorAll('#wz-form input')].map(i => i.id)") == [
            "wz-email", "wz-password", "wz-app-password"]
        assert desk.js("return document.querySelectorAll('#setup-wizard select').length") == 0
        assert desk.js("return document.getElementById('wz-app-password-link').href") == \
            "https://myaccount.google.com/apppasswords"
        _shot(desk, "setup-empty")
        # By keyboard: address, password, its Show/Hide, the app password.
        desk.type(GMAIL)
        desk.press("Tab")
        assert _focus(desk) == "wz-password"
        desk.type(PASSWORD)
        desk.press("Tab")
        assert _focus(desk) == "wz-password-show"
        desk.press("Enter")                            # Show
        assert desk.js("return document.getElementById('wz-password').type") == "text"
        desk.press("Enter")                            # Hide again
        assert desk.js("return document.getElementById('wz-password').type") == "password"
        desk.press("Tab")
        assert _focus(desk) == "wz-app-password"
        desk.type("wxyz wxyz wxyz wxyz")               # one Gmail will refuse
        assert desk.js("return document.getElementById('wz-app-password').type") == "password"
        _shot(desk, "setup-filled")
        desk.press("Enter")
        _until(desk, "document.getElementById('wz-app-password-error')")
        # Refused beside its field; nothing granted; the valid fields kept.
        assert owner.load() is None and access_web.authorize("") is None
        assert desk.js("return document.getElementById('wz-email').value") == GMAIL
        assert desk.js("return document.getElementById('wz-password').value") == PASSWORD
        assert desk.js("return document.getElementById('wz-app-password').value") == ""
        assert desk.js("return document.getElementById('wz-app-password').getAttribute('aria-invalid')") == "true"
        assert _focus(desk) == "wz-app-password"
        _shot(desk, "setup-app-password-error")
        desk.type(APP_PASSWORD)
        desk.press("Enter")
        _until(desk, "document.getElementById('wz-code')")
        text = _text(desk)
        assert "h***t@gmail.com" in text and HINT in text
        assert desk.js("return document.getElementById('wz-code-hint').textContent") == HINT
        assert desk.js("return document.getElementById('wz-code-resend').disabled") is True
        assert desk.js("return [...document.querySelectorAll('#setup-wizard input')].length") == 1
        _shot(desk, "setup-code")
        # A wrong code first, then the right one, by keyboard (Enter verifies).
        right = w.smtp.code_for(GMAIL)
        desk.type("000000" if right != "000000" else "111111")
        desk.press("Enter")
        _until(desk, "document.querySelector('#setup-wizard .wz-note.err')")
        assert owner.load() is None
        desk.js("document.getElementById('wz-code').select(); return 1")
        desk.type(right)
        desk.press("Enter")
        _until(desk, "!document.querySelector('.locked') && localStorage.getItem('haskap_session')"
                     " && document.querySelector('#thread [data-part=greeting]')")
        me = owner.load()
        assert me.email == GMAIL and passwords.verify(PASSWORD, me.password_hash)
        _until(desk, "document.getElementById('setup-ready')")
        desk.click("#setup-ready button.ghost")
        _until(desk, "!document.getElementById('setup-ready')")

        # 3. Sign out, then sign in again: email, Haskap password, the code.
        desk.goto(w.base + "/#settings/access")
        _until(desk, "document.getElementById('access-account')")
        sid = desk.js("return localStorage.getItem('haskap_session')")
        desk.click("#access-sign-out")
        _until(desk, "document.getElementById('signin-email')")
        assert access_web.authorize(sid) is None
        _until(desk, "document.activeElement && document.activeElement.id === 'signin-email'")
        assert desk.js("return [...document.querySelectorAll('#signin-sheet input')].map(i => i.id)") == [
            "signin-email", "signin-password"]
        _shot(desk, "sign-in")
        desk.type(GMAIL)
        desk.press("Tab")
        desk.type("not the password")
        desk.press("Enter")
        _until(desk, "document.querySelector('#signin-sheet .wz-note.err')")
        assert _focus(desk) == "signin-password"
        desk.type(PASSWORD)
        before = len(w.smtp.to(GMAIL))
        desk.press("Enter")
        _until(desk, "document.getElementById('signin-code')")
        assert len(w.smtp.to(GMAIL)) == before + 1
        assert HINT in _text(desk) and "h***t@gmail.com" in _text(desk)
        # Only the code, Sign in, Resend and Start again.
        assert desk.js("return [...document.querySelectorAll('#signin-code-sheet input')].length") == 1
        assert sorted(desk.js("return [...document.querySelectorAll('#signin-code-sheet button')].map(b => b.id)")) == [
            "signin-code-resend", "signin-code-restart", "signin-code-verify"]
        assert access_web.authorize(desk.js("return localStorage.getItem('haskap_session')") or "") is None
        _shot(desk, "sign-in-code")
        old = w.smtp.code_for(GMAIL)
        _until(desk, "!document.getElementById('signin-code-resend').disabled", timeout=10)
        desk.click("#signin-code-resend")
        _until(desk, "document.querySelector('#signin-code-sheet [role=status]').textContent.length > 0")
        assert len(w.smtp.to(GMAIL)) == before + 2
        new = w.smtp.code_for(GMAIL)
        desk.click("#signin-code")
        if old != new:
            desk.type(old)
            desk.press("Enter")
            _until(desk, "document.querySelector('#signin-code-sheet .wz-note.err')")
            desk.js("document.getElementById('signin-code').select(); return 1")
        desk.type(new)
        desk.press("Enter")
        _until(desk, "!document.querySelector('.locked') && localStorage.getItem('haskap_session')"
                     " && document.querySelector('#thread [data-part=greeting]')")
        assert access_web.authorize(desk.js("return localStorage.getItem('haskap_session')"))
        _shot(desk, "signed-in")
        assert not desk.errors, desk.errors
    finally:
        desk.close()


# Checks by touch at phone width that Gmail setup fits the screen and enrolls, and
# that after the app password is revoked the sign-in asks for a new one after the
# password, before any code, and saves it once the code is entered.
def test_a_phone_sets_up_with_gmail_and_repairs_a_revoked_app_password(gmail, tmp_path):
    from tests.support.browser import Page

    _chrome()
    w = gmail
    phone = Page(tmp_path / "phone", *SIZES["phone"])
    try:
        phone.goto(f"{w.base}/#setup={w.grant()}")
        _until(phone, "document.getElementById('wz-email')")
        assert phone.js("return document.documentElement.scrollWidth <= innerWidth + 1") is True
        phone.click("#wz-email")
        phone.type(GMAIL)
        phone.click("#wz-password")
        phone.type(PASSWORD)
        phone.click("#wz-app-password")
        phone.type(APP_PASSWORD)
        phone.click("#wz-send")
        _until(phone, "document.getElementById('wz-code')")
        assert phone.js("return document.documentElement.scrollWidth <= innerWidth + 1") is True
        phone.click("#wz-code")
        phone.type(w.smtp.code_for(GMAIL))
        phone.click("#wz-code-verify")
        _until(phone, "!document.querySelector('.locked') && localStorage.getItem('haskap_session')")
        assert owner.load().email == GMAIL
        # Revoked at Google; a new one made.
        w.smtp.password = "qrstqrstqrstqrst"
        phone.js("localStorage.removeItem('haskap_session'); return 1")
        phone.goto(w.base + "/")
        _until(phone, "document.getElementById('signin-email')")
        phone.click("#signin-email")
        phone.type(GMAIL)
        phone.click("#signin-password")
        phone.type(PASSWORD)
        phone.click("#signin-continue")
        _until(phone, "document.getElementById('signin-app-password')")
        assert phone.js("return document.getElementById('signin-app-password').type") == "password"
        assert phone.js("return document.documentElement.scrollWidth <= innerWidth + 1") is True
        _shot(phone, "sign-in-repair", "phone")
        phone.click("#signin-app-password")
        phone.type("qrst qrst qrst qrst")
        phone.click("#signin-repair-send")
        _until(phone, "document.getElementById('signin-code')")
        phone.click("#signin-code")
        phone.type(w.smtp.code_for(GMAIL))
        phone.click("#signin-code-verify")
        _until(phone, "!document.querySelector('.locked') && localStorage.getItem('haskap_session')")
        from harness.access import config

        assert config.smtp_password() == "qrstqrstqrstqrst"
        assert not phone.errors, phone.errors
    finally:
        phone.close()


# Checks that a phone through the HTTPS gateway signs in by password and code, the
# page fits its width, and a setup link opened through the gateway is refused.
def test_a_phone_through_the_gateway_signs_in_the_same_way(auth, tmp_path):
    from tests.support.browser import Page

    _chrome()
    w = auth
    w.enroll()
    gateway = signin.Gateway(w.port, REMOTE)
    phone = Page(tmp_path / "phone", *SIZES["phone"])
    try:
        phone.goto(gateway.base + "/")
        _until(phone, "document.getElementById('signin-email')")
        _shot(phone, "gateway-sign-in", "phone")
        phone.click("#signin-email")
        phone.type(EMAIL)
        phone.click("#signin-password")
        phone.type(PASSWORD)
        phone.click("#signin-continue")
        _until(phone, "document.getElementById('signin-code')")
        assert HINT in _text(phone)
        # The hint and the buttons fit the phone's width.
        assert phone.js("return document.documentElement.scrollWidth <= innerWidth + 1") is True
        _shot(phone, "gateway-code", "phone")
        phone.click("#signin-code")
        phone.type(w.smtp.code_for(EMAIL))
        phone.click("#signin-code-verify")
        _until(phone, "!document.querySelector('.locked') && localStorage.getItem('haskap_session')")
        assert access_web.authorize(phone.js("return localStorage.getItem('haskap_session')"))
        assert gateway.forwarded > 0
        # A setup link opened through the gateway is refused.
        phone.goto(f"{gateway.base}/#setup=anything")
        _until(phone, "document.getElementById('setup-closed')")
        assert not phone.errors, phone.errors
    finally:
        phone.close()
        gateway.close()


# Checks the Access page: a password change needs the current password and takes
# effect only after the code, and an address change needs a code from each
# address.
def test_changing_the_password_and_the_address_from_access(auth, tmp_path):
    from tests.support.browser import Page

    _chrome()
    w = auth
    sid = w.enroll()
    new_password = "another long passphrase 31"
    page = Page(tmp_path / "acct", *SIZES["desktop"])
    try:
        signin.open_signed_in(page, w.base, "/#settings/access", session=sid)
        _until(page, "document.getElementById('access-password')")
        page.click("#access-password")
        _until(page, "document.activeElement && document.activeElement.id === 'access-current'")
        page.type(PASSWORD)
        page.press("Tab")
        page.type(new_password)
        page.press("Tab")
        page.type(new_password)
        page.press("Enter")
        _until(page, "document.getElementById('access-code')")
        assert HINT in _text(page, "#access-account")
        assert passwords.verify(PASSWORD, owner.load().password_hash)       # not changed yet
        _shot(page, "access-password-code", "desktop")
        page.type(w.smtp.code_for(EMAIL))
        page.press("Enter")
        _until(page, "document.getElementById('access-email') && !document.getElementById('access-code')")
        assert passwords.verify(new_password, owner.load().password_hash)
        # A new address: one code from each address, both needed.
        page.size(*SIZES["phone"])
        page.click("#access-email")
        _until(page, "document.getElementById('access-new-email')")
        page.click("#access-current")
        page.type(new_password)
        page.click("#access-new-email")
        page.type("owner@new.example")
        page.click("#access-send")
        _until(page, "document.getElementById('access-code-new')")
        text = _text(page, "#access-account")
        assert "o***r@example.org" in text and "o***r@new.example" in text and HINT in text
        _shot(page, "access-email-codes", "phone")
        page.click("#access-code")
        page.type(w.smtp.code_for(EMAIL))
        page.click("#access-code-new")
        page.type(w.smtp.code_for("owner@new.example"))
        page.click("#access-code-verify")
        _until(page, "document.getElementById('access-account')"
                     " && document.getElementById('access-account').innerText.includes('owner@new.example')")
        assert owner.load().email == "owner@new.example"
        assert not page.errors, page.errors
    finally:
        page.close()


# Checks the recovery link's form (./setup.sh recover-owner): its only fields are the new
# address, folded, and the new password; a refused new address is marked on its field with
# what was typed kept and no code sent; the code then goes to the new address, and entering
# it sets the password and the address.
def test_the_recovery_form_keeps_a_refused_new_address_and_sends_the_code_there(auth, tmp_path):
    from tests.support.browser import Page

    _chrome()
    w = auth
    w.enroll()
    moved, new_password = "owner@moved.example", "a recovered passphrase 47"
    page = Page(tmp_path / "recover", *SIZES["desktop"])
    try:
        page.goto(f"{w.base}/#setup={w.grant(recover=True)}")
        _until(page, "document.getElementById('wz-new-email')")
        assert page.js("return [...document.querySelectorAll('#wz-form input')].map(i => i.id)") == [
            "wz-new-email", "wz-password"]
        assert page.js("return document.getElementById('wz-new-email').closest('details').open") is False
        page.click("#wz-form details > summary")
        page.click("#wz-new-email")
        page.type("not-an-address")
        page.click("#wz-password")
        page.type(new_password)
        page.click("#wz-send")
        _until(page, "document.querySelector('#setup-wizard .wz-note.err')")
        _until(page, "document.activeElement && document.activeElement.id === 'wz-new-email'")
        assert page.js("return document.getElementById('wz-new-email').value") == "not-an-address"
        assert page.js("return document.getElementById('wz-new-email').closest('details').open") is True
        assert not w.smtp.to(moved) and owner.load().email == EMAIL
        page.js("document.getElementById('wz-new-email').select(); return 1")
        page.type(moved)
        page.click("#wz-password")
        page.type(new_password)
        page.click("#wz-send")
        _until(page, "document.getElementById('wz-code')")
        page.type(w.smtp.code_for(moved))
        page.press("Enter")
        _until(page, "!document.querySelector('.locked') && localStorage.getItem('haskap_session')")
        me = owner.load()
        assert me.email == moved and passwords.verify(new_password, me.password_hash)
        assert not page.errors, page.errors
    finally:
        page.close()
