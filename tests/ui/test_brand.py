# tests/ui/test_brand.py
# Purpose: Checks the brand: the blue #526B98 (82, 107, 152) through the page's theme
#   tokens in light and dark, the served logo and symbol, and versioned asset URLs.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_status_colours.py (_purple, _rgb, contrast).
#
# The served logo is assets/logo.png byte for byte. Every asset the page names carries
# its version (harness.ui.asset_version), so a replaced file gets a new URL: the current
# versioned URL is cached as immutable, any other is revalidated (ETag, 304).
# In Chrome, light and dark: the primary button, links, focus rings and the graph's
# accents use the brand tokens at readable contrast (WCAG 2.x, from the colours the
# browser resolved); the symbol on screen is the served file and shows the brand blue;
# no purple is left in any computed colour on home, Workflows with a graph preview open,
# or a run's graph.
# Run graphs are simulated records (tests/support/graph_world.py, through the served
# fixture of tests/ui/test_graph_browser.py). HASKAP_TEST_SHOTS names a directory for
# screenshots.

from __future__ import annotations

import colorsys
import hashlib
import io
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.ui import asset_version
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.ui.test_graph_browser import BUSY, served
from tests.ui.test_graph_modal import SHOTS

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

__all__ = ["served"]
ROOT = Path(__file__).resolve().parents[2]
LOGO = ROOT / "assets" / "logo.png"
ASSETS = ROOT / "harness" / "ui" / "assets"
BRAND = (82, 107, 152)


