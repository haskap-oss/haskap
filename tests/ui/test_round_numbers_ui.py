# tests/ui/test_round_numbers_ui.py
# Purpose: Checks that the pages read a paused and resumed run's round numbers as the
#   records hold them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Older records (the resumed build numbered round 4, the paused call ended "error", the
# checkpoint at round 0, 0 rounds used) are read as written, never renumbered; current
# records (round 3 again, the paused call ended "paused") read round 3 on every page.
# Synthetic records, through the real writer (tests/support/audit_fixture).

from __future__ import annotations

import json
import re

import pytest

from harness.record import events
from harness.ui import execution, reader, run_graph
from tests.support import audit_fixture as af

ID = {"stage": "build", "role": "builder", "ticket_id": "T-1", "builder_id": "builder-x",
      "candidate_id": "candidate-a"}


# Returns the RoleStarted and RoleEnded events of one builder call in round rnd ending
# with outcome.
def _call(rnd: int, outcome: str) -> list:
    return [events.RoleStarted(**ID, round=rnd), events.RoleEnded(**ID, round=rnd, outcome=outcome)]


# Writes a run paused before sending round 3's build, and its resume, in the older (old)
# or current record shapes.
# Inputs: paused_round is the round its request_limit_paused names; another round makes
# round 3's "error" a failure it did not pause at.
# Returns: the paused and resumed run folders.
def _lineage(tmp_path, *, old: bool, paused_round: int = 3):
    runs = tmp_path / ("old" if old else "new")
    paused = af.write(
        runs / "run-paused", af.run_start(), af.round_start(1), *_call(1, "ok"), af.build(round=1),
        af.round_start(2), *_call(2, "ok"), af.build(round=2, branch="b2"),
        events.RoleStarted(**ID, round=3),
        events.RequestLimitPaused(reason="limit", detail="Paused before sending: stand-in.",
                                  agent="builder", round=paused_round, used=13, limit=13),
        events.RoleEnded(**ID, round=3, outcome="error" if old else "paused"),
        events.BudgetCheckpoint(ticket_id="T-1", round=0 if old else 3, stage="build",
                                checkpoint_id="cp-1", sha256="0" * 64, path="checkpoints/cp-1",
                                detail="paused", recorded_usd=0.0, envelope_usd=0.0,
                                working_usd=0.0),
        af.outcome("paused_scope", rounds_used=0 if old else 2), af.run_end())
    n = 4 if old else 3
    resumed = af.write(
        runs / "run-resumed", af.run_start(resumed_from="run-paused"),
        events.RunResumed(resumed_from="run-paused", conversations="", detail=""),
        af.round_start(n), *_call(n, "ok"), af.build(round=n, branch=f"b{n}"),
        af.outcome("awaiting_approval", rounds_used=n), af.run_end())
    return paused, resumed


# Returns every round number written as "Round N" or "round N" anywhere in obj's JSON.
def _rounds_said(obj) -> set[int]:
    return {int(x) for x in re.findall(r"[Rr]ound (\d+)", json.dumps(obj))}


# The resumed run's round is the number its records give (4 for older records, 3 for
# current) in the execution model, the graph and the milestones.
@pytest.mark.parametrize("old, number", [(True, 4), (False, 3)])
def test_the_resumed_round_is_read_as_the_records_number_it(tmp_path, old, number):
    _paused, resumed = _lineage(tmp_path, old=old)
    ex = execution.model(resumed)
    assert [r["number"] for r in ex["rounds"]] == [number]
    assert {c["round"] for r in ex["rounds"] for c in r["candidates"]} == {number}
    graph = run_graph.build(resumed)
    said = _rounds_said(graph)
    assert number in said and ({3, 4} - {number}).isdisjoint(said), said
    view = reader.live_view(resumed)
    stones = {m["id"] for m in view["milestones"]}
    assert f"round{number}" in stones and f"round{7 - number}" not in stones, stones


# A paused call reads as paused, and the record says so.
@pytest.mark.parametrize("old, paused_round, state", [(False, 3, "paused")])
def test_the_paused_call_reads_as_its_record_says(tmp_path, old, paused_round, state):
    paused, _resumed = _lineage(tmp_path, old=old, paused_round=paused_round)
    ex = execution.model(paused)
    [x] = [x for x in ex["executions"] if x["role"] == "builder" and x["round"] == 3]
    assert x["state"] == state, x
    [ended] = [e for e in reader.read_audit(paused)
               if isinstance(e, events.RoleEnded) and e.round == 3]
    assert ended.outcome == ("error" if old else "paused"), "read, never rewritten"
    [o] = [e for e in reader.read_audit(paused) if isinstance(e, events.TicketOutcome)]
    assert o.rounds_used == (0 if old else 2)
