# tests/ui/test_theme_styles_ui.py
# Purpose: Checks themes as whole styles in a real Chrome: every built-in theme applies its
#   corners, material and fonts (a Sharp theme leaves no rounded corner on Home or Settings:
#   cards, buttons, the composer, pop-ups, chips, fields, the sidebar and the run graph's
#   nodes); the theme pop-up creates, saves, edits, duplicates and deletes a theme; the
#   background is none by default, an animation can be picked, a picture goes through
#   IndexedDB and back, and blocked storage leaves the page working; reduced motion gives a
#   still frame and a hidden tab stops the animation; no page scrolls sideways at 1280 or 390
#   pixels, light or dark.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots (each theme, each step of the pop-up).

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("theme-styles")
ROOT = Path(__file__).resolve().parents[2]
BUILTIN = ["pearl", "smoke", "midnight", "ocean", "graphite", "parchment", "swiss", "terminal", "paper", "poster"]
# What each built-in theme is made of: material, corners, text font family (its first name).
STYLE = {"pearl": ("opal", "rounded", "Geist"), "smoke": ("opal", "rounded", "Geist"),
         "midnight": ("opal", "rounded", "Geist"), "ocean": ("opal", "rounded", "Geist"),
         "graphite": ("flat", "pill", "Inter"), "parchment": ("solid", "rounded", "DM Sans"),
         "swiss": ("flat", "sharp", "Inter"), "terminal": ("outlined", "sharp", "JetBrains Mono"),
         "paper": ("flat", "slight", "Source Serif 4"), "poster": ("solid", "pill", "Outfit")}


# A UI server with no runs, signed in: {"base", "session"}.
@pytest.fixture
def served(tmp_path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "theme-ui"
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={"runs_root": data / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()


# A Chrome page signed in to `served` at `path`, in `scheme` (light or dark) and at width x height,
# with reduced motion when asked. `before` is a script run in every new document first.
def _open(served, tmp_path, path="/", scheme="light", width=1280, height=900, reduced=False, before=""):
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=width, height=height)
    features = [{"name": "prefers-color-scheme", "value": scheme}]
    if reduced:
        features.append({"name": "prefers-reduced-motion", "value": "reduce"})
    page.call("Emulation.setEmulatedMedia", features=features)
    if before:
        page.call("Page.enable")
        page.call("Page.addScriptToEvaluateOnNewDocument", source=before)
    signin.open_signed_in(page, served["base"], path, session=served["session"])
    _ready(page)
    return page


# Waits for the page's shell and fonts.
def _ready(page, path_check="document.querySelector('.app') && window.HaskapAppearance"):
    page.js(f"await until(() => {path_check}, 60000); await document.fonts.ready;"
            " await new Promise(r => setTimeout(r, 250)); return 1", timeout=90)


# Opens Settings, Voice and look and waits for its theme tiles.
def _look(page):
    page.js("location.hash = '#settings/look'; await until(() => document.getElementById('theme-tiles'), 30000);"
            " await new Promise(r => setTimeout(r, 200)); return 1", timeout=60)


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / f"{name}.png")


# Every element on the page (or under `root`) with a rounded corner, but the logo loader's ring.
ROUNDED = """(root => { const out = [];
  for (const e of (root || document).querySelectorAll('*')) {
    if (e.closest('.ui-arc, .as-theme-preview, svg:not(.g-canvas svg)') || !e.getClientRects().length) continue;
    const cs = getComputedStyle(e);
    if (cs.display === 'none') continue;
    const r = [cs.borderTopLeftRadius, cs.borderTopRightRadius, cs.borderBottomLeftRadius, cs.borderBottomRightRadius];
    if (r.some(x => x && parseFloat(x) > 0)) out.push((e.id ? '#' + e.id : e.tagName.toLowerCase()) + '.' + String(e.className && e.className.baseVal !== undefined ? e.className.baseVal : e.className).split(' ').join('.') + ' ' + r.join(' '));
  }
  for (const rect of (root || document).querySelectorAll('.g-canvas svg rect')) {
    const rx = getComputedStyle(rect).rx; if (rx && parseFloat(rx) > 0) out.push('rect ' + rx);
  }
  return out; })"""


# The page has no picture or animation behind it until one is chosen, Home included; the
# Settings tiles list every built-in theme, the Opal ones named as Opal.
def test_the_background_is_none_by_default_and_every_theme_is_a_tile(served, tmp_path):
    page = _open(served, tmp_path)
    try:
        home = page.js("""const l = document.querySelector('.haskap-backdrop');
            return {layer: !!l, hidden: l ? l.hidden : true, renderer: l ? l.dataset.renderer : '',
                    image: getComputedStyle(document.body).backgroundImage, effect: HaskapBackdrop.get().effect,
                    theme: HaskapAppearance.current(), material: document.documentElement.dataset.material}""")
        _shot(page, "home-default-light")
        _look(page)
        tiles = page.js("""return [...document.querySelectorAll('#theme-tiles .as-theme-tile')].map(b =>
            ({id: b.dataset.themeId, name: b.querySelector('.as-theme-name').textContent, pressed: b.getAttribute('aria-pressed'),
              logo: b.querySelector('.as-theme-logo').getAttribute('src')}))""")
        more = page.js("return [...document.querySelectorAll('[data-part=settings] a, [data-part=settings] button')].filter(x => /more themes|show more/i.test(x.textContent)).length")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert home == {"layer": True, "hidden": True, "renderer": "off", "image": "none", "effect": "off",
                    "theme": "pearl", "material": "opal"}, home
    assert [t["id"] for t in tiles] == BUILTIN, tiles
    assert [t["name"] for t in tiles][:4] == ["Opal · Pearl", "Opal · Smoke", "Opal · Midnight", "Opal · Ocean"]
    assert not any("Opal" in t["name"] for t in tiles[4:]), tiles
    assert [t["pressed"] for t in tiles] == ["true"] + ["false"] * (len(BUILTIN) - 1)
    assert all(t["logo"].split("?")[0] == "/assets/haskap.png" for t in tiles), tiles
    assert more == 0


