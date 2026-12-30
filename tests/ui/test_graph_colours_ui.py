# tests/ui/test_graph_colours_ui.py
# Purpose: Checks in headless Chrome the colours of graphs and running steps that every theme has
#   (page/appearance_studio.js GRAPH_COLORS and GRAPHS, page/theme_wizard.js): in each built-in theme, light and
#   dark, each reads as text (4.5 to 1) on every ground the page has and all of them are told apart, by red-green
#   colour blind people too (harness.ui.theme_maker.told_apart); a theme saved before they existed, a variant and one
#   made with only the six page colours get readable ones; one that names its own keeps them; the theme creator
#   shows them on a page of their own, changes them, lets Haskap pick them again and saves them; and that page opens for the
#   theme in use (a built-in one is copied, one of the person's own is changed).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.ui import theme_maker
from tests.support.browser import CHROME
from tests.ui.test_theme_styles_ui import _look, _open, _ready, served  # noqa: F401

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

# The page's names for them (index.html), in GRAPH_COLORS' order.
TOKENS = ["--st-running", "--st-completed", "--st-warning", "--st-failed", "--g-split", "--g-team", "--g-loop", "--g-step"]
GROUNDS = ["--bg", "--panel", "--raised", "--side"]
# The colours of `names` in the page now, as "#RRGGBB".
READ = """const px = document.createElement('canvas').getContext('2d', {willReadFrequently: true}), p = document.createElement('i'); document.body.append(p);
    const hex = v => { p.style.color = 'var(' + v + ')'; px.fillStyle = getComputedStyle(p).color; px.fillRect(0, 0, 1, 1); return '#' + [...px.getImageData(0, 0, 1, 1).data].slice(0, 3).map(x => x.toString(16).padStart(2, '0')).join('').toUpperCase(); };
    const read = names => names.map(hex);
"""
OWN = ["#1265C9", "#056549", "#8E6013", "#A2180E", "#12718C", "#7C4DC0", "#A2266D", "#5E6168"]


# What is wrong with the colours `got` on `grounds`: [why].
def _wrong(got: list[str], grounds: list[str], where: str) -> list[str]:
    out = [f"{where}: {t} {c} on {g} is {theme_maker.contrast(c, g):.2f}" for t, c in zip(TOKENS, got, strict=True) for g in grounds
           if theme_maker.contrast(c, g) < 4.5]
    return out + ([] if theme_maker.told_apart(got) else [f"{where}: too alike {got}"])


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_theme_and_variant_has_readable_ones_told_apart(served, tmp_path, scheme):  # noqa: F811
    page = _open(served, tmp_path, scheme=scheme)
    try:
        plain = page.js(READ + f"return read({json.dumps(TOKENS)})")
        got = page.js(READ + f"""const A = window.HaskapAppearance, out = [];
            for (const t of A.themes().filter(t => A.builtinIds().includes(t.id))) for (const v of t.variants.map(v => v.id)) {{
              A.choose(t.id, true, v); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
              await until(() => document.getAnimations().every(a => a.playState !== 'running' || a.effect.getTiming().iterations === Infinity));
              out.push([t.id + ' ' + v, read({json.dumps(TOKENS)}), read({json.dumps(GROUNDS)})]); }}
            return out;""", timeout=90)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert len({where.split()[0] for where, *_ in got}) == 10
    bad = [w for where, colours, grounds in got for w in _wrong(colours, grounds, f"{where} {scheme}") if where.endswith(" base") or "too alike" not in w]
    assert not bad, "\n".join(bad)
    # Each theme's are its own; the page's own, with no theme chosen, are Opal's.
    base = [tuple(c) for where, c, _g in got if where.endswith(" base")]
    assert len(set(base)) == len(base)
    # (An ordinary step's is the page's quiet ink, which is not quite Opal's.)
    assert plain[:7] == next(c[:7] for where, c, _g in got if where == "pearl base")


