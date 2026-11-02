# tests/ui/test_graph_view.py
# Purpose: Checks the graph view's zoom and pan limits, its PNG export and its shared
#   renderer in Chrome (harness/ui/page/graph.js).
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_check_outcome_pages.py (_blank, synthetic),
#   tests/ui/test_documentation_graph.py (_fit_margin, _limits_hold, _wheel),
#   tests/ui/test_graph_modal.py (_blank, _limits_hold, _wheel, synthetic).
#
# The graphs are simulated records (tests/support/graph_world.py, served by
# tests/ui/test_graph_browser.py) and synthetic graphs of the same shape as GET
# /api/run/<id>/graph.
# Zoom and pan limits come from the graph's bounds and the view's size, and hold on
# every way of moving the view: wheel, pinch, drag, the buttons, the keys, Fit and a
# view restored after a reload; for empty, single-node, large, collapsed and growing
# graphs.
# Export graph to PNG at 300 DPI: the file is the complete graph (not the view), at
# print size (a card's smallest text at 8 pt or more), with a pHYs chunk of 11811 pixels
# per metre, and its text reads back (OCR when tesseract is installed; ink in each
# card's title band always).
# One renderer serves run graphs and plan previews (mountGraph with a URL, a function or
# data; mount with opts.source): planned states are said as planned, nothing polls, the
# same limits and export apply, and an update keeps the selection and every card where
# it was.
# Reduced motion stops the working nodes' animation.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled simulated or synthetic).

from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import time
import zlib
from pathlib import Path

import pytest

