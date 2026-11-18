# tests/ui/test_composer_ui.py
# Purpose: The shared composer (page/composer.js) on the real page, at desktop and phone widths:
#   one round button (voice while the box is empty, the arrow once something is typed); voice
#   mode with "Listening…", the wave above the box and the two round buttons, ended by End voice;
#   the @ list above the box, as wide as it and 8px above it, one row per agent that joins
#   conversations with its maker, picked with the arrows and Enter, closed by Escape; the model as
#   a small picker inside the box and nothing under the composer; the page title in the left
#   gutter, ending before the content column; no sideways scroll.
# Used by: pytest browser runs; no model or provider is contacted.

from __future__ import annotations

import os
from pathlib import Path

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_composer(world, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer, 30000); return 1")
        first = page.js("""const s = document.getElementById('send'), i = document.getElementById('input');
            const empty = s.dataset.mode;
            i.value = 'hello'; i.dispatchEvent(new Event('input', {bubbles: true}));
            const typed = s.dataset.mode;
            i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true}));
            return {empty, typed, again: s.dataset.mode, label: s.getAttribute('aria-label'),
              model: !!document.querySelector('#box [data-part=composer-model]'),
              under: getComputedStyle(document.getElementById('modeopts')).display,
              talk: !!document.querySelector('#box .vc-btn:not([hidden])') &&
                !document.querySelector('#box .vc').hidden}""")
        assert first["empty"] == "voice" and first["typed"] == "send" and first["again"] == "voice"
        assert first["label"] == "Talk" and first["model"] and first["under"] == "none"
        assert not first["talk"]                     # no second Talk button beside Attach
        # The @ list.
        at = page.js("""const i = document.getElementById('input'); i.focus();
            i.value = '@'; i.selectionStart = i.selectionEnd = 1;
            i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => document.querySelector('[data-part=composer-mentions] [role=option]'), 10000);
            const list = document.querySelector('[data-part=composer-mentions]'), box = document.getElementById('box');
            const l = list.getBoundingClientRect(), b = box.getBoundingClientRect();
            const rows = [...list.querySelectorAll('[role=option]')].map(o => o.innerText.replace(/\\s+/g, ' ').trim());
            return {rows, gap: b.top - l.bottom, wl: Math.abs(l.left - b.left), wr: Math.abs(l.right - b.right),
              bg: getComputedStyle(list).backgroundColor}""")
        assert len(at["rows"]) >= 4 and all("@haskap-oss" in r for r in at["rows"])
        assert any(r.startswith("Critic") for r in at["rows"])
        assert 6 <= at["gap"] <= 10 and at["wl"] <= 2 and at["wr"] <= 2
        picked = page.js("""const i = document.getElementById('input');
            i.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
            i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
            await new Promise(r => setTimeout(r, 50));
            return {value: i.value, open: !!document.querySelector('[data-part=composer-mentions]'),
              mode: document.getElementById('send').dataset.mode}""")
        assert picked["value"].startswith("@") and picked["value"].endswith(" ")
        assert not picked["open"] and picked["mode"] == "send"
        closed = page.js("""const i = document.getElementById('input');
            i.value = '@cr'; i.selectionStart = i.selectionEnd = 3;
            i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => document.querySelector('[data-part=composer-mentions] [role=option]'), 10000);
            const n = document.querySelectorAll('[data-part=composer-mentions] [role=option]').length;
            i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            await new Promise(r => setTimeout(r, 50));
            const open = !!document.querySelector('[data-part=composer-mentions]');
            i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true}));
            return {n, open}""")
        assert closed == {"n": 1, "open": False}
        # Voice mode, then End voice.
        voice = page.js("""document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=composer-listening]'), 10000);
            const box = document.getElementById('box');
            const got = {place: document.getElementById('input').placeholder,
              mute: !!box.querySelector('.cmp-voice-mute'), end: !!box.querySelector('.cmp-voice-end'),
              sendShown: getComputedStyle(document.getElementById('send')).display !== 'none',
              overflow: document.documentElement.scrollWidth - innerWidth};
            box.querySelector('.cmp-voice-end').click();
            await new Promise(r => setTimeout(r, 50));
            got.after = !!document.querySelector('[data-part=composer-listening]');
            got.mode = document.getElementById('send').dataset.mode;
            return got""")
        assert voice["place"] in ("Listening…", "Muted") and voice["mute"] and voice["end"]
        assert not voice["sendShown"] and voice["overflow"] <= 1
        assert not voice["after"] and voice["mode"] == "voice"
        # The title in the left gutter, before the content column (desktop).
        if width > 860:
            t = page.js("""const t = document.getElementById('title').getBoundingClientRect();
                const th = document.getElementById('thread'), col = [...th.children].find(c => c.offsetWidth > 0) || th;
                return {right: t.right, col: col.getBoundingClientRect().left,
                  gutter: document.querySelector('.main').classList.contains('gutter-title')}""")
            assert t["gutter"] and t["right"] <= t["col"] + 1
        assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
        shots = Path(os.environ.get("HASKAP_TEST_SHOTS") or tmp_path)
        page.js("""const i = document.getElementById('input'); i.focus(); i.value = '@';
            i.selectionStart = i.selectionEnd = 1; i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => document.querySelector('[data-part=composer-mentions] [role=option]'), 10000);
            return 1""")
        page.shot(shots / f"composer-mentions-{width}.png")
        page.js("""const i = document.getElementById('input'); i.value = '';
            i.dispatchEvent(new Event('input', {bubbles: true}));
            document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=composer-listening]'), 10000); return 1""")
        page.shot(shots / f"composer-voice-{width}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