def test_a_theme_without_them_gets_some_and_one_with_its_own_keeps_them(served, tmp_path):  # noqa: F811
    six = dict(zip(theme_maker.COLORS, ["#FFF7F0", "#2A1A12", "#A03A10", "#FFFFFF", "#6A5547", "#E6D2C2"], strict=True))
    page = _open(served, tmp_path)
    try:
        for own in ({}, dict(zip(theme_maker.GRAPH_COLORS, OWN, strict=True))):
            got = page.js(READ + f"""const A = window.HaskapAppearance, c = {json.dumps({**six, **own})};
                const id = A.saveTheme({{name: 'Mine {len(own)}', colors: {{light: c, dark: c}}}}); A.choose(id, true);
                await new Promise(r => setTimeout(r, 900));
                return [read({json.dumps(TOKENS)}), read(['--bg', '--panel']), A.getPreferences().savedThemes.find(t => t.id === id).colors.light];""")
            assert not _wrong(got[0], got[1], f"with {len(own)} of its own"), got
            assert (got[0] == OWN) == bool(own), got
            # What a theme does not name is not written into it: Haskap's pick follows its other colours.
            assert set(got[2]) == {*six, *own}, got
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_theme_creator_has_them(served, tmp_path):  # noqa: F811
    fields = f"return Object.fromEntries({json.dumps(theme_maker.GRAPH_COLORS)}.map(k => [k, document.getElementById('tw-color-' + k).value]))"
    put = "const t = document.getElementById('tw-color-%s'); t.value = '%s'; t.dispatchEvent(new Event('input')); return 1"
    page = _open(served, tmp_path)
    try:
        _look(page)
        page.click("#as-create-theme")
        page.js("await until(() => document.querySelector('[data-part=theme-wizard] .tw-styles')); return 1")
        page.click("label[for=tw-style-ocean], #tw-style-ocean + .as-theme-preview")
        # Their own page, after the page's colours.
        page.click("#tw-next")
        assert page.js("return !document.getElementById('tw-color-loop') && !!document.getElementById('tw-color-ink')")
        page.click("#tw-next")
        ocean = page.js(fields)
        assert theme_maker.told_apart(list(ocean.values()))
        # One changed: the small graph beside shows it, and one that cannot be read is said.
        page.js(put % ("working", "#7A1FA2"))
        assert page.js("return getComputedStyle(document.querySelector('.tw-preview .tw-steps .working')).stroke") == "rgb(122, 31, 162)"
        fine = page.js("return document.querySelector('[data-part=theme-contrast]').textContent")
        page.js(put % ("working", "#E8E0F0"))
        assert page.js("return document.querySelector('[data-part=theme-contrast]').textContent") != fine
        # Picked for the person again.
        page.click("#tw-graph-pick")
        page.js("await new Promise(r => setTimeout(r, 100)); return 1")
        assert page.js("return document.activeElement.id") == "tw-graph-pick"
        again = page.js(fields)
        assert again["working"] not in ("#E8E0F0", "#7A1FA2") and theme_maker.told_apart(list(again.values()))
        page.js(put % ("loop", "#7A1FA2"))
        while page.js("return !document.getElementById('tw-name')"):
            page.click("#tw-next")
        page.js("document.getElementById('tw-name').focus(); return 1")
        page.type("Reef")
        page.click("#tw-save")
        page.js("await until(() => !document.querySelector('[data-part=theme-wizard]') && document.querySelector('.as-theme-mine')); return 1")
        page.reload()
        _ready(page)
        page.js("await new Promise(r => setTimeout(r, 600)); return 1")
        assert page.js(READ + "return read(['--g-loop', '--st-retrying'])") == ["#7A1FA2"] * 2
        assert not page.errors, page.errors
    finally:
        page.close()


# Opened for the theme in use (from a graph, or in Settings): the look of a built-in one is copied, with only what was
# changed different, and put on; one of the person's own is changed itself.
def test_the_colours_of_the_theme_in_use_are_changed_from_a_graph(served, tmp_path):  # noqa: F811
    put = "const t = document.getElementById('tw-color-%s'); t.value = '%s'; t.dispatchEvent(new Event('input')); return 1"
    mine = "return window.HaskapAppearance.getPreferences().savedThemes.map(t => [t.name, t.colors.light.split, t.colors.light.background])"
    page = _open(served, tmp_path, scheme="light")
    try:
        page.js("window.HaskapAppearance.choose('ocean', true, 'base'); await new Promise(r => setTimeout(r, 300)); return 1")
        was = page.js(READ + "return read(['--bg', '--g-team', '--g-loop'])")
        for color in ("#7A1FA2", "#1F6E3A"):
            page.js("window.HaskapThemeWizard.openGraph(); await until(() => document.getElementById('tw-color-split')); return 1")
            page.js(put % ("split", color))
            page.click("#tw-save")
            page.js("await until(() => !document.querySelector('[data-part=theme-wizard]')); await new Promise(r => setTimeout(r, 600)); return 1")
            assert page.js(READ + "return read(['--g-split'])") == [color]
            assert page.js(READ + "return read(['--bg', '--g-team', '--g-loop'])") == was
            got = page.js(mine)
            assert len(got) == 1 and got[0][0].endswith("copy") and got[0][1] == color, got
        assert not page.errors, page.errors
    finally:
        page.close()
