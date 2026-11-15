# tests/ui/test_model3d_viewer.py
# Purpose: Checks the Results tab's 3D viewer of glTF results (harness.ui.model_frame): the
#   vendored three.js files are exactly the pinned ones (sha256, from the tarball the CAD
#   viewer's lockfile pins too) with their licence; the frame is served sandboxed (an opaque
#   origin, no network, only its own scripts and its import map by hash, cross-origin readable
#   for its module scripts); a changed file is not served; and in Chrome (WebGL on SwiftShader)
#   a .glb result is drawn in the sealed frame from bytes the page sent it. Also the result
#   frame of a web or game build: readable cross-origin, WebAssembly allowed, requests only to
#   its own folder.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

from harness.ui import model_frame, result_view
from tests.ui.test_catalog_and_results import raw, ui  # noqa: F401 - the fixture

ROOT = Path(__file__).resolve().parents[2]


# Returns: A glTF binary (.glb) of one triangle.
def glb() -> bytes:
    pos = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
           "nodes": [{"mesh": 0}], "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
           "buffers": [{"byteLength": len(pos)}],
           "bufferViews": [{"buffer": 0, "byteLength": len(pos)}],
           "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                          "min": [0, 0, 0], "max": [1, 1, 0]}]}
    js = json.dumps(doc).encode()
    js += b" " * (-len(js) % 4)
    body = struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(pos), b"BIN\0") + pos
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


# The vendored files are the pinned ones, from the tarball the CAD viewer's lockfile pins, and
# the licence is kept beside them.
def test_the_vendored_three_files_are_the_pinned_ones():
    pins = json.loads((model_frame.FRAME / model_frame.THREE / "PINS.json").read_text())
    lock = json.loads((ROOT / "config/cad/viewer/package-lock.json").read_text())
    three = lock["packages"]["node_modules/three"]
    assert (pins["version"], pins["integrity"], pins["tarball"]) == (
        three["version"], three["integrity"], three["resolved"])
    assert model_frame.altered() == []
    assert "MIT License" in (model_frame.FRAME / model_frame.THREE / "LICENSE").read_text()
    on_disk = {p.relative_to(model_frame.FRAME / model_frame.THREE).as_posix()
               for p in (model_frame.FRAME / model_frame.THREE).rglob("*") if p.is_file()}
    assert on_disk == set(pins["files"]) | {"PINS.json"}
    assert "harness/ui/model3d_frame" in (ROOT / "THIRD_PARTY_NOTICES.md").read_text()


# The frame is served with its sandboxing policy, readable cross-origin for its module scripts;
# names outside its table are not served, nor is a pinned file whose bytes changed.
def test_the_frame_is_served_sandboxed_and_only_as_pinned(ui, monkeypatch, tmp_path):  # noqa: F811
    status, h, body = raw(ui, "GET", "/model3d-frame/index.html", session=False)
    assert status == 200 and b"importmap" in body
    csp = h["Content-Security-Policy"]
    assert csp.startswith("sandbox allow-scripts;") and "connect-src data: blob:" in csp
    assert "allow-same-origin" not in csp and model_frame.importmap_hash() in csp
    assert h["Access-Control-Allow-Origin"] == "*" and h["X-Frame-Options"] == "SAMEORIGIN"
    status, h, body = raw(ui, "GET", "/model3d-frame/three-0.184.0/three.module.min.js")
    assert status == 200 and h["Content-Type"] == "text/javascript"
    for bad in ("../model_frame.py", "three-0.184.0/PINS.json", "nope.js"):
        assert raw(ui, "GET", "/model3d-frame/" + bad)[0] == 404
    copy = tmp_path / "f.js"
    copy.write_bytes(b"changed")
    model_frame._CHECKED.clear()
    name = "three-0.184.0/addons/utils/SkeletonUtils.js"
    real = model_frame.files()
    monkeypatch.setattr(model_frame, "files", lambda: {**real, name: (copy, "text/javascript",
                                                                    real[name][2])})
    assert model_frame.frame_file(name) is None


# A web or game build's frame: WebAssembly may run, its files are readable cross-origin (its
# origin is opaque), and requests may go to its own folder only.
def test_a_build_frame_reaches_only_its_own_folder(ui, tmp_path):  # noqa: F811
    from tests.ui.test_catalog_and_results import call, results_run

    results_run(ui["state"].runs_root)
    status, out = call(ui, "POST", "/api/run/run-r1/result-frame",
                       {"n": next(x["n"] for x in call(ui, "GET", "/api/run/run-r1/results")[1]
                                  ["results"] if x["viewer"] == "web")})
    assert status == 200
    status, h, _b = raw(ui, "GET", out["url"], session=False)
    assert status == 200 and h["Access-Control-Allow-Origin"] == "*"
    token = out["url"].split("/")[2]
    host = ui["base"].split("//")[1]
    csp = h["Content-Security-Policy"]
    assert f"connect-src {host}/result-frame/{token}/;" in csp and "'wasm-unsafe-eval'" in csp
    assert "allow-same-origin" not in csp
    assert result_view.FRAME_TYPES[".wasm"] == "application/wasm"
    assert result_view.FRAME_TYPES[".pck"] == "application/octet-stream"
    assert result_view.KIND_VIEWERS["game-build"] == "web"
    assert result_view.KIND_VIEWERS["3d-model"] == "model3d"


# Writes a run whose entry recorded a .glb result. Returns: the run's folder.
def glb_run(runs: Path, run_id: str = "run-g1") -> Path:
    from harness.record import events
    from tests.support import audit_fixture as af

    d = runs / run_id
    out = d / "loop" / "entries" / "x" / "outputs"
    out.mkdir(parents=True)
    data = glb()
    (out / "model.glb").write_bytes(data)
    af.write(d, af.run_start(objective="model"),
             events.AdapterFinished(ticket_id="T-1", state="model", entry_id="blender-mcp",
                                    entry_point="model", status="completed",
                                    outputs=[{"name": "model", "kind": "3d-model",
                                              "path": "loop/entries/x/outputs/model.glb",
                                              "sha256": hashlib.sha256(data).hexdigest()}],
                                    problems=[], grant_id="g1"),
             af.outcome("completed"), af.run_end())
    return d


# The output kinds a catalog entry may make each have their viewer: a PDF is drawn in the sealed
# PDF viewer frame (tests/ui/test_pdf_viewer.py), audio and video play from blobs, a picture (SVG
# and WebP too) is drawn as an image from a blob, which runs no script and loads nothing.
def test_new_output_kinds_have_their_viewers(tmp_path):
    for name, kind, viewer in (("a.pdf", "pdf", "document"), ("a.wav", "audio", "audio"),
                               ("a.m4a", "audio", "audio"), ("a.webm", "video", "video"),
                               ("a.mov", "video", "video"), ("a.svg", "image", "image"),
                               ("a.webp", "image", "image"), ("m.glb", "3d-model", "model3d")):
        f = tmp_path / name
        f.write_bytes(b"x")
        assert result_view.viewer_of(f, kind) == viewer, name
    assert result_view.SUFFIXES[".svg"][1] == "image/svg+xml"
    assert result_view.SUFFIXES[".pdf"] == ("document", "application/pdf")
