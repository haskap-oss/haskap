# tests/planning/test_person_tools.py
# Purpose: Checks person-tool registration, durable observations, replay ids and SDK pausing.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from openhands.sdk.conversation import ConversationExecutionStatus

from harness.agents import person_tools
from harness.record import interruptions


def _conversation(*events):
    return SimpleNamespace(
        state=SimpleNamespace(
            id="conversation-1",
            events=list(events),
            execution_status=ConversationExecutionStatus.RUNNING,
        )
    )


def test_person_tool_registry_names_and_factories(tmp_path):
    assert person_tools.PERSON_TOOL_NAMES == (
        "HaskapNotifyPersonTool",
        "HaskapAskPersonTool",
        "HaskapRequestApprovalTool",
    )
    state = SimpleNamespace(id="conversation-1")
    scope = {"run_dir": str(tmp_path), "slot": "step-build"}
    assert person_tools.HaskapNotifyPersonTool.create(state, **scope)[0].name == "notify_person"
    assert person_tools.HaskapAskPersonTool.create(state, **scope)[0].name == "ask_person"
    assert (
        person_tools.HaskapRequestApprovalTool.create(state, **scope)[0].name
        == "request_approval"
    )


def test_notify_returns_an_observation_without_pausing(tmp_path):
    conversation = _conversation()
    executor = person_tools.NotifyPersonExecutor(str(tmp_path), "step-build")
    action = person_tools.HaskapNotifyPersonAction(text="Build finished", level="info")
    first = executor(action, conversation)
    second = executor(action, conversation)
    assert first.text == second.text
    assert "Notified the person without pausing" in first.text
    assert conversation.state.execution_status == ConversationExecutionStatus.RUNNING
    assert len(interruptions.history(tmp_path)) == 1


def test_ask_uses_the_sdk_tool_call_id_and_pauses(tmp_path):
    action = person_tools.HaskapAskPersonAction(question="Continue?", options=["yes", "no"])
    event = SimpleNamespace(tool_name="ask_person", tool_call_id="call-ask-1", action=action)
    conversation = _conversation(event)
    executor = person_tools.AskPersonExecutor(str(tmp_path), "step-build")
    observation = executor(action, conversation)
    assert "Paused for the person's answer" in observation.text
    assert conversation.state.execution_status == ConversationExecutionStatus.PAUSED
    made = interruptions.pending(tmp_path)[0]
    assert made["key"] == "call-ask-1"
    assert made["conversation_id"] == "conversation-1"
    executor(action, conversation)
    assert len(interruptions.history(tmp_path)) == 1


def test_approval_records_its_typed_details_and_pauses(tmp_path):
    conversation = _conversation()
    executor = person_tools.RequestApprovalExecutor(str(tmp_path), "step-build")
    action = person_tools.HaskapRequestApprovalAction(
        approval_kind="download",
        details={"reason": "May I fetch this dataset?", "url": "https://example.test/data"},
        request_id="call-approval-1",
    )
    observation = executor(action, conversation)
    assert "Paused for the person's approval decision" in observation.text
    assert conversation.state.execution_status == ConversationExecutionStatus.PAUSED
    made = interruptions.pending(tmp_path)[0]
    assert made["kind"] == "approval"
    assert made["approval_kind"] == "download"
    assert made["details"]["url"] == "https://example.test/data"


def test_interrupt_scope_follows_the_frozen_level_and_exact_slot(tmp_path):
    import uuid

    from harness.agents import chain, roles
    from harness.models import Role

    resume = tmp_path / "run" / "conversations"
    token = chain.CURRENT_AGENT.set("builder-a")
    try:
        for level, expected in (("silent", ()), ("notifies", (person_tools.NOTIFY_TOOL,)),
                                ("asks", (person_tools.NOTIFY_TOOL, person_tools.ASK_TOOL)),
                                ("approval", person_tools.PERSON_TOOL_NAMES)):
            config = SimpleNamespace(effective_agent_settings={
                "builder-a": {"interrupts": level}, "builder-b": {"interrupts": "silent"}})
            scope = roles._interrupt_scope(Role.BUILDER, config, resume, uuid.uuid4())
            assert (scope or {}).get("tools", ()) == expected
            if scope is not None:
                assert scope["run_dir"] == str(tmp_path / "run")
                assert scope["slot"] == "builder-a"
    finally:
        chain.CURRENT_AGENT.reset(token)
