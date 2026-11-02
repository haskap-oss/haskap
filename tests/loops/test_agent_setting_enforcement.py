# tests/loops/test_agent_setting_enforcement.py
# Purpose: Checks that recorded Communication and Interrupts settings change what agent steps receive and may do.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.loop import steps


def _world(communication="blind", interrupts="silent"):
    return SimpleNamespace(
        config=SimpleNamespace(
            effective_agent_settings={"step-review": {
                "communication": communication, "interrupts": interrupts}},
            all_specs=lambda: (),
        ),
        phase=SimpleNamespace(steps={
            "draft": {"label": "Drafting agent"},
            "review": {"label": "Reviewing agent"},
        }),
        doc={"artifacts": {
            "current": {},
            "steps": {"draft": {"outputs": [{
                "kind": "document", "ref": "rec:draft",
                "text": "The earlier agent's private reasoning and alternatives",
            }]}},
        }},
        handed={}, facts={}, iteration=1, _visit=lambda _name: 1,
    )


def test_blind_steps_withhold_earlier_agents_reasoning(monkeypatch):
    e = _world("blind")
    st = SimpleNamespace(step="review")
    monkeypatch.setattr(steps, "info", lambda _e, _st: {
        "instructions": "Review only the assigned work.",
        "inputs": [{"kind": "document", "from": "draft"}], "outputs": [], "mode": "review"})
    text = "\n".join(steps.assignment_words(e, "review", st))
    assert "Review only the assigned work" in text
    assert "private reasoning and alternatives" not in text
    assert "rec:draft" in text


def test_handoffs_steps_receive_typed_results(monkeypatch):
    e = _world("handoffs")
    st = SimpleNamespace(step="review")
    monkeypatch.setattr(steps, "info", lambda _e, _st: {
        "instructions": "Review the typed result.",
        "inputs": [{"kind": "document", "from": "draft"}], "outputs": [], "mode": "review"})
    text = "\n".join(steps.assignment_words(e, "review", st))
    assert "private reasoning and alternatives" in text
    assert "rec:draft" in text


def test_only_asks_or_higher_may_pause_for_an_answer(monkeypatch, tmp_path):
    st = SimpleNamespace(step="review")
    monkeypatch.setattr(steps, "info", lambda _e, _st: {
        "inputs": [], "outputs": [], "mode": "review"})
    answer = {"done": False, "artifacts": [],
              "needs_input": {"question": "Which criterion matters?", "options": ["A", "B"]}}

    silent = _world("handoffs", "silent")
    refusals = []
    silent._blocker = lambda kind, message: refusals.append((kind, message))
    steps.took_step(silent, "review", st, None, answer)
    assert refusals == []
    assert "needs_input" not in silent.facts
    assert "Interrupts" in silent.facts["step_results"]["review"]["failed"]

    asking = _world("handoffs", "asks")
    asking.run_dir = tmp_path
    asking._blocker = lambda kind, message: asking.facts.update({
        "cause": kind, "blocker_message": message})
    steps.took_step(asking, "review", st, None, answer)
    assert asking.facts["needs_input"]["question"] == "Which criterion matters?"
    assert asking.facts["needs_input"]["request_sha256"]
    assert asking.facts["cause"] == "missing_context"
    from harness.record import interruptions

    assert [r["question"] for r in interruptions.pending(tmp_path)] == ["Which criterion matters?"]
