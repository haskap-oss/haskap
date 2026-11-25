# tests/ui/test_logo_sizes_ui.py
# Purpose: Checks the sizes of Haskap's logo in a real Chrome (index.html): 40px beside the name in the
#   sidebar, the berry's own left edge on the line of the menu icons below and its middle on the word's,
#   the menu where it was, the name whole on one line in every font a theme can have, in the narrowest
#   sidebar, the phone's drawer and a short window; 104px over a new conversation's heading, 72px on a
#   phone, smaller in a short window, where the cards and the message box keep their room; the theme
#   preview's copy in proportion; the avatar and sign-in logos as they were.
# Used by: pytest (scripts/run_tests.py collects it).
#
# HASKAP_TEST_SHOTS names a directory for screenshots (its "logo-sizes" folder).

from __future__ import annotations

import base64
import io

import pytest

from tests.journeys.test_ui_journey import CHROME
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_plan_versions_ui import media, pw  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("logo-sizes")
BRAND = """const a = document.querySelector('[data-part=brand]'), m = a.querySelector('.mark').getBoundingClientRect(), r = a.getBoundingClientRect();
  const range = document.createRange(); range.selectNodeContents(a.lastChild); const w = range.getBoundingClientRect(), top = document.querySelector('.side .top').getBoundingClientRect(), side = document.getElementById('side').getBoundingClientRect();
  return {mark: [m.left, m.top, m.width, m.height], word: [w.left, w.top, w.width, w.height], lines: range.getClientRects().length, right: r.right, inner: side.right, left: side.left, top: side.top,
    next: document.getElementById('newchat').getBoundingClientRect().top - side.top, nav: document.getElementById('nav-catalog').getBoundingClientRect().top - side.top}"""
WELCOME = """const l = document.querySelector('.welcome-logo'), r = l.getBoundingClientRect(), c = document.getElementById('chat'), b = document.getElementById('composer').getBoundingClientRect(), k = c.getBoundingClientRect();
  return {w: r.width, h: r.height, attrs: [l.width, l.height, l.getAttribute('width'), l.getAttribute('height')], over: c.scrollHeight - c.clientHeight, chat: k.bottom, box: b.top, boxEnd: b.bottom, ih: innerHeight, sw: document.documentElement.scrollWidth, iw: innerWidth}"""
WIDE = """HaskapAppearance.setPreferences({version: 2, theme: 'st-own12345', savedThemes: [{id: 'st-own12345', name: 'Wide serif',
  colors: {light: {background: '#F6EFF7', ink: '#2E1A35', accent: '#7A2E8E', panel: '#FFFFFF', dim: '#6B5474', border: '#DCC9E2'}, dark: {}}, style: {}, text: {displayFont: '%s', displayWeight: 700}, material: {}, background: {effect: 'off'}}]});
  HaskapAppearance.choose('st-own12345'); await new Promise(r => setTimeout(r, 900)); return getComputedStyle(document.querySelector('.brand')).fontFamily"""


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => setTimeout(r, 120))); return 1")
        page.shot(SHOTS / name)


# The leftmost column of the box's pixels that is not its ground, and the rows it takes.
def ink(page, x, y, w, h) -> tuple[float, float, float]:
    from PIL import Image

    data = page.call("Page.captureScreenshot", clip={"x": x, "y": y, "width": w, "height": h, "scale": 4})
    im = Image.open(io.BytesIO(base64.b64decode(data["result"]["data"]))).convert("RGB")
    ground = im.getpixel((0, 0))
    hit = [(i, j) for i in range(im.width) for j in range(im.height) if max(abs(a - b) for a, b in zip(im.getpixel((i, j)), ground, strict=True)) > 60]
    return x + min(i for i, _ in hit) / 4, y + min(j for _, j in hit) / 4, y + max(j for _, j in hit) / 4


def opened(page, w) -> None:
    signin.open_signed_in(page, w, "/")
    page.js("await until(() => document.querySelector('.welcome-logo') && document.getElementById('nav-catalog'), 30000); await document.fonts.ready; await new Promise(r => setTimeout(r, 600)); return 1")


