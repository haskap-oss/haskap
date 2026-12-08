# tests/ui/test_status_colours.py
# Purpose: Checks that operational states are shown apart from the brand, by colour,
#   glyph and word, in Chrome in light and dark schemes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The code under test is harness/ui/page/status.js (window.HaskapStatus: the marks of the
# Activity rows, the planner's and the voice call's steps), the --st-* tokens in
# harness/ui/index.html and page/graph.js's glyphs (window.HaskapGraph.glyphs).
# Every state has its own token, word and glyph; each token is text-grade (WCAG 4.5:1)
# on every ground of the page; running and retry/repetition are apart from each other,
# and success, warning and failure keep their own hues. No two states look alike:
# colour, glyph and word together are unique, and no state is told by colour alone.
# Every colour the page names is one it defines (read from the files, no browser). Run
# the browser test with HASKAP_BROWSER_TESTS=required.

from __future__ import annotations

import colorsys
import json
import re
import time
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.ui import test_brand
from tests.ui.test_brand import _purple, _rgb, contrast

# A UI server with no runs, signed in (test_brand's).
served = test_brand.served

STATES = ["planned", "queued", "running", "retrying", "repeating", "waiting", "paused", "stopped",
          "completed", "warning", "blocked", "failed", "interrupted", "not_reached", "skipped"]
# The states that each have a token of their own.
NAMED = {"running": "--st-running", "retrying": "--st-retrying", "waiting": "--st-waiting",
         "paused": "--st-paused", "completed": "--st-completed", "warning": "--st-warning",
         "blocked": "--st-blocked", "failed": "--st-failed", "interrupted": "--st-interrupted",
         "not_reached": "--st-not-reached", "skipped": "--st-skipped", "planned": "--st-planned"}
GROUNDS = ("--bg", "--panel", "--raised", "--side")
SCHEMES = ["light", "dark"]


# Returns: the page signed in on ``served`` in colour ``scheme``, once its status marks
#   and the graph's glyphs are loaded.
def _page(served, tmp_path, scheme: str) -> Page:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=1000)
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
    signin.open_signed_in(page, served["base"], "/", session=served["session"])
    page.js("await until(() => window.HaskapStatus && window.HaskapGraph && document.body); "
            "await document.fonts.ready; return 1")
    return page


# Returns the hue of colour c in degrees.
def _hue(c) -> float:
    return colorsys.rgb_to_hls(*(x / 255 for x in c[:3]))[0] * 360


# Returns the smaller angle between the hues of colours a and b, in degrees.
def _hue_gap(a, b) -> float:
    d = abs(_hue(a) - _hue(b)) % 360
    return min(d, 360 - d)


COLOURS = """
const probe = document.createElement('span'); (document.querySelector(WITHIN) || document.body).append(probe);
const col = v => { probe.style.color = 'var(' + v + ')'; return getComputedStyle(probe).color; };
const out = {};
for (const v of ARGS) out[v] = col(v);
probe.remove(); return out;
"""


# Resolves each CSS custom property in names in the page, or inside the first element
# matching `within` (the graph redefines the state tokens from the workspace palette).
# Returns: a dict of property name to RGBA tuple.
def _colours(page, names, within: str = "") -> dict:
    got = page.js(COLOURS.replace("ARGS", json.dumps(list(names))).replace("WITHIN", json.dumps(within or "#none")))
    return {k: _rgb(v) for k, v in got.items()}


# Every var(--x) used in index.html and page/*.js is declared there, so no colour falls
# back to an unchecked value.
def test_every_colour_the_page_names_is_one_it_defines():
    ui = Path(__file__).resolve().parents[2] / "harness" / "ui"
    files = [ui / "index.html", *sorted((ui / "page").glob("*.js"))]
    text = {f.name: f.read_text(encoding="utf-8") for f in files}
    defined = {m for s in text.values() for m in re.findall(r"(--[\w-]+)\s*:", s)}
    defined |= {m for s in text.values() for m in re.findall(r"setProperty\(\s*'(--[\w-]+)'", s)}
    # Names a module sets through setProperty from a list ('--ab-a', '--ab-b', ...).
    defined |= {m for s in text.values() if "setProperty(" in s for m in re.findall(r"'(--[\w-]+)'", s)}
    # A name built by joining strings ('var(--ab-' + 'abc'[c] + ')', page/ambient_background.js
    # since 7bda23f8) is read as its stem ("--ab-"): it counts when defined names start with it.
    undefined = {(name, v) for name, s in text.items() for v in re.findall(r"var\((--[\w-]+)", s)
                 if v not in defined
                 and not (v.endswith("-") and any(d.startswith(v) for d in defined))}
    assert not undefined, sorted(undefined)


