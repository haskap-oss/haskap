# harness/documents/charts.py
# Purpose: Draws line, bar, scatter and histogram charts as PNG or SVG bytes, deterministically, with the standard library only.
# Used by: harness.documents.driver (a copy beside it, run confined), tests/documents/test_charts.py.
#
# A chart is laid out once as a list of marks in pixels (rectangles, lines, dots, text), then
# written either as SVG text or rasterized into a PNG by this module's own antialiased
# rasterizer. The PNG's text uses this module's own stroke font (ASCII; any other character is
# drawn as a box); the SVG's text is real text. The same chart gives the same bytes every time:
# no clock, no randomness, no system font. Colours, mark sizes and the legend follow one fixed
# palette: categorical colours in a fixed order, a legend only for two or more series, hairline
# grid lines, 2 px lines, dots with a ring in the surface colour.
#
# render(chart) takes:
#   {"kind": "line"|"bar"|"scatter"|"histogram", "format": "png"|"svg", "title": str,
#    "x_label": str, "y_label": str, "width": int, "height": int, "bins": int (histogram),
#    "series": [{"name": str, "x": [number|str], "y": [number|None]} (line, bar, scatter),
#               {"name": str, "values": [number]} (histogram)]}
# check(chart) returns the problems with a chart, one sentence each, and render refuses one with
# problems (ValueError).

from __future__ import annotations

import math
import struct
import zlib
from itertools import pairwise

KINDS = ("line", "bar", "scatter", "histogram")
FORMATS = ("png", "svg")
MAX_SERIES = 8
MAX_POINTS = 10_000          # per series
MAX_TOTAL = 50_000           # points or values of all series
MAX_CATEGORIES = 200
MAX_TEXT = 120               # characters of a title, label or name
MAX_BINS = 200
SIZE_LIMITS = ((320, 2400), (240, 1600))

SURFACE = "#fcfcfb"
TEXT_PRIMARY = "#0b0b0b"
TEXT_SECONDARY = "#52514e"
GRID = "#e6e5e1"
AXIS = "#bdbcb6"
# Categorical colours, assigned in this order to the series and never cycled.
PALETTE = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6",
           "#e34948")
SVG_FONT = ("system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, "
            "sans-serif")

