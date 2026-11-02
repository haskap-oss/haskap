# tests/execution/test_earlier_build_refusal.py
# Purpose: Checks that a run an unsupported development version made, or a lineage containing
#   one, is refused at resume with the same words by `harness resume`, the resume preview and
#   the run page, and that such a run is not shown, approved or published, and is kept on disk.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_launch_contract.py
#   imports _run.
# harness.record.run_build decides, before anything is started or sent, whichever
# unsupported version made the run and wherever it sits in the lineage being resumed.
# A run this build made, with a lineage this build made, is not refused.
# The records are synthetic: a paused run whose run_start has no `features`, and each other
# kind of unsupported run (`EARLIER`), among them three saved definition shapes (`SHAPES`:
# version 3 definitions with a stack or a catalogue template).

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from harness import cli
from harness.record import resume_preview, run_build
from harness.ui import reader
from harness.workflow import blueprints

ROOT = Path(__file__).resolve().parents[2]


# Writes a synthetic paused run `run_id` under `runs`: an audit log with run_start
# (carrying `features` only when given, and `resumed_from`) and a paused_limit
# ticket_outcome, plus workflow.json when `definition` is given.
# Returns: the run directory.
def _run(runs: Path, run_id: str, *, features=None, resumed_from: str = "",
         definition: dict | None = None) -> Path:
    d = runs / run_id
    (d / "conversations").mkdir(parents=True)
    start = {"event": "run_start", "ts": "2026-10-11T00:00:00+00:00", "objective": "o",
             "ticket_path": "", "config": "c", "resumed_from": resumed_from, "schema_version": 7,
             "tool_confinement": 6, "role_instructions": "agent-context"}
    if features is not None:
        start["features"] = features
    rows = [start, {"event": "ticket_outcome", "ts": "2026-10-11T00:01:00+00:00",
                    "ticket_id": "T-1", "status": "paused_limit", "rounds_used": 0}]
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    if definition is not None:
        (d / "workflow.json").write_text(json.dumps(definition))
    return d


NOW = list(run_build.FEATURES)
PLAN = {"version": 4, "parameters": {"agents": {}, "stack": ["prepare", "implement"]},
        "stack": {"plan": {"format": blueprints.FORMAT, "compiler": blueprints.COMPILER - 1}}}
# What every one of the shapes records of its team: its slots, one of them a
# blocking browser check (what approval needs to have passed).
SLOTS = [{"id": "builder-a", "role": "builder", "profile": "builder@1", "authority": "produces",
          "class": "Build", "part": "required", "model": "anthropic/claude-sonnet-5"},
         {"id": "browser-acceptance", "role": "browser_acceptance",
          "profile": "browser-acceptance@1", "authority": "blocking", "class": "Test",
          "part": "required", "model": "anthropic/claude-sonnet-5"}]
AGENTS = {"builder-a": {"profile": "builder", "parent": None,
                        "chain": [{"route": "claude-code", "model": "anthropic/claude-sonnet-5"}]}}


# Builds a version 3 workflow definition with its agents and slots, as an earlier build
# saved it: named by `template`, and with a stack record of `stack`'s components when given.
# Returns: the definition dict.
def _shape(template: str, stack: list[str] | None) -> dict:
    d = {"id": "coding/pipeline", "version": 3, "mode": "trial",
         "template": {"id": template, "version": 1, "workflow": "build"},
         "parameters": {"template": template, "agents": AGENTS, "builders": 1,
                        **({"stack": stack} if stack else {})},
         "steps": [{"id": "ticket", "kind": "check", "after": []}], "slots": SLOTS}
    if stack:
        d["stack"] = {"components": stack, "plan": {"steps": [], "slots": []},
                      "plan_sha256": "0" * 64}
    return d


# Three version 3 definition shapes. Runs with a stack of blueprints have no `features`
# (see EARLIER_SHAPES).
SHAPES = {
    "a stack of the retired components": _shape(
        "stack", ["research", "implementation", "browser-acceptance", "review", "final-checks"]),
    "a stack of blueprints": _shape(
        "stack", ["prepare", "implement", "browser-validation", "independent-review"]),
    "a team named by a catalogue template": _shape("web-feature-acceptance", None),
}
EARLIER_SHAPES = {k: {"features": None if "blueprints" in k else NOW, "definition": d}
                  for k, d in SHAPES.items()}
# Each kind of run an earlier build made, as the run being resumed or as a
# run it continues.
EARLIER = {
    "the earliest builds (no features)": {"features": None},
    "another build's features": {"features": [NOW[0]]},
    "a version 1 definition": {"features": NOW, "definition": {"version": 1}},
    "a plan of an earlier compiler": {"features": NOW, "definition": PLAN},
    # Builds before each candidate's launch was resolved named the application.
    "an application named in its settings": {"features": NOW, "definition": {
        "version": 4, "parameters": {"agents": {}, "stack": ["prepare", "implement"],
                                     "app": {"command": "python3 serve.py", "port": 8000,
                                             "path": "/"}}}},
    # The last earlier format: a stack of blueprints recorded by a build that
    # had this build's in-run behaviours, under version 3's key names.
    "a version 3 definition": {"features": NOW, "definition": _shape(
        "stack", ["prepare", "implement", "browser-validation", "independent-review"])},
    **EARLIER_SHAPES,
}


