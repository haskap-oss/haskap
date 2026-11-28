# tests/ui/test_catalog_needs_ui.py
# Purpose: Checks in a real Chrome the Catalog's two looks, never mixed up (page/catalog.js,
#   harness.ui.catalog_needs): Needs from you, an amber badge (the theme's warning tone) with a
#   filled round "!" under the name of each card with a hard requirement ("Needs from you: a
#   Example account" (a stand-in entry: tests/support/vendor_standin.py), "Needs from you: accept the Android SDK licence"), a quiet "✓ Steam account
#   connected" once met, and in View workflow its Setup's first group, Before it can run, in
#   the same amber look while a need is unmet, each need once with its action there (installed,
#   its own Sign in or Connect; before then off, said why; the licence's text and Accept) and
#   what Haskap holds back until it is done, quiet once every need is met; Optional, Hermes's bots as a "*" line in the theme's highlight colour (accent on
#   its soft tint) on its card and as View workflow's Optional row right after Risk, never a
#   badge and not again under Accounts; no "Runs on" anywhere on the Catalog page or View
#   workflow; and in the Games group the entries that need nothing first by stars, then those
#   with a requirement, the stand-in of a required sign-in among them though it has the most stars. The words of both looks
#   are at least 4.5:1 on what is behind them in every built-in theme, light and dark; 1280 and
#   390 wide, nothing scrolls sideways.
#   Hermetic: nothing is installed, signed in (SteamCMD's marker is a stand-in), accepted or
#   connected on this computer (the stand-in's and Hermes's installations are stand-ins in the second
#   test, where Hermes's Optional row's Connect one in Setup focuses its Setup's Connect); the
#   stars, the platform and the display, container and GPU probes are stand-ins too. Nothing is
#   signed in to: the Setup's Sign in is replaced in the page before it is pressed.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import re

import pytest