# ------------------------------------------------------------------ the stroke font
# Each glyph: (advance width in font units, strokes). A stroke is a polyline, points "x,y"
# separated by spaces, strokes by ";". Units: baseline y=0, x-height 4, capitals and digits 6,
# descenders to -2; a one-point stroke is a dot.
_GLYPHS = {
    " ": (3, ""),
    "!": (1, "0.5,6 0.5,1.8;0.5,0"),
    '"': (2.5, "0.5,6 0.5,4.5;2,6 2,4.5"),
    "#": (4.5, "1.2,0 1.8,6;3,0 3.6,6;0,2 4.5,2;0,4 4.5,4"),
    "$": (4, "4,5 3,5.8 1,5.8 0,5 0,4 1,3 3,3 4,2 4,1 3,0.2 1,0.2 0,1;2,6.8 2,-0.8"),
    "%": (4.5, "0,0 4.5,6;0,5 0.75,5.75 1.5,5 0.75,4.25 0,5;3,1 3.75,1.75 4.5,1 3.75,0.25 3,1"),
    "&": (4.5, "4.5,0 0.6,4.4 0.6,5.4 1.5,6 2.4,5.4 2.4,4.6 0,2.4 0,1 1,0 2.6,0 4.3,2"),
    "'": (1, "0.5,6 0.5,4.5"),
    "(": (2, "2,7 0.8,5.5 0.4,3 0.8,0.5 2,-1"),
    ")": (2, "0,7 1.2,5.5 1.6,3 1.2,0.5 0,-1"),
    "*": (4, "2,5.5 2,2.5;0.7,4.75 3.3,3.25;0.7,3.25 3.3,4.75"),
    "+": (4, "0,3 4,3;2,1 2,5"),
    ",": (1.5, "0.8,0.4 0.8,0 0.1,-1.2"),
    "-": (3, "0,2.8 3,2.8"),
    ".": (1, "0.5,0"),
    "/": (3, "0,-0.5 3,6.5"),
    "0": (4, "1,0 0,1 0,5 1,6 3,6 4,5 4,1 3,0 1,0;0.4,1 3.6,5"),
    "1": (4, "0.8,4.8 2.2,6 2.2,0;0.6,0 3.8,0"),
    "2": (4, "0,5 1,6 3,6 4,5 4,4 0,0 4,0"),
    "3": (4, "0,5 1,6 3,6 4,5 4,4 3,3.1 1.6,3.1;3,3.1 4,2.2 4,1 3,0 1,0 0,1"),
    "4": (4, "3.2,0 3.2,6 0,1.8 4,1.8"),
    "5": (4, "4,6 0.4,6 0.2,3.4 3,3.6 4,2.6 4,1 3,0 1,0 0,1"),
    "6": (4, "3.8,5.4 3,6 1,6 0,5 0,1 1,0 3,0 4,1 4,2.5 3,3.5 1,3.5 0,2.5"),
    "7": (4, "0,6 4,6 1.4,0"),
    "8": (4, "1,3.1 0.2,4 0.2,5.1 1.1,6 2.9,6 3.8,5.1 3.8,4 3,3.1 1,3.1 0,2.1 0,1 1,0 3,0 4,1 4,2.1 3,3.1"),
    "9": (4, "0.2,0.6 1,0 3,0 4,1 4,5 3,6 1,6 0,5 0,3.5 1,2.5 3,2.5 4,3.5"),
    ":": (1, "0.5,4;0.5,0"),
    ";": (1.5, "0.8,4;0.8,0.4 0.8,0 0.1,-1.2"),
    "<": (4, "4,5.4 0,3 4,0.6"),
    "=": (4, "0,2 4,2;0,4 4,4"),
    ">": (4, "0,5.4 4,3 0,0.6"),
    "?": (4, "0,5 1,6 3,6 4,5 4,4 2,2.8 2,1.8;2,0"),
    "@": (5, "3.4,2 3.4,4 2,4 1.2,3 1.2,2.2 2,1.4 3.4,2 4,1.4 5,2 5,4.4 3.8,6 1.2,6 0,4.6 0,1.2 1.2,0 4,0"),
    "A": (4.4, "0,0 2.2,6 4.4,0;0.75,2 3.65,2"),
    "B": (4, "0,0 0,6 3,6 3.9,5.2 3.9,4 3,3.1 0,3.1;3,3.1 4,2.2 4,0.9 3.1,0 0,0"),
    "C": (4, "4,5 3,6 1,6 0,5 0,1 1,0 3,0 4,1"),
    "D": (4, "0,0 0,6 2.4,6 4,4.4 4,1.6 2.4,0 0,0"),
    "E": (3.8, "3.8,6 0,6 0,0 3.8,0;0,3.1 3,3.1"),
    "F": (3.6, "3.6,6 0,6 0,0;0,3.1 3,3.1"),
    "G": (4, "4,5 3,6 1,6 0,5 0,1 1,0 3,0 4,1 4,2.8 2.4,2.8"),
    "H": (4, "0,0 0,6;4,0 4,6;0,3.1 4,3.1"),
    "I": (2, "0,6 2,6;1,6 1,0;0,0 2,0"),
    "J": (3.6, "3.6,6 3.6,1 2.6,0 1,0 0,1"),
    "K": (4, "0,0 0,6;4,6 0,2;1.4,3.4 4,0"),
    "L": (3.6, "0,6 0,0 3.6,0"),
    "M": (5, "0,0 0,6 2.5,2.6 5,6 5,0"),
    "N": (4, "0,0 0,6 4,0 4,6"),
    "O": (4.4, "1,0 0,1 0,5 1,6 3.4,6 4.4,5 4.4,1 3.4,0 1,0"),
    "P": (4, "0,0 0,6 3,6 4,5 4,4 3,3 0,3"),
    "Q": (4.4, "1,0 0,1 0,5 1,6 3.4,6 4.4,5 4.4,1 3.4,0 1,0;2.8,1.4 4.6,-0.4"),
    "R": (4, "0,0 0,6 3,6 4,5 4,4 3,3 0,3;2,3 4,0"),
    "S": (4, "4,5 3,6 1,6 0,5 0,4 1,3.1 3,3.1 4,2.1 4,1 3,0 1,0 0,1"),
    "T": (4, "0,6 4,6;2,6 2,0"),
    "U": (4, "0,6 0,1 1,0 3,0 4,1 4,6"),
    "V": (4.4, "0,6 2.2,0 4.4,6"),
    "W": (5.6, "0,6 1.3,0 2.8,4.4 4.3,0 5.6,6"),
    "X": (4, "0,0 4,6;0,6 4,0"),
    "Y": (4.4, "0,6 2.2,3 4.4,6;2.2,3 2.2,0"),
    "Z": (4, "0,6 4,6 0,0 4,0"),
    "[": (2, "2,7 0.5,7 0.5,-1 2,-1"),
    "\\": (3, "0,6.5 3,-0.5"),
    "]": (2, "0,7 1.5,7 1.5,-1 0,-1"),
    "^": (4, "0,4 2,6 4,4"),
    "_": (4, "0,-1 4,-1"),
    "`": (1.5, "0,6.2 1.2,5"),
    "a": (3.8, "0.6,3.6 1.2,4 2.8,4 3.6,3.4 3.6,0;3.6,0.9 2.6,0 1,0 0,0.8 0,1.6 1,2.4 3.6,2.4"),
    "b": (3.8, "0,6 0,0;0,2.8 1.2,4 2.8,4 3.8,3 3.8,1 2.8,0 1.2,0 0,1.2"),
    "c": (3.6, "3.6,3.2 2.8,4 1,4 0,3 0,1 1,0 2.8,0 3.6,0.8"),
    "d": (3.8, "3.8,6 3.8,0;3.8,2.8 2.6,4 1,4 0,3 0,1 1,0 2.6,0 3.8,1.2"),
    "e": (3.8, "0,2.1 3.8,2.1 3.8,3 2.8,4 1,4 0,3 0,1 1,0 3.2,0"),
    "f": (2.8, "2.8,5.8 2.2,6 1.6,6 0.9,5.3 0.9,0;0,4 2.6,4"),
    "g": (3.8, "3.8,4 3.8,-1 2.8,-2 1,-2 0.2,-1.4;3.8,2.8 2.6,4 1,4 0,3 0,1.2 1,0.2 2.6,0.2 3.8,1.4"),
    "h": (3.6, "0,6 0,0;0,2.8 1.2,4 2.6,4 3.6,3 3.6,0"),
    "i": (1, "0.5,4 0.5,0;0.5,5.6"),
    "j": (2, "1.5,4 1.5,-1 0.6,-2 0,-2;1.5,5.6"),
    "k": (3.4, "0,6 0,0;0,1.4 3.2,4;1.2,2.4 3.4,0"),
    "l": (1.4, "0.5,6 0.5,0.7 1.2,0"),
    "m": (5.4, "0,0 0,4;0,3 1,4 1.8,4 2.7,3.1 2.7,0;2.7,3.1 3.6,4 4.4,4 5.4,3 5.4,0"),
    "n": (3.6, "0,0 0,4;0,2.8 1.2,4 2.6,4 3.6,3 3.6,0"),
    "o": (3.8, "1,0 0,1 0,3 1,4 2.8,4 3.8,3 3.8,1 2.8,0 1,0"),
    "p": (3.8, "0,4 0,-2;0,2.8 1.2,4 2.8,4 3.8,3 3.8,1 2.8,0 1.2,0 0,1.2"),
    "q": (3.8, "3.8,4 3.8,-2;3.8,2.8 2.6,4 1,4 0,3 0,1 1,0 2.6,0 3.8,1.2"),
    "r": (2.6, "0,0 0,4;0,2.6 1.4,4 2.6,4"),
    "s": (3.4, "3.4,3.4 2.6,4 0.9,4 0.1,3.3 0.1,2.7 0.9,2.1 2.5,1.9 3.4,1.3 3.4,0.7 2.6,0 0.8,0 0,0.6"),
    "t": (2.6, "1,5.4 1,0.8 1.8,0 2.6,0;0,4 2.5,4"),
    "u": (3.6, "0,4 0,1 1,0 2.4,0 3.6,1.2;3.6,4 3.6,0"),
    "v": (3.8, "0,4 1.9,0 3.8,4"),
    "w": (5.2, "0,4 1.2,0 2.6,3.2 4,0 5.2,4"),
    "x": (3.6, "0,0 3.6,4;0,4 3.6,0"),
    "y": (3.8, "0,4 1.9,0;3.8,4 1.9,0 1,-1.8 0.2,-2"),
    "z": (3.6, "0,4 3.6,4 0,0 3.6,0"),
    "{": (2.5, "2.5,7 1.6,6.6 1.4,3.6 0.4,3 1.4,2.4 1.6,-0.6 2.5,-1"),
    "|": (1, "0.5,7 0.5,-1.5"),
    "}": (2.5, "0,7 0.9,6.6 1.1,3.6 2.1,3 1.1,2.4 0.9,-0.6 0,-1"),
    "~": (4, "0,2.8 0.8,3.5 1.6,3.3 2.4,2.7 3.2,2.5 4,3.2"),
}
_BOX = (4, "0,0 0,6 4,6 4,0 0,0")
_GAP = 1.6                      # units between glyphs
_UNITS = 9.5                    # units in one font size (descender to accent)


