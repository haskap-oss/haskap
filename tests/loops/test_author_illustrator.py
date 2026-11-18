# tests/loops/test_author_illustrator.py
# Purpose: Executes Author and Illustrator render checks through the real loop engine methods.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.loop import engine, handoff
from harness.record import artifacts
from harness.writing import runtime

pytestmark = pytest.mark.toolchain

RUN_ROWS = [{"epoch": 1, "train": 0.5, "test": 0.25},
            {"epoch": 2, "train": 0.75, "test": 0.625}]


# A run directory with one recorded measurement and the hand-off Illustrator receives.
def _recorded_run(run_dir):
    keep = run_dir / "loop" / "measurements" / "m-1"
    (keep / "out").mkdir(parents=True, exist_ok=True)
    (keep / "out" / "history.json").write_text(json.dumps({"rows": RUN_ROWS}))
    up = {"measurements": [{"measurement_id": "m-1", "run_id": run_dir.name,
                            "purpose": "candidate", "seed": 7, "exit_code": 0,
                            "metrics": {"test_accuracy": 0.625},
                            "raw_ref": "loop/measurements/m-1/"}]}
    return handoff.payload(
        up=up, up_phase={"index": 0, "blueprint": "computational-research", "name": "Study"},
        down={"index": 1, "blueprint": "illustrate", "name": "Illustrator"},
        artifacts=[{"artifact": "measurements", "from": "computational-research", "into": "draw"}],
        run_dir=run_dir)


def _world(tmp_path, kind, source_name, source_text, outputs, measurements=(), handed=None):
    run_dir = tmp_path / "run"
    tree = tmp_path / "tree"
    tree.mkdir(parents=True)
    (tree / source_name).write_text(source_text)
    artifacts.record(run_dir, name=source_name, kind=kind, step="write", store=str(tree / source_name),
                     agent="author", commit="c1", tree="t1")
    info = {"outputs": outputs, "mode": "write"}
    e = SimpleNamespace(
        run_dir=run_dir,
        doc={"artifacts": {"current": {"commit": "c1"}}, "measurements": list(measurements)},
        phase=SimpleNamespace(steps={"write": info}),
        spec=SimpleNamespace(states={"write": SimpleNamespace(step="write")}),
        handed=dict(handed or {}),
        facts={},
        _tree_at=lambda _commit: tree,
        _tree_sha=lambda _commit: "t1",
        _visit=lambda _name: 1,
        _progress=lambda _text: None,
        _dirs=lambda: [run_dir],
        _render_base=lambda name, st: engine.Engine._render_base(e, name, st),
        _recorded=lambda where: engine.Engine._recorded(e, where),
        _render_artifacts=lambda name, st: engine.Engine._render_artifacts(e, name, st),
    )
    return e, tree


def test_handed_runs_carry_values_and_kept_outputs_into_the_brief(tmp_path):
    study = _recorded_run(tmp_path / "run")
    measurement = study["measurements"][0]
    assert measurement["run_id"] == "run"
    assert measurement["metrics"] == {"test_accuracy": 0.625}
    assert measurement["outputs"][0]["fields"] == ["epoch", "test", "train"]
    said = handoff.brief(study, "draw")
    assert "m-1/history.json" in said and "test_accuracy=0.625" in said
    assert handoff.brief(study, "elsewhere") == ""

    study["report"] = {"claims": [], "unresolved": []}
    handed = handoff.payload(
        up={"handoff": study, "measurements": []},
        up_phase={"index": 1, "blueprint": "illustrate", "name": "Illustrator"},
        down={"index": 2, "blueprint": "author-paper", "name": "Author"},
        artifacts=[{"artifact": "report", "from": "illustrate", "into": "write"}],
        run_dir=tmp_path / "run")
    assert handed["measurements"] == study["measurements"]
    assert "m-1/history.json" in handoff.brief(handed, "write")


