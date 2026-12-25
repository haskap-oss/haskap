# tests/ui/test_pdf_viewer.py
# Purpose: Checks the Results tab's PDF viewer (harness.ui.pdf_view, harness/ui/pdf_frame/,
#   page/results.js): the vendored pdf.js files are exactly the pinned ones (sha256, from the npm
#   tarball its integrity names) with their licence, and pdf.js's scripting sandbox is not among
#   them; the frame is served sandboxed (an opaque origin, only its own scripts, no worker, no
#   request anywhere, cross-origin readable for its module scripts); a changed file or a name
#   outside its table is not served; and in Chrome a PDF result (one that carries a script and a
#   web link) is drawn in the sealed frame from bytes the page sent it, with nothing its policy
#   had to refuse, while a file that is not a PDF says so, each with its download beside it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.ui import pdf_view
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_catalog_and_results import raw, ui  # noqa: F401 - the fixture

ROOT = Path(__file__).resolve().parents[2]


# Returns: A PDF of n pages, each with a red box and a line of text, a link to a web address and
#   (on the document) a script to run when it opens: neither may do anything in the viewer.
def pdf(n: int = 2) -> bytes:
    page_ids = [5 + 3 * i for i in range(n)]
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R /OpenAction 4 0 R >>",
            2: b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % p for p in page_ids)
               + b"] /Count %d >>" % n,
            3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            4: b"<< /S /JavaScript /JS (app.alert\\('opened'\\)) >>"}
    for i, p in enumerate(page_ids):
        body = b"1 0 0 rg 72 300 300 300 re f BT /F1 24 Tf 72 700 Td (Haskap page %d) Tj ET" % (i + 1)
        objs[p] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                   b"/Resources << /Font << /F1 3 0 R >> >> /Annots [%d 0 R] >>" % (p + 1, p + 2))
        objs[p + 1] = b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream"
        objs[p + 2] = (b"<< /Type /Annot /Subtype /Link /Rect [72 300 372 600] /Border [0 0 0] "
                       b"/A << /S /URI /URI (https://example.invalid/) >> >>")
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    at = {}
    for k in sorted(objs):
        at[k] = out.tell()
        out.write(b"%d 0 obj\n" % k + objs[k] + b"\nendobj\n")
    xref = out.tell()
    size = max(objs) + 1
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for k in range(1, size):
        out.write(b"%010d 00000 n \n" % at[k])
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref))
    return out.getvalue()


# The vendored files are the pinned ones, from the tarball its integrity names; the licence is
# kept beside them; pdf.js's scripting sandbox is not there.
def test_the_vendored_pdfjs_files_are_the_pinned_ones():
    vendor = pdf_view.FRAME / pdf_view.PDFJS
    pins = json.loads((vendor / "PINS.json").read_text(encoding="utf-8"))
    assert (pins["package"], pins["version"], pins["licence"]) == ("pdfjs-dist", "6.4.299",
                                                                   "Apache-2.0")
    assert pins["tarball"] == "https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-6.4.299.tgz"
    assert pins["integrity"].startswith("sha512-")
    assert pdf_view.altered() == []
    assert "Apache License" in (vendor / "LICENSE").read_text(encoding="utf-8")
    on_disk = {p.relative_to(vendor).as_posix() for p in vendor.rglob("*") if p.is_file()}
    assert on_disk == set(pins["files"]) | {"PINS.json"}
    assert not any("sandbox" in name for name in on_disk)
    notices = Path(__file__).resolve().parents[2] / "THIRD_PARTY_NOTICES.md"
    assert "harness/ui/pdf_frame" in notices.read_text(encoding="utf-8")


# The frame is served with its sandboxing policy (no same origin, no worker, no request
# anywhere), readable cross-origin for its module scripts; names outside its table (the
# licence and the pins too) are not served, nor is a pinned file whose bytes changed.
def test_the_pdf_frame_is_served_sandboxed_and_only_as_pinned(ui, monkeypatch, tmp_path):  # noqa: F811
    status, h, body = raw(ui, "GET", "/pdf-frame/index.html", session=False)
    assert status == 200 and b"viewer.js" in body and b"<script>" not in body
    csp = h["Content-Security-Policy"]
    assert csp == pdf_view.POLICY and csp.startswith("sandbox allow-scripts;")
    for part in ("default-src 'none'", "script-src 'self';", "worker-src 'none'",
                 "connect-src 'none'", "form-action 'none'", "frame-ancestors 'self'"):
        assert part in csp, part
    assert "allow-same-origin" not in csp and "unsafe-eval" not in csp
    assert h["Access-Control-Allow-Origin"] == "*" and h["X-Frame-Options"] == "SAMEORIGIN"
    assert h["X-Content-Type-Options"] == "nosniff"
    status, h, _b = raw(ui, "GET", "/pdf-frame/pdfjs-6.4.299/pdf.min.mjs")
    assert status == 200 and h["Content-Type"] == "text/javascript"
    assert h["Content-Security-Policy"] == pdf_view.POLICY
    for bad in ("../pdf_view.py", "pdfjs-6.4.299/PINS.json", "pdfjs-6.4.299/LICENSE",
                "pdfjs-6.4.299/pdf.sandbox.min.mjs", "pdfjs-6.4.299/../viewer.js", "nope.js", ""):
        assert raw(ui, "GET", "/pdf-frame/" + bad)[0] == 404, bad
    copy = tmp_path / "f.mjs"
    copy.write_bytes(b"changed")
    pdf_view._CHECKED.clear()
    name = "pdfjs-6.4.299/pdf.min.mjs"
    real = pdf_view.files()
    monkeypatch.setattr(pdf_view, "files", lambda: {**real, name: (copy, "text/javascript",
                                                                 real[name][2])})
    assert pdf_view.frame_file(name) is None
    pdf_view._CHECKED.clear()


