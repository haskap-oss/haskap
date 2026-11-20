# tests/ui/test_quota_cards_ui.py
# Purpose: Checks the subscription cards' Usage block and Warning in the browser
#   (harness/ui/index.html quotaBlock and warningBox; harness.providers.quota).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The GLM Coding Plan is read for real through the card's Refresh, against the stand-in
# of Z.ai's quota query (tests/support/zai_quota_standin.py).
# The Claude, ChatGPT and Kimi Code cards are simulated: their sign-ins are recorded as
# connected here and their snapshots written as the readers would keep them (their own
# tests run the pinned runtimes: tests/providers/test_quota_claude.py,
# test_quota_kimi.py, test_quota_codex.py).
# Checked: one "Warning:" line per subscription card (no link in it), one Learn more to
# the provider's Help section, and no acknowledgement anywhere.
# The Usage block is Plan, one line per window, when it was read, Haskap's own count and
# Refresh, and nothing else (no balances, settings or provider explanations: those are
# in Help).
# Refresh reads once and shows each window's share used and left with its reset; a
# window not reported is said so (never 0 %); a failed refresh keeps the earlier reading
# marked stale.
# A plan choice is offered only where the plan changes which models may be used (Kimi
# Code); ChatGPT, which has no usage reading, points to its usage page with no Refresh.
# HASKAP_TEST_SHOTS names a directory for desktop and phone screenshots of each card.

from __future__ import annotations

import time

import pytest

from harness.providers import quota
from harness.runtime import provider_keys as pk
from harness.subscription import claude_code, claude_signin, store
from tests.support import signin
from tests.support import zai_quota_standin as zs
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SHOTS = shots_folder("quota-cards-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
INSTALLED = {"version": "2.1.285", "home": "/nonexistent", "binary": "/nonexistent/claude"}
pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome")


# The journey fixture plus a running Z.ai quota stand-in ("zai"), a saved GLM key,
# simulated Claude, ChatGPT and Kimi Code sign-ins, and stored Claude and Kimi usage
# snapshots; closes the stand-in afterwards.
# The Claude snapshot's latest read attempt failed, so its reading is stale; Kimi's tier
# name "Adagio" is unknown to the catalogue.
@pytest.fixture
def cards(journey, monkeypatch, tmp_path):
    from tests.subscriptions.test_plan_access import _signed_in

    srv = zs.QuotaStandin()
    monkeypatch.setenv("HASKAP_ZAI_QUOTA_ORIGIN", srv.origin)
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    # GLM Coding Plan: a key, read for real on Refresh.
    pk.save("glm-coding", srv.key)
    # Claude subscription (SIMULATED sign-in; Claude Code is not run here).
    claude = {"version": 1, "state": "connected", "auth_method": "claude.ai",
              "email": "owner@example.org", "org": "org-hash", "subscription": "pro",
              "connected_at": time.time() - 3600, "checked_at": time.time()}
    claude_signin._save_account(claude)
    monkeypatch.setattr(claude_signin, "status", lambda: claude_signin.public())
    # ChatGPT plan (SIMULATED sign-in record).
    store.save("openai", {"provider": "openai", "kind": "chatgpt_plan", "client_id": "oaiapp_t",
                          "subject": "sub-1", "email": "owner@example.org", "plan": "plus",
                          "access_token": "at-simulated", "refresh_token": "rt-simulated",
                          "expires_at": time.time() + 3000, "state": "connected",
                          "connected_at": time.time() - 7200})
    # Kimi Code (SIMULATED sign-in) whose tier name Kimi gave is not one the catalogue knows.
    _signed_in(monkeypatch, "Adagio")
    now = time.time()

    # Writes the stored quota snapshot for `route`: the reading taken at `read_at` and
    # the latest attempt, failed with `error` when given.
    def snap(route, reading, *, read_at, error=None):
        quota._write(route, {"for": quota.account_key(route),
                             "ok": {**reading, "read_at": read_at},
                             "attempt": {"at": now if error else read_at, "error": error}})

    snap("claude-code", {"tier": {"name": "pro", "raw": "pro"}, "via": "simulated", "windows": [
        {"id": "five_hour", "name": "5-hour window", "used_percent": 37.0, "remaining_percent": 63.0,
         "resets_at": now + 7300},
        {"id": "seven_day", "name": "Weekly window", "used_percent": 12.5, "remaining_percent": 87.5,
         "resets_at": now + 4 * 86400},
        {"id": "seven_day_opus", "name": "Weekly window (Opus)", "used_percent": None,
         "remaining_percent": None, "resets_at": None}],
        "balances": [{"id": "usage_credits", "kind": "credits", "name": "Usage credits",
                      "used_cents": 1234, "monthly_limit_cents": 5000, "currency": "USD"}],
        "settings": [{"id": "usage_credits", "name": "Usage credits can pay for requests",
                      "state": "off", "verified": True}]},
        read_at=now - 1200, error={"code": "unreachable", "message": "Claude Code did not report the plan's usage in time."})
    snap("kimi-code", {"tier": None, "via": "simulated", "windows": [
        {"id": "limit5h", "name": "5-hour window", "used_percent": 42.0, "remaining_percent": 58.0,
         "resets_at": now + 3000},
        {"id": "limit7d", "name": "Weekly window", "used_percent": 10.0, "remaining_percent": 90.0,
         "resets_at": now + 5 * 86400}],
        "balances": [{"id": "extra_usage_wallet", "kind": "wallet", "name": "Extra Usage wallet",
                      "balance_cents": 500, "currency": "USD", "monthly_cap_enabled": False}],
        "settings": [{"id": "extra_usage", "name": "Extra Usage", "state": None, "verified": False,
                      "url": "https://www.kimi.ai/membership/subscription?tab=quota"}]},
        read_at=now - 60)
    yield {**journey, "zai": srv}
    srv.close()


# Words the cards must not show: the Warning line and Help say them.
REMOVED = ("Usage credits:", "can pay for requests", "Extra Usage: not verified", "Extra Usage wallet",
           "Cash and bonus", "Automatic recharge: not verified", "offers no usage reading",
           "no monthly limit of its own", "More in Help")


# Opens a signed-in Chrome page of the given size at the provider settings for `route`,
# waits for that route's card, and returns the page.
def _open(journey, tmp_path, size, route, name):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / name, width=w, height=h)
    signin.open_signed_in(page, journey, f"/#settings/providers/{route}")
    page.js(f"await until(() => document.getElementById('route-{route}'), 30000); return 1")
    return page


