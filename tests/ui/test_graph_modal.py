# tests/ui/test_graph_modal.py
# Purpose: Checks the graph's surroundings (stack.js openPlanGraph and graph.js) in
#   Chrome with real mouse, wheel and key events, at desktop and phone sizes.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/journeys/test_documentation_runs.py (_png_chunks), tests/ui/test_brand.py
#   (SHOTS), tests/ui/test_documentation_graph.py (_png_chunks),
#   tests/ui/test_team_review_graph.py (_png_chunks).
#
# The workflow preview dialog: a header, the graph's toolbar, its canvas and its key one
# under the other, none touching or clipped, with room inside the dialog and around it;
# one scroll owner (none needed on a desktop); the canvas takes the room, and the
# graph's text is readable when it opens. "Preview" is said once, and nothing else about
# it.
# The keyboard: the dialog opens from its button with Enter, Tab stays in it and every
# control shows its focus; Escape closes the details first, then full screen, then the
# dialog, and focus goes back to the button. A click on the backdrop closes it too. Full
# screen covers the window and comes back with Escape.
# Fit and the limits follow the dialog's size, the helper groups opening and closing,
# and HaskapGraph.refit (a round chosen): a view nobody moved is made again for the new
# bounds; one a person moved stays, within them. Zoom limits hold inside the dialog.
# Export graph to PNG of a large graph with nested helpers: every card and helper, every
# word whole (no ellipsis), nothing at the image's edges, 300 DPI in a valid pHYs chunk;
# the text is also read back with tesseract when it is installed.
# Run graphs are SIMULATED records (tests/support/graph_world.py); previews are the real
# POST /api/plan/graph. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import io
import json
import shutil
import struct
import subprocess
import time
import zlib

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_graph_browser import _key, served
from tests.ui.test_graph_view import _blank, synthetic

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

__all__ = ["served"]
SHOTS = shots_folder("graph-modal")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
TPL = "plan:workflow:implement"
TESSERACT = shutil.which("tesseract")


# Takes a screenshot named name after a short pause when HASKAP_TEST_SHOTS is set; does
# nothing otherwise.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)


# Opens a signed-in Chrome page of size size on the Workflows page, with media features
# emulated when given, and waits for workflow wid's graph button and the fonts.
# Returns: the Page.
def _workflows_page(served, tmp_path, size: str, media=None, wid: str = "implement") -> Page:
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    if media:
        page.call("Emulation.setEmulatedMedia", features=media)
    signin.open_signed_in(page, served["base"], "/#workflows", session=served["session"])
    page.js(f"await until(() => document.getElementById('graph-{wid}'), 30000); await document.fonts.ready; return 1")
    return page


# Opens workflow wid's preview (Build's by default) by a click or by Enter on the
# focused button, and waits until its graph is drawn.
def _open_preview(page, how: str = "click", wid: str = "implement") -> None:
    if how == "click":
        page.click(f"#graph-{wid}")
    else:
        page.js(f"document.getElementById('graph-{wid}').focus(); return 1")
        page.press("Enter")
    page.js("await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);"
            " await new Promise(r => setTimeout(r, 500)); return 1", timeout=60)


# Sends one Tab key press (Shift+Tab when shift) through the DevTools protocol.
def _tab(page, shift: bool = False) -> None:
    for kind in ("keyDown", "keyUp"):
        page.call("Input.dispatchKeyEvent", type=kind, key="Tab", code="Tab", windowsVirtualKeyCode=9,
                  modifiers=8 if shift else 0)


# Presses Escape and waits briefly.
def _escape(page) -> None:
    _key(page, "Escape", vk=27)
    page.js("await new Promise(r => setTimeout(r, 120)); return 1")


