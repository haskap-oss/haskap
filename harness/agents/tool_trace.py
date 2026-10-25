# harness/agents/tool_trace.py
# Purpose: Records an agent's tool calls as trace spans.
# Used by: harness.agents.sdk_stages.
#
# Fills a Span's tool_name, tool_input and tool_output: one span per tool call
# (its arguments and what it returned), and one per piece of text the agent says
# between tool calls. Without it the trace records only that a role ran and what
# it finally said; hooks.jsonl names the tool and proxy.jsonl the route, but
# neither carries a search query or what came back. Nothing here classifies
# anything: it records what the tool was asked and returned. Payloads land in
# spans.jsonl, which the archive scans for secrets (harness.decide.archive), so a
# search result carrying something key-shaped refuses the archive as a model
# response would.

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from openhands.sdk.event import ActionEvent, MessageEvent, ObservationEvent

# Per-payload character cap. 8192 rather than 4096 because the search tool caps
# its own observation at 8000 characters: a smaller cap here would truncate the
# payload this exists to preserve.
#
# The cost is disk: at two capped payloads per call, a run of about 100 tool
# calls adds up to about 1.7 MB of spans, still far below a run's worktrees.
# Truncation is recorded, never silent.
PAYLOAD_CAP = 8192


# Returns: (the text cut to cap characters, the original length, whether it was cut).
def _clip(text: str, cap: int) -> tuple[str, int, bool]:
    if len(text) <= cap:
        return text, len(text), False
    return text[:cap], len(text), True


# Renders an action's arguments or an observation's result as text, best effort.
# Returns: the text parts of to_llm_content or agent_observation, else a JSON dump, else
#   str(obj), else "<unrenderable>". Never raises, so a call whose payload cannot be
#   serialised still gets a span.
def _text_of(obj: Any) -> str:
    if obj is None:
        return ""
    for attr in ("to_llm_content", "agent_observation"):
        try:
            content = getattr(obj, attr)
        except Exception:  # noqa: BLE001,S112 - next shape, nothing to log
            continue
        if content is None:
            continue
        try:
            parts = [c.text for c in content if hasattr(c, "text")]
            if parts:
                return "\n".join(parts)
        except TypeError:
            pass
    for dump in ("model_dump_json", "to_json"):
        try:
            return str(getattr(obj, dump)())
        except Exception:  # noqa: BLE001,S112 - next shape, nothing to log
            continue
    try:
        return str(obj)
    except Exception:  # noqa: BLE001 - a span with no payload beats no span
        return "<unrenderable>"


# Returns the agent's own text on a message event, or "" for any other source (the prompt
# the harness sent is not recorded as if the agent had said it).
def _message_text(event: Any) -> str:
    source = str(getattr(event, "source", "") or "")
    if source and source != "agent":
        return ""
    message = getattr(event, "llm_message", None)
    content = getattr(message, "content", None)
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    try:
        return "\n".join(c.text for c in content if hasattr(c, "text")).strip()
    except TypeError:
        return ""


# Pairs the SDK's action and observation events into one span each. Registered as a
# conversation callback, so it sees events as the agent loop produces them. An action is
# held in _pending until its observation arrives; flush emits whatever is still held as an
# error span with no output.
class ToolCallRecorder:
    # Inputs: emit is called with the span's fields (tool_name, tool_input, tool_output,
    # latency_ms, outcome and more); cap limits each payload's characters; clock times calls.
    def __init__(
        self,
        emit: Callable[..., Any],
        *,
        cap: int = PAYLOAD_CAP,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._emit = emit
        self._cap = cap
        self._clock = clock
        self._pending: dict[str, tuple[str, str, int, bool, float]] = {}
        self.emitted = 0

    # Handles one conversation event: agent text becomes a "message" span, an action is held,
    # and an observation closes the action it answers. Other events are ignored.
    # Side effects: calls emit.
    def __call__(self, event: Any) -> None:
        if isinstance(event, MessageEvent):
            # What the agent said between tool calls, in its own words, so a
            # role's explanation of what it is about to do is in the trace.
            text = _message_text(event)
            if text:
                self._emit(tool_name="message", tool_input=text, tool_output="",
                           latency_ms=0.0, outcome="ok")
                self.emitted += 1
            return
        if isinstance(event, ActionEvent):
            text, full, cut = _clip(_text_of(event.action), self._cap)
            self._pending[str(event.tool_call_id)] = (
                str(event.tool_name), text, full, cut, self._clock(),
            )
            return
        if isinstance(event, ObservationEvent):
            self._close(str(event.tool_call_id), event)

    # Emits the span for call_id, paired with its held action when there is one.
    # Inputs: event None (from flush) records a call that never returned, as outcome "error".
    #   An observation with no held action is recorded with harness.tool.unpaired set.
    # Side effects: calls emit; removes the held action.
    def _close(self, call_id: str, event: ObservationEvent | None) -> None:
        held = self._pending.pop(call_id, None)
        if held is None:
            # An observation with no action: the pairing is broken rather than
            # the call being uninteresting, so it is recorded as itself.
            name = str(getattr(event, "tool_name", "") or "?")
            tool_in, in_full, in_cut, started = "", 0, False, self._clock()
        else:
            name, tool_in, in_full, in_cut, started = held
        out_text, out_full, out_cut = "", 0, False
        if event is not None:
            out_text, out_full, out_cut = _clip(
                _text_of(event.observation), self._cap
            )
        self._emit(
            tool_name=name,
            tool_input=tool_in,
            tool_output=out_text if event is not None else None,
            latency_ms=(self._clock() - started) * 1000,
            outcome="ok" if event is not None else "error",
            error=None if event is not None else "no observation returned",
            attributes={
                "harness.tool.input_chars": in_full,
                "harness.tool.output_chars": out_full,
                # Never silent: a reader can tell a short payload from a cut
                # one, and can tell how much was cut.
                "harness.tool.input_truncated": in_cut,
                "harness.tool.output_truncated": out_cut,
                "harness.tool.unpaired": held is None,
                "harness.tool.call_id": call_id,
            },
        )
        self.emitted += 1

    # Emits every action still waiting for an observation.
    def flush(self) -> None:
        for call_id in list(self._pending):
            self._close(call_id, None)
