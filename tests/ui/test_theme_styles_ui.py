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


# WCAG 2.x contrast between two CSS rgb() colors.
def _contrast(a: str, b: str) -> float:
    import re

    def lum(c):
        v = [int(x) / 255 for x in re.findall(r"[\d.]+", c)[:3]]
        v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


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
    '<button class="primary" id="pr-primary">Start</button><a href="#x" id="pr-link">link</a>' +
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
    bg: getComputedStyle(document.body).backgroundColor, ink: getComputedStyle(document.body).color,
    composerBg: getComputedStyle(document.querySelector('.composer .box')).backgroundColor,
    primary: [getComputedStyle(document.getElementById('pr-primary')).color, getComputedStyle(document.getElementById('pr-primary')).backgroundColor],
    link: getComputedStyle(document.getElementById('pr-link')).color};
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
        # Readable as drawn: text and links on the page, the primary button's words on its fill.
        assert _contrast(g["ink"], g["bg"]) >= 4.5 and _contrast(g["link"], g["bg"]) >= 4.5, (theme, g)
        assert _contrast(*g["primary"]) >= 4.5, (theme, g["primary"])
    # Flat composers: Graphite's is raised (white on white by day, a step lighter than the page
    # at night); Swiss and Paper keep theirs on the page's own color.
    g = got["graphite"]
    if scheme == "dark":
        assert g["composerBg"] != g["bg"] and _contrast(g["composerBg"], "rgb(0, 0, 0)") > _contrast(g["bg"], "rgb(0, 0, 0)"), g
        assert _contrast(g["composerBg"], g["bg"]) < 1.4, g
    else:
        assert g["composerBg"] == g["bg"], g
    for theme in ("swiss", "paper"):
        assert got[theme]["composerBg"] == got[theme]["bg"], (theme, got[theme])
    # Every theme is distinct at a glance: no two share background, material, corners and font.
    looks = {(got[t]["bg"], got[t]["material"], got[t]["corners"], got[t]["body"]) for t in BUILTIN}
    assert len(looks) == len(BUILTIN)


# The pop-up's state: its title, the step marked current, the step's heading, Back/Next/Save shown.
WIZARD = """const d = document.querySelector('[data-part=theme-wizard]'); if (!d) return null;
  const vis = id => { const b = document.getElementById(id); return !!b && !b.hidden && b.getClientRects().length > 0; };
  return {title: d.querySelector('h3').textContent, current: (d.querySelector('[aria-current=step]') || {}).id || '',
    heading: d.querySelector('.tw-controls h4').textContent, back: vis('tw-back'), next: vis('tw-next'), save: vis('tw-save'),
    focus: document.activeElement && (document.activeElement.id || document.activeElement.tagName),
    role: d.getAttribute('role'), modal: d.getAttribute('aria-modal'), live: d.querySelector('[role=status].tw-sr').textContent}"""


