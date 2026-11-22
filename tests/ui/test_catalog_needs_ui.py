# tests/ui/test_catalog_needs_ui.py
# Purpose: Checks in a real Chrome what the Catalog says an entry can't work without
#   (page/catalog.js, harness.ui.catalog_needs): a small "Needs ..." badge under the name of each
#   card that has a hard requirement (Unity's sign-in, the Android SDK's licence), a quiet "✓
#   Steam account connected" once met, the same in View workflow's Needs row; Hermes's bots as a
#   quieter feature line on its card and under its Accounts, never a badge; and in the Games group
#   the entries that need nothing first by stars, then those with a requirement, Unity among them
#   though it has the most stars. Light and dark, 1280 and 390 wide, nothing scrolling sideways.
#   Hermetic: nothing is installed, signed in (SteamCMD's marker is a stand-in), accepted or
#   connected on this computer; the stars and the display, container and GPU probes are
#   stand-ins too.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import pytest

from harness.entries import (
    accounts,
    install,
    install_queue,
    licence_accept,
    stars,
    vendor_signins,
)
from harness.runtime import confine
from harness.ui import entries_routes
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("catalog-requirements")
SIZES = ((1280, 900), (390, 844))
# Stand-in stars: Unity has the most in its group, so its place shows the rule.
STARS = {"gamedev-skills": 9_000, "godogen": 7_000, "godot-ai": 3_000, "unity": 90_000,
         "android-sdk": 50_000, "steamcmd": 10}


def _overflows(page) -> bool:
    return page.js("return document.documentElement.scrollWidth > innerWidth + 1")


def _scheme(page, scheme):
    page.call("Emulation.setEmulatedMedia",
              features=[{"name": "prefers-color-scheme", "value": scheme}])


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setattr(install_queue, "state_of", lambda e: {
        "installed": False, "state": "not_installed", "size": {"words": "about 1 GB"},
        "job": None})
    monkeypatch.setattr(install, "installed", lambda e: None)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    # Signed in to Steam only: its badge is the quiet one.
    monkeypatch.setattr(vendor_signins, "signed_in", lambda account, where: where.name == "steamcmd")
    monkeypatch.setattr(licence_accept, "accepted", lambda e: False)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    monkeypatch.setattr(entries_routes, "_need_blocks", lambda need: "")
    monkeypatch.setattr(stars, "count", lambda i: STARS.get(i, 100))


# The Games group's cards: the ones that need nothing first, then Unity (not signed in), the
# Android SDK (its licence) and SteamCMD (signed in, quiet), each with its badge; Hermes's card
# has its feature line and no badge; View workflow has the same Needs row, and Hermes's page the
# quiet line under Accounts without its bots among the optional ones.
def test_cards_say_what_they_need_and_go_last(journey, tmp_path, world):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog';"
                " await until(() => document.querySelector('[data-part=catalog-card]'), 15000);"
                " catalogSelect('games', false); return 1")
        got = page.js("""const grid = document.querySelector('[data-part=catalog-shelf][data-shelf=games] .cat-grid[data-group=games]');
            const cards = [...grid.querySelectorAll('[data-part=catalog-card]')];
            const badge = id => [...grid.querySelectorAll('[data-entry=' + id + '] [data-part=catalog-need]')].map(b => [b.textContent, b.dataset.met]);
            const first = grid.querySelector('[data-entry=unity]').children;
            return {order: cards.map(c => c.dataset.entry), unity: badge('unity'), sdk: badge('android-sdk'),
                    steam: badge('steamcmd'), godogen: badge('godogen'),
                    underName: first[0].tagName === 'H4' && first[1].dataset.part === 'catalog-needs'}""")
        assert got["order"] == ["gamedev-skills", "godogen", "godot-ai", "unity", "android-sdk",
                                "steamcmd"], got
        assert got["unity"] == [["Needs a Unity account", "false"]], got
        assert got["sdk"] == [["Needs you to accept the Android SDK licence", "false"]], got
        assert got["steam"] == [["✓ Steam account connected", "true"]], got
        assert got["godogen"] == [] and got["underName"], got
        # The badge is outlined in the warning tone, its words in ink; the met one is quiet.
        look = page.js("""const s = e => getComputedStyle(document.querySelector('[data-entry=' + e + '] [data-part=catalog-need]'));
            const ink = getComputedStyle(document.body).getPropertyValue('--ink').trim();
            return {border: s('unity').borderTopStyle, width: s('unity').borderTopWidth,
                    color: s('unity').color, metColor: s('steamcmd').color, metBg: s('steamcmd').backgroundColor}""")
        assert look["border"] == "solid" and look["width"] == "1px", look
        assert look["color"] != look["metColor"] and look["metBg"] in ("rgba(0, 0, 0, 0)", "transparent"), look
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("await new Promise(r => setTimeout(r, 300));"
                        " document.querySelector('[data-part=catalog-card][data-entry=godot-ai]').scrollIntoView({block: 'start'}); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"games-cards-{width}-{scheme}.png")
        _scheme(page, "light")
        page.size(1280, 900)
        # Hermes: its feature line on its card, no badge.
        page.js("catalogSelect('software', false); return 1")
        got = page.js("""const c = document.querySelector('[data-part=catalog-card][data-entry=hermes-agent]');
            return {badges: c.querySelectorAll('[data-part=catalog-need]').length,
                    line: (c.querySelector('[data-part=catalog-feature-need]') || {}).textContent}""")
        assert got["badges"] == 0, got
        assert got["line"] == "Messaging from your phone needs a Telegram bot, Discord bot or Slack app.", got
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("await new Promise(r => setTimeout(r, 300));"
                        " document.querySelector('[data-part=catalog-card][data-entry=hermes-agent]').scrollIntoView({block: 'start'}); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"hermes-card-{width}-{scheme}.png")
        _scheme(page, "light")
        page.size(1280, 900)
        # Unity's View workflow: the Needs row.
        page.js("location.hash = '#catalog/unity'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=unity] [data-part=catalog-needs-fact]'), 15000); return 1")
        got = page.js("""const dd = document.querySelector('[data-part=entry-workflow-sheet] [data-part=catalog-needs-fact]');
            return {label: dd.previousElementSibling.textContent, text: dd.textContent}""")
        assert got == {"label": "Needs", "text": "Needs a Unity account"}, got
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"unity-workflow-{width}-{scheme}.png")
        _scheme(page, "light")
        page.size(1280, 900)
        # Hermes's View workflow: no Needs row; its bots' line under Accounts, not optional.
        page.js("location.hash = '#catalog/hermes-agent'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=hermes-agent] [data-part=catalog-accounts]'), 15000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
            return {needs: !!s.querySelector('[data-part=catalog-needs-fact]'),
                    line: (s.querySelector('[data-part=catalog-accounts] [data-part=catalog-feature-need]') || {}).textContent,
                    optional: (s.querySelector('[data-part=catalog-accounts-optional]') || {}).textContent}""")
        assert not got["needs"], got
        assert got["line"] == "Messaging from your phone needs a Telegram bot, Discord bot or Slack app.", got
        assert "Telegram" not in got["optional"] and "Nous Portal" in got["optional"], got
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for width, height in SIZES:
                page.size(width, height)
                page.js("await new Promise(r => setTimeout(r, 300)); return 1")
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"hermes-workflow-{width}-{scheme}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
