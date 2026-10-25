# tests/ui/test_model_viewer.py
# Purpose: Checks the run page's Model view (Files tab) of a CAD run in Chrome: the candidate's model in 3D turned,
#   isolated and cut with keyboard-reachable controls at desktop and phone sizes, downloads of the bound exports, and
#   evidence of an older candidate marked as such after a revision.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The model and its exports are real (Haskap's CAD driver on the installed CAD tools:
# tests/support/cad_review_world.py); the viewer data is made by the CAD kernel from the bound
# export and drawn by three-cad-viewer in the page's model frame (SwiftShader, no GPU). The
# reviewer's capture is made with the reviewer's tool from SCRIPTED calls (a stand-in for a
# reviewer model, not visual reasoning). No provider is contacted. Without the CAD tools these
# tests skip (they fail with HASKAP_CAD_TESTS=required).

from __future__ import annotations

import hashlib
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tests.support import cad_review_world as world
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

ROOT = Path(__file__).resolve().parents[2]
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
SHOTS = shots_folder("model-view")
# WebGL without a GPU.
GL = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader")
READY = """await until(() => /^Shown:/.test((document.querySelector('[data-part=model-status]') || {}).textContent || ''), 60000);
  await document.fonts.ready; return 1"""


# A UI server over a CAD world's run (its records' root).
# Returns: {"base", "session", "run_dir"}; the caller stops srv.
def _serve(tmp_path, w):
    from harness.config import load_config
    from harness.ui import server

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={
        "runs_root": w.run_dir.parent, "archive_root": tmp_path / "archive", "copy_root": w.copy.parent})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    return srv, {"base": base, "session": signin.owner_session(base), "run_dir": w.run_dir}


# GETs path from the UI server with the session.
# Returns: (status, the body's bytes).
def _raw(ui, path: str) -> tuple[int, bytes]:
    req = urllib.request.Request(ui["base"] + path, headers={signin.HEADER: ui["session"]})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


# The download URL of file rel of the CAD check record key, asked as candidate commit's.
def _dl(key: str, commit: str, rel: str) -> str:
    from urllib.parse import urlencode

    return "/api/run/run-1/model/download?" + urlencode({"record": key, "commit": commit, "path": rel})


# Keeps a reviewer's capture and a measurement of candidate c, made with the reviewer's tool from
# scripted calls, in a call folder of the run's loop records.
def _review(w, c, name: str) -> None:
    from harness.agents import cad_view_tool as cvt

    ex = cvt.CadViewExecutor(cvt.review_params(w.run_dir, c, w.run_dir / "loop" / "artifacts" / name))
    ex.images = True
    try:
        for a in (cvt.HaskapCadViewAction(op="view", view="iso"),
                  cvt.HaskapCadViewAction(op="capture", name="whole model", note="iso view"),
                  cvt.HaskapCadViewAction(op="measure", what="distance", a="lid", b="pin")):
            assert not ex(a).is_error
    finally:
        ex.close()