# Writes a run whose entry recorded a PDF result and a ".pdf" that is not one. Returns: the
#   run's folder.
def pdf_run(runs: Path, run_id: str = "run-p1") -> Path:
    from harness.record import events
    from tests.support import audit_fixture as af

    d = runs / run_id
    out = d / "loop" / "entries" / "x" / "outputs"
    out.mkdir(parents=True)
    files = {"paper.pdf": pdf(2), "broken.pdf": b"this is not a PDF"}
    for name, data in files.items():
        (out / name).write_bytes(data)
    outputs = [{"name": name.split(".")[0], "kind": "pdf",
                "path": f"loop/entries/x/outputs/{name}",
                "sha256": hashlib.sha256(data).hexdigest()} for name, data in files.items()]
    af.write(d, af.run_start(objective="translate"),
             events.AdapterFinished(ticket_id="T-1", state="translate",
                                    entry_id="pdf-math-translate", entry_point="translate",
                                    status="completed", outputs=outputs, problems=[],
                                    grant_id="g1"))
    return d


# Returns: How many pixels of the PNG in data are the PDF's red box (strongly red).
def _red(data: bytes) -> int:
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    return sum(1 for r, g, b in img.get_flattened_data() if r > 200 and g < 60 and b < 60)


# A PDF result is drawn in the sealed PDF frame from the bytes the page sent it (its red box is
# on the screen), its policy refused nothing (pdf.js asks for no worker, font or address), its
# script and link do nothing; a ".pdf" that is not one says so; each has its download.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_a_pdf_result_is_drawn_in_the_sealed_viewer(journey, tmp_path):
    import base64

    from tests.ui.test_entry_run_ui import _page

    pdf_run(journey["state"].runs_root)
    page = _page(journey, tmp_path)
    try:
        # Each result's card, as a run's Deliverables opens it (page/results.js resultCard).
        page.js("const p = document.createElement('div'); document.getElementById('thread').append(p);"
                " for (const x of (await api('/api/run/run-p1/results')).results) p.append(resultCard('run-p1', x));"
                " await until(() => document.querySelectorAll('[data-part=result-pdf][data-drawn]').length === 2, 60000);"
                " return 1")
        got = page.js("""return [...document.querySelectorAll('[data-part=result-pdf]')].map(f => ({
              drawn: f.dataset.drawn, refused: f.dataset.refused || '', sandbox: f.getAttribute('sandbox'),
              src: f.getAttribute('src'), viewer: f.closest('[data-part=result]').dataset.viewer,
              said: f.closest('.res-hold').parentElement.querySelector('[data-part=result-pdf-said]').innerText,
              download: f.closest('.res-hold').parentElement.querySelector('[data-part=result-download]').innerText}))""")
        paper, broken = got
        assert paper["drawn"] == "true", got
        assert paper["sandbox"] == "allow-scripts" and paper["src"] == "/pdf-frame/index.html"
        assert paper["viewer"] == "document" and "2 pages." in paper["said"]
        assert paper["download"] == "Download the PDF"
        assert broken["drawn"] == "false" and "not a readable PDF" in broken["said"], broken
        assert broken["download"] == "Download the PDF"
        # The first page is on the screen: its red box drawn in the frame.
        page.js("document.querySelector('[data-part=result-pdf]').scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        shot = base64.b64decode(page.call("Page.captureScreenshot")["result"]["data"])
        assert _red(shot) > 2000
        # Nothing was refused, the page is still the run's (no link followed), and no dialog
        # opened (one would have blocked the calls above).
        refused = page.js("return [...document.querySelectorAll('[data-part=result-pdf]')]"
                          ".map(f => f.dataset.refused || '').join(' ').trim()")
        assert refused == ""
        assert page.js("return location.hash") in ("", "#")
        assert not page.errors, page.errors
    finally:
        page.close()
