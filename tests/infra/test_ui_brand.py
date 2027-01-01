# tests/infra/test_ui_brand.py
# Purpose: Checks the Haskap brand in the UI: its assets are served locally from a fixed
#   table, the page's policy refuses anything from elsewhere, a real browser loading the
#   page asks nothing of another origin, and every icon is made from the one logo.
# Used by: pytest (scripts/run_tests.py collects it).
# The page's assets are the logo, favicons, app icons and the bundled Geist font. The one
#   image kept is the logo art, harness/ui/assets/haskap-oss.svg (the purple berry with its
#   green stem); every favicon and icon is rendered from it in memory (harness.ui.brand),
#   transparent, with nothing behind it. No other drawing of it is served (no seasonal logo,
#   no old symbol).

from __future__ import annotations

import base64
import hashlib
import io
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.ui import brand, server
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "harness" / "ui" / "index.html"
ASSETS = ROOT / "harness" / "ui" / "assets"
SOURCE = ASSETS / "haskap-oss.svg"
# The approved logo, byte for byte: nothing here may redraw or replace it.
LOGO_SHA256 = "c4ff2c1eb0fde08c96579215e67d138340b507b68c042782c8a965d3b9cb8b26"
SHOTS = shots_folder("ui-brand")
# The logos Haskap no longer has: none may be served or kept anywhere in the repository.
OLD = {"logo.png", "logo-default.png", "logo-christmas.png", "logo-halloween.png",
       "haskap-symbol.png", "favicon.svg"}


# Returns: the image in data converted to RGBA (Pillow).
def _rgba(data: bytes):
    from PIL import Image

    return Image.open(io.BytesIO(data)).convert("RGBA")


# Returns: (status, headers, body) of a GET of url, for error statuses too.
def _fetch(url: str):
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


# Returns: the local paths that index.html (href and url(...)) and site.webmanifest (src)
#   name.
def _referenced() -> set[str]:
    page = PAGE.read_text(encoding="utf-8")
    refs = set(re.findall(r'href="(/[^"]+)"', page)) | set(re.findall(r'url\("(/[^"]+)"\)', page))
    manifest = (ASSETS / "site.webmanifest").read_text(encoding="utf-8")
    return refs | set(re.findall(r'"src": "(/[^"]+)"', manifest))


# Checks that every asset the page and manifest name is served with status 200, a body and
#   an image, font or manifest content type.
def test_every_asset_the_page_names_is_served_with_its_type(ui):
    refs = _referenced()
    assert {"/favicon.ico", "/assets/favicon-48.png", "/assets/haskap-oss.svg",
            "/assets/apple-touch-icon.png", "/assets/icon-192.png", "/assets/icon-512.png",
            "/assets/fonts/Geist-Variable.woff2", "/assets/fonts/InstrumentSerif-Italic.woff2", "/assets/site.webmanifest"} <= refs
    for ref in sorted(refs):
        status, headers, body = _fetch(ui["base"] + ref)
        assert status == 200 and body, ref
        assert headers["Content-Type"].split(";")[0] in (
            "image/svg+xml", "image/png", "image/x-icon", "font/woff2",
            "application/manifest+json"), (ref, headers["Content-Type"])


# Checks that traversal, encoded traversal, unknown and empty asset paths get 404 with no
#   source or page in the body.
@pytest.mark.parametrize("path", ["/assets/../server.py", "/assets/%2e%2e/server.py",
                                  "/assets/fonts/../../index.html", "/assets/nope.svg",
                                  "/assets/", "/assets//etc/passwd", "/assets/logo-christmas.png",
                                  "/assets/logo-halloween.png", "/assets/logo-default.png",
                                  "/assets/haskap-symbol.png", "/assets/favicon.svg"])
def test_nothing_outside_the_asset_table_is_served(ui, path):
    status, _headers, body = _fetch(ui["base"] + path)
    assert status == 404, (path, status)
    assert b"import" not in body and b"<html" not in body.lower()


# Checks that the page's Content-Security-Policy is server.PAGE_POLICY: nothing by default, scripts from this server's own
#   /page/ alone, and fonts, connections and images (plus data: images) from this server only.
def test_the_page_may_load_only_from_this_server(ui):
    _status, headers, _body = _fetch(ui["base"] + "/")
    policy = headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "font-src 'self'" in policy
    assert "connect-src 'self'" in policy and "img-src 'self' data:" in policy
    assert policy == server.PAGE_POLICY.format(scripts=ui["base"].partition("://")[2] + "/page/")


