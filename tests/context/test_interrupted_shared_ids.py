# tests/context/test_interrupted_shared_ids.py
# Purpose: Checks that a tool call Haskap finished, whose result never reached the runtime,
#   is reported as having taken effect when the runtime and the journal share its id.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.context import continuity

JOURNAL = [
    {"call_id": "call-1", "state": "started", "tool": "write_file", "args": '{"path": "a"}'},
    {"call_id": "call-1", "state": "finished", "tool": "write_file"},
    {"call_id": "call-2", "state": "started", "tool": "run", "args": '{"cmd": "make"}'},
]


# The runtime still lists call-1 (finished in the journal) and call-2 (open there) as
# started: call-1 is effect_found, call-2 told_agent, each once.
def test_a_finished_call_with_a_shared_id_is_effect_found():
    started = [{"id": "call-1", "tool": "write_file", "arguments": {"path": "a"}},
               {"id": "call-2", "tool": "run", "arguments": {"cmd": "make"}}]
    out = continuity.interrupted(JOURNAL, started)
    assert sorted((o["tool_call_id"], o["resolution"]) for o in out) == [
        ("call-1", "effect_found"), ("call-2", "told_agent")]
    assert "do not run it again" in continuity.interrupted_note(out)


# Without the runtime's list nothing finished is reported.
def test_without_started_items_only_open_calls_are_reported():
    out = continuity.interrupted(JOURNAL)
    assert [(o["tool_call_id"], o["resolution"]) for o in out] == [("call-2", "told_agent")]
