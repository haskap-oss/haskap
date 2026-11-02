# tests/infra/test_ui_brand.py
# Purpose: Checks the Haskap brand in the UI: its assets are served locally from a fixed
#   table, the page's policy refuses anything from elsewhere, a real browser loading the
#   page asks nothing of another origin, and every icon is made from the one logo.
# Used by: pytest (scripts/run_tests.py collects it).
# The page's assets are the symbol, favicon, app icons and the bundled Geist font. Every
#   icon is assets/logo.png at the top of the repository, cropped and scaled whole by
#   scripts/brand/build_assets.py: transparent, in the logo's proportions, with nothing
#   behind it. The UI serves a byte-for-byte copy of the logo.

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.ui import server
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "harness" / "ui" / "index.html"
ASSETS = ROOT / "harness" / "ui" / "assets"
SOURCE = ROOT / "assets" / "logo.png"
# The approved logo, byte for byte (brand blue #526B98): nothing here may
# redraw or replace it.
LOGO_SHA256 = "c3bb622d0bdb2b892fc19252370de809c47c69afc7bc4386d5b699ae85c9173f"
SHOTS = shots_folder("ui-brand")
# The theme logos the appearance preferences choose between (page/appearance_studio.js):
# the default one is the logo itself, byte for byte; the seasonal ones decorate it.
SEASONAL = {"logo-christmas.png", "logo-halloween.png"}


# Returns: scripts/brand/build_assets.py loaded as a module.
def _build():
    spec = importlib.util.spec_from_file_location("build_assets", ROOT / "scripts" / "brand" / "build_assets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
    page = PAGE.read_text()
    refs = set(re.findall(r'href="(/[^"]+)"', page)) | set(re.findall(r'url\("(/[^"]+)"\)', page))
    manifest = (ASSETS / "site.webmanifest").read_text()
    return refs | set(re.findall(r'"src": "(/[^"]+)"', manifest))


# Checks that every asset the page and manifest name is served with status 200, a body and
#   an image, font or manifest content type.
def test_every_asset_the_page_names_is_served_with_its_type(ui):
    refs = _referenced()
    assert {"/favicon.ico", "/assets/favicon.svg", "/assets/haskap-symbol.png",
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
                                  "/assets/", "/assets//etc/passwd"])
def test_nothing_outside_the_asset_table_is_served(ui, path):
    status, _headers, body = _fetch(ui["base"] + path)
    assert status == 404, (path, status)
    assert b"import" not in body and b"<html" not in body.lower()


# Checks that the page's Content-Security-Policy is server.PAGE_POLICY: nothing by default,
#   and fonts, connections and images (plus data: images) from this server only.
def test_the_page_may_load_only_from_this_server(ui):
    _status, headers, _body = _fetch(ui["base"] + "/")
    policy = headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "font-src 'self'" in policy
    assert "connect-src 'self'" in policy and "img-src 'self' data:" in policy
    assert server.PAGE_POLICY == policy


# Checks that the served page's title and brand text, the web app manifest's names and the
#   SVG favicon's title and label are all "Haskap" (the product name), and none of them
#   names the earlier product name.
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
    _status, _headers, body = _fetch(ui["base"] + "/assets/favicon.svg")
    svg = body.decode()
    assert re.search(r"<title>([^<]*)</title>", svg).group(1) == "Haskap"
    assert 'aria-label="Haskap"' in svg
    assert not re.search(r"haskap[ _-]?mcp", html + svg + json.dumps(manifest), re.IGNORECASE)