# Returns: The glyph table parsed: {char: (advance, [[(x, y), ...], ...])}.
def _parse() -> dict:
    out = {}
    for ch, (adv, text) in {**_GLYPHS, "\0": _BOX}.items():
        strokes = []
        for part in text.split(";"):
            pts = [tuple(float(v) for v in p.split(",")) for p in part.split()]
            if pts:
                strokes.append(pts)
        out[ch] = (float(adv), strokes)
    return out


FONT = _parse()


# Returns: How wide text is in pixels at font size size (both backends lay out by this).
def text_width(text: str, size: float) -> float:
    scale = size / _UNITS
    units = sum(FONT.get(c, FONT["\0"])[0] + _GAP for c in text) - (_GAP if text else 0)
    return units * scale


# Returns: text cut to fit width pixels at size, ending in "..." when cut.
def fit(text: str, size: float, width: float) -> str:
    if text_width(text, size) <= width:
        return text
    while text and text_width(text + "...", size) > width:
        text = text[:-1]
    return text + "..." if text else ""


# ------------------------------------------------------------------ checking a chart

# Returns: Whether value is a finite int or float (bool is not a number).
def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


# Returns: The problems with chart, one sentence each ([] when it can be drawn).
def check(chart) -> list[str]:
    if not isinstance(chart, dict):
        return ["The chart must be an object."]
    out: list[str] = []
    kind, fmt = chart.get("kind"), chart.get("format", "png")
    if kind not in KINDS:
        out.append(f"kind must be one of {', '.join(KINDS)}.")
    if fmt not in FORMATS:
        out.append("format must be png or svg.")
    for key in ("title", "x_label", "y_label"):
        if not isinstance(chart.get(key, ""), str) or len(chart.get(key, "")) > MAX_TEXT:
            out.append(f"{key} must be text of at most {MAX_TEXT} characters.")
    for key, (lo, hi) in zip(("width", "height"), SIZE_LIMITS):
        v = chart.get(key, 960 if key == "width" else 540)
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            out.append(f"{key} must be a whole number of pixels from {lo} to {hi}.")
    bins = chart.get("bins", 0)
    if not isinstance(bins, int) or isinstance(bins, bool) or not 0 <= bins <= MAX_BINS:
        out.append(f"bins must be 0 (chosen from the data) to {MAX_BINS}.")
    series = chart.get("series")
    if not isinstance(series, list) or not series:
        return [*out, "series must be a list of at least one series."]
    if len(series) > MAX_SERIES:
        out.append(f"At most {MAX_SERIES} series (fold the rest into one, or make more charts).")
    total = 0
    for i, s in enumerate(series[:MAX_SERIES], 1):
        if not isinstance(s, dict):
            out.append(f"Series {i} must be an object.")
            continue
        name = s.get("name", "")
        if not isinstance(name, str) or len(name) > MAX_TEXT:
            out.append(f"Series {i}'s name must be text of at most {MAX_TEXT} characters.")
        if kind == "histogram":
            vals = s.get("values")
            if not isinstance(vals, list) or not vals:
                out.append(f"Series {i} needs values (a list of numbers).")
                continue
            if not all(_number(v) for v in vals):
                out.append(f"Series {i}'s values must all be finite numbers.")
            total += len(vals)
            if len(vals) > MAX_TOTAL:
                out.append(f"Series {i} has more than {MAX_TOTAL} values.")
            continue
        xs, ys = s.get("x"), s.get("y")
        if not isinstance(ys, list) or not ys:
            out.append(f"Series {i} needs y (a list of numbers).")
            continue
        if xs is None:
            xs = list(range(1, len(ys) + 1))
        if not isinstance(xs, list) or len(xs) != len(ys):
            out.append(f"Series {i}'s x and y must be lists of the same length.")
            continue
        if len(ys) > MAX_POINTS:
            out.append(f"Series {i} has more than {MAX_POINTS} points.")
        total += len(ys)
        if not all(_number(y) or (y is None and kind == "line") for y in ys):
            out.append(f"Series {i}'s y must all be finite numbers"
                       + (" (or null for a gap)." if kind == "line" else "."))
        if not all(_number(x) or (isinstance(x, str) and len(x) <= MAX_TEXT) for x in xs):
            out.append(f"Series {i}'s x must be numbers or short text labels.")
        elif kind == "scatter" and not all(_number(x) for x in xs):
            out.append(f"Series {i}'s x must be numbers for a scatter chart.")
    if total > MAX_TOTAL:
        out.append(f"The chart has more than {MAX_TOTAL} points in all.")
    if not out and kind in ("line", "bar"):
        cats = _categories(chart)
        if cats is not None and len(cats) > MAX_CATEGORIES:
            out.append(f"At most {MAX_CATEGORIES} categories on the x axis.")
    return out