# Fetches url with optional headers; an HTTP error status is returned, not raised.
# Returns: (status, headers, body bytes).
def _get(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


# Relative luminance (WCAG 2.x) of an RGB or RGBA tuple.
def _lum(c) -> float:
    v = [x / 255 for x in c[:3]]
    v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


# WCAG 2.x contrast ratio between two colours.
def contrast(a, b) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# Parses a CSS rgb()/rgba() string.
# Returns: (r, g, b, alpha) with alpha 1 when absent, or None when css is not
# rgb()/rgba().
def _rgb(css: str):
    m = re.match(r"rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?", css or "")
    return tuple(round(float(m.group(i))) for i in (1, 2, 3)) + (float(m.group(4) or 1),) if m else None


# True for a visible violet-to-magenta colour (hue 250 to 320 degrees, saturated,
# neither near black nor near white).
# The former berry #482A78 is 263 degrees and its dark accents 256 to 259 degrees.
def _purple(c) -> bool:
    if not c or c[3] < 0.05:
        return False
    h, l, s = colorsys.rgb_to_hls(*(x / 255 for x in c[:3]))
    return 250 <= h * 360 <= 320 and s > 0.25 and 0.08 < l < 0.95 and max(c[:3]) - min(c[:3]) > 30


# The logo is served byte for byte; each asset the page names carries its digest
# version, is immutable at that URL, and is revalidated (no-cache, ETag, 304) without it
# or with a stale version.
def test_the_new_logo_is_served_whole_and_every_asset_by_version(served):
    base = served["base"]
    status, _headers, body = _get(base + "/assets/logo.png")
    assert status == 200 and body == LOGO.read_bytes()
    assert hashlib.sha256(body).hexdigest() == "c3bb622d0bdb2b892fc19252370de809c47c69afc7bc4386d5b699ae85c9173f"
    # The page names each asset by its version, the first 12 hex digits of its SHA-256.
    page = _get(base + "/")[2].decode()
    refs = set(re.findall(r'(/(?:assets/[\w./-]+|favicon\.ico))(\?v=(\w+))?', page))
    assert refs and all(v for _, _, v in refs), refs
    for path, _, v in refs:
        file = ASSETS / ("favicon.ico" if path == "/favicon.ico" else path[len("/assets/"):])
        assert v == hashlib.sha256(file.read_bytes()).hexdigest()[:12], path
        s, h, b = _get(base + path + "?v=" + v)
        assert s == 200 and b == file.read_bytes() and "immutable" in h["Cache-Control"], (path, h["Cache-Control"])
        # Unversioned (the browser's own /favicon.ico, the manifest's icons):
        # asked again every time, and 304 while unchanged.
        s, h, b = _get(base + path)
        assert s == 200 and h["Cache-Control"] == "no-cache" and h["ETag"] == f'"{v}"', (path, dict(h))
        s, h, b = _get(base + path, {"If-None-Match": f'"{v}"'})
        assert s == 304 and b == b"", path
        # An old page's version is not trusted to be the current file.
        s, h, _ = _get(base + path + "?v=000000000000")
        assert s == 200 and h["Cache-Control"] == "no-cache", path
    assert any(p == "/assets/haskap-symbol.png" for p, _, _ in refs)


# asset_version.versioned gives a replaced file a new version in every reference form
# and leaves names outside its table unchanged.
def test_a_replaced_asset_gets_a_new_url(tmp_path):
    f = tmp_path / "haskap-symbol.png"
    f.write_bytes(b"one")
    page = b'<img src="/assets/haskap-symbol.png"> url("/assets/haskap-symbol.png") \'/favicon.ico\' "/assets/none.png"'
    first = asset_version.versioned(page, {"haskap-symbol.png": f, "favicon.ico": f})
    f.write_bytes(b"two!")                       # replaced (another size, so another stat)
    second = asset_version.versioned(page, {"haskap-symbol.png": f, "favicon.ico": f})
    v1 = hashlib.sha256(b"one").hexdigest()[:12].encode()
    v2 = hashlib.sha256(b"two!").hexdigest()[:12].encode()
    assert first.count(b"?v=" + v1) == 3 and second.count(b"?v=" + v2) == 3
    assert b'"/assets/none.png"' in second       # not in the table: left alone


TOKENS = """
const cs = getComputedStyle(document.documentElement), probe = document.createElement('span');
document.body.append(probe);
const col = v => { probe.style.color = 'var(' + v + ')'; return getComputedStyle(probe).color; };
const out = {};
for (const v of ['--accent', '--accent-fill', '--accent-hover', '--on-accent', '--link', '--bg', '--panel', '--raised', '--side', '--st-completed', '--st-warning', '--st-failed'])
  out[v] = col(v);
probe.remove();
return out;
"""

SWEEP = """
// Every colour the browser computed for what is drawn: text, backgrounds,
// borders, outlines, shadows, SVG fill and stroke, the arrowheads.
const props = ['color', 'background-color', 'border-top-color', 'border-right-color', 'border-bottom-color',
  'border-left-color', 'outline-color', 'text-decoration-color', 'fill', 'stroke', 'box-shadow', 'caret-color'];
const out = [];
for (const e of document.querySelectorAll('body *')) {
  if (!e.getClientRects().length && !(e instanceof SVGElement)) continue;
  const cs = getComputedStyle(e);
  for (const p of props) {
    const v = cs.getPropertyValue(p);
    for (const m of v.match(/rgba?\\([^)]*\\)/g) || []) out.push([p, m, (e.id || e.className.baseVal || e.className || e.tagName) + '']);
  }
}
return out;
"""


# In light and dark: the brand tokens, button, links and graph accents are the brand
# blue at WCAG contrast, the symbol on screen is the served file, and no computed colour
# is purple.
# In Chrome at 1440x900 on home, Workflows with a graph preview open, and a run's graph;
# screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_brand_tokens_contrast_symbol_and_no_purple(served, tmp_path, scheme):
    from PIL import Image

    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=900)
    seen, sweeps = {}, {}
    try:
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
        signin.open_signed_in(page, served["base"], "/", session=served["session"])
        page.js("await until(() => document.querySelector('[data-part=brand]')); await document.fonts.ready;"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        seen["tokens"] = page.js(TOKENS)
        # A primary button as the page draws one, its hover, and a focused one.
        seen["button"] = page.js("""const b = document.createElement('button'); b.className = 'primary'; b.textContent = 'Start';
            document.body.append(b); const cs = getComputedStyle(b);
            const r = {bg: cs.backgroundColor, fg: cs.color}; b.focus({focusVisible: true});
            const l = document.createElement('a'); l.href = '#x'; l.textContent = 'link'; document.body.append(l);
            r.link = getComputedStyle(l).color; l.remove(); b.remove(); return r""")
        # The symbol on screen is the served file.
        seen["mark"] = page.js("""const m = document.querySelector('[data-part=brand] .mark') || document.querySelector('.mark');
            const url = getComputedStyle(m).backgroundImage.match(/url\\("?([^")]+)"?\\)/)[1];
            const buf = new Uint8Array(await (await fetch(url)).arrayBuffer());
            const d = new Uint8Array(await crypto.subtle.digest('SHA-256', buf));
            const r = m.getBoundingClientRect();
            return {url, sha: [...d].map(x => x.toString(16).padStart(2, '0')).join(''), rect: [r.left, r.top, r.width, r.height]}""")
        import base64

        shot = Image.open(io.BytesIO(base64.b64decode(page.call("Page.captureScreenshot", format="png")["result"]["data"])))
        x, y, w, h = seen["mark"]["rect"]
        seen["mark_px"] = shot.convert("RGB").crop((int(x), int(y), int(x + w), int(y + h)))
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            shot.save(SHOTS / f"brand-home-{scheme}.png")
        # The composer focused: its ring is drawn.
        page.js("const c = document.querySelector('.composer textarea'); if (c) c.focus(); return 1")
        sweeps["home"] = page.js(SWEEP)
        # Workflows, with a graph preview open (its chip, stack and focus).
        page.js("location.hash = '#workflows'; await until(() => document.getElementById('graph-implement'), 30000); return 1")
        page.click("#graph-implement")
        page.js("await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);"
                " document.querySelector('#plan-graph-host .g-node[data-node=\"agent:builder-a\"]').focus({focusVisible: true});"
                " await new Promise(r => setTimeout(r, 400)); return 1", timeout=60)
        seen["preview"] = page.js("""const n = document.querySelector('#plan-graph-host .g-node[data-node^="agent:"] .g-card');
            const f = document.querySelector('#plan-graph-host .g-node:focus .g-focus');
            return {own: getComputedStyle(n).stroke, focus: getComputedStyle(f).stroke, focusOn: getComputedStyle(f).opacity,
              chipBorder: getComputedStyle(document.querySelector('#plan-graph-host .g-preview-chip')).borderTopColor}""")
        if SHOTS.name:
            page.shot(SHOTS / f"brand-workflow-preview-{scheme}.png")
        sweeps["preview"] = page.js(SWEEP)
        page.js("document.getElementById('plan-graph-close').click(); return 1")
        # A run's graph: delegation connectors and arrowheads, a selected card.
        page.js(f"location.hash = '#run/{BUSY}/graph'; await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000); return 1")
        page.click("#panel-graph .g-node[data-kind=helper]")
        seen["run"] = page.js("""const d = document.querySelector('#panel-graph path.g-edge.k-delegation:not(.e-planned):not(.e-active)');
            const sel = document.querySelector('#panel-graph .g-node.g-sel .g-focus');
            const arrow = document.querySelector('#panel-graph marker[id$=g-arrow-acc] path');
            return {delegation: d ? getComputedStyle(d).stroke : '', selected: getComputedStyle(sel).stroke,
              arrow: getComputedStyle(arrow).fill}""")
        if SHOTS.name:
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            page.shot(SHOTS / f"brand-run-graph-{scheme}.png")
        sweeps["run"] = page.js(SWEEP)
        assert page.errors == [], page.errors
    finally:
        page.close()
    t = {k: _rgb(v) for k, v in seen["tokens"].items()}
    # The brand blue itself behind white text, in both schemes; links and the
    # line accent are the brand blue in light and a lighter tint of it in dark.
    assert t["--accent-fill"][:3] == BRAND and t["--on-accent"][:3] == (255, 255, 255)
    assert _rgb(seen["button"]["bg"])[:3] == BRAND and _rgb(seen["button"]["fg"])[:3] == (255, 255, 255)
    assert _rgb(seen["button"]["link"])[:3] == t["--link"][:3]
    if scheme == "light":
        assert t["--accent"][:3] == BRAND and t["--link"][:3] == BRAND
    else:
        hue = lambda c: colorsys.rgb_to_hls(*(x / 255 for x in c[:3]))[0] * 360
        assert abs(hue(t["--accent"]) - hue(BRAND)) < 6 and abs(hue(t["--link"]) - hue(BRAND)) < 6, t
    # Contrast (WCAG 2.x): text 4.5:1, lines and focus rings 3:1.
    assert contrast(t["--on-accent"], t["--accent-fill"]) >= 4.5
    assert contrast(t["--on-accent"], t["--accent-hover"]) >= 4.5
    for ground in ("--bg", "--panel", "--raised", "--side"):
        assert contrast(t["--link"], t[ground]) >= 4.5, (ground, t)
        assert contrast(t["--accent"], t[ground]) >= 3, (ground, t)
    # Success, warning and failure keep their own colours.
    ok, err, warn = t["--st-completed"], t["--st-failed"], t["--st-warning"]
    assert ok[1] > ok[0] and err[0] > err[2] and warn[0] > warn[2]
    # The symbol: the served file, showing the brand blue.
    assert hashlib.sha256((ASSETS / "haskap-symbol.png").read_bytes()).hexdigest() == seen["mark"]["sha"]
    assert "?v=" in seen["mark"]["url"]
    ink = [p for p in seen["mark_px"].get_flattened_data() if max(abs(p[i] - BRAND[i]) for i in range(3)) <= 20]
    assert len(ink) >= 0.25 * seen["mark_px"].width * seen["mark_px"].height, len(ink)
    # The graph's accents are the token.
    acc = seen["tokens"]["--accent"]
    # Every card of a workflow preview is the workflow's own (nothing is drawn
    # faded around it), so no card is singled out in the accent; focus is.
    assert seen["preview"]["own"] != acc
    assert seen["preview"]["focus"] == acc and seen["preview"]["focusOn"] == "1"
    assert seen["preview"]["chipBorder"] == acc
    assert seen["run"]["selected"] == acc and seen["run"]["arrow"] == acc
    # No purple anywhere.
    for where, colours in sweeps.items():
        assert colours, where
        bad = [c for c in colours if _purple(_rgb(c[1]))]
        assert not bad, (where, bad[:10])
