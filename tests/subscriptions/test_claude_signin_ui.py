# tests/subscriptions/test_claude_signin_ui.py
# Purpose: Checks Sign in with Claude through the real page with real clicks at desktop
#   and phone widths, and each way a person meets the Claude Code card's sign-in.
# Used by: pytest (scripts/run_tests.py collects it).
# The path is Settings, Models, Claude's line in Connect another and its Connect pop-up
# (Connected / Connect another, cf143f62); Anthropic's page (the stand-in's) approved from a
# second browser, as from another device; the code pasted; Claude then a row in Connected
# showing the account; Help; Sign out, after which Claude is a line in Connect another again.
# Also covered: Cancel, an expired sign-in, a refused code, a sign-in Claude ended,
# usage credits and another sign-in method. The UI server and the pinned Claude Code it
# starts are the product's; Anthropic is the stand-in (tests/support/claude_standin.py).
# HASKAP_TEST_SHOTS names a folder for screenshots of each step.

from __future__ import annotations

import json
import time
import urllib.parse

import pytest

from harness.subscription import claude_code as cc
from harness.subscription import claude_signin as si
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.claude_fixture import needs_claude

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.toolchain, needs_claude(),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("claude-signin-ui")
SIZES = {"desktop": (1280, 900), "mobile": (390, 844)}
CARD = "document.getElementById('route-claude-code')"