# Returns: The x categories in order of first appearance when any series' x holds text (or
#   for a bar chart always), else None (a numeric x axis).
def _categories(chart: dict) -> list | None:
    series = chart["series"]
    xs = [s.get("x") if s.get("x") is not None else list(range(1, len(s["y"]) + 1))
          for s in series]
    if chart["kind"] == "bar" or any(isinstance(x, str) for xl in xs for x in xl):
        seen: dict = {}
        for xl in xs:
            for x in xl:
                seen.setdefault(_label(x), None)
        return list(seen)
    return None


# Returns: An x value as a category label (whole floats without ".0").
def _label(x) -> str:
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


# ------------------------------------------------------------------ scales and ticks

# Returns: (ticks, lo, hi): about target round tick values covering [lo, hi], and the axis
#   ends (the first and last tick). zero keeps 0 inside.
def nice_ticks(lo: float, hi: float, target: int = 5, zero: bool = False) -> tuple[list, float, float]:
    if zero:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if hi - lo <= 0:
        pad = abs(hi) * 0.1 or 1.0
        lo, hi = (lo, hi + pad) if zero else (lo - pad, hi + pad)
    raw = (hi - lo) / max(1, target)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw * 0.999999)
    first = math.floor(lo / step + 1e-9) * step
    last = math.ceil(hi / step - 1e-9) * step
    n = round((last - first) / step)
    ticks = [_clean(first + i * step) for i in range(n + 1)]
    return ticks, ticks[0], ticks[-1]


# Returns: x with float noise removed (12 significant digits), -0.0 as 0.0.
def _clean(x: float) -> float:
    return float(f"{x:.12g}") + 0.0


# Returns: Tick labels for ticks: compact from 1,000 up (1K, 2.5M, 3B), with as many
#   decimals as the step needs; zero is "0".
def tick_labels(ticks: list) -> list[str]:
    if not ticks:
        return []
    top = max(abs(t) for t in ticks)
    div, suffix = next(((d, s) for d, s in ((1e9, "B"), (1e6, "M"), (1e3, "K")) if top >= d),
                       (1.0, ""))
    step = abs(ticks[1] - ticks[0]) / div if len(ticks) > 1 else 1.0
    decimals = 0
    while decimals < 6 and abs(round(step, decimals) - step) > step * 1e-6:
        decimals += 1
    return ["0" if abs(t) < step * div * 1e-9 else f"{t / div:.{decimals}f}{suffix}"
            for t in ticks]


# ------------------------------------------------------------------ layout

