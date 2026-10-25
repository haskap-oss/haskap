# tests/context/test_helper_context.py
# Purpose: Checks a loop run's helpers: the helper brief names every constraint verbatim and
#   the records the helper can read, and an assignment the runtime sends again under the
#   same tool call id starts no second helper.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.context import continuity
from harness.delegation import handoff
from harness.delegation import tool as dtool
from harness.loop import state as st
from harness.models import Role


# Returns: a delegation node stand-in (a reader helper task with record references) with kw
#   overriding its fields.
def _node(**kw):
    base = {"id": "d1", "permissions": "reader", "round": 0,
            "task": "Check rec:loop/measurements/m3/metrics.json",
            "expected_output": "ResearchFindingsOut", "scope": [], "checks": [],
            "context": "Compare with rec:state/v000002.json#/ledger", "candidate_id": ""}
    return SimpleNamespace(**{**base, **kw})


PARENT = SimpleNamespace(role="lead_researcher", label="Lead Researcher", brief={})


# Checks that outside a loop run the helper brief has no constraints section, and inside one
#   (continuity.ACTIVE set) it lists every constraint verbatim and every referenced record,
#   with the expected output before the constraints.
def test_a_loop_helper_brief_carries_every_constraint_and_its_references(tmp_path):
    run = tmp_path / "run-h"
    doc = st.initial(run_id="run-h", root_run_id="run-h", goal={"ticket_sha256": "a" * 64},
                     scope={"accepted_sha256": "b" * 64}, constraints=[
                         {"id": "C1", "text": "only public sources"},
                         {"id": "C2", "text": "dates 2020 to 2025"}],
                     protected={}, permissions={}, workflow={}, ledger={"items": []}, bounds={})
    st.write(run, doc, "start")
    plain, _ = handoff.brief(_node(), PARENT, tmp_path, accepted={})
    assert "CONSTRAINTS" not in plain, "outside a loop run the brief is unchanged"
    token = continuity.ACTIVE.set(continuity.LoopCall(
        run_dir=run, audit=None, ticket_id="T", agent="lead", role=Role.HELPER, assignment=""))
    try:
        text, _identity = handoff.brief(_node(), PARENT, tmp_path, accepted={})
    finally:
        continuity.ACTIVE.reset(token)
    assert "- C1: only public sources" in text and "- C2: dates 2020 to 2025" in text
    refs = text[text.index("REFERENCES"):]
    for ref in ("rec:loop/measurements/m3/metrics.json", "rec:state/v000002.json#/ledger",
                "rec:state/v000001.json"):
        assert ref in refs
    assert "`evidence`" in text and text.index("EXPECTED OUTPUT") < text.index("CONSTRAINTS")


# Checks that the delegate executor starts one helper for an assignment sent twice under the
#   same tool call id, and a new one for another id or no id.
def test_the_same_tool_call_sent_again_gets_the_helper_it_already_has(monkeypatch):
    asked = []

    # Delegation tree stand-in that records each requested task.
    class Tree:
        # Records task.
        # Returns: an ok result with a new helper id.
        def request(self, handle, task, context, depends_on, follow_up_of, **kw):
            asked.append(task)
            return {"ok": True, "id": f"d{len(asked)}"}

        # Returns: a done status for each id.
        def results(self, handle, ids, wait=True):
            return [{"id": i, "status": "done"} for i in ids]

    import harness.delegation as dlg

    monkeypatch.setattr(dlg, "lookup", lambda h: (Tree(), SimpleNamespace()))
    ex = dtool.HaskapDelegateExecutor("h-1")
    action = dtool.HaskapDelegateAction(operation="assign", task="find X", wait=False)
    for call_id in ("call-7", "call-7", "call-8", ""):
        token = continuity.TOOL_CALL_ID.set(call_id)
        try:
            ex(action)
        finally:
            continuity.TOOL_CALL_ID.reset(token)
    # call-7 twice: one helper; call-8: another; no id (the SDK path): another.
    assert asked == ["find X", "find X", "find X"]