from tests.support import graph_fit, signin
from tests.support.browser import CHROME, Page
from tests.ui.test_graph_browser import (
    BUSY,
    EMPTY_POINT,
    FAILED,
    SHOTS,
    _key,
    _mouse,
    _open,
    _shot,
    _state,
    served,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

__all__ = ["served"]           # the fixture, shared with test_graph_browser
TESSERACT = shutil.which("tesseract")
KMAX, KSMALL, MINFILL = 3.0, 0.75, 0.6


# ------------------------------------------------------------------ helpers

# Measures the view against its limits on screen.
# Returns: the page's {k, kMin, kMax, kFit, kFill, inZoom, seenX, seenY, fill}; inZoom
# is k within [kMin, kMax], seenX and seenY are true when at least half the view (or the
# whole graph) on that axis is graph, fill is the graph's larger share of the view.
def _limits_hold(page, key: str) -> dict:
    return page.js(f"""const st = HaskapGraph.state({json.dumps(key)}), L = st.limits, b = st.bounds, t = st.t;
        const [w, h] = st.view;
        const gx0 = b.minX * t.k + t.x, gx1 = b.maxX * t.k + t.x, gy0 = b.minY * t.k + t.y, gy1 = b.maxY * t.k + t.y;
        const seenX = Math.min(gx1, w) - Math.max(gx0, 0), seenY = Math.min(gy1, h) - Math.max(gy0, 0);
        return {{k: t.k, kMin: L.kMin, kMax: L.kMax, kFit: L.kFit, kFill: L.kFill,
          inZoom: t.k >= L.kMin - 1e-9 && t.k <= L.kMax + 1e-9,
          seenX: seenX >= Math.min(gx1 - gx0, w * 0.5) - 0.5, seenY: seenY >= Math.min(gy1 - gy0, h * 0.5) - 0.5,
          fill: Math.max((gx1 - gx0) / w, (gy1 - gy0) / h)}}""")


# Returns the screen room in px between the drawn cards and stage boxes and each edge of
# the canvas: {left, right, top, bottom}.
def _fit_margin(page, scope: str) -> dict:
    return page.js(f"""const r = document.querySelector('{scope} .g-canvas svg').getBoundingClientRect();
        const bs = [...document.querySelectorAll('{scope} .g-node[data-node], {scope} .g-canvas svg rect.g-cbox, {scope} .g-canvas svg rect.g-loop')]
          .map(e => e.getBoundingClientRect()).filter(b => b.width > 0);
        return {{left: Math.min(...bs.map(b => b.left)) - r.left, right: r.right - Math.max(...bs.map(b => b.right)),
          top: Math.min(...bs.map(b => b.top)) - r.top, bottom: r.bottom - Math.max(...bs.map(b => b.bottom))}}""")


# Sends `times` mouse-wheel events of deltaY `dy` at (x, y), then waits 60 ms.
def _wheel(page, x, y, dy, times=1):
    for _ in range(times):
        page.call("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=dy)
    page.js("await new Promise(r => setTimeout(r, 60)); return 1")


# Returns the centre of the graph canvas under `scope`, in screen coordinates.
def _canvas_point(page, scope: str = "#panel-graph") -> tuple[float, float]:
    return tuple(page.js(f"const r = document.querySelector('{scope} .g-canvas svg').getBoundingClientRect();"
                         " return [r.left + r.width / 2, r.top + r.height / 2]"))


# Builds one node in the graph API's shape, planned by default, with a planned model and
# connection.
def _node(nid: str, row: str, *, kind: str = "agent", state: str = "planned", parent: str = "",
          order: float = 10, label: str = "", conditional: bool = False) -> dict:
    return {"id": nid, "kind": kind, "label": label or nid.split(":")[-1].replace("-", " ").title(),
            "row": row, "order": order, "parent": parent, "attached_to": "", "state": state,
            "planned": state == "planned", "conditional": conditional,
            "planned_model": {"name": "Claude Sonnet 5.5", "ref": "claude-sub/sonnet"},
            "planned_connection": {"name": "Claude subscription", "kind": "subscription"},
            "links": [], "history": [], "runs": []}


# Builds a graph in the API's shape: `n_rows` stages of `per_row` parallel agents, each
# stage handing off to the next.
# Inputs: helpers plus extra helper nodes hang off the first agent (the second nested
# under the first helper); preview marks it a plan preview; rows 2 to 4 sit in a loop
# when there are more than two rows; the last row's second agent is conditional.
def synthetic(n_rows: int, per_row: int, *, helpers: int = 0, preview: bool = False,
              extra: int = 0) -> dict:
    rows, nodes, edges = [], [], []
    for r in range(n_rows):
        rows.append({"id": f"row:{r}", "label": f"Stage {r + 1}", "within": "loop" if 2 <= r < 5 else ""})
        for j in range(per_row):
            nodes.append(_node(f"agent:s{r}-{j}", f"row:{r}", order=10 + j,
                               label=f"Agent {r + 1}.{j + 1}", conditional=(r == n_rows - 1 and j == 1)))
            if r:
                for k in range(per_row):
                    edges.append({"id": f"h:{r}:{k}:{j}", "from": f"agent:s{r - 1}-{k}", "to": f"agent:s{r}-{j}",
                                  "kind": "handoff", "state": "planned", "label": ""})
    for i in range(helpers + extra):
        parent = "agent:s0-0" if i != 1 else "helper:h0"
        nodes.append(_node(f"helper:h{i}", "", kind="helper", parent=parent, order=100 + i,
                           label=f"Helper {i + 1}"))
        edges.append({"id": f"d:{i}", "from": parent, "to": f"helper:h{i}", "kind": "delegation",
                      "state": "planned", "label": ""})
    for n in nodes:
        if n.get("conditional"):
            # Its run rule, as the plan states one (run_graph: ``condition``).
            n["condition"] = {"rule": "When the final checks pass.", "short": "If the final checks pass",
                              "tag": "If checks pass", "required": True, "rounds": {}}
    run = {"id": "", "phase": "planned" if preview else "running", "running": False,
           "label": "Plan preview: nothing has run" if preview else "Running", "preview": preview}
    loops = [{"id": "loop", "label": "Up to 3 rounds", "rows": [x["id"] for x in rows if x["within"]]}] \
        if n_rows > 2 else []
    return {"run": run, "rows": rows, "loops": loops, "nodes": nodes, "edges": edges,
            "version": f"v{n_rows}-{per_row}-{helpers + extra}"}


# Opens the signed-in page and adds a fixed box (#gbox) to mount a graph into.
# Inputs: media, when given, is passed to Emulation.setEmulatedMedia.
def _blank(served, tmp_path, size=(1280, 900), media=None) -> Page:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=size[0], height=size[1])
    if media:
        page.call("Emulation.setEmulatedMedia", features=media)
    signin.open_signed_in(page, served["base"], "/", session=served["session"])
    page.js("await until(() => window.HaskapGraph && document.body); await document.fonts.ready;"
            " const box = document.createElement('div'); box.id = 'gbox';"
            " box.style.cssText = 'position:fixed;left:0;top:0;width:1000px;padding:10px;background:var(--bg);z-index:9999';"
            " document.body.append(box); return 1")
    return page


# Mounts `data` into #gbox with HaskapGraph.mountGraph under `key` and keeps the handle
# in window.__h.
def _mount(page, key: str, data: dict, **opts) -> None:
    page.js(f"window.__h = window.__h || {{}};"
            f" window.__h[{json.dumps(key)}] = HaskapGraph.mountGraph(document.getElementById('gbox'),"
            f" {json.dumps(data)}, Object.assign({{key: {json.dumps(key)}}}, {json.dumps(opts)}));"
            " await new Promise(r => setTimeout(r, 150)); return 1")


# ------------------------------------------------------------------ limits

# Wheel, buttons, keys, drag and pinch all stay within zoom limits computed from the
# graph; Fit leaves room and the zoom buttons switch off at the limits.
def test_every_input_path_stays_within_limits_computed_from_the_graph(served, tmp_path):
    page = _open(served, tmp_path, BUSY)
    try:
        page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
        x, y = _canvas_point(page)
        out = {}
        # Wheel: far out, then far in.
        _wheel(page, x, y, 600, times=25)
        out["wheel_out"] = _limits_hold(page, BUSY)
        _wheel(page, x, y, -600, times=25)
        out["wheel_in"] = _limits_hold(page, BUSY)
        # Buttons: zoom out until it stops, the button then off.
        for _ in range(30):
            if page.js("return document.getElementById('graph-zoom-out').disabled"):
                break
            page.js("document.getElementById('graph-zoom-out').click(); return 1")
        out["buttons_out"] = _limits_hold(page, BUSY)
        out["out_disabled"] = page.js("return [document.getElementById('graph-zoom-out').disabled,"
                                      " document.getElementById('graph-zoom-in').disabled]")
        # Keys: + many times.
        page.js("document.querySelector('#panel-graph svg').focus(); return 1")
        for _ in range(20):
            _key(page, "+", code="Equal", vk=187, text="+")
        out["keys_in"] = _limits_hold(page, BUSY)
        out["in_disabled"] = page.js("return document.getElementById('graph-zoom-in').disabled")
        # Drag: far beyond the graph, every direction.
        page.js("document.getElementById('graph-fit').click(); return 1")
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            px, py = page.js(EMPTY_POINT)
            _mouse(page, "mousePressed", px, py)
            for i in range(1, 11):
                _mouse(page, "mouseMoved", px + dx * 300 * i, py + dy * 300 * i, buttons=1)
            _mouse(page, "mouseReleased", px + dx * 3000, py + dy * 3000)
            out[f"drag_{dx}_{dy}"] = _limits_hold(page, BUSY)
        # Pinch: fingers far apart, then together.
        page.js("document.getElementById('graph-fit').click(); return 1")
        px, py = _canvas_point(page)
        pts = lambda d: [{"x": px - d, "y": py, "id": 1}, {"x": px + d, "y": py, "id": 2}]
        page.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=pts(10))
        for d in (40, 120, 300, 500):
            page.call("Input.dispatchTouchEvent", type="touchMove", touchPoints=pts(d))
        page.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        out["pinch_in"] = _limits_hold(page, BUSY)
        page.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=pts(200))
        for d in (100, 30, 8, 4):
            page.call("Input.dispatchTouchEvent", type="touchMove", touchPoints=pts(d))
        page.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        out["pinch_out"] = _limits_hold(page, BUSY)
        page.js("document.getElementById('graph-fit').click(); return 1")
        out["fit"] = _limits_hold(page, BUSY)
        assert page.errors == [], page.errors
    finally:
        page.close()
    for name, r in out.items():
        if isinstance(r, dict):
            assert r["inZoom"] and r["seenX"] and r["seenY"], (name, r)
    lim = out["fit"]
    # The limits are the graph's: zoomed out, it still fills 60% of the view.
    assert abs(lim["kMin"] - min(lim["kFill"] * MINFILL, KSMALL)) < 1e-9 and lim["kMax"] == KMAX
    # Fit leaves room around the graph: the padded fit is below the bare one.
    assert lim["kFit"] < lim["kFill"]
    for name in ("wheel_out", "buttons_out", "pinch_out"):
        assert abs(out[name]["k"] - lim["kMin"]) < 1e-6 and out[name]["fill"] >= MINFILL - 0.01, name
    for name in ("wheel_in", "keys_in", "pinch_in"):
        assert abs(out[name]["k"] - KMAX) < 1e-6, name
    assert out["out_disabled"] == [True, False] and out["in_disabled"] is True
    assert lim["k"] <= 1.25 and lim["k"] >= lim["kMin"]