# Checks that the source logo has the approved hash, the UI's copy equals it, every
#   committed icon is exactly what build_assets makes from it (no other image beside them),
#   and favicon.ico holds the 16, 32 and 48 pixel PNGs.
def test_every_icon_is_made_from_the_one_logo():
    assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == LOGO_SHA256
    # The UI's copy is the source, byte for byte.
    assert (ASSETS / "logo.png").read_bytes() == SOURCE.read_bytes()
    assert _build().SOURCE == SOURCE
    assert (ASSETS / "logo-default.png").read_bytes() == SOURCE.read_bytes()
    made = _build().icons(SOURCE)
    images = {p.name for p in ASSETS.rglob("*") if p.suffix in (".png", ".ico", ".svg")}
    # No other drawing of the logo: no tracing, lockup or export beside it, only the
    # theme logos.
    expected = {"logo.png", "logo-default.png", *SEASONAL, *made}
    assert images == expected, images ^ expected
    for name, data in made.items():
        kept = (ASSETS / name).read_bytes()
        if name.endswith(".png"):
            assert _rgba(kept).tobytes() == _rgba(data).tobytes(), name
        elif name.endswith(".svg"):
            assert kept.decode() == data.decode(), name
    from PIL import Image

    ico = Image.open(ASSETS / "favicon.ico")
    assert sorted(ico.info["sizes"]) == [(16, 16), (32, 32), (48, 48)]
    for size in (16, 32, 48):
        ico.size = (size, size)
        assert ico.convert("RGBA").tobytes() == _rgba((ASSETS / f"favicon-{size}.png").read_bytes()).tobytes()


# Checks that every PNG icon and the image embedded in favicon.svg has transparent corners,
#   the logo's aspect ratio, and only brand-blue visible pixels, and that the SVG embeds one
#   image and draws no shapes.
def test_the_icons_are_transparent_in_the_logo_s_proportions_with_nothing_behind():
    from PIL import Image

    src = Image.open(SOURCE).convert("RGBA")
    box = src.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    ratio = (box[2] - box[0]) / (box[3] - box[1])
    brand = (0x52, 0x6B, 0x98)
    svg = (ASSETS / "favicon.svg").read_text()
    embedded = re.findall(r'href="data:image/png;base64,([^"]+)"', svg)
    icons = {p.name: Image.open(p).convert("RGBA") for p in ASSETS.glob("*.png")
             if p.name not in {"logo.png", "logo-default.png", *SEASONAL}}
    icons["favicon.svg (embedded)"] = _rgba(base64.b64decode(embedded[0]))
    for name, im in icons.items():
        w, h = im.size
        assert all(im.getpixel(c)[3] == 0 for c in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))), name
        a = im.getchannel("A")
        b = a.point(lambda v: 255 if v > 128 else 0).getbbox()
        # Whole pixels at 16 px round the symbol's sides by up to one each.
        assert abs((b[2] - b[0]) / (b[3] - b[1]) - ratio) <= 1.5 / min(b[2] - b[0], b[3] - b[1]) + 0.01, name
        # Every pixel that shows is the logo's brand blue: no white, paper or
        # coloured tile, square or disc behind it.
        solid = [p for p in im.get_flattened_data() if p[3] > 128]
        assert solid and all(max(abs(p[k] - brand[k]) for k in range(3)) <= 24 for p in solid), name
    # A seasonal logo is drawn over the same transparent ground: no tile behind it.
    for name in SEASONAL:
        im = Image.open(ASSETS / name).convert("RGBA")
        w, h = im.size
        assert w == h and all(im.getpixel(c)[3] == 0 for c in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))), name
    # The SVG favicon holds the image, not a tracing, and draws nothing behind it.
    assert len(embedded) == 1 and "<path" not in svg
    assert not re.search(r"<(rect|circle|ellipse|polygon)\b", svg)


