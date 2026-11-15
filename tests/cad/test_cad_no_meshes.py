# tests/cad/test_cad_no_meshes.py
# Purpose: Checks that Haskap's CAD offers no meshes: no CAD tool, export format, CAD artifact kind, install step, reference entry or CAD document offers one (catalog entries such as Blender MCP make their own models), and an export makes only STEP, assembly and drawing files.
# Used by: pytest (scripts/run_tests.py collects it).
# The first test reads the tool registry, the artifact kinds, the CAD pins and the documents
# (no CAD tools needed). The second runs the real CAD tools (the `cad` fixture: skipped without
# them, failed with HASKAP_CAD_TESTS set): a driver export asked for mesh formats, the CAD check
# on a committed candidate, the installed CAD Python and its CAD reference. No model is asked.
# The viewer's own tessellation (harness.specialists.cad_kernel_worker) draws the model and is
# never offered as a file or a tool, so it is not checked here.

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from tests.cad.test_cad_check import MODEL, _check, _commit
from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture

ROOT = Path(__file__).resolve().parents[2]
# Words that offer a mesh, a mesh format or a mesh library.
MESH_WORDS = re.compile(r"\b(mesh|meshes|meshing|stl|3mf|glb|gltf|obj|trimesh|manifold3d)\b",
                        re.IGNORECASE)
MESH_SUFFIXES = (".stl", ".3mf", ".glb", ".gltf", ".obj")


# No tool, tool set, export option, artifact kind, CAD pin, install step or document offers a
# mesh.
def test_no_tool_format_install_step_or_document_offers_a_mesh():
    from harness.agents import cad_reference_tool, cad_tools, cad_view_tool, roles
    from harness.cad import install, runtime
    from harness.catalog import enforcement
    from harness.workflow import artifacts

    names = [*cad_tools.REGISTRY, *roles.ALLOWED_TOOLS,
             *(n for group in enforcement.REGISTRY_NAMES.values() for n in group),
             *enforcement.REGISTRY_NAMES]
    assert not [n for n in names if "mesh" in n.lower()], names
    assert set(cad_tools.HaskapCadExportAction.model_fields) == {"source", "folder"}
    told = [cad_tools._RUN_DESCRIPTION, cad_tools._EXPORT_DESCRIPTION,
            cad_tools._MEASURE_DESCRIPTION, cad_tools._RENDER_DESCRIPTION,
            cad_reference_tool._DESCRIPTION, cad_view_tool._DESCRIPTION]
    assert not [m.group(0) for d in told for m in MESH_WORDS.finditer(d)]
    # Haskap's CAD kinds offer no mesh. A catalog entry's own output (Blender MCP's
    # `3d-model` for games) is that project's, not a CAD export, and is not covered here.
    kinds = {k: v for k, v in artifacts.kinds().items() if k.startswith("cad-")}
    assert not [k for k in kinds if "mesh" in k]
    assert not [(k.id, f) for k in kinds.values() for f in k.formats or ()
                if "." + f in MESH_SUFFIXES]
    decl = runtime.declared()
    assert decl and "mesh" not in decl, sorted(decl)
    assert not (ROOT / "config" / "cad" / "mesh.txt").exists()
    install_text = Path(install.__file__).read_text()
    assert not MESH_WORDS.search(install_text), MESH_WORDS.search(install_text)
    # Every document but the catalog's (docs/entries.md, and THIRD_PARTY_NOTICES.md, which
    # credits catalog projects such as Blender, whose models are meshes).
    catalog_docs = {"entries.md"}
    docs = [ROOT / "README.md",
            *sorted(d for d in (ROOT / "docs").glob("*.md") if d.name not in catalog_docs),
            *sorted((ROOT / "harness" / "cad" / "recipes").glob("*.md"))]
    found = [f"{p.relative_to(ROOT)}: {m.group(0)}" for p in docs
             for m in MESH_WORDS.finditer(p.read_text())]
    assert not found, found


# An export makes only STEP, assembly and drawing files, even when a request names mesh formats;
# the driver has no mesh operation; the CAD check keeps those files; the CAD Python holds no mesh
# library; the CAD reference holds no mesh page or API entry.
def test_an_export_makes_only_model_assembly_and_drawing_files(cad, tmp_path):
    from harness.cad import confined, reference
    from harness.ui import cad_model

    ws = tmp_path / "ws"
    (ws / "cad").mkdir(parents=True)
    (ws / "cad" / "model.py").write_text(MODEL)
    out = ws / "out"
    made = confined.request({"op": "export", "source": "cad/model.py", "out": str(out),
                             "formats": ["stl", "3mf", "glb"]}, cwd=ws, writable=[out])
    assert made["ok"], made.get("error")
    step_only = ["assembly.json", "assembly.step", "parts/base.step", "parts/lid.step",
                 "parts/pin.step"]
    exported = ["assembly.json", "assembly.step", "drawing-elements.json", "drawing.pdf",
                "drawing.svg", "parts/base.step", "parts/lid.step", "parts/pin.step"]
    reported = [p for p in exported if p != "drawing-elements.json"]
    assert sorted(f["path"] for f in made["files"]) == reported
    assert {f["kind"] for f in made["files"]} == {"cad-model", "cad-assembly", "cad-drawing"}
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == exported
    asked = confined.request({"op": "mesh", "source": "cad/model.py", "out": str(tmp_path / "m")},
                             cwd=ws, writable=[tmp_path / "m"])
    assert not asked["ok"] and "no operation 'mesh'" in asked["error"], asked
    assert not (tmp_path / "m").exists() or not any((tmp_path / "m").iterdir())

    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    rec = _check(repo, _commit(repo, {"cad/model.py": MODEL}), run_dir, "c1")
    assert rec["state"] == "passed", rec["checks"]
    assert "mesh" not in {c["id"] for c in rec["checks"]}
    assert {f["kind"] for f in rec["exports"]} == {"cad-model", "cad-assembly", "cad-drawing"}
    folder = run_dir / "cad" / rec["candidate"]["commit"][:12]
    assert not [p for p in folder.rglob("*") if p.suffix.lower() in MESH_SUFFIXES]
    assert sorted(d["name"] for d in cad_model.downloads(rec)) == step_only

    for lib in ("trimesh", "manifold3d"):
        got = subprocess.run([str(cad.python), "-I", "-c", f"import {lib}"], capture_output=True,
                             text=True, timeout=60, check=False)
        assert got.returncode != 0 and "ModuleNotFoundError" in got.stderr, lib
    assert "trimesh" not in cad.versions and "manifold3d" not in cad.versions
    db = cad.home / reference.DIR / reference.DB
    ids = {e["id"] for e in reference.entries(db)}
    offered = {f"api/{n}" for n in reference.MESH_API}
    assert ids and not ids & offered, sorted(ids & offered)
    assert not [i for i in ids if i.endswith(".mesh")]