LAYOUT = """
const dlg = document.getElementById('plan-graph-dialog'), box = dlg.querySelector('.plan-box');
const R = e => { const r = e.getBoundingClientRect(); return {l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height}; };
const B = R(box), head = R(dlg.querySelector('.plan-top')), bar = R(dlg.querySelector('.g-bar')),
  canvas = R(dlg.querySelector('.g-canvas')), legend = R(dlg.querySelector('.g-host > .g-legend'));
const title = R(document.getElementById('plan-graph-title')), close = R(document.getElementById('plan-graph-close'));
// Every control in the dialog, wholly inside it and not on top of another.
const ctl = [...dlg.querySelectorAll('button, summary, li')].filter(e => e.getClientRects().length && !e.closest('.g-panel'));
const outside = ctl.filter(e => { const r = R(e); return r.l < B.l - 0.5 || r.r > B.r + 0.5 || r.t < B.t - 0.5 || r.b > B.b + 0.5; })
  .map(e => e.id || e.textContent);
const btns = ctl.filter(e => e.tagName === 'BUTTON').map(e => [e, R(e)]);
const overlaps = [];
for (let i = 0; i < btns.length; i++) for (let j = i + 1; j < btns.length; j++) {
  const [a, p] = btns[i], [b, q] = btns[j];
  if (p.l < q.r - 0.5 && q.l < p.r - 0.5 && p.t < q.b - 0.5 && q.t < p.b - 0.5) overlaps.push([a.textContent, b.textContent]);
}
// Who scrolls: an element whose content is taller or wider than it, and that may scroll.
const scrollers = [dlg, ...dlg.querySelectorAll('*')].filter(e => !e.closest('svg') && !e.closest('.g-panel')).filter(e => {
  const cs = getComputedStyle(e);
  const y = /(auto|scroll)/.test(cs.overflowY) && e.scrollHeight > e.clientHeight + 1;
  const x = /(auto|scroll)/.test(cs.overflowX) && e.scrollWidth > e.clientWidth + 1;
  return y || x; }).map(e => e.className || e.tagName);
const st = HaskapGraph.state(KEY), t = st.t, g = st.bounds;
const gw = (g.maxX - g.minX) * t.k, gh = (g.maxY - g.minY) * t.k;
return {B, head, bar, canvas, legend, title, close, outside, overlaps, scrollers, vw: innerWidth, vh: innerHeight,
  docOver: document.documentElement.scrollWidth > innerWidth,
  boxOverX: box.scrollWidth > box.clientWidth + 1,
  k: t.k, kFit: st.limits.kFit, fill: Math.max(gw / canvas.w, gh / canvas.h),
  said: (dlg.innerText.match(/preview|nothing has run|sends no|no model request/gi) || []).map(s => s.toLowerCase()),
  chip: dlg.querySelector('.g-status .g-chip').textContent};
"""


# Returns the zoom Fit would choose now for the graph key: the whole graph with its
# margin, at most 1.25, within the limits, or the readable zoom when that is too small
# to read.
def _fit_k(page, key: str) -> float:
    return page.js(f"""const st = HaskapGraph.state({json.dumps(key)}), L = st.limits;
        const whole = Math.min(L.kMax, Math.max(L.kMin, Math.min(L.kFit, 1.25)));
        return whole >= st.read - 1e-6 ? whole : Math.min(L.kMax, st.read)""")


# ------------------------------------------------------------------ export

# Splits a PNG file into its chunks.
# Returns: a list of (chunk type, data, CRC valid) tuples.
# Errors: AssertionError when the PNG signature is missing.
def _png_chunks(png: bytes) -> list[tuple[bytes, bytes, bool]]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    out, at = [], 8
    while at < len(png):
        n = struct.unpack(">I", png[at:at + 4])[0]
        kind, data = png[at + 4:at + 8], png[at + 8:at + 8 + n]
        crc = struct.unpack(">I", png[at + 8 + n:at + 12 + n])[0]
        out.append((kind, data, zlib.crc32(kind + data) & 0xFFFFFFFF == crc))
        at += 12 + n
    return out


