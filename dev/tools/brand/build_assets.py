# dev/tools/brand/build_assets.py
# Purpose: Writes the UI's logo copy, icons and (given a font file) its font subset from assets/logo.png.
# Used by: run directly (see CONTRIBUTING.md, the logo); no importer or Makefile target.
#
#     .venv/bin/python scripts/brand/build_assets.py            # icons
#     uv run --with fonttools --with brotli python scripts/brand/build_assets.py FONT.ttf
#                                                               # icons and font
#
# Source: assets/logo.png, the approved symbol on a transparent background and
# the only drawing of it. harness/ui/assets/logo.png is a byte-for-byte copy
# for the UI server to serve. Every icon is that image cropped to the symbol and
# scaled whole: same proportions and transparency, nothing traced or redrawn.
#   * haskap-symbol.png: the page's mark and the conversation avatar;
#   * favicon-16/32/48.png and favicon.ico: browser tabs;
#   * favicon.svg: the 128 px icon inside an SVG that follows the browser's
#     colour scheme: in a dark scheme the image's exact silhouette flooded with
#     the brand's paper colour (the blue on a dark tab strip reads below 3:1);
#     in a light one, the image as it is;
#   * apple-touch-icon.png, icon-192.png, icon-512.png: home screens and the
#     web manifest, with the room launchers expect.
# With FONT.ttf (Manrope, variable, wght 200-800, SIL OFL 1.1), also writes the
# UI's Latin subset to harness/ui/assets/fonts/Manrope-Variable.woff2.

from __future__ import annotations

import base64
import io
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
ASSETS = ROOT / "harness" / "ui" / "assets"
SOURCE = ROOT / "assets" / "logo.png"
PAPER = "#FAF9F7"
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


# Returns: An SVG embedding icon as PNG data that, in a dark colour scheme,
#   fills its alpha with PAPER.
def favicon_svg(icon: Image.Image) -> str:
    side = icon.width
    data = base64.b64encode(_png(icon)).decode()
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {side} {side}" '
            f'role="img" aria-label="Haskap">\n<title>Haskap</title>\n'
            f'<filter id="paper"><feFlood flood-color="{PAPER}"/>'
            f'<feComposite in2="SourceAlpha" operator="in"/></filter>\n'
            f'<style>@media (prefers-color-scheme:dark){{image{{filter:url(#paper)}}}}</style>\n'
            f'<image width="{side}" height="{side}" href="data:image/png;base64,{data}"/>\n</svg>\n')


# Returns: Every icon, by file name, made from src.
def icons(src: Path = SOURCE) -> dict[str, bytes]:
    sym = symbol(src)
    w, h = sym.size
    out = {"haskap-symbol.png": _png(scaled(sym, 256, round(256 * h / w)))}
    # Tabs: tight, for the most pixels at 16 px.
    tabs = {s: square(sym, s, 1.06) for s in (16, 32, 48)}
    for s, im in tabs.items():
        out[f"favicon-{s}.png"] = _png(im)
    buf = io.BytesIO()
    tabs[48].save(buf, "ICO", sizes=[(16, 16), (32, 32), (48, 48)],
                  append_images=[tabs[16], tabs[32]])
    out["favicon.ico"] = buf.getvalue()
    out["favicon.svg"] = favicon_svg(square(sym, 128, 1.06)).encode()
    # Home screens and launchers: more room around the symbol.
    for name, s in (("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512)):
        out[name] = _png(square(sym, s, 1.4))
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


# Writes the logo copy and every icon into harness/ui/assets/, and the font
# subset when argv names a font file; overwrites existing files.
def main(argv: list[str]) -> None:
    (ASSETS / "logo.png").write_bytes(SOURCE.read_bytes())
    print("harness/ui/assets/logo.png  copied from assets/logo.png")
    for name, data in icons().items():
        (ASSETS / name).write_bytes(data)
        print(f"harness/ui/assets/{name}  {len(data)} bytes")
    if argv:
        font(Path(argv[0]))
        print("harness/ui/assets/fonts/Manrope-Variable.woff2")


if __name__ == "__main__":
    main(sys.argv[1:])