from harness.entries import (
    accounts,
    install,
    install_queue,
    licence_accept,
    search_service,
    services,
    setup,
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
# Stand-in stars: the stand-in entry has the most in its group, so its place shows the rule.
STARS = {"gamedev-skills": 9_000, "godogen": 7_000, "godot-ai": 3_000, "example-vendor": 90_000,
         "android-skills": 50_000}
HERMES_LINE = ("Messaging from your phone needs a Telegram bot, Discord bot, Slack app or one "
               "of 23 more.")


def _overflows(page) -> bool:
    return page.js("return document.documentElement.scrollWidth > innerWidth + 1")


def _scheme(page, scheme):
    page.call("Emulation.setEmulatedMedia",
              features=[{"name": "prefers-color-scheme", "value": scheme}])


# Relative luminance (WCAG 2.x) of [r, g, b] in 0-255.
def _lum(c) -> float:
    v = [x / 255 for x in c[:3]]
    v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


# WCAG 2.x contrast between two [r, g, b] colours.
def _contrast(a, b) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# A page function: pair(selector, pseudo) gives [text colour, colour behind it] as drawn, each
# [r, g, b]: the backgrounds of the element and its ancestors (and of the pseudo-element, when
# it has one) laid over each other from the first opaque one, on a 1x1 canvas, so tints made
# with color-mix or alpha are measured as the eye sees them.
PAIR = """
const cv = document.createElement('canvas'); cv.width = cv.height = 1;
const cx = cv.getContext('2d', {willReadFrequently: true});
const paint = layers => { cx.clearRect(0, 0, 1, 1); cx.fillStyle = '#fff'; cx.fillRect(0, 0, 1, 1);
  for (const c of layers) { cx.fillStyle = c; cx.fillRect(0, 0, 1, 1); } return [...cx.getImageData(0, 0, 1, 1).data].slice(0, 3); };
const alpha = c => { cx.clearRect(0, 0, 1, 1); cx.fillStyle = 'rgba(0,0,0,0)'; cx.fillStyle = c; cx.fillRect(0, 0, 1, 1); return cx.getImageData(0, 0, 1, 1).data[3]; };
const behind = e => { const out = []; for (let x = e; x; x = x.parentElement) { const b = getComputedStyle(x).backgroundColor; out.unshift(b); if (alpha(b) === 255) break; } return out; };
window.pair = (sel, pseudo) => { const e = document.querySelector(sel); if (!e) return null;
  const layers = behind(e); if (pseudo) layers.push(getComputedStyle(e, pseudo).backgroundColor);
  return [paint([...layers, getComputedStyle(e, pseudo || null).color]), paint(layers)]; };
return 1"""


# Nothing installed, signed in, accepted or connected but Rowan's account (its badge is the
# quiet one), every platform and need given here, whatever this computer has.
@pytest.fixture
def world(monkeypatch, tmp_path):
    state = {"installed": set()}
    monkeypatch.setattr(install_queue, "state_of", lambda e: {
        "installed": e.manifest.id in state["installed"], "state": "not_installed",
        "size": {"words": "about 1 GB"}, "job": None})
    monkeypatch.setattr(install, "installed", lambda e: (tmp_path / "inst" / e.manifest.id
                                                         if e.manifest.id in state["installed"]
                                                         else None))
    monkeypatch.setattr(install, "removable", lambda e: False)
    # No plan that can search is connected.
    monkeypatch.setattr(search_service, "plans", lambda rts=None: [
        {"name": n, "available": False} for n in ("ChatGPT", "Claude")])
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(setup, "_installed", lambda e: e.manifest.id in state["installed"])
    monkeypatch.setattr(vendor_signins, "signed_in", lambda account, where: False)
    monkeypatch.setattr(vendor_signins, "root", lambda: tmp_path / "entry-accounts")
    monkeypatch.setattr(licence_accept, "accepted", lambda e: False)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    accounts.save("rowan", {"ROWAN_API_KEY": "stand-in"})
    monkeypatch.setattr(services, "_settings_doc", dict)
    monkeypatch.setattr(entries_routes, "_need_blocks", lambda need: "")
    monkeypatch.setattr(stars, "count", lambda i: STARS.get(i, 100))
    from tests.support import vendor_standin

    vendor_standin.listed(monkeypatch)
    return state


# Every scheme and width: nothing scrolls sideways; a picture of each when pictures are kept.
def _sweep(page, name, scroll_to=""):
    for scheme in ("light", "dark"):
        _scheme(page, scheme)
        for width, height in SIZES:
            page.size(width, height)
            page.js("await new Promise(r => setTimeout(r, 300));"
                    + (f" document.querySelector({scroll_to!r}).scrollIntoView({{block: 'start'}});" if scroll_to else "")
                    + " return 1")
            assert not _overflows(page), (name, scheme, width)
            if SHOTS.name:
                page.shot(SHOTS / f"{name}-{width}-{scheme}.png")
    _scheme(page, "light")
    page.size(1280, 900)


# The Games group's cards: the ones that need nothing first, then the stand-in (not signed in), the
# Android Skills (the Android SDK's licence) and SteamCMD (signed in, quiet), each with its badge, the unmet ones
# amber with a filled "!"; Hermes's card has its "*" optional line and no badge; no "Runs on"
# on the page. The stand-in's View workflow has the box (Sign in to Example off until it is installed),
# Android Skills' takes the person to the Android SDK's licence, and Hermes's has the Optional row right
# after Risk, its bots not again under Accounts.
def test_cards_and_view_workflow_say_what_they_need(journey, tmp_path, world):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog';"
                " await until(() => document.querySelector('[data-part=catalog-card]'), 15000);"
                " catalogSelect('games', false); return 1")
        got = page.js("""const grid = document.querySelector('[data-part=catalog-shelf][data-shelf=games] .cat-grid[data-group=games]');
            const cards = [...grid.querySelectorAll('[data-part=catalog-card]')];
            const badge = id => [...grid.querySelectorAll('[data-entry=' + id + '] [data-part=catalog-need]')].map(b => [b.textContent, b.dataset.met]);
            const first = grid.querySelector('[data-entry=example-vendor]').children;
            return {order: cards.map(c => c.dataset.entry), unity: badge('example-vendor'), sdk: badge('android-skills'),
                    godogen: badge('godogen'),
                    underName: first[0].tagName === 'H4' && first[1].dataset.part === 'catalog-needs',
                    runsOn: /Runs on/.test(document.querySelector('[data-part=catalog]').textContent)
                      || !!document.querySelector('[data-part=catalog-runs-on]')}""")
        # (SteamCMD, the Unity CLI and Unreal Engine, in the catalog since 2026-11-26, each
        # needing its vendor's terms or the person's own install, after every entry that needs
        # nothing: as tests/ui/test_catalog_needs.py's test_the_catalog_orders_each_group.)
        assert got["order"] == ["gamedev-skills", "godogen", "godot-ai",
                                "claude-code-game-studios", "example-vendor", "android-skills",
                                "steamcmd", "unity-cli", "unreal-engine"], got
        assert got["unity"] == [["Needs from you: an Example account", "false"]], got
        assert got["sdk"] == [["Needs from you: accept the Android SDK licence", "false"]], got
        assert got["godogen"] == [] and got["underName"] and not got["runsOn"], got
        # Amber: the badge's "!" is a filled round mark in the theme's warning tone; the met one
        # is a quiet chip with no mark.
        look = page.js("""const b = document.querySelector('[data-entry=example-vendor] [data-part=catalog-need]');
            const m = document.querySelector('[data-entry=rowan] [data-part=catalog-need]');
            const probe = document.createElement('i'); probe.style.color = 'var(--st-warning)'; document.body.append(probe);
            const warn = getComputedStyle(probe).color; probe.remove();
            const p = getComputedStyle(b, '::before');
            return {content: p.content, disc: p.backgroundColor, warn, round: p.borderTopLeftRadius,
                    width: p.width, border: getComputedStyle(b).borderTopStyle,
                    metContent: getComputedStyle(m, '::before').display, metBg: getComputedStyle(m).backgroundColor}""")
        assert "!" in look["content"] and look["disc"] == look["warn"], look
        assert look["round"] == "50%" and look["width"] == "16px" and look["border"] == "solid", look
        assert look["metContent"] == "none" and look["metBg"] in ("rgba(0, 0, 0, 0)", "transparent"), look
        _sweep(page, "games-cards", "[data-part=catalog-card][data-entry=godot-ai]")
        # Hermes: its "*" optional line on its card, in the accent on its tint, after the meta
        # row; no badge.
        page.js("catalogSelect('software', false); return 1")
        got = page.js("""const c = document.querySelector('[data-part=catalog-card][data-entry=hermes-agent]');
            const l = c.querySelector('[data-part=catalog-feature-need]');
            const probe = document.createElement('i'); probe.style.color = 'color-mix(in srgb, var(--accent) 65%, var(--ink))'; probe.style.background = 'var(--accent-soft)'; c.append(probe);
            const accent = getComputedStyle(probe).color, soft = getComputedStyle(probe).backgroundColor; probe.remove();
            return {badges: c.querySelectorAll('[data-part=catalog-need]').length, line: l.textContent,
                    mark: getComputedStyle(l, '::before').content, color: getComputedStyle(l).color, bg: getComputedStyle(l).backgroundColor,
                    accent, soft, afterMeta: l.previousElementSibling.classList.contains('cat-meta')}""")
        assert got["badges"] == 0 and got["afterMeta"], got
        assert got["line"] == "Optional: " + HERMES_LINE[0].lower() + HERMES_LINE[1:], got
        assert "*" in got["mark"] and got["color"] == got["accent"] and got["bg"] == got["soft"], got
        _sweep(page, "hermes-card", "[data-part=catalog-card][data-entry=hermes-agent]")
        # The stand-in's View workflow: its needs in its Setup's first group, Before it can run, in
        # the warning look, not again above its facts; Sign in to Example off until it is
        # installed, said why; what Haskap holds back; no Needs or Runs on.
        page.js("location.hash = '#catalog/example-vendor'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=example-vendor] [data-part=entry-setup-before]'), 15000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
            const box = s.querySelector('[data-part=entry-setup-before]'), b = box.querySelector('[data-part=catalog-need-action]');
            const first = s.querySelector('[data-part=entry-setup] > details');
            return {order: [...s.querySelector('[data-part=catalog-entry]').children].map(x => x.dataset.part || x.className).slice(0, 3),
                    first: first.dataset.part, boxed: box.classList.contains('cat-needbox'),
                    head: box.querySelector(':scope > summary > h5').textContent, bang: getComputedStyle(box.querySelector(':scope > summary > h5'), '::before').content,
                    rows: [...box.querySelectorAll('[data-part=catalog-need-row] .es-grow > b')].map(x => x.textContent),
                    button: b.textContent, off: b.disabled, why: (box.querySelector('[data-part=catalog-need-why]') || {}).textContent,
                    until: box.querySelector('[data-part=catalog-needs-until]').textContent,
                    facts: [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent),
                    runsOn: /Runs on/.test(s.innerText)}""")
        assert got["order"] == ["entry-repo", "entry-summary", "cat-sep"], got
        assert got["first"] == "entry-setup-before" and got["boxed"], got
        assert got["head"] == "Before it can run" and "!" in got["bang"], got
        assert got["rows"] == ["An Example account"] and got["button"] == "Sign in to Example", got
        assert got["off"] and got["why"] == "Install it first; then you can sign in here.", got
        assert got["until"] == "Haskap won't start a plan that uses Example Vendor until this is done.", got
        assert "Needs" not in got["facts"] and "Runs on" not in got["facts"] and not got["runsOn"], got
        _sweep(page, "standin-workflow")
        # Android Skills': Before it can run has the Android SDK's licence, its text and Accept,
        # and no other button for it.
        page.js("location.hash = '#catalog/android-skills'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=android-skills] [data-part=entry-setup-licence]'), 15000); return 1")
        got = page.js("""const box = document.querySelector('[data-part=entry-setup-before]');
            return {button: !!box.querySelector('[data-part=catalog-need-action]'),
                    licence: !!box.querySelector('[data-part=entry-setup-licence]'),
                    until: box.querySelector('[data-part=catalog-needs-until]').textContent}""")
        assert got == {"button": False, "licence": True,
                       "until": ("Haskap won't install Android Skills until the Android SDK "
                                 "licence is accepted.")}, got
        # Hermes's View workflow: no box; the Optional row right after Risk, in the accent with
        # its "*"; its bots not again under Accounts.
        page.js("location.hash = '#catalog/hermes-agent'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=hermes-agent] [data-part=catalog-optional-fact]'), 15000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=entry-workflow-sheet]');
            const l = s.querySelector('[data-part=catalog-optional-line]');
            const probe = document.createElement('i'); probe.style.color = 'color-mix(in srgb, var(--accent) 65%, var(--ink))'; s.append(probe);
            const accent = getComputedStyle(probe).color; probe.remove();
            await until(() => s.querySelector('[data-part=entry-setup]'), 15000);
            return {box: !!s.querySelector('[data-part=entry-setup-before]'),
                    facts: [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent),
                    line: l.textContent, mark: getComputedStyle(l, '::before').content, color: getComputedStyle(l).color, accent,
                    go: !!l.querySelector('[data-part=catalog-optional-go]'),
                    accounts: (s.querySelector('[data-part=catalog-accounts]') || {}).textContent || '',
                    runsOn: /Runs on/.test(s.innerText)}""")
        assert not got["box"] and not got["runsOn"], got
        risk = got["facts"].index("Risk")
        assert got["facts"][risk + 1] == "Optional", got
        assert got["line"] == (HERMES_LINE + " Hermes works without it. Its Setup has this once "
                               "Hermes Agent is installed."), got
        assert "*" in got["mark"] and got["color"] == got["accent"] and not got["go"], got
        assert "Telegram" not in got["accounts"] and "Nous Portal" in got["accounts"], got
        _sweep(page, "hermes-workflow")
        # What searches the web: the same line with the plans that can, optional (GPT Researcher
        # works without it, on documents). Its View workflow has it under Optional, and the link
        # there opens Settings, Models.
        got = page.js("""location.hash = '#catalog/gpt-researcher';
            const s = await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=gpt-researcher]'), 15000);
            const l = await until(() => s.querySelector('[data-part=catalog-optional-line]'), 15000);
            const line = id => document.querySelector('[data-part=catalog-card][data-entry=' + id + '] [data-part=catalog-feature-need]').textContent;
            const facts = [...s.querySelectorAll('[data-part=catalog-credit] dt')].map(d => d.textContent);
            const got = {gptr: line('gpt-researcher'), facts, line: l.textContent};
            l.querySelector('[data-part=catalog-optional-go]').click();
            await until(() => location.hash.startsWith('#settings') && !document.querySelector('[data-part=entry-workflow-sheet]'), 5000);
            return got""")
        assert got["gptr"] == ("Optional: web search needs a ChatGPT or Claude plan, or paid web "
                              "search turned on (your OpenAI API key: $10 per 1,000 searches, plus "
                              "tokens)."), got
        assert got["facts"][got["facts"].index("Risk") + 1] == "Optional", got
        assert got["line"] == ("Web search needs a ChatGPT or Claude plan, or paid web search turned "
                               "on (your OpenAI API key: $10 per 1,000 searches, plus tokens). GPT "
                               "Researcher works without it. Turn it on in Settings"), got
        assert not page.errors, page.errors
    finally:
        page.close()