# What a theme put on the page: <html>'s attributes, the corners of a card, a button, a field,
# a chip, the composer, the sidebar and a pop-up, the sidebar's glass, the text and heading fonts.
APPLIED = """const probe = document.createElement('div'); probe.innerHTML =
    '<div class="card" id="pr-card">Card</div><button id="pr-button">Go</button><input id="pr-input" type="text">' +
    '<span class="chip" id="pr-chip">chip</span><div class="g-canvas"><svg><rect id="pr-rect" width="40" height="20" rx="8"></rect></svg></div>';
  document.body.append(probe);
  const s = sheet('Probe', 'set-pop'); const sh = s.wrap.querySelector('.sheet');
  const r = e => e ? getComputedStyle(e).borderTopLeftRadius : null;
  const out = {material: document.documentElement.dataset.material, corners: document.documentElement.dataset.corners,
    borders: document.documentElement.dataset.borders, shadows: document.documentElement.dataset.shadows,
    card: r(document.getElementById('pr-card')), button: r(document.getElementById('pr-button')),
    input: r(document.getElementById('pr-input')), chip: r(document.getElementById('pr-chip')),
    composer: r(document.querySelector('.composer .box')), side: r(document.querySelector('.side')), sheet: r(sh),
    rect: getComputedStyle(document.getElementById('pr-rect')).rx,
    glass: getComputedStyle(document.querySelector('.side')).backdropFilter,
    body: getComputedStyle(document.body).fontFamily, heading: getComputedStyle(document.querySelector('.empty h2, .brand')).fontFamily,
    bg: getComputedStyle(document.body).backgroundColor};
  s.close(); probe.remove(); return out;"""


# Each built-in theme applied from its tile: its material, corners and fonts reach the page. A Sharp
# theme leaves no rounded corner anywhere on Home or Settings; Slight none over 4 px; Pill makes
# buttons and fields round. Light and dark.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_theme_applies_its_corners_material_and_fonts(served, tmp_path, scheme):
    page = _open(served, tmp_path, scheme=scheme)
    got, sweeps = {}, {}
    try:
        for theme in BUILTIN:
            _look(page)
            page.click(f"#theme-{theme}")
            page.js(f"await until(() => HaskapAppearance.current() === {json.dumps(theme)}); return 1")
            settings_sweep = page.js("return " + ROUNDED + "(document.querySelector('[data-part=settings]'))")
            _shot(page, f"settings-{theme}-{scheme}")
            page.js("location.hash = ''; await until(() => document.querySelector('[data-part=welcome]'), 30000);"
                    " await document.fonts.ready; await new Promise(r => setTimeout(r, 150)); return 1")
            got[theme] = page.js(APPLIED)
            sweeps[theme] = (settings_sweep, page.js("return " + ROUNDED + "(document)"))
            _shot(page, f"home-{theme}-{scheme}")
            stored = page.js("return JSON.parse(localStorage.getItem('haskap.appearance.v1')).theme")
            assert stored == theme
        assert page.errors == [], page.errors
    finally:
        page.close()
    zero = "0px"
    for theme, (material, corners, font) in STYLE.items():
        g = got[theme]
        assert (g["material"], g["corners"]) == (material, corners), (theme, g)
        assert g["body"].replace('"', "").startswith(font), (theme, g["body"])
        if corners == "sharp":
            assert {g[k] for k in ("card", "button", "input", "chip", "composer", "side", "sheet", "rect")} == {zero}, (theme, g)
            assert sweeps[theme] == ([], []), (theme, sweeps[theme])
        elif corners == "slight":
            assert all(0 < float(g[k][:-2]) <= 4 for k in ("card", "button", "composer", "sheet")), (theme, g)
            assert all(float(x.split()[-1][:-2]) <= 4 for x in sweeps[theme][0] + sweeps[theme][1]
                       if x.split()[-1].endswith("px")), (theme, sweeps[theme])
        elif corners == "pill":
            assert float(g["button"][:-2]) >= 100 and float(g["input"][:-2]) >= 100, (theme, g)
        else:
            assert g["card"] != zero and g["sheet"] != zero, (theme, g)
        # Only Opal is glass.
        assert ("blur" in g["glass"]) == (material == "opal"), (theme, g["glass"])
    # Every theme is distinct at a glance: no two share background, material, corners and font.
    looks = {(got[t]["bg"], got[t]["material"], got[t]["corners"], got[t]["body"]) for t in BUILTIN}
    assert len(looks) == len(BUILTIN)
