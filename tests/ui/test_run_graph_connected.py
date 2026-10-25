# tests/ui/test_run_graph_connected.py
# Purpose: Checks that every run's graph is one connected process, whatever its records
#   hold.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A run stopped while its builder worked ends in a node joined to that builder; a Task
# Planner run draws the Task Planner's own work, its card leading to the task it writes,
# never the default pipeline it did not run, also when it ended without a task.
# The records are written by the real writers (tests/support/audit_fixture.py); no agent
# ran.

from __future__ import annotations

from harness.record import events
from harness.ui import run_graph
from tests.support import audit_fixture as F


# Returns the ids of top-level nodes that no edge touches.
def _unjoined(g: dict) -> set[str]:
    top = {n["id"] for n in g["nodes"] if not n.get("parent")}
    ends = {x for e in g["edges"] for x in (e["from"], e["to"])}
    return top - ends


# Returns the SpecStart event that opens a Task Planner run.
def _spec_start() -> events.SpecStart:
    return events.SpecStart(objective="o", config="c", session_id="")


# A run interrupted while its builder worked ends in an outcome node joined from an
# agent, with no unjoined node.
def test_a_run_stopped_while_its_builder_worked_ends_joined_to_it(tmp_path):
    run = F.write(tmp_path / "runs" / "run-stopped", F.run_start(), F.round_start(),
                  F.role_started(builder_id="builder-a", candidate_id="candidate-a"),
                  F.outcome("interrupted"), events.RunInterrupted(), F.run_end())
    g = run_graph.build(run)
    assert any(n["id"] == "outcome" for n in g["nodes"])
    assert not _unjoined(g), _unjoined(g)
    assert any(e["to"] == "outcome" and e["from"].startswith("agent:") for e in g["edges"])


# Returns the graph's node ids.
def _ids(g: dict) -> set[str]:
    return {n["id"] for n in g["nodes"]}


# A Task Planner run that wrote a task draws only the completed Task Planner joined to
# the completed task step, with nothing not reached.
def test_a_planner_run_draws_the_planner_writing_the_task(tmp_path):
    run = F.write(tmp_path / "runs" / "run-spec-ok", _spec_start(),
                  events.SpecTicket(ticket_id="T-7", ticket_path="t.md"), F.run_end())
    g = run_graph.build(run)
    nodes = {n["id"]: n for n in g["nodes"]}
    assert _ids(g) == {"agent:spec", "step:ticket"}, _ids(g)
    assert nodes["agent:spec"]["label"] == "Task Planner"
    assert nodes["agent:spec"]["state"] == "completed"
    assert nodes["step:ticket"]["state"] == "completed" and "T-7" in nodes["step:ticket"]["result"]
    assert any(e["from"] == "agent:spec" and e["to"] == "step:ticket" for e in g["edges"])
    assert not any(n["state"] == "not_reached" for n in g["nodes"])


# A Task Planner run that ended without a task draws the failed planner joined to an
# outcome, and no task step.
def test_a_planner_run_with_no_ticket_is_still_one_process(tmp_path):
    run = F.write(tmp_path / "runs" / "run-spec", _spec_start(),
                  events.SpecNoTicket(reason="error", detail="the provider failed"),
                  F.run_end())
    g = run_graph.build(run)
    nodes = {n["id"]: n for n in g["nodes"]}
    # The task it can no longer write is not drawn as a stage it could reach.
    assert _ids(g) == {"agent:spec", "outcome"}, _ids(g)
    assert nodes["agent:spec"]["state"] == "failed"
    assert not _unjoined(g), _unjoined(g)


# A Task Planner waiting for an answer is drawn waiting, joined to a not-reached task
# step.
def test_a_planner_run_waiting_for_an_answer_can_still_write_its_task(tmp_path):
    run = F.write(tmp_path / "runs" / "run-spec-wait", _spec_start(),
                  events.SpecPaused(waiting_for="human", detail="a question"), F.run_end())
    g = run_graph.build(run)
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["agent:spec"]["state"] == "waiting"
    assert nodes["step:ticket"]["state"] == "not_reached" and nodes["step:ticket"]["label"] == "Task"
    assert not _unjoined(g), _unjoined(g)
