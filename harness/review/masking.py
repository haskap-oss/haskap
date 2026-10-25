# harness/review/masking.py
# Purpose: Observation masking, which replaces the SDK's summarizing condenser.
# Used by: harness.agents.roles.
#
# Why masking rather than summarization (the design's stated reasons):
#   * masking roughly halves cost against the raw agent while matching or
#     slightly exceeding summarization's solve rate;
#   * summarization lengthens trajectories by obscuring the stopping signals
#     an agent uses to decide it is done, against this pipeline's round cap;
#   * masking keeps the full reasoning and action trace the audit needs.
#
# What is masked: the output of old tool calls. What is never masked: the
# leading prefix (system prompt and the opening message with the ticket, file
# allowlist and approach), the tool calls themselves, and the most recent test
# output.
#
# Applied to builders, and to every other agent with tools whose Context
# management is lean (harness.agents.roles._condenser_for()). Reviewers and the
# evaluator get RefuseCondensation: a reviewer that needs condensation is being
# shown an oversized diff or leaked history, so it fails rather than
# summarizing the thing under review. Other roles get no condenser.

from __future__ import annotations

import re

from openhands.sdk.context.condenser.base import CondenserBase
from openhands.sdk.context.view import View
from openhands.sdk.event.base import LLMConvertibleEvent
from openhands.sdk.event.llm_convertible.observation import ObservationBaseEvent
from openhands.sdk.llm import Message, TextContent
from pydantic import Field, PrivateAttr

MASK_PLACEHOLDER = (
    "[output elided to save context — the tool call above is unchanged. "
    "Re-run it if you need this output again.]"
)

# Output that looks like a test run. The most recent one is never masked.
_TEST_OUTPUT = re.compile(
    r"(?i)\b(\d+ (passed|failed|error)|FAILED |PASSED |assert|"
    r"collected \d+ item|Traceback \(most recent call last\)|"
    r"=+ (test session starts|FAILURES|short test summary))"
)


# An SDK observation event (pydantic) whose payload was elided; keeps
# tool_call_id so the message list stays valid. Its docstring is schema text.
class MaskedObservationEvent(ObservationBaseEvent):
    """An observation whose payload has been elided.

    Subclasses ``ObservationBaseEvent`` rather than replacing the event outright
    so ``tool_call_id`` survives: the API requires every assistant tool call to
    be answered by a tool message with a matching id, and dropping the
    observation entirely would produce a malformed message list.
    """

    masked_tool_name: str = ""
    placeholder: str = MASK_PLACEHOLDER

    # Returns: A tool message holding the placeholder, answering the original
    #   tool call id.
    def to_llm_message(self) -> Message:
        return Message(
            role="tool",
            content=[TextContent(text=self.placeholder)],
            name=self.tool_name,
            tool_call_id=self.tool_call_id,
        )


# Returns: True when an observation's text matches _TEST_OUTPUT; False when it
#   cannot be rendered.
def _looks_like_test_output(event: ObservationBaseEvent) -> bool:
    try:
        text = "".join(
            c.text for c in event.to_llm_message().content if hasattr(c, "text")
        )
    except Exception:  # noqa: BLE001 - an unreadable observation is not test output
        return False
    return bool(_TEST_OUTPUT.search(text))


# The builders' condenser (an SDK pydantic model; its docstring is schema
# text). State: private counters of calls, masked observations and elided
# characters, reported by stats.
class ObservationMaskingCondenser(CondenserBase):
    """Keep the last ``window`` turns intact; elide older tool outputs.

    Carries its own counters. Masking's failure mode is degradation rather than
    breach: a builder that silently stopped being masked sees more history
    than intended and costs more, which nothing about the run announces. The
    counters make "masking ran and elided N observations" a claim the audit can
    carry, rather than leaving it inferred from the absence of a complaint.
    """

    _calls: int = PrivateAttr(default=0)
    _masked: int = PrivateAttr(default=0)
    _chars_elided: int = PrivateAttr(default=0)

    # Returns: Calls, observations masked and characters elided so far.
    @property
    def stats(self) -> dict[str, int]:
        return {
            "condense_calls": self._calls,
            "observations_masked": self._masked,
            "chars_elided": self._chars_elided,
        }

    window: int = Field(
        default=10, ge=1, description="How many recent turns keep their output."
    )
    prefix_events: int = Field(
        default=2,
        ge=0,
        description=(
            "Leading events that are never masked: the system prompt and the "
            "opening message carrying ticket, allowlist and approach."
        ),
    )
    keep_latest_test_output: bool = True

    # Masks old observations.
    # Returns: The view with every observation older than the last window (after
    #   prefix_events) replaced by a MaskedObservationEvent, except the latest
    #   test-like output; the view unchanged when nothing is eligible.
    # Side effects: Updates the counters.
    def condense(self, view: View, agent_llm=None) -> View:
        self._calls += 1
        events = list(view.events)
        maskable = [
            i
            for i, e in enumerate(events)
            if i >= self.prefix_events and isinstance(e, ObservationBaseEvent)
        ]
        if len(maskable) <= self.window:
            return view

        # Everything except the most recent `window` observations is eligible.
        eligible = set(maskable[: -self.window])

        if self.keep_latest_test_output:
            for i in reversed(maskable):
                if _looks_like_test_output(events[i]):
                    eligible.discard(i)
                    break

        if not eligible:
            return view

        masked = list(events)
        for i in sorted(eligible):
            event = events[i]
            if isinstance(event, MaskedObservationEvent):
                continue
            self._masked += 1
            try:
                self._chars_elided += sum(
                    len(c.text)
                    for c in event.to_llm_message().content
                    if hasattr(c, "text")
                )
            except Exception:  # noqa: BLE001,S110 - accounting must never
                # break masking; an uncountable observation is still masked.
                pass
            masked[i] = MaskedObservationEvent(
                id=event.id,
                source=event.source,
                tool_name=event.tool_name,
                tool_call_id=event.tool_call_id,
            )
        return View(
            events=masked,
            unhandled_condensation_request=False,
        )