def test_illustrator_plots_only_recorded_run_outputs(tmp_path):
    handed = _recorded_run(tmp_path / "run")
    source = {"name": "accuracy", "data": "m-1/history.json", "x": "epoch",
              "series": [{"name": "test", "y": "test"}]}
    e, _tree = _world(tmp_path, "figure-source", "figure.json", json.dumps(source),
                      [{"kind": "figure-source", "path": "figure.json"}], handed=handed)
    engine.Engine._c_figure(e, "write", SimpleNamespace(check="figure"))
    rows = [a for a in artifacts.listing(e.run_dir) if a["kind"] == "figure"]
    assert len(rows) == 2 and e.facts["verified"] is True
    assert {row["latest"]["store"].rsplit(".", 1)[-1] for row in rows} == {"svg", "pdf"}
    assert all(row["from"] for row in rows)
    points = [e for row in rows for e in row["latest"]["element_map"] if e["kind"] == "data-point"]
    assert points[-1]["provenance"]["run_id"] == "run"
    assert points[-1]["provenance"]["value"] == 0.625
    staged = e.run_dir / "loop" / "render" / "1-write" / "recorded" / "m-1" / "history.json"
    staged_rows = json.loads(staged.read_text())["rows"]
    assert staged_rows[0]["measurement_id"] == "m-1" and staged_rows[0]["run_id"] == "run"


def test_a_figure_with_data_of_its_own_is_sent_back_with_why(tmp_path):
    handed = _recorded_run(tmp_path / "run")
    source = {"name": "made-up", "data": "mine.json", "series": [{"y": "test"}]}
    e, tree = _world(tmp_path, "figure-source", "figure.json", json.dumps(source),
                     [{"kind": "figure-source", "path": "figure.json"}], handed=handed)
    (tree / "mine.json").write_text(json.dumps({"rows": RUN_ROWS}))
    engine.Engine._c_figure(e, "write", SimpleNamespace(check="figure"))
    told = e.facts["render_failed"]["write"]
    assert e.facts["verified"] is False
    assert told["commit"] == "c1" and "recorded" in told["why"]
    assert not [a for a in artifacts.listing(e.run_dir) if a["kind"] == "figure"]


def test_author_engine_compiles_latex_and_records_source_links(tmp_path):
    if not runtime.preflight()["tectonic"]:
        pytest.skip("pinned Tectonic and its five-template cache are not installed")
    tex = "\\documentclass{article}\\begin{document}\\section{Results}Accuracy was 0.75.\\end{document}"
    e, _tree = _world(tmp_path, "latex-source", "main.tex", tex,
                      [{"kind": "latex-source", "path": "main.tex"}],
                      measurements=[{"measurement_id": "m1", "metrics": {"accuracy": 0.75}}])
    engine.Engine._c_latex(e, "write", SimpleNamespace(check="latex"))
    rows = [a for a in artifacts.listing(e.run_dir) if a["kind"] == "paper"]
    assert len(rows) == 1 and e.facts["verified"] is True
    assert rows[0]["latest"]["store"].endswith(".pdf")
    assert rows[0]["from"] and rows[0]["latest"]["source_version"] == 1
    assert rows[0]["latest"]["element_map"][0]["kind"] == "section"


def test_mermaid_engine_records_diagram_and_source_elements(tmp_path):
    if runtime.tool("mmdc") is None:
        pytest.skip("pinned Mermaid CLI is not installed")
    e, _tree = _world(tmp_path, "diagram-source", "method.mmd", "flowchart LR\nCNN --> Eval",
                      [{"kind": "diagram-source", "path": "method.mmd"}])
    engine.Engine._c_diagram(e, "write", SimpleNamespace(check="diagram"))
    rows = [a for a in artifacts.listing(e.run_dir) if a["kind"] == "diagram"]
    assert len(rows) == 2 and e.facts["verified"] is True
    assert {e["id"] for row in rows for e in row["latest"]["element_map"]} == {"CNN", "Eval", "CNN->Eval"}


