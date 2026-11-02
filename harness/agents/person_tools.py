# harness/agents/person_tools.py
# Purpose: Notify the person, pause with a question, or pause for a typed approval.
# Used by: harness.agents.roles and the OpenHands SDK registry.

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from openhands.sdk.conversation import ConversationExecutionStatus
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

from harness.record import interruptions

NOTIFY_TOOL = "HaskapNotifyPersonTool"
ASK_TOOL = "HaskapAskPersonTool"
APPROVAL_TOOL = "HaskapRequestApprovalTool"
PERSON_TOOL_NAMES = (NOTIFY_TOOL, ASK_TOOL, APPROVAL_TOOL)

NOTIFY_NAME = "notify_person"
ASK_NAME = "ask_person"
APPROVAL_NAME = "request_approval"


class HaskapNotifyPersonAction(Action):
    text: str = Field(description="The concise notice for the person.")
    level: Literal["info", "important"] = Field(
        default="info", description="Use important when the person needs to attend to this notice."
    )
    request_id: str = Field(default="", description="An optional idempotency key.")


class HaskapAskPersonAction(Action):
    question: str = Field(description="The question that must be answered before work continues.")
    options: list[str] = Field(
        default_factory=list, description="Optional concise choices; the person may also answer freely."
    )
    request_id: str = Field(default="", description="An optional idempotency key.")


class HaskapRequestApprovalAction(Action):
    approval_kind: Literal["budget", "time", "compute", "network", "download", "install", "host", "handoff", "storage"] = Field(
        description="The resource or access for which approval is needed."
    )
    details: dict | list | str | int | float | bool | None = Field(
        default=None,
        description="The reason and concrete request, including amounts, limits, machine or download.",
    )
    request_id: str = Field(default="", description="An optional idempotency key.")


class HaskapNotifyPersonObservation(Observation):
    pass


class HaskapAskPersonObservation(Observation):
    pass


class HaskapRequestApprovalObservation(Observation):
    pass


def _render(record: dict) -> str:
    return json.dumps(record, sort_keys=True, default=str)


def _conversation_id(conversation, configured: str) -> str:
    state = getattr(conversation, "state", None)
    return str(getattr(state, "id", "") or configured)


def _tool_call_id(conversation, tool_name: str, action: Action) -> str:
    state = getattr(conversation, "state", None)
    events = list(getattr(state, "events", ()) or ())
    fallback = ""
    for event in reversed(events):
        if getattr(event, "tool_name", "") != tool_name:
            continue
        fallback = fallback or str(getattr(event, "tool_call_id", "") or "")
        if getattr(event, "action", None) is action:
            return str(getattr(event, "tool_call_id", "") or "")
    return fallback