def test_the_sidebar_brand(pw, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=860)
    got: dict = {}
    try:
        media(page)
        opened(page, pw)
        got["wide"] = page.js(BRAND)
        m = got["wide"]["mark"]
        berry = ink(page, *m)
        icon = page.js("const r = document.querySelector('#nav-catalog svg').getBoundingClientRect(); return [r.left - 3, r.top - 1, r.width + 4, r.height + 2]")
        line = ink(page, *icon)
        for w, h in ((1280, 560), (1280, 700), (900, 860)):
            page.size(w, h)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            got[(w, h)] = page.js(BRAND)
            shot(page, f"brand-{w}x{h}.png")
        # Every font a theme's headings can have, in the narrowest sidebar (220px).
        page.size(1280, 860)
        page.js("const s = document.createElement('style'); s.id = 'narrow'; s.textContent = '.app{grid-template-columns:220px minmax(0,1fr)!important}'; document.head.append(s); return 1")
        fonts = page.js("""const out = [], a = document.querySelector('.brand');
            for (const f of HaskapFontCatalog) for (const weight of [400, 700]) { a.style.fontFamily = f.family; a.style.fontStyle = f.style || 'normal'; a.style.fontWeight = weight;
              try { await document.fonts.load((f.style || 'normal') + ' ' + weight + ' 29px ' + f.family); } catch (e) {} await new Promise(r => requestAnimationFrame(r));
              const r = document.createRange(); r.selectNodeContents(a.lastChild); const w = r.getBoundingClientRect(); out.push([f.id + ' ' + weight, w.right, document.getElementById('side').getBoundingClientRect().right, r.getClientRects().length]); }
            a.removeAttribute('style'); document.getElementById('narrow').remove(); return out""", timeout=60)
        # The phone's drawer, with its close button.
        page.size(390, 844)
        page.js("document.getElementById('menu').click(); await new Promise(r => setTimeout(r, 400)); return 1")
        got["drawer"] = page.js(BRAND)
        close = page.js("const r = document.getElementById('closeNav').getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]")
        shot(page, "drawer-phone.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    print("berry", berry, "icon", line, "widths", max(fonts, key=lambda f: f[1]))
    assert len(fonts) >= 28, fonts
    b = got["wide"]
    assert b["mark"][2:] == [40, 40] and b["lines"] == 1, b
    assert abs(berry[0] - line[0]) <= 1.25, (berry, line)
    assert abs((b["mark"][1] + 20) - (b["word"][1] + b["word"][3] / 2)) <= 1, b
    for k, g in got.items():
        assert g["lines"] == 1 and g["mark"][2:] == [40, 40], (k, g)
        assert g["word"][0] + g["word"][2] <= g["inner"] and g["mark"][0] >= g["left"] and g["mark"][1] >= g["top"], (k, g)
    for f, right, inner, lines in fonts:
        assert lines == 1 and right <= inner - 6, (f, right, inner, lines)
    d = got["drawer"]
    assert d["word"][0] + d["word"][2] <= close[0], (d, close)


def test_the_welcome_logo(pw, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=860)
    got: dict = {}
    try:
        media(page)
        opened(page, pw)
        for w, h in ((1280, 860), (1440, 900), (1280, 800), (1440, 700), (1280, 580), (900, 860), (390, 844), (390, 667)):
            page.size(w, h)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            now = page.js(WELCOME)
            # As much room as with the logo it had before (72px; 56 on a phone).
            page.js(f"const l = document.querySelector('.welcome-logo'); l.style.width = l.style.height = '{56 if w <= 620 else 72}px'; return 1")
            before = page.js(WELCOME)
            page.js("const l = document.querySelector('.welcome-logo'); l.style.width = l.style.height = ''; return 1")
            got[(w, h)] = (now, before)
            shot(page, f"welcome-{w}x{h}-light.png")
        for w, h in ((1280, 860), (1440, 700), (390, 844)):
            page.size(w, h)
            media(page, "dark")
            shot(page, f"welcome-{w}x{h}-dark.png")
            media(page)
            family = page.js(WIDE % "sourceserif")
            shot(page, f"welcome-{w}x{h}-own.png")
            if w <= 620:
                page.js("document.getElementById('menu').click(); await new Promise(r => setTimeout(r, 400)); return 1")
                shot(page, f"drawer-{w}x{h}-own.png")
            page.js("HaskapAppearance.choose('pearl'); await new Promise(r => setTimeout(r, 300)); return 1")
        # The rest keep their sizes.
        page.size(1280, 860)
        small = page.js("const a = specAvatar(); document.body.append(a); const r = a.querySelector('img').getBoundingClientRect(); a.remove(); return [r.width, r.height]")
        # The theme preview's own copy, in proportion to the sidebar's.
        page.js("location.hash = '#settings/look'; await until(() => document.getElementById('theme-tiles'), 30000); HaskapThemeWizard.open(); await until(() => document.querySelector('.tw-brand img'), 10000); await new Promise(r => setTimeout(r, 400)); return 1")
        preview = page.js("const b = document.querySelector('.tw-brand'), i = b.querySelector('img').getBoundingClientRect(), r = document.createRange(); r.selectNodeContents(b.lastChild); const t = r.getBoundingClientRect(), k = b.getBoundingClientRect(); return {w: i.width, h: i.height, size: parseFloat(getComputedStyle(b).fontSize), inside: i.top >= k.top - .5 && i.bottom <= k.bottom + .5 && i.left >= k.left - .5 && t.right <= k.right + .5}")
        shot(page, "theme-preview.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    print("family", family, {k: (n["w"], n["over"], b["over"]) for k, (n, b) in got.items()}, preview)
    sizes = {k: n["w"] for k, (n, _b) in got.items()}
    assert sizes[(1280, 860)] == sizes[(1440, 900)] == 104 and sizes[(390, 844)] == 72, sizes
    assert sizes[(1440, 700)] <= 72 and sizes[(1280, 580)] <= 72 and sizes[(390, 667)] == 56, sizes
    for k, (n, b) in got.items():
        assert n["w"] == n["h"] and n["attrs"][2:] == ["104", "104"], (k, n)
        assert n["chat"] <= n["box"] + 0.5 and n["boxEnd"] <= n["ih"] + 0.5 and n["sw"] <= n["iw"] + 1, (k, n)
        # It never makes the welcome scroll where it did not before.
        assert n["over"] <= max(0, b["over"]) + 1 or b["over"] > 0 and n["over"] - b["over"] <= 32, (k, n, b)
    assert small == [18, 18], small
    assert preview["inside"] and abs(preview["w"] / preview["size"] - 40 / 29) <= 0.06, preview