def _builtin_phases():
    from harness.workflow import blueprints

    ids = ["computational-research", "illustrate", "author-paper"]
    raw = blueprints.phases(ids, {}, [])
    return {p.blueprint: p for p in (engine.phase_from(i, p) for i, p in enumerate(raw))}


def test_builtin_writers_keep_their_declared_model_slots():
    from harness.workflow import resolve, stack

    team = stack.compile_stack(["computational-research", "illustrate", "author-paper"]).team
    slots = resolve.team_slots(team)
    by_profile = {slot.profile: slot.id for slot in slots}
    assert by_profile["illustrator"] == "illustrator"
    assert by_profile["author"] == "author"
    assert len({slot.id for slot in slots}) == len(slots)
    from harness.config import load_config
    from harness.workflow import definition
    from tests.planning.test_workflow_definition import CONFIG

    config = load_config(CONFIG, mode="trial")
    doc = definition.default_definition(
        config, CONFIG, ["computational-research", "illustrate", "author-paper"])
    assert definition.validate(doc, config, CONFIG) == json.loads(json.dumps(doc))


def test_builtin_step_tables_declare_sources_and_ieee():
    from harness.loop import steps

    phases = _builtin_phases()
    illustrate = phases["illustrate"]
    author = phases["author-paper"]
    draw = steps.info(SimpleNamespace(phase=illustrate), illustrate.spec.states["draw"])
    write = steps.info(SimpleNamespace(phase=author), author.spec.states["write"])
    assert draw["outputs"] == [{"kind": "diagram-source", "path": "method.mmd"},
                               {"kind": "figure-source", "path": "figure.json"}]
    assert write["outputs"] == [{"kind": "latex-source", "path": "main.tex"}]
    assert write["template"] == "ieee"
    assert illustrate.spec.states["draw"].step == "draw"
    assert author.spec.states["write"].step == "write"


def test_builtin_author_receives_exact_rendered_snapshots_and_compiles_ieee(tmp_path, monkeypatch):
    from harness.loop import handoff
    from harness.writing import latex

    author = _builtin_phases()["author-paper"]
    upstream = tmp_path / "catalog_upstream"
    live = upstream / "live"
    live.mkdir(parents=True)
    original = {}
    for kind, stem in (("figure", "accuracy"), ("diagram", "method")):
        source_path = live / f"{stem}.source"
        source_path.write_text(stem)
        source = artifacts.record(upstream, name=source_path.name, kind=f"{kind}-source", step="draw",
                                  store=str(source_path.relative_to(upstream)), agent="illustrator")
        for suffix in ("svg", "pdf"):
            path = live / f"{stem}.{suffix}"
            original[path.name] = f"exact {kind} {suffix}".encode()
            path.write_bytes(original[path.name])
            artifacts.record(upstream, name=path.name, kind=kind, step="draw",
                             store=str(path.relative_to(upstream)), agent="Haskap",
                             commit="upstream-commit", tree="upstream-tree",
                             source_artifact=source["id"], source_version=source["latest_version"],
                             final=True)
            # The live render location may change; the recorded immutable version may not.
            path.write_bytes(b"later, different content")

    report = {"claims": [{"id": "claim-1", "claim": "Recorded result", "source_id": "m1"}],
              "unresolved": []}
    handed = handoff.payload(
        up={"workflow": {"outcome": {"kind": "completed"}},
            "handoff": {"from": {"blueprint": "computational-research"}, "report": report}},
        up_phase={"index": 1, "blueprint": "illustrate", "name": "Illustrator"},
        down={"index": 2, "blueprint": author.blueprint, "name": author.name},
        artifacts=author.handoff["artifacts"], run_dir=upstream)
    assert handoff.missing(handed) == []
    assert len(handed["rendered"]) == 4
    assert all(row["source_artifact"] and row["source_version"] == 1
               for row in handed["rendered"])
    assert handed["report"] == report
    words = handoff.brief(handed, "write")
    assert "Recorded result" in words and "accuracy.pdf" in words and "method.svg" in words

    tex = "\\documentclass{article}\\begin{document}Recorded result.\\end{document}"
    e, _tree = _world(tmp_path, "latex-source", "main.tex", tex,
                     [{"kind": "latex-source", "path": "main.tex"}])
    e.phase, e.spec, e.handed = author, author.spec, handed
    e._dirs = lambda: [upstream]
    seen = {}

    def compile_document(source, *, entry, template, recorded, out_dir):
        seen.update(entry=entry, template=template, recorded=recorded)
        for name, content in original.items():
            assert (source / name).read_bytes() == content
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf = out_dir / "paper.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        return {"pdf": pdf, "elements": [{"kind": "section", "source_line": 1}],
                "provenance": {"template": template}}

    monkeypatch.setattr(latex, "compile_document", compile_document)
    engine.Engine._c_latex(e, "compile", author.spec.states["compile"])
    assert seen["template"] == "ieee" and seen["entry"] == "main.tex"
    assert e.facts["verified"] is True
    assert all(path.read_bytes() == b"later, different content" for path in live.iterdir()
               if path.name in original)
    paper = next(a for a in artifacts.listing(e.run_dir) if a["kind"] == "paper")
    assert paper["from"] and paper["latest"]["source_version"] == 1