def _request_id(action, conversation, tool_name: str) -> str:
    explicit = str(getattr(action, "request_id", "") or "").strip()
    if explicit:
        return explicit
    call_id = _tool_call_id(conversation, tool_name, action)
    if call_id:
        return call_id
    body = json.dumps(action.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return "auto-" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _pause(conversation) -> None:
    state = getattr(conversation, "state", None)
    if state is not None:
        state.execution_status = ConversationExecutionStatus.PAUSED


class _PersonExecutor(ToolExecutor):
    tool_name = ""

    def __init__(self, run_dir: str, slot: str, conversation_id: str = "") -> None:
        self.run_dir = Path(run_dir)
        self.slot = slot
        self.configured_conversation_id = str(conversation_id or "")

    def conversation_id(self, conversation) -> str:
        return _conversation_id(conversation, self.configured_conversation_id)

    def request_id(self, action, conversation) -> str:
        return _request_id(action, conversation, self.tool_name)


class NotifyPersonExecutor(_PersonExecutor):
    tool_name = NOTIFY_NAME

    def __call__(self, action: HaskapNotifyPersonAction, conversation=None):
        made = interruptions.notify(
            self.run_dir,
            agent=self.slot,
            conversation_id=self.conversation_id(conversation),
            text=action.text,
            level=action.level,
            request_id=self.request_id(action, conversation),
        )
        return HaskapNotifyPersonObservation.from_text(
            text="Notified the person without pausing:\n" + _render(made)
        )


class AskPersonExecutor(_PersonExecutor):
    tool_name = ASK_NAME

    def __call__(self, action: HaskapAskPersonAction, conversation=None):
        made = interruptions.request(
            self.run_dir,
            agent=self.slot,
            conversation_id=self.conversation_id(conversation),
            question=action.question,
            options=action.options,
            request_id=self.request_id(action, conversation),
        )
        _pause(conversation)
        return HaskapAskPersonObservation.from_text(
            text="Paused for the person's answer:\n" + _render(made)
        )


class RequestApprovalExecutor(_PersonExecutor):
    tool_name = APPROVAL_NAME

    def __call__(self, action: HaskapRequestApprovalAction, conversation=None):
        details = action.details
        question = ""
        if isinstance(details, dict):
            question = str(details.get("question") or details.get("reason") or "").strip()
        elif isinstance(details, str):
            question = details.strip()
        made = interruptions.request(
            self.run_dir,
            agent=self.slot,
            conversation_id=self.conversation_id(conversation),
            question=question or f"Approve this {action.approval_kind} request?",
            kind="approval",
            approval_kind=action.approval_kind,
            details=details,
            request_id=self.request_id(action, conversation),
        )
        _pause(conversation)
        return HaskapRequestApprovalObservation.from_text(
            text="Paused for the person's approval decision:\n" + _render(made)
        )


def _create(cls, conv_state, run_dir: str, slot: str, action_type, observation_type,
            executor: _PersonExecutor, description: str):
    if not run_dir or not slot:
        raise ValueError("a person interruption tool needs its run directory and agent slot")
    return [
        cls(
            description=description,
            action_type=action_type,
            observation_type=observation_type,
            annotations=ToolAnnotations(
                title=cls.name,
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
            executor=executor,
        )
    ]


class HaskapNotifyPersonTool(ToolDefinition[HaskapNotifyPersonAction, HaskapNotifyPersonObservation]):
    name = NOTIFY_NAME

    @classmethod
    def create(cls, conv_state, run_dir: str = "", slot: str = "", **_params) -> Sequence[ToolDefinition]:
        executor = NotifyPersonExecutor(run_dir, slot, str(getattr(conv_state, "id", "") or ""))
        return _create(
            cls, conv_state, run_dir, slot, HaskapNotifyPersonAction,
            HaskapNotifyPersonObservation, executor,
            "Notify the person without stopping. Every notice is recorded on the run.",
        )


class HaskapAskPersonTool(ToolDefinition[HaskapAskPersonAction, HaskapAskPersonObservation]):
    name = ASK_NAME

    @classmethod
    def create(cls, conv_state, run_dir: str = "", slot: str = "", **_params) -> Sequence[ToolDefinition]:
        executor = AskPersonExecutor(run_dir, slot, str(getattr(conv_state, "id", "") or ""))
        return _create(
            cls, conv_state, run_dir, slot, HaskapAskPersonAction,
            HaskapAskPersonObservation, executor,
            "Pause durably and ask the person a question. The run resumes with the recorded answer.",
        )


class HaskapRequestApprovalTool(
    ToolDefinition[HaskapRequestApprovalAction, HaskapRequestApprovalObservation]
):
    name = APPROVAL_NAME

    @classmethod
    def create(cls, conv_state, run_dir: str = "", slot: str = "", **_params) -> Sequence[ToolDefinition]:
        executor = RequestApprovalExecutor(run_dir, slot, str(getattr(conv_state, "id", "") or ""))
        return _create(
            cls, conv_state, run_dir, slot, HaskapRequestApprovalAction,
            HaskapRequestApprovalObservation, executor,
            "Pause durably for approval of budget, time, compute, network or an online source.",
        )


register_tool(NOTIFY_TOOL, HaskapNotifyPersonTool)
register_tool(ASK_TOOL, HaskapAskPersonTool)
register_tool(APPROVAL_TOOL, HaskapRequestApprovalTool)


__all__ = (
    "APPROVAL_TOOL",
    "ASK_TOOL",
    "NOTIFY_TOOL",
    "PERSON_TOOL_NAMES",
    "AskPersonExecutor",
    "HaskapAskPersonAction",
    "HaskapAskPersonObservation",
    "HaskapAskPersonTool",
    "HaskapNotifyPersonAction",
    "HaskapNotifyPersonObservation",
    "HaskapNotifyPersonTool",
    "HaskapRequestApprovalAction",
    "HaskapRequestApprovalObservation",
    "HaskapRequestApprovalTool",
    "NotifyPersonExecutor",
    "RequestApprovalExecutor",
)
