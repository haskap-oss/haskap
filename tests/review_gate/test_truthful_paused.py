# tests/review_gate/test_truthful_paused.py
# Purpose: Checks how harness.record.truthful judges a run paused at a usage limit: work
#   still to do may be shown planned, nothing may be shown running, and once the
#   checkpoint is ended (kept stopped) the run counts as finished.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Records are synthetic: trouble_world.plan_limit_pause writes a run paused at a plan's
# usage limit with its checkpoint.

from __future__ import annotations

import json

import pytest

from harness.record import checkpoints, truthful
from harness.ui import reader, run_graph
from tests.support import trouble_world as tw


# Provides (run_dir, live_view, graph) for a run paused at its plan limit, after
# asserting that the unmodified view and graph raise no truthfulness findings.
@pytest.fixture
def paused(tmp_path):
    d = tw.plan_limit_pause(tmp_path)
    lv = reader.live_view(d, destination="acme/widgets")
    graph = run_graph.build(d, destination="acme/widgets")
    assert lv["outcome"]["status"] == "paused_limit" and not lv.get("running")
    assert truthful.unbacked(d, view=lv, graph=graph) == []
    return d, lv, graph


# Returns truthful.unbacked findings after setting the first graph node, and the first
# execution stage if any, to `state` on deep copies of the view and graph.
def _said(d, lv, graph, state: str) -> list[str]:
    lv, graph = json.loads(json.dumps(lv)), json.loads(json.dumps(graph))
    graph["nodes"][0]["state"] = state
    stages = (lv.get("execution") or {}).get("stages") or {}
    if stages:
        next(iter(stages.values()))["state"] = state
    return truthful.unbacked(d, view=lv, graph=graph)


# Checks that a step drawn planned on a paused run is not a finding.
def test_a_paused_run_may_show_its_work_still_to_do_as_planned(paused):
    assert _said(*paused, "planned") == []


# Checks that a step drawn running on a paused run is reported.
def test_nothing_on_a_paused_run_is_shown_running(paused):
    got = _said(*paused, "running")
    assert any("shown running on a paused run" in x for x in got), got


# Checks that after the checkpoint ends with key "kept-stopped", a step drawn planned is
# reported as planned on a finished run.
def test_a_paused_run_kept_stopped_is_finished(paused):
    d = paused[0]
    cp = checkpoints.latest(d)
    checkpoints.end(d, checkpoint_id=cp["checkpoint_id"], key="kept-stopped")
    got = _said(*paused, "planned")
    assert any("shown planned on a finished run" in x for x in got), got