def test_author_compiles_its_own_paper_with_handed_figures_and_recorded_values(tmp_path):
    if not runtime.preflight()["tectonic"]:
        pytest.skip("pinned Tectonic and its five-template cache are not installed")
    from harness.writing import figures

    run = tmp_path / "run"
    study = _recorded_run(run)
    study["report"] = {"claims": [{"id": "claim-1", "claim": "Measured accuracy",
                                   "source_id": "m-1"}], "unresolved": []}
    (run / "data.json").write_text(json.dumps({"rows": [dict(row, run_id="m-1")
                                                        for row in RUN_ROWS]}))
    rendered = figures.render({"name": "accuracy", "data": "data.json",
                               "series": [{"name": "test", "y": "test"}]},
                              data_dir=run, out_dir=run / "loop" / "render" / "draw")
    source = artifacts.record(run, name="figure.json", kind="figure-source", step="draw",
                              store="candidate:figure.json", agent="illustrator",
                              commit="upstream-commit", tree="upstream-tree")
    for suffix in ("svg", "pdf"):
        path = rendered[suffix]
        artifacts.record(run, name=path.name, kind="figure", step="draw",
                         store=str(path.relative_to(run)), agent="Haskap",
                         commit="upstream-commit", tree="upstream-tree",
                         source_artifact=source["id"], source_version=source["latest_version"],
                         final=True)
    author = _builtin_phases()["author-paper"]
    handed = handoff.payload(
        up={"handoff": study, "measurements": []},
        up_phase={"index": 1, "blueprint": "illustrate", "name": "Illustrator"},
        down={"index": 2, "blueprint": "author-paper", "name": "Author"},
        artifacts=[{"artifact": "report", "from": "illustrate", "into": "write"},
                   {"artifact": "figure", "from": "illustrate", "into": "write"}],
        run_dir=run)
    assert handoff.missing(handed) == []
    assert handed["measurements"] == study["measurements"]

    ieee = runtime.template("ieee")
    tex = (f"\\documentclass{{{ieee['class']}}}\n\\usepackage{{graphicx}}\n"
           "\\begin{document}\n\\section{Results}\nTest accuracy was 0.625.\n"
           "\\includegraphics{accuracy.pdf}\n\\end{document}")
    e, tree = _world(tmp_path, "latex-source", "main.tex", tex,
                     [{"kind": "latex-source", "path": "main.tex"}], handed=handed)
    e.phase, e.spec = author, author.spec
    engine.Engine._c_latex(e, "compile", author.spec.states["compile"])
    assert e.facts["verified"] is True, e.facts.get("render_failed")
    assert tree.joinpath("main.tex").read_text() == tex
    assert tree.joinpath("accuracy.pdf").read_bytes() == rendered["pdf"].read_bytes()
    staged = run / "loop" / "render" / "1-write" / "recorded"
    assert json.loads((staged / "measurements.json").read_text())["rows"][0][
        "test_accuracy"] == 0.625
    assert json.loads((staged / "m-1" / "history.json").read_text())["rows"][0][
        "measurement_id"] == "m-1"
    paper = next(a for a in artifacts.listing(run) if a["kind"] == "paper")
    assert paper["from"] and paper["latest"]["source_version"] == 1
    assert e.facts["render_provenance"]["write"]["template"] == "ieee"