# One chart laid out: its size and its marks in drawing order. A mark is a tuple:
#   ("rect", x0, y0, x1, y1, colour, radius, round_end, alpha) round_end "top"|"bottom"|""
#   ("line", [(x, y), ...], width, colour)
#   ("dot", cx, cy, r, colour, ring)
#   ("text", x, y, text, size, colour, anchor, bold)   y is the baseline
class Scene:
    # Starts an empty scene of width x height pixels.
    def __init__(self, width: int, height: int):
        self.width, self.height, self.marks = width, height, []

    # Appends one mark.
    def add(self, *mark) -> None:
        self.marks.append(mark)


# Returns: The chart laid out as a Scene.
# Errors: ValueError with the problems when check(chart) finds any.
def layout(chart: dict) -> Scene:
    problems = check(chart)
    if problems:
        raise ValueError(" ".join(problems))
    kind = chart["kind"]
    W, H = chart.get("width", 960), chart.get("height", 540)
    sc = Scene(W, H)
    series = chart["series"]
    names = [str(s.get("name") or f"Series {i}") for i, s in enumerate(series, 1)]
    pad = 20.0
    top = pad
    title = str(chart.get("title") or "")
    if title:
        sc.add("text", pad, top + 15, fit(title, 18, W - 2 * pad), 18, TEXT_PRIMARY, "start", True)
        top += 30
    if len(series) >= 2:
        top = _legend(sc, names, kind, pad, top, W - pad) + 6
    y_label = str(chart.get("y_label") or "")
    if y_label:
        sc.add("text", pad, top + 11, fit(y_label, 12.5, W - 2 * pad), 12.5, TEXT_SECONDARY,
               "start", False)
        top += 20
    top += 8

    # The y axis.
    if kind == "histogram":
        edges, counts = _histogram(series, int(chart.get("bins") or 0))
        ylo, yhi = 0.0, float(max(max(c) for c in counts))
        zero = True
    else:
        ys = [y for s in series for y in s["y"] if y is not None]
        ylo, yhi = (min(ys), max(ys)) if ys else (0.0, 1.0)
        zero = kind == "bar"
    yt, y0, y1 = nice_ticks(ylo, yhi, 5, zero=zero)
    ylabels = tick_labels(yt)
    left = pad + max(text_width(t, 12) for t in ylabels) + 10
    x_label = str(chart.get("x_label") or "")
    bottom = H - pad - (22 if x_label else 0) - 22
    right = W - pad - 6
    if right - left < 80 or bottom - top < 60:
        raise ValueError("The chart is too small for its labels: make it larger.")

    def ypix(v: float) -> float:
        return bottom - (v - y0) / (y1 - y0) * (bottom - top)

    for t, lab in zip(yt, ylabels):
        y = round(ypix(t)) + 0.5
        sc.add("rect", left, y - 0.5, right, y + 0.5, GRID, 0, "", 1.0)
        sc.add("text", left - 8, y + 4, lab, 12, TEXT_SECONDARY, "end", False)
    if x_label:
        sc.add("text", (left + right) / 2, H - pad, fit(x_label, 12.5, right - left), 12.5,
               TEXT_SECONDARY, "middle", False)

    if kind == "histogram":
        _draw_histogram(sc, edges, counts, left, right, bottom, ypix)
    else:
        cats = _categories(chart)
        if cats is not None:
            _draw_categorical(sc, chart, cats, left, right, bottom, ypix)
        else:
            xs = [x for s in series for x in (s.get("x") or range(1, len(s["y"]) + 1))]
            xt, x0, x1 = nice_ticks(min(xs), max(xs), max(2, int((right - left) / 110)))
            _x_ticks(sc, [(left + (t - x0) / (x1 - x0) * (right - left), lab)
                          for t, lab in zip(xt, tick_labels(xt))], bottom)

            def xpix(v: float) -> float:
                return left + (v - x0) / (x1 - x0) * (right - left)

            for i, s in enumerate(series):
                xs_ = s.get("x") or list(range(1, len(s["y"]) + 1))
                pts = [(xpix(x), ypix(y) if y is not None else None) for x, y in zip(xs_, s["y"])]
                _draw_points(sc, kind, pts, PALETTE[i])
    # The baseline (zero when it is in range) over the bars' ends.
    base = ypix(0.0) if y0 <= 0 <= y1 else bottom
    yb = round(base) + 0.5
    sc.add("rect", left, yb - 0.5, right, yb + 0.5, AXIS, 0, "", 1.0)
    return sc


# Draws the legend: a key and the name of each series, in rows from top.
# Returns: The y below the legend.
def _legend(sc: Scene, names: list, kind: str, x0: float, top: float, x1: float) -> float:
    x, y = x0, top + 12
    for i, name in enumerate(names):
        label = fit(name, 12.5, (x1 - x0) / 2)
        w = 22 + text_width(label, 12.5) + 18
        if x > x0 and x + w > x1:
            x, y = x0, y + 20
        cy = y - 4
        if kind in ("line",):
            sc.add("line", [(x, cy), (x + 16, cy)], 2.0, PALETTE[i])
        elif kind == "scatter":
            sc.add("dot", x + 8, cy, 4.0, PALETTE[i], 0.0)
        else:
            sc.add("rect", x + 2, cy - 6, x + 14, cy + 6, PALETTE[i], 2, "", 1.0)
        sc.add("text", x + 22, y, label, 12.5, TEXT_SECONDARY, "start", False)
        x += w
    return y + 6


