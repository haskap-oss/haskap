# tests/ui/test_theme_styles_ui.py
# Purpose: Checks themes as whole styles in a real Chrome (WebGL on SwiftShader): every built-in
#   theme applies its corners, material and fonts (a Sharp theme leaves no rounded corner on Home or
#   Settings: cards, buttons, the composer, pop-ups, chips, fields, the sidebar and the run graph's
#   nodes); the theme pop-up creates, saves, edits, duplicates and deletes a theme. The background:
#   None by default; the six ready-made ones (Aurora, Silk, Tide, Fog, Clouds, Northern lights) are
#   WebGL shaders that compile, move and draw, in light and dark; a shader's tagged lines are its
#   sliders and colour pickers, live, with Drawing resolution and Frame rate beside them (there is
#   no Every setting); Edit code in Yours opens a shader's code with a live preview and plain
#   compile errors; Duplicate and edit opens the copy's code; the three uploads (a picture, a video or GIF warned about
#   when large, code in the sealed frame that cannot reach Haskap's page or the network); Yours
#   with Rename, Duplicate, Export and Delete (which asks first; there is no Import); Readability (each area of
#   the page in the theme's light or dark look as a whole over the background, no veil); a background
#   is idle (no pointer makes it draw); reduced motion gives a still frame and a hidden tab stops
#   it; an old saved Bokeh or layered animation loads as None; blocked storage leaves the page
#   working. Describe a theme, on the provider stand-in, makes the theme and its background (a
#   compile error fixed on the second try, the folded line under Haskap's name, Use and Adjust),
#   or, asked for just a new background, a background alone kept in Yours with the theme colours
#   unchanged (the Background pop-up has no Describe one). No page scrolls sideways at 1280 or
#   390 pixels.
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
# WebGL in headless Chrome, on its software renderer, for the background shaders.
GL = ("--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader")
ROOT = Path(__file__).resolve().parents[2]
BUILTIN = ["pearl", "ocean", "graphite", "parchment", "swiss", "terminal", "paper", "poster", "blueprint", "neon"]
# What each built-in theme is made of: material, corners, text font family (its first name).
STYLE = {"pearl": ("opal", "rounded", "Geist"), "ocean": ("opal", "rounded", "Geist"),
         "blueprint": ("outlined", "slight", "DM Sans"), "neon": ("solid", "rounded", "Plus Jakarta Sans"),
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
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=width, height=height, extra_args=GL)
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


# Opens Settings, Voice & look and waits for its theme tiles.
def _look(page):
    page.js("location.hash = '#settings/look'; await until(() => document.getElementById('theme-tiles'), 30000);"
            " await new Promise(r => setTimeout(r, 200)); return 1", timeout=60)


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / f"{name}.png")


# Relative luminance (WCAG 2.x) of a CSS rgb() color.
def _lum(c: str) -> float:
    import re

    v = [float(x) / 255 for x in re.findall(r"[\d.]+", c)[:3]]
    v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


# WCAG 2.x contrast between two CSS rgb() colors.
def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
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
    assert [t["name"] for t in tiles][:2] == ["Opal", "Opal · Ocean"]
    assert not any("Opal" in t["name"] for t in tiles[2:]), tiles
    assert [t["pressed"] for t in tiles] == ["true"] + ["false"] * (len(BUILTIN) - 1)
    assert all(t["logo"].split("?")[0] == "/assets/haskap-oss.svg" for t in tiles), tiles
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
    # A real light mode and a real dark mode: no theme is dark in both, or light in both.
    for theme in BUILTIN:
        page_lum = _lum(got[theme]["bg"])
        assert (page_lum > 0.4) if scheme == "light" else (page_lum < 0.12), (theme, scheme, got[theme]["bg"])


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
        page.js("""const t = document.getElementById('tw-color-ink'); t.value = '#E8EDE8'; t.dispatchEvent(new Event('input')); return 1""")
        warned = page.js("return document.querySelector('[data-part=theme-contrast]').textContent")
        page.js("""const t = document.getElementById('tw-color-ink'); t.value = '#0F2A12'; t.dispatchEvent(new Event('input'));
            const a = document.getElementById('tw-color-accent'); a.value = '#8A5A00'; a.dispatchEvent(new Event('input')); return 1""")
        fine = page.js("return document.querySelector('[data-part=theme-contrast]').textContent")
        _shot(page, "wizard-2-colors")
        page.click("#tw-next")
        # 3. Graphs: the colour of each way steps run and of each state (tests/ui/test_graph_colours_ui.py).
        graphs = page.js("return document.querySelectorAll('.tw-controls input[id^=tw-color-]').length")
        _shot(page, "wizard-3-graphs")
        page.click("#tw-next")
        # 4. Shape: Pill corners, Solid material, Hard shadows.
        page.click("label:has(#tw-corners-pill)")
        page.click("label:has(#tw-material-solid)")
        page.click("label:has(#tw-shadows-hard)")
        shape = page.js("""const p = document.querySelector('.tw-preview'); return [p.dataset.corners, p.dataset.material, p.dataset.shadows,
            getComputedStyle(p.querySelector('.tw-btn')).borderTopLeftRadius]""")
        _shot(page, "wizard-4-shape")
        page.click("#tw-next")
        # 5. Type: Outfit for text, Newsreader for headings.
        page.js("""for (const [id, v] of [['tw-body-font', 'outfit'], ['tw-display-font', 'newsreader']]) { const s = document.getElementById(id);
            s.value = v; s.dispatchEvent(new Event('change')); } return 1""")
        fonts = page.js("const p = document.querySelector('.tw-preview'); return [getComputedStyle(p).fontFamily, getComputedStyle(p.querySelector('.tw-brand')).fontFamily]")
        _shot(page, "wizard-5-type")
        page.click("#tw-next")
        # 6. Background: Tide.
        page.click("label:has(#tw-effect-tide)")
        fx = page.js("await until(() => document.querySelector('[data-part=theme-preview-background] canvas')); return document.getElementById('tw-effect-tide').checked ? 'tide' : ''")
        _shot(page, "wizard-7-background")
        page.click("#tw-back")
        back = page.js(WIZARD)
        page.click("#tw-next")
        page.click("#tw-next")
        # 7. Name and save: an empty name is refused, then "Evening" is saved.
        sixth = page.js(WIZARD)
        page.click("#tw-save")
        refused = page.js("return [document.getElementById('tw-name-error').textContent, !!document.querySelector('[data-part=theme-wizard]')]")
        page.js("document.getElementById('tw-name').focus(); return 1")
        page.type("Evening")
        _shot(page, "wizard-7-name")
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
        page.reload()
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
    assert first["live"] == "Step 1 of 7: Start from a style", first
    assert picked == [True, "outlined", "sharp"], picked
    assert second["current"] == "tw-step-colors" and second["heading"] == "Colors" and second["back"], second
    assert second["focus"].startswith("tw-heading-") and second["live"] == "Step 2 of 7: Colors", second
    assert "hard to read" in warned, warned
    assert graphs == 8, graphs
    assert "easy to read" in fine, fine
    assert shape[:3] == ["pill", "solid", "hard"] and float(shape[3][:-2]) >= 100, shape
    assert fonts[0].replace('"', '').startswith('Outfit') and fonts[1].replace('"', '').startswith('Newsreader'), fonts
    assert fx == "tide"
    assert back["current"] == "tw-step-type", back
    assert sixth["current"] == "tw-step-name" and sixth["save"] and not sixth["next"], sixth
    assert refused == ["Give the theme a name.", True], refused
    assert saved["name"] == "Evening" and saved["current"] == saved["id"] and saved["tile"] == "Evening", saved
    assert (saved["corners"], saved["material"], saved["shadows"]) == ("pill", "solid", "hard"), saved
    assert saved["body"].replace('"', '').startswith('Outfit') and saved["accent"].upper() == "#8A5A00", saved
    assert saved["effect"] == "tide" and saved["renderer"] == "shader" and saved["pressed"] == "true", saved
    assert reloaded == [saved["id"], "pill", "tide"], reloaded
    assert edit_title == "Edit Evening" and name_kept == "Evening" and save_label == "Save changes"
    assert edited == [1, "sharp", saved["id"], "sharp"], edited
    assert names == ["Evening", "Evening copy"], names
    assert asked
    assert deleted == ["pearl", "opal", "off", 1], deleted
    assert escaped == [False, "pearl", "rounded"], escaped


# Picks `file` (made in the page by `make`, a script that returns a File) in the file field `id`.
PICK = """const f = await (%s)(); const input = document.getElementById(%s);
  const dt = new DataTransfer(); dt.items.add(f); input.files = dt.files; input.dispatchEvent(new Event('change')); return f.size"""
# A picture larger than Haskap keeps (3200 x 1800), so it is made smaller.
BIG_PNG = """async () => { const c = document.createElement('canvas'); c.width = 3200; c.height = 1800; const x = c.getContext('2d');
  const g = x.createLinearGradient(0, 0, 3200, 1800); g.addColorStop(0, '#204060'); g.addColorStop(1, '#E0A040'); x.fillStyle = g; x.fillRect(0, 0, 3200, 1800);
  const b = await new Promise(r => c.toBlob(r, 'image/png')); return new File([b], 'big.png', {type: 'image/png'}); }"""
NOT_A_PICTURE = "async () => new File(['hello'], 'notes.txt', {type: 'text/plain'})"
# A short real video, recorded in the page from a canvas.
CLIP = """async () => { const c = document.createElement('canvas'); c.width = 160; c.height = 90; const x = c.getContext('2d');
  const r = new MediaRecorder(c.captureStream(30), {mimeType: 'video/webm'}), parts = []; r.ondataavailable = e => parts.push(e.data); r.start();
  for (let i = 0; i < 20; i++) { x.fillStyle = 'hsl(' + i * 18 + ',70%,50%)'; x.fillRect(0, 0, 160, 90); await new Promise(q => setTimeout(q, 30)); }
  r.stop(); await new Promise(q => { r.onstop = q; }); return new File(parts, 'clip.webm', {type: 'video/webm'}); }"""
# A GIF larger than the size warned about (41 MB): warned about, never refused.
BIG_GIF = "async () => new File([new Uint8Array(41e6)], 'big.gif', {type: 'image/gif'})"
# Code of one's own that reports, by message to its parent, what it can reach: it runs, it cannot
# read Haskap's page, and it has no network.
PROBE = """async () => new File([`<canvas id=c></canvas><script>
  const out = {ran: true}; try { out.page = !!parent.document.title; } catch (e) { out.page = false; }
  try { out.cookie = document.cookie; } catch (e) { out.cookie = 'blocked'; }
  fetch('/healthz').then(() => parent.postMessage({probe: {...out, net: true}}, '*'), () => parent.postMessage({probe: {...out, net: false}}, '*'));
  const x = document.getElementById('c').getContext('2d'); (function f(t){ x.fillRect(t % 100, 0, 4, 4); requestAnimationFrame(f); })(0);
<\\/script>`], 'probe.html', {type: 'text/html'})"""
GLSL_FILE = """async () => new File([`// Rings by me.
// @color u_ring "Ring" accent
// @range u_speed "Speed" 0.1 2.0 1.0
void main(){ vec2 uv = gl_FragCoord.xy / u_res; float d = length(uv - 0.5);
  gl_FragColor = vec4(u_ring * (0.5 + 0.5 * sin(d * 40.0 - u_time * u_speed)), 1.0); }`], 'rings.glsl', {type: ''})"""
