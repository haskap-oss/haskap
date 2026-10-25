# tests/ui/test_documentation_graph.py
# Purpose: Checks that the workflow graphs draw the Documentation role and keep their
#   padding, bounded zoom and 300-DPI export.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_documentation_node.py (_preview, _shot).
#
# In a real Chrome, the Implementation preview draws Documentation as its own stage
# between the build and the tests, and the Long-horizon preview draws it under each
# build state; both graphs keep their padding, their bounded zoom and a complete 300-DPI
# export with the Documentation card in it.
# The previews are the real Library page and its real POST /api/plan/graph; nothing
# runs. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import base64
import io
import json
import struct
import time

import pytest

from tests.support import graph_fit, signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_graph_browser import served  # noqa: F401 - fixture used by name
from tests.ui.test_graph_modal import _png_chunks
from tests.ui.test_graph_view import _fit_margin, _limits_hold, _wheel

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("documentation-graph")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# Opens a signed-in Chrome page of the given size on the Workflows view and opens the
# preview graph of workflow `bid`.
# Returns: the Page, once the graph's first card is drawn; the caller closes it.
def _preview(served, tmp_path, bid: str, size: str) -> Page:  # noqa: F811
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    signin.open_signed_in(page, served["base"], "/#workflows", session=served["session"])
    page.js(f"await until(() => document.getElementById('graph-{bid}'), 30000); await document.fonts.ready;"
            " return 1")
    page.click(f"#graph-{bid}")
    page.js("await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);"
            " await new Promise(r => setTimeout(r, 500)); return 1", timeout=60)
    return page


# Returns the id, text and on-screen size of every graph card whose text mentions
# Documentation.
def _doc_nodes(page) -> list[dict]:
    return page.js("""return [...document.querySelectorAll('#plan-graph-host .g-node[data-node]')]
        .filter(n => /Documentation/.test(n.textContent)).map(n => {
          const r = n.getBoundingClientRect();
          return {id: n.dataset.node, text: n.textContent, w: r.width, h: r.height}; })""")


# Exports graph `key` through HaskapGraph.exportPng without downloading it.
# Returns: the export's metadata (without the image) and the PNG bytes.
def _export(page, key: str) -> tuple[dict, bytes]:
    meta = page.js(f"""const r = await HaskapGraph.exportPng({json.dumps(key)}, {{download: false}});
        const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
        for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
        delete r.blob; r.png = btoa(s); return r""", timeout=120)
    return meta, base64.b64decode(meta.pop("png"))


# Takes a screenshot named `name` after a short settle, only when HASKAP_TEST_SHOTS is
# set.
def _shot(page, name):
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / name)


# Documentation cards are drawn (one stage in Implementation, three in Long-horizon),
# and the graph fits with padding, zoom stays bounded and the export is a whole,
# untruncated 300-DPI PNG with clear edges.
# Implementation at desktop 1440x900 and phone 390x844, Long-horizon at desktop.
@pytest.mark.parametrize("bid,size", [("implement", "desktop"), ("implement", "phone"),
                                      ("long-horizon", "desktop")])
def test_the_documentation_role_is_drawn_and_the_graph_keeps_padding_zoom_and_export(
        served, tmp_path, bid, size):  # noqa: F811
    from PIL import Image

    page = _preview(served, tmp_path, bid, size)
    key = f"plan:workflow:{bid}"
    try:
        docs = _doc_nodes(page)
        page.click("#plan-graph-host [id$=graph-fit]")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        fit = page.js(f"return HaskapGraph.state({key!r})")
        # Whole (when Fit showed a readable part, through the overview's "Whole graph").
        page.js(graph_fit.whole("document.querySelector('#plan-graph-host .g-host')")
                + " await new Promise(r => setTimeout(r, 300)); return 1")
        margin = _fit_margin(page, "#plan-graph-host")
        _shot(page, f"graph-{bid}-documentation-{size}-preview.png")
        x, y = page.js("const r = document.querySelector('#plan-graph-host .g-canvas svg')"
                       ".getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]")
        _wheel(page, x, y, 600, times=15)
        out = _limits_hold(page, key)
        _wheel(page, x, y, -600, times=25)
        inn = _limits_hold(page, key)
        meta, png = _export(page, key)
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert docs, "the Documentation role is drawn"
    if bid == "long-horizon":
        # One under each build state (an increment, its repair, the final repair).
        assert len(docs) == 3 and all(d["id"].endswith(":documentation") for d in docs), docs
    else:
        assert [d["id"] for d in docs] == ["agent:documentation"], docs
    assert all(d["w"] > 40 and d["h"] > 20 for d in docs)
    # Fit: whole, or a readable part.
    assert fit["fit"] == "whole" or (fit["fit"] == "readable" and fit["t"]["k"] >= fit["read"] - 1e-6), fit
    # Padding: room between the drawing and every edge of the canvas, the whole graph shown.
    assert min(margin.values()) >= 8, margin
    # Bounded zoom both ways, the graph never pushed out of view.
    assert abs(out["k"] - out["kMin"]) < 1e-6 and out["inZoom"], out
    assert abs(inn["k"] - inn["kMax"]) < 1e-6 and inn["inZoom"], inn
    # The export: every card (the Documentation one among them), whole words,
    # 300 DPI, nothing against the edges.
    assert any(w and w[0] == "Documentation" for w in meta["texts"].values()), meta["texts"]
    assert not any(t.endswith("…") for ws in meta["texts"].values() for t in ws)
    chunks = _png_chunks(png)
    assert all(ok for _, _, ok in chunks)
    assert [d for k, d, _ in chunks if k == b"pHYs"] == [struct.pack(">IIB", 11811, 11811, 1)]
    im = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = im.size
    bg, edge = im.getpixel((2, 2)), 30
    for box in ((0, 0, w, edge), (0, h - edge, w, h), (0, 0, edge, h), (w - edge, 0, w, h)):
        strip = im.crop(box)
        assert all(max(abs(p[i] - bg[i]) for i in range(3)) <= 6
                   for p in strip.get_flattened_data()), box
    if SHOTS.name:
        (SHOTS / f"graph-{bid}-documentation-export-300dpi-preview.png").write_bytes(png)