# At desktop and phone sizes, the Files tab of a CAD run shows the current candidate's model in
# 3D with its measurements; the view is turned, a part isolated and the model cut with the page's
# own controls through the keyboard (focus and Enter, arrow keys on the section's list), and the
# status line says what is shown; the frame fits its place and the page does not scroll sideways.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_model_view_turns_isolates_and_cuts_the_candidate_with_the_keyboard(cad, tmp_path, size):
    w = world.make(tmp_path, holes=(3.5,))
    world.check(w, w.cands[0])
    srv, ui = _serve(tmp_path, w)
    from tests.support.browser import Page

    page = Page(tmp_path / f"chrome-{size}", *SIZES[size], extra_args=GL)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/files")
        page.js(READY)
        first = page.js("""await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          const s = document.querySelector('[data-part=model-view]');
          const f = s.querySelector('iframe.mdl-frame'), cv = f.contentDocument.querySelector('canvas');
          return {text: s.innerText, status: s.querySelector('[data-part=model-status]').textContent,
                  frame: [f.clientWidth, f.clientHeight], canvas: [cv.clientWidth, cv.clientHeight],
                  stale: !!s.querySelector('[data-part=model-stale]')}""")
        # By keyboard: the Top view, isolate the lid, then a cut across Y.
        steps = []
        for selector in ("[data-part=model-view-top]", "[data-part=model-part][data-name=lid] [data-part=model-isolate]"):
            page.js(f"document.querySelector('{selector}').focus(); return 1")
            page.press("Enter")
            steps.append(page.js("""await new Promise(r => setTimeout(r, 400));
              return document.querySelector('[data-part=model-status]').textContent"""))
        page.js("document.querySelector('[data-part=model-section-axis]').focus(); return 1")
        page.press("ArrowDown")
        page.press("ArrowDown")
        steps.append(page.js("""await until(() => /Cut across Y/.test(document.querySelector('[data-part=model-status]').textContent), 10000);
          return document.querySelector('[data-part=model-status]').textContent"""))
        # Every part again, seen from the back, closer: the cut through the pin and the lid.
        for selector in ("[data-part=model-show-all]", "[data-part=model-view-rear]",
                         "[data-part=model-zoom-in]", "[data-part=model-zoom-in]"):
            page.js(f"document.querySelector('{selector}').focus(); return 1")
            page.press("Enter")
        steps.append(page.js("""await new Promise(r => setTimeout(r, 600));
          document.querySelector('[data-part=model-view]').scrollIntoView({block: 'start'});
          return document.querySelector('[data-part=model-status]').textContent"""))
        if SHOTS.parts:
            page.shot(SHOTS / f"model-cut-{size}-real-model.png")
        end = page.js("return {overflow: document.documentElement.scrollWidth > innerWidth + 1}")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert not first["stale"] and "Candidate cand-1" in first["text"], first["text"]
    assert first["status"] == "Shown: base, lid, pin.", first
    # The measurements are the CAD check's, of this candidate.
    assert "Measurements of candidate cand-1 (exact, from the CAD kernel)" in first["text"]
    # The 3D view fills its frame (drawn at the frame's size, not a default one).
    assert first["canvas"] == first["frame"] and first["frame"][0] > 250, first
    assert steps[0] == "Shown: base, lid, pin.", steps
    assert steps[1] == "Shown: lid; hidden: base, pin.", steps
    assert steps[2].startswith("Shown: lid; hidden: base, pin. Cut across Y at "), steps
    assert steps[3] == "Shown: base, lid, pin. Cut across Y at 20 mm.", steps
    assert not end["overflow"]


# After a revision, a model, its measurements, its files and a reviewer's capture of the earlier
# candidate are marked "Older candidate" and never shown as the current candidate's; once the CAD check has
# the revised candidate's model, that one is shown and the earlier capture stays marked.
def test_evidence_of_an_older_candidate_is_marked_stale_after_a_revision(cad, tmp_path):
    w = world.make(tmp_path, holes=(3.5, 4.5))
    first, revised = w.cands
    world.check(w, first)
    _review(w, first, "round-1-review")
    srv, ui = _serve(tmp_path, w)
    from tests.support.browser import Page

    url = "/api/run/run-1/model?candidate=" + revised["id"]
    page = Page(tmp_path / "chrome", *SIZES["desktop"], extra_args=GL)
    try:
        before = signin.call(ui["base"], url, session=ui["session"])[1]
        signin.open_signed_in(page, ui, "/#run/run-1/files")
        page.js(READY)
        shown = page.js("""const s = document.querySelector('[data-part=model-view]');
          for (const d of s.querySelectorAll('details')) d.open = true;
          await new Promise(r => setTimeout(r, 300));
          return {banner: (s.querySelector('[data-part=model-stale]') || {}).textContent || '',
                  tags: s.querySelectorAll('[data-part=model-stale-tag]').length,
                  capture: (s.querySelector('[data-part=model-capture]') || {}).innerText || '',
                  files: !!s.querySelector('[data-part=model-downloads] [data-part=model-stale-tag]')}""")
        if SHOTS.parts:
            page.js("document.querySelector('[data-part=model-view]').scrollIntoView({block: 'start'}); return 1")
            page.shot(SHOTS / "model-older-candidate-desktop-real-model.png")
        world.check(w, revised)
        after = signin.call(ui["base"], url, session=ui["session"])[1]
        # The earlier candidate's files are never served as the revised candidate's.
        cross = _raw(ui, _dl(before["model"]["key"], revised["commit"], "exports/assembly.step"))[0]
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert before["state"] == "stale" and before["model"]["label"] == first["id"], json.dumps(before)[:400]
    assert [c["stale"] for c in before["captures"]] == [True] and before["captures"][0]["candidate"] == first["id"]
    assert [m["stale"] for m in before["measurements"]] == [True]
    assert "Older candidate" in shown["banner"] and first["id"] in shown["banner"] and revised["id"] in shown["banner"]
    assert shown["tags"] >= 3 and "Older candidate" in shown["capture"], shown
    assert shown["files"], shown
    assert cross == 404
    assert after["state"] == "current" and after["model"]["label"] == revised["id"]
    assert after["others"] == [{"key": first["commit"][:12], "label": first["id"], "state": "passed"}]
    assert [c["stale"] for c in after["captures"]] == [True]


