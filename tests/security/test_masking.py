# tests/security/test_masking.py
# Purpose: Checks observation masking and the reviewers' condensation refusal
#   (harness.review.masking) against real SDK event objects.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest
from openhands.sdk.context.view import View
from openhands.sdk.event.llm_convertible.message import MessageEvent
from openhands.sdk.event.llm_convertible.observation import ObservationEvent
from openhands.sdk.llm import Message, TextContent
from openhands.sdk.tool.schema import Observation

from harness.review.masking import (
    MASK_PLACEHOLDER,
    CondensationRefused,
    MaskedObservationEvent,
    ObservationMaskingCondenser,
    RefuseCondensation,
    window_for,
)


# Test observation whose LLM content is its `body` field. Not named `text`:
# Observation already defines that, and shadowing it makes to_llm_content
# return the parent's value.
class _Obs(Observation):
    body: str = ""

    # Returns the body as the observation's single text content.
    @property
    def to_llm_content(self):
        return [TextContent(text=self.body)]


# Returns a terminal ObservationEvent number `i` holding `text`.
def _obs(i: int, text: str) -> ObservationEvent:
    return ObservationEvent(
        tool_name="terminal", tool_call_id=f"call-{i}", action_id=f"act-{i}",
        observation=_Obs(body=text),
    )


# Returns a user MessageEvent holding `text`.
def _msg(text: str) -> MessageEvent:
    return MessageEvent(
        source="user", llm_message=Message(role="user", content=[TextContent(text=text)])
    )


# Builds a View of the first `prefix` fixed messages (system, ticket) followed
# by `n_obs` observations; the one at `test_at`, if given, is test output.
def _view(n_obs: int, *, prefix=2, test_at: int | None = None) -> View:
    events = [_msg("SYSTEM"), _msg("TICKET: fix pagination; allowlist: src/")][:prefix]
    for i in range(n_obs):
        text = "3 failed, 1 passed" if i == test_at else f"listing output {i}"
        events.append(_obs(i, text))
    return View(events=events)


# Returns the LLM text of each event in the view ("" for one that cannot be
# rendered).
def _texts(view):
    out = []
    for e in view.events:
        try:
            out.append("".join(c.text for c in e.to_llm_message().content))
        except Exception:  # noqa: BLE001 - helper tolerates any unreadable event
            out.append("")
    return out


# A history shorter than the window is returned unchanged (the same object).
def test_short_history_is_left_alone():
    view = _view(5)
    condensed = ObservationMaskingCondenser(window=10).condense(view)
    assert condensed is view


# With 20 observations and a window of 10, the oldest ten are masked and the
# newest keep their output.
def test_old_observations_are_masked_but_recent_ones_survive():
    view = _view(20)
    condensed = ObservationMaskingCondenser(window=10).condense(view)
    masked = [e for e in condensed.events if isinstance(e, MaskedObservationEvent)]
    assert len(masked) == 10
    # The newest ten keep their real output.
    assert "listing output 19" in _texts(condensed)[-1]


# Masking keeps every tool_call_id in place: a tool call with no matching tool
# result would be a malformed message list.
def test_masking_preserves_tool_call_ids():
    view = _view(20)
    condensed = ObservationMaskingCondenser(window=10).condense(view)
    before = [getattr(e, "tool_call_id", None) for e in view.events]
    after = [getattr(e, "tool_call_id", None) for e in condensed.events]
    assert before == after


# A masked event carries the placeholder, not the output, and still names its
# tool.
def test_masked_events_carry_the_placeholder_not_the_output():
    view = _view(20)
    condensed = ObservationMaskingCondenser(window=10).condense(view)
    first_masked = next(
        e for e in condensed.events if isinstance(e, MaskedObservationEvent)
    )
    body = "".join(c.text for c in first_masked.to_llm_message().content)
    assert body == MASK_PLACEHOLDER
    assert "listing output" not in body
    # The tool is still named, so the agent remembers what it ran.
    assert first_masked.to_llm_message().name == "terminal"


# The fixed prefix (system message, ticket and allowlist) is never masked, so
# the agent does not re-read or invent it.
def test_the_immutable_prefix_is_never_masked():
    view = _view(30)
    condensed = ObservationMaskingCondenser(window=5, prefix_events=2).condense(view)
    texts = _texts(condensed)
    assert "SYSTEM" in texts[0]
    assert "TICKET: fix pagination" in texts[1]


# The current test output is kept even when old enough to mask: it is what
# tells the builder whether the fix worked.
def test_current_test_output_is_never_masked():
    view = _view(30, test_at=3)  # old enough to be eligible
    condensed = ObservationMaskingCondenser(window=5).condense(view)
    joined = "\n".join(_texts(condensed))
    assert "3 failed, 1 passed" in joined


# Only the latest test output is kept; an older one is masked.
def test_only_the_latest_test_output_is_preserved():
    view = _view(30, test_at=2)
    events = list(view.events)
    events[10] = _obs(10, "9 failed, 2 passed")  # a newer test run
    view = View(events=events)
    condensed = ObservationMaskingCondenser(window=5).condense(view)
    joined = "\n".join(_texts(condensed))
    assert "9 failed, 2 passed" in joined
    assert "3 failed, 1 passed" not in joined


