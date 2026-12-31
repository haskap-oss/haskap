# harness/subscription/idle_bound.py
# Purpose: Ends a plan turn whose runtime sends nothing for too long, as a dropped connection.
# Used by: harness.subscription.codex_runtime, harness.subscription.kimi_runtime.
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
# The clock is Rust (harness/platform/shared/native/src/subscription/idle_bound.rs).

from __future__ import annotations

from harness.platform import native

_RULES = native.part("idle_bound")

DEFAULT_SECONDS = 600
MIN_SECONDS = 60
MAX_SECONDS = 1800
SETTING = _RULES.SETTING
# The failure's code, on every runtime (``classify``); Codex's own error
# names are camelCase, and the turn's error carries this one.
CODE = _RULES.CODE


# A duration in words: whole or one-decimal minutes from 120 seconds, else seconds.
def duration_words(seconds: float) -> str:
    return _RULES.duration_words(seconds)


# The turn's error text: what Haskap saw and that it ended the turn. The last event
# heard is in ``Watch.fire``'s record.
def message(seconds: float) -> str:
    return _RULES.message(seconds)


# The idle clock of one turn. Callers call ``heard`` on every event of the turn,
# ``tool_started``/``tool_ended`` around Haskap's own tool calls (the clock stands
# still while any runs), and poll ``due``; ``fire`` records the bound once, after
# which ``due`` stays False.
Watch = _RULES.Watch