# Saves a screenshot of target, with the window grown to fit it (at most 2400 px tall),
# when a shots folder is set.
def _shot(page, name, size="desktop", target="route-claude-code"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    w, h = SIZES[size]
    page.call("Page.bringToFront")
    tall = page.js(f"const e = document.getElementById('{target}'); e.scrollIntoView({{block: 'start'}});"
                   " return Math.ceil(e.getBoundingClientRect().height) + 140")
    page.size(w, max(h, min(int(tall), 2400)))
    page.js(f"document.getElementById('{target}').scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)
    page.size(w, h)


# Returns the Claude Code route's visible text, waiting until the card is drawn.
def _card(page) -> str:
    # The card is redrawn after a reload or an action: wait for it to be there.
    return page.js(f"await until(() => {CARD}, 15000); return ({CARD} || {{}}).innerText || ''")


# Whether Claude is not connected as the page shows it: a line in Connect another, and no row in
# Connected (a Connect pop-up does not say "Not connected": it goes without saying there).
def _not_connected(page) -> bool:
    return page.js("return !!document.getElementById('connect-row-claude-code')"
                   " && !document.querySelector('#provider-cards #route-claude-code')")


# Returns the open Connect pop-up's title and its whole text, waiting for it.
def _pop(page) -> dict:
    return page.js("const s = await until(() => document.querySelector('.modal [data-part=connect-pop]'), 15000);"
                   " return {title: s.querySelector('h3').innerText, text: s.innerText}")


# Returns the visible text of the element with id_, or "".
def _text(page, id_: str) -> str:
    return page.js(f"return (document.getElementById({json.dumps(id_)}) || {{}}).innerText || ''")


# Asserts nothing on the page or card is wider than the window.
def _fits(page) -> None:
    m = page.js(f"""const c = {CARD};
        return {{doc: document.documentElement.scrollWidth, win: innerWidth,
                 card: c ? c.scrollWidth - c.clientWidth : 0,
                 wide: [...(c ? c.querySelectorAll('*') : [])].filter(e => e.getBoundingClientRect().right > innerWidth + 1)
                        .map(e => e.id || e.tagName).slice(0, 5)}}""")
    assert m["doc"] <= m["win"] and m["card"] <= 0 and not m["wide"], m


# Opens the signed-in page at Claude in Settings, Models (its Connect pop-up when not connected,
# else its row in Connected, opened) in a browser of the given size and waits for the element wait.
# Returns: The Page.
def _open(journey, tmp_path, size, name="chrome", wait="claude-connect"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / name, width=w, height=h)
    signin.open_signed_in(page, journey, "/#settings/providers/claude-code")
    page.js(f"await until(() => document.getElementById('{wait}'), 30000); return 1")
    return page


# Opens Anthropic's stand-in page in another browser, as on another device, and
# approves.
# Returns: The code the page shows.
def _anthropics_page(tmp_path, url: str) -> str:
    from tests.support.browser import Page

    other = Page(tmp_path / "other-device", width=390, height=844)
    try:
        other.goto(url)
        other.js("await until(() => document.getElementById('approve'), 15000); return 1")
        other.click("#approve")
        return other.js("return (await until(() => document.getElementById('claude-code'), 15000)).textContent")
    finally:
        other.close()


# Pastes code into the card's field and submits it.
def _paste(page, code: str) -> None:
    page.click("#claude-code")
    page.type(code)
    page.click("#claude-submit")


# Waits until the card's message contains text.
def _msg(page, text: str, timeout: int = 30000) -> None:
    page.js(f"await until(() => (document.getElementById('msg-claude-code')?.textContent || '').includes({text!r}), {timeout});"
            " return 1")


# Checks at each size the Connect pop-up, the sign-in link and waiting state, the signed-in row
# with account, plan and usage link and no code or token in the page, Claude's Help section, and
# Sign out after confirmation.
@pytest.mark.parametrize("size", ["desktop", "mobile"])
def test_sign_in_with_claude_through_the_card_then_help_and_sign_out(claude, journey, tmp_path, size):
    world = claude.world
    page = _open(journey, tmp_path, size)
    try:
        pop = _pop(page)
        before = pop["text"]
        assert pop["title"] == "Connect Claude" and _not_connected(page)
        assert "Claude · subscription" in _text(page, "connect-row-claude-code")
        # What the plan can charge is always shown; the rest is behind Learn more.
        assert "Sign in with Claude" in before and "usage credits" in before
        assert "Check model" not in before and "Not checked" not in before
        assert "terminal" not in before.lower(), "the terminal way is in Help only"
        _fits(page)
        _shot(page, f"{size}-1-not-connected.png", size)

        page.click("#claude-connect")
        link = page.js("const a = await until(() => document.getElementById('claude-open'), 30000);"
                       " return {href: a.href, target: a.target, rel: a.rel, text: a.textContent}")
        assert link["text"] == "Open Anthropic’s sign-in page"
        assert link["href"].startswith(world.page + "/oauth/authorize?") and "code_challenge=" in link["href"]
        assert (link["target"], link["rel"]) == ("_blank", "noopener noreferrer")
        text = _card(page)
        assert "Paste the code Anthropic shows" in text and "Signing in" in text
        assert "Waiting for the code." in text and "Cancel" in text and "Submit" in text
        assert page.js("return document.getElementById('claude-connect').disabled") is True
        _fits(page)
        _shot(page, f"{size}-2-waiting-for-code.png", size)

        code = _anthropics_page(tmp_path, link["href"])
        _paste(page, code)
        page.js("await until(() => document.getElementById('who-claude-code'), 30000); return 1")
        # The page's own read of the listing can move Claude to Connected a moment before the
        # sign-in's redraw puts "Signed in." on its row: wait for that row's message.
        _msg(page, "Signed in.")
        text = _card(page)
        assert "Signed in as owner@example.org" in _text(page, "who-claude-code")
        # The plan is said once, in the Usage block, as Claude Code reported it.
        assert _text(page, "tier-claude-code").startswith("Plan: Max")
        assert "Check model" not in text and "Not checked" not in text
        assert page.js("return document.getElementById('msg-claude-code').textContent") == "Signed in."
        assert page.js("return !document.getElementById('claude-signout').disabled") is True
        assert not page.js("return !!document.getElementById('check-claude-code')")
        assert page.js("return document.getElementById('state-claude-code').innerText") == "Available"
        manage = page.js("const a = [...document.querySelectorAll('#route-claude-code a.button')]"
                         ".find(x => x.textContent === 'Manage usage'); return [a.href, a.rel]")
        assert manage == ["https://claude.ai/settings/usage", "noopener noreferrer"]
        assert world.exchanges[-1]["pkce"] is True
        dom = page.js("return document.documentElement.outerHTML")
        assert code not in dom and code.split("#")[0] not in dom
        assert not any(t in dom for t in set(world.access) | set(world.refresh))
        _fits(page)
        _shot(page, f"{size}-3-signed-in.png", size)

        # The card's one Learn more: Claude's own Help section.
        page.js("document.getElementById('learn-more-link-claude-code').click(); return 1")
        helped = page.js("""await until(() => location.hash === '#help/provider-claude-code'
                                && document.getElementById('help-provider-claude-code'), 15000);
            return {text: document.getElementById('help-provider-claude-code').innerText}""")
        # Help describes the product's way in (Claude Code's own sign-in in a
        # terminal, docs/models/providers-policy.md); this module drives the dormant relay.
        for line in ("Through Claude Code, unmodified",
                     "Haskap never sees your password, the code or the token",
                     "Usage credits (extra usage) are a separate setting in your Claude account",
                     "cannot change the setting",
                     "API keys are never given to it",
                     "claude.ai/settings/usage"):
            assert line in helped["text"], line
        _shot(page, f"{size}-4-help.png", size, target="help-provider-claude-code")

        page.js("location.hash = '#settings/providers/claude-code'; return 1")
        page.js("await until(() => document.getElementById('claude-signout'), 30000); return 1")
        page.click("#claude-signout")
        sheet = page.js("""const d = await until(() => document.querySelector('[role=dialog]'), 15000);
            return {text: d.innerText, confirm: !!d.querySelector('#claude-signout-yes')}""")
        assert sheet["confirm"] and "asks Anthropic to end the sign-in" in sheet["text"], sheet
        page.click("#claude-signout-yes")
        _msg(page, "Signed out.")
        # Signed out, Claude is a line in Connect another again, saying so; its pop-up offers
        # Sign in with Claude.
        assert _not_connected(page)
        row = _text(page, "connect-row-claude-code")
        assert "Signed out." in row and "Claude ended" not in row, row
        # Said there too when the page's own read had moved it before the sign-out's redraw did
        # (the line then has no card to say it on), and once.
        said = page.js("""const row = await refreshRoutes('claude-code', 'Said late.');
            return [row && row.id, [...document.querySelectorAll('#msg-claude-code')].map(x => x.textContent)]""")
        assert said == ["connect-row-claude-code", ["Said late."]], said
        page.click("#connect-claude-code")
        assert "Sign in with Claude" in _pop(page)["text"]
        assert world.revoked and si.account() is None
        assert page.errors == []
    finally:
        page.close()


# Checks the plain messages for Cancel, an expired attempt, a refused code, a sign-in
# Claude ended and rejected usage credits, and the card for an API key helper set in
# Claude Code's settings, which Sign out cannot remove.
def test_cancel_expiry_a_refused_code_and_an_ended_sign_in_are_said_plainly(
        claude, journey, tmp_path, monkeypatch):
    page = _open(journey, tmp_path, "desktop")
    try:
        page.click("#claude-connect")
        page.js("await until(() => document.getElementById('claude-cancel'), 30000); return 1")
        page.click("#claude-cancel")
        _msg(page, "Sign-in cancelled.")
        assert _not_connected(page) and not page.js("return !!document.getElementById('claude-attempt')")

        monkeypatch.setattr(si, "ATTEMPT_SECONDS", 3)
        page.click("#claude-connect")
        _msg(page, "The sign-in took too long. Start again.", 20000)
        assert page.js("return document.getElementById('claude-connect').disabled") is False
        monkeypatch.setattr(si, "ATTEMPT_SECONDS", 600)

        page.click("#claude-connect")
        href = page.js("return (await until(() => document.getElementById('claude-open'), 30000)).href")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)["state"][0]
        _paste(page, "standin-not-approved#" + state)
        _msg(page, "Anthropic did not accept that code.")
        assert "Codes work once and only for the sign-in that showed them" in _card(page)
        assert _not_connected(page)
        _shot(page, "desktop-5-refused-code.png")

        claude.sign_in()
        si.update_account(state="expired")
        page.reload()
        page.js("await until(() => document.getElementById('warn-claude-code'), 30000); return 1")
        text = _card(page)
        assert "Unavailable" in text and "Claude ended the sign-in" in text
        assert "Account owner@example.org" in text and "Signed in as" not in text
        assert "Sign in again" in text and "Sign out" in text and "Check model" not in text
        _shot(page, "desktop-6-claude-ended-the-sign-in.png")

        si.update_account(state="connected", extra_usage={"status": "rejected", "in_use": False,
                                                          "at": time.time()})
        page.reload()
        # Usage credits: one Warning on the card, with no link in it (Manage
        # usage and Help are elsewhere on the card); nothing to acknowledge.
        credits = page.js("""const w = await until(() => document.getElementById('warning-claude-code'), 30000);
            return {n: document.querySelectorAll('#route-claude-code [data-part=warning]').length,
                    hrefs: [...w.querySelectorAll('a:not(.help-link)')].map(a => a.href),
                    asks: [...document.querySelectorAll('#route-claude-code button, #route-claude-code input[type=checkbox]')]
                          .filter(b => /Acknowledge|Withdraw/.test(b.innerText || '') || b.type === 'checkbox').length}""")
        assert credits == {"n": 1, "hrefs": [], "asks": 0}, credits
        _shot(page, "desktop-7-usage-credits.png")

        # Signed out here; then Claude Code is given an API key helper in its
        # settings, as from a terminal. The card reads Claude Code's status
        # when it is drawn and shows the other method without a click.
        assert si.disconnect()["removed"]
        settings = cc.config_dir() / "settings.json"
        settings.write_text(json.dumps({"apiKeyHelper": "echo sk-ant-api03-standin"}), encoding="utf-8")
        page.reload()
        page.js("await until(() => document.getElementById('warn-claude-code'), 30000); return 1")
        text = _card(page)
        assert "Unavailable" in text and "not a Claude account" in text
        assert page.js("return ['claude-connect', 'check-claude-code'].filter(id => document.getElementById(id))") == []
        _shot(page, "desktop-8-signed-in-another-way.png")
        page.click("#claude-signout")
        page.js("await until(() => document.querySelector('[role=dialog]'), 15000); return 1")
        page.click("#claude-signout-yes")
        _msg(page, "which its sign-out does not remove")
        assert "Claude Code is still signed in with an API key helper" in _card(page)
        assert str(cc.config_dir()) in _card(page)
        settings.unlink()
        page.reload()
        # The listing may first give Claude Code's last reading (the helper, so a row in
        # Connected); the row asks Claude Code again and Claude goes back to Connect another,
        # whose Connect pop-up offers Sign in with Claude with no warning.
        page.js("await until(() => document.getElementById('connect-row-claude-code')"
                " && !document.querySelector('#provider-cards #route-claude-code'), 30000); return 1")
        if not page.js("return !!document.querySelector('.modal #claude-connect')"):
            page.click("#connect-claude-code")
        page.js("await until(() => document.querySelector('.modal #claude-connect'), 30000); return 1")
        assert not page.js("return !!document.getElementById('warn-claude-code')")
        assert _not_connected(page) and si.account() is None
        assert page.errors == []
    finally:
        page.close()
        (cc.config_dir() / "settings.json").unlink(missing_ok=True)
        si.disconnect()
