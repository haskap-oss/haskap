# tests/review_gate/test_review_carried_session.py
# Purpose: Checks that a resumed reviewer whose runtime session continued from the
#   interrupted run is credited with the tool calls that run's trace recorded under the
#   same conversation, and that a new session is credited with nothing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The interrupted call's tool calls count as observed and are copied into the resuming
# run's trace with harness.session_began_in. The tests go through the real make_stages
# review stage; the reviewer's model call (sdk_stages.run_traced_role) is replaced.

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import VerdictOut
from harness.agents.sdk_stages import make_stages
from harness.config import ModelSpec
from harness.decide.review_quality import change_of, invalid_reasons
from harness.models import Approach, Role
from harness.record.audit import AuditLog
from harness.record.observability import TraceLog, Tracer
from harness.review.blind import to_review_packet

SPEC = ModelSpec(model="openai/gpt-6.1-sol")
CHANGED = "src/paginate.py"


# Provides review stages for run r1 resumed from run r0 under tmp_path, with a tracer
# on r1's trace. Returns: a namespace with cfg, runs and stages.
@pytest.fixture
def world(config, tmp_path):
    runs = tmp_path / "runs"
    cfg = config.model_copy(update={"snapshot_root": tmp_path / "snapshots", "runs_root": runs})
    AuditLog(runs, "r0")
    stages = make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="r1", audit=AuditLog(runs, "r1"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")], ticket_id="T-1",
        resumed_from="r0", tracer=Tracer(TraceLog(runs, "r1")))
    return SimpleNamespace(cfg=cfg, runs=runs, stages=stages)


# Replaces sdk_stages.run_traced_role with a reviewer that records, on run r0's trace
# under the conversation key the origin would have used, a view of the changed file,
# then answers pass without a tool call of its own.
# Inputs: resumed sets whether the runtime reports that the session went on.
# Side effects: monkeypatches sdk_stages.run_traced_role.
def _reviewer(monkeypatch, world, *, resumed: bool):
    # Stand-in for run_traced_role: asserts a replay origin is passed, writes
    # the origin's tool span, and returns a pass verdict with an info object
    # carrying `resumed`.
    async def fake(*, span_ids=None, **kw):
        span_ids.append("span-1")
        assert kw.get("replay_from") is not None, "the same candidate: its session may go on"
        was = sdk_stages.origin_key(kw["replay_from"], kw["role"], kw["spec"].model, VerdictOut,
                                    kw["identity"],
                                    instructions=sdk_stages.role_instructions(kw["role"],
                                                                              world.cfg)).hex
        Tracer(TraceLog(world.runs, "r0")).tool_span(
            stage="review", role=kw["role"], ticket_id="T-1", candidate_id="candidate-a",
            round=1, conversation_id=was, parent_span_id=None, tool_name="file_editor",
            tool_input=json.dumps({"command": "view", "path": CHANGED}),
            tool_output="def page(n):\n    end = n\n", outcome="ok", attributes={})
        return VerdictOut(verdict="pass", reasoning="page in src/paginate.py now ends at n, "
                          "and nothing reads outside the list.", checked=[CHANGED]), \
            SimpleNamespace(resumed=resumed)

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


# Runs the security review stage on a packet built from ticket and build.
# Returns: the stage's verdict.
def _review(world, ticket, build, tmp_path):
    snapshot = tmp_path / "snap"
    snapshot.mkdir(exist_ok=True)
    packet = to_review_packet(ticket=ticket, build=build, config=world.cfg)
    return asyncio.run(world.stages.review(packet, SPEC, Role.SECURITY_REVIEWER, snapshot,
                                           "candidate-a", 1))


# Returns the "unobserved..." reasons review_quality gives for `verdict` as a pass on
# the change in `diff`.
def _unobserved(verdict, diff) -> list[str]:
    return [r for r in invalid_reasons(
        verdict="pass", reasoning=verdict.reasoning, checked=verdict.checked,
        exposure=verdict.exposure, change=change_of(diff.patch, diff.files))
        if r.startswith("unobserved")]


# Checks that a continued session's verdict lists the changed file as viewed, has no
# unobserved reason, and that the copied tool spans on r1's trace name r0 as the
# session's origin.
def test_a_session_that_went_on_is_credited_with_what_it_observed_before(
        world, monkeypatch, ticket, build, diff, tmp_path):
    _reviewer(monkeypatch, world, resumed=True)
    verdict = _review(world, ticket, build, tmp_path)
    assert CHANGED in verdict.exposure.files_viewed
    assert _unobserved(verdict, diff) == []
    # On this run's own trace, saying where the session began.
    rows = [json.loads(ln) for ln in (world.runs / "r1" / "spans.jsonl").read_text().splitlines()]
    carried = [r for r in rows if r.get("tool_name") == "file_editor"]
    assert carried and all((r.get("attributes") or {}).get("harness.session_began_in") == "r0"
                           for r in carried)


# Checks that a session that did not continue is credited with no viewed files and its
# pass is still refused as unobserved.
def test_a_new_session_is_credited_with_nothing_it_did_not_observe(
        world, monkeypatch, ticket, build, diff, tmp_path):
    _reviewer(monkeypatch, world, resumed=False)
    verdict = _review(world, ticket, build, tmp_path)
    assert verdict.exposure.files_viewed == ()
    assert _unobserved(verdict, diff), "its pass still has to show its work"