# The stand-in and Hermes installed (stand-ins), the stand-in not signed in: its Before it can
# run has its own Sign in, once (replaced in the page first, so nothing is signed in to);
# Hermes's Optional row's Connect one in Setup focuses its Setup's first bot's Connect;
# Rowan's Before it can run, every need met, is quiet. For every built-in theme, light and
# dark, the words of both looks read at 4.5:1 or more on what is behind them: the badge, its
# "!", the group's heading, rows and line, the met chip and met row, and the optional line on
# Hermes's card and in its View workflow.
def test_the_box_signs_in_and_both_looks_read_in_every_theme(journey, tmp_path, world):
    world["installed"].update({"example-vendor", "hermes-agent"})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/example-vendor';"
                " await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=example-vendor] [data-part=entry-setup-before] [data-part=catalog-account] [data-part=entry-signin-button]'), 15000);"
                " window.signedIn = 0; document.querySelector('[data-part=catalog-account] [data-part=entry-signin-button]').onclick = () => { window.signedIn += 1; };"
                " return 1")
        # Installed, its need is its own Sign in, in Before it can run, once: no second button.
        got = page.js("""const box = document.querySelector('[data-part=entry-setup-before]');
            const b = box.querySelector('[data-part=entry-signin-button]');
            const was = {text: b.textContent, off: b.disabled, other: box.querySelectorAll('[data-part=catalog-need-action]').length,
                         signins: document.querySelectorAll('[data-part=entry-setup] [data-part=catalog-account]').length};
            b.click();
            await until(() => window.signedIn === 1, 5000);
            return was""")
        assert got == {"text": "Sign in", "off": False, "other": 0, "signins": 1}, got
        page.js(PAIR)
        themes = page.js("return HaskapAppearance.builtinIds()")
        assert len(themes) >= 10, themes
        parts = {"badge": ("[data-part=catalog-card][data-entry=example-vendor] [data-part=catalog-need]", ""),
                 "bang": ("[data-part=catalog-card][data-entry=example-vendor] [data-part=catalog-need]", "::before"),
                 "met": ("[data-part=catalog-card][data-entry=rowan] [data-part=catalog-need]", ""),
                 "head": ("[data-part=entry-setup-before] > summary > h5", ""),
                 "row": ("[data-part=entry-setup-before] [data-part=catalog-account] b", ""),
                 "until": ("[data-part=entry-setup-before] [data-part=catalog-needs-until]", ""),
                 "optional-card": ("[data-part=catalog-card][data-entry=hermes-agent] [data-part=catalog-feature-need]", "")}
        low = []
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for theme in themes:
                page.js(f"HaskapAppearance.choose({theme!r}); await new Promise(r => requestAnimationFrame(r)); return 1")
                for name, (sel, pseudo) in parts.items():
                    fg, bg = page.js(f"return pair({sel!r}, {pseudo!r})")
                    if _contrast(fg, bg) < 4.5:
                        low.append((theme, scheme, name, fg, bg, round(_contrast(fg, bg), 2)))
                if SHOTS.name and theme in ("pearl", "parchment", "terminal", "neon"):
                    page.shot(SHOTS / f"standin-box-{theme}-{scheme}.png")
        # Hermes's Optional row in its View workflow, in every theme too.
        page.js("location.hash = '#catalog/hermes-agent'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=hermes-agent] [data-part=catalog-optional-line]'), 15000); return 1")
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for theme in themes:
                page.js(f"HaskapAppearance.choose({theme!r}); await new Promise(r => requestAnimationFrame(r)); return 1")
                fg, bg = page.js("return pair('[data-part=catalog-optional-line]', '')")
                if _contrast(fg, bg) < 4.5:
                    low.append((theme, scheme, "optional-row", fg, bg, round(_contrast(fg, bg), 2)))
        # Hermes installed: its line's Connect one in Setup takes the person to its Setup's
        # accounts for those bots, the first Connect focused.
        got = page.js("""const l = document.querySelector('[data-part=catalog-optional-line]');
            const a = l.querySelector('[data-part=catalog-optional-go]'); const text = l.textContent; a.click();
            await until(() => document.activeElement && document.activeElement.closest('[data-part=entry-setup-accounts][data-kind=service]'), 8000);
            return {text, focus: document.activeElement.dataset.part, account: document.activeElement.closest('[data-part=entry-account]').dataset.account}""")
        assert got == {"text": HERMES_LINE + " Hermes works without it. Connect one in Setup",
                       "focus": "entry-account-connect", "account": "telegram"}, got
        # Rowan, its account connected: Before it can run is quiet, every need a done row,
        # nothing held back.
        page.js("location.hash = '#catalog/rowan'; await until(() => document.querySelector('[data-part=entry-workflow-sheet][data-entry=rowan] [data-part=entry-setup-before]'), 15000); return 1")
        got = page.js("""const box = document.querySelector('[data-part=entry-setup-before]'), h = box.querySelector(':scope > summary > h5');
            return {met: box.dataset.met, boxed: box.classList.contains('cat-needbox'), head: h.textContent,
                    rows: [...box.querySelectorAll('[data-part=catalog-need-row] .es-grow > b')].map(r => r.textContent),
                    until: !!box.querySelector('[data-part=catalog-needs-until]'), actions: box.querySelectorAll('button').length,
                    bang: getComputedStyle(h, '::before').content}""")
        assert got["rows"] == ["Rowan account connected"] and got["met"] == "true" and not got["boxed"], got
        assert got["head"] == "Before it can run" and not got["until"] and got["actions"] == 0, got
        assert "!" not in got["bang"], got
        for scheme in ("light", "dark"):
            _scheme(page, scheme)
            for theme in themes:
                page.js(f"HaskapAppearance.choose({theme!r}); await new Promise(r => requestAnimationFrame(r)); return 1")
                fg, bg = page.js("return pair('[data-part=entry-setup-before] [data-part=catalog-need-row] b', '')")
                if _contrast(fg, bg) < 4.5:
                    low.append((theme, scheme, "met-row", fg, bg, round(_contrast(fg, bg), 2)))
        assert not low, low
        assert not [e for e in page.errors if not re.search(r"ResizeObserver", e)], page.errors
    finally:
        page.close()
