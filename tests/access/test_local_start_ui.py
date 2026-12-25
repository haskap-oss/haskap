# tests/access/test_local_start_ui.py
# Purpose: Checks Haskap without sign-in as a person sees it, in a real browser at desktop and phone
#   width, light, dark and right to left: the setup link's Start on this computer opens the app with
#   no account; Settings, Access & devices says another device cannot open Haskap yet; a browser that is
#   not signed in is told how to get a link, and a new link opens it at once; Add sign-in takes the
#   Gmail address, a password, the app password and the emailed code, and from then on the page asks
#   for them.
# Used by: pytest browser runs. HASKAP_TEST_SHOTS names a directory for screenshots ("local-start").

from __future__ import annotations

import pytest

from harness.access import owner
from harness.runtime import remote_access
from tests.access.test_owner_auth_browser import SIZES, _chrome, _text, _until
from tests.support import owner_auth_world
from tests.support.owner_auth_world import APP_PASSWORD, GMAIL, PASSWORD
from tests.support.shots import shots_folder

SHOTS = shots_folder("local-start")
pytestmark = pytest.mark.browser

gmail = owner_auth_world.gmail
IN = "!document.querySelector('.locked') && localStorage.getItem('haskap_session') && document.querySelector('#thread [data-part=greeting]')"


# Checks that nothing on the page is wider than it, right to left too, and saves screenshots.
def _look(page, name: str, size: str) -> None:
    for d in ("ltr", "rtl"):
        page.js(f"document.documentElement.dir = '{d}'; return 1")
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1"), (name, d)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"{name}-{d}-{size}.png")
    page.js("document.documentElement.dir = 'ltr'; return 1")


@pytest.mark.parametrize("size", list(SIZES))
def test_a_person_starts_without_an_account_and_adds_sign_in_later(gmail, tmp_path, size, monkeypatch):
    from tests.support.browser import Page

    _chrome()
    remote_access.disable()
    # (As people have it: another device cannot open Haskap yet, and nothing tells them to set it up.)
    monkeypatch.delenv(remote_access.TRY_ENV)
    w = gmail
    page, other = Page(tmp_path / "one", *SIZES[size]), Page(tmp_path / "two", *SIZES[size])
    try:
        # 1. The link: one press starts it.
        page.goto(f"{w.base}/#setup={w.grant()}")
        _until(page, "document.activeElement && document.activeElement.id === 'wz-start'")
        assert "no account, email or password is needed" in _text(page) and "another device" not in _text(page)
        assert page.js("return document.querySelectorAll('#setup-wizard input').length") == 0
        _look(page, "start", size)
        # Sign-in first is there too, and goes back.
        page.click("#wz-sign-in")
        _until(page, "document.getElementById('wz-app-password')")
        page.click("#wz-back")
        page.click("#wz-start")
        _until(page, IN)
        assert owner.load().local
        _until(page, "document.getElementById('setup-ready')")
        assert "It opens only on this computer." in _text(page, "#setup-ready")
        _look(page, "ready", size)
        page.click("#setup-ready button.ghost")

        # 2. A browser with no session: how to get a link; a new link opens it at once.
        other.goto(w.base + "/")
        _until(other, "document.getElementById('signin-link')")
        assert "./setup.sh" in _text(other) and "another device" not in _text(other)
        _look(other, "link-needed", size)
        other.goto("about:blank")
        other.goto(f"{w.base}/#setup={w.grant()}")
        _until(other, IN)

        # 3. Settings: no other device until sign-in is added.
        page.goto(w.base + "/#settings/access")
        _until(page, "document.getElementById('access-add')")
        main = page.js("return document.querySelector('main').innerText")
        assert "Not ready yet: opening Haskap from another device" in main and "Tailscale" not in main, main
        assert page.js("return document.getElementById('access-turn').disabled") is True
        page.click("#access-add")
        _until(page, "document.activeElement && document.activeElement.id === 'access-add-email'")
        page.type(GMAIL)
        page.click("#access-add-password")
        page.type("short")
        page.click("#access-add-app")
        page.type(APP_PASSWORD)
        page.click("#access-add-send")
        _until(page, "document.getElementById('access-add-password-error')")
        _look(page, "add-refused", size)
        page.js("document.getElementById('access-add-password').value = ''; return 1")
        page.click("#access-add-password")
        page.type(PASSWORD)
        page.press("Enter")
        _until(page, "document.getElementById('access-code')")
        page.click("#access-code")
        page.type(w.smtp.code_for(GMAIL))
        page.press("Enter")
        _until(page, "!document.getElementById('access-add') && document.getElementById('access-account')")
        assert owner.load().email == GMAIL and not owner.load().local
        _look(page, "added", size)

        # 4. This browser stays in; the other one signs in from now on.
        assert page.js("return (await api('/api/access')).owner.local") is False
        other.goto(w.base + "/?again")
        _until(other, "document.getElementById('signin-email')")
        assert not page.errors, page.errors
    finally:
        page.close()
        other.close()
