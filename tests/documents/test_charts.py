# tests/documents/test_charts.py
# Purpose: Checks Haskap's own chart renderer: valid PNG and SVG files, the same bytes for the same data, readable scales, and the limits of a chart's data.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The renderer is called in this process (it is pure Python and needs nothing installed); the
# tool runs the same file confined (tests/documents/test_document_tools.py). The PNG is decoded
# here with zlib alone and its pixels looked at.

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
import zlib

import pytest

from harness.documents import charts

SPECS = {
    "line": {"kind": "line", "title": "Users by month", "x_label": "Month", "y_label": "Users",
             "series": [{"name": "Free", "x": ["Jan", "Feb", "Mar", "Apr"],
                         "y": [1200, 1350, None, 1700]},
                        {"name": "Pro", "x": ["Jan", "Feb", "Mar", "Apr"],
                         "y": [300, 320, 400, 450]}]},
    "bar": {"kind": "bar", "title": "Tests by suite", "series": [
        {"name": "passed", "x": ["unit", "ui"], "y": [412, 64]},
        {"name": "failed", "x": ["unit", "ui"], "y": [3, -2]}]},
    "scatter": {"kind": "scatter", "x_label": "KB", "y_label": "ms", "series": [
        {"x": [i * 1.5 for i in range(200)], "y": [20 + (i * 37 % 11) for i in range(200)]}]},
    "histogram": {"kind": "histogram", "bins": 12, "series": [
        {"name": "before", "values": [50 + (i * 7919) % 97 for i in range(500)]},
        {"name": "after", "values": [30 + (i * 104729) % 61 for i in range(500)]}]},
}


# Returns: (width, height, rows of RGB bytes) of an 8-bit RGB PNG without interlace, checking
#   every chunk's CRC.
def _decode(png: bytes) -> tuple[int, int, list[bytes]]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    at, idat, head = 8, b"", None
    while at < len(png):
        n, = struct.unpack(">I", png[at:at + 4])
        tag, data = png[at + 4:at + 8], png[at + 8:at + 8 + n]
        assert struct.unpack(">I", png[at + 8 + n:at + 12 + n])[0] == zlib.crc32(tag + data)
        if tag == b"IHDR":
            head = struct.unpack(">IIBBBBB", data)
        elif tag == b"IDAT":
            idat += data
        at += 12 + n
    w, h, depth, colour, *_ = head
    assert (depth, colour) == (8, 2)
    raw = zlib.decompress(idat)
    assert len(raw) == h * (1 + 3 * w)
    return w, h, [raw[r * (1 + 3 * w) + 1:(r + 1) * (1 + 3 * w)] for r in range(h)]


# Every form renders as a valid PNG of the asked size and a well-formed SVG; the same spec gives
# the same bytes; the series' colours are on the picture in their fixed order.
@pytest.mark.parametrize("kind", sorted(SPECS))
def test_each_form_is_a_valid_deterministic_file(kind):
    spec = {**SPECS[kind], "width": 800, "height": 450}
    fmt, png = charts.render(spec)
    assert fmt == "png" and charts.render(spec)[1] == png
    w, h, rows = _decode(png)
    assert (w, h) == (800, 450)
    pixels = {bytes(r[i:i + 3]) for r in rows for i in range(0, len(r), 3)}
    for i in range(len(spec["series"])):
        assert bytes.fromhex(charts.PALETTE[i][1:]) in pixels, (kind, i)
    _, svg = charts.render({**spec, "format": "svg"})
    assert charts.render({**spec, "format": "svg"})[1] == svg
    root = ET.fromstring(svg)
    assert root.get("width") == "800" and root.get("viewBox") == "0 0 800 450"


# Scales are round and compact (0 / 1K / 2K), bars start at zero, and text from the data is
# escaped in the SVG and drawn as boxes in the PNG when it is not ASCII.
def test_scales_and_text():
    assert charts.nice_ticks(0, 3000)[0] == [0.0, 1000.0, 2000.0, 3000.0]
    assert charts.tick_labels([0.0, 1000.0, 2000.0, 3000.0]) == ["0", "1K", "2K", "3K"]
    assert charts.tick_labels([0.0, 0.25, 0.5]) == ["0", "0.25", "0.50"]
    assert charts.tick_labels([-2.5e6, 0.0, 2.5e6]) == ["-2.5M", "0", "2.5M"]
    ticks, lo, _hi = charts.nice_ticks(30, 95, zero=True)
    assert lo == 0.0 and ticks[0] == 0.0
    spec = {"kind": "bar", "format": "svg", "title": "Größe <b>&\"x\"</b>",
            "series": [{"x": ["a&b"], "y": [5]}]}
    svg = charts.render(spec)[1].decode()
    assert "Größe &lt;b&gt;&amp;&quot;x&quot;&lt;/b&gt;" in svg and "a&amp;b" in svg
    assert charts.render({**spec, "format": "png"})[1][:8] == b"\x89PNG\r\n\x1a\n"
    assert charts.text_width("Wide text", 12) > charts.text_width("Wide", 12) > 0


# A spec that cannot be drawn honestly is refused with what to change: too many series, values
# that are not finite numbers, x and y of different lengths, text x on a scatter chart, sizes
# and bins out of range, a histogram without values, and too many points.
def test_specs_that_cannot_be_drawn_are_refused():
    def problems(**change) -> str:
        return " ".join(charts.check({**SPECS["line"], **change}))

    assert "At most 8 series" in problems(series=[{"y": [1]}] * 9)
    assert "finite numbers" in problems(series=[{"y": [1, float("nan")]}])
    assert "same length" in problems(series=[{"x": [1, 2], "y": [1]}])
    assert "width must be" in problems(width=100) and "height must be" in problems(height=5000)
    assert "kind must be" in problems(kind="pie") and "format must be" in problems(format="gif")
    assert "x must be numbers for a scatter" in problems(kind="scatter")
    assert "needs values" in problems(kind="histogram")
    assert "bins must be" in problems(kind="histogram", bins=500,
                                      series=[{"values": [1, 2]}])
    assert "more than 10000 points" in problems(series=[{"y": [1] * 10_001}])
    assert not problems()
    with pytest.raises(ValueError):
        charts.render({**SPECS["line"], "series": []})


# Degenerate data still draws: one point, all values equal, one histogram value.
def test_degenerate_data_still_draws():
    for spec in ({"kind": "line", "series": [{"y": [5]}]},
                 {"kind": "scatter", "series": [{"x": [1, 1], "y": [2, 2]}]},
                 {"kind": "bar", "series": [{"x": ["only"], "y": [0]}]},
                 {"kind": "histogram", "series": [{"values": [7]}]}):
        assert _decode(charts.render(spec)[1])[:2] == (960, 540)