# Condensing an already condensed view masks nothing more.
def test_masking_is_idempotent():
    condenser = ObservationMaskingCondenser(window=10)
    once = condenser.condense(_view(20))
    twice = condenser.condense(once)
    assert sum(isinstance(e, MaskedObservationEvent) for e in twice.events) == sum(
        isinstance(e, MaskedObservationEvent) for e in once.events
    )


# Minimal LLM for the refusal threshold: an input window and a fixed token
# count.
class _FakeLLM:
    # Stores the window and the token count get_token_count reports.
    def __init__(self, *, window: int, used: int) -> None:
        self.effective_max_input_tokens = window
        self._used = used

    # Returns the fixed token count.
    def get_token_count(self, messages, tools=None, **kw) -> int:
        return self._used


# Boundary: reviewer context. Over the threshold (950 of 1000 tokens),
# RefuseCondensation raises CondensationRefused rather than summarizing.
def test_reviewers_refuse_condensation_rather_than_summarizing():
    llm = _FakeLLM(window=1000, used=950)
    with pytest.raises(CondensationRefused, match="oversized|leaking"):
        RefuseCondensation().condense(_view(50), agent_llm=llm)


# Under the threshold the reviewer's view is left alone: condense runs on every
# agent step, so a condenser that raised on entry would stop the reviewer from
# ever running.
def test_a_reviewer_with_room_to_spare_is_left_alone():
    llm = _FakeLLM(window=1000, used=100)
    view = _view(50)
    out = RefuseCondensation().condense(view, agent_llm=llm)
    assert out.events == view.events


# With no window to measure (no LLM, or a window of 0) condensation is not
# refused.
def test_condensation_is_not_refused_when_the_window_is_unknown():
    assert RefuseCondensation().condense(_view(5), agent_llm=None) is not None
    assert RefuseCondensation().condense(
        _view(5), agent_llm=_FakeLLM(window=0, used=0)
    ) is not None


# Reasoning models get the wider masking window (20) and others the base (10).
@pytest.mark.parametrize(
    "model,expected",
    [
        # The capability registry decides where it has a record; otherwise litellm's
        # model table, with name markers as the fallback (window_for).
        ("deepinfra/deepseek-ai/DeepSeek-V3.1", 20),
        ("deepinfra/deepseek-ai/DeepSeek-R1", 20),
        ("deepinfra/Qwen/QwQ-32B", 20),
        ("deepinfra/openai/gpt-oss-120b", 20),
        ("deepinfra/meta-llama/Llama-3.3-70B-Instruct", 10),
        # Current model names from three labs (the harness does not route to
        # Gemini; its name still checks the litellm path).
        ("gemini/gemini-3.1-pro-preview", 20),
        ("anthropic/claude-sonnet-4-6", 20),
        ("openai/gpt-5.3-codex", 20),
    ],
)
def test_reasoning_models_get_a_wider_window(model, expected):
    assert window_for(model) == expected


# --- wiring ----------------------------------------------------------------


# Autouse fixture: clears context_strategy's process-wide task setting, so the
# wiring is checked on a task that stated no complexity, whatever ran earlier
# in this process.
@pytest.fixture(autouse=True)
def _a_task_of_no_stated_complexity(monkeypatch):
    from harness.runtime import context_strategy as cs

    monkeypatch.setattr(cs, "_TASK", {})


# The builder gets the masking condenser (not the SDK's summarizing default),
# both reviewers get the refusal, and a role without tools gets none.
def test_builders_get_masking_and_reviewers_get_refusal():
    from harness.agents.roles import _condenser_for
    from harness.config import ModelSpec
    from harness.models import Role

    builder_spec = ModelSpec(model="deepinfra/deepseek-ai/DeepSeek-V3.1")
    reviewer_spec = ModelSpec(model="deepinfra/zai-org/GLM-4.5")

    assert isinstance(
        _condenser_for(Role.BUILDER, builder_spec), ObservationMaskingCondenser
    )
    assert isinstance(
        _condenser_for(Role.SECURITY_REVIEWER, reviewer_spec), RefuseCondensation
    )
    assert isinstance(
        _condenser_for(Role.ARCHITECTURE_REVIEWER, reviewer_spec), RefuseCondensation
    )
    # A role without tools has nothing to mask (the planner, which has tools,
    # masks or not by its context management: tests/subscriptions/test_context_strategy.py).
    assert _condenser_for(Role.SYNTHESIZER, reviewer_spec) is None


# A reasoning builder model gets the wider window through _condenser_for.
def test_a_reasoning_builder_gets_the_wider_window_through_the_wiring():
    from harness.agents.roles import _condenser_for
    from harness.config import ModelSpec
    from harness.models import Role

    condenser = _condenser_for(
        Role.BUILDER, ModelSpec(model="deepinfra/deepseek-ai/DeepSeek-R1")
    )
    assert condenser.window == 20
