# tests/review_gate/test_context_events_pre_rename.py
# Purpose: Checks that context events with the retired `source` field are refused (never
#   renamed into `observed_by`/`measured_by`), and that the current names parse.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.record import events

BASE = {"ticket_id": "T-1", "agent": "builder-a", "role": "builder", "conversation_id": "c1"}


# Checks that context_condensed and context_usage records carrying `source` are refused as
# not this version's, and that `source` is not a field.
def test_a_context_event_with_the_retired_name_is_refused():
    import pytest

    old = [{"event": "context_condensed", **BASE, "runtime": "claude-code", "trigger": "auto",
            "source": "runtime_event"},
           {"event": "context_usage", **BASE, "runtime": "codex", "source": "runtime",
            "last_input_tokens": 84120, "window_source": "runtime", "supplied_chars": 3600}]
    for r in old:
        with pytest.raises(events.UnreadableEvent):
            events.parse(dict(r))
    assert "source" not in events.ContextUsage.model_fields
    assert "source" not in events.ContextCondensed.model_fields


# Checks that measured_by parses as given and that an unknown extra field is refused.
def test_the_new_name_reads_and_wins_and_nothing_else_is_tolerated():
    use = events.parse({"event": "context_usage", **BASE, "runtime": "kimi-code",
                        "measured_by": "estimate", "window_source": "none", "supplied_chars": 10})
    assert use.measured_by == "estimate"
    try:
        events.parse({"event": "context_usage", **BASE, "runtime": "kimi-code", "measured_by": "estimate",
                      "window_source": "none", "supplied_chars": 10, "sauce": "x"})
    except Exception:  # noqa: BLE001 - any refusal; extra fields stay forbidden
        return
    raise AssertionError("an unknown field was accepted")
