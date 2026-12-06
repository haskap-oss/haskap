# harness/subscription/idle_bound.py
# Purpose: Ends a plan turn whose runtime sends nothing for too long, as a dropped connection.
# Used by: harness.subscription.codex_runtime, harness.subscription.kimi_runtime (``Watch``, ``message``,
#   ``CODE``), harness.subscription.plan_role (``seconds_of``).
# A provider that stops streaming without closing the connection costs the run its
# time and no tokens, so no token ceiling comes near it. Seen with the ChatGPT plan
# through the pinned Codex 0.160.0: a reasoning item, then nothing for 15 minutes
# until OpenAI closed the stream. A running turn that receives no runtime event for
# the bound is therefore ended as a dropped connection (``classify.AMBIGUOUS``, code
# ``CODE``) by the runtime module: its own interrupt, then the same classification,
# retries and pause as a provider's drop. Every event the runtime sends for the turn
# counts (stream deltas, items, tool calls and their progress, usage reports). While
# one of Haskap's tools runs the clock stands still: the tool has its own time limit.
# Observed against the pinned runtimes with a stand-in provider: Codex 0.160.0 asks
# for no reasoning summary, so a reasoning model sends ``item/started`` and then
# nothing until it ends; the Kimi Code CLI 2.1.1 streams its thinking
# (``agent_thought_chunk``) and has no stream timeout of its own. Claude Code is not
# watched here: it prints nothing while it thinks and has its own stream watchdog
# (docs/models/billing-and-limits.md). ``DEFAULT_SECONDS`` (10 minutes) is above what Haskap
# assumes the runtimes' own clients treat as a dead stream (Codex
# ``stream_idle_timeout_ms`` 5 minutes, Claude Code 3; not among models.yaml's
# sources), and below the 15 minutes after which OpenAI was seen to close a stalled
# stream. ``MAX_SECONDS`` is the most ``plan_stream_idle_seconds`` may set.

from __future__ import annotations

import time

DEFAULT_SECONDS = 600
MIN_SECONDS = 60
MAX_SECONDS = 1800
SETTING = "plan_stream_idle_seconds"
# The failure's code, on every runtime (``classify``); Codex's own error
# names are camelCase, and the turn's error carries this one.
CODE = "haskapStreamIdle"


# The idle bound for a run's plan calls.
# Returns: ``HASKAP_PLAN_IDLE_SECONDS`` when set to a positive number (capped at
#   ``MAX_SECONDS``, not raised to ``MIN_SECONDS``; used by checks and tests); else the
#   configuration's ``plan_stream_idle_seconds`` (default ``DEFAULT_SECONDS``) held
#   between ``MIN_SECONDS`` and ``MAX_SECONDS``.
def seconds_of(config) -> float:
    from harness.paths import env

    raw = (env("PLAN_IDLE_SECONDS", "") or "").strip()
    try:
        given = float(raw) if raw else None
    except ValueError:
        given = None
    if given is not None and given > 0:
        return float(min(given, MAX_SECONDS))
    try:
        value = float(getattr(config, SETTING, DEFAULT_SECONDS) or DEFAULT_SECONDS)
    except (TypeError, ValueError):
        value = float(DEFAULT_SECONDS)
    return float(min(max(value, MIN_SECONDS), MAX_SECONDS))


# A duration in words: whole or one-decimal minutes from 120 seconds, else seconds.
def duration_words(seconds: float) -> str:
    s = round(float(seconds))
    if s >= 120:
        m = s / 60
        return f"{m:.0f} minutes" if abs(m - round(m)) < 0.05 else f"{m:.1f} minutes"
    return f"{s} seconds"


# The turn's error text: what Haskap saw and that it ended the turn. The last event
# heard is in ``Watch.fire``'s record.
def message(seconds: float) -> str:
    return (f"the provider sent nothing for {duration_words(seconds)} (no streamed text, "
            f"reasoning, item or tool call), so Haskap ended the turn ({SETTING}: "
            f"{int(seconds)} seconds)")


# The idle clock of one turn. Callers call ``heard`` on every event of the turn,
# ``tool_started``/``tool_ended`` around Haskap's own tool calls (the clock stands
# still while any runs), and poll ``due``; ``fire`` records the bound once, after
# which ``due`` stays False.
class Watch:
    # Inputs: ``seconds`` is the bound (None or 0: never due); ``clock`` the time source.
    def __init__(self, seconds: float | None, clock=time.monotonic):
        self.seconds = float(seconds) if seconds else None
        self._clock = clock
        self.last = clock()
        self.last_event = "the turn's start"
        self.tools: set[str] = set()
        self.fired: dict | None = None

    # Restarts the clock and keeps ``what`` as the last event.
    def heard(self, what: str) -> None:
        self.last = self._clock()
        self.last_event = what

    # Marks one of Haskap's tool calls as running; counts as an event.
    def tool_started(self, item_id: str) -> None:
        self.tools.add(str(item_id))
        self.heard("a tool call started")

    # Marks the tool call as finished (not an event).
    def tool_ended(self, item_id: str) -> None:
        self.tools.discard(str(item_id))

    # Seconds since the last event.
    def silent_for(self) -> float:
        return self._clock() - self.last

    # Whether the bound has passed: never without a bound, after ``fire``, or while a
    # Haskap tool runs (the clock is then reset to now).
    def due(self) -> bool:
        if self.seconds is None or self.fired is not None:
            return False
        if self.tools:
            # Haskap's own tool is working: the provider is not being waited for.
            self.last = self._clock()
            return False
        return self.silent_for() > self.seconds

    # Records the bound that fired: its setting name, seconds, the silence and the last
    # event heard.
    # Returns: The record (also kept as ``fired``).
    def fire(self) -> dict:
        self.fired = {"bound": SETTING, "bound_seconds": int(self.seconds or 0),
                      "silent_seconds": round(self.silent_for(), 1),
                      "last_event": self.last_event}
        return self.fired
