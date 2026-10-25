# harness/specialists/inspection.py
# Purpose: Plans how a page is shown to the visual inspector: tiles, an overview and closer views.
# Used by: harness.specialists.runners, harness.loop.engine, harness.agents.closer_view_tool,
#   scripts.plan_probe.

# A full-page screenshot of a long page scaled to a model's image size makes small text
# unreadable (a 4,000-pixel page at 1,568 pixels is shown at under 40%). So each viewport is
# shown as tiles (viewport-high pieces at the page's width, each overlapping the one before
# by OVERLAP of the height, captured at CAPTURE_SCALE and sent at one image pixel per page
# pixel), an overview only when the page is taller than one viewport (the whole page fitted
# to OVERVIEW_EDGE, for layout), and closer views on request (a region of a tile cut from
# its capture, so at CAPTURE_SCALE times the detail).
# Limits: MAX_IMAGES images in the opening message (Anthropic's API applies stricter image
# size limits to a request with more than 20 images) and MAX_TILES tiles per viewport, both
# defaults of plan; MAX_CLOSER_VIEWS closer views (enforced by harness.agents.closer_view_tool);
# IMAGE_EDGE for a closer view (closer). Rows below the last tile are reported by
# ViewportPlan.not_inspected.
# Deterministic: geometry and image files only; no browser, no model.

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

MAX_IMAGES = 16
MAX_TILES = 6
MAX_CLOSER_VIEWS = 4
OVERLAP = 0.10
CAPTURE_SCALE = 2
OVERVIEW_EDGE = 1568
IMAGE_EDGE = 1568
MIN_REGION = 32


# One tile: the page rows [top, bottom) it shows.
@dataclass
class Tile:
    top: int
    bottom: int


# What one viewport shows: its tiles (from the top of the page) and whether an overview is
# added; sizes are in page pixels.
@dataclass
class ViewportPlan:
    width: int
    height: int
    page_height: int
    tiles: list[Tile] = field(default_factory=list)
    overview: bool = False

    # Returns how many page rows each tile shares with the one before.
    @property
    def overlap(self) -> int:
        return round(self.height * OVERLAP)

    # Returns the page rows the tiles cover, as [[0, bottom of the last tile]]; [] without tiles.
    @property
    def inspected(self) -> list[list[int]]:
        return [[0, self.tiles[-1].bottom]] if self.tiles else []

    # Returns the page rows below the last tile, as [[start, end]]; [] when the tiles reach
    # the bottom of the page.
    @property
    def not_inspected(self) -> list[list[int]]:
        end = self.tiles[-1].bottom if self.tiles else 0
        return [[end, self.page_height]] if end < self.page_height else []


# Returns up to limit tiles from the top of the page, each view_height rows (the last one
# cut at the page's bottom) and overlapping the one before; one tile for an empty page.
def tiles_for(page_height: int, view_height: int, limit: int) -> list[Tile]:
    step = max(1, view_height - round(view_height * OVERLAP))
    out: list[Tile] = []
    top = 0
    while top < max(page_height, 1) and len(out) < limit:
        out.append(Tile(top, min(top + view_height, max(page_height, 1))))
        if top + view_height >= page_height:
            break
        top += step
    return out


# Returns how many tiles cover the whole page (counted up to 10,000).
def needed(page_height: int, view_height: int) -> int:
    return len(tiles_for(page_height, view_height, 10_000))


# Plans the images for each viewport.
# Inputs: viewports are (width, height, page height).
# Returns: one ViewportPlan per viewport, in order. Each gets up to max_tiles tiles; while
#   the total exceeds max_images, the viewport with the most loses one (never below one
#   each, so the total can still exceed max_images). Then each page taller than its
#   viewport gets an overview while images remain.
def plan(viewports: list[tuple[int, int, int]], *, max_images: int = MAX_IMAGES,
         max_tiles: int = MAX_TILES) -> list[ViewportPlan]:
    want = [min(needed(ph, h), max_tiles) for _, h, ph in viewports]
    while sum(want) > max_images and max(want) > 1:
        i = max(range(len(want)), key=lambda k: want[k])
        want[i] -= 1
    room = max_images - sum(want)
    over = []
    for _, h, ph in viewports:
        over.append(ph > h and room > 0)
        room -= over[-1]
    return [ViewportPlan(w, h, ph, tiles_for(ph, h, n), overview=o)
            for (w, h, ph), n, o in zip(viewports, want, over, strict=True)]


# Returns size scaled down so its long side fits edge (never scaled up; at least 1 by 1).
def fit(size: tuple[int, int], edge: int) -> tuple[int, int]:
    w, h = size
    s = min(1.0, edge / max(w, h, 1))
    return max(1, round(w * s)), max(1, round(h * s))


# Returns the image's (width, height). Errors: through PIL when the file cannot be read.
def size_of(path: Path) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as im:
        return im.size


# Writes src to dst as an RGB PNG resized to size (Lanczos; unresized when already that size).
# Returns: the size written. Errors: through PIL. Side effects: writes dst.
def scaled_copy(src: Path, dst: Path, size: tuple[int, int]) -> tuple[int, int]:
    from PIL import Image

    with Image.open(src) as im:
        out = im.convert("RGB").resize(size, Image.LANCZOS) if im.size != size else im.convert("RGB")
        out.save(dst, "PNG")
        return out.size


# Clamps a requested region to a tile of size tile (page pixels).
# Returns: (x, y, w, h) inside the tile, or a sentence saying why it cannot be shown (asked
#   smaller than MIN_REGION, or less than MIN_REGION of it inside the tile).
def region(x: int, y: int, w: int, h: int, tile: tuple[int, int]) -> tuple[int, int, int, int] | str:
    tw, th = tile
    if w < MIN_REGION or h < MIN_REGION:
        return f"a closer view is at least {MIN_REGION} by {MIN_REGION} pixels"
    x, y = max(0, min(x, tw - 1)), max(0, min(y, th - 1))
    w, h = min(w, tw - x), min(h, th - y)
    if w < MIN_REGION or h < MIN_REGION:
        return "that region is outside the screenshot"
    return x, y, w, h


# Cuts box (page pixels of the tile) from the tile's capture taken at scale times its size
# and writes it to dst as a PNG, scaled down only when longer than IMAGE_EDGE.
# Returns: the size written. Errors: through PIL. Side effects: writes dst.
def closer(capture: Path, box: tuple[int, int, int, int], scale: int, dst: Path) -> tuple[int, int]:
    from PIL import Image

    x, y, w, h = box
    with Image.open(capture) as im:
        part = im.crop((x * scale, y * scale, (x + w) * scale, (y + h) * scale)).convert("RGB")
        size = fit(part.size, IMAGE_EDGE)
        if size != part.size:
            part = part.resize(size, Image.LANCZOS)
        part.save(dst, "PNG")
        return part.size
