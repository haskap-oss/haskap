# tests/subscriptions/test_runtime_record_recovery_codex.py
# Purpose: Checks that a resumed run takes up, from the pinned Codex's own session
#   rollout, an answer Codex delivered and Haskap failed to read, without a new request.
# Used by: pytest (scripts/run_tests.py collects it).
# harness.subscription.runtime_records reads the rollout the pinned Codex writes.
# Haskap's failure to read the delivered answer is simulated by making the answer check
# refuse everything during the first call, as a collector that lost part of the text
# would; Codex itself works as usual.

from __future__ import annotations

import json

from harness.subscription import runtime_records as rr
from tests.subscriptions.test_runtime_record_recovery_claude import (
    lost_then_resumed,
    origin_records,
)
from tests.subscriptions.test_subscription_codex import (  # noqa: F401
    _run,
    plan,
    pytestmark,
    world,
)
from tests.support.standin_responses import text


# Checks that the resumed call gets the lost answer from Codex's rollout file with no
# further request, and that plan.json records where it was recovered from.
def test_a_lost_answer_is_taken_up_from_codex_s_rollout(plan, world, config, monkeypatch,  # noqa: F811
                                                        tmp_path):
    plan["script"] = lambda body, n: text('{"answer": "kept", "note": null}')
    rr._ATTEMPTED.clear()

    # Runs one Codex call on the stand-in plan with the given resume and replay folders.
    def call(resume_dir, replay_from):
        return _run(world, config, resume_dir=resume_dir, replay_from=replay_from)

    origin, conv = lost_then_resumed(monkeypatch, tmp_path, call)
    origin_records(origin, conv, "change VALUE to 2")
    sent = len(plan["api"].responses())
    assert sent == 2, "the task, and the request for the answer only"
    new = tmp_path / "runs" / "run-resumed"
    rr.prepare(origin, new)
    # A builder's answer describes edits: taken up only with its edits kept,
    # as the build stage says when it adopts the run's commit of them.
    kept = rr.WORK_KEPT.set(True)
    try:
        out, _ = call(resume_dir=new / "conversations", replay_from=origin / "conversations")
    finally:
        rr.WORK_KEPT.reset(kept)
    assert out is not None and out.answer == "kept"
    assert len(plan["api"].responses()) == sent, "no request for the recovered call"
    rec = json.loads((new / "conversations" / conv.id.hex / "plan.json").read_text())
    prov = rec["recovered_from_runtime_record"]
    assert "rollout-" in prov["record_file"] and prov["provider"] == "openai"
    assert prov["turn_id"] and len(prov["later_valid_answers"]) == 1
