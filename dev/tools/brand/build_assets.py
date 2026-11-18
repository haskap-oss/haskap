# dev/tools/brand/build_assets.py
# Purpose: Writes the UI's logo, its icons, the desktop app's icons and (given a font file) the
#   UI's font subset, all from assets/haskap.png.
# Used by: run directly; no importer or Makefile target. tests/infra/test_ui_brand.py checks the
#   committed files are exactly what it makes.
#
#     .venv/bin/python dev/tools/brand/build_assets.py            # icons
#     uv run --with fonttools --with brotli python dev/tools/brand/build_assets.py FONT.ttf
#                                                                 # icons and font
#
# Source: assets/haskap.png (4096 x 4096), the approved logo (the purple berry with its green
# stem) on a transparent background and the only drawing of it. Every image is that logo
# cropped to the symbol and scaled whole: same proportions, colours and transparency, nothing
# traced or redrawn.
#   * harness/ui/assets/haskap.png (512 px): the one logo the page shows (sidebar mark,
#     welcome, conversation avatar, loading placeholder);
#   * favicon-16/32/48.png and favicon.ico: browser tabs, tight for the most pixels;
#   * apple-touch-icon.png, icon-192.png, icon-512.png: home screens and the web manifest,
#     with the room launchers expect;
#   * the desktop app: desktop/electron/build/icon.png and icon.icns, desktop/windows/icon.ico
#     and its startup page's logo, desktop/electron/startup/assets/haskap.png.
# With FONT.ttf (Manrope, variable, wght 200-800, SIL OFL 1.1), also writes the
# UI's Latin subset to harness/ui/assets/fonts/Manrope-Variable.woff2.

from __future__ import annotations

import io
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
ASSETS = ROOT / "harness" / "ui" / "assets"
DESKTOP = ROOT / "desktop"
SOURCE = ROOT / "assets" / "haskap.png"
# Alpha at or below this is the source's faint edge noise, not the symbol.
EDGE = 8


# Returns: The logo cropped to the symbol (alpha above EDGE), in premultiplied
#   RGBA so scaling does not pull the transparent pixels' black into the edges.
def symbol(src: Path = SOURCE) -> Image.Image:
    im = Image.open(src).convert("RGBA")
    box = im.getchannel("A").point(lambda a: 255 if a > EDGE else 0).getbbox()
    return im.crop(box).convert("RGBa")


# Returns: The symbol resized (Lanczos) to width by height, in RGBA.
def scaled(sym: Image.Image, width: int, height: int) -> Image.Image:
    return sym.resize((width, height), Image.Resampling.LANCZOS).convert("RGBA")


# Returns: The symbol centred on a transparent side by side square, its
#   longer side side / margin pixels.
def square(sym: Image.Image, side: int, margin: float) -> Image.Image:
    w, h = sym.size
    k = side / (max(w, h) * margin)
    sw, sh = max(1, round(w * k)), max(1, round(h * k))
    out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    out.alpha_composite(scaled(sym, sw, sh), ((side - sw) // 2, (side - sh) // 2))
    return out


# Returns: The image as optimised PNG bytes.
def _png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# Returns: Every UI image, by file name in harness/ui/assets/, made from src.
def icons(src: Path = SOURCE) -> dict[str, bytes]:
    sym = symbol(src)
    out = {"haskap.png": _png(square(sym, 512, 1.04))}
    # Tabs: tight, for the most pixels at 16 px.
    tabs = {s: square(sym, s, 1.04) for s in (16, 32, 48)}
    for s, im in tabs.items():
        out[f"favicon-{s}.png"] = _png(im)
    buf = io.BytesIO()
    tabs[48].save(buf, "ICO", sizes=[(16, 16), (32, 32), (48, 48)],
                  append_images=[tabs[16], tabs[32]])
    out["favicon.ico"] = buf.getvalue()
    # Home screens and launchers: more room around the symbol.
    for name, s in (("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512)):
        out[name] = _png(square(sym, s, 1.4))
    return out


# Returns: The desktop app's images, by path under desktop/, made from src.
def desktop_icons(src: Path = SOURCE) -> dict[str, bytes]:
    sym = symbol(src)
    app = square(sym, 512, 1.2)
    out = {"electron/build/icon.png": _png(app),
           "electron/startup/assets/haskap.png": _png(square(sym, 512, 1.04))}
    buf = io.BytesIO()
    app.save(buf, "ICNS", sizes=[(128, 128), (256, 256), (512, 512)])
    out["electron/build/icon.icns"] = buf.getvalue()
    buf = io.BytesIO()
    square(sym, 256, 1.2).save(buf, "ICO", sizes=[(256, 256)])
    out["windows/icon.ico"] = buf.getvalue()
    return out


# Writes the UI's font: the variable font (every weight), Latin and a few
# symbols only, as WOFF2, reproducibly (no timestamp recalculation).
def font(font_path: Path) -> None:
    from fontTools.subset import Options, Subsetter
    from fontTools.ttLib import TTFont

    fonts = ASSETS / "fonts"
    fonts.mkdir(exist_ok=True)
    # recalcTimestamp off: the same inputs build the same bytes.
    tt = TTFont(font_path, lazy=False, recalcTimestamp=False)
    opts = Options()
    opts.flavor = "woff2"
    opts.layout_features = ["kern", "liga", "calt", "tnum"]
    sub = Subsetter(opts)
    sub.populate(unicodes=list(range(0x20, 0x7F)) + list(range(0xA0, 0x180))
                 + [0x2013, 0x2014, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2026,
                    0x2190, 0x2192, 0x2212, 0x2713, 0x2717, 0x25CB, 0x25CF, 0x00B7])
    sub.subset(tt)
    tt.flavor = "woff2"
    tt.save(fonts / "Manrope-Variable.woff2")


# Writes every image into harness/ui/assets/ and desktop/, and the font subset when argv
# names a font file; overwrites existing files.
def main(argv: list[str]) -> None:
    for name, data in icons().items():
        (ASSETS / name).write_bytes(data)
        print(f"harness/ui/assets/{name}  {len(data)} bytes")
    for name, data in desktop_icons().items():
        (DESKTOP / name).write_bytes(data)
        print(f"desktop/{name}  {len(data)} bytes")
    if argv:
        font(Path(argv[0]))
        print("harness/ui/assets/fonts/Manrope-Variable.woff2")


if __name__ == "__main__":
    main(sys.argv[1:])
