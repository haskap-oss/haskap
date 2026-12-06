# tests/ui/test_team_review.py
# Purpose: Checks how the connection problems of a team are grouped
#   (harness/workflow/connection_problems.py): one group per connection with who needs it and who
#   cannot start without it, the fixing step and its Settings anchor; a refusal for independence is
#   no connection problem.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations


# Builds one agent's policy row; each entry is (route, model, available, refusal kind).
def _row(aid, name, *entries):
    return {"id": aid, "name": name, "chain": [
        {"route": r, "model": m, "available": ok, "kind": "" if ok else kind}
        for r, m, ok, kind in entries]}


# connection_problems.group gives one group per route with who needs it and who cannot
# start (every entry a connection problem), the fixing step and its Settings anchor; a
# refusal for independence is no connection problem.
def test_connection_problems_are_grouped_per_connection_with_who_cannot_start():
    from harness.workflow import connection_problems as cp

    off = ("openai", "openai/gpt-5.6-terra", False, "not_connected")
    rows = [_row("research", "Research", off, ("anthropic", "anthropic/claude-sonnet-5", True, "")),
            _row("coordinator", "Coordinator", off),
            _row("escalation", "Escalation summary", off),
            # An entry refused for another reason is not a connection problem.
            _row("security", "Security reviewer", off,
                 ("glm-coding", "glm-coding/glm-5.3", False, "independence")),
            _row("design", "Architecture reviewer", ("chatgpt", "chatgpt/gpt-6.1-sol", False, "not_permitted"),
                 ("kimi", "kimi/kimi-k3", True, ""))]
    groups = cp.group(rows)
    assert [g["route"] for g in groups] == ["openai", "chatgpt"]
    o, c = groups
    assert o["needed_by"] == ["Research", "Coordinator", "Escalation summary", "Security reviewer"]
    # Only agents whose every entry is a connection problem cannot start "until this is done".
    assert o["cannot_start"] == ["Coordinator", "Escalation summary"]
    assert "Add your" in o["message"] and "Settings, Models" in o["message"]
    assert c["needed_by"] == ["Architecture reviewer"] and c["cannot_start"] == []
    assert c["message"].startswith("Turn ") and "back on" in c["message"]
    assert o["anchor"] == "#settings/models/openai"