def test_the_writing_step_is_told_what_its_render_check_found(tmp_path):
    from harness.loop import steps

    handed = _recorded_run(tmp_path / "run")
    source = {"name": "made-up", "data": "mine.json", "series": [{"y": "test"}]}
    e, _tree = _world(tmp_path, "figure-source", "figure.json", json.dumps(source),
                      [{"kind": "figure-source", "path": "figure.json"}], handed=handed)
    e.config = SimpleNamespace(effective_agent_settings={})
    engine.Engine._c_figure(e, "write", SimpleNamespace(check="figure"))
    st = e.spec.states["write"]
    said = "\n".join(steps.assignment_words(e, "write", st))
    assert "FIGURE CHECK FAILED" in said and "figure.json" in said
    e.doc["artifacts"]["current"]["commit"] = "c2"
    assert "CHECK FAILED" not in "\n".join(steps.assignment_words(e, "write", st))

    author = _builtin_phases()["author-paper"]
    a, _tree = _world(tmp_path / "author", "latex-source", "main.tex", "Author's text",
                      [{"kind": "latex-source", "path": "main.tex"}])
    a.phase, a.spec = author, author.spec
    a.config = SimpleNamespace(effective_agent_settings={})
    told = "\n".join(steps.assignment_words(a, "write", author.spec.states["write"]))
    assert all(f"\\documentclass{{{row['class']}}}" in told for row in runtime.templates())
    assert "requires the ieee template" in told


def test_writing_loops_route_render_and_output_failures_to_bounded_corrections():
    phases = _builtin_phases()
    for blueprint, build, checks in (("author-paper", "write", ("compile",)),
                                     ("illustrate", "draw", ("diagram", "figure"))):
        spec = phases[blueprint].spec
        assert spec.states[build].rounds == 1
        build_routes = {(t.if_, t.to) for t in spec.states[build].next}
        assert ("step_output_missing & step_rounds_left", build) in build_routes
        assert ("step_output_missing", "unmet") in build_routes
        assert spec.states["unmet"].outcome == "target_unmet"
        for check in checks:
            state = spec.states[check]
            routes = {(t.if_, t.to) for t in state.next}
            assert state.rounds == 1
            assert ("not verified & step_rounds_left", build) in routes
            assert ("not verified", "unverified") in routes
        assert spec.states["blocked"].outcome == "external_blocker"
        assert spec.states["unverified"].outcome == "external_blocker"


def test_a_built_in_step_takes_its_roles_agent_settings(tmp_path):
    from harness.loop import steps

    author = _builtin_phases()["author-paper"]
    e, _tree = _world(tmp_path, "latex-source", "main.tex", "Author's text",
                      [{"kind": "latex-source", "path": "main.tex"}])
    e.phase = SimpleNamespace(steps=author.steps,
                              roles={"author": SimpleNamespace(slots=("author-slot",))})
    e.spec = author.spec
    st = author.spec.states["write"]
    slot = "author-slot"
    expected = {"communication": "blind", "interrupts": "asks"}
    e.config = SimpleNamespace(effective_agent_settings={slot: expected})
    assert steps._settings_row(e, st) == expected
    assert steps._communication_blind(e, st) is True
    e.config.effective_agent_settings["step-write"] = {"communication": "hand-offs"}
    assert steps._communication_blind(e, st) is False
