# harness/ui/brand.py
# Purpose: Every raster of Haskap's logo, rendered in memory from the one logo art,
#   harness/ui/assets/haskap-oss.svg: the favicons, the app icons and the desktop app's icons.
# Used by: harness.ui.server (the derived /assets/ names and /favicon.ico); desktop/electron/build.cjs
#   (python -m harness.ui.brand desktop, before packaging); tests/ui/test_brand.py.
#
# The SVG is the only logo the repository keeps for the app (the README's PNG,
# assets/haskap-oss.png, is the README's own). Each size is the whole SVG rendered square
# on a transparent background by resvg (resvg-py, pinned in requirements.lock), cached in
# memory per size; nothing is written to disk by the server. digest() is the SVG's, so every
# derived file changes version when the SVG does.
#
#     .venv/bin/python -m harness.ui.brand desktop [--electron DIR] [--windows DIR]
#
# writes the desktop app's build/icon.png (512 px), build/icon.icns and the Windows icon.ico,
# and copies the SVG to the startup page's assets (startup/assets/haskap-oss.svg).

from __future__ import annotations

import functools
import hashlib
import io
import sys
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
#   its own size (not scaled down from a larger one).
@functools.cache
def ico(sizes: tuple[int, ...] = ICO_SIZES) -> bytes:
    big = max(sizes)
    out = io.BytesIO()
    _image(big).save(out, format="ICO", sizes=[(s, s) for s in sizes],
                     append_images=[_image(s) for s in sizes if s != big])
    return out.getvalue()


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


# Writes the desktop app's icons and the startup page's logo, all from the SVG:
#   <electron>/build/icon.png (512 px, the Linux package and window icon),
#   <electron>/build/icon.icns (macOS), <windows>/icon.ico (16 to 256 px, the Windows
#   installer) and <electron>/startup/assets/haskap-oss.svg (the SVG's own bytes).
# Returns: the paths written.
def write_desktop(electron: Path, windows: Path) -> list[Path]:
    files = {electron / "build" / "icon.png": png(512),
             electron / "build" / "icon.icns": icns(),
             windows / "icon.ico": ico((16, 24, 32, 48, 64, 128, 256)),
             electron / "startup" / "assets" / "haskap-oss.svg": svg()}
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_bytes() != data:
            path.write_bytes(data)
    return list(files)


# `python -m harness.ui.brand desktop [--electron DIR] [--windows DIR]`: writes the desktop
# app's icons (write_desktop). Returns: the exit status.
def main(argv: list[str]) -> int:
    import argparse

    root = Path(__file__).resolve().parents[2]
    p = argparse.ArgumentParser(prog="python -m harness.ui.brand")
    p.add_argument("what", choices=["desktop"])
    p.add_argument("--electron", type=Path, default=root / "desktop" / "electron")
    p.add_argument("--windows", type=Path, default=root / "desktop" / "windows")
    a = p.parse_args(argv)
    try:
        written = write_desktop(a.electron, a.windows)
    except ImportError as e:
        print(f"The logo cannot be rendered: {e}. Run ./setup.sh to install Haskap's Python "
              "packages (resvg-py among them), then build again.", file=sys.stderr)
        return 1
    for path in written:
        print(f"brand: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