# Checks that the served page's title and brand text and the web app manifest's names are
#   all "Haskap" (the product name), none of them names the earlier product name, and the
#   brand mark is the one logo.
def test_the_served_page_manifest_and_favicon_name_the_product_haskap(ui):
    import json

    _status, _headers, page = _fetch(ui["base"] + "/")
    html = page.decode()
    assert re.search(r"<title>([^<]*)</title>", html).group(1) == "Haskap"
    brand = re.search(r'data-part="brand"><span[^>]*></span>([^<]*)</', html).group(1)
    assert brand == "Haskap"
    _status, _headers, body = _fetch(ui["base"] + "/assets/site.webmanifest")
    manifest = json.loads(body)
    assert (manifest["name"], manifest["short_name"]) == ("Haskap", "Haskap")
    assert re.search(r'--mark:url\("/assets/haskap-oss\.svg\?v=[0-9a-f]{12}"\)', html)
    assert not re.search(r"haskap[ _-]?mcp", html + json.dumps(manifest), re.IGNORECASE)
    assert not re.search(r"christmas|halloween|logo-default|haskap-symbol", html, re.IGNORECASE)


# Checks that the logo art has the approved hash and is the only image the UI keeps (every
#   raster is rendered from it, harness.ui.brand; no old logo left anywhere in the repository),
#   and that favicon.ico holds the 16, 32 and 48 pixel renderings.
def test_every_icon_is_made_from_the_one_logo():
    from PIL import Image

    assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == LOGO_SHA256
    assert brand.SVG == SOURCE
    images = {p.name for p in ASSETS.rglob("*") if p.suffix in (".png", ".ico", ".svg", ".icns")}
    # No other drawing of the logo: no tracing, lockup, seasonal logo or stored raster beside it.
    assert images == {"haskap-oss.svg"}, images
    left = [str(f.relative_to(ROOT)) for d in ("assets", "harness", "desktop", "docs", "dev")
            for f in (ROOT / d).rglob("*") if f.name in OLD | {"haskap.png"} and "node_modules" not in f.parts]
    assert left == [], left
    ico = Image.open(io.BytesIO(brand.ico()))
    assert sorted(ico.info["sizes"]) == [(16, 16), (32, 32), (48, 48)]
    for size in (16, 32, 48):
        ico.size = (size, size)
        assert ico.convert("RGBA").tobytes() == _rgba(brand.png(size)).tobytes()


# Checks that every derived PNG icon has transparent corners and the logo's own colours: its
#   purple berry (blue above red and green) and its green stem.
def test_the_icons_are_transparent_with_the_logo_s_colours():
    for name, size in brand.PNGS.items():
        im = _rgba(brand.png(size))
        w, h = im.size
        assert (w, h) == (size, size), name
        assert all(im.getpixel(c)[3] == 0 for c in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))), name
        if size >= 48:
            solid = [p for p in im.get_flattened_data() if p[3] > 200]
            assert sum(1 for p in solid if p[2] > p[0] + 20 and p[2] > p[1]) > len(solid) / 2, name
            assert any(p[1] > p[0] + 15 and p[1] > p[2] + 15 for p in solid), name