# The Model view offers the files the CAD check bound to the current candidate (the named
# multi-body assembly.step, one STEP file per part and assembly.json; no other format) and the
# page saves each one as the record holds it. The download
# route serves only a file the record lists, only for the commit the record is bound to, and
# nothing once a file changed after the check. After a restart the same files are offered, and
# the assembly manifest keeps the names, hierarchy, units, transforms and candidate.
def test_the_model_view_downloads_the_exports_bound_to_its_candidate(cad, tmp_path):
    w = world.make(tmp_path, holes=(3.5,))
    (c,) = w.cands
    folder = world.check(w, c)
    files = json.loads((folder / "validation.json").read_text())["files"]
    srv, ui = _serve(tmp_path, w)
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", *SIZES["desktop"], extra_args=GL)
    try:
        view = signin.call(ui["base"], "/api/run/run-1/model?candidate=cand-1&commit=" + c["commit"],
                           session=ui["session"])[1]
        key = view["model"]["key"]
        got = {d["path"]: _raw(ui, _dl(key, c["commit"], d["path"])) for d in view["model"]["downloads"]}
        signin.open_signed_in(page, ui, "/#run/run-1/files")
        page.js(READY)
        saved = page.js("""const s = document.querySelector('[data-part=model-downloads]');
          s.open = true; const rows = [...s.querySelectorAll('[data-part=model-download]')];
          let made = null, blob = null; const url = URL.createObjectURL.bind(URL);
          URL.createObjectURL = b => { blob = b; return url(b); };
          HTMLAnchorElement.prototype.click = function(){ made = {name: this.download}; };
          rows.find(r => r.dataset.path === 'exports/assembly.step').querySelector('button').click();
          await until(() => made, 20000);
          return {text: s.innerText, rows: rows.map(r => r.dataset.path), name: made.name, bytes: blob.size,
                  stale: s.querySelectorAll('[data-part=model-stale-tag]').length}""")
        if SHOTS.parts:
            page.js("document.querySelector('[data-part=model-downloads]').scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / "model-downloads-desktop-real-model.png")
        assert not page.errors, page.errors
        # Haskap restarted: a new server over the same records offers the same files.
        srv.shutdown()
        srv.server_close()
        srv, ui = _serve(tmp_path, w)
        again = signin.call(ui["base"], "/api/run/run-1/model?candidate=cand-1&commit=" + c["commit"],
                            session=ui["session"])[1]["model"]
        manifest = _raw(ui, _dl(again["key"], c["commit"], "exports/assembly.json"))
        refused = [_raw(ui, _dl(key, "0" * 40, "exports/assembly.step"))[0],
                   _raw(ui, _dl(key, c["commit"], "validation.json"))[0],
                   _raw(ui, _dl(key, c["commit"], "views/iso.png"))[0],
                   _raw(ui, _dl(key, c["commit"], "exports/../validation.json"))[0]]
        (folder / "exports" / "parts" / "lid.step").write_text("altered after the check\n")
        after = _raw(ui, _dl(key, c["commit"], "exports/assembly.step"))[0]
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    want = {"exports/assembly.step", "exports/parts/base.step", "exports/parts/lid.step",
            "exports/parts/pin.step", "exports/assembly.json"}
    assert set(got) == want, sorted(got)
    for rel, (status, body) in got.items():
        assert status == 200 and hashlib.sha256(body).hexdigest() == files[rel], rel
    assert set(saved["rows"]) == want and saved["stale"] == 0, saved
    assert saved["name"] == "cand-1-assembly.step", saved
    assert saved["bytes"] == len(got["exports/assembly.step"][1])
    assert "mesh" not in saved["text"].lower() and "assembly.json" in saved["text"], saved["text"]
    assert refused == [404, 404, 404, 404], refused
    assert after == 404
    # After the restart: the same files, and the assembly manifest as the check bound it: the
    # part names, their parent, the units, each part's transform and the candidate.
    assert again["key"] == key and [d["path"] for d in again["downloads"]] == \
        [d["path"] for d in view["model"]["downloads"]], again
    assert manifest[0] == 200 and manifest[1] == got["exports/assembly.json"][1]
    doc = json.loads(manifest[1])
    assert doc["name"] == "enclosure" and doc["units"] == "mm" and doc["assemblies"] == []
    assert [(p["name"], p["parent"]) for p in doc["parts"]] == [
        ("base", "enclosure"), ("lid", "enclosure"), ("pin", "enclosure")]
    assert all(p["transform"][3] == [0.0, 0.0, 0.0, 1.0] for p in doc["parts"])
    assert doc["candidate"] == {"id": "cand-1", "commit": c["commit"], "tree": c["tree"]}, doc