# Sets the range or select `id` in a pop-up to `value`, as a person does.
SET = """const e = document.getElementById(%s); e.value = %s; e.dispatchEvent(new Event(e.tagName === 'SELECT' ? 'change' : 'input'));
  await new Promise(r => setTimeout(r, 80)); return 1"""
# Counts every WebGL draw in the page (before any script), to see whether a background moves.
COUNT_DRAWS = """(() => { const d = WebGLRenderingContext.prototype.drawArrays;
  WebGLRenderingContext.prototype.drawArrays = function (...a) { window.__draws = (window.__draws || 0) + 1; return d.apply(this, a); }; })();"""
# The page's Yours, as the background module keeps it.
YOURS = "return (await HaskapBackdrop.yours.list()).map(r => ({name: r.name, kind: r.kind, origin: r.origin, size: r.size, id: r.id}))"


def _background_popup(page):
    _look(page)
    page.click("#as-change-background")
    page.js("await until(() => document.querySelector('[data-part=theme-wizard] #tw-effect-off')); return 1")


def _wait_closed(page):
    page.js("await until(() => !document.querySelector('[data-part=theme-wizard]'), 15000); return 1")


# The six ready-made backgrounds, all WebGL shaders: the pop-up lists None and them (Bokeh and
# Make your own are gone), then the person's own files; each compiles, moves and is neither blank
# nor one flat colour, and draws on the page, in light and dark. Use this background applies one.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_six_ready_made_backgrounds_are_shaders(served, tmp_path, scheme):
    page = _open(served, tmp_path, scheme=scheme)
    drawn = {}
    try:
        rendered = page.js("const out = {}; for (const r of HaskapBackdrop.ready()) out[r.id] = await HaskapBackdrop.testRender(r.source); return out", timeout=120)
        for effect in ("aurora", "silk", "tide", "fog", "clouds", "northern"):
            drawn[effect] = page.js(f"""HaskapBackdrop.apply({{effect: {json.dumps(effect)}}});
                await until(() => HaskapBackdrop.state().frameMs > 0, 15000); const l = document.querySelector('.haskap-backdrop'), s = HaskapBackdrop.state();
                return [l.dataset.renderer, l.hidden, l.dataset.animate, s.error, getComputedStyle(l.querySelector('canvas')).display]""", timeout=60)
            _shot(page, f"background-{effect}-{scheme}")
        page.js("HaskapBackdrop.apply({effect: 'off'}); return 1")
        _background_popup(page)
        empty = page.js("""const e = await until(() => document.querySelector('[data-part=background-yours-empty]')), cs = getComputedStyle(e), h = e.querySelector('h3');
            return {cls: e.className, heading: h.textContent, line: e.querySelector('p').textContent, center: cs.textAlign, size: parseFloat(getComputedStyle(h).fontSize), pad: parseFloat(cs.paddingTop),
                    list: document.querySelectorAll('[data-part=background-yours] li').length}""")
        page.js("document.querySelector('[data-part=background-yours]').scrollIntoView({block: 'center'}); return 1")
        _shot(page, f"yours-empty-{scheme}")
        cards = page.js("""return [...document.querySelectorAll('[data-part=theme-wizard] input[name=tw-effect]')]
            .map(i => [i.value, i.closest('label').querySelector('b').textContent])""")
        legends = page.js("return [...document.querySelectorAll('[data-part=theme-wizard] .tw-group > legend')].map(l => l.textContent)")
        page.click("label:has(#tw-effect-clouds)")
        preview = page.js("await until(() => document.querySelector('[data-part=theme-preview-background] canvas')); return document.getElementById('tw-effect-clouds').checked")
        _shot(page, f"background-popup-{scheme}")
        page.click("#tw-save")
        _wait_closed(page)
        used = page.js("await new Promise(r => setTimeout(r, 300)); return [HaskapBackdrop.get().effect, document.querySelector('.haskap-backdrop').dataset.renderer, document.querySelector('.as-background-row span').textContent]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for effect, got in rendered.items():
        assert got["ok"] and got["compiled"] and got["moving"] and not got["blank"] and not got["flat"], (effect, got)
    for effect, got in drawn.items():
        assert got == ["shader", False, "true", "", "block"], (effect, got)
    assert cards == [["off", "None"], ["aurora", "Aurora"], ["silk", "Silk"], ["tide", "Tide"], ["fog", "Fog"], ["clouds", "Clouds"],
                     ["northern", "Northern lights"], ["image", "Your picture"], ["video", "Your video or GIF"], ["code", "Your code"]], cards
    assert legends[:2] == ["Animations", "From your files"] and "Yours" in legends and "Readability" in legends, legends
    assert preview and used == ["clouds", "shader", "Clouds"], used
    # Yours, empty: the Library's empty state, a size smaller.
    assert empty == {"cls": "pcard lib-empty tw-yours-empty", "heading": "No backgrounds yet", "line": "Backgrounds you upload, write or have Haskap make are kept here, on this browser.",
                     "center": "center", "size": 14, "pad": 16, "list": 0}, empty


# A shader's tagged lines are its settings: colour pickers and sliders that change the preview
# live and are kept when the background is used, with Drawing resolution and Frame rate as plain
# sliders. A ready-made background shows only these: there is no Every setting and no code. The
# code of one of Yours opens with Edit code: a compile error is said in plain words (Save is held)
# and Save changes keeps it.
def test_sliders_come_from_the_shaders_tags(served, tmp_path):
    page = _open(served, tmp_path)
    try:
        _look(page)
        page.js("window.__bg = HaskapThemeWizard.openBackground(); await until(() => document.getElementById('tw-effect-tide')); return 1")
        page.click("label:has(#tw-effect-tide)")
        fields = page.js("""await until(() => document.querySelector('[data-part=background-settings]'));
            return [...document.querySelectorAll('[data-part=background-settings] input')].map(i => [i.dataset.setting, i.type, i.closest('label').firstChild.firstChild.textContent])""")
        tags = page.js("return HaskapBackdrop.params(HaskapBackdrop.readySource('tide')).map(p => [p.name, p.kind === 'color' ? 'color' : 'range', p.label])")
        ready_only = page.js("""const o = document.querySelector('[data-part=background-options]');
            return {every: !!document.getElementById('tw-every-setting') || /Every setting/.test(o.textContent), code: !!o.querySelector('textarea'),
                    drawing: [...document.querySelectorAll('[data-part=background-drawing] input')].map(i => [i.id, i.type, i.getAttribute('aria-valuetext') || i.value])}""")
        page.js(SET % (json.dumps("tw-set-u_height"), "1.4"))
        page.js(SET % (json.dumps("tw-set-u_color1"), json.dumps("#ff0000")))
        page.js(SET % (json.dumps("tw-fps"), "2"))
        live = page.js("await until(() => window.__bg.preview() && window.__bg.preview().view); return window.__bg.preview().view.values()")
        fps = page.js("return [window.__bg.reading().fps, document.getElementById('tw-fps').getAttribute('aria-valuetext')]")
        _shot(page, "background-ready-made-settings")
        # Duplicate and edit: the copy in Yours, its code open; compiled as it is written.
        page.click("#tw-duplicate-edit")
        code = page.js("await until(() => document.getElementById('tw-shader-code')); return document.getElementById('tw-shader-code').value === HaskapBackdrop.readySource('tide')")
        page.js("""const a = document.getElementById('tw-shader-code'); a.value = a.value.replace('vec4 c = vec4(0.0);', 'vec4 c = vec4(0.0) + leaf;'); a.dispatchEvent(new Event('input')); return 1""")
        broken = page.js("""await until(() => /did not compile/.test(document.getElementById('tw-shader-said').textContent), 15000);
            return [document.getElementById('tw-shader-said').textContent, document.getElementById('tw-shader-save').disabled]""")
        _shot(page, "background-edit-code-error")
        page.js("""const a = document.getElementById('tw-shader-code'); a.value = a.value.replace(' + leaf', '').replace('0.34, 0.045', '0.40, 0.045'); a.dispatchEvent(new Event('input')); return 1""")
        fixed = page.js("""await until(() => /compiles/.test(document.getElementById('tw-shader-said').textContent), 15000);
            return [document.getElementById('tw-shader-said').textContent, document.getElementById('tw-shader-save').disabled]""")
        page.click("#tw-shader-save")
        copy = page.js("""await until(() => document.getElementById('tw-shader-said').textContent === 'Saved.'); const d = window.__bg.draft().background;
            return {effect: d.effect, name: d.name, values: d.values, checked: document.querySelector('[data-part=background-yours] input:checked').getAttribute('aria-label')}""")
        # Close the editor; Edit code in Yours opens it again.
        page.click("#tw-shader-close")
        closed = page.js("return !document.getElementById('tw-shader-code')")
        page.js("document.querySelector('[data-part=background-yours] button[data-act=edit-code]').click(); return 1")
        again = page.js("await until(() => document.getElementById('tw-shader-code')); return document.getElementById('tw-shader-code').value.includes('0.40, 0.045')")
        _shot(page, "background-edit-code")
        page.click("#tw-save")
        _wait_closed(page)
        used = page.js("await until(() => document.querySelector('.haskap-backdrop').dataset.renderer === 'shader', 20000); const b = HaskapBackdrop.get(), y = await HaskapBackdrop.yours.get(b.item); return {effect: b.effect, values: b.values, fps: b.fps, source: y.source.includes('0.40, 0.045'), origin: y.origin, renderer: document.querySelector('.haskap-backdrop').dataset.renderer}")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert fields == tags and len(fields) == 6, (fields, tags)
    assert ready_only == {"every": False, "code": False, "drawing": [["tw-scale", "range", "50"], ["tw-fps", "range", "30 a second"]]}, ready_only
    assert live == {"u_height": 1.4, "u_color1": "#FF0000"}, live
    assert fps == [60, "60 a second"], fps
    assert code
    assert broken[0].startswith("It did not compile. Line ") and "“leaf” is used but never declared." in broken[0] and broken[1], broken
    assert fixed == ["It compiles and runs.", False], fixed
    assert copy["effect"] == "shader" and copy["name"] == "Tide copy" and copy["values"] == live and copy["checked"] == "Use Tide copy", copy
    assert closed and again
    assert used == {"effect": "shader", "values": live, "fps": 60, "source": True, "origin": "you", "renderer": "shader"}, used


# Duplicate and edit: on a ready-made background it makes an editable copy in Yours, chosen, its
# code open; on one of Yours it copies that one. Duplicate in Yours copies it as it is.
def test_duplicate_and_edit(served, tmp_path):
    page = _open(served, tmp_path)
    try:
        _background_popup(page)
        page.click("label:has(#tw-effect-aurora)")
        page.click("#tw-duplicate-edit")
        first = page.js("""await until(() => document.getElementById('tw-shader-code')); const y = await HaskapBackdrop.yours.list();
            return {names: y.map(r => r.name), kinds: y.map(r => r.kind), editor: document.getElementById('tw-shader-code').value === y[0].source && y[0].source === HaskapBackdrop.readySource('aurora'),
                    checked: document.querySelector('[data-part=background-yours] input:checked').getAttribute('aria-label')}""")
        page.click("#tw-duplicate-edit")
        second = page.js("""await until(async () => (await HaskapBackdrop.yours.list()).length === 2); await new Promise(r => setTimeout(r, 200));
            return {names: (await HaskapBackdrop.yours.list()).map(r => r.name), checked: document.querySelector('[data-part=background-yours] input:checked').getAttribute('aria-label')}""")
        page.js("document.querySelector('[data-part=background-yours] li:last-child button[data-act=duplicate]').click(); return 1")
        third = page.js("await until(async () => (await HaskapBackdrop.yours.list()).length === 3); return (await HaskapBackdrop.yours.list()).map(r => r.name)")
        _shot(page, "background-duplicate-and-edit")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert first == {"names": ["Aurora copy"], "kinds": ["shader"], "editor": True, "checked": "Use Aurora copy"}, first
    assert second == {"names": ["Aurora copy copy", "Aurora copy"], "checked": "Use Aurora copy copy"}, second
    assert sorted(third) == ["Aurora copy", "Aurora copy copy", "Aurora copy copy"], third


# From your files, each with a real upload area: a picture (made smaller, blurred), a video or GIF
# (any size: a large one is warned about and still kept), and code (a file or written here) that
# runs in the sealed frame, unable to reach Haskap's page or the network; a .glsl file is a shader.
def test_the_three_uploads(served, tmp_path):
    page = _open(served, tmp_path)
    try:
        page.js("window.__probe = null; addEventListener('message', e => { if (e.data && e.data.probe) window.__probe = e.data.probe; }); return 1")
        _background_popup(page)
        # Your picture.
        page.click("label:has(#tw-effect-image)")
        zone = page.js("""const z = document.getElementById('tw-picture'); return [z.querySelector('button.primary').textContent, z.querySelector('.tw-note').textContent, z.querySelector('.tw-drop-chosen').hidden]""")
        _shot(page, "upload-picture-empty")
        page.js(PICK % (BIG_PNG, json.dumps("tw-picture-file")))
        picture = page.js("""await until(() => /ready|cannot/.test(document.getElementById('tw-file-status')?.textContent || ''), 30000); const z = document.getElementById('tw-picture');
            return {status: document.getElementById('tw-file-status').textContent, chosen: [...z.querySelectorAll('.tw-drop-chosen b, .tw-drop-chosen .tw-note, .tw-drop-chosen button')].map(n => n.textContent),
                    blur: !!document.getElementById('tw-picture-blur'), dim: !!document.getElementById('tw-dim')}""")
        page.js(SET % (json.dumps("tw-picture-blur"), "6"))
        _shot(page, "upload-picture-chosen")
        # Your video or GIF: a real clip, and a large GIF warned about.
        page.click("label:has(#tw-effect-video)")
        page.js(PICK % (BIG_GIF, json.dumps("tw-video-file")))
        warned = page.js("await until(() => document.querySelector('#tw-size-warning .tw-warn'), 30000); return document.querySelector('#tw-size-warning .tw-warn').textContent")
        page.js(PICK % (CLIP, json.dumps("tw-video-file")))
        video = page.js(r"""await until(() => /Video ready \(/.test(document.getElementById('tw-file-status')?.textContent || '') && document.querySelector('#tw-video .tw-drop-chosen b')?.textContent === 'clip.webm', 30000);
            const v = await until(() => document.querySelector('[data-part=theme-preview-background] video'), 15000);
            return {status: document.getElementById('tw-file-status').textContent, muted: v.muted, loop: v.loop, blur: !!document.getElementById('tw-video-blur')}""")
        _shot(page, "upload-video")
        # Your code: a file that probes what it can reach, in the sealed frame.
        page.click("label:has(#tw-effect-code)")
        page.js(PICK % (PROBE, json.dumps("tw-code-file-file")))
        frame = page.js("""const f = await until(() => document.querySelector('[data-part=theme-preview-background] iframe'), 15000);
            return {sandbox: f.getAttribute('sandbox'), src: new URL(f.src).pathname, pointer: getComputedStyle(f).pointerEvents}""")
        probe = page.js("await until(() => window.__probe, 15000); return window.__probe")
        _shot(page, "upload-code")
        page.click("#tw-save")
        _wait_closed(page)
        on_page = page.js("""let f = await until(() => document.querySelector('.haskap-backdrop-code iframe'), 15000);
            await until(() => HaskapBackdrop.state().reported, 15000); await new Promise(r => setTimeout(r, 300)); const s = HaskapBackdrop.state(); f = document.querySelector(".haskap-backdrop-code iframe");
            return {renderer: document.querySelector('.haskap-backdrop').dataset.renderer, sandbox: f.getAttribute('sandbox'), pointer: getComputedStyle(f).pointerEvents, reported: s.reported, chat: s.tones.chat}""")
        # A .glsl file is a shader; code written here runs in the sealed frame too.
        page.click("#as-change-background")
        page.js("await until(() => document.getElementById('tw-effect-code')); return 1")
        page.click("label:has(#tw-effect-code)")
        page.js(PICK % (GLSL_FILE, json.dumps("tw-code-file-file")))
        page.js("await until(async () => (await HaskapBackdrop.yours.list()).some(r => r.name === 'rings')); await new Promise(r => setTimeout(r, 300)); return 1")
        glsl = page.js("return {settings: [...document.querySelectorAll('[data-part=background-settings] input')].map(i => i.dataset.setting), canvas: !!document.querySelector('[data-part=theme-preview-background] canvas')}")
        page.click("label:has(#tw-effect-code)")
        page.click("#tw-code-run")
        written = page.js("await until(async () => (await HaskapBackdrop.yours.list()).some(r => r.name === 'My code')); return (await HaskapBackdrop.yours.list()).find(r => r.name === 'My code').kind")
        mine = page.js(YOURS)
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert zone == ["Choose a picture", "or drop it here · JPEG, PNG, WebP or AVIF; it stays on this browser", True], zone
    assert picture["status"].startswith("Picture ready") and picture["chosen"][0] == "big.png" and picture["chosen"][-1] == "Replace", picture
    assert picture["chosen"][1].endswith("MB") or picture["chosen"][1].endswith("KB"), picture
    assert picture["blur"] and picture["dim"], picture
    assert warned == "!This 41 MB GIF may slow Haskap on this computer; a video of the same clip is usually much smaller. You can still use it.", warned
    assert video["status"].startswith("Video ready") and video["muted"] and video["loop"] and video["blur"], video
    assert frame == {"sandbox": "allow-scripts", "src": "/background-frame/index.html", "pointer": "none"}, frame
    assert probe["ran"] and probe["page"] is False and probe["net"] is False and probe["cookie"] in ("", "blocked"), probe
    assert on_page["renderer"] == "code" and on_page["sandbox"] == "allow-scripts" and on_page["pointer"] == "none", on_page
    # The sealed frame's helper reported how bright it is (numbers only): a mostly clear canvas
    # over the light page reads as light.
    assert on_page["reported"] is True and on_page["chat"] == "light", on_page
    assert glsl == {"settings": ["u_ring", "u_speed"], "canvas": True}, glsl
    assert written == "code"
    assert sorted((r["name"], r["kind"], r["origin"]) for r in mine) == [
        ("My code", "code", "you"), ("big", "image", "upload"), ("big", "video", "upload"), ("clip", "video", "upload"),
        ("probe", "code", "upload"), ("rings", "shader", "upload")], mine
    assert any(r["kind"] == "video" and r["size"] == 41_000_000 for r in mine), mine


# Yours: what the person made, Haskap made or the person uploaded, kept on this browser: Use,
# Rename, Duplicate, Export as a small file, and Delete, which asks first in the page's own pop-up
# with the size freed (Keep it keeps it); the one in use deleted, None takes its place. There is no
# Import button, file field or copy about importing.
def test_yours_rename_delete_and_export(served, tmp_path):
    page = _open(served, tmp_path)
    try:
        page.js("""const B = HaskapBackdrop; await B.yours.add({name: 'Slow tide lines', kind: 'shader', origin: 'you', source: B.readySource('tide')});
            await new Promise(r => setTimeout(r, 5)); await B.yours.add({name: 'Ember storm', kind: 'shader', origin: 'haskap', source: B.readySource('fog')}); return 1""")
        _background_popup(page)
        rows = page.js("""await until(() => document.querySelectorAll('[data-part=background-yours] li').length === 2);
            return [...document.querySelectorAll('[data-part=background-yours] li')].map(li => [li.querySelector('b').textContent, li.querySelector('.tw-note').textContent, [...li.querySelectorAll('button')].map(b => b.textContent)])""")
        _shot(page, "yours-list")
        page.js("document.querySelector('[data-part=background-yours] li input[aria-label=\"Use Ember storm\"]').click(); return 1")
        page.js("document.querySelector('button[aria-label=\"Rename Ember storm\"]').click(); return 1")
        page.js("await until(() => document.getElementById('tw-rename')); const i = document.getElementById('tw-rename'); i.value = 'Embers'; return 1")
        page.click("#tw-confirm-rename")
        renamed = page.js("await until(() => document.querySelector('button[aria-label=\"Rename Embers\"]')); return (await HaskapBackdrop.yours.list()).map(r => r.name)")
        # Delete asks first, in the page's own pop-up, with the size freed; Keep it keeps it.
        page.js("document.querySelector('button[aria-label=\"Delete Embers\"]').click(); return 1")
        asked = page.js("""const p = await until(() => document.querySelector('[data-part=background-confirm]'));
            return {title: p.querySelector('h3').textContent, text: p.querySelector('.body').textContent, buttons: [...p.querySelectorAll('.foot2 button')].map(b => b.textContent)}""")
        _shot(page, "yours-delete-asks")
        page.click("#tw-keep-it")
        kept = page.js("await until(() => !document.querySelector('[data-part=background-confirm]')); return (await HaskapBackdrop.yours.list()).length")
        # Export: a small file holding it.
        page.js("""window.__exported = null; const click = HTMLAnchorElement.prototype.click, made = URL.createObjectURL;
            URL.createObjectURL = b => { window.__blob = b; return made.call(URL, b); };
            HTMLAnchorElement.prototype.click = function () { if (this.download) { window.__exported = {name: this.download, href: this.href}; return; } return click.call(this); };
            document.querySelector('button[aria-label=\"Export Slow tide lines\"]').click(); return 1""")
        exported = page.js("""const e = await until(() => window.__exported); const text = await window.__blob.text(); window.__file = text;
            const doc = JSON.parse(text); return {name: e.name, size: text.length, haskap: doc.haskap, kind: doc.kind, title: doc.name, source: doc.source === HaskapBackdrop.readySource('tide')}""")
        no_import = page.js("""const p = document.querySelector('[data-part=theme-wizard]');
            return [!!document.getElementById('tw-import'), !!document.getElementById('tw-import-file'), [...p.querySelectorAll('button')].some(b => /import/i.test(b.textContent)),
                    /import/i.test(p.textContent), 'importFile' in HaskapBackdrop.yours]""")
        page.click("#tw-save")
        _wait_closed(page)
        in_use = page.js("await new Promise(r => setTimeout(r, 300)); return [HaskapBackdrop.get().effect, HaskapBackdrop.get().name, document.querySelector('.as-background-row span').textContent]")
        # Deleting the one in use: None takes its place.
        page.click("#as-change-background")
        page.js("await until(() => document.querySelector('button[aria-label=\"Delete Embers\"]')); document.querySelector('button[aria-label=\"Delete Embers\"]').click(); return 1")
        in_use_note = page.js("const p = await until(() => document.querySelector('[data-part=background-confirm]')); return p.querySelector('.body').textContent")
        page.click("#tw-confirm-delete")
        after = page.js("""await until(() => !document.querySelector('button[aria-label=\"Delete Embers\"]')); return [(await HaskapBackdrop.yours.list()).map(r => r.name).sort(),
            document.getElementById('tw-effect-off').checked]""")
        page.click("#tw-save")
        _wait_closed(page)
        page.reload()
        _ready(page)
        reloaded = page.js("return [HaskapBackdrop.get().effect, (await HaskapBackdrop.yours.list()).length]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert rows == [["Ember storm", "Shader · Made by Haskap from your words · 1 KB", ["Rename", "Edit code", "Duplicate", "Export", "Delete"]],
                    ["Slow tide lines", "Shader · Made by you · 1 KB", ["Rename", "Edit code", "Duplicate", "Export", "Delete"]]], rows
    assert renamed == ["Embers", "Slow tide lines"], renamed
    assert asked["title"] == "Delete “Embers”?" and "(1 KB freed)" in asked["text"] and "None takes its place" in asked["text"], asked
    assert asked["buttons"] == ["Keep it", "Delete"] and kept == 2, asked
    assert exported["name"] == "Slow tide lines.haskap-background.json" and exported["haskap"] == "background" and exported["kind"] == "shader", exported
    assert exported["title"] == "Slow tide lines" and exported["source"] and exported["size"] < 8000, exported
    assert no_import == [False, False, False, False, False], no_import
    assert in_use == ["shader", "Embers", "Embers"], in_use
    assert "None takes its place" in in_use_note and after == [["Slow tide lines"], True], after
    assert reloaded == ["off", 1], reloaded


# The page's areas, each with its look (data-tone) and colours, the root's colours, the background
# module's state, and anything in the background layer that paints a colour (a veil or wash).
AREAS = """(() => { const out = {};
  for (const [k, q] of [['side', '.app > .side'], ['hdr', '.app > .main > .hdr'], ['chat', '.app > .main > .chat'], ['composer', '.app > .main > .composer']]) {
    const n = document.querySelector(q), cs = getComputedStyle(n); out[k] = {tone: n.getAttribute('data-tone'), ink: cs.getPropertyValue('--ink').trim(), raised: cs.getPropertyValue('--raised').trim(),
      line: cs.getPropertyValue('--line').trim(), color: cs.color, scheme: cs.colorScheme}; }
  const r = getComputedStyle(document.documentElement); out.root = {ink: r.getPropertyValue('--ink').trim(), raised: r.getPropertyValue('--raised').trim()};
  out.state = HaskapBackdrop.state(); out.veil = !!document.querySelector('.haskap-backdrop-veil');
  out.wash = [...document.querySelector('.haskap-backdrop').children].filter(n => { const cs = getComputedStyle(n);
    return n.className !== 'haskap-backdrop-dim' && cs.display !== 'none' && (cs.backgroundColor !== 'rgba(0, 0, 0, 0)' || cs.backgroundImage !== 'none'); }).map(n => n.className);
  return out; })()"""


# Readability, with no veil: Match text to the background (on by default) gives each area of the
# page (the sidebar, the top bar, the conversation, the composer) the theme's dark look all round
# over a dark background (data-tone and its colours: light text, dark panels) and the light look
# over a light one, in a light or a dark page; nothing paints the page's colour over the
# background. The pop-up's preview does the same. Off, the theme's colours stay exactly as chosen
# and a plain warning says when text is hard to read. Calmer behind the conversation blurs behind
# the messages only, with no colour of its own.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_readability_matches_text_to_the_background(served, tmp_path, scheme):
    page = _open(served, tmp_path, scheme=scheme)
    try:
        # Northern lights: a night sky, dark behind every area.
        page.js("HaskapBackdrop.apply({effect: 'northern'}); await until(() => HaskapBackdrop.state().frameMs > 0 && HaskapBackdrop.state().contrast !== null, 20000);"
                " await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
        night = page.js("return " + AREAS)
        _shot(page, f"readability-dark-background-{scheme}")
        # Clouds: a light sky behind every area.
        page.js("HaskapBackdrop.apply({effect: 'clouds'}); await until(() => HaskapBackdrop.state().tones.chat === 'light', 20000); await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
        day = page.js("return " + AREAS)
        _shot(page, f"readability-light-background-{scheme}")
        page.js("HaskapBackdrop.apply({effect: 'northern'}); await until(() => HaskapBackdrop.state().tones.chat === 'dark', 20000); return 1", timeout=60)
        _background_popup(page)
        switches = page.js("""return [...document.querySelectorAll('[data-part=background-readability] [role=switch]')].map(s => [s.getAttribute('aria-label'), s.getAttribute('aria-checked'), s.classList.contains('set-sw'),
            s.closest('.tw-swrow').firstChild.textContent, document.getElementById(s.getAttribute('aria-describedby')).textContent])""")
        old_copy = page.js("""const t = document.querySelector('[data-part=background-readability]').textContent; return [/veil/i.test(t), !!document.getElementById('tw-veil'), !!document.getElementById('tw-read-auto')]""")
        preview = page.js("""await new Promise(r => setTimeout(r, 600));
            return ['.tw-side', '.tw-main'].map(q => document.querySelector('.tw-preview ' + q).getAttribute('data-tone') || '')""")
        page.click("#tw-read-match")
        warned = page.js("await new Promise(r => setTimeout(r, 400)); const w = document.querySelector('#tw-read-warn'); if (getComputedStyle(document.documentElement).colorScheme !== 'dark' && !matchMedia('(prefers-color-scheme: dark)').matches) await until(() => w.textContent, 15000); return w.textContent")
        page.click("#tw-read-calm")
        _shot(page, f"readability-switches-{scheme}")
        page.click("#tw-save")
        _wait_closed(page)
        off = page.js("""await new Promise(r => setTimeout(r, 2500)); const b = HaskapBackdrop.get(), c = document.querySelector('.haskap-calm'), cs = getComputedStyle(c);
            return {match: b.match, calm: b.calm, areas: """ + AREAS + """, calm_node: {hidden: c.hidden, filter: cs.backdropFilter || cs.webkitBackdropFilter, width: c.getBoundingClientRect().width, bg: cs.backgroundColor}}""")
        _shot(page, f"readability-off-calm-{scheme}")
        assert page.errors == [], page.errors
    finally:
        page.close()
    expect_night = None if scheme == "dark" else "dark"
    for k in ("side", "hdr", "chat", "composer"):
        assert night[k]["tone"] == expect_night and night[k]["ink"].upper() == "#ECEFF1" and night[k]["raised"].upper() == "#24272B" and (night[k]["tone"] is None or night[k]["scheme"] == "dark"), (k, night[k])
        assert _lum(night[k]["color"]) > 0.45, (k, night[k])
        assert day[k]["tone"] == ("light" if scheme == "dark" else None) and day[k]["ink"].upper() == "#222A29" and day[k]["raised"].upper() == "#FBFCFB", (k, day[k])
        assert _lum(day[k]["color"]) < 0.15, (k, day[k])
    # Over the night sky the matched look reads at 4.5 to 1 or better. Clouds' sky is a mid tone:
    # the better look is chosen, and it reads better than the other would.
    assert night["state"]["contrast"] >= 4.5 and day["state"]["contrast"] >= 4.0, (night["state"], day["state"])
    if scheme == "dark":
        assert day["state"]["contrast"] > day["state"]["plain"], day["state"]
    assert night["state"]["tones"]["chat"] == "dark" and day["state"]["tones"]["chat"] == "light"
    assert not night["veil"] and night["wash"] == [] and not day["veil"] and day["wash"] == [], (night["wash"], day["wash"])
    assert switches == [["Match text to the background", "true", True, "Match text to the background",
                         "Text turns light over dark parts of the background and dark over light parts. Each area takes on the theme’s whole dark or light look, so nothing sits on a white block."],
                        ["Calmer behind the conversation", "false", True, "Calmer behind the conversation",
                         "Softly blurs and dims the background behind the messages only. The rest of the page stays vivid."]], switches
    assert old_copy == [False, False, False], old_copy
    assert preview == (["dark", "dark"] if scheme == "light" else ["", ""]), preview
    if scheme == "dark":
        assert warned == "", warned
    else:
        assert warned.startswith("!Text is hard to read over parts of this background (about ") and "4.5 to 1 is the aim" in warned, warned
    assert off["match"] is False and off["calm"] is True, off
    root = off["areas"]["root"]
    for k in ("side", "hdr", "chat", "composer"):
        a = off["areas"][k]
        assert a["tone"] is None and a["ink"] == root["ink"] and a["raised"] == root["raised"], (k, a, root)
    if scheme == "light":
        assert off["areas"]["state"]["plain"] < 4.5, off["areas"]["state"]
    assert off["calm_node"]["hidden"] is False and "blur" in off["calm_node"]["filter"] and off["calm_node"]["width"] > 200, off["calm_node"]
    assert off["calm_node"]["bg"] == "rgba(0, 0, 0, 0)", off["calm_node"]


# Light or dark is chosen in Settings, Voice & look: Match the system, Light or Dark, kept in
# this browser. With a light page over a dark background (Northern lights) the areas take the dark
# look, and so does the page around them: a pop-up opened over it (Change background) is dark too,
# while the body keeps the page's own colour under the background. On a phone the sidebar opens
# in the dark look from its first frame, never white turning dark. All with real clicks.
def test_light_or_dark_and_the_look_around_the_areas(served, tmp_path):
    page = _open(served, tmp_path, scheme="light")
    try:
        _look(page)
        buttons = page.js("return [...document.querySelectorAll('#theme-mode button')].map(b => [b.id, b.textContent, b.getAttribute('aria-pressed')])")
        title = page.js("return document.getElementById('theme-mode').closest('.set-row').querySelector('.set-t').textContent")
        page.click("#theme-mode-dark")
        dark = page.js("return [document.documentElement.getAttribute('data-theme'), getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(), document.getElementById('theme-mode-dark').getAttribute('aria-pressed')]")
        page.js("location.reload(); return 1")
        _ready(page)
        kept = page.js("return document.documentElement.getAttribute('data-theme')")
        _look(page)
        page.click("#theme-mode-system")
        system = page.js("return [document.documentElement.getAttribute('data-theme'), document.getElementById('theme-mode-system').getAttribute('aria-pressed')]")
        page.js("location.hash = '#'; HaskapBackdrop.apply({effect: 'northern'}); await until(() => HaskapBackdrop.state().tones.chat === 'dark', 20000);"
                " await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
        around = page.js("return [document.body.getAttribute('data-tone'), getComputedStyle(document.body).backgroundColor]")
        _background_popup(page)
        popup = page.js("""const n = document.querySelector('[data-part=theme-wizard]'), cs = getComputedStyle(n);
            return {ink: cs.getPropertyValue('--ink').trim(), raised: cs.getPropertyValue('--raised').trim(), color: cs.color}""")
        _shot(page, "dark-background-popup-light-page")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert title == "Light or dark", title
    assert buttons == [["theme-mode-system", "Match the system", "true"], ["theme-mode-light", "Light", "false"], ["theme-mode-dark", "Dark", "false"]], buttons
    assert dark == ["dark", "#141618", "true"], dark
    assert kept == "dark", kept
    assert system == [None, "true"], system
    # The page around the areas is dark; the body keeps the light page's own colour under it.
    assert around[0] == "dark" and _lum(around[1]) > 0.8, around
    assert popup["ink"].upper() == "#ECEFF1" and popup["raised"].upper() == "#24272B" and _lum(popup["color"]) > 0.45, popup

    page = _open(served, tmp_path, scheme="light", width=390, height=844)
    try:
        page.js("HaskapBackdrop.apply({effect: 'northern'}); await until(() => HaskapBackdrop.state().tones.chat === 'dark', 20000);"
                " await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
        page.js("""window.__side = []; const side = document.querySelector('.app > .side'), t0 = performance.now();
            (function tick(){ const cs = getComputedStyle(side); window.__side.push({shown: cs.display !== 'none', ink: cs.getPropertyValue('--ink').trim()});
              if (performance.now() - t0 < 500) requestAnimationFrame(tick); })(); return 1""")
        page.click("#menu")
        page.js("await new Promise(r => setTimeout(r, 600)); return 1")
        frames = page.js("return window.__side")
        _shot(page, "dark-background-phone-drawer")
        assert page.errors == [], page.errors
    finally:
        page.close()
    shown = [f for f in frames if f["shown"]]
    assert shown and all(f["ink"].upper() == "#ECEFF1" for f in shown), frames


# Old saved readability settings (the veil, automatic off, the column) load without error: the
# veil is ignored and automatic off becomes Match off.
def test_old_veil_settings_load(served, tmp_path):
    before = "localStorage.setItem('haskap_backdrop_v1', JSON.stringify({version: 1, effect: 'aurora', auto: false, focus: true, veil: 60}));"
    page = _open(served, tmp_path, before=before)
    try:
        got = page.js("await new Promise(r => setTimeout(r, 400)); const b = HaskapBackdrop.get(); return {effect: b.effect, match: b.match, calm: b.calm, veil: 'veil' in b, el: !!document.querySelector('.haskap-backdrop-veil')}")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert got == {"effect": "aurora", "match": False, "calm": False, "veil": False, "el": False}, got


# A background is idle: it never follows the mouse, a click, a touch or the wheel. Held still
# (paused), no pointer makes it draw again; its layer takes no pointer events.
def test_a_background_is_idle(served, tmp_path):
    page = _open(served, tmp_path, before=COUNT_DRAWS)
    try:
        page.js("HaskapBackdrop.apply({effect: 'fog', paused: true}); await until(() => HaskapBackdrop.state().frameMs > 0, 15000); await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
        before = page.js("return window.__draws")
        for x, y in ((300, 300), (700, 500), (900, 200), (640, 600)):
            page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        page.call("Input.dispatchMouseEvent", type="mousePressed", x=900, y=600, button="left", clickCount=1)
        page.call("Input.dispatchMouseEvent", type="mouseReleased", x=900, y=600, button="left", clickCount=1)
        page.call("Input.dispatchMouseEvent", type="mouseWheel", x=640, y=400, deltaX=0, deltaY=120)
        page.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": 500, "y": 500}])
        page.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        after = page.js("await new Promise(r => setTimeout(r, 400)); return window.__draws")
        layer = page.js("""const l = document.querySelector('.haskap-backdrop');
            return [getComputedStyle(l).pointerEvents, l.hasAttribute('inert'), l.getAttribute('aria-hidden'), !!document.elementFromPoint(1000, 700)?.closest('.haskap-backdrop')]""")
        sources = page.js("return HaskapBackdrop.ready().some(r => /mouse|touch/i.test(r.source)) || /u_mouse|iMouse/.test(HaskapBackdrop.prepare('void main(){}', ''))")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert after == before, (before, after)
    assert layer == ["none", True, "true", False], layer
    assert not sources


# Reduced motion: every ready-made background and a video show one still frame (nothing more
# drawn), the pop-up's preview too. A hidden tab stops it, and it moves again when the tab is back.
def test_reduced_motion_gives_a_still_frame_and_a_hidden_tab_stops_it(served, tmp_path):
    still = {}
    page = _open(served, tmp_path, reduced=True, before=COUNT_DRAWS)
    try:
        for effect in ("aurora", "silk", "tide", "fog", "clouds", "northern"):
            still[effect] = page.js(f"""HaskapBackdrop.apply({{effect: {json.dumps(effect)}}}); await until(() => HaskapBackdrop.state().frameMs > 0, 15000);
                await new Promise(r => setTimeout(r, 200)); const a = window.__draws; await new Promise(r => setTimeout(r, 500));
                const l = document.querySelector('.haskap-backdrop'); return [l.hidden, l.dataset.renderer, l.dataset.animate, window.__draws - a]""", timeout=60)
        _look(page)
        page.js("window.__bg = HaskapThemeWizard.openBackground(); await until(() => document.getElementById('tw-effect-fog')); return 1")
        page.click("label:has(#tw-effect-fog)")
        preview = page.js("await until(() => window.__bg.preview()?.view); await new Promise(r => setTimeout(r, 500)); return [window.__bg.preview().view.running(), document.querySelector('.tw-aside .tw-note').textContent]")
        page.js("window.__bg.close(); return 1")
        video = page.js(f"""const f = await ({CLIP})(); const rec = await HaskapBackdrop.yours.add({{name: 'clip', kind: 'video', origin: 'upload', blob: f}});
            HaskapBackdrop.apply({{effect: 'video', image: rec.media, item: rec.id}}); const v = await until(() => document.querySelector('.haskap-backdrop-media video'), 15000);
            await new Promise(r => setTimeout(r, 500)); return [document.querySelector('.haskap-backdrop').dataset.animate, v.paused]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    page = _open(served, tmp_path, before=COUNT_DRAWS)
    try:
        moving = page.js("""HaskapBackdrop.apply({effect: 'tide'}); await until(() => HaskapBackdrop.state().frameMs > 0, 15000); const a = window.__draws;
            await new Promise(r => setTimeout(r, 500)); const l = document.querySelector('.haskap-backdrop'); return [l.hidden, l.dataset.animate, window.__draws > a]""", timeout=60)
        hidden = page.js("""Object.defineProperty(document, 'hidden', {configurable: true, get: () => true}); document.dispatchEvent(new Event('visibilitychange'));
            await new Promise(r => setTimeout(r, 100)); const a = window.__draws; await new Promise(r => setTimeout(r, 500)); const l = document.querySelector('.haskap-backdrop');
            return [l.hidden, l.dataset.animate, window.__draws - a]""")
        back = page.js("""Object.defineProperty(document, 'hidden', {configurable: true, get: () => false}); document.dispatchEvent(new Event('visibilitychange'));
            const a = window.__draws; await new Promise(r => setTimeout(r, 500)); const l = document.querySelector('.haskap-backdrop'); return [l.hidden, l.dataset.animate, window.__draws > a]""")
        paused = page.js("""HaskapBackdrop.apply({paused: true}); await new Promise(r => setTimeout(r, 100)); const a = window.__draws; await new Promise(r => setTimeout(r, 500));
            return [document.querySelector('.haskap-backdrop').dataset.animate, window.__draws - a]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for effect, got in still.items():
        assert got == [False, "shader", "false", 0], (effect, got)
    assert preview[0] is False, preview
    assert video == ["false", True], video
    assert moving == [False, "true", True], moving
    assert hidden == [True, "false", 0], hidden
    assert back == [False, "true", True], back
    assert paused == ["false", 0], paused


# Storage that refuses Haskap (the appearance keys and IndexedDB both throw): the page still opens,
# a theme still applies for the visit, and an upload is refused in plain words.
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
        page.js(PICK % (BIG_PNG, json.dumps("tw-picture-file")))
        refused = page.js("await until(() => /not keeping/.test(document.getElementById('tw-file-status')?.textContent || ''), 30000); return document.getElementById('tw-file-status').textContent")
        empty = page.js("return document.querySelector('[data-part=background-yours-empty]').textContent")
        page.press("Escape")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert home == ["pearl", "off", True], home
    assert applied[:2] == ["swiss", "sharp"] and "not keeping" in applied[2], applied
    assert "storage is blocked" in refused, refused
    assert empty == "No backgrounds yetBackgrounds you upload, write or have Haskap make are kept here, on this browser.", empty


# A background saved before Bokeh and the layered "Make your own" were removed (Bokeh in use, an
# animation of layers or Rain on glass in themes of one's own) loads as None: no error, the rest of
# the saved choice kept; a theme with Tide keeps it.
OLD_SAVED = """(() => { if (localStorage.getItem('haskap_backdrop_v1')) return;
  localStorage.setItem('haskap_backdrop_v1', JSON.stringify({version: 1, effect: 'bokeh', intensity: 0.4, speed: 30, paused: true, colors: ['#112233', '#445566', '#778899']}));
  const theme = (id, name, background) => ({id, name, colors: {light: {}, dark: {}}, style: {}, text: {}, material: {}, background});
  localStorage.setItem('haskap.appearance.v1', JSON.stringify({version: 2, theme: 'st-own12345', savedThemes: [
    theme('st-own12345', 'Embers', {effect: 'custom', intensity: 0.3, custom: {name: 'Embers', layers: [{kind: 'blobs', colors: ['#FF8800'], count: 4}]}}),
    theme('st-old12345', 'Old rain', {effect: 'rain', intensity: 0.3}), theme('st-bok12345', 'Discs', {effect: 'bokeh'}),
    theme('st-tid12345', 'Waves', {effect: 'tide', colors: ['#224466', '#335577', '#446688']})]}));
})();"""


def test_old_saved_bokeh_and_custom_load_as_none(served, tmp_path):
    page = _open(served, tmp_path, before=OLD_SAVED)
    try:
        loaded = page.js("""const b = HaskapBackdrop.get(), ts = HaskapAppearance.getPreferences().savedThemes;
            return {effect: b.effect, paused: b.paused, custom: 'custom' in b, themes: ts.map(t => [t.name, t.background.effect]), tide: ts[3].background.values,
                    hidden: document.querySelector('.haskap-backdrop').hidden, renderer: document.querySelector('.haskap-backdrop').dataset.renderer}""")
        _look(page)
        row = page.js("return document.querySelector('.as-background-row span').textContent")
        page.click("#as-change-background")
        page.js("await until(() => document.getElementById('tw-effect-off')); return 1")
        chosen = page.js("return [document.getElementById('tw-effect-off').checked, !document.getElementById('tw-effect-bokeh'), !document.getElementById('tw-effect-custom')]")
        page.js("document.getElementById('tw-cancel').click(); await until(() => !document.querySelector('[data-part=theme-wizard]')); return 1")
        applied = page.js("""HaskapAppearance.choose('st-tid12345'); await new Promise(r => setTimeout(r, 300)); const t = HaskapBackdrop.get().effect;
            HaskapAppearance.choose('st-own12345'); await new Promise(r => setTimeout(r, 150)); return [t, HaskapAppearance.current(), HaskapBackdrop.get().effect]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert loaded == {"effect": "off", "paused": True, "custom": False, "themes": [["Embers", "off"], ["Old rain", "off"], ["Discs", "off"], ["Waves", "tide"]],
                      "tide": {"u_color1": "#224466", "u_color2": "#335577", "u_color3": "#446688"}, "hidden": True, "renderer": "off"}, loaded
    assert row == "None", row
    assert chosen == [True, True, True], chosen
    assert applied == ["tide", "st-own12345", "off"], applied


# Nothing scrolls sideways: Home, Settings and every page of the theme pop-up (the background page
# with a shader's code open to edit, and Your code with its editor) at 1280 and 390 pixels, light and dark. At
# 390 the preview sits above the controls.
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
            if step == "background":
                # A shader with its code open to edit (Duplicate and edit), then Your code with its editor.
                page.click("label:has(#tw-effect-fog)")
                page.js("await until(() => document.getElementById('tw-duplicate-edit')); document.getElementById('tw-duplicate-edit').click();"
                        " await until(() => document.getElementById('tw-shader-code')); await new Promise(r => setTimeout(r, 150)); return 1")
                seen["edit-code"] = page.js(OVERFLOW)
                page.click("label:has(#tw-effect-code)")
                page.js("await until(() => document.getElementById('tw-code-text')); await new Promise(r => setTimeout(r, 150)); return 1")
                seen["your-code"] = page.js(OVERFLOW)
                if width < 500 or scheme == "dark":
                    _shot(page, f"wizard-your-code-{width}-{scheme}")
        order = page.js("""const p = document.querySelector('.tw-preview').getBoundingClientRect(), c = document.querySelector('.tw-controls').getBoundingClientRect();
            return [p.top < c.top, p.left < c.left]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for where, got in seen.items():
        assert got["page"] <= 0 and got["sheet"] <= 0 and got["body"] <= 0 and not got["wide"], (where, got)
    assert order == ([True, False] if width < 500 else [False, False]) or (width >= 500 and order[1] is False), order



# Every variant of every theme (the dots under its tile), applied by its dot, reads in light and
# dark: text, links and the primary button's words; the dot says it is chosen.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_variant_reads_in_light_and_dark(served, tmp_path, scheme):
    page = _open(served, tmp_path, scheme=scheme)
    got = {}
    try:
        _look(page)
        dots = page.js("return [...document.querySelectorAll('.as-variant-dot')].map(d => [d.dataset.theme, d.dataset.variant, d.getAttribute('aria-label')])")
        per = {}
        for theme, variant, _label in dots:
            per.setdefault(theme, []).append(variant)
        _shot(page, f"variant-dots-{scheme}")
        for theme, variant, label in dots:
            page.js(f"document.getElementById('variant-{theme}-{variant}').click(); return 1")
            got[(theme, variant)] = page.js(f"""await until(() => HaskapAppearance.current() === {json.dumps(theme)} && HaskapAppearance.variant() === {json.dumps(variant)});
                const b = document.createElement('button'); b.className = 'primary'; b.textContent = 'Go'; const a = document.createElement('a'); a.href = '#x'; a.textContent = 'link';
                document.body.append(b, a); const out = {{bg: getComputedStyle(document.body).backgroundColor, ink: getComputedStyle(document.body).color,
                  link: getComputedStyle(a).color, primary: [getComputedStyle(b).color, getComputedStyle(b).backgroundColor],
                  pressed: document.getElementById('variant-{theme}-{variant}').getAttribute('aria-pressed'),
                  current: document.querySelector('.as-theme-current').textContent}}; b.remove(); a.remove(); return out""")
        page.js("document.getElementById('variant-graphite-blue').click(); await until(() => HaskapAppearance.variant() === 'blue'); return 1")
        _shot(page, f"variant-graphite-blue-{scheme}")
        stored = page.js("const p = JSON.parse(localStorage.getItem('haskap.appearance.v1')); return [p.theme, p.variant]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert sorted(per) == sorted(BUILTIN) and all(3 <= len(v) <= 5 and v[0] == "base" for v in per.values()), per
    for key, g in got.items():
        assert _contrast(g["ink"], g["bg"]) >= 4.5 and _contrast(g["link"], g["bg"]) >= 4.5, (key, g)
        assert _contrast(*g["primary"]) >= 4.5 and g["pressed"] == "true", (key, g)
        assert (_lum(g["bg"]) > 0.4) if scheme == "light" else (_lum(g["bg"]) < 0.15), (key, g)
    # A variant changes the look: the accent differs from the theme's own.
    for theme, variants in per.items():
        accents = {got[(theme, v)]["primary"][1] for v in variants}
        bgs = {got[(theme, v)]["bg"] for v in variants}
        assert len(accents) + len(bgs) - 1 >= len(variants), (theme, accents, bgs)
    assert got[("graphite", "blue")]["current"] == "In use: Graphite · Blue"
    assert stored == ["graphite", "blue"]


# Opal at night: the glass panels (sidebar, composer, a pop-up) keep a visible edge and blur, and
# every text on them reads: light text on the dark glass, never white on white or black on black.
OPAL_DARK = """const blend = (el) => { const rgba = s => { const a = s.match(/[\\d.]+/g).map(Number); return [a[0], a[1], a[2], a[3] ?? 1]; };
    let layers = []; for (let e = el; e; e = e.parentElement) layers.unshift(rgba(getComputedStyle(e).backgroundColor));
    const c = layers.reduce((b, f) => [0, 1, 2].map(i => f[i] * f[3] + b[i] * (1 - f[3])), [0, 0, 0]);
    return 'rgb(' + c.map(Math.round).join(', ') + ')'; };
  const s = sheet('Probe', 'set-pop'), sh = s.wrap.querySelector('.sheet'); sh.querySelector('.body').append(Object.assign(document.createElement('p'), {textContent: 'Words'}));
  const side = document.querySelector('.side'), box = document.querySelector('.composer .box'), ta = document.querySelector('.composer textarea');
  const sideText = side.querySelector('.mainnav a') || side;
  const out = {side: [getComputedStyle(sideText).color, blend(side)], composer: [getComputedStyle(ta).color, blend(box)],
    sheet: [getComputedStyle(sh.querySelector('.body p')).color, blend(sh)],
    sideShadow: getComputedStyle(side).boxShadow, boxShadow: getComputedStyle(box).boxShadow,
    blur: getComputedStyle(side).backdropFilter, bg: getComputedStyle(document.body).backgroundColor};
  s.close(); return out;"""


def test_opal_works_in_dark_mode(served, tmp_path):
    page = _open(served, tmp_path, scheme="dark")
    got = {}
    try:
        for theme in ("pearl", "ocean"):
            page.js(f"HaskapAppearance.choose({json.dumps(theme)}); location.hash = '';"
                    " await until(() => document.querySelector('[data-part=welcome]')); await new Promise(r => setTimeout(r, 200)); return 1")
            got[theme] = page.js(OPAL_DARK)
            _shot(page, f"opal-dark-{theme}")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for theme, g in got.items():
        assert _lum(g["bg"]) < 0.05, (theme, g)
        for part in ("side", "composer", "sheet"):
            fg, bg = g[part]
            assert _contrast(fg, bg) >= 4.5 and _lum(fg) > _lum(bg), (theme, part, g[part])
        assert "blur" in g["blur"], (theme, g)
        # The glass edge at night: a fine light line inset all round (--chrome-line).
        assert "inset" in g["sideShadow"] and "inset" in g["boxShadow"], (theme, g)


# The provider stand-in for Describe a theme (never a live model), the proxy's upstreams pointed at
# it and Haskap's connection given. Returns: the stand-in (its script set by the test).
def _stand_in(monkeypatch):
    from harness.runtime import credentials, provider_keys
    from harness.runtime import proxy as proxy_mod
    from harness.ui import theme_maker
    from tests.support import provider_standin
    from tests.ui.test_theme_maker import MODEL

    srv = provider_standin.start()
    for k, v in srv.upstream().items():
        monkeypatch.setitem(proxy_mod.UPSTREAM, k, v)
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    monkeypatch.setattr(credentials, "_SECRETS", dict(credentials._SECRETS))
    credentials.apply_saved_provider_keys()
    monkeypatch.setattr(theme_maker, "connection", lambda state: (MODEL, ""))
    return srv


# Describe a theme, on the provider stand-in: Settings' Describe a theme opens its own small
# pop-up (Create a theme has no description box); an answer that is not a theme is refused in plain
# words. The next one brings the theme and a background shader that does not compile: the page
# sends the error back, the model fixes it on the second try, a few frames are test-rendered, and
# Haskap's steps fold to one line directly under its name, aligned left ("Worked for N s · made the
# theme and its background · fixed 1 error"); then the theme's colours, the preview with the shader
# drawing behind it, and its sliders. A follow-up revises the same shader (its code is sent). Save
# theme keeps the theme with its background, also listed in Yours, and applies both; Adjust it opens
# Create a theme with that background chosen on its Background page, sliders included. With no
# model connected the pop-up says so and opens Models.
def test_describe_a_theme_on_the_stand_in_model(served, tmp_path, monkeypatch):
    from harness.ui import theme_maker
    from tests.ui.test_theme_maker import GOOD, MODEL, SHADER

    srv = _stand_in(monkeypatch)
    broken = SHADER.replace("vec3 col = mix", "vec3 colour = mix", 1)
    low = json.loads(json.dumps(GOOD))
    low["light"]["dim"] = "#C9BFB2"            # pale secondary text on a pale page: fixed
    low["background"] = {"name": "Falling leaves", "shader": broken}
    revised = {**GOOD, "background": {"name": "Falling leaves", "shader": SHADER.replace("0.05 * (1.0", "0.025 * (1.0")}}
    answers = ["Sorry, I can't do JSON today.", json.dumps(low), json.dumps({"name": "Falling leaves", "shader": SHADER}),
               json.dumps(revised), json.dumps(GOOD)]
    srv.script = lambda provider, body, n: {"text": answers[min(n, len(answers) - 1)]}
    page = _open(served, tmp_path)
    try:
        # The optimize pass is checked on its own (below): here a shader is never heavy, whatever
        # the software renderer's speed.
        page.js("HaskapThemeWizard.lighten.heavyMs = 1e9; return 1")
        _look(page)
        page.click("#as-create-theme")
        manual = page.js("await until(() => document.querySelector('[data-part=theme-wizard]')); return !document.getElementById('tw-describe')")
        page.js("document.getElementById('tw-cancel').click(); await until(() => !document.querySelector('[data-part=theme-wizard]')); return 1")
        page.click("#as-describe-theme")
        page.js("await until(() => document.querySelector('[data-part=theme-describe-pop]') && document.activeElement && document.activeElement.id === 'tw-describe'); return 1")
        opening = page.js("""const h = document.querySelector('[data-part=theme-describe-hello]'), bar = document.getElementById('tw-describe');
            return {text: h.textContent, below: bar.getBoundingClientRect().top > h.getBoundingClientRect().bottom}""")
        page.type("cozy autumn library")
        page.click("#tw-make")
        refused = page.js("await until(() => document.querySelector('.tw-dmsg.haskap.problem'), 30000); return document.querySelector('.tw-dmsg.haskap.problem').textContent")
        buttons_off = page.js("return [document.getElementById('tw-adjust').disabled, document.getElementById('tw-use-made').disabled]")
        page.type("cozy autumn library")
        page.click("#tw-make")
        made = page.js("""const b = await until(() => document.querySelector('[data-part=theme-describe-made] [data-part=describe-fold]')?.closest('.tw-dbody'), 60000);
            const fold = b.querySelector('[data-part=describe-fold]'), who = b.parentElement.querySelector('.np-who'), f = fold.getBoundingClientRect(), w = who.getBoundingClientRect();
            const p = b.querySelector('.tw-preview');
            return {fold: fold.textContent, first: b.firstElementChild === fold, under: b.previousElementSibling === who, left: Math.round(f.left - w.left), gap: Math.round(f.top - w.bottom),
                    expanded: fold.getAttribute('aria-expanded'), stepsHidden: b.querySelector('[data-part=describe-steps]').hidden,
                    text: fold.nextElementSibling.nextElementSibling.textContent, swatches: b.querySelectorAll('.tw-dswatches span').length,
                    bg: p.style.getPropertyValue('--bg').trim(), canvas: !!p.querySelector('[data-part=theme-preview-background] canvas'),
                    sliders: [...b.querySelectorAll('.tw-dbg input')].map(i => i.id),
                    use: document.getElementById('tw-use-made').textContent, adjust: document.getElementById('tw-adjust').hidden}""", timeout=90)
        _shot(page, "describe-made-folded")
        page.click("[data-part=theme-describe-made] [data-part=describe-fold]")
        steps = page.js("""const b = document.querySelector('[data-part=theme-describe-made] [data-part=describe-steps]');
            return [!b.hidden, document.querySelector('[data-part=describe-fold]').getAttribute('aria-expanded'), [...b.querySelectorAll('li')].map(li => [li.dataset.s, li.querySelector('span').firstChild.textContent, li.querySelector('small')?.textContent || ''])]""")
        _shot(page, "describe-made-steps")
        page.js(SET % (json.dumps("tw-dset-u_speed"), "0.5"))
        # A follow-up revises the same background.
        page.type("slower")
        page.click("#tw-make")
        page.js("await until(() => document.querySelectorAll('[data-part=describe-fold]').length === 2, 60000); return 1", timeout=90)
        second = page.js("const f = document.querySelectorAll('[data-part=describe-fold]')[1]; return [f.textContent.replace(/Worked for \\d+ s/, 'Worked for N s'), f.nextElementSibling.nextElementSibling.textContent]")
        page.click("#tw-use-made")
        page.js("await until(() => !document.querySelector('[data-part=theme-describe-pop]') && HaskapAppearance.getPreferences().savedThemes.length === 1, 15000); return 1")
        saved = page.js("""await new Promise(r => setTimeout(r, 500)); const t = HaskapAppearance.getPreferences().savedThemes[0], b = HaskapBackdrop.get(), y = await HaskapBackdrop.yours.get(t.background.item);
            return {name: t.name, current: HaskapAppearance.current() === t.id, theme: t.background.effect, effect: b.effect, item: b.item === t.background.item, values: t.background.values,
                    yours: y && [y.name, y.origin, y.kind, y.source.includes('0.025 * (1.0')], renderer: document.querySelector('.haskap-backdrop').dataset.renderer,
                    dim: t.colors.light.dim, bg: t.colors.light.background, font: t.text.bodyFont}""")
        _shot(page, "describe-saved")
        # Adjust it: Create a theme with that background chosen on its Background page.
        _look(page)
        page.click("#as-describe-theme")
        page.js("await until(() => document.activeElement && document.activeElement.id === 'tw-describe'); return 1")
        page.type("cozy autumn library")
        page.click("#tw-make")
        page.js("await until(() => !document.getElementById('tw-adjust').disabled, 60000); return 1", timeout=90)
        page.click("#tw-adjust")
        page.js("await until(() => document.querySelector('[data-part=theme-wizard] [aria-current=step]')?.id === 'tw-step-colors', 30000); return 1")
        bar = page.js("return document.querySelector('[data-part=theme-made]').textContent")
        page.click("#tw-step-background")
        adjusted = page.js("""await until(() => document.querySelector('[data-part=background-yours] input:checked'), 15000);
            return {checked: document.querySelector('[data-part=background-yours] input:checked').getAttribute('aria-label'),
                    sliders: [...document.querySelectorAll('[data-part=background-settings] input')].map(i => i.dataset.setting),
                    canvas: !!document.querySelector('[data-part=theme-wizard] [data-part=theme-preview-background] canvas')}""")
        _shot(page, "describe-adjusted-background")
        page.js("document.getElementById('tw-cancel').click(); return 1")
        # No model connected: said, with the way to Models.
        monkeypatch.setattr(theme_maker, "connection", lambda state: ("", "Haskap has no model yet."))
        _look(page)
        page.click("#as-describe-theme")
        page.js("await until(() => document.activeElement && document.activeElement.id === 'tw-describe'); return 1")
        page.type("anything")
        page.click("#tw-make")
        none = page.js("await until(() => document.getElementById('tw-open-models'), 30000); return document.querySelector('.tw-dmsg.haskap.problem').textContent")
        page.click("#tw-open-models")
        opened = page.js("await until(() => location.hash === '#settings/models' && !document.querySelector('[data-part=theme-describe-pop]'), 15000); return location.hash")
        assert page.errors == [], page.errors
    finally:
        page.close()
        srv.shutdown()
    assert manual, "Create a theme has no description box"
    assert opening["text"].startswith("Tell me the look you want") and opening["below"], opening
    assert "a whole theme with a background of its own, or just a new background" in opening["text"] and "—" not in opening["text"], opening
    assert made["use"] == "Use this theme" and made["adjust"] is False, made
    assert "The answer was not a theme Haskap can use: the answer was not JSON" in refused, refused
    assert buttons_off == [True, True], buttons_off
    assert made["fold"].startswith("Worked for ") and made["fold"].endswith(" s · made the theme and its background · fixed 1 error"), made
    assert made["first"] and made["under"] and abs(made["left"]) <= 2 and 0 <= made["gap"] <= 12, made
    assert made["expanded"] == "false" and made["stepsHidden"], made
    assert made["text"] == "Here is “Autumn library”, with a background of its own, “Falling leaves”. I made 1 colour easier to read." and MODEL not in made["text"], made
    assert made["swatches"] == 5 and made["bg"].upper() == GOOD["light"]["background"] and made["canvas"], made
    assert made["sliders"] == ["tw-dset-u_leaf", "tw-dset-u_glow", "tw-dset-u_speed", "tw-dset-u_count"], made
    assert steps[0] and steps[1] == "true", steps
    states = [s[0] for s in steps[2]]
    assert states == ["ok", "ok", "fix", "ok", "ok"], steps
    assert steps[2][2][1] == "Your graphics card found an error and I fixed it" and "“col” is used but never declared." in steps[2][2][2] and steps[2][2][2].endswith("(try 1 of 3)"), steps
    assert steps[2][3][1] == "It compiles" and steps[2][4][1] == "Test-rendered 3 frames" and "frames a second here" in steps[2][4][2], steps
    assert second == ["Worked for N s · revised the background", "Done: the background is revised. The preview shows it now."], second
    assert saved["name"] == "Autumn library" and saved["current"] and saved["theme"] == saved["effect"] == "shader" and saved["item"], saved
    assert saved["values"] == {"u_speed": 0.5} and saved["yours"] == ["Falling leaves", "haskap", "shader", True] and saved["renderer"] == "shader", saved
    assert saved["font"] == "sourceserif" and theme_maker.contrast(saved["dim"], saved["bg"]) >= 4.5, saved
    assert bar.startswith("Made by Haskap from") and "cozy autumn library" in bar, bar
    assert adjusted == {"checked": "Use Falling leaves", "sliders": ["u_leaf", "u_glow", "u_speed", "u_count"], "canvas": True}, adjusted
    assert "Settings, Models" in none and opened == "#settings/models", none
    # Every request reached the stand-in through Haskap's proxy: the theme requests with Haskap's
    # theme rules (a follow-up carrying the earlier words and the background's current code), the
    # fix with the background rules, the shader and the graphics card's error.
    posts = srv.posts
    assert all(x["path"] == "/v1/messages" for x in posts), posts
    systems = [x["body"]["system"] for x in posts]
    texts = [x["body"]["messages"][0]["content"][0]["text"] for x in posts]
    assert systems[:2] == [theme_maker.instructions()] * 2 and systems[2] == theme_maker.background_instructions() and systems[3] == theme_maker.instructions(), systems
    assert texts[:2] == ["Make a theme for: cozy autumn library"] * 2, texts
    assert "“col” is used but never declared." in texts[2] and broken in texts[2], texts[2]
    assert texts[3].startswith("Make a theme for: cozy autumn library. Then: slower") and SHADER in texts[3], texts[3]
    assert texts[4] == "Make a theme for: cozy autumn library", texts[4]


# The theme in use, its colours and the saved themes: what a background alone leaves unchanged.
THEME_NOW = """return {theme: HaskapAppearance.current(), saved: HaskapAppearance.getPreferences().savedThemes.length,
  colors: JSON.stringify(HaskapAppearance.currentLook().colors), corners: document.documentElement.dataset.corners}"""


# The Background pop-up has no Describe one: Describe a theme makes a background alone when that
# is all the person asks for. Asked for "just a new background", Haskap's answer (on the stand-in)
# is a background alone, written, checked and test-rendered; the reply says the theme colours are
# kept, the button says Use this background (with nothing to adjust), and using it keeps it in
# Yours (made by Haskap) and puts it in use, the same as choosing it in Yours, sliders included.
# The theme and its colours are unchanged and no theme is saved.
def test_describe_a_theme_makes_a_background_alone(served, tmp_path, monkeypatch):
    from harness.ui import theme_maker
    from tests.ui.test_theme_maker import SHADER

    srv = _stand_in(monkeypatch)
    srv.script = lambda provider, body, n: {"text": json.dumps({"name": "Ink in water", "shader": SHADER})}
    page = _open(served, tmp_path)
    try:
        page.js("HaskapThemeWizard.lighten.heavyMs = 1e9; return 1")
        _background_popup(page)
        background_page = page.js("""const w = document.querySelector('[data-part=theme-wizard]');
            return {button: !!document.getElementById('tw-describe-background'), words: /Describe one/.test(w.textContent),
                    legends: [...w.querySelectorAll('[data-step=background] legend')].map(l => l.textContent)}""")
        _shot(page, "background-page")
        page.js("document.getElementById('tw-cancel').click(); return 1")
        _wait_closed(page)
        before = page.js(THEME_NOW)
        page.click("#as-describe-theme")
        page.js("await until(() => document.querySelector('[data-part=theme-describe-pop]') && document.activeElement?.id === 'tw-describe'); return 1")
        page.type("just a new background, keep my colours: ink slowly spreading in water")
        page.click("#tw-make")
        made = page.js("""const f = await until(() => document.querySelector('[data-part=describe-fold]'), 60000), b = f.closest('.tw-dbody');
            return {fold: f.textContent.replace(/Worked for \\d+ s/, 'Worked for N s'), text: f.nextElementSibling.nextElementSibling.textContent,
                    colours: b.querySelector('[data-part=describe-colours]').textContent, preview: b.querySelector('.tw-preview').getAttribute('aria-label'),
                    canvas: !!b.querySelector('[data-part=theme-preview-background] canvas'), sliders: [...b.querySelectorAll('.tw-dbg input')].map(i => i.id),
                    use: document.getElementById('tw-use-made').textContent, disabled: document.getElementById('tw-use-made').disabled,
                    adjust: document.getElementById('tw-adjust').hidden}""", timeout=90)
        page.click("[data-part=describe-fold]")
        steps = page.js(STEPS)
        _shot(page, "describe-background-alone")
        page.click("#tw-use-made")
        used = page.js("""await until(() => !document.querySelector('[data-part=theme-describe-pop]') && HaskapBackdrop.get().effect === 'shader', 15000);
            await new Promise(r => setTimeout(r, 300)); const b = HaskapBackdrop.get(), y = await HaskapBackdrop.yours.list();
            return {effect: b.effect, name: b.name, item: !!y[0] && b.item === y[0].id, yours: y.map(r => [r.name, r.origin, r.kind]),
                    renderer: document.querySelector('.haskap-backdrop').dataset.renderer}""")
        after = page.js(THEME_NOW)
        # In the Background pop-up it is the one of Yours chosen, with its sliders.
        _background_popup(page)
        chosen = page.js("""await until(() => document.querySelector('[data-part=background-yours] input:checked'), 15000);
            return [document.querySelector('[data-part=background-yours] input:checked').getAttribute('aria-label'), document.querySelector('[data-part=background-yours] li .tw-note').textContent,
                    [...document.querySelectorAll('[data-part=background-settings] input')].map(i => i.dataset.setting)]""")
        assert page.errors == [], page.errors
    finally:
        page.close()
        srv.shutdown()
    assert background_page["button"] is False and background_page["words"] is False, background_page
    assert background_page["legends"][:2] == ["Animations", "From your files"], background_page
    assert made["fold"] == "Worked for N s · made the background", made
    assert made["text"] == "Here is “Ink in water”, a new background in your current theme colours. Move the sliders to change it, or send more.", made
    assert made["colours"] == "Your theme colours, kept as they are" and made["preview"] == "Preview of Ink in water in your current theme", made
    assert made["canvas"] and made["sliders"] == ["tw-dset-u_leaf", "tw-dset-u_glow", "tw-dset-u_speed", "tw-dset-u_count"], made
    assert made["use"] == "Use this background" and made["disabled"] is False and made["adjust"] is True, made
    assert steps[0] == ["ok", "Wrote a background alone", "“Ink in water”, in your current theme colours"], steps
    assert [s[1] for s in steps[1:]] == ["It compiles", "Test-rendered 3 frames"], steps
    assert used == {"effect": "shader", "name": "Ink in water", "item": True, "yours": [["Ink in water", "haskap", "shader"]], "renderer": "shader"}, used
    assert after == before and after["saved"] == 0, (before, after)
    assert chosen[0] == "Use Ink in water" and chosen[1].startswith("Shader · Made by Haskap from your words"), chosen
    assert chosen[2] == ["u_leaf", "u_glow", "u_speed", "u_count"], chosen
    # One request, on the theme route with the theme rules: the model chose a background alone.
    assert len(srv.posts) == 1 and srv.posts[0]["body"]["system"] == theme_maker.instructions()
    assert srv.posts[0]["body"]["messages"][0]["content"][0]["text"] == "Make a theme for: just a new background, keep my colours: ink slowly spreading in water"


# The steps of Describe a theme's latest reply: [state, words, small print] of each.
STEPS = """return [...document.querySelectorAll('[data-part=theme-describe-made]:last-of-type [data-part=describe-steps] li')].map(li => [li.dataset.s, li.querySelector('span').firstChild.textContent, li.querySelector('small')?.textContent || ''])"""


# The optimize pass, never a refusal, on a background alone from Describe a theme: a shader over
# 30,000 characters is written, checked, and sent back to be made shorter with the same look. A
# rewrite that is worse (longer) is discarded and the working one kept; a better one (shorter,
# still compiling and rendering cleanly) is kept. While it runs the step says "Making it
# lighter…", never a model's name. The server reads a request larger than its usual 64 KiB for
# these routes.
def test_describe_a_background_alone_makes_a_long_shader_shorter(served, tmp_path, monkeypatch):
    from tests.ui.test_theme_maker import MODEL, SHADER

    srv = _stand_in(monkeypatch)
    long = SHADER + "\n// " + "padding " * 4500           # about 36,000 characters, still a working shader
    worse = long + "\n// " + "more padding " * 2000
    asked = []

    def script(provider, body, n):
        text = body["messages"][0]["content"][0]["text"]
        asked.append(text)
        if text.startswith("Make a theme for"):
            return {"text": json.dumps({"name": "Ink in water", "shader": long})}
        tries = sum(1 for t in asked if "works but is too" in t)
        return {"text": json.dumps({"name": "Ink in water", "shader": worse if tries == 1 else SHADER})}

    srv.script = script
    page = _open(served, tmp_path)
    try:
        # (Each shader is drawn, and its frame time is said to be the same: on a busy computer it is not.)
        page.js("""HaskapThemeWizard.lighten.heavyMs = 1e9;
            const real = HaskapBackdrop.testRender;
            HaskapBackdrop.testRender = async (...a) => ({...await real.apply(HaskapBackdrop, a), ms: 10}); return 1""")
        _look(page)
        page.click("#as-describe-theme")
        page.js("await until(() => document.activeElement?.id === 'tw-describe'); return 1")
        page.type("just a new background: ink slowly spreading in water")
        page.click("#tw-make")
        working = page.js("""const li = await until(() => [...document.querySelectorAll('[data-part=describe-steps] li')].find(l => l.dataset.s === 'run' && /lighter/.test(l.textContent)), 60000);
            return li.textContent""", timeout=90)
        page.js("await until(() => document.querySelector('[data-part=describe-fold]'), 60000); return 1", timeout=90)
        steps = page.js(STEPS)
        _shot(page, "describe-made-shorter")
        page.click("#tw-use-made")
        kept = page.js("""await until(() => !document.querySelector('[data-part=theme-describe-pop]') && HaskapBackdrop.get().effect === 'shader', 15000);
            const y = await HaskapBackdrop.yours.list(); return {n: y.length, size: y[0].source.length}""")
        # A request larger than 64 KiB reaches the route (its own bound is 1 MB).
        big = page.js("""const r = await post('/api/appearance/describe/fix', {description: 'x', shader: 'void main(){ gl_FragColor = vec4(1.0); }\\n// ' + 'p'.repeat(200000), reason: 'long'});
            return {background: !!r.background, error: r.error || ''}""", timeout=60)
        assert page.errors == [], page.errors
    finally:
        page.close()
        srv.shutdown()
    assert working == "Making it lighter…", working
    states = [s[0] for s in steps]
    assert states[-2:] == ["fix", "ok"] and steps[-2][1] == "Kept the version that works" and steps[-2][2] == "The rewrite was not lighter or shorter.", steps
    assert steps[-1][1] == "Made it lighter" and "characters, was" in steps[-1][2], steps
    assert all(MODEL not in " ".join(s) and "claude" not in " ".join(s).lower() for s in steps), steps
    optimize = [t for t in asked if "works but is too" in t and "written for: just" in t]
    assert len(optimize) == 2 and all(t.startswith("This background shader, written for: just a new background: ink slowly spreading in water, works but is too long (") for t in optimize), optimize
    assert all("Rewrite it lighter and shorter, keeping the same look" in t for t in optimize)
    assert f"({len(long.strip())} characters, " in optimize[0] and " ms per frame)" in optimize[0], optimize[0][:200]
    assert kept == {"n": 1, "size": len(SHADER.strip())}, kept
    assert big == {"background": True, "error": ""}, big


# A heavy shader (here every shader counts as heavy) is sent back to be made lighter, with its
# frame time; when no rewrite is lighter or shorter after 2 tries, the working one is kept anyway
# (never refused, however long) with the plain warning, and can be used, on a background alone
# from Describe a theme.
def test_describe_a_background_alone_keeps_a_heavy_shader_with_a_warning(served, tmp_path, monkeypatch):
    from tests.ui.test_theme_maker import SHADER

    srv = _stand_in(monkeypatch)
    long = SHADER + "\n// " + "padding " * 4500
    asked = []

    def script(provider, body, n):
        asked.append(body["messages"][0]["content"][0]["text"])
        return {"text": json.dumps({"name": "Ink in water", "shader": long})}

    srv.script = script
    page = _open(served, tmp_path)
    try:
        page.js("HaskapThemeWizard.lighten.heavyMs = 0; return 1")
        _look(page)
        page.click("#as-describe-theme")
        page.js("await until(() => document.activeElement?.id === 'tw-describe'); return 1")
        page.type("just a new background: ink slowly spreading in water")
        page.click("#tw-make")
        page.js("await until(() => document.querySelector('[data-part=describe-fold]'), 60000); return 1", timeout=90)
        steps = page.js(STEPS)
        warning = page.js("return document.querySelector('[data-part=describe-weight-warning]')?.textContent || ''")
        usable = page.js("return !document.getElementById('tw-use-made').disabled")
        _shot(page, "describe-kept-heavy")
        page.click("#tw-use-made")
        kept = page.js("""await until(() => !document.querySelector('[data-part=theme-describe-pop]') && HaskapBackdrop.get().effect === 'shader', 15000);
            return (await HaskapBackdrop.yours.list())[0].source.length""")
        assert page.errors == [], page.errors
    finally:
        page.close()
        srv.shutdown()
    lighten = [s for s in steps if s[1] == "Kept the version that works"]
    assert len(lighten) == 2, steps
    optimize = [t for t in asked if "works but is too" in t]
    assert len(optimize) == 2 and all("works but is too heavy (" in t and " ms per frame)" in t for t in optimize), optimize
    assert warning == "!This background is heavy on this computer; on battery it may drain faster. A lower drawing resolution or frame rate makes it lighter.", warning
    assert usable and kept == len(long.strip()), kept


# The Catalog's All · Agents · Skill packs: in every theme, light and dark, the chosen one stands
# apart from the bar it sits on (its own fill and ring in the theme's accent), never a near match.
SEG_PICK = """await until(() => document.querySelector('[data-part=catalog-filter] [aria-pressed=true]'), 20000);
  // (A colour may come back as color(srgb r g b / a), its channels 0 to 1, or as rgb()/rgba().)
  const rgba = s => { const a = s.match(/[\\d.]+/g).map(Number); const k = s.startsWith('color(') ? 255 : 1;
    return [a[0] * k, a[1] * k, a[2] * k, a[3] ?? 1]; };
  const blend = (el) => { let layers = []; for (let e = el; e; e = e.parentElement) layers.unshift(rgba(getComputedStyle(e).backgroundColor));
    const c = layers.reduce((b, f) => [0, 1, 2].map(i => f[i] * f[3] + b[i] * (1 - f[3])), [0, 0, 0]);
    return 'rgb(' + c.map(Math.round).join(', ') + ')'; };
  const on = document.querySelector('[data-part=catalog-filter] [aria-pressed=true]');
  const off = document.querySelector('[data-part=catalog-filter] [aria-pressed=false]');
  return {on: blend(on), off: blend(off), ring: getComputedStyle(on).boxShadow, ink: getComputedStyle(on).color};"""
# The chosen one under the pointer: the same fill as at rest (hovering never takes the choice away).
SEG_HOVER = """const on = document.querySelector('[data-part=catalog-filter] [aria-pressed=true]');
  return getComputedStyle(on).backgroundColor;"""


# Moves the pointer over the middle of the first element matching selector (a real hover).
def _point(page, selector: str) -> None:
    r = page.js(f"const b = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                " return [b.x + b.width / 2, b.y + b.height / 2]")
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=r[0], y=r[1])
    page.js("await new Promise(r => setTimeout(r, 60)); return 1")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_catalog_filter_shows_its_choice_in_every_theme(served, tmp_path, scheme):
    page = _open(served, tmp_path, "/#catalog", scheme=scheme)
    got = {}
    try:
        for theme in BUILTIN:
            page.js(f"HaskapAppearance.choose({json.dumps(theme)}); await new Promise(r => setTimeout(r, 150)); return 1")
            got[theme] = page.js(SEG_PICK)
            rest = page.js(SEG_HOVER)
            _point(page, "[data-part=catalog-filter] [aria-pressed=true]")
            got[theme]["hover_same"] = page.js(SEG_HOVER) == rest
            page.call("Input.dispatchMouseEvent", type="mouseMoved", x=2, y=2)
        assert page.errors == [], page.errors
    finally:
        page.close()
    for theme, g in got.items():
        assert _contrast(g["on"], g["off"]) >= 1.15 or "inset" in g["ring"], (theme, scheme, g)
        assert "inset" in g["ring"], (theme, scheme, g)
        assert _contrast(g["ink"], g["on"]) >= 4.5, (theme, scheme, g)
        assert g["hover_same"], (theme, scheme, "hovering the chosen one changed it")
