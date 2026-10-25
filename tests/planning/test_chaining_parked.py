# tests/planning/test_chaining_parked.py
# Purpose: Checks that chaining is removed: a configuration naming enable_chaining is refused,
#   the synthesiser is offered only the actions the pipeline acts on, and extend events and
#   fields are not read.
# Used by: pytest (scripts/run_tests.py collects it).
# The enable_chaining setting does not exist: a configuration that names it is refused, and the
# synthesiser is offered, and can answer, only the actions the pipeline acts on. A log line or an
# answer with an extend event or field is not this version's and is refused, never read.

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from harness.agents import resume_lineage
from harness.agents.prompts import system_prompt
from harness.agents.schemas import SynthesisOut
from harness.models import Role, SynthesisDecision


# The synthesiser's prompt offers only select and revise; merge stays answerable (so a model that
# takes it is recorded as refused) but is offered nowhere, extend is neither, and a recorded
# answer with the extend-only field is not taken up on a resume.
def test_the_synthesiser_is_offered_and_may_answer_only_what_the_pipeline_acts_on(tmp_path):
    menu = system_prompt(Role.SYNTHESIZER).split("Return exactly one action:")[1][:1200]
    offered = {ln.split()[0] for ln in menu.splitlines() if "—" in ln and ln.startswith("  ")
               and not ln.startswith("   ")}
    assert offered == {"select", "revise"}, menu
    assert "`extend`" not in menu and "extend  —" not in menu, menu
    schema = SynthesisOut.model_json_schema()["properties"]
    assert set(schema["action"]["enum"]) == {"select", "merge", "revise", "cannot_decide"}
    for field in ("action", "selected_branches"):
        assert not {"merge", "extend"} & set(schema[field]["description"].split()), field
    assert "blocking_to_fix" not in schema, "an extend-only field is offered"
    with pytest.raises(ValidationError):
        SynthesisOut(action="extend", rationale="r")
    with pytest.raises(ValidationError):
        SynthesisDecision(action="extend")
    # An answer with a field this version does not have is not the call's answer
    # (harness.agents.resume_lineage.answer_fits).
    other = {"action": "revise", "rationale": "r", "blocking_to_fix": ""}
    (tmp_path / "plan.json").write_text(json.dumps({"answer": other}))
    assert not resume_lineage.answer_fits(tmp_path, SynthesisOut)


# Every extend-related event line is refused as not this version's (no event class reads it,
# and synthesis has no extend fields).
def test_extend_lines_are_refused_not_read():
    from harness.record import events

    lines = [
        {"event": "synthesis", "ticket_id": "T", "round": 1, "action": "extend",
         "branches": ["b"], "rationale": "r", "blocking_to_fix": "the float compare",
         "refused_extend": "chaining is disabled"},
        {"event": "extend_refused", "ticket_id": "T", "round": 1,
         "detail": "chaining is disabled", "branches": ["b"]},
        {"event": "extend_unavailable", "ticket_id": "T", "round": 2, "branch": "b",
         "contributed": ["google"], "detail": "no family left"},
        {"event": "extend", "ticket_id": "T", "round": 1, "branch": "b", "base_ref": "abc",
         "blocking_to_fix": "x", "contributed": ["google"]},
    ]
    for line in lines:
        with pytest.raises(events.UnreadableEvent):
            events.parse({"run_id": "run-old", "ts": "2026-01-01T00:00:00+00:00", **line})
    assert not {"extend_refused", "extend_unavailable", "extend"} & set(events.EVENTS)


# A pipeline configuration that sets enable_chaining is refused with a ValueError naming it.
def test_turning_chaining_on_in_a_config_file_is_refused_with_the_reason():
    import tempfile as _tempfile
    from pathlib import Path as _Path

    import pytest
    import yaml as _yaml

    from harness.config import load_config

    root = _Path(__file__).resolve().parents[2]
    raw = _yaml.safe_load((root / "config/pipeline.yaml").read_text())
    raw["enable_chaining"] = True
    with _tempfile.TemporaryDirectory() as d:
        cfg = _Path(d) / "pipeline.yaml"
        cfg.write_text(_yaml.safe_dump(raw))
        (_Path(d) / "agents.yaml").write_text((root / "config/agents.yaml").read_text())
        with pytest.raises(ValueError, match="enable_chaining"):
            load_config(cfg)
