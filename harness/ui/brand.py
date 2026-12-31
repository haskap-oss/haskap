# harness/ui/brand.py
# Purpose: Every raster of Haskap's logo, rendered in memory from the one logo art,
#   harness/ui/assets/haskap-oss.svg: the favicons, the app icons and the desktop app's icons.
# Used by: harness.ui.server (the derived /assets/ names and /favicon.ico); harness.desktop_icons
#   (the desktop app's icon files, written before packaging); tests/ui/test_brand.py.
#
# The SVG is the only logo the repository keeps for the app (the README's PNG,
# assets/haskap-oss.png, is the README's own). Each size is the whole SVG rendered square
# on a transparent background by resvg (resvg-py, pinned in requirements.lock), cached in
# memory per size; this module writes nothing (the desktop app's icon files are written by
# harness.desktop_icons, outside the UI). digest() is the SVG's, so every derived file changes
# version when the SVG does.

from __future__ import annotations

import functools
import hashlib
import io
import struct
from pathlib import Path

SVG = Path(__file__).resolve().parent / "assets" / "haskap-oss.svg"
ICO_SIZES = (16, 32, 48)
# The rasters the server serves, by their /assets/ name (and /favicon.ico), each a size of
# the SVG; "favicon.ico" holds ICO_SIZES.
PNGS = {"favicon-16.png": 16, "favicon-32.png": 32, "favicon-48.png": 48,
        "apple-touch-icon.png": 180, "icon-192.png": 192, "icon-512.png": 512}
DERIVED = (*PNGS, "favicon.ico")


# Returns: the SVG's bytes, read once (a replaced SVG needs a restart, as other code does).
@functools.cache
def svg() -> bytes:
    return SVG.read_bytes()


# Returns: the first 12 hex digits of the SVG's SHA-256, the version of every derived file.
@functools.cache
def digest() -> str:
    return hashlib.sha256(svg()).hexdigest()[:12]


# Returns: a size x size PNG of the whole SVG on a transparent background.
# Errors: ValueError for a size below 1; ImportError when resvg-py is not installed
#   (./setup.sh installs it from requirements.lock).
@functools.cache
def png(size: int) -> bytes:
    if size < 1:
        raise ValueError(f"size must be at least 1, not {size}")
    import resvg_py

    return bytes(resvg_py.svg_to_bytes(svg_string=svg().decode("utf-8"), width=size, height=size,
                                       skip_system_fonts=True))


# Returns: the PIL image of png(size), in RGBA.
def _image(size: int):
    from PIL import Image

    return Image.open(io.BytesIO(png(size))).convert("RGBA")


# Returns: an ICO holding the SVG at ICO_SIZES (by default 16, 32 and 48), each rendered at
#   its own size (not scaled down from a larger one) and held as the PNG it is. (Written here:
#   loading Pillow for it was a tenth of what Haskap does until its first page shows.)
@functools.cache
def ico(sizes: tuple[int, ...] = ICO_SIZES) -> bytes:
    pngs = [(s, png(s)) for s in sorted(sizes)]
    # (Each image's row: its sides, 0 for 256, no palette, one plane of 32 bits, its length and place.)
    at, rows = 6 + 16 * len(pngs), b""
    for s, data in pngs:
        rows += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), at)
        at += len(data)
    return struct.pack("<HHH", 0, 1, len(pngs)) + rows + b"".join(data for _, data in pngs)


# Returns: an ICNS of the SVG (macOS app icon), with its 16 to 1024 px images.
def icns() -> bytes:
    out = io.BytesIO()
    big = 1024
    _image(big).save(out, format="ICNS",
                     append_images=[_image(s) for s in (16, 32, 64, 128, 256, 512)])
    return out.getvalue()


# Returns: the bytes of a derived /assets/ name (DERIVED), or None for any other name.
def asset(name: str) -> bytes | None:
    if name == "favicon.ico":
        return ico()
    size = PNGS.get(name)
    return png(size) if size else None
