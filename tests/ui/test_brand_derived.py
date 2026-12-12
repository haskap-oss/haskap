# tests/ui/test_brand_derived.py
# Purpose: Checks that every raster of the logo is derived from the one logo art,
#   harness/ui/assets/haskap-oss.svg (harness.ui.brand): each size a PNG of that size rendered
#   from the SVG, the ICO holding 16, 32 and 48, the served page versioning each by the SVG's
#   digest, and no stored favicon or icon left in harness/ui/assets.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path

import pytest
from PIL import Image

from harness.ui import brand

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "harness" / "ui" / "assets"
# A stand-in logo: a red square on a transparent ground, a quarter of the canvas inset.
RED = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
       b'<rect x="25" y="25" width="50" height="50" fill="#FF0000"/></svg>')


# Clears brand's in-memory caches before and after a test, so a test's SVG is not kept.
@pytest.fixture
def fresh():
    def clear():
        for f in (brand.svg, brand.digest, brand.png, brand.ico):
            f.cache_clear()
    clear()
    yield
    clear()


# Returns: the image in data, opened by Pillow and checked to be a PNG, in RGBA.
def _png(data: bytes) -> Image.Image:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    im = Image.open(io.BytesIO(data))
    assert im.format == "PNG"
    return im.convert("RGBA")


# Each derived name is a PNG of its size, square and transparent at the corners, rendered from
# the SVG: with a stand-in SVG in its place, the rasters show that SVG instead.
def test_each_derived_size_is_a_png_of_that_size_from_the_svg(fresh, tmp_path, monkeypatch):
    for name, size in brand.PNGS.items():
        im = _png(brand.asset(name))
        assert im.size == (size, size), name
        assert im.getpixel((0, 0))[3] == 0, name
        assert im.getchannel("A").getbbox(), name          # something is drawn
    assert brand.asset("haskap.png") is None and brand.asset("other.png") is None
    with pytest.raises(ValueError):
        brand.png(0)
    # Made from the SVG: another SVG in its place gives another picture, at the same sizes.
    red = tmp_path / "logo.svg"
    red.write_bytes(RED)
    monkeypatch.setattr(brand, "SVG", red)
    brand.svg.cache_clear()
    brand.png.cache_clear()
    for size in (16, 192, 512):
        im = _png(brand.png(size))
        assert im.size == (size, size)
        c = size // 2
        assert im.getpixel((c, c)) == (255, 0, 0, 255), size
        assert im.getpixel((size // 8, size // 8))[3] == 0, size


# The ICO holds the SVG rendered at 16, 32 and 48, each its own rendering.
def test_the_ico_holds_16_32_and_48(fresh):
    ico = Image.open(io.BytesIO(brand.asset("favicon.ico")))
    assert ico.format == "ICO"
    assert sorted(ico.info["sizes"]) == [(16, 16), (32, 32), (48, 48)]
    for size in (16, 32, 48):
        ico.size = (size, size)
        assert ico.convert("RGBA").tobytes() == _png(brand.png(size)).tobytes(), size


# Versioning follows the SVG: digest() is the SVG's SHA-256 (12 hex digits), the served page
# names every derived asset (and the SVG) with it, and another SVG gives another version.
def test_versioning_follows_the_svg_digest(fresh, tmp_path, monkeypatch):
    from harness.ui import server

    v = hashlib.sha256((ASSETS / "haskap-oss.svg").read_bytes()).hexdigest()[:12]
    assert brand.digest() == v
    page = server.page_bytes().decode()
    refs = dict(re.findall(r'(/favicon\.ico|/assets/[\w./-]+)\?v=(\w+)', page))
    for path in ("/favicon.ico", "/assets/favicon-48.png", "/assets/apple-touch-icon.png",
                 "/assets/haskap-oss.svg"):
        assert refs.get(path) == v, (path, refs.get(path))
    assert '<link rel="icon" href="/assets/haskap-oss.svg?v=' + v + '" type="image/svg+xml">' in page
    red = tmp_path / "logo.svg"
    red.write_bytes(RED)
    monkeypatch.setattr(brand, "SVG", red)
    brand.svg.cache_clear()
    brand.digest.cache_clear()
    assert brand.digest() == hashlib.sha256(RED).hexdigest()[:12] != v
    assert f"/favicon.ico?v={brand.digest()}" in server.page_bytes().decode()


# The SVG is the only logo the app keeps: no stored favicon, icon or logo raster in
# harness/ui/assets, and the web manifest names the derived PNG icons.
def test_no_stored_favicon_or_icon_remains():
    stored = sorted(p.name for p in ASSETS.rglob("*") if p.suffix.lower() in (".png", ".ico", ".icns"))
    assert stored == [], stored
    assert (ASSETS / "haskap-oss.svg").is_file()
    manifest = (ASSETS / "site.webmanifest").read_text(encoding="utf-8")
    for name in ("icon-192.png", "icon-512.png"):
        assert f"/assets/{name}" in manifest and name in brand.DERIVED