# Scrolls to the `route` card and saves a screenshot named `name` when HASKAP_TEST_SHOTS
# is set.
def _shot(page, name, route):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('route-{route}')?.scrollIntoView({{block: 'start'}}); return 1")
    page.shot(SHOTS / name)


# Returns what the `route` card shows (text, warning, tier and its source, usage
# windows, read line, links, Refresh, checkboxes, buttons), or None when there is no
# such card.
def _card(page, route):
    return page.js(f"""const c = document.getElementById('route-{route}'); if (!c) return null;
      const q = s => c.querySelector(s);
      return {{text: c.innerText, warnings: c.querySelectorAll('[data-part=warning]').length,
              warning: (q('#warning-{route}') || {{}}).innerText || '',
              tier: (q('#tier-{route}') || {{}}).innerText || '',
              tierSource: (q('#tier-{route}') || {{dataset: {{}}}}).dataset.source || '',
              tierChoice: !!q('#tier-choice-{route}'),
              windows: [...c.querySelectorAll('#usage-windows-{route} li')].map(li => ({{id: li.dataset.window,
                        used: li.dataset.used, text: li.innerText}})),
              read: (q('#usage-read-{route}') || {{}}).innerText || '',
              usageText: (q('#usage-{route}') || {{}}).innerText || '',
              usagePage: (q('#usage-page-{route} a') || {{}}).href || '',
              warningLinks: q('#warning-{route}') ? q('#warning-{route}').querySelectorAll('a').length : -1,
              learn: [...c.querySelectorAll('[data-part=learn-more] a')].map(a => a.getAttribute('href')),
              local: (q('#usage-local-{route}') || {{}}).innerText || '',
              stale: (q('#usage-read-{route}') || {{dataset: {{}}}}).dataset.stale || '',
              refresh: !!q('#usage-refresh-{route}'),
              checkboxes: c.querySelectorAll('input[type=checkbox]').length,
              buttons: [...c.querySelectorAll('button')].map(b => b.innerText)}}""")


# Opening the GLM card reads nothing; Refresh queries the stand-in once and shows each
# window's used and left share with its reset and the provider's plan name.
def test_refresh_on_the_card_reads_once_and_shows_used_left_and_reset(cards, tmp_path):
    zai = cards["zai"]
    page = _open(cards, tmp_path, "desktop", "glm-coding", "glm")
    try:
        before = _card(page, "glm-coding")
        assert before["warnings"] == 1 and "not verified" in before["warning"]
        assert zai.requests == [], "opening the page reads nothing"
        # Z.ai's tiers change no model's eligibility: no plan choice is offered,
        # and a plan not yet reported adds no line at all.
        assert before["tierSource"] == "" and not before["tierChoice"] and before["tier"] == ""
        page.js("document.getElementById('usage-refresh-glm-coding').click(); return 1")
        page.js("await until(() => document.querySelector('#usage-windows-glm-coding li'), 30000); return 1")
        after = _card(page, "glm-coding")
        assert len(zai.requests) == 1 and zai.foreign == []
        five = next(w for w in after["windows"] if w["id"] == "five_hour")
        assert five["used"] == "37" and "37% used, 63% left" in five["text"] and "resets" in five["text"]
        assert after["tierSource"] == "provider" and "Lite" in after["tier"]
        assert not after["tierChoice"], "the provider's word needs no choice"
        assert after["read"].startswith("Read ") and after["stale"] == "false"
        for gone in ("Automatic recharge", "Cash and bonus", "billing page"):
            assert gone not in after["usageText"], gone
        _shot(page, "desktop-glm-coding.png", "glm-coding")
    finally:
        page.close()