# Draws x tick labels at (pixel, label) pairs below bottom, dropping labels that would
# overlap their neighbour (every second, third, ... kept).
def _x_ticks(sc: Scene, ticks: list, bottom: float) -> None:
    if not ticks:
        return
    widest = max(text_width(lab, 12) for _, lab in ticks) + 10
    room = (ticks[-1][0] - ticks[0][0]) / max(1, len(ticks) - 1) if len(ticks) > 1 else widest
    every = max(1, math.ceil(widest / max(room, 1e-9)))
    for i, (x, lab) in enumerate(ticks):
        if i % every == 0:
            sc.add("text", x, bottom + 18, lab, 12, TEXT_SECONDARY, "middle", False)


# Draws one series of a line or scatter chart through pts [(x, y|None)] in colour.
def _draw_points(sc: Scene, kind: str, pts: list, colour: str) -> None:
    if kind == "line":
        run: list = []
        for p in [*pts, (0, None)]:
            if p[1] is None:
                if len(run) >= 2:
                    sc.add("line", run, 2.0, colour)
                run = [] if len(run) != 1 else run
                if len(run) == 1:
                    sc.add("dot", run[0][0], run[0][1], 3.0, colour, 0.0)
                    run = []
                continue
            run.append(p)
        if sum(1 for p in pts if p[1] is not None) <= 30:
            for x, y in pts:
                if y is not None:
                    sc.add("dot", x, y, 4.0, colour, 2.0)
    else:
        for x, y in pts:
            sc.add("dot", x, y, 4.0, colour, 2.0)


# Draws a chart whose x axis is categories: grouped bars, or lines through the categories'
# centres.
def _draw_categorical(sc: Scene, chart: dict, cats: list, left: float, right: float,
                      bottom: float, ypix) -> None:
    n = len(cats)
    band = (right - left) / n
    index = {c: i for i, c in enumerate(cats)}
    centre = [left + band * (i + 0.5) for i in range(n)]
    _x_ticks(sc, [(centre[i], fit(c, 12, max(band * 3, 60))) for i, c in enumerate(cats)], bottom)
    series = chart["series"]
    if chart["kind"] == "bar":
        k = len(series)
        cap = 24.0 * max(1.0, chart.get("width", 960) / 960)
        thick = max(1.0, min(cap, (band * 0.8 - 2 * (k - 1)) / k))
        group = thick * k + 2 * (k - 1)
        base = ypix(0.0)
        for si, s in enumerate(series):
            xs = s.get("x") if s.get("x") is not None else list(range(1, len(s["y"]) + 1))
            for x, y in zip(xs, s["y"]):
                c = centre[index[_label(x)]] - group / 2 + si * (thick + 2)
                yv = ypix(y)
                if abs(yv - base) < 0.01:
                    continue
                y0, y1 = (yv, base) if yv < base else (base, yv)
                sc.add("rect", c, y0, c + thick, y1, PALETTE[si], min(4.0, thick / 2, y1 - y0),
                       "top" if yv < base else "bottom", 1.0)
        return
    for si, s in enumerate(series):
        xs = s.get("x") if s.get("x") is not None else list(range(1, len(s["y"]) + 1))
        pts = [(centre[index[_label(x)]], ypix(y) if y is not None else None)
               for x, y in zip(xs, s["y"])]
        _draw_points(sc, chart["kind"], pts, PALETTE[si])


# Returns: (edges, counts per series): bins shared by every series over all values; bins
#   when 0 is chosen by Sturges' rule (at most 50).
def _histogram(series: list, bins: int) -> tuple[list, list]:
    values = [v for s in series for v in s["values"]]
    lo, hi = min(values), max(values)
    if not bins:
        bins = min(50, max(1, math.ceil(math.log2(len(values)) + 1)))
    if hi <= lo:
        lo, hi = lo - 0.5, hi + 0.5
    width = (hi - lo) / bins
    edges = [lo + i * width for i in range(bins)] + [hi]
    counts = []
    for s in series:
        c = [0] * bins
        for v in s["values"]:
            c[min(bins - 1, int((v - lo) / width))] += 1
        counts.append(c)
    return edges, counts


# Draws histogram bars over shared bins: touching bins kept apart by a 2 px gap in the
# surface colour; with more than one series, each bin holds one bar per series side by side.
def _draw_histogram(sc: Scene, edges: list, counts: list, left: float, right: float,
                    bottom: float, ypix) -> None:
    lo, hi = edges[0], edges[-1]
    xt, x0, x1 = nice_ticks(lo, hi, max(2, int((right - left) / 110)))
    lo_x, hi_x = min(lo, x0), max(hi, x1)

    def xpix(v: float) -> float:
        return left + (v - lo_x) / (hi_x - lo_x) * (right - left)

    _x_ticks(sc, [(xpix(t), lab) for t, lab in zip(xt, tick_labels(xt))], bottom)
    k = len(counts)
    base = ypix(0.0)
    for i in range(len(edges) - 1):
        a, b = xpix(edges[i]) + 1, xpix(edges[i + 1]) - 1
        part = max(0.5, (b - a - (k - 1)) / k)
        for si, c in enumerate(counts):
            if not c[i]:
                continue
            x0_ = a + si * (part + 1)
            sc.add("rect", x0_, ypix(c[i]), x0_ + part, base, PALETTE[si],
                   min(4.0, part / 2), "top", 1.0)


