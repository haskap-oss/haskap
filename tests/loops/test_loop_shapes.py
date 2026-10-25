# tests/loops/test_loop_shapes.py
# Purpose: Checks the loops' shared shapes: loop and context events, loop
#   specifications, the run state chain and the loop statuses.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every loop and context event reads back from its audit line; a loop
# specification without a bound is refused; the run state is an append-only chain
# that refuses gaps and detects tampering; and the statuses paused_by_owner,
# target_unmet and blocked_external are in every set that decides behaviour.

from __future__ import annotations

import json
from typing import get_args

import pytest
import yaml
from pydantic import ValidationError

from harness.loop import spec as loopspec
from harness.loop import state
from harness.record import events, statuses

ONE_OF_EACH = {
    "loop_started": {"ticket_id": "T", "blueprint": "measured-optimization", "phase_index": 0,
                         "spec_sha256": "a" * 64, "bounds": {"iterations": 6}, "success": ["target_met"],
                         "scope_sha256": "b" * 64, "state_version": 1},
    "loop_decision": {"ticket_id": "T", "blueprint": "b", "iteration": 3, "from_state": "verify",
                          "to_state": "repair", "guard": "repairs_left", "reason": "AC2 is not met",
                          "progress": ["AC1 verified"], "bounds_left": {"iterations": 3},
                          "state_version": 7},
    "loop_outcome": {"ticket_id": "T", "blueprint": "b", "kind": "negative_result",
                         "status": "report_ready", "detail": "H1 not supported", "iterations": 2,
                         "best": {"candidate_id": "a-r1"}, "state_version": 9},
    "loop_handoff": {"ticket_id": "T", "outcome": "handed", "from_blueprint": "long-horizon",
                     "from_phase": 0, "to_blueprint": "quality-refinement", "to_phase": 1,
                     "upstream_outcome": "completed",
                     "artifacts": [{"artifact": "candidate", "type": "candidate", "into": "produce"}],
                     "candidate_id": "c3", "commit": "abc", "lineage": [{"candidate_id": "c3"}],
                     "carried": {"requirements": [{"id": "AC1"}]}, "words": "Handed candidate c3",
                     "sha256": "9" * 64, "taken_up_from": "run-x"},
    "state_checkpoint": {"ticket_id": "T", "version": 3, "sha256": "c" * 64,
                             "path": "state/v000003.json", "reason": "session_change",
                             "agent": "builder", "conversation_id": "k1"},
    "ledger_verified": {"ticket_id": "T", "requirement_id": "AC2", "status": "verified",
                            "by": "haskap:tests", "evidence": ["rec:junit.xml#t"], "commit": "abc",
                            "iteration": 1, "state_version": 4},
    "ledger_finding": {"ticket_id": "T", "finding_id": "F1", "detector": "placeholder",
                           "requirement_ids": ["AC1"], "detail": "app.py:3 TODO", "refs": [],
                           "blocking": True, "agent": "builder", "iteration": 1},
    "repair_requested": {"ticket_id": "T", "iteration": 1, "attempt": 1, "requirement_ids": ["AC1"],
                             "finding_ids": ["F1"], "agent": "builder"},
    "stall_diagnosed": {"ticket_id": "T", "iteration": 2, "cause": "environment",
                            "signals": ["ModuleNotFoundError: numpy"], "action": "external_blocker"},
    "measurement": {"ticket_id": "T", "measurement_id": "m1", "purpose": "baseline", "commit": "abc",
                        "command_id": "bench", "protected_sha256": "d" * 64, "seed": 0,
                        "env_sha256": "e" * 64, "metrics": {"seconds": 0.5}, "exit_code": 0,
                        "seconds": 1.2, "raw_ref": "loop/measurements/m1/"},
    "context_supplied": {"ticket_id": "T", "agent": "builder", "role": "builder",
                             "conversation_id": "k1", "kind": "brief", "brief_sha256": "f" * 64,
                             "state_version": 3, "included": {"constraints": ["C1"]}, "chars": 900},
    "context_condensed": {"ticket_id": "T", "agent": "builder", "role": "builder",
                              "conversation_id": "k1", "runtime": "claude_code", "trigger": "auto",
                              "pre_tokens": 156000, "observed_by": "runtime_event"},
    "session_continued": {"ticket_id": "T", "agent": "builder", "role": "builder",
                              "from_conversation": "k1", "to_conversation": "k2", "reason": "milestone",
                              "checkpoint_version": 5, "validated": True,
                              "checks": [{"name": "goal", "ok": True, "detail": ""}]},
    "context_restored": {"ticket_id": "T", "origin_run_id": "run-x", "state_version": 6,
                             "validated": True, "checks": []},
    "handoff_supplied": {"ticket_id": "T", "agent": "builder", "role": "builder",
                             "from_model": "a", "from_route": "claude", "to_model": "b",
                             "to_route": "codex", "brief_sha256": "1" * 64, "state_version": 4,
                             "conversation_id": "k3", "validated": True, "checks": []},
    "context_usage": {"ticket_id": "T", "agent": "builder", "role": "builder", "conversation_id": "k1",
                          "runtime": "codex", "measured_by": "runtime", "last_input_tokens": 84120,
                          "context_window": 200000, "window_source": "runtime", "supplied_chars": 9000,
                          "compactions": 1},
    "operation_ambiguous": {"ticket_id": "T", "kind": "tool_call", "tool_call_id": "call_1",
                                "tool": "shell", "detail": "pytest -x", "resolution": "told_agent",
                                "agent": "builder"},
    "loop_target_set": {"ticket_id": "T", "metric": "seconds", "direction": "min", "ratio": 5.0,
                        "baseline": 0.1365, "target": 0.0273, "measurement_ids": ["m1-ab"]},
}