# Marks test as a browser test that is skipped where there is no headless Chrome.
# Returns: the marked test.
def browser(test):
    return pytest.mark.browser(pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")(test))


# Checks in headless Chrome that every request the signed-in page makes (favicon and font
#   included) goes to this server, Geist is the font in use, the title, brand text and hidden
#   symbol are right, and the symbol and the welcome show the one logo.
@browser
def test_a_browser_loading_the_page_asks_nothing_of_any_other_origin(ui, tmp_path):
    from tests.support import signin
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    requests: list[str] = []
    try:
        signin.open_signed_in(page, ui)
        out = page.js("""
            await until(() => view.kind === 'none' && document.getElementById('thread').childElementCount);
            await document.fonts.ready;
            const mark = document.querySelector('[data-part=brand] > span');
            return [document.fonts.check('800 16px Geist'), getComputedStyle(document.body).fontFamily,
                    document.title, mark.getAttribute('aria-hidden'),
                    document.querySelector('[data-part=brand]').textContent.trim(),
                    performance.getEntriesByType('resource').map(r => r.name),
                    getComputedStyle(mark).backgroundImage,
                    (document.querySelector('.welcome-logo') || {}).src || ''];""")
        # Everything the browser fetched, as the page saw it.
        requests = out[5] + [ui["base"] + "/"]
        fav = page.js("return [...document.querySelectorAll('link[rel~=icon]')].map(l => l.href)")
        assert not page.errors, page.errors
    finally:
        page.close()
    loaded, family, title, hidden, brand, _, mark_image, welcome = out
    assert loaded and family.lstrip('"').startswith("Geist"), family
    assert title == "Haskap" and brand == "Haskap" and hidden == "true"
    assert "/assets/haskap-oss.svg?v=" in mark_image and "/assets/haskap-oss.svg?v=" in welcome, out
    assert any("/assets/favicon" in f or f.endswith("/favicon.ico") or "favicon.ico?v=" in f
               for f in fav), fav
    assert any(r.split("?v=")[0].endswith("/assets/fonts/Geist-Variable.woff2") for r in requests), requests
    assert all(r.startswith(ui["base"]) for r in requests + fav), requests + fav


# Checks in headless Chrome, on Chrome's light and dark tab-strip colours with the colour
#   scheme emulated (not a real tab strip), that the favicon (the logo rendered, the same in
#   either scheme) has contrast of at least 3 on every strip, at 16 and 32 pixels.
# Side effects: Saves enlarged screenshots to the shots folder when one is set.
@browser
def test_the_favicon_reads_on_light_and_dark_tab_strips(tmp_path):
    from PIL import Image

    from tests.support.browser import Page

    # Returns: the WCAG contrast ratio of colours a and b.
    def contrast(a, b):
        # Returns: the WCAG relative luminance of colour c.
        def lum(c):
            v = [x / 255 for x in c[:3]]
            v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
            return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    strips = {"light": ["#FFFFFF", "#DEE1E6"], "dark": ["#202124", "#35363A"]}
    pngs = {s: base64.b64encode(brand.png(s)).decode() for s in (16, 32)}
    page = Page(tmp_path / "chrome", width=600, height=200)
    found = {}
    try:
        for scheme, colours in strips.items():
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            cells = "".join(
                f"<div style='background:{c};padding:12px;display:flex;gap:16px;align-items:center'>"
                f"<img src='data:image/png;base64,{pngs[16]}' width=16 height=16>"
                f"<img src='data:image/png;base64,{pngs[32]}' width=32 height=32></div>" for c in colours)
            page.goto("data:text/html;base64," + base64.b64encode(
                f"<body style='margin:0'>{cells}</body>".encode()).decode())
            page.js("await until(() => [...document.images].every(i => i.complete && i.naturalWidth)); return 1")
            shot = base64.b64decode(page.call("Page.captureScreenshot", format="png")["result"]["data"])
            im = Image.open(io.BytesIO(shot)).convert("RGB")
            if SHOTS.name:
                SHOTS.mkdir(parents=True, exist_ok=True)
                im.crop((0, 0, 200, 112)).resize((800, 448), Image.Resampling.NEAREST).save(
                    SHOTS / f"favicon-{scheme}.png")
            rows = page.js("return [...document.querySelectorAll('div')].map(d => [...d.querySelectorAll('img')]"
                           ".map(i => { const r = i.getBoundingClientRect(); return [r.x, r.y, r.width]; }))")
            for colour, imgs in zip(colours, rows, strict=True):
                bg = tuple(int(colour[k:k + 2], 16) for k in (1, 3, 5))
                for kind, (x, y, w) in zip(("png16", "png32"), imgs, strict=True):
                    px = [im.getpixel((int(x) + i, int(y) + j)) for i in range(int(w)) for j in range(int(w))]
                    ink = max(px, key=lambda p: contrast(p, bg))
                    found[(scheme, colour, kind)] = round(contrast(ink, bg), 1)
    finally:
        page.close()
    print(found)
    for (scheme, colour, kind), ratio in found.items():
        assert ratio >= 3, (scheme, colour, kind, ratio)