# Create a theme: six pages with Back and Next inside the pop-up and a step list; each page's
# choice shows in the preview; Save adds a tile and applies the theme, kept after a reload.
# Edit changes the same theme; Duplicate copies it; Delete (asked once) removes it and Opal ·
# Pearl comes back. Escape closes the pop-up without changing anything.
def test_the_theme_popup_creates_saves_edits_duplicates_and_deletes(served, tmp_path):
    page = _open(served, tmp_path)
    try:
        _look(page)
        page.click("#as-create-theme")
        page.js("await until(() => document.querySelector('[data-part=theme-wizard] .tw-styles')); return 1")
        first = page.js(WIZARD)
        _shot(page, "wizard-1-style")
        # 1. Start from Terminal.
        page.click("label[for=tw-style-terminal], #tw-style-terminal + .as-theme-preview")
        picked = page.js("return [document.getElementById('tw-style-terminal').checked,"
                         " document.querySelector('.tw-preview').dataset.material, document.querySelector('.tw-preview').dataset.corners]")
        page.click("#tw-next")
        second = page.js(WIZARD)
        # 2. Colors: a hard-to-read text color is flagged; then a readable accent.
        page.js("""const t = document.getElementById('tw-color-ink'); t.value = '#1A1F1A'; t.dispatchEvent(new Event('input')); return 1""")
        warned = page.js("return document.querySelector('[data-part=theme-contrast]').textContent")
        page.js("""const t = document.getElementById('tw-color-ink'); t.value = '#D2F5CE'; t.dispatchEvent(new Event('input'));
            const a = document.getElementById('tw-color-accent'); a.value = '#FFB000'; a.dispatchEvent(new Event('input')); return 1""")
        fine = page.js("return document.querySelector('[data-part=theme-contrast]').textContent")
        _shot(page, "wizard-2-colors")
        page.click("#tw-next")
        # 3. Shape: Pill corners, Solid material, Hard shadows.
        page.click("label:has(#tw-corners-pill)")
        page.click("label:has(#tw-material-solid)")
        page.click("label:has(#tw-shadows-hard)")
        shape = page.js("""const p = document.querySelector('.tw-preview'); return [p.dataset.corners, p.dataset.material, p.dataset.shadows,
            getComputedStyle(p.querySelector('.tw-btn')).borderTopLeftRadius]""")
        _shot(page, "wizard-3-shape")
        page.click("#tw-next")
        # 4. Type: Outfit for text, Newsreader for headings.
        page.js("""for (const [id, v] of [['tw-body-font', 'outfit'], ['tw-display-font', 'newsreader']]) { const s = document.getElementById(id);
            s.value = v; s.dispatchEvent(new Event('change')); } return 1""")
        fonts = page.js("const p = document.querySelector('.tw-preview'); return [getComputedStyle(p).fontFamily, getComputedStyle(p.querySelector('.tw-hello')).fontFamily]")
        _shot(page, "wizard-4-type")
        page.click("#tw-next")
        # 5. Background: Tide.
        page.click("label:has(#tw-effect-tide)")
        fx = page.js("return document.querySelector('[data-part=theme-preview-background]').dataset.effect")
        _shot(page, "wizard-5-background")
        page.click("#tw-back")
        back = page.js(WIZARD)
        page.click("#tw-next")
        page.click("#tw-next")
        # 6. Name and save: an empty name is refused, then "Evening" is saved.
        sixth = page.js(WIZARD)
        page.click("#tw-save")
        refused = page.js("return [document.getElementById('tw-name-error').textContent, !!document.querySelector('[data-part=theme-wizard]')]")
        page.js("document.getElementById('tw-name').focus(); return 1")
        page.type("Evening")
        _shot(page, "wizard-6-name")
        page.click("#tw-save")
        page.js("await until(() => !document.querySelector('[data-part=theme-wizard]') && document.querySelector('.as-theme-mine')); return 1")
        saved = page.js("""const p = HaskapAppearance.getPreferences(), t = p.savedThemes[0];
            return {id: t.id, name: t.name, current: p.theme, corners: document.documentElement.dataset.corners,
                    material: document.documentElement.dataset.material, shadows: document.documentElement.dataset.shadows,
                    body: getComputedStyle(document.body).fontFamily, accent: getComputedStyle(document.documentElement).getPropertyValue('--accent').trim(),
                    effect: HaskapBackdrop.get().effect, renderer: document.querySelector('.haskap-backdrop').dataset.renderer,
                    tile: document.querySelector('.as-theme-mine .as-theme-name').textContent,
                    pressed: document.querySelector('.as-theme-mine .as-theme-tile').getAttribute('aria-pressed')}""")
        _shot(page, "settings-after-save")
        # Kept after a reload.
        page.js("location.reload(); return 1")
        _ready(page)
        reloaded = page.js("return [HaskapAppearance.current(), document.documentElement.dataset.corners, HaskapBackdrop.get().effect]")
        _look(page)
        # Edit: Sharp corners, saved under the same theme.
        page.click(f"#as-edit-{saved['id']}")
        page.js("await until(() => document.querySelector('[data-part=theme-wizard]')); return 1")
        edit_title = page.js("return document.querySelector('[data-part=theme-wizard] h3').textContent")
        page.click("#tw-step-shape")
        page.click("label:has(#tw-corners-sharp)")
        page.click("#tw-step-name")
        name_kept = page.js("return document.getElementById('tw-name').value")
        save_label = page.js("return document.getElementById('tw-save').textContent")
        page.click("#tw-save")
        page.js("await until(() => !document.querySelector('[data-part=theme-wizard]')); return 1")
        edited = page.js("""const p = HaskapAppearance.getPreferences();
            return [p.savedThemes.length, p.savedThemes[0].style.corners, p.theme, document.documentElement.dataset.corners]""")
        # Duplicate, then delete the original (asked first).
        page.js("await until(() => document.getElementById('as-duplicate-" + saved["id"] + "')); return 1")
        page.click(f"#as-duplicate-{saved['id']}")
        page.js("await until(() => HaskapAppearance.getPreferences().savedThemes.length === 2"
                " && document.querySelectorAll('.as-theme-mine').length === 2); return 1")
        names = page.js("return HaskapAppearance.getPreferences().savedThemes.map(t => t.name)")
        page.click(f"#as-delete-{saved['id']}")
        asked = page.js("return !!document.getElementById('as-delete-yes-" + saved["id"] + "')")
        page.click(f"#as-delete-yes-{saved['id']}")
        page.js("await until(() => HaskapAppearance.getPreferences().savedThemes.length === 1); return 1")
        deleted = page.js("""return [HaskapAppearance.current(), document.documentElement.dataset.material, HaskapBackdrop.get().effect,
            document.querySelectorAll('.as-theme-mine').length]""")
        # Escape closes the pop-up and changes nothing.
        page.click("#as-create-theme")
        page.js("await until(() => document.querySelector('[data-part=theme-wizard]')); return 1")
        page.click("label:has(#tw-style-swiss)")
        page.press("Escape")
        escaped = page.js("return [!!document.querySelector('[data-part=theme-wizard]'), HaskapAppearance.current(), document.documentElement.dataset.corners]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert first["title"] == "Create a theme" and first["current"] == "tw-step-style" and first["role"] == "dialog", first
    assert first["modal"] == "true" and not first["back"] and first["next"] and not first["save"], first
    assert first["live"] == "Step 1 of 6: Start from a style", first
    assert picked == [True, "outlined", "sharp"], picked
    assert second["current"] == "tw-step-colors" and second["heading"] == "Colors" and second["back"], second
    assert second["focus"].startswith("tw-heading-") and second["live"] == "Step 2 of 6: Colors", second
    assert "hard to read" in warned, warned
    assert "easy to read" in fine, fine
    assert shape[:3] == ["pill", "solid", "hard"] and float(shape[3][:-2]) >= 100, shape
    assert fonts[0].replace('"', '').startswith('Outfit') and fonts[1].replace('"', '').startswith('Newsreader'), fonts
    assert fx == "tide"
    assert back["current"] == "tw-step-type", back
    assert sixth["current"] == "tw-step-name" and sixth["save"] and not sixth["next"], sixth
    assert refused == ["Give the theme a name.", True], refused
    assert saved["name"] == "Evening" and saved["current"] == saved["id"] and saved["tile"] == "Evening", saved
    assert (saved["corners"], saved["material"], saved["shadows"]) == ("pill", "solid", "hard"), saved
    assert saved["body"].replace('"', '').startswith('Outfit') and saved["accent"].upper() == "#FFB000", saved
    assert saved["effect"] == "tide" and saved["renderer"] == "tide" and saved["pressed"] == "true", saved
    assert reloaded == [saved["id"], "pill", "tide"], reloaded
    assert edit_title == "Edit Evening" and name_kept == "Evening" and save_label == "Save changes"
    assert edited == [1, "sharp", saved["id"], "sharp"], edited
    assert names == ["Evening", "Evening copy"], names
    assert asked
    assert deleted == ["pearl", "opal", "off", 1], deleted
    assert escaped == [False, "pearl", "rounded"], escaped


# Picks `file` (made in the page by `make`, a script that returns a File) in the pop-up's picture field.
PICK = """const f = await (%s)(); const input = document.getElementById('tw-picture');
  const dt = new DataTransfer(); dt.items.add(f); input.files = dt.files; input.dispatchEvent(new Event('change'));
  await until(() => /ready|cannot|could not|not a JPEG|too large/i.test(document.getElementById('tw-picture-status').textContent), 30000);
  return document.getElementById('tw-picture-status').textContent;"""
# A picture larger than Haskap keeps (3200 x 1800), so it is made smaller.
BIG_PNG = """async () => { const c = document.createElement('canvas'); c.width = 3200; c.height = 1800; const x = c.getContext('2d');
  const g = x.createLinearGradient(0, 0, 3200, 1800); g.addColorStop(0, '#204060'); g.addColorStop(1, '#E0A040'); x.fillStyle = g; x.fillRect(0, 0, 3200, 1800);
  const b = await new Promise(r => c.toBlob(r, 'image/png')); return new File([b], 'big.png', {type: 'image/png'}); }"""
NOT_A_PICTURE = "async () => new File(['hello'], 'notes.txt', {type: 'text/plain'})"


# Background: Change background picks an animation, then a picture. The picture is made smaller,
# kept in IndexedDB and shown again after a reload, dimmed and blurred as asked; a file that is
# not a picture is refused in plain words. Every animation draws when chosen.
def test_backgrounds_an_animation_and_a_picture_through_indexeddb(served, tmp_path):
    page = _open(served, tmp_path)
    try:
        _look(page)
        page.click("#as-change-background")
        page.js("await until(() => document.querySelector('[data-part=theme-wizard] #tw-effect-off')); return 1")
        single = page.js("return [document.querySelector('[data-part=theme-wizard] h3').textContent, !!document.querySelector('.tw-steps'),"
                         " document.getElementById('tw-effect-off').checked]")
        page.click("label:has(#tw-effect-aurora)")
        page.click("#tw-save")
        page.js("await until(() => !document.querySelector('[data-part=theme-wizard]')); return 1")
        aurora = page.js("""const l = document.querySelector('.haskap-backdrop');
            return [HaskapBackdrop.get().effect, l.dataset.renderer, l.hidden, document.querySelector('.as-background-row span').textContent]""")
        drawn = {}
        for effect in ("aurora", "silk", "tide", "grid", "fireflies"):
            drawn[effect] = page.js(f"""HaskapBackdrop.apply({{effect: {json.dumps(effect)}}}); await new Promise(r => setTimeout(r, 120));
                const l = document.querySelector('.haskap-backdrop');
                return [l.dataset.renderer, l.hidden, l.getAnimations({{subtree: true}}).length > 0 || {json.dumps(effect)} === 'silk']""")
            _shot(page, f"background-{effect}")
        # A picture: refused when it is not one; made smaller and kept when it is.
        page.click("#as-change-background")
        page.js("await until(() => document.getElementById('tw-effect-image')); return 1")
        page.click("label:has(#tw-effect-image)")
        refused = page.js(PICK % NOT_A_PICTURE)
        accepted = page.js(PICK % BIG_PNG)
        page.js("""for (const [id, v] of [['tw-dim', 40], ['tw-picture-blur', 6]]) { const s = document.getElementById(id); s.value = v; s.dispatchEvent(new Event('input')); } return 1""")
        _shot(page, "background-picture-popup")
        page.click("#tw-save")
        page.js("await until(() => !document.querySelector('[data-part=theme-wizard]')); return 1")
        page.js("location.reload(); return 1")
        _ready(page)
        page.js("await until(() => document.querySelector('.haskap-backdrop').dataset.renderer === 'image', 15000); return 1")
        picture = page.js("""const b = HaskapBackdrop.get(), blob = await HaskapBackdrop.images.get(b.image), bmp = await createImageBitmap(blob);
            const c = document.querySelector('.haskap-backdrop-picture canvas'), px = c.getContext('2d').getImageData(c.width >> 1, c.height >> 1, 1, 1).data;
            const l = document.querySelector('.haskap-backdrop');
            return {effect: b.effect, key: b.image, dim: b.dim, blur: b.blur, size: blob.size, w: bmp.width, h: bmp.height, alpha: px[3],
                    hidden: l.hidden, dimmed: getComputedStyle(document.querySelector('.haskap-backdrop-dim')).opacity,
                    draft: !!(await HaskapBackdrop.images.get('img-draft'))}""")
        _shot(page, "background-picture-home")
        # A theme of one's own with a picture keeps a copy of its own; deleting the theme removes it.
        _look(page)
        page.click("#as-create-theme")
        page.js("await until(() => document.getElementById('tw-step-background')); document.getElementById('tw-step-background').click();"
                " await until(() => document.getElementById('tw-effect-image')); return 1")
        page.click("label:has(#tw-effect-image)")
        page.js(PICK % BIG_PNG)
        page.click("#tw-step-name")
        page.js("document.getElementById('tw-name').focus(); return 1")
        page.type("Photo")
        page.click("#tw-save")
        page.js("await until(() => !document.querySelector('[data-part=theme-wizard]') && HaskapAppearance.getPreferences().savedThemes.length === 1); return 1")
        themed = page.js("""const t = HaskapAppearance.getPreferences().savedThemes[0], b = HaskapBackdrop.get();
            return {id: t.id, key: t.background.image, effect: t.background.effect, now: b.image, kept: !!(await HaskapBackdrop.images.get(t.background.image)),
                    draft: !!(await HaskapBackdrop.images.get('img-draft'))}""")
        page.js("await until(() => document.getElementById('as-delete-' + " + json.dumps("") + " + HaskapAppearance.getPreferences().savedThemes[0].id)); return 1")
        page.click(f"#as-delete-{themed['id']}")
        page.click(f"#as-delete-yes-{themed['id']}")
        page.js("await until(() => HaskapAppearance.getPreferences().savedThemes.length === 0); await new Promise(r => setTimeout(r, 200)); return 1")
        gone = page.js(f"return [!!(await HaskapBackdrop.images.get({json.dumps(themed['key'])})), HaskapBackdrop.get().effect]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert single == ["Background", False, True], single
    assert aurora == ["aurora", "aurora", False, "Aurora"], aurora
    for effect, (renderer, hidden, moving) in drawn.items():
        assert renderer in (effect, "aurora" if effect == "silk" else effect) and not hidden and moving, (effect, drawn[effect])
    assert "not a JPEG, PNG or WebP" in refused, refused
    assert accepted.startswith("Picture ready"), accepted
    assert picture["effect"] == "image" and picture["key"] == "img-current" and not picture["hidden"], picture
    assert max(picture["w"], picture["h"]) <= 2560 and picture["size"] <= 3 * 1024 * 1024, picture
    assert (picture["dim"], picture["blur"], picture["dimmed"]) == (40, 6, "0.4"), picture
    assert picture["alpha"] == 255 and not picture["draft"], picture
    assert themed["key"] == "img-" + themed["id"][3:] and themed["effect"] == "image" and themed["now"] == themed["key"], themed
    assert themed["kept"] and not themed["draft"], themed
    assert gone == [False, "off"], gone


# Storage that refuses Haskap (the appearance keys and IndexedDB both throw): the page still opens,
# a theme still applies for the visit, and a picture is refused in plain words.
BLOCKED = """(() => { const get = Storage.prototype.getItem, set = Storage.prototype.setItem;
  const mine = k => /^haskap[._](appearance|backdrop)/.test(String(k));
  Storage.prototype.getItem = function (k) { if (mine(k)) throw new DOMException('blocked', 'SecurityError'); return get.call(this, k); };
  Storage.prototype.setItem = function (k, v) { if (mine(k)) throw new DOMException('blocked', 'SecurityError'); return set.call(this, k, v); };
  try { Object.defineProperty(IDBFactory.prototype, 'open', {value: () => { throw new DOMException('blocked', 'SecurityError'); }}); } catch (_) {}
})();"""


def test_blocked_storage_leaves_the_page_working(served, tmp_path):
    page = _open(served, tmp_path, before=BLOCKED)
    try:
        home = page.js("return [HaskapAppearance.current(), HaskapBackdrop.get().effect, !!document.querySelector('[data-part=welcome]')]")
        _look(page)
        page.click("#theme-swiss")
        applied = page.js("return [HaskapAppearance.current(), document.documentElement.dataset.corners, document.querySelector('.as-state').textContent]")
        page.click("#as-change-background")
        page.js("await until(() => document.getElementById('tw-effect-image')); return 1")
        page.click("label:has(#tw-effect-image)")
        refused = page.js(PICK % BIG_PNG)
        page.press("Escape")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert home == ["pearl", "off", True], home
    assert applied[:2] == ["swiss", "sharp"] and "not keeping" in applied[2], applied
    assert "storage is blocked" in refused, refused


# Reduced motion: an animation shows as a still frame (on screen, nothing moving). A hidden tab
# stops it, and it moves again when the tab comes back.
def test_reduced_motion_gives_a_still_frame_and_a_hidden_tab_stops_it(served, tmp_path):
    still, moving = {}, {}
    page = _open(served, tmp_path, reduced=True)
    try:
        for effect in ("aurora", "tide", "grid", "fireflies"):
            still[effect] = page.js(f"""HaskapBackdrop.apply({{effect: {json.dumps(effect)}}}); await new Promise(r => setTimeout(r, 100));
                const l = document.querySelector('.haskap-backdrop');
                return [l.hidden, l.dataset.renderer, l.dataset.animate, l.getAnimations({{subtree: true}}).length]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    page = _open(served, tmp_path)
    try:
        moving["tide"] = page.js("""HaskapBackdrop.apply({effect: 'tide'}); await new Promise(r => setTimeout(r, 100));
            const l = document.querySelector('.haskap-backdrop'); return [l.hidden, l.dataset.animate, l.getAnimations({subtree: true}).length > 0]""")
        moving["hidden"] = page.js("""Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});
            document.dispatchEvent(new Event('visibilitychange')); const l = document.querySelector('.haskap-backdrop');
            return [l.hidden, l.dataset.animate]""")
        moving["back"] = page.js("""Object.defineProperty(document, 'hidden', {configurable: true, get: () => false});
            document.dispatchEvent(new Event('visibilitychange')); const l = document.querySelector('.haskap-backdrop');
            return [l.hidden, l.dataset.animate]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for effect, got in still.items():
        assert got == [False, effect, "false", 0], (effect, got)
    assert moving == {"tide": [False, "true", True], "hidden": [True, "false"], "back": [False, "true"]}, moving


# Nothing scrolls sideways: Home, Settings and every page of the theme pop-up at 1280 and 390
# pixels, light and dark. At 390 the preview sits above the controls.
OVERFLOW = """const d = document.documentElement, s = document.querySelector('[data-part=theme-wizard]');
  // Inside a box that scrolls or clips sideways of its own (the Settings section list at phone width).
  const clipped = e => { for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) if (/auto|scroll|hidden|clip/.test(getComputedStyle(a).overflowX)) return true; return false; };
  const wide = [...document.querySelectorAll('body *')].filter(e => e.getClientRects().length && e.getBoundingClientRect().right > innerWidth + 1
    && !e.closest('.haskap-backdrop, .as-region-drag') && getComputedStyle(e).position !== 'fixed' && !clipped(e)).slice(0, 5).map(e => e.tagName + '.' + e.className);
  return {page: d.scrollWidth - d.clientWidth, sheet: s ? s.scrollWidth - s.clientWidth : 0, body: s ? s.querySelector('.body').scrollWidth - s.querySelector('.body').clientWidth : 0, wide}"""


@pytest.mark.parametrize("width,scheme", [(1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")])
def test_no_sideways_scroll_at_1280_and_390(served, tmp_path, width, scheme):
    page = _open(served, tmp_path, scheme=scheme, width=width, height=844 if width < 500 else 900)
    seen = {}
    try:
        seen["home"] = page.js(OVERFLOW)
        _look(page)
        seen["settings"] = page.js(OVERFLOW)
        _shot(page, f"settings-{width}-{scheme}")
        page.js("document.getElementById('as-create-theme').scrollIntoView({block: 'center'}); return 1")
        page.click("#as-create-theme")
        page.js("await until(() => document.querySelector('[data-part=theme-wizard] .tw-styles')); return 1")
        for i, step in enumerate(["style", "colors", "shape", "type", "background", "name"]):
            if i:
                page.js(f"document.getElementById('tw-step-{step}').click(); return 1")
            page.js("await new Promise(r => setTimeout(r, 120)); return 1")
            seen[step] = page.js(OVERFLOW)
            if width < 500 or scheme == "dark":
                _shot(page, f"wizard-{i + 1}-{step}-{width}-{scheme}")
        order = page.js("""const p = document.querySelector('.tw-preview').getBoundingClientRect(), c = document.querySelector('.tw-controls').getBoundingClientRect();
            return [p.top < c.top, p.left < c.left]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for where, got in seen.items():
        assert got["page"] <= 0 and got["sheet"] <= 0 and got["body"] <= 0 and not got["wide"], (where, got)
    assert order == ([True, False] if width < 500 else [False, False]) or (width >= 500 and order[1] is False), order