# In light and dark, every state has its named token, glyph and distinct word; every
# token reaches 4.5:1 on each ground and on --st-on; running and retry differ from the
# brand and each other; the family hues stay apart; only retrying and repeating share a
# mark; each icon names its word.
@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_every_state_has_its_own_token_glyph_and_word_with_readable_contrast(served, tmp_path, scheme):
    page = _page(served, tmp_path, scheme)
    try:
        # Each state's glyph as its mark draws it (graph.js's glyphs, or status.js's own).
        table = page.js("""const S = HaskapStatus.STATES;
            const glyph = k => { const e = HaskapStatus.icon(k); document.body.append(e);
              const m = decodeURIComponent(getComputedStyle(e).maskImage || getComputedStyle(e).webkitMaskImage || '');
              e.remove(); return (m.match(/path d='([^']*)'/) || [])[1] || ''; };
            return Object.fromEntries(Object.entries(S).map(([k, v]) => [k, {token: v[0], word: v[1], glyph: glyph(k), hollow: !!v[3]}]))""")
        tokens = sorted({v["token"] for v in table.values()} | set(NAMED.values()))
        t = _colours(page, tokens + list(GROUNDS) + ["--st-on", "--accent", "--accent-fill", "--link"])
        # Every mark the page draws for a state is that state's: an icon names its word.
        icons = page.js("""return Object.keys(HaskapStatus.STATES).map(k => { const e = HaskapStatus.icon(k); document.body.append(e);
            const cs = getComputedStyle(e), r = [k, e.getAttribute('aria-label'), cs.backgroundColor,
              cs.maskImage || cs.webkitMaskImage, e.getBoundingClientRect().width]; e.remove(); return r; })""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert set(STATES) <= set(table), set(STATES) - set(table)
    for state, token in NAMED.items():
        assert table[state]["token"] == token, (state, table[state])
        assert t[token] and t[token][3] == 1, (token, t[token])
    # Text-grade on every ground of the page (WCAG 2.x, 4.5:1); a glyph cut
    # out of a filled disc shows the ground, and is drawn over --st-on in the
    # graph: both 4.5:1 too.
    for token in tokens:
        for ground in GROUNDS:
            assert contrast(t[token], t[ground]) >= 4.5, (scheme, token, ground, t[token], t[ground])
        assert contrast(t[token], t["--st-on"]) >= 4.5, (scheme, token)
        assert not _purple(t[token]), (token, t[token])
    # Running and a retry are apart from each other. (Not from the accent: a person
    # chooses that in Appearance, and states are told by glyph and word as well.)
    run, retry = t["--st-running"], t["--st-retrying"]
    assert _hue_gap(run, retry) >= 90
    # The meanings stay apart: success green, warning amber, failure red, and
    # running, retry and interrupted each their own hue.
    fam = {k: t[NAMED[k]] for k in ("running", "retrying", "completed", "warning", "failed", "interrupted")}
    for a, ca in fam.items():
        for b, cb in fam.items():
            if a < b:
                assert _hue_gap(ca, cb) >= 14, (a, b, ca, cb)
    assert fam["completed"][1] > fam["completed"][0] and fam["failed"][0] > fam["failed"][2] * 2
    assert 30 <= _hue(fam["warning"]) <= 50 and (_hue(fam["failed"]) < 10 or _hue(fam["failed"]) > 350)
    # Never colour alone: colour, glyph and word together tell every state apart,
    # every word is distinct, and a state with no glyph is a ring (hollow).
    looks = {(t[v["token"]][:3], v["glyph"], v["hollow"], v["word"]) for v in table.values()}
    assert len(looks) == len(table)
    # Without its word, only a retry and a repetition look alike (one treatment, two words).
    marks = {}
    for k, v in table.items():
        marks.setdefault((t[v["token"]][:3], v["glyph"], v["hollow"]), []).append(k)
    assert [ks for ks in marks.values() if len(ks) > 1] == [["retrying", "repeating"]], marks
    assert len({v["word"] for v in table.values()}) == len(table)
    assert all(v["glyph"] or v["hollow"] for v in table.values())
    assert len({(v["glyph"], v["hollow"]) for v in table.values()}) == len(table) - 1  # repeating draws retrying's arrow
    for k, word, bg, mask, w in icons:
        assert word == table[k]["word"] and "data:image/svg+xml" in (mask or "") and w >= 12, (k, word, mask, w)
        assert _rgb(bg)[:3] == t[table[k]["token"]][:3], (k, bg)
