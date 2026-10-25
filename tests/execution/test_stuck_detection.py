# tests/execution/test_stuck_detection.py
# Purpose: Pins what the SDK's StuckDetector triggers on (its monologue check) so an SDK upgrade
#   cannot change it quietly, and that only acting roles get the think tool.
# Used by: pytest (scripts/run_tests.py collects it).
# The shape seen in practice: the synthesis prompt, a `think` call and its observation, then
# empty agent replies with the SDK's nudges between them. At the default threshold of 3 that
# is the monologue scenario: not max iterations, a tool loop, a schema violation or a refusal,
# but no content and no tool call, three times.

from __future__ import annotations

import pytest
from openhands.sdk.conversation.stuck_detector import StuckDetector
from openhands.sdk.event import MessageEvent
from openhands.sdk.llm import Message, TextContent


# Autouse: sets the AK key the model specs name, for each test only (monkeypatch undoes it).
@pytest.fixture(autouse=True)
def _ak_key(monkeypatch):
    monkeypatch.setenv("AK", "x")


# Builds a MessageEvent from the source with the given text; agent messages have the assistant
# role, others the user role.
def _msg(source: str, text: str = "") -> MessageEvent:
    role = "assistant" if source == "agent" else "user"
    return MessageEvent(
        source=source,
        llm_message=Message(role=role, content=[TextContent(text=text)]),
    )


# The slice of conversation state the detector reads: only active_branch(limit=...). If the SDK
# starts asking for more, these tests fail rather than test a stub unlike the real state.
class _State:
    # Keeps the events.
    def __init__(self, events):
        self._events = events

    # Returns the last `limit` events, or all of them without a limit.
    def active_branch(self, limit=None):
        return self._events[-limit:] if limit else self._events


# Returns a StuckDetector over the events.
def _detector(events):
    return StuckDetector(state=_State(events))


# Three empty agent replies after the task are stuck.
def test_three_empty_agent_replies_are_stuck():
    events = [_msg("user", "the task")] + [_msg("agent") for _ in range(3)]
    assert _detector(events).is_stuck()


# Two empty agent replies are not stuck: the third trips it.
def test_two_are_not():
    events = [_msg("user", "the task")] + [_msg("agent") for _ in range(2)]
    assert not _detector(events).is_stuck()


# The SDK's environment-sourced nudges between agent replies neither count nor interrupt the
# monologue (_is_stuck_monologue counts agent messages back to a user message), so three empty
# replies are stuck however often the SDK nudged. If a later SDK makes nudges interrupt it,
# this fails, and whether a run should spin longer instead of stopping needs deciding.
def test_the_sdks_own_nudges_do_not_reset_the_counter():
    events = [_msg("user", "the task")]
    for _ in range(3):
        events.append(_msg("agent"))
        events.append(_msg("environment", "Your last response did not include "
                                          "a function call or a message."))
    assert _detector(events).is_stuck(), (
        "environment-sourced nudges now reset the monologue counter; a stuck "
        "agent will spin instead of stopping")


# A user message between agent replies resets the monologue count.
def test_a_real_user_message_does_reset_it():
    events = [_msg("user", "the task")]
    for _ in range(2):
        events.append(_msg("agent"))
    events.append(_msg("user", "call finish"))
    events.append(_msg("agent"))
    assert not _detector(events).is_stuck()


# Non-empty agent replies count too: the monologue check is about consecutive agent turns, not
# emptiness.
def test_non_empty_agent_replies_still_count():
    events = [_msg("user", "the task")] + [_msg("agent", "thinking...") for _ in range(3)]
    assert _detector(events).is_stuck()


# Only roles that act get the SDK's ThinkTool: the security reviewer has it, the tool-less
# synthesiser does not, so a role with one job and no actions has no way to stall.
@pytest.mark.parametrize("role_gets_think", [True, False])
def test_only_acting_roles_get_the_think_tool(role_gets_think):
    from harness.agents.roles import TOOL_LESS_ROLES, build_agent
    from harness.agents.schemas import SynthesisOut, VerdictOut
    from harness.config import ModelSpec
    from harness.models import Role

    role, schema = ((Role.SECURITY_REVIEWER, VerdictOut) if role_gets_think
                    else (Role.SYNTHESIZER, SynthesisOut))
    assert (role in TOOL_LESS_ROLES) is not role_gets_think
    agent = build_agent(
        role=role, spec=ModelSpec(model="anthropic/claude-sonnet-5", api_key_env="AK"),
        response_schema=schema, usage_id="x", grant_sink=[])
    assert ("ThinkTool" in agent.include_default_tools) is role_gets_think
