# tests/support/catalogue.py
# Purpose: Takes capabilities away from one catalogue entry, for one test.
# Used by: tests/planning/test_agent_profiles_api.py, tests/planning/test_task_planner.py,
#   tests/providers/test_browser_transport.py, tests/troubleshooting/test_troubleshooting_explain.py.
# The real catalogue (harness/catalog/models.yaml) records every assignable model with the
# capabilities its provider documents, so a test about a model that lacks tool calls or image input
# takes them away from one entry for the test's duration: the capability table and model_info (and
# so availability.of and workflow resolution) then read the entry without them.

from __future__ import annotations


# Leaves catalogue entry `ref` with only the capabilities in `keep`, for the test's duration.
# Errors: KeyError when the catalogue has no entry `ref`.
# Side effects: monkeypatches enforcement's capability and info tables (loading them first).
def without_caps(monkeypatch, ref: str, keep: tuple[str, ...] = ()) -> None:
    from harness.catalog import enforcement

    enforcement._capability_table()
    caps = tuple(c for c in enforcement._TABLE[ref] if c in keep)
    monkeypatch.setitem(enforcement._TABLE, ref, caps)
    monkeypatch.setitem(enforcement._INFO, ref, {**enforcement._INFO[ref], "caps": caps})
