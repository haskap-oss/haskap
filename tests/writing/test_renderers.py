# tests/writing/test_renderers.py
# Purpose: Checks offline render provenance, figure vectors and source element maps.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil

import pytest

from harness.writing import diagrams, figures, latex, runtime

pytestmark = pytest.mark.toolchain


def test_figure_uses_only_recorded_values_and_keeps_point_provenance(tmp_path):
    data = {"rows": [
        {"run_id": "run-1", "epoch": 1, "train": 0.5, "test": 0.4},
        {"run_id": "run-1", "epoch": 2, "train": 0.75, "test": 0.7},
        {"run_id": "run-2", "epoch": 3, "train": 0.875, "test": 0.8},
    ]}
    (tmp_path / "results.json").write_text(json.dumps(data))
    spec = {"name": "accuracy", "data": "results.json", "title": "Accuracy per epoch",
            "x_label": "Epoch", "y_label": "Accuracy", "series": [{"name": "test", "y": "test"}]}
    out = figures.render(spec, data_dir=tmp_path, out_dir=tmp_path / "out")
    assert out["svg"].read_text().startswith("<svg") and out["pdf"].read_bytes().startswith(b"%PDF")
    points = [e for e in out["elements"] if e["kind"] == "data-point"]
    assert len(points) == 3
    assert points[-1]["provenance"]["run_id"] == "run-2"
    assert points[-1]["provenance"]["value"] == 0.8
    assert all(0 <= e["box"]["x"] <= 1 and 0 <= e["box"]["y"] <= 1 for e in points)


def test_figure_refuses_unrecorded_or_unidentified_data(tmp_path):
    (tmp_path / "results.json").write_text(json.dumps({"rows": [{"epoch": 1, "test": 0.5}]}))
    with pytest.raises(figures.RenderError, match="run or measurement id"):
        figures.render({"data": "results.json", "series": [{"y": "test"}]},
                       data_dir=tmp_path, out_dir=tmp_path / "out")


def test_latex_provenance_and_source_map():
    tex = "\\section{Results}\nAccuracy was 0.75.\n\\caption{Measured}"
    assert latex.provenance_problems(tex, {"accuracy": 0.75}) == []
    assert latex.provenance_problems(tex, {"accuracy": 0.5})
    elements = latex.element_map(tex, b"Input:1:main.tex")
    assert [e["kind"] for e in elements] == ["section", "caption"]
    assert elements[0]["source_line"] == 1 and elements[0]["synctex"]


def test_dot_source_elements_map_back_to_ids_and_lines(tmp_path):
    source = tmp_path / "method.dot"
    source.write_text("digraph G { CNN [label=\"CNN\"]; CNN -> Eval; }")
    elements = diagrams._elements(source.read_text(), "dot")
    assert [(e["id"], e["kind"], e["source_line"]) for e in elements] == [
        ("CNN", "node", 1), ("Eval", "node", 1), ("CNN->Eval", "edge", 1)]


@pytest.mark.parametrize("template", [row["id"] for row in runtime.templates()])
def test_every_template_compiles_offline_with_synctex(tmp_path, template):
    if not runtime.preflight()["tectonic"]:
        pytest.skip("pinned Tectonic and its five-template cache are not installed")
    from harness.paths import harness_root

    row = runtime.template(template)
    source = harness_root() / row["source"]
    out = latex.compile_document(source.parent, entry=source.name, template=template, out_dir=tmp_path)
    assert out["pdf"].is_file() and out["synctex"].is_file()
    assert out["elements"] and all(e["source_line"] > 0 for e in out["elements"])
    assert out["provenance"]["template"] == row["id"]
    assert out["provenance"]["entry"] == source.name


def test_a_required_template_is_checked_never_substituted(tmp_path):
    ieee = runtime.template("ieee")
    other = next(row for row in runtime.templates() if row["id"] != "ieee")
    entry = tmp_path / "main.tex"
    original = (f"\\documentclass{{{other['class']}}}\\begin{{document}}"
                "\\section{Results}Author's own words.\\end{document}")
    entry.write_text(original)
    with pytest.raises(latex.RenderError, match=ieee["class"]):
        latex.compile_document(tmp_path, template="ieee", out_dir=tmp_path / "out")
    assert entry.read_text() == original
    assert latex.template_of(original)["id"] == other["id"]


def test_graphviz_renders_offline_with_element_maps(tmp_path):
    if runtime.tool("dot") is None:
        pytest.skip("pinned Graphviz is not installed")
    if shutil.which("ps2pdf") is None:
        pytest.skip("offline ps2pdf converter is unavailable")
    source = tmp_path / "method.dot"
    source.write_text("digraph G { CNN [label=\"CNN\"]; CNN -> Eval; }")
    out = diagrams.render(source, out_dir=tmp_path / "out")
    assert out["svg"].is_file() and out["pdf"].is_file()
    assert {e["id"] for e in out["elements"]} == {"CNN", "Eval", "CNN->Eval"}
    notices = json.loads((runtime.home_dir() / "licences" / "notices.json").read_text())
    components = {row["name"]: row for row in notices["components"]}
    assert {"m4", "bison", "flex", "graphviz"} <= set(components)
    assert all(components[name]["texts"] for name in ("m4", "bison", "flex", "graphviz"))


def test_either_diagram_renderer_makes_illustration_available(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "tool", lambda name: tmp_path / name if name == "mmdc" else None)
    assert runtime.preflight()["diagrams"] is True
    monkeypatch.setattr(runtime, "tool", lambda _name: None)
    assert runtime.preflight()["diagrams"] is False


def test_mermaid_renders_offline_with_element_maps(tmp_path):
    if runtime.tool("mmdc") is None:
        pytest.skip("pinned Mermaid CLI is not installed")
    source = tmp_path / "method.mmd"
    source.write_text("flowchart LR\nCNN[Convolutional network]\nCNN --> Eval")
    out = diagrams.render(source, out_dir=tmp_path / "mmd")
    assert out["svg"].is_file() and out["pdf"].is_file()
    assert {e["id"] for e in out["elements"]} == {"CNN", "Eval", "CNN->Eval"}