# Checks that ONE_OF_EACH covers every loop event and that each one, written as an
# audit line and parsed back, equals the original apart from its timestamp.
def test_every_loop_and_context_event_reads_back_from_its_line():
    assert {c.EVENT for c in events.LOOP_EVENTS} == set(ONE_OF_EACH)
    for name, fields in ONE_OF_EACH.items():
        cls = events.EVENTS[name]
        line = json.loads(json.dumps(cls(**fields).to_record("run-1")))
        back = events.parse(line)
        assert type(back) is cls and back.model_dump(exclude={"ts"}) == \
            cls(**fields).model_dump(exclude={"ts"})


# Checks that events.parse raises UnreadableEvent for an unknown outcome kind and
# for an undeclared field.
def test_a_line_outside_the_declared_shape_is_refused():
    line = events.LoopOutcome(**ONE_OF_EACH["loop_outcome"]).to_record("r")
    with pytest.raises(events.UnreadableEvent):
        events.parse({**line, "kind": "done"})          # not one of the five kinds
    with pytest.raises(events.UnreadableEvent):
        events.parse({**line, "verdict": "trust me"})   # no such field


# Checks that the three loop statuses are TicketStatus values and terminal in the
# UI, and that only paused_by_owner is resumable.
def test_new_statuses_are_in_the_vocabulary_and_the_resumable_set():
    from harness.pipeline import TicketStatus
    from harness.ui.reader import TERMINAL_STATUSES

    new = {"paused_by_owner", "target_unmet", "blocked_external"}
    assert new <= set(get_args(TicketStatus))
    assert new <= TERMINAL_STATUSES
    assert "paused_by_owner" in statuses.RESUMABLE
    assert not ({"target_unmet", "blocked_external"} & statuses.RESUMABLE)


GOOD = """
start: decompose
states:
  decompose: {action: call, agent: lead, schema: QuestionsOut, next: [{else: investigate}]}
  investigate: {action: fanout, agent: helper, schema: ResearchFindingsOut, over: open_questions,
                iteration: true, next: [{else: gaps}]}
  gaps:
    action: check
    check: support_consistency
    next:
      - {if: "gaps_remain & progress_made & bounds_left", to: investigate}
      - {else: done}
  done: {action: end, outcome: completed}
success: [all_required_verified]
"""


# Parses loop specification YAML into a validated LoopSpec.
# Errors: pydantic ValidationError for an ill-formed specification.
def _spec(text: str) -> loopspec.LoopSpec:
    return loopspec.LoopSpec.model_validate(yaml.safe_load(text))


# Checks that GOOD loads, lists its guarded edges, knows which transitions are
# declared and has a sha256.
def test_a_bounded_machine_loads_and_names_its_edges():
    s = _spec(GOOD)
    assert ("gaps", "investigate", "gaps_remain & progress_made & bounds_left") in s.edges()
    assert s.declared("gaps", "done") and not s.declared("decompose", "done")
    assert len(s.sha256()) == 64


