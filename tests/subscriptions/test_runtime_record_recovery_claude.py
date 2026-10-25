# tests/subscriptions/test_runtime_record_recovery_claude.py
# Purpose: Checks that a resumed run takes up, from the pinned Claude Code's own session
#   transcript, an answer Claude Code delivered and Haskap failed to read, without a new
#   request; also provides the shared helpers for the Codex variant.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_runtime_record_recovery_codex.py imports origin_records and
#   lost_then_resumed.
# harness.subscription.runtime_records reads the transcript the pinned Claude Code
# writes; the GLM Coding Plan runs the same Claude Code. Haskap's failure to read the
# delivered answer is simulated by making the answer check refuse everything during the
# first call, as a collector that lost part of the text would; Claude Code itself works
# as usual.

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from harness.config import load_config
from harness.models import Role
from harness.subscription import plan_role, schema
from harness.subscription import runtime_records as rr
from tests.subscriptions.test_claude_runtime import (  # noqa: F401
    SPEC,
    lift_claude_relay,
    pytestmark,
    world,
)
from tests.support.claude_standin import answer_schema, minimal

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Writes what a run keeps beside a plan call's conversation: a plan_call audit line that
# ended in error and a span carrying the task message.
# Side effects: Writes audit.jsonl and spans.jsonl in run.
def origin_records(run: Path, conv, message: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + 2)) + ".000000Z"
    (run / "audit.jsonl").write_text(json.dumps({
        "ts": ts, "event": "plan_call", "conversation_id": conv.id.hex,
        "thread_id": conv.thread_id, "outcome": "error"}) + "\n")
    (run / "spans.jsonl").write_text(json.dumps({
        "span_id": "s", "parent_span_id": None, "conversation_id": conv.id.hex,
        "prompt": message}) + "\n")


# Runs call once with schema.parse refusing every answer, checks that plan.json says
# no_answer, then restores the real parser.
# Returns: The origin run folder and the call's conversation.
def lost_then_resumed(monkeypatch, tmp_path, call) -> tuple:
    real = schema.parse
    monkeypatch.setattr(schema, "parse", lambda model, text: None)
    origin = tmp_path / "runs" / "run-origin"
    out, conv = call(resume_dir=origin / "conversations", replay_from=None)
    assert out is None and conv.thread_id
    rec = json.loads((origin / "conversations" / conv.id.hex / "plan.json").read_text())
    assert rec["status"] == "no_answer"
    monkeypatch.setattr(schema, "parse", real)
    return origin, conv


# Checks that the resumed builder call gets the lost answer from Claude Code's
# transcript with no further request, and that plan.json records the transcript file it
# came from.
def test_a_lost_answer_is_taken_up_from_claude_code_s_transcript(world, monkeypatch,  # noqa: F811
                                                                 tmp_path):
    from harness.agents import schemas

    world.reply = lambda body, n: {"structured": minimal(answer_schema(body))}
    rr._ATTEMPTED.clear()
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    (tmp_path / "ws").mkdir()

    # Runs one builder call on the claude-code route with the given resume and replay
    # folders.
    def call(resume_dir, replay_from):
        return asyncio.run(plan_role.run_role_on_plan(
            role=Role.BUILDER, spec=SPEC, message="Do the task.",
            response_schema=schemas.BuilderOut, config=config, config_path=CONFIG,
            workspace=tmp_path / "ws", hook_log=tmp_path / "hooks.jsonl",
            provider="claude-code", resume_dir=resume_dir, replay_from=replay_from))

    origin, conv = lost_then_resumed(monkeypatch, tmp_path, call)
    origin_records(origin, conv, "Do the task.")
    sent = len(world.requests)
    new = tmp_path / "runs" / "run-resumed"
    rr.prepare(origin, new)
    # A builder's answer describes edits: taken up only with its edits kept,
    # as the build stage says when it adopts the run's commit of them.
    kept = rr.WORK_KEPT.set(True)
    try:
        out, _ = call(resume_dir=new / "conversations", replay_from=origin / "conversations")
    finally:
        rr.WORK_KEPT.reset(kept)
    assert out is not None and out.what_changed == "stand-in"
    assert len(world.requests) == sent, "no request for the recovered call"
    rec = json.loads((new / "conversations" / conv.id.hex / "plan.json").read_text())
    prov = rec["recovered_from_runtime_record"]
    assert prov["record_file"].endswith(f"{conv.thread_id}.jsonl") and prov["provider"] == "claude-code"
