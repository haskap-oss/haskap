# tests/context/test_sdk_interrupted.py
# Purpose: Checks that an API call (the SDK's own conversation) whose run was cut off while
#   a tool ran is started over, and that the new opening names that tool call, says its
#   effect is unknown and records it as operation_ambiguous; a tool call that finished is
#   not named.
# Used by: pytest (scripts/run_tests.py collects it).
# roles._continuable never continues a conversation with an action that has no observation.
#   The origin's conversation store is written with the SDK's own event log and real event
#   objects; the call is roles.run_role up to the message it sends.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from openhands.sdk.conversation import EventLog
from openhands.sdk.event import ActionEvent, ObservationEvent
from openhands.sdk.io import LocalFileStore
from openhands.sdk.llm.message import MessageToolCall, TextContent
from openhands.tools.terminal.definition import TerminalAction, TerminalObservation

from harness.agents import roles, schemas
from harness.config import ModelSpec, load_config
from harness.models import Role

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
SPEC = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")


# Returns: an SDK ActionEvent for a terminal tool call call_id running command.
def _action(call_id: str, command: str) -> ActionEvent:
    return ActionEvent(thought=[TextContent(text="")], tool_name="terminal", tool_call_id=call_id,
                       action=TerminalAction(command=command),
                       tool_call=MessageToolCall(id=call_id, name="terminal",
                                                 arguments=json.dumps({"command": command}),
                                                 origin="completion"),
                       llm_response_id="resp-1")


# Raised by the conversation stand-in to stop run_role at the first message it sends.
class Sent(Exception):
    pass


# Checks that a builder call replayed from a conversation with one finished and one cut-off
#   terminal call opens with the task, names the cut-off call and its command as of unknown
#   effect, does not name the finished call, and records the cut-off call as told to the
#   agent.
def test_a_started_over_api_call_names_the_tool_call_its_stop_cut_off(tmp_path, monkeypatch):
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    origin, own = tmp_path / "runs" / "run-a" / "conversations", tmp_path / "runs" / "run-b" / "conversations"
    key = roles.conversation_key(Role.BUILDER, SPEC.model, schemas.BuilderOut, "Do it.",
                                 instructions=roles.role_instructions(Role.BUILDER, config))
    log = EventLog(LocalFileStore(str(origin / key.hex)))
    done = _action("call-done", "echo step >> step.log")
    log.append(done)
    log.append(ObservationEvent(tool_name="terminal", tool_call_id="call-done", action_id=done.id,
                                observation=TerminalObservation.from_text(
                                    text="ok", command="echo step", exit_code=0)))
    log.append(_action("call-cut", "pip install left-pad && make deploy"))
    assert [c["tool_call_id"] for c in roles._interrupted_in(origin / key.hex)] == ["call-cut"]

    sent: list = []

    # Conversation stand-in that captures the opening message.
    class Conv:
        # Keeps the agent it is given.
        def __init__(self, **kw):
            self.agent = kw["agent"]

        # Records message.
        # Errors: Always raises Sent.
        def send_message(self, message):
            sent.append(message)
            raise Sent

    monkeypatch.setattr(roles, "Conversation", Conv)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-standin-never-sent")
    sink: list = []
    (tmp_path / "ws").mkdir()
    with pytest.raises(Sent):
        asyncio.run(roles.run_role(
            role=Role.BUILDER, spec=SPEC, message="Do it.", response_schema=schemas.BuilderOut,
            config=config, config_path=CONFIG, workspace=tmp_path / "ws",
            hook_log=tmp_path / "hooks.jsonl", resume_dir=own, replay_from=origin,
            conversation_sink=sink))
    [opening] = sent
    assert opening.startswith("Do it.")
    assert "Tool call call-cut (terminal" in opening and "make deploy" in opening
    assert "whether it took effect is unknown" in opening
    assert "call-done" not in opening
    [conv] = sink
    assert [(a["tool_call_id"], a["resolution"]) for a in conv.haskap_ambiguous] == [
        ("call-cut", "told_agent")]
