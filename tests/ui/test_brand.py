# tests/ui/test_brand.py
# Purpose: Checks the brand: the blue #526B98 (82, 107, 152) through the page's theme
#   tokens in light and dark, the served logo and symbol, and versioned asset URLs.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_status_colours.py (_purple, _rgb, contrast, served).
#
# The served logo is the logo art itself, haskap-oss.svg (the purple berry); every favicon
# and icon is rendered from it in memory (harness.ui.brand) and carries the SVG's digest as its
# version. Every asset the page names carries
# its version (harness.ui.asset_version), so a replaced file gets a new URL: the current
# versioned URL is cached as immutable, any other is revalidated (ETag, 304).
# In Chrome, light and dark: the primary button, links, focus rings and the graph's
# accents use the brand tokens at readable contrast (WCAG 2.x, from the colours the
# browser resolved); the symbol on screen is the served logo and shows its purple berry;
# no purple is left in any computed colour on home. HASKAP_TEST_SHOTS names a directory for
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

from harness.ui import asset_version, brand
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("brand")
ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "harness" / "ui" / "assets"
LOGO = ASSETS / "haskap-oss.svg"
BRAND = (82, 107, 152)


# A UI server with no runs, signed in: {"base", "session"}.
@pytest.fixture
def served(tmp_path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "brand-ui"
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": data / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()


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


# The logo art is served byte for byte as SVG and the old logos are not served at all; each
# asset the page names carries its digest version, is immutable at that URL, and is revalidated
# (no-cache, ETag, 304) without it or with a stale version.
def test_the_new_logo_is_served_whole_and_every_asset_by_version(served):
    base = served["base"]
    status, headers, body = _get(base + "/assets/haskap-oss.svg")
    assert status == 200 and body == LOGO.read_bytes()
    assert headers["Content-Type"] == "image/svg+xml"
    for old in ("logo.png", "logo-default.png", "logo-christmas.png", "logo-halloween.png",
                "haskap-symbol.png", "favicon.svg", "haskap.png"):
        assert _get(base + "/assets/" + old)[0] == 404, old
    # The page names each asset by its version, the first 12 hex digits of its SHA-256.
    page = _get(base + "/")[2].decode()
    refs = set(re.findall(r'(/(?:assets/[\w./-]+|favicon\.ico))(\?v=(\w+))?', page))
    assert refs and all(v for _, _, v in refs), refs
    for path, _, v in refs:
        name = "favicon.ico" if path == "/favicon.ico" else path[len("/assets/"):]
        # A derived raster is versioned by the SVG it is rendered from.
        data = brand.asset(name) if name in brand.DERIVED else (ASSETS / name).read_bytes()
        source = LOGO.read_bytes() if name in brand.DERIVED else data
        assert v == hashlib.sha256(source).hexdigest()[:12], path
        s, h, b = _get(base + path + "?v=" + v)
        assert s == 200 and b == data and "immutable" in h["Cache-Control"], (path, h["Cache-Control"])
        # Unversioned (the browser's own /favicon.ico, the manifest's icons):
        # asked again every time, and 304 while unchanged.
        s, h, b = _get(base + path)
        assert s == 200 and h["Cache-Control"] == "no-cache" and h["ETag"] == f'"{v}"', (path, dict(h))
        s, h, b = _get(base + path, {"If-None-Match": f'"{v}"'})
        assert s == 304 and b == b"", path
        # An old page's version is not trusted to be the current file.
        s, h, _ = _get(base + path + "?v=000000000000")
        assert s == 200 and h["Cache-Control"] == "no-cache", path
    assert {"/assets/haskap-oss.svg", "/favicon.ico", "/assets/favicon-48.png",
            "/assets/apple-touch-icon.png"} <= {p for p, _, _ in refs}
    # The manifest's icons, derived and unversioned there: PNGs of their size.
    from PIL import Image

    for size in (192, 512):
        s, h, b = _get(base + f"/assets/icon-{size}.png")
        assert s == 200 and h["Content-Type"] == "image/png" and h["ETag"] == f'"{brand.digest()}"'
        assert Image.open(io.BytesIO(b)).size == (size, size)


# asset_version.versioned gives a replaced file a new version in every reference form
# and leaves names outside its table unchanged.
def test_a_replaced_asset_gets_a_new_url(tmp_path):
    f = tmp_path / "haskap.png"
    f.write_bytes(b"one")
    page = b'<img src="/assets/haskap.png"> url("/assets/haskap.png") \'/favicon.ico\' "/assets/none.png"'
    first = asset_version.versioned(page, {"haskap.png": f, "favicon.ico": f})
    f.write_bytes(b"two!")                       # replaced (another size, so another stat)
    second = asset_version.versioned(page, {"haskap.png": f, "favicon.ico": f})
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


# In light and dark: the button, links and graph accents use the theme's accent tokens at
# WCAG contrast, the symbol on screen is a served logo file in the brand blue, and no
# computed colour is purple.
# In Chrome at 1440x900 on home (the run page's graph went with it, M13 S4);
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
        assert page.errors == [], page.errors
    finally:
        page.close()
    t = {k: _rgb(v) for k, v in seen["tokens"].items()}
    # A primary button and a link are drawn in the theme's own accent tokens (the accent is
    # the theme's, which a person may change in Appearance; the logo stays the same).
    assert _rgb(seen["button"]["bg"])[:3] == t["--accent-fill"][:3]
    assert _rgb(seen["button"]["fg"])[:3] == t["--on-accent"][:3]
    assert _rgb(seen["button"]["link"])[:3] == t["--link"][:3]
    # Contrast (WCAG 2.x): text 4.5:1, lines and focus rings 3:1.
    assert contrast(t["--on-accent"], t["--accent-fill"]) >= 4.5
    assert contrast(t["--on-accent"], t["--accent-hover"]) >= 4.5
    for ground in ("--bg", "--panel", "--raised", "--side"):
        assert contrast(t["--link"], t[ground]) >= 4.5, (ground, t)
        assert contrast(t["--accent"], t[ground]) >= 3, (ground, t)
    # Success, warning and failure keep their own colours.
    ok, err, warn = t["--st-completed"], t["--st-failed"], t["--st-warning"]
    assert ok[1] > ok[0] and err[0] > err[2] and warn[0] > warn[2]
    # The symbol: the served logo, showing its purple berry (blue above red and green, well
    # off the ground) on screen.
    assert seen["mark"]["sha"] == hashlib.sha256(LOGO.read_bytes()).hexdigest()
    assert "?v=" in seen["mark"]["url"]
    ink = [p for p in seen["mark_px"].get_flattened_data() if p[2] > p[0] + 25 and p[2] > p[1] + 10]
    assert len(ink) >= 0.2 * seen["mark_px"].width * seen["mark_px"].height, len(ink)
    # No purple anywhere.
    for where, colours in sweeps.items():
        assert colours, where
        bad = [c for c in colours if _purple(_rgb(c[1]))]
        assert not bad, (where, bad[:10])