# Checks that a missing bound guard, an unknown state, check, guard or schema, a
# fanout without `over`, and an unreachable state are each refused with a reason.
@pytest.mark.parametrize("change, why", [
    (("gaps_remain & progress_made & bounds_left", "gaps_remain & progress_made"), "no bound guard"),
    (("{else: done}", "{else: nowhere}"), "unknown state"),
    (("check: support_consistency", "check: vibes"), "unknown check"),
    (("progress_made & bounds_left", "feels_done & bounds_left"), "unknown guard"),
    (("schema: QuestionsOut", "schema: AnythingOut"), "unknown schema"),
    (("over: open_questions,", ""), "needs `over`"),
    (("decompose: {action: call, agent: lead, schema: QuestionsOut, next: [{else: investigate}]}",
      "decompose: {action: call, agent: lead, schema: QuestionsOut, next: [{else: done}]}"),
     "unreachable"),
])
def test_an_unbounded_or_ill_formed_machine_is_refused(change, why):
    text = GOOD.replace(*change)
    assert text != GOOD
    with pytest.raises(ValidationError, match=why):
        _spec(text)


# Checks that a machine with a state that can never reach an end is refused.
def test_a_state_that_can_never_end_is_refused():
    text = GOOD.replace("      - {else: done}", "      - {else: investigate}")
    with pytest.raises(ValidationError, match="never reach an end"):
        _spec(text)


# Checks that Bounds refuses values above the hard maxima, that lowered() never
# raises a bound, and that raised() past the maxima is refused.
def test_bounds_cannot_pass_the_hard_maxima():
    with pytest.raises(ValidationError, match="hard maxima"):
        loopspec.Bounds(iterations=51)
    b = loopspec.Bounds()
    assert b.lowered(iterations=99, requests=100).iterations == b.iterations
    assert b.lowered(requests=100).requests == 100
    with pytest.raises(ValidationError):
        b.raised(requests=5000)


# Returns an initial run state document for `run_id` with one criterion and one
# constraint.
def _doc(run_id="run-1"):
    return state.initial(run_id=run_id, root_run_id=run_id, goal={"ticket_id": "T"},
                         scope={"accepted_sha256": "x", "requirements": ["AC1"]},
                         constraints=[{"id": "C1", "text": "no new dependencies"}],
                         protected={}, permissions={}, workflow={"state": "start"},
                         ledger={"items": []}, bounds={})


# Checks that state versions are written in order and chained by sha256, and that
# a replayed, stale or forged version and a version edited on disk are refused.
def test_run_state_is_an_append_only_checked_chain(tmp_path):
    v, sha, path = state.write(tmp_path, _doc(), "start")
    assert (v, path.name) == (1, "v000001.json")
    second = state.advance(state.latest(tmp_path), workflow={"state": "verify"})
    state.write(tmp_path, second, "transition")
    assert [e["version"] for e in state.versions(tmp_path)] == [1, 2]
    assert state.versions(tmp_path)[1]["previous_sha256"] == sha
    assert state.latest(tmp_path)["workflow"]["state"] == "verify"
    # a skipped or replayed version is refused
    with pytest.raises(state.StateError, match="next version"):
        state.write(tmp_path, second, "transition")
    stale = state.advance(state.read(tmp_path, 1), workflow={"state": "x"})
    with pytest.raises(state.StateError):
        state.write(tmp_path, stale, "transition")
    # the right number, but not continuing the recorded chain
    forged = {**state.advance(state.latest(tmp_path)), "previous_sha256": "0" * 64}
    with pytest.raises(state.StateError, match="does not continue"):
        state.write(tmp_path, forged, "transition")
    # a version changed after it was written is detected
    p = tmp_path / "state" / "v000002.json"
    p.write_text(p.read_text().replace("verify", "final"))
    with pytest.raises(state.StateError, match="sha256"):
        state.latest(tmp_path)


# Checks that adopt() continues the origin's chain in the new run as version 2,
# records where it came from, keeps the constraints, and accepts further versions.
def test_a_resumed_run_adopts_the_origin_and_continues_its_chain(tmp_path):
    origin, new = tmp_path / "a", tmp_path / "b"
    state.write(origin, _doc("a"), "start")
    last = state.latest(origin)
    sha = state.versions(origin)[-1]["sha256"]
    v, _, _ = state.adopt(new, last, run_id="b", origin_sha256=sha)
    doc = state.latest(new)
    assert v == 2 and doc["run_id"] == "b"
    assert doc["resumed_from"] == {"run_id": "a", "version": 1, "sha256": sha}
    assert doc["constraints"] == last["constraints"]
    state.write(new, state.advance(doc), "transition")
    assert state.latest(new)["version"] == 3