# ------------------------------------------------------------------ SVG

# Returns: s escaped for SVG text and attributes.
def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


# Returns: A coordinate as SVG text (2 decimals, no trailing zeros).
def _n(v: float) -> str:
    out = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if out in ("-0", "") else out


# Returns: The path of a rectangle whose end round_end ("top" or "bottom") has corners of
#   radius r.
def _rect_path(x0, y0, x1, y1, r, round_end) -> str:
    if round_end == "top":
        return (f"M{_n(x0)} {_n(y1)}V{_n(y0 + r)}Q{_n(x0)} {_n(y0)} {_n(x0 + r)} {_n(y0)}"
                f"H{_n(x1 - r)}Q{_n(x1)} {_n(y0)} {_n(x1)} {_n(y0 + r)}V{_n(y1)}Z")
    return (f"M{_n(x0)} {_n(y0)}V{_n(y1 - r)}Q{_n(x0)} {_n(y1)} {_n(x0 + r)} {_n(y1)}"
            f"H{_n(x1 - r)}Q{_n(x1)} {_n(y1)} {_n(x1)} {_n(y1 - r)}V{_n(y0)}Z")


# Returns: The scene as SVG bytes (UTF-8).
def to_svg(sc: Scene, title: str = "") -> bytes:
    out = [(f'<svg xmlns="http://www.w3.org/2000/svg" width="{sc.width}" height="{sc.height}" '
            f'viewBox="0 0 {sc.width} {sc.height}" font-family="{_esc(SVG_FONT)}" role="img">')]
    if title:
        out.append(f"<title>{_esc(title)}</title>")
    out.append(f'<rect width="{sc.width}" height="{sc.height}" fill="{SURFACE}"/>')
    for m in sc.marks:
        if m[0] == "rect":
            _, x0, y0, x1, y1, colour, r, end, alpha = m
            op = f' fill-opacity="{_n(alpha)}"' if alpha < 1 else ""
            if r and end:
                out.append(f'<path d="{_rect_path(x0, y0, x1, y1, r, end)}" fill="{colour}"{op}/>')
            else:
                rx = f' rx="{_n(r)}"' if r else ""
                out.append(f'<rect x="{_n(x0)}" y="{_n(y0)}" width="{_n(x1 - x0)}" '
                           f'height="{_n(y1 - y0)}"{rx} fill="{colour}"{op}/>')
        elif m[0] == "line":
            _, pts, w, colour = m
            d = " ".join(f"{_n(x)},{_n(y)}" for x, y in pts)
            out.append(f'<polyline points="{d}" fill="none" stroke="{colour}" '
                       f'stroke-width="{_n(w)}" stroke-linejoin="round" stroke-linecap="round"/>')
        elif m[0] == "dot":
            _, cx, cy, r, colour, ring = m
            ring_attr = (f' stroke="{SURFACE}" stroke-width="{_n(ring)}"' if ring else "")
            out.append(f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n(r + ring / 2)}" '
                       f'fill="{colour}"{ring_attr}/>' if ring else
                       f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n(r)}" fill="{colour}"/>')
        elif m[0] == "text":
            _, x, y, text, size, colour, anchor, bold = m
            weight = ' font-weight="600"' if bold else ""
            out.append(f'<text x="{_n(x)}" y="{_n(y)}" font-size="{_n(size)}" fill="{colour}" '
                       f'text-anchor="{anchor}"{weight}>{_esc(text)}</text>')
    out.append("</svg>")
    return ("\n".join(out) + "\n").encode()


# ------------------------------------------------------------------ PNG

# Returns: "#rrggbb" as an (r, g, b) tuple.
def _rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


