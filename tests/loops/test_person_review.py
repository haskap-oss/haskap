# tests/loops/test_person_review.py
# Purpose: Checks declaration-driven human states, durable Person review decisions and report-only outcomes.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from harness.loop import person_review
from harness.loop.engine import Engine, status_of
from harness.record import annotations, artifacts
from harness.record import person_review as decisions
from harness.workflow import composed


def test_human_step_compiles_with_viewable_inputs_and_send_back_route():
    steps = [{"id": "s1", "mode": "write", "outputs": [{"kind": "document"}]},
             {"id": "s2", "type": "human", "of": "s1", "revisions": 1}]
    machine = composed.machine(steps)
    assert machine["states"]["s2"]["action"] == "human"
    assert machine["states"]["s2"]["of"] == "s1"
    assert {"if": "review_revise & step_rounds_left", "to": "s1"} in machine["states"]["s2"]["next"]
    assert machine["states"]["final"]["action"] == "judge"


def _engine(run_dir, name="s2"):
    return SimpleNamespace(root_run_id="root", phase=SimpleNamespace(index=0), run_dir=run_dir,
                           facts={}, iteration=1, _visit=lambda _name: 1,
                           _write=lambda *args, **kwargs: None)


def test_person_review_pauses_then_approves_on_resume(tmp_path):
    engine = _engine(tmp_path)
    st = SimpleNamespace(of_="s1")
    paused = person_review.act(engine, "s2", st)
    assert paused.status == "awaiting_review" and paused.paused
    rid = person_review.request_id(engine, "s2")
    model = artifacts.record(tmp_path, name="model.step", kind="cad-model", step="s1",
                             store="candidate:model")
    note = annotations.create(tmp_path, text="Looks right", author="owner",
                              anchors=[{"artifact": model["id"], "version": 1, "kind": "part"}])
    decision = decisions.decide(tmp_path, "approved", by="owner", notes=[note["id"]],
                                request_id=rid)
    assert decision["state"] == "approved"
    assert decisions.decide(tmp_path, "approved", by="owner", notes=[note["id"]],
                            request_id=rid) == decision
    assert person_review.act(engine, "s2", st) is None
    assert engine.facts["review"]["verdict"] == "accept"
    assert engine.facts["review"]["notes"][0]["anchors"] == note["anchors"]
    assert annotations.get(tmp_path, note["id"])["status"] == "resolved"


def test_person_review_send_back_uses_existing_review_guard(tmp_path):
    engine = _engine(tmp_path)
    st = SimpleNamespace(of_="s1")
    person_review.act(engine, "s2", st)
    decisions.decide(tmp_path, "sent_back", by="owner", notes=[],
                     revision="rev-1", request_id=person_review.request_id(engine, "s2"))
    assert person_review.act(engine, "s2", st) is None
    assert engine.facts["review"]["verdict"] == "revise"
    assert engine.facts["review_for"]["s1"]["revision"] == "rev-1"


def test_viewable_reports_wait_for_person_review_but_plain_reports_keep_the_old_end():
    assert status_of("completed", produces_candidate=False, gate_passed=None,
                     human_approved=False, viewable=True) == ("awaiting_review", "")
    assert status_of("completed", produces_candidate=False, gate_passed=None,
                     human_approved=False, viewable=False) == ("report_ready", "")
    assert status_of("negative_result", produces_candidate=False, gate_passed=None,
                     human_approved=False, viewable=True) == ("awaiting_review", "")


def test_engine_action_returns_the_human_pause_instead_of_discarding_it(tmp_path):
    engine = _engine(tmp_path)
    async def human(name, st):
        return person_review.act(engine, name, st)
    engine._a_human = human
    st = SimpleNamespace(action="human", step="s2", of_="s1")
    ended = asyncio.run(Engine._act(engine, "s2", st))
    assert ended is not None and ended.paused and ended.status == "awaiting_review"
