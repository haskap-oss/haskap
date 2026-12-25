# tests/ui/test_theme_told.py
# Purpose: Checks that Haskap knows the colours of the theme in use (harness.record.theme): what is
#   kept is a theme's colours and nothing else; and, in a real Chrome, that the page tells them once
#   when they change and not at a reload, and that a picture made for Haskap's theme
#   (adapters/homelab_diagram_adapter/shim/theme.py) is shown in the theme in use and drawn again
#   when that changes, while any other picture is shown as it is.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import time

import pytest

from harness.record import theme
from tests.entries.test_homelab_diagram_theme import DARK
from tests.entries.test_homelab_diagram_theme import theme as shim
from tests.support.browser import CHROME
from tests.ui.test_theme_styles_ui import _open, _ready, served  # noqa: F401  (a fixture)

# A drawing as Homelab Diagram's editor exports one: its background, a card and a network's box.
DRAWING = ('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50" viewBox="0 0 100 50">'
           '<defs></defs><rect width="100%" height="100%" fill="#0b0f15"/>'
           '<rect x="20" width="30" height="50" fill="#111821"/>'
           '<rect x="60" width="30" height="50" fill="#3fb950"/></svg>')
# The colours an <img> shows at its background, its card and its network's box, as #rrggbb.
SEEN = """const at = img => { const c = document.createElement('canvas'); c.width = 100; c.height = 50;
    const g = c.getContext('2d'); g.drawImage(img, 0, 0, 100, 50);
    return [10, 35, 75].map(x => '#' + [...g.getImageData(x, 25, 1, 1).data].slice(0, 3).map(n => n.toString(16).padStart(2, '0')).join('')); };
  const near = (a, b) => [1, 3, 5].every(i => Math.abs(parseInt(a.slice(i, i + 2), 16) - parseInt(b.slice(i, i + 2), 16)) < 3);
"""


def test_only_a_themes_colours_are_kept():
    assert theme.current() is None
    for bad in (None, [], {}, {**DARK, "mode": "blue"}, {**DARK, "ink": "red"},
                {**DARK, "ink": "#fff"}, {**DARK, "panel": '#ffffff"><script>'},
                {k: v for k, v in DARK.items() if k != "dim"}):
        assert theme.keep(bad) is None and theme.current() is None, bad
    assert theme.keep({**DARK, "ink": "#F0F0F0", "extra": "x"}) == DARK == theme.current()


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_page_tells_its_theme_and_shows_a_picture_in_it(served, tmp_path):  # noqa: F811
    # Waits until the server was told what the page uses. Returns: those colours.
    def told(page) -> dict:
        want = {k: v.lower() for k, v in page.js("return window.HaskapAppearance.inUse()").items()}
        end = time.monotonic() + 15
        while theme.current() != want and time.monotonic() < end:
            time.sleep(0.05)
        assert theme.current() == want
        return want

    count = """const f = window.fetch; window.__told = 0;
        window.fetch = (u, ...a) => { if (String(u).includes('/api/appearance/theme')) window.__told++; return f(u, ...a); };"""
    page = _open(served, tmp_path, before=count)
    try:
        first = told(page)
        assert first["mode"] == "light"
        drawings = json.dumps([shim.apply(DRAWING, DARK), DRAWING])
        shown = page.js(SEEN + f"""window.__imgs = await Promise.all({drawings}.map(async svg => {{
              const m = document.createElement('img'); document.body.append(m);
              await resultPicture(m, new Blob([svg], {{type: 'image/svg+xml'}})); return m; }}));
            await until(() => window.__imgs.every(m => m.complete && m.naturalWidth));
            return window.__imgs.map(at)""")
        # Made in a dark theme, shown in the light one in use; the other as it is.
        assert shown[0][:2] == [first["background"], first["panel"]], (shown, first)
        assert shown[1] == ["#0b0f15", "#111821", "#3fb950"]
        green_on_light = shown[0][2]
        assert int(green_on_light[3:5], 16) < 0xb9, green_on_light

        page.call("Emulation.setEmulatedMedia",
                  features=[{"name": "prefers-color-scheme", "value": "dark"}])
        page.js("window.HaskapAppearance.choose('terminal'); return 1")
        page.js("await until(() => window.HaskapAppearance.inUse().mode === 'dark'); return 1")
        second = told(page)
        assert second["mode"] == "dark" and second["background"] != first["background"]
        shown = page.js(SEEN + f"""const want = {json.dumps(second["background"])};
            await until(() => near(at(window.__imgs[0])[0], want)); return window.__imgs.map(at)""")
        assert shown[0] == [second["background"], second["panel"], "#3fb950"], (shown, second)
        assert shown[1] == ["#0b0f15", "#111821", "#3fb950"]

        # What the server already has is not told again.
        page.reload()
        _ready(page, "typeof metaLoaded !== 'undefined' && metaLoaded")
        page.js("await new Promise(r => setTimeout(r, 1500)); return 1")
        assert page.js("return window.__told") == 0 and theme.current() == second
        # Only the owner's page can tell it: a request without its key is refused.
        assert page.js("return await fetch('/api/appearance/theme', {method: 'POST', headers: "
                       "{'Content-Type': 'application/json'}, body: "
                       + json.dumps(json.dumps(DARK)) + "}).then(r => r.status)") == 401
        assert theme.current() == second
    finally:
        page.close()