# Marks test as a browser test that is skipped where there is no headless Chrome.
# Returns: the marked test.
def browser(test):
    return pytest.mark.browser(pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")(test))


# Checks in headless Chrome that every request the signed-in page makes (favicon and font
#   included) goes to this server, Geist is the font in use, and the title, brand text and
#   hidden symbol are right.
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
                    performance.getEntriesByType('resource').map(r => r.name)];""")
        # Everything the browser fetched, as the page saw it.
        requests = out[5] + [ui["base"] + "/"]
        fav = page.js("return [...document.querySelectorAll('link[rel~=icon]')].map(l => l.href)")
        assert not page.errors, page.errors
    finally:
        page.close()
    loaded, family, title, hidden, brand, _ = out
    assert loaded and family.lstrip('"').startswith("Geist"), family
    assert title == "Haskap" and brand == "Haskap" and hidden == "true"
    assert any(r.split("?v=")[0].endswith("/assets/fonts/Geist-Variable.woff2") for r in requests), requests
    assert all(r.startswith(ui["base"]) for r in requests + fav), requests + fav


# Checks in headless Chrome, on Chrome's light and dark tab-strip colours with the colour
#   scheme emulated (not a real tab strip), that the SVG favicon has contrast of at least 3
#   on every strip and the PNG on light strips.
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
    svg = base64.b64encode((ASSETS / "favicon.svg").read_bytes()).decode()
    png = base64.b64encode((ASSETS / "favicon-32.png").read_bytes()).decode()
    page = Page(tmp_path / "chrome", width=600, height=200)
    found = {}
    try:
        for scheme, colours in strips.items():
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            cells = "".join(
                f"<div style='background:{c};padding:12px;display:flex;gap:16px;align-items:center'>"
                f"<img src='data:image/svg+xml;base64,{svg}' width=16 height=16>"
                f"<img src='data:image/svg+xml;base64,{svg}' width=32 height=32>"
                f"<img src='data:image/png;base64,{png}' width=16 height=16>"
                f"<img src='data:image/png;base64,{png}' width=32 height=32></div>" for c in colours)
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
                for kind, (x, y, w) in zip(("svg16", "svg32", "png16", "png32"), imgs, strict=True):
                    px = [im.getpixel((int(x) + i, int(y) + j)) for i in range(int(w)) for j in range(int(w))]
                    ink = max(px, key=lambda p: contrast(p, bg))
                    found[(scheme, colour, kind)] = round(contrast(ink, bg), 1)
    finally:
        page.close()
    print(found)
    # The SVG, which follows the scheme, reads on every strip; a PNG, which
    # cannot, reads on light strips.
    for (scheme, colour, kind), ratio in found.items():
        if kind.startswith("svg") or scheme == "light":
            assert ratio >= 3, (scheme, colour, kind, ratio)


# Checks in headless Chrome that under a dark scheme the SVG favicon has the same alpha as
#   under a light one, shows only paper-coloured pixels, and keeps transparent corners in
#   both schemes.
@browser
def test_the_dark_scheme_favicon_is_the_image_s_own_silhouette(tmp_path):
    from PIL import Image, ImageChops

    from tests.support.browser import Page

    svg = base64.b64encode((ASSETS / "favicon.svg").read_bytes()).decode()
    page = Page(tmp_path / "chrome", width=128, height=128)
    shots = {}
    try:
        page.call("Emulation.setDefaultBackgroundColorOverride", color={"r": 0, "g": 0, "b": 0, "a": 0})
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.goto("data:text/html;base64," + base64.b64encode(
                f"<body style='margin:0;background:transparent'><img style='display:block' "
                f"src='data:image/svg+xml;base64,{svg}' width=128 height=128></body>".encode()).decode())
            page.js("await until(() => document.images[0].complete && document.images[0].naturalWidth); return 1")
            shot = base64.b64decode(page.call("Page.captureScreenshot", format="png")["result"]["data"])
            shots[scheme] = Image.open(io.BytesIO(shot)).convert("RGBA")
    finally:
        page.close()
    light, dark = shots["light"], shots["dark"]
    diff = ImageChops.difference(light.getchannel("A"), dark.getchannel("A"))
    assert diff.getbbox() is None or max(diff.get_flattened_data()) <= 2, "the silhouette changed"
    assert light.getchannel("A").getbbox() is not None
    paper = (0xFA, 0xF9, 0xF7)
    solid = [p for p in dark.get_flattened_data() if p[3] > 128]
    assert solid and all(max(abs(p[k] - paper[k]) for k in range(3)) <= 3 for p in solid)
    # Nothing behind it: the corners stay transparent in both schemes.
    for im in (light, dark):
        assert all(im.getpixel(c)[3] == 0 for c in ((0, 0), (127, 0), (0, 127), (127, 127)))
