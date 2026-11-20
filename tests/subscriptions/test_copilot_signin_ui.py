# tests/subscriptions/test_copilot_signin_ui.py
# Purpose: Checks Sign in with GitHub on the GitHub Copilot card through the real page with real
#   clicks, at desktop and phone widths: "Open github.com/login/device and enter CODE" (the stand-in
#   names its loopback page), the code entered on GitHub (the stand-in's switch), then the card
#   with the account, the plan as GitHub reports it and the models from the client; and Cancel.
# Used by: pytest (scripts/run_tests.py collects it).
# The UI server and the stand-in GitHub Copilot CLI it starts are the product's own code; the
# GitHub account is the stand-in's (tests/support/copilot_standin.py). The page never holds the
# credential the CLI keeps.

from __future__ import annotations

import pytest

from tests.support import signin
from tests.support.browser import CHROME

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


def _card(page) -> str:
    return page.js("return (document.getElementById('route-copilot') || {}).innerText || ''")


def _open(journey, tmp_path, size):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    signin.open_signed_in(page, journey, "/#settings/providers/copilot")
    page.js("await until(() => document.getElementById('copilot-connect'), 30000); return 1")
    return page


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_sign_in_with_github_shows_the_page_and_code_then_the_account(journey, copilot, tmp_path,
                                                                     size):
    page = _open(journey, tmp_path, size)
    try:
        # Opened at its address: its Connect pop-up, with the sign-in.
        assert page.js("return !!document.querySelector(\x27.modal #route-copilot\x27)") and "Sign in with GitHub" in _card(page)
        page.click("#copilot-connect")
        code = page.js("return (await until(() => document.getElementById('copilot-code'), 30000)).textContent")
        assert code == "WXYZ-1234"
        said = page.js("return document.getElementById('copilot-instruction').innerText")
        assert said == "Open 127.0.0.1:9/login/device and enter this code:"
        assert page.js("return document.getElementById('copilot-open').href") == \
            "http://127.0.0.1:9/login/device"
        assert page.js("return document.getElementById('state-copilot').dataset.state") == "signing_in"
        copilot.switch("approve")
        page.js("await until(() => document.getElementById('who-copilot'), 30000); return 1")
        # Signed in: the pop-up closed and the row is open in Connected.
        assert page.js("return !document.querySelector(\x27.modal\x27) && !!document.querySelector(\x27#provider-cards > #route-copilot\x27)")
        text = _card(page)
        assert "Signed in as octocat" in text and "Disconnect" in text
        # The plan in GitHub's own words (the card writes its first letter large).
        assert "Plan: Individual (monthly_subscriber_quota) (as GitHub reports it" in text, text
        assert "Premium requests" in text and "25% used" in text, text
        assert "Claude Sonnet 4.5" in text and "GPT-5.1" in text
        dom = page.js("return document.documentElement.outerHTML")
        assert "gho_" not in dom
        assert page.errors == []
    finally:
        page.close()


def test_cancel_connects_nothing(journey, copilot, tmp_path):
    page = _open(journey, tmp_path, "desktop")
    try:
        page.click("#copilot-connect")
        page.js("await until(() => document.getElementById('copilot-cancel'), 30000); return 1")
        page.click("#copilot-cancel")
        page.js("await until(() => document.getElementById('msg-copilot')?.textContent === 'Sign-in cancelled.', 15000); return 1")
        assert "Sign in with GitHub" in _card(page) and page.js("return !!document.querySelector(\x27.modal #route-copilot\x27)")
        assert not page.js("return !!document.getElementById('copilot-code')")
        assert page.errors == []
    finally:
        page.close()
