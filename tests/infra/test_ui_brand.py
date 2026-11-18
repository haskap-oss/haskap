# tests/infra/test_ui_brand.py
# Purpose: Checks the Haskap brand in the UI: its assets are served locally from a fixed
#   table, the page's policy refuses anything from elsewhere, a real browser loading the
#   page asks nothing of another origin, and every icon is made from the one logo.
# Used by: pytest (scripts/run_tests.py collects it).
# The page's assets are the logo, favicons, app icons and the bundled Geist font. Every
#   image is assets/haskap.png at the top of the repository (the purple berry with its green
#   stem), cropped and scaled whole by dev/tools/brand/build_assets.py: transparent, in the
#   logo's proportions and colours, with nothing behind it. The UI serves one 512 px logo,
#   never the 4096 px original, and no other drawing of it (no seasonal logo, no old symbol).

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
SOURCE = ROOT / "assets" / "haskap.png"
# The approved logo, byte for byte: nothing here may redraw or replace it.
LOGO_SHA256 = "3384082835568465dde99a633e148ccb4959d828a32e980251f800298d7139ab"
SHOTS = shots_folder("ui-brand")
# The logos Haskap no longer has: none may be served or kept anywhere in the repository.
OLD = {"logo.png", "logo-default.png", "logo-christmas.png", "logo-halloween.png",
       "haskap-symbol.png", "favicon.svg"}


# Returns: dev/tools/brand/build_assets.py loaded as a module.
def _build():
    spec = importlib.util.spec_from_file_location("build_assets", ROOT / "dev" / "tools" / "brand" / "build_assets.py")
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
    assert {"/favicon.ico", "/assets/favicon-48.png", "/assets/haskap.png",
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


# Checks that the page's Content-Security-Policy is server.PAGE_POLICY: nothing by default,
#   and fonts, connections and images (plus data: images) from this server only.
def test_the_page_may_load_only_from_this_server(ui):
    _status, headers, _body = _fetch(ui["base"] + "/")
    policy = headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "font-src 'self'" in policy
    assert "connect-src 'self'" in policy and "img-src 'self' data:" in policy
    assert server.PAGE_POLICY == policy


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
    assert re.search(r'--mark:url\("/assets/haskap\.png\?v=[0-9a-f]{12}"\)', html)
    assert not re.search(r"haskap[ _-]?mcp", html + json.dumps(manifest), re.IGNORECASE)
    assert not re.search(r"christmas|halloween|logo-default|haskap-symbol", html, re.IGNORECASE)


# Checks that the source logo has the approved hash, every committed image of the UI and the
#   desktop app is exactly what build_assets makes from it (no other image beside them, and no
#   old logo left anywhere in the repository), the served logo is 512 px and small, and
#   favicon.ico holds the 16, 32 and 48 pixel PNGs.
def test_every_icon_is_made_from_the_one_logo():
    assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == LOGO_SHA256
    assert _build().SOURCE == SOURCE
    made = _build().icons(SOURCE)
    images = {p.name for p in ASSETS.rglob("*") if p.suffix in (".png", ".ico", ".svg")}
    # No other drawing of the logo: no tracing, lockup, seasonal logo or export beside it.
    assert images == set(made), images ^ set(made)
    for name, data in made.items():
        assert _rgba((ASSETS / name).read_bytes()).tobytes() == _rgba(data).tobytes(), name
    for name, data in _build().desktop_icons(SOURCE).items():
        kept = (ROOT / "desktop" / name).read_bytes()
        if name.endswith(".png"):
            assert _rgba(kept).tobytes() == _rgba(data).tobytes(), name
        else:
            assert kept == data, name
    logo = _rgba((ASSETS / "haskap.png").read_bytes())
    assert logo.size == (512, 512) and (ASSETS / "haskap.png").stat().st_size < 150_000
    # No old logo is kept anywhere Haskap's own files are.
    left = [str(f.relative_to(ROOT)) for d in ("assets", "harness", "desktop", "docs", "dev")
            for f in (ROOT / d).rglob("*") if f.name in OLD and "node_modules" not in f.parts]
    assert left == [], left
    from PIL import Image

    ico = Image.open(ASSETS / "favicon.ico")
    assert sorted(ico.info["sizes"]) == [(16, 16), (32, 32), (48, 48)]
    for size in (16, 32, 48):
        ico.size = (size, size)
        assert ico.convert("RGBA").tobytes() == _rgba((ASSETS / f"favicon-{size}.png").read_bytes()).tobytes()


# Checks that every PNG icon has transparent corners, the logo's aspect ratio, and only the
#   logo's own colours where it shows: as much of its box covered as the logo covers (no tile,
#   square or disc behind it) and its purple berry and green stem both there.
def test_the_icons_are_transparent_in_the_logo_s_proportions_with_nothing_behind():
    from PIL import Image

    src = Image.open(SOURCE).convert("RGBA")
    box = src.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    ratio = (box[2] - box[0]) / (box[3] - box[1])
    crop = src.crop(box).getchannel("A")
    cover = sum(1 for v in crop.resize((256, 256)).get_flattened_data() if v > 128) / 256 ** 2
    icons = {p.name: Image.open(p).convert("RGBA") for p in ASSETS.glob("*.png")}
    icons["desktop icon.png"] = Image.open(ROOT / "desktop/electron/build/icon.png").convert("RGBA")
    for name, im in icons.items():
        w, h = im.size
        assert all(im.getpixel(c)[3] == 0 for c in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))), name
        a = im.getchannel("A")
        b = a.point(lambda v: 255 if v > 128 else 0).getbbox()
        # Whole pixels at 16 px round the symbol's sides by up to one each.
        assert abs((b[2] - b[0]) / (b[3] - b[1]) - ratio) <= 1.5 / min(b[2] - b[0], b[3] - b[1]) + 0.01, name
        # Nothing behind it: the symbol's box is covered as much as the logo covers its own.
        inner = a.crop(b)
        shown = sum(1 for v in inner.get_flattened_data() if v > 128) / (inner.width * inner.height)
        assert abs(shown - cover) <= 0.08, (name, shown, cover)
        if min(w, h) >= 48:
            # Its colours: the purple berry (blue above red and green) and the green stem.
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
    assert "/assets/haskap.png?v=" in mark_image and "/assets/haskap.png?v=" in welcome, out
    assert any("/assets/favicon" in f or f.endswith("/favicon.ico") or "favicon.ico?v=" in f
               for f in fav), fav
    assert any(r.split("?v=")[0].endswith("/assets/fonts/Geist-Variable.woff2") for r in requests), requests
    assert all(r.startswith(ui["base"]) for r in requests + fav), requests + fav


# Checks in headless Chrome, on Chrome's light and dark tab-strip colours with the colour
#   scheme emulated (not a real tab strip), that the favicon (the logo's own PNG, the same in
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
    pngs = {s: base64.b64encode((ASSETS / f"favicon-{s}.png").read_bytes()).decode() for s in (16, 32)}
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