LONG = {"agent:s0-0": "Lead Builder for the geometry kernel and its exporters",
        "helper:h0": "Builder helper (requested by Lead Builder for the STEP parser)",
        "helper:h1": "Research helper (requested by Builder helper for tolerances)",
        "helper:h5": "Builder helper (requested by Lead Builder for the mesh writer)"}


# The exported PNG of a large graph, made with helper groups shut and the view zoomed
# in, has every node and whole words, wider cards for long labels, a plain margin all
# round and 300 DPI in a valid pHYs chunk.
def test_a_large_graph_with_helpers_exports_whole_at_300_dpi(served, tmp_path):
    from PIL import Image

    data = synthetic(8, 3, helpers=6)
    for n in data["nodes"]:
        n["label"] = LONG.get(n["id"], n["label"])
        if n["kind"] == "helper":
            n["state"], n["planned"] = "working", False
            n["model"] = {"name": "GLM-5.3-Flash (Coding Plan)", "ref": "glm/flash"}
            n["connection"] = {"name": "GLM Coding Plan · subscription", "kind": "subscription"}
            n["progress"] = {"requests": 12, "tool_calls": 1234}
    data["edges"].append({"id": "rev", "from": "agent:s4-0", "to": "agent:s2-0", "kind": "revision", "state": "planned",
                          "label": "If a review asks for changes (up to 3 rounds), the builder revises"})
    page = _blank(served, tmp_path, size=(1440, 900))
    try:
        page.js("document.getElementById('gbox').style.height = '860px'; return 1")
        page.js(f"window.__h = HaskapGraph.mountGraph(document.getElementById('gbox'), {json.dumps(data)},"
                " {key: 'big', fill: false}); await new Promise(r => setTimeout(r, 300));"
                " document.querySelector('#gbox [id$=graph-helpers]').click();"
                " for (let i = 0; i < 8; i++) document.querySelector('#gbox [id$=graph-zoom-in]').click();"
                " await new Promise(r => setTimeout(r, 100)); return 1")
        on_screen = page.js("""return {collapsed: HaskapGraph.state('big').collapsed.length,
            short: [...document.querySelectorAll('#gbox .g-node text')].filter(t => t.textContent.endsWith('…')).length}""")
        meta = page.js("""const r = await HaskapGraph.exportPng('big', {download: false});
            const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
            for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
            delete r.blob; r.png = btoa(s); return r""", timeout=120)
        assert page.errors == [], page.errors
    finally:
        page.close()
    import base64

    png = base64.b64decode(meta.pop("png"))
    # The screen shortened words and shut the groups; the file has neither.
    assert on_screen["collapsed"] >= 1 and on_screen["short"] >= 1, on_screen
    ids = {n["id"] for n in data["nodes"]}
    assert set(meta["texts"]) == ids and meta["nodes"] == len(ids)
    for n in data["nodes"]:
        words = meta["texts"][n["id"]]
        assert words[0] == n["label"], (n["id"], words)
        assert not any(w.endswith("…") for w in words), (n["id"], words)
        if n["kind"] == "helper":
            assert "GLM-5.3-Flash (Coding Plan)" in words and "Working · 1234 tools" in words, words
    # The long ones drawn on wider cards (their words inside them), the rest as on screen.
    for nid in LONG:
        assert meta["size"][nid][0] > (220 if nid.startswith("agent") else 204), (nid, meta["size"][nid])
    assert meta["size"]["agent:s7-2"][0] == 220
    assert data["edges"][-1]["label"] in meta["edgeLabels"]
    chunks = _png_chunks(png)
    assert all(ok for _, _, ok in chunks)
    w, h = struct.unpack(">II", chunks[0][1][:8])
    assert chunks[0][0] == b"IHDR" and chunks[1][0] == b"pHYs" and (w, h) == (meta["width"], meta["height"])
    phys = [d for k, d, _ in chunks if k == b"pHYs"]
    assert phys == [struct.pack(">IIB", 11811, 11811, 1)]
    im = Image.open(io.BytesIO(png)).convert("RGB")
    assert abs(Image.open(io.BytesIO(png)).info["dpi"][0] - 300) < 0.01
    assert meta["minTextPt"] >= 8
    # Nothing clipped: a margin of plain background all round the drawing.
    bg = im.getpixel((2, 2))
    edge = 40
    for box in ((0, 0, w, edge), (0, h - edge, w, h), (0, 0, edge, h), (w - edge, 0, w, h)):
        strip = im.crop(box)
        assert all(max(abs(p[i] - bg[i]) for i in range(3)) <= 6 for p in strip.get_flattened_data()), box
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        (SHOTS / "graph-export-300dpi-large-helpers-synthetic.png").write_bytes(png)
    if TESSERACT:
        out = subprocess.run([TESSERACT, "stdin", "stdout", "--psm", "11"], input=png, capture_output=True,
                             timeout=300, check=False).stdout.decode(errors="replace")
        flat = " ".join(out.split())
        for words in ("STEP parser", "mesh writer", "tolerances", "geometry kernel"):
            assert words in flat, (words, flat[:2000])