# Each kind of unsupported run, resumed directly or as the origin of this build's run,
# is refused with run_build.WORDS by `harness resume` (exit 2, nothing started or
# created), by the resume preview and by the run page.
@pytest.mark.parametrize("where", ["resumed", "lineage"])
@pytest.mark.parametrize("kind", EARLIER)
def test_a_run_an_unsupported_version_made_is_refused_at_resume(
        tmp_path, monkeypatch, capsys, kind, where):
    runs = tmp_path / "runs"
    old = _run(runs, "run-old", **EARLIER[kind])
    target = old if where == "resumed" else _run(runs, "run-new", features=NOW,
                                                 resumed_from="run-old")
    why = run_build.refusal_of(target)
    assert run_build.WORDS in why and (where == "resumed" or "run-old" in why), why

    # `harness resume`: refused before anything is started.
    started: list = []
    monkeypatch.setattr(cli, "_config_for", lambda _a: type("C", (), {"runs_root": runs})())
    monkeypatch.setattr(cli, "cmd_run", lambda a: started.append(a) or 0)
    assert cli.cmd_resume(argparse.Namespace(run_id=target.name, new_run_id="run-x")) == 2
    assert run_build.WORDS in capsys.readouterr().err and not started
    assert sorted(p.name for p in runs.iterdir()) == sorted({"run-old", target.name})

    # The preview refuses it with the same words.
    report = resume_preview.preview(target, config_path=ROOT / "config/pipeline.yaml",
                                    check_ticket=False)
    assert report["starts"] is False and any(run_build.WORDS in r for r in report["refusals"])

    # The page offers no resume of it and says why.
    for action in reader.RESUMES:
        phase = reader.earlier_build(target, {"phase": "blocked", "action": action, "next": ""})
        assert phase["action"] == "" and phase["earlier_build"], phase
    if where == "resumed" and kind != "a plan of an earlier compiler":
        # Other unsupported runs are not shown: the record restriction says the sentence only.
        held = reader.record_restriction(target)
        assert held["kind"] == "unsupported" and held["sentence"] == run_build.SENTENCE


# An earlier compiler's run opens read-only with current names and choices; resume stays refused.
def test_an_earlier_compiler_run_opens_with_current_aliases_but_cannot_resume(tmp_path):
    from harness.workflow import stack

    saved = json.loads(json.dumps(PLAN))
    saved["stack"]["components"] = ["implement-delegated"]
    run = _run(tmp_path / "runs", "run-old", features=NOW, definition=saved)
    assert run_build.WORDS in run_build.refusal_of(run)
    assert len(reader.read_audit(run)) == 2
    assert reader.record_restriction(run) is None
    [component] = stack.selected_of(saved)["components"]
    assert component == {"id": "implement-delegated", "name": "Build",
                         "choice": {"id": "team", "label": "As a team"}, "earlier": True}


# A run and its origin both made by this build (features in any order, a current plan
# compiler) are not refused, and the page keeps the resume action.
def test_a_lineage_this_build_made_is_not_refused(tmp_path):
    runs = tmp_path / "runs"
    _run(runs, "run-a", features=NOW)
    b = _run(runs, "run-b", features=list(reversed(NOW)), resumed_from="run-a",
             definition={"version": 4, "parameters": {"agents": {},
                                                      "stack": ["prepare", "implement"]},
                         "stack": {"plan": {"format": blueprints.FORMAT,
                                            "compiler": blueprints.COMPILER}}})
    assert run_build.refusal_of(b) == ""
    phase = {"phase": "blocked", "action": "resume", "next": ""}
    assert reader.earlier_build(b, phase) == phase


# Each saved shape is unsupported: the run page, its graph and its troubleshooting report
# show only the unsupported sentence, its candidate is never offered for publication, the
# definition never validates as this build's, and its files stay as they were.
@pytest.mark.parametrize("shape", SHAPES)
def test_each_unsupported_shape_is_not_shown_or_published_and_is_kept(tmp_path, shape):
    from harness.github import publish
    from harness.ui import run_graph
    from harness.workflow import definition as wf

    run = _run(tmp_path / "runs", "run-old", **EARLIER_SHAPES[shape])
    before = {p.name: p.read_bytes() for p in run.iterdir() if p.is_file()}
    saved = wf.load_saved(run)
    assert run_build.WORDS in run_build.refusal_of(run)
    assert run_build.unsupported_because(run)
    with pytest.raises(reader.UnreadableRun) as e:
        reader.build_view(run)
    assert str(e.value) == run_build.SENTENCE
    with pytest.raises(reader.UnreadableRun):
        run_graph.build(run)
    held = reader.record_restriction(run)
    assert held["kind"] == "unsupported" and held["read_only"], held
    assert reader.is_record_only(run) and reader.historical_reason(run)
    assert reader.unsupported_note(run)["sentence"] == run_build.SENTENCE
    with pytest.raises(publish.PublishRefused) as refused:
        publish.gated_candidate(run, None)
    assert refused.value.kind == "record_only" and run_build.WORDS in str(refused.value)
    # Never validated as this build's.
    from harness.config import load_config

    cfg = load_config(ROOT / "config/pipeline.yaml", mode="trial")
    with pytest.raises(wf.WorkflowError) as e:
        wf.validate(saved, cfg, ROOT / "config/pipeline.yaml")
    assert run_build.WORDS in str(e.value), str(e.value)
    assert {p.name: p.read_bytes() for p in run.iterdir() if p.is_file()} == before
