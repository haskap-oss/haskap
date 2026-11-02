# tests/cad/test_cad_tools.py
# Purpose: Checks the CAD tools an agent holds: run, export, measure and render, what each may write, and that an interrupt stops a run.
# Used by: pytest (scripts/run_tests.py collects it).
# The executors are called as the SDK calls them, on a stand-in model in a working copy, with
# the real CAD tools (the `cad` fixture: skipped without them, failed with HASKAP_CAD_TESTS
# set). Rendered views reach the model only when its client takes images. No model is asked.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.cad.test_cad_check import MODEL
from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture


# Returns: (workspace holding cad/model.py = MODEL, scratch folder).
def _place(tmp_path: Path, model: str = MODEL) -> tuple[Path, Path]:
    ws, scratch = tmp_path / "ws", tmp_path / "scratch"
    (ws / "cad").mkdir(parents=True)
    scratch.mkdir()
    (ws / "cad" / "model.py").write_text(model)
    return ws, scratch


# Returns: The observation's text.
def _text(obs) -> str:
    return "".join(getattr(c, "text", "") for c in obs.content)


# The run and measure tools answer from the kernel; they write nothing in the working copy.
def test_run_and_measure_answer_from_the_kernel(cad, tmp_path):
    from harness.agents import cad_tools as ct

    ws, scratch = _place(tmp_path)
    before = sorted(p.relative_to(ws) for p in ws.rglob("*"))
    place = ct._Place(str(ws), str(scratch), True)
    ran = ct.CadRunExecutor(place)(ct.HaskapCadRunAction())
    assert not ran.is_error and "built 3 part(s)" in _text(ran) and "holes d6" in _text(ran)
    measured = ct.CadMeasureExecutor(place)(ct.HaskapCadMeasureAction(queries=[
        ct.CadQuery(q="distance", part="lid", other="pin"),
        ct.CadQuery(q="raycast", part="lid", origin=[30, 20, 50], direction=[0, 0, -1]),
        ct.CadQuery(q="volume", part="nothing")]))
    text = _text(measured)
    assert "distance lid to pin: 0.2" in text and "raycast lid: []" in text
    assert "ERROR" in text and "no part 'nothing'" in text
    assert sorted(p.relative_to(ws) for p in ws.rglob("*")) == before


# Export writes STEP per part, the named assembly, its manifest and its parameter-linked drawing
# into its folder, and nothing else (no mesh format can be asked for); it refuses without write
# permission, a folder holding the source, and a folder of other files.
def test_export_writes_only_its_own_folder(cad, tmp_path):
    from harness.agents import cad_tools as ct

    ws, scratch = _place(tmp_path)
    (ws / "docs").mkdir()
    (ws / "docs" / "notes.md").write_text("keep me")
    reader = ct.CadExportExecutor(ct._Place(str(ws), str(scratch), False))
    assert reader(ct.HaskapCadExportAction()).is_error
    writer = ct.CadExportExecutor(ct._Place(str(ws), str(scratch), True))
    for folder, said in (("cad", "holds the source"), ("docs", "no export made"),
                         ("../out", "inside your working copy")):
        obs = writer(ct.HaskapCadExportAction(folder=folder))
        assert obs.is_error and said in _text(obs), _text(obs)
    assert (ws / "docs" / "notes.md").read_text() == "keep me"
    with pytest.raises(ValueError, match="formats"):
        ct.HaskapCadExportAction(formats=["stl"])
    obs = writer(ct.HaskapCadExportAction())
    assert not obs.is_error, _text(obs)
    out = ws / "cad" / "export"
    exported = ["assembly.json", "assembly.step", "drawing-elements.json", "drawing.pdf",
                "drawing.svg", "parts/base.step", "parts/lid.step", "parts/pin.step"]
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == exported
    assert "(cad-model" in _text(obs) and "(cad-drawing" in _text(obs)
    assert "mesh" not in _text(obs).lower()
    manifest = json.loads((out / "assembly.json").read_text())
    assert manifest["source"]["path"] == "cad/model.py" and manifest["units"] == "mm"
    elements = json.loads((out / "drawing-elements.json").read_text())["elements"]
    assert any(e["provenance"].get("parameter") == "hole_r" for e in elements)
    # Again: the folder is replaced whole, nothing is left from before.
    (out / "parts" / "old.step").write_text("left over")
    assert not writer(ct.HaskapCadExportAction()).is_error
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == exported
    # The source and the folder named by their absolute paths in the copy: the same export.
    obs = writer(ct.HaskapCadExportAction(source=str(ws / "cad" / "model.py"), folder=str(out)))
    assert not obs.is_error and "into cad/export" in _text(obs), _text(obs)
    assert (out / "assembly.step").is_file()


# Rendered views go to the model only when its client takes images.
@pytest.mark.parametrize("images", [False, True])
def test_render_returns_views_only_to_a_model_that_takes_images(cad, tmp_path, images):
    from openhands.sdk.llm import ImageContent

    from harness.agents import cad_tools as ct
    from harness.agents import image_gate

    ws, scratch = _place(tmp_path)
    ex = ct.CadRenderExecutor(ct._Place(str(ws), str(scratch), False), images=images)
    obs = ex(ct.HaskapCadRenderAction(views=["iso", "top"], section=True,
                                      section_normal=[1, 0, 0]))
    assert not obs.is_error, _text(obs)
    parts = obs.to_llm_content
    pictures = [p for p in parts if isinstance(p, ImageContent)]
    notes = [p for p in parts if getattr(p, "text", "") == image_gate.NOTE]
    assert (len(pictures), len(notes)) == ((3, 0) if images else (0, 3))
    assert "normal [1.0, 0.0, 0.0]" in _text(obs)
    assert not (ws / "cad" / "export").exists()


# An interrupt (the SDK's, from another thread) stops a running CAD process tree at once.
def test_an_interrupt_stops_a_running_model(cad, tmp_path):
    from harness.agents import cad_tools as ct

    ws, scratch = _place(tmp_path, "import time\ntime.sleep(600)\n" + MODEL)
    ex = ct.CadRunExecutor(ct._Place(str(ws), str(scratch), False))
    got = {}
    t = threading.Thread(target=lambda: got.update(obs=ex(ct.HaskapCadRunAction())))
    t.start()
    time.sleep(2)
    asked = time.monotonic()
    ex.interrupt()
    t.join(30)
    assert not t.is_alive() and time.monotonic() - asked < 15
    assert got["obs"].is_error and "it was cancelled" in _text(got["obs"])


# The tool specs: the five tools bound to the agent's places, then the CAD reference tool when
# the reference is built; none without the CAD tools.
def test_tool_specs_follow_the_installation(cad, tmp_path, monkeypatch):
    from harness.agents import cad_tools as ct
    from harness.cad import reference

    specs = ct.tool_specs(workspace=tmp_path / "ws", scratch=tmp_path / "s", can_write=False)
    assert [s.name for s in specs] == list(ct.REGISTRY) + (
        ["HaskapCadReferenceTool"] if reference.find() is not None else [])
    assert specs[0].params == {"workspace": str(tmp_path / "ws"), "scratch": str(tmp_path / "s"),
                               "can_write": False}
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "none"))
    assert ct.tool_specs(workspace=tmp_path, scratch=tmp_path, can_write=True) == []
