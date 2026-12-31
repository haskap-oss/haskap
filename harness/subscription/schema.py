# harness/subscription/schema.py
# Purpose: Reads a model's final message as JSON: the whole message, or one fenced block
#   that is the whole message (harness/platform/shared/native/src/subscription/schema.rs).
# Used by: harness.subscription.kimi_runtime (_json_of).

from __future__ import annotations

from harness.platform import native

_RULES = native.part("schema")


# The message as JSON: the whole message, or the one fenced block that is the whole
# message. Never JSON taken out of prose or out of one of several blocks.
# Errors: ValueError when it is neither.
def _json_of(text: str):
    return _RULES.json_of(text)
