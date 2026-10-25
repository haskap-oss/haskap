# tests/subscriptions/test_claude_turn_reads_to_the_end.py
# Purpose: Checks that a Claude Code turn is read to the end of what Claude Code
#   printed, not only until its process is seen to have exited.
# Used by: pytest (scripts/run_tests.py collects it).
# Claude Code prints a turn's rate_limit_event and its result and then exits; one thread
# reads its output into a queue. The turn ends at the reader's end-of-output marker, so
# lines printed just before the exit are still read when the reader is scheduled late
# under load. Runs the pinned Claude Code against the stand-in Anthropic of
# tests/support/claude_standin.py; Claude Code gets one message and its input then ends,
# and the reader is held back until the process has exited.

from __future__ import annotations

from tests.subscriptions.test_claude_runtime import (  # noqa: F401
    _late_reader,
    _no_claude_left,
    _turn,
    lift_claude_relay,
    pytestmark,
    world,
)

# A limit printed just before Claude Code exits is read:
# tests/subscriptions/test_claude_runtime.py::test_a_confirmed_limit_ends_the_turn_with_claude_s_reset_time.


# Checks that an answer printed just before Claude Code exits is collected in full from
# its result line while the reader is delayed, and that no Claude Code process is left.
def test_an_answer_printed_just_before_claude_code_exits_is_read(world, monkeypatch):  # noqa: F811
    world.queue({"text": "the whole answer"})
    _late_reader(monkeypatch)
    rt, _, out = _turn()
    assert out.status == "completed" and out.text == "the whole answer"
    c = out.collection
    assert (c["source"], c["chars"], c["result_read"]) == ("result", len("the whole answer"), True)
    assert rt.boundary["collection"] == c
    _no_claude_left(rt)