# A reviewer's context would need condensation: not summarized, raised for
# investigation.
class CondensationRefused(RuntimeError):
    pass


# Fraction of the context window at which a reviewer is judged to be in
# trouble. Below it the view is passed through untouched; at or above it the
# reviewer is refused. Not 1.0: the response needs room too, and a reviewer
# that close to the ceiling is already compromised.
REFUSAL_THRESHOLD = 0.9


# The reviewers' and evaluator's condenser (an SDK pydantic model; its
# docstring is schema text). The SDK calls condense() on every step, so it
# refuses only when the view nears the model's input window.
class RefuseCondensation(CondenserBase):
    """For reviewers and the evaluator. Raises rather than condensing, but
    only when condensing would be needed.

    A reviewer needing condensation means the diff is oversized or history is
    leaking into its context. Summarizing would hide both.

    ``condense`` is not called only when the context is full:
    ``prepare_llm_messages`` calls it on every agent step, unconditionally,
    and uses the returned view. Raising on entry would stop every reviewer on
    its first step, before a token is spent. So the view is measured against
    the model's context window, passed through untouched when there is room,
    and refused only when condensation would actually be required.
    """

    # Returns: view untouched while it uses less than REFUSAL_THRESHOLD of the
    #   model's input window, or when the model, its window or the token count is
    #   unknown.
    # Errors: Raises CondensationRefused otherwise.
    def condense(self, view: View, agent_llm=None) -> View:
        limit = getattr(agent_llm, "effective_max_input_tokens", None)
        if agent_llm is None or not limit:
            # No model, or a model whose window we cannot resolve: there is no
            # threshold to test, and refusing on that basis would stop a
            # reviewer for a reason that has nothing to do with its context.
            return view

        try:
            messages = LLMConvertibleEvent.events_to_messages(view.events)
            used = agent_llm.get_token_count(messages)
        except Exception:  # noqa: BLE001 - counting must never fail a review
            return view

        if used < limit * REFUSAL_THRESHOLD:
            return view

        raise CondensationRefused(
            f"reviewer context needs condensation at {used:,} tokens of a "
            f"{limit:,}-token window ({len(view.events)} events). Reviewers "
            "must never need it: either the diff is oversized (the gate's "
            "diff-size limits should have caught it) or history is leaking "
            "into the reviewer's context. Do not summarize -- find out which."
        )


# Fallback markers, for models litellm has no metadata for.
_REASONING_MARKERS = ("r1", "qwq", "o1", "o3", "thinking", "reasoner", "gpt-oss")


# Returns: The masking window for model: twice base for a reasoning model
#   (masking costs those more, as the elided output is what their thinking
#   refers back to), else base. Asks the capability registry first, then
#   litellm's model table, then name markers (_REASONING_MARKERS).
def window_for(model: str, *, base: int = 10) -> int:
    from harness.catalog import capabilities

    recorded = capabilities.reasons(model)
    if recorded is not None:
        # The capability registry's record (the provider's documentation),
        # whatever litellm's table says or was told in this process.
        return base * 2 if recorded else base
    try:
        import litellm

        if litellm.get_model_info(model).get("supports_reasoning"):
            return base * 2
    except Exception:  # noqa: BLE001,S110 - unknown model falls back below
        # Deliberately silent: an unrecognised model is expected (a proxy
        # alias, a model litellm has no entry for), and the name-marker
        # fallback below is the answer, not an error.
        pass
    lowered = model.lower()
    return base * 2 if any(m in lowered for m in _REASONING_MARKERS) else base