# A view stored in sessionStorage far outside the limits is brought back within them
# after a reload, with a card on screen.
def test_a_restored_view_outside_the_limits_is_brought_back(served, tmp_path):
    page = _open(served, tmp_path, BUSY)
    try:
        page.js(f"sessionStorage.setItem('graph:' + {json.dumps(BUSY)}, JSON.stringify("
                "{t: {k: 80, x: 900000, y: -900000}, sel: '', collapsed: []})); window.__old = 1; return 1")
        page.call("Page.reload")
        deadline = time.monotonic() + 30
        while True:
            try:
                if page.js("return !window.__old && !!window.HaskapGraph && !!HaskapGraph.state("
                           f"{json.dumps(BUSY)}) && !!HaskapGraph.state({json.dumps(BUSY)}).bounds"):
                    break
            except AssertionError:
                pass
            assert time.monotonic() < deadline
            time.sleep(0.1)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        r = _limits_hold(page, BUSY)
        on_screen = page.js("""const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
            return [...document.querySelectorAll('#panel-graph .g-node[data-node]')].some(e => { const b = e.getBoundingClientRect();
              return b.right > r.left && b.left < r.right && b.bottom > r.top && b.top < r.bottom; })""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert r["inZoom"] and r["seenX"] and r["seenY"] and abs(r["k"] - KMAX) < 1e-6, r
    assert on_screen


# Empty, single-node, large, collapsed and growing graphs each get sensible limits: an
# empty graph disables the controls, a single card stays readable, Fit leaves a margin,
# collapsing helpers shrinks the limits and brings the view back, and an update keeps
# the view.
def test_empty_single_large_collapsed_and_growing_graphs_get_sensible_limits(served, tmp_path):
    page = _blank(served, tmp_path)
    try:
        # Empty: said so, nothing to zoom or export, no error.
        _mount(page, "t-empty", {"run": {"label": "Running"}, "rows": [], "nodes": [], "edges": []})
        empty = page.js("""const h = __h['t-empty'].host;
            return {said: !h.querySelector('[data-part=graph-empty]').hidden && h.querySelector('[data-part=graph-empty]').textContent.length > 0,
                    off: ['graph-zoom-in', 'graph-zoom-out', 'graph-fit', 'graph-export'].map(n => h.querySelector('[id$=' + n + ']').disabled),
                    state: __h['t-empty'].state()}""")
        page.js("__h['t-empty'].destroy(); return 1")
        # A single node: it never shrinks to a speck nor grows absurdly.
        _mount(page, "t-one", synthetic(1, 1))
        x, y = _canvas_point(page, "#gbox")
        _wheel(page, x, y, 800, times=20)
        one_out = _limits_hold(page, "t-one")
        card_out = page.js("const b = document.querySelector('#gbox .g-node[data-node]').getBoundingClientRect(); return b.width")
        _wheel(page, x, y, -800, times=20)
        one_in = _limits_hold(page, "t-one")
        page.js("document.querySelector('#gbox [id$=graph-fit]').click(); return 1")
        one_fit = _limits_hold(page, "t-one")
        one_room = _fit_margin(page, "#gbox")
        page.js("__h['t-one'].destroy(); return 1")
        # Large: 14 stages of 4 in parallel, with helpers.
        _mount(page, "t-large", synthetic(14, 4, helpers=6))
        # Fit: too large to read whole, a readable part; the overview's
        # "Whole graph" shows all of it.
        page.js("document.querySelector('#gbox [id$=graph-fit]').click(); return 1")
        large_read = page.js("return __h['t-large'].state()")
        page.js(graph_fit.whole("document.querySelector('#gbox .g-host')") + " return 1")
        large_fit = _limits_hold(page, "t-large")
        fitted = page.js("""const r = document.querySelector('#gbox svg').getBoundingClientRect();
            return [...document.querySelectorAll('#gbox .g-node[data-node]')].every(e => { const b = e.getBoundingClientRect();
              return b.left >= r.left - 1 && b.right <= r.right + 1 && b.top >= r.top - 1 && b.bottom <= r.bottom + 1; })""")
        large_room = _fit_margin(page, "#gbox")
        x, y = _canvas_point(page, "#gbox")
        _wheel(page, x, y, 800, times=25)
        large_out = _limits_hold(page, "t-large")
        page.js("__h['t-large'].destroy(); return 1")
        # Collapsed: a lead whose helpers are most of the graph, viewed at
        # their far end; shut, the graph is smaller and the view comes back to it.
        _mount(page, "t-shut", synthetic(1, 1, helpers=7))
        _wheel(page, x, y, -600, times=3)
        for _ in range(4):
            _mouse(page, "mousePressed", x, y + 150)
            for i in range(1, 6):
                _mouse(page, "mouseMoved", x, y + 150 - 120 * i, buttons=1)
            _mouse(page, "mouseReleased", x, y + 150 - 600)
        before = page.js("return __h['t-shut'].state()")
        page.js("document.querySelector('#gbox [id$=graph-helpers]').click(); return 1")
        shut = _limits_hold(page, "t-shut")
        after_shut = page.js("return __h['t-shut'].state()")
        page.js("__h['t-shut'].destroy(); return 1")
        # Growing: an update with more nodes keeps the view where it was.
        _mount(page, "t-grow", synthetic(3, 2, helpers=2))
        page.js("document.querySelector('#gbox [id$=graph-zoom-in]').click(); return 1")
        g0 = page.js("return __h['t-grow'].state()")
        page.js(f"__h['t-grow'].update({json.dumps(synthetic(6, 2, helpers=2))}); return 1")
        g1 = page.js("return __h['t-grow'].state()")
        grow = _limits_hold(page, "t-grow")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert empty["said"] and empty["off"] == [True, True, True, True] and empty["state"]["limits"] is None
    # One card: the smallest zoom is KSMALL (a readable card), the largest KMAX.
    assert abs(one_out["k"] - KSMALL) < 1e-6 and card_out >= 220 * KSMALL - 1
    assert abs(one_in["k"] - KMAX) < 1e-6 and one_fit["k"] <= 1.25 + 1e-9
    assert all(r["seenX"] and r["seenY"] for r in (one_out, one_in, one_fit))
    # Large: Fit shows a readable part, the overview all of it; out, it still fills 60% of the view.
    assert large_read["fit"] == "readable" and large_read["t"]["k"] >= large_read["read"] - 1e-6, large_read
    assert fitted and large_fit["inZoom"]
    # Fit leaves room on every side (MARGIN 24 px plus the bounds' 16 units):
    # no card or stage box touches an edge of the canvas.
    for room in (large_room, one_room):
        assert min(room.values()) >= 23, room
    assert abs(large_out["k"] - large_out["kMin"]) < 1e-6 and large_out["fill"] >= MINFILL - 0.01
    assert large_out["kMin"] < KSMALL                    # a big graph may go below a card's size
    assert shut["inZoom"] and shut["seenX"] and shut["seenY"]
    assert after_shut["bounds"]["maxY"] < before["bounds"]["maxY"] - 200          # smaller
    assert after_shut["limits"]["kMin"] > before["limits"]["kMin"]                # limits follow it
    assert after_shut["t"]["y"] > before["t"]["y"]                                # the view came back
    assert g1["t"] == g0["t"] and g1["limits"]["kMin"] < g0["limits"]["kMin"]
    assert {k: v for k, v in g1["pos"].items() if k in g0["pos"]} == g0["pos"]
    assert grow["inZoom"] and grow["seenX"] and grow["seenY"]


# ------------------------------------------------------------------ export

# Splits a PNG into its (type, data) chunks, asserting the signature and each chunk's
# CRC.
def _chunks(png: bytes) -> list[tuple[bytes, bytes]]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    out, at = [], 8
    while at < len(png):
        (n,) = struct.unpack(">I", png[at:at + 4])
        typ, data = png[at + 4:at + 8], png[at + 8:at + 8 + n]
        (crc,) = struct.unpack(">I", png[at + 8 + n:at + 12 + n])
        assert crc == zlib.crc32(typ + data) & 0xffffffff, typ
        out.append((typ, data))
        at += 12 + n
    return out


# Returns tesseract's text for an image (page segmentation mode 6), via a temporary
# file.
def _ocr(img) -> str:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "crop.png"
        img.save(p)
        return subprocess.run([TESSERACT, str(p), "-", "--psm", "6"], capture_output=True, text=True,
                              timeout=60, check=False).stdout


# Checks an exported PNG against what was drawn: its pixel size at 0.8 pt per graph unit
# plus the margin, its 300 DPI pHYs chunk, and ink at 8 pt or taller in each card's
# title band.
# Returns: the OCR text per node id when tesseract is installed, otherwise an empty
# dict.
# Errors: AssertionError on any mismatch.
def _check_export(png: bytes, meta: dict, positions: dict, sizes: dict, labels: dict,
                  bounds: dict) -> dict:
    from io import BytesIO

    from PIL import Image

    chunks = _chunks(png)
    assert chunks[0][0] == b"IHDR"
    w, h = struct.unpack(">II", chunks[0][1][:8])
    phys = [d for t, d in chunks if t == b"pHYs"]
    assert len(phys) == 1 and chunks[1][0] == b"pHYs"
    ppx, ppy, unit = struct.unpack(">IIB", phys[0])
    assert (ppx, ppy, unit) == (11811, 11811, 1)
    # The whole graph at print size: 0.8 pt per unit, plus the margin.
    ppu = 0.8 / 72 * 300
    assert w == round((bounds["maxX"] - bounds["minX"] + 48) * ppu)
    assert h == round((bounds["maxY"] - bounds["minY"] + 48) * ppu)
    assert (meta["width"], meta["height"]) == (w, h) and meta["minTextPt"] >= 8
    assert abs(meta["widthIn"] - w / 300) < 0.01 and abs(meta["heightIn"] - h / 300) < 0.01
    im = Image.open(BytesIO(png)).convert("L")
    assert im.size == (w, h)
    ox, oy = meta["origin"]
    read = {}
    for nid in labels:
        x, y = positions[nid]
        cw, _ch = sizes[nid]
        # The card's title band: its glyphs are at least 8 pt (33 px) tall.
        box = (int((x - ox) * ppu), int((y - oy + 6) * ppu), int((x - ox + cw) * ppu), int((y - oy + 28) * ppu))
        crop = im.crop(box)
        dark = [i for i, v in enumerate(crop.tobytes()) if v < 110]
        rows = {i // crop.size[0] for i in dark}
        assert len(dark) > 400 and max(rows) - min(rows) >= 0.8 * 13 * ppu * 0.6, (nid, len(dark))
        if TESSERACT:
            read[nid] = _ocr(im.crop((box[0], box[1] - 10, box[2], box[3] + 10)))
    return read


# Export downloads the complete graph, not the zoomed-in view, at 300 DPI with no card
# shortened, its text readable, and nothing sent but GETs to this server.
def test_export_downloads_the_complete_graph_at_300_dpi_and_its_text_reads(served, tmp_path):
    out = tmp_path / "downloads"
    out.mkdir()
    page = _open(served, tmp_path, BUSY, size=(1280, 800))
    try:
        page.call("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(out))
        page.js("window.__sent = []; const real = window.fetch;"
                " window.fetch = (u, o) => { window.__sent.push([(o && o.method) || 'GET', String(u)]); return real(u, o); };"
                " return 1")
        # Zoomed right in on one corner: most of the graph is out of view.
        x, y = _canvas_point(page)
        _wheel(page, x, y, -600, times=20)
        in_view = page.js("""const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
            return [...document.querySelectorAll('#panel-graph .g-node[data-node]')].filter(e => { const b = e.getBoundingClientRect();
              return b.right > r.left && b.left < r.right && b.bottom > r.top && b.top < r.bottom; }).length""")
        st = _state(page, BUSY)
        labels = page.js("return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]"
                         ".map(e => [e.dataset.node, e.querySelector('.g-title').textContent]))")
        page.click("#graph-export")
        deadline = time.monotonic() + 60
        while not list(out.glob("*.png")):
            assert time.monotonic() < deadline, "no file was downloaded"
            time.sleep(0.2)
        time.sleep(0.5)
        meta = json.loads(page.js("return document.querySelector('#panel-graph .g-host').dataset.exported"))
        said = page.js("return document.querySelector('#panel-graph [data-part=graph-exported]').textContent")
        sent = page.js("return window.__sent")
        assert page.errors == [], page.errors
    finally:
        page.close()
    files = list(out.glob("*.png"))
    assert [f.name for f in files] == [meta["name"]] and meta["name"].endswith("-300dpi.png")
    png = files[0].read_bytes()
    assert in_view < len(st["pos"])                       # the view did not hold the graph
    # The file's own geometry: every card on screen is in it, none narrower
    # (a card is drawn as wide as its words, so none is shortened).
    assert set(st["pos"]) <= set(meta["pos"])
    assert all(meta["size"][k][0] >= st["size"][k][0] and meta["size"][k][1] == st["size"][k][1] for k in st["pos"])
    assert not any(w.endswith("…") for ws in meta["texts"].values() for w in ws)
    read = _check_export(png, meta, meta["pos"], meta["size"], labels, meta["bounds"])
    if TESSERACT:
        for nid, label in labels.items():
            word = label.split()[0].strip("…")
            assert word.lower() in read[nid].lower(), (nid, label, read[nid])
    assert meta["nodes"] == len(st["pos"]) and str(meta["width"]) in said.replace(",", "")
    # Made in the page: nothing but reads of this server (the font for the file).
    assert {m for m, _u in sent} <= {"GET"} and all(u.startswith(("/", served["base"])) for _m, u in sent), sent
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        (SHOTS / "graph-export-300dpi-busy-run-simulated.png").write_bytes(png)


# Exporting a plan preview with its helper groups shut puts every node, helpers
# included, in the file.
def test_export_opens_every_helper_group_and_works_on_a_preview(served, tmp_path):
    page = _blank(served, tmp_path)
    try:
        calls = "window.__calls = 0;"
        data = synthetic(5, 2, helpers=3, preview=True)
        page.js(calls + f" const data = {json.dumps(data)};"
                " window.__p = HaskapGraph.mount('plan:t', {source: async () => { window.__calls++; return data; }});"
                " document.getElementById('gbox').append(window.__p); await new Promise(r => setTimeout(r, 200)); return 1")
        page.js("document.querySelector('#gbox [id$=graph-helpers]').click(); return 1")      # all shut
        shut = page.js("return HaskapGraph.state('plan:t').pos")
        r = page.js("""const r = await HaskapGraph.exportPng('plan:t', {download: false});
            const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
            for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
            delete r.blob; r.b64 = btoa(s); return r""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    import base64

    png = base64.b64decode(r.pop("b64"))
    helpers = [n["id"] for n in data["nodes"] if n["kind"] == "helper"]
    assert not set(helpers) & set(shut)                    # hidden on screen
    assert r["nodes"] == len(data["nodes"])                # every one in the file
    assert [t for t, _d in _chunks(png)][:2] == [b"IHDR", b"pHYs"] and r["minTextPt"] >= 8


# Returns the WCAG relative luminance of an sRGB pixel.
def _luminance(rgb) -> float:
    # Linearises one 0 to 255 sRGB channel.
    def lin(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


# Returns the WCAG contrast ratio of two relative luminances.
def _contrast(a: float, b: float) -> float:
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


# From a dark page (system preference or chosen theme), the exported PNG is the light
# figure: a light ground and dark card titles at least 7:1, while the page stays dark.
@pytest.mark.parametrize("dark", ["system", "chosen"])
def test_export_is_always_in_the_light_theme_even_from_a_dark_page(served, tmp_path, dark):
    from io import BytesIO

    from PIL import Image

    media = [{"name": "prefers-color-scheme", "value": "dark"}] if dark == "system" else None
    page = _blank(served, tmp_path, media=media)
    try:
        if dark == "chosen":
            page.js("applyTheme('dark'); return 1")
        data = synthetic(3, 2, helpers=2)
        _mount(page, "dark:t", data)
        before = page.js("return getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()")
        r = page.js("""const g = window.__h['dark:t']; const st = g.state();
            const r = await g.exportPng({download: false});
            const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
            for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
            delete r.blob; r.b64 = btoa(s); r.pos = st.pos; r.size = st.size;
            r.labels = Object.fromEntries([...document.querySelectorAll('#gbox .g-node[data-node]')]
              .map(e => [e.dataset.node, e.querySelector('.g-title').textContent]));
            r.after = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(); return r""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    import base64

    dark_ground = lambda c: len(c) == 7 and sum(int(c[i:i + 2], 16) for i in (1, 3, 5)) < 3 * 64
    assert dark_ground(before) and r["after"].lower() == before.lower(), ("the page is dark, before and after", before, r["after"])
    im = Image.open(BytesIO(base64.b64decode(r.pop("b64")))).convert("RGB")
    # The ground: the light theme's --bg (index.html's :root, .light-theme-vars), at the
    # corners and edges.
    page_src = (Path(__file__).resolve().parents[2] / "harness" / "ui" / "index.html").read_text()
    light_bg = re.search(r":root,\.light-theme-vars\{[^}]*?--bg:#([0-9A-Fa-f]{6})", page_src).group(1)
    want = tuple(int(light_bg[i:i + 2], 16) for i in (0, 2, 4))
    w, h = im.size
    for xy in ((2, 2), (w - 3, 2), (2, h - 3), (w - 3, h - 3), (w // 2, 2)):
        px = im.getpixel(xy)
        assert all(abs(a - b) <= 3 for a, b in zip(px, want, strict=True)), (xy, px, want)
    # Each card's title: dark ink on a light card, at least 7:1.
    ppu, (ox, oy) = r["pxPerUnit"], r["origin"]
    for nid in r["labels"]:
        x, y = r["pos"][nid]
        cw, _ch = r["size"][nid]
        band = im.crop((int((x - ox + 8) * ppu), int((y - oy + 6) * ppu),
                        int((x - ox + cw - 8) * ppu), int((y - oy + 28) * ppu)))
        lum = sorted(_luminance(p) for p in band.getdata())
        ink, card = lum[len(lum) // 100], lum[len(lum) // 2]
        assert card > 0.75, (nid, card)                 # a light card behind the text
        assert ink < 0.1, (nid, ink)                    # dark ink, not light text
        assert _contrast(ink, card) >= 7, (nid, ink, card)
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        im.save(SHOTS / f"graph-export-from-dark-{dark}-synthetic.png")


# ------------------------------------------------------------------ one renderer

# A view nobody moved is made again when an update changes the graph's shape: a large graph
# shown at the work going on at its far end, then (a poll later) another drawing of fewer cards,
# is shown as that drawing's own first view, every card whole and clear of the canvas's edges;
# a remembered view of the old shape is made again after a reload too. Before, the old place
# was kept and the new drawing was cut at the left edge.
def test_an_untouched_view_is_made_again_when_the_graph_changes_shape(served, tmp_path):
    big = synthetic(9, 2)
    big["nodes"][-1]["state"], big["nodes"][-1]["planned"] = "working", False
    small = json.loads(json.dumps(synthetic(2, 1)).replace("agent:s", "state:x").replace("row:", "stage:"))
    page = _blank(served, tmp_path)
    try:
        _mount(page, "t-shape", big)
        before = page.js("return __h['t-shape'].state()")
        page.js(f"__h['t-shape'].update({json.dumps(small)}); await new Promise(r => setTimeout(r, 150)); return 1")
        after = page.js("return __h['t-shape'].state()")
        room = _fit_margin(page, "#gbox")
        page.js("__h['t-shape'].destroy(); return 1")
        _mount(page, "t-fresh", small)
        fresh = page.js("return __h['t-fresh'].state()")
        page.js("__h['t-fresh'].destroy(); return 1")
        # A remembered view (a run's graph keeps its view across a reload) of the large shape.
        page.js(f"sessionStorage.setItem('graph:t-again', JSON.stringify({{t: {json.dumps(before['t'])}, sel: '',"
                f" collapsed: [], auto: 'initial', bounds: {json.dumps(before['bounds'])}}})); return 1")
        _mount(page, "t-again", small, remember=True)
        again = page.js("return __h['t-again'].state()")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert before["t"]["x"] < 0, before["t"]           # the large one was shown at its far end
    assert after["t"] == pytest.approx(fresh["t"]), (after["t"], fresh["t"])
    assert again["t"] == pytest.approx(fresh["t"]), (again["t"], fresh["t"])
    assert min(room.values()) >= 23, room


# A plan preview is said as planned once, shows its conditional step's own rule, never
# polls (even when its data says running), and a refresh keeps the selection, the zoom
# and every card's place.
def test_a_plan_preview_is_said_as_planned_never_polls_and_keeps_its_view_on_update(served, tmp_path):
    page = _blank(served, tmp_path)
    try:
        data = synthetic(4, 2, helpers=2, preview=True)
        page.js(f"window.__calls = 0; window.__data = {json.dumps(data)};"
                " window.__p = HaskapGraph.mount('plan:x', {source: async () => { window.__calls++; return window.__data; }});"
                " document.getElementById('gbox').append(window.__p); await new Promise(r => setTimeout(r, 2600)); return 1")
        seen = page.js("""const h = window.__p;
            return {chip: h.querySelector('.g-status .g-chip').textContent, key: h.querySelector('[data-k=planned] .g-kw').textContent,
                    said: (h.innerText.match(/preview|nothing has run/gi) || []).length,
                    calls: window.__calls, preview: h.classList.contains('g-preview'),
                    only: [...h.querySelectorAll('.g-node[data-node]')].filter(e => e.textContent.includes('If checks pass')).map(e => e.dataset.node),
                    generic: /if needed/i.test(h.textContent),
                    cond: [...h.querySelectorAll('.g-node.g-cond')].map(e => e.dataset.node),
                    dashed: [...h.querySelectorAll('path.g-edge')].filter(p => getComputedStyle(p).strokeDasharray !== 'none').length,
                    condDash: [...h.querySelectorAll('.g-node.g-cond .g-card')].map(c => getComputedStyle(c).strokeDasharray),
                    states: [...new Set([...h.querySelectorAll('.g-node[data-node]')].map(e => e.dataset.state))],
                    links: h.querySelectorAll('button[data-link]').length,
                    heads: [...h.querySelectorAll('.g-chead')].map(t => t.textContent),
                    stored: Object.keys(sessionStorage).filter(k => k.startsWith('graph:plan')).length}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("window.__p.querySelector('[id$=graph-fit]').click(); await new Promise(r => setTimeout(r, 200)); return 1")
            page.shot(SHOTS / "graph-plan-preview-synthetic.png")
        # Select a card, zoom, and rebuild the preview with one more stage.
        page.click("#gbox .g-node[data-node='agent:s1-1']")
        page.js("await until(() => !window.__p.querySelector('.g-panel').hidden);"
                " window.__p.querySelector('[id$=graph-zoom-in]').click(); return 1")
        before = page.js("return HaskapGraph.state('plan:x')")
        grown = synthetic(5, 2, helpers=2, preview=True)
        grown["version"] = "grown"
        page.js(f"window.__data = {json.dumps(grown)}; HaskapGraph.refresh('plan:x');"
                " await until(() => HaskapGraph.state('plan:x').version === 'grown'); return 1")
        after = page.js("return HaskapGraph.state('plan:x')")
        panel = page.js("const p = window.__p.querySelector('.g-panel'); return [p.hidden, p.dataset.node]")
        calls = page.js("return window.__calls")
        page.js("HaskapGraph.unmount('plan:x'); return 1")
        # Never polled, even when what it returns says it is running.
        live = synthetic(2, 1)
        live["run"]["running"] = True
        polled = page.js(f"window.__n = 0; const d = {json.dumps(live)};"
                         " const host = HaskapGraph.mount('plan:y', {source: async () => { window.__n++; return d; }});"
                         " document.getElementById('gbox').append(host);"
                         " await new Promise(r => setTimeout(r, 4500)); HaskapGraph.unmount('plan:y'); return window.__n")
        gone = page.js("return [HaskapGraph.state('plan:x'), document.querySelectorAll('#gbox .g-host').length]")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # One short indication: the chip says "Preview", once; the key says "Planned".
    assert seen["chip"] == "Preview" and seen["key"] == "Planned" and seen["said"] == 1, seen
    assert seen["calls"] == 1 and seen["preview"] and seen["states"] == ["planned"]
    # A conditional step says its own rule; no generic "if needed". It is
    # its card that is dashed: every line is solid, a move.
    assert seen["only"] == ["agent:s3-1"] and "agent:s3-1" in seen["cond"] and not seen["generic"]
    assert seen["dashed"] == 0 and seen["condDash"] and all(d != "none" for d in seen["condDash"]), seen
    assert seen["links"] == 0 and seen["stored"] == 0
    # Nothing has asked for a helper in a plan: they are available.
    assert seen["heads"] and all("available" in t and "asked" not in t for t in seen["heads"])
    assert calls == 2 and polled == 1                     # only when asked
    assert after["t"] == before["t"] and after["sel"] == before["sel"] == "agent:s1-1" and panel == [False, "agent:s1-1"]
    assert {k: v for k, v in after["pos"].items() if k in before["pos"]} == before["pos"]
    assert "agent:s4-0" in after["pos"]
    assert gone == [None, 0]


# Working nodes have the g-breathe animation and flowing edges unless reduced motion is
# preferred, when the halo stays but nothing moves.
def test_working_nodes_breathe_unless_motion_is_reduced(served, tmp_path):
    # Opens the busy run with the given emulated media and returns the helper halo's
    # animation and opacity, the coordinator halo's opacity and the number of flow
    # marks.
    def look(media):
        page = _open(served, tmp_path, BUSY, media=media)
        try:
            return page.js("""const g = document.getElementById('gnode-helper_d1');
                return [getComputedStyle(g.querySelector('.g-halo')).animationName,
                        +getComputedStyle(g.querySelector('.g-halo')).opacity > 0,
                        getComputedStyle(document.querySelector('#gnode-agent_coordinator .g-halo')).opacity,
                        document.querySelectorAll('#panel-graph .g-flow').length]""")
        finally:
            page.close()

    moving = look(None)
    still = look([{"name": "prefers-reduced-motion", "value": "reduce"}])
    assert moving[0] == "g-breathe" and moving[1] and moving[2] == "0" and moving[3] > 0
    # Still visibly working (a steady halo), and nothing moves.
    assert still[0] == "none" and still[1] and still[3] == 0


# In the paused run, the moved agent is marked as moved to another model, the retry and
# the stop edges are drawn, and unused helpers are listed apart as configured, not used.
def test_the_paused_run_reads_who_moved_and_what_stopped_it(served, tmp_path):
    page = _open(served, tmp_path, FAILED)
    try:
        page.js("document.getElementById('graph-fit').click(); return 1")
        seen = page.js("""const te = document.getElementById('gnode-agent_test-engineer');
            return {heads: [...document.querySelectorAll('#panel-graph .g-chead')].map(t => t.textContent),
                    available: (document.querySelector('#panel-graph [data-part=graph-available]') || {}).textContent || '',
                    moved: te.querySelector('.g-model').textContent.startsWith('⇄'),
                    label: te.getAttribute('aria-label'),
                    retry: !!document.querySelector('#panel-graph path.k-retry[data-to="agent:test-engineer"]'),
                    stop: !!document.querySelector('#panel-graph path.k-failure[data-to="outcome"]'),
                    research: document.getElementById('gnode-agent_research').querySelector('.g-model').textContent}""")
        _shot(page, "graph-paused-run-simulated.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert seen["moved"] and "moved to another model" in seen["label"]
    # Helpers nobody asked for before the stop are not drawn among the work
    # that ran: they are listed apart, as configured and not used.
    assert not seen["heads"] and "Configured, not used" in seen["available"]
    assert "Builder helper" in seen["available"] and "Research helper" in seen["available"]
    assert seen["retry"] and seen["stop"] and not seen["research"].startswith("⇄")


# Tells whether the untouched view is the expected first view: the whole graph fitted,
# or the working card at a readable size, centred across the canvas unless the graph
# then fills the canvas edge to edge.
# Returns: the boolean from page.js.
def _first_view_is_deterministic(page, key: str) -> bool:
    return page.js(f"""const st = HaskapGraph.state({json.dumps(key)}), [w] = st.view, t = st.t;
        const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
        const all = [...document.querySelectorAll('#panel-graph .g-node[data-node]')].every(e => {{ const b = e.getBoundingClientRect();
          return b.left >= r.left - 1 && b.right <= r.right + 1 && b.top >= r.top - 1 && b.bottom <= r.bottom + 1; }});
        const busy = document.querySelector('#panel-graph .g-node[data-state=working]');
        const b = busy && busy.getBoundingClientRect();
        const g = st.bounds, gx0 = g.minX * t.k + t.x, gx1 = g.maxX * t.k + t.x, m = st.limits.margin;
        const filled = gx0 <= m + 1 && gx1 >= w - m - 1 && (Math.abs(gx0 - m) < 1 || Math.abs(gx1 - (w - m)) < 1);
        return all || (!!b && b.left >= r.left && b.right <= r.right
          && (Math.abs(b.left + b.width / 2 - (r.left + w / 2)) < 2 || filled))""")


# Resizing the window remakes an untouched view for the new size, and keeps a moved
# view's zoom when it is within the new limits.
def test_resizing_the_window_keeps_the_graph_in_view_without_fit(served, tmp_path):
    page = _open(served, tmp_path, BUSY, size=(1440, 900))
    try:
        page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
        seen = {"desktop": (_limits_hold(page, BUSY), _first_view_is_deterministic(page, BUSY))}
        for name, (w, h) in (("phone", (390, 844)), ("desktop-again", (1440, 900)), ("narrow", (700, 500))):
            page.size(w, h)
            page.js("await new Promise(r => setTimeout(r, 400)); return 1")
            seen[name] = (_limits_hold(page, BUSY), _first_view_is_deterministic(page, BUSY))
        # A view a person moved keeps its place, within the new limits.
        page.size(1440, 900)
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        x, y = _canvas_point(page)
        _wheel(page, x, y, 500, times=12)                # out as far as it goes
        moved = _state(page, BUSY)["t"]
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        small = _limits_hold(page, BUSY)
        visible = page.js("""const r = document.querySelector('#panel-graph svg').getBoundingClientRect();
            return [...document.querySelectorAll('#panel-graph .g-node[data-node]')].filter(e => { const b = e.getBoundingClientRect();
              return b.right > r.left && b.left < r.right && b.bottom > r.top && b.top < r.bottom; }).length""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for name, (lim, fresh) in seen.items():
        assert lim["inZoom"] and lim["seenX"] and lim["seenY"], (name, lim)
        assert fresh, name                                # made again for the new size
    assert small["inZoom"] and small["seenX"] and small["seenY"] and visible >= 1
    # Its zoom, the smallest the wide view allowed, is within the phone's
    # limits too: kept, not re-made.
    assert abs(moved["k"] - seen["desktop"][0]["kMin"]) < 1e-6 and small["k"] == moved["k"]


# ------------------------------------------------------------------ steps and edges

# A graph in the API's shape whose group holds steps run at once: Haskap's "At once" card
# with two agent steps under it (harness.ui.loop_graph), then one step after them.
def _steps_at_once() -> dict:
    nodes = [_node("state:s:together", "row:0", kind="check", label="At once"),
             _node("state:s:s1", "row:0", parent="state:s:together", order=0, label="Edge-case finder"),
             _node("state:s:s2", "row:0", parent="state:s:together", order=1, label="Caller reader"),
             _node("state:s:s3", "row:1", label="Page fixer")]
    edges = [{"id": f"d:{k}", "from": "state:s:together", "to": f"state:s:{k}", "kind": "delegation",
              "state": "planned", "label": "at once"} for k in ("s1", "s2")]
    edges.append({"id": "h:1", "from": "state:s:together", "to": "state:s:s3", "kind": "handoff",
                  "state": "planned", "label": ""})
    return {"run": {"id": "", "phase": "planned", "running": False, "label": "Plan preview: nothing has run",
                    "preview": True},
            "rows": [{"id": "row:0", "label": "Steps at once", "within": ""},
                     {"id": "row:1", "label": "Work step", "within": ""}],
            "loops": [], "nodes": nodes, "edges": edges, "version": "steps-at-once"}


# Steps run at once are said as steps: the toolbar folds "steps" and the key's line for them
# says they run at once, never that a helper was asked; a graph of helpers keeps its words.
def test_steps_at_once_are_steps_in_the_toolbar_and_the_key(served, tmp_path):
    page = _blank(served, tmp_path)
    said = "const b = document.querySelector('#gbox [id$=graph-helpers]');" \
           " return {button: b.textContent, label: b.getAttribute('aria-label')," \
           " key: [...document.querySelectorAll('#gbox [data-line]')].map(s => s.textContent)}"
    try:
        _mount(page, "steps", _steps_at_once())
        page.js("const d = document.querySelector('#gbox details'); if (d) d.open = true; return 1")
        steps = page.js(said)
        _shot(page, "steps-at-once-toolbar-key-synthetic.png", scroll_to_graph=False)
        page.js("document.querySelector('#gbox [id$=graph-helpers]').click(); await new Promise(r => setTimeout(r, 150)); return 1")
        folded = page.js(said)
        page.js("HaskapGraph.unmount && HaskapGraph.unmount('steps'); document.getElementById('gbox').textContent = ''; return 1")
        _mount(page, "helpers", synthetic(2, 2, helpers=2))
        helpers = page.js(said)
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert (steps["button"], folded["button"]) == ("Collapse steps", "Expand steps"), (steps, folded)
    assert "helper" not in steps["label"] and "Steps run at once" in steps["key"], steps
    assert "Asked a helper" not in steps["key"] + folded["key"], (steps, folded)
    assert helpers["button"] == "Collapse helpers" and "Asked a helper" in helpers["key"], helpers


# The "More" buttons at the edges of the view never cover drawn words, and no card where the
# view has room: on a desktop and a phone, at the first view and zoomed in, and moved with the
# buttons themselves. Only a phone zoomed in so far that cards fill every edge may have a button
# over a card's empty part (its arrow alone), never over its words.
@pytest.mark.parametrize("size,zooms", [((1280, 900), 3), ((390, 844), 2)], ids=["desktop", "phone"])
def test_the_more_buttons_never_cover_words_or_a_card_where_there_is_room(served, tmp_path, size, zooms):
    page = _blank(served, tmp_path, size=size)
    covered = """const over = (sel, name) => [...document.querySelectorAll(sel)].map(e => [name(e), e.getBoundingClientRect()]).filter(([n, b]) => b.width);
        const cards = over('#gbox .g-node[data-node] .g-card', e => e.closest('[data-node]').dataset.node);
        const words = over('#gbox svg text', e => '"' + e.textContent + '"').filter(([n]) => n !== '""');
        const out = {cards: [], words: [], tight: []};
        for (const m of document.querySelectorAll('#gbox .g-more:not([hidden])')) { const r = m.getBoundingClientRect();
          const hit = ([n, b]) => r.left < b.right && r.right > b.left && r.top < b.bottom && r.bottom > b.top;
          out.cards.push(...cards.filter(hit).map(([n]) => m.dataset.dir + ' over ' + n));
          out.words.push(...words.filter(hit).map(([n]) => m.dataset.dir + ' over ' + n));
          if (!/More/.test(m.textContent)) out.tight.push(m.dataset.dir); }
        out.shown = [...document.querySelectorAll('#gbox .g-more:not([hidden])')].map(m => m.dataset.dir);
        return out"""
    try:
        page.js(f"document.getElementById('gbox').style.width = '{min(size[0], 1000) - 20}px'; return 1")
        _mount(page, "more", synthetic(6, 4, helpers=3))
        seen, shown = {}, set()
        for zoom in range(zooms):
            if zoom:
                page.js("document.querySelector('#gbox [id$=graph-zoom-in]').click(); await new Promise(r => setTimeout(r, 120)); return 1")
            seen[zoom] = {"cards": [], "words": []}
            for move in ("right", "right", "down", "left", "down", "right", "left", "left"):
                got = page.js(covered)
                seen[zoom]["cards"] += [c for c in got["cards"] if c.split(" ")[0] not in got["tight"]] \
                    if size[0] < 640 and zoom else got["cards"]
                seen[zoom]["words"] += got["words"]
                shown |= set(got["shown"])
                page.js(f"const b = document.querySelector('#gbox [data-part=graph-more-{move}]');"
                        " if (b && !b.hidden) b.click(); await new Promise(r => setTimeout(r, 120)); return 1")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert shown >= {"left", "right"}, shown
    assert all(v == {"cards": [], "words": []} for v in seen.values()), seen