# ------------------------------------------------------------------ drawing

CLEAR = """
const host = document.querySelector(SCOPE), R = e => e.getBoundingClientRect();
const cards = [...host.querySelectorAll('.g-node .g-card')].map(R);
const hit = (a, b, m = 0) => a.left < b.right - m && b.left < a.right - m && a.top < b.bottom - m && b.top < a.bottom - m;
// Words on connectors and group headers: never under a card, never on each other.
const words = [...host.querySelectorAll('.g-elabel, .g-chead')].filter(t => t.textContent);
const under = words.filter(t => cards.some(c => hit(R(t), c, 1))).map(t => t.textContent);
const onEach = [];
for (let i = 0; i < words.length; i++) for (let j = i + 1; j < words.length; j++)
  if (hit(R(words[i]), R(words[j]), 1)) onEach.push([words[i].textContent, words[j].textContent]);
// No connector runs along the rounds' border (crossing it is entering or leaving).
const along = [];
for (const loop of host.querySelectorAll('rect.g-loop')) {
  const x0 = +loop.getAttribute('x'), y0 = +loop.getAttribute('y'), x1 = x0 + +loop.getAttribute('width'), y1 = y0 + +loop.getAttribute('height');
  for (const p of host.querySelectorAll('path.g-edge[data-edge]')) {
    let run = 0, worst = 0;
    for (let s = 0, L = p.getTotalLength(); s <= L; s += 4) {
      const q = p.getPointAtLength(s);
      const on = ((Math.abs(q.y - y0) < 3 || Math.abs(q.y - y1) < 3) && q.x > x0 && q.x < x1)
        || ((Math.abs(q.x - x0) < 3 || Math.abs(q.x - x1) < 3) && q.y > y0 && q.y < y1);
      run = on ? run + 1 : 0; worst = Math.max(worst, run);
    }
    if (worst > 6) along.push([p.dataset.edge, worst]);
  }
}
// No connector through a stage's or the rounds' name.
const names = [...host.querySelectorAll('.g-row-label, .g-loop-label')];
const ctm = host.querySelector('svg .g-vp').getScreenCTM();
const through = [];
for (const p of host.querySelectorAll('path.g-edge[data-edge]')) {
  for (let s = 0, L = p.getTotalLength(); s <= L; s += 3) {
    const q = p.getPointAtLength(s), x = ctm.a * q.x + ctm.e, y = ctm.d * q.y + ctm.f;
    const nm = names.find(t => { const r = R(t); return x > r.left && x < r.right && y > r.top && y < r.bottom; });
    if (nm) { through.push([p.dataset.edge, nm.textContent]); break; }
  }
}
return {under, onEach, along, through, words: words.length};
"""