# An RGB raster the marks are composited into, with antialiased coverage.
class Raster:
    # Starts a width x height raster filled with the surface colour.
    def __init__(self, width: int, height: int):
        self.w, self.h = width, height
        self.px = bytearray(bytes(_rgb(SURFACE)) * (width * height))

    # Blends colour into the pixels of cover ({index: coverage 0..1}) at alpha.
    def blend(self, cover: dict, colour: str, alpha: float = 1.0) -> None:
        r, g, b = _rgb(colour)
        px = self.px
        for i, c in cover.items():
            a = c * alpha
            if a <= 0.002:
                continue
            j = i * 3
            if a >= 0.998:
                px[j], px[j + 1], px[j + 2] = r, g, b
            else:
                px[j] = int(px[j] + (r - px[j]) * a + 0.5)
                px[j + 1] = int(px[j + 1] + (g - px[j + 1]) * a + 0.5)
                px[j + 2] = int(px[j + 2] + (b - px[j + 2]) * a + 0.5)

    # Adds the coverage of a segment (a capsule of half width hw) into cover (max).
    def segment(self, cover: dict, x0, y0, x1, y1, hw) -> None:
        reach = hw + 1.0
        xa = max(0, math.floor(min(x0, x1) - reach))
        xb = min(self.w - 1, math.ceil(max(x0, x1) + reach))
        ya = max(0, math.floor(min(y0, y1) - reach))
        yb = min(self.h - 1, math.ceil(max(y0, y1) + reach))
        dx, dy = x1 - x0, y1 - y0
        ll = dx * dx + dy * dy
        w = self.w
        for py in range(ya, yb + 1):
            cy = py + 0.5
            for qx in range(xa, xb + 1):
                cx = qx + 0.5
                if ll:
                    t = ((cx - x0) * dx + (cy - y0) * dy) / ll
                    t = 0.0 if t < 0 else 1.0 if t > 1 else t
                    ex, ey = x0 + t * dx - cx, y0 + t * dy - cy
                else:
                    ex, ey = x0 - cx, y0 - cy
                d = math.sqrt(ex * ex + ey * ey)
                c = hw + 0.5 - d
                if c <= 0:
                    continue
                c = 1.0 if c > 1 else c
                k = py * w + qx
                if cover.get(k, 0.0) < c:
                    cover[k] = c

    # Adds the coverage of a disc into cover (max).
    def disc(self, cover: dict, cx, cy, r) -> None:
        self.segment(cover, cx, cy, cx, cy, r)

    # Adds the coverage of a rectangle, the corners of its end round_end ("top", "bottom")
    # rounded with radius r, into cover.
    def rect(self, cover: dict, x0, y0, x1, y1, r=0.0, round_end="") -> None:
        xa, xb = max(0, math.floor(x0)), min(self.w - 1, math.ceil(x1) - 1)
        ya, yb = max(0, math.floor(y0)), min(self.h - 1, math.ceil(y1) - 1)
        w = self.w
        for py in range(ya, yb + 1):
            cov_y = min(py + 1, y1) - max(py, y0)
            if cov_y <= 0:
                continue
            for qx in range(xa, xb + 1):
                cov_x = min(qx + 1, x1) - max(qx, x0)
                if cov_x <= 0:
                    continue
                c = min(1.0, cov_x) * min(1.0, cov_y)
                if r > 0 and round_end:
                    cy = y0 + r if round_end == "top" else y1 - r
                    inside = (py + 0.5 < cy) if round_end == "top" else (py + 0.5 > cy)
                    if inside and (qx + 0.5 < x0 + r or qx + 0.5 > x1 - r):
                        ccx = x0 + r if qx + 0.5 < x0 + r else x1 - r
                        d = math.hypot(qx + 0.5 - ccx, py + 0.5 - cy)
                        c = min(c, max(0.0, min(1.0, r + 0.5 - d)))
                if c > 0:
                    k = py * w + qx
                    if cover.get(k, 0.0) < c:
                        cover[k] = c

    # Adds the coverage of text drawn with the stroke font into cover.
    def text(self, cover: dict, x, y, text, size, anchor, bold) -> None:
        scale = size / _UNITS
        width = text_width(text, size)
        x -= width if anchor == "end" else width / 2 if anchor == "middle" else 0
        hw = max(0.45, size * (0.062 if bold else 0.046))
        for ch in text:
            adv, strokes = FONT.get(ch, FONT["\0"])
            for stroke in strokes:
                pts = [(x + px * scale, y - py * scale) for px, py in stroke]
                if len(pts) == 1:
                    self.segment(cover, *pts[0], *pts[0], hw * 1.15)
                for a, b in pairwise(pts):
                    self.segment(cover, *a, *b, hw)
            x += (adv + _GAP) * scale

    # Returns: The raster as PNG bytes (8-bit RGB, no filter, zlib level 9, no metadata).
    def png(self) -> bytes:
        stride = self.w * 3
        raw = b"".join(b"\0" + bytes(self.px[r * stride:(r + 1) * stride]) for r in range(self.h))

        def chunk(tag: bytes, data: bytes) -> bytes:
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h,
                                                                  8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


# Returns: The scene rasterized as PNG bytes.
def to_png(sc: Scene) -> bytes:
    ras = Raster(sc.width, sc.height)
    for m in sc.marks:
        cover: dict = {}
        if m[0] == "rect":
            _, x0, y0, x1, y1, colour, r, end, alpha = m
            ras.rect(cover, x0, y0, x1, y1, r, end)
            ras.blend(cover, colour, alpha)
        elif m[0] == "line":
            _, pts, w, colour = m
            for a, b in pairwise(pts):
                ras.segment(cover, *a, *b, w / 2)
            ras.blend(cover, colour)
        elif m[0] == "dot":
            _, cx, cy, r, colour, ring = m
            if ring:
                ras.disc(cover, cx, cy, r + ring)
                ras.blend(cover, SURFACE)
                cover = {}
            ras.disc(cover, cx, cy, r)
            ras.blend(cover, colour)
        elif m[0] == "text":
            _, x, y, text, size, colour, anchor, bold = m
            ras.text(cover, x, y, text, size, anchor, bold)
            ras.blend(cover, colour)
    return ras.png()


# Returns: (format, bytes) of the chart described.
# Errors: ValueError with the problems when the chart cannot be drawn.
def render(chart: dict) -> tuple[str, bytes]:
    sc = layout(chart)
    fmt = chart.get("format", "png")
    return fmt, (to_svg(sc, str(chart.get("title") or "")) if fmt == "svg" else to_png(sc))