# At desktop and phone size, every subscription card has one link-free Warning, one
# Learn more to Help, nothing to acknowledge, none of the removed words, and no
# horizontal overflow.
def test_every_subscription_card_has_one_warning_and_nothing_to_acknowledge(cards, tmp_path):
    for size in SIZES:
        page = _open(cards, tmp_path, size, "claude-code", f"all-{size}")
        try:
            for route in ("claude-code", "chatgpt", "kimi-code", "glm-coding"):
                c = _card(page, route)
                assert c is not None, route
                assert c["warnings"] == 1 and c["warning"].startswith("Warning: "), (route, c["warning"])
                assert c["warningLinks"] == 0, ("no Help or settings link in the Warning", route)
                assert c["learn"] == [f"#help/provider-{route}"], (route, c["learn"])
                for gone in REMOVED:
                    assert gone not in c["text"], (route, gone)
                assert c["checkboxes"] == 0, route
                assert not any("cknowledge" in b or "Withdraw" in b for b in c["buttons"]), c["buttons"]
                assert "cknowledge" not in c["text"], route
                assert c["refresh"] == (route != "chatgpt"), route
                _shot(page, f"{size}-{route}.png", route)
            m = page.js("return {doc: document.documentElement.scrollWidth, win: innerWidth}")
            assert m["doc"] <= m["win"], m
        finally:
            page.close()


# An unreported window is said as not reported, a failed refresh marks the earlier
# reading stale, ChatGPT points to its usage page, Kimi's tier name the catalogue does not
# know is shown as Kimi's, and a Kimi tier not reported offers a plan choice that is saved.
def test_unknown_stale_and_tier_choice_are_said_as_such(cards, tmp_path):
    page = _open(cards, tmp_path, "desktop", "claude-code", "states")
    try:
        c = _card(page, "claude-code")
        opus = next(w for w in c["windows"] if w["id"] == "seven_day_opus")
        assert opus["used"] == "unknown" and "not reported" in opus["text"] and "0%" not in opus["text"]
        assert c["stale"] == "true" and "Refresh failed" in c["read"] and "showing the reading from" in c["read"]
        assert c["tierSource"] == "provider" and c["tier"].startswith("Plan: Pro") and not c["tierChoice"]
        # The balances and settings the read gave are not on the card (they are in Help).
        assert "Usage credits" not in c["usageText"] and "can pay for requests" not in c["usageText"]
        # ChatGPT: no reading exists for its sign-in; one line to ChatGPT's usage page, no Refresh.
        g = _card(page, "chatgpt")
        assert g["windows"] == [] and "Usage: see ChatGPT's usage page" in g["usageText"]
        assert g["usagePage"] == "https://chatgpt.com/settings/usage" and not g["refresh"]
        assert "offers no usage reading" not in g["text"]
        assert g["tierSource"] == "provider" and "Plus" in g["tier"] and not g["tierChoice"]
        # Kimi: its tier name is not on the catalogue's ladders, and it is still the plan,
        # exactly as Kimi names it (quota.tier): said as the provider's, with no choice.
        k = _card(page, "kimi-code")
        assert k["tierSource"] == "provider" and not k["tierChoice"] and "Adagio" in k["tier"]
        # A Kimi account whose tier is not reported at all: the plan is chosen on the card,
        # and the choice is saved.
        from harness.subscription import kimi_signin

        kimi_signin.update_account(level="")
        page.goto(page.js("return location.href"))
        page.js("await until(() => document.getElementById('tier-choice-kimi-code'), 30000); return 1")
        k = _card(page, "kimi-code")
        # Asked first on its row: "Which Kimi Code plan are you on?", with the choice.
        ask = page.js("return (document.getElementById(\x27tier-ask-kimi-code\x27) || {}).textContent || \x27\x27")
        assert k["tierChoice"] and "Which Kimi Code plan are you on?" in ask and "Adagio" not in k["tier"]
        page.js("""const s = document.getElementById('tier-choice-kimi-code'); s.value = 'Pro';
                   s.dispatchEvent(new Event('change')); return 1""")
        page.js("await until(() => (document.getElementById('tier-kimi-code') || {dataset: {}}).dataset.source === 'owner', 30000); return 1")
        assert quota.chosen_tier("kimi-code")["tier"] == "Pro"
        k = _card(page, "kimi-code")
        assert "Plan: Pro" in k["tier"] and "your choice" in k["tier"]
        assert "Extra Usage" not in k["usageText"], "the wallet and the setting are in Help"
        _shot(page, "desktop-kimi-code-tier-chosen.png", "kimi-code")
    finally:
        page.close()
