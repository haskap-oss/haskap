# harness/subscription/schema.py
# Purpose: Reads a model's final message as JSON: the whole message, or one fenced block
#   that is the whole message.
# Used by: harness.subscription.kimi_runtime (_json_of).

from __future__ import annotations

import json
import re

# A whole message that is one fenced code block, untagged or tagged ``json``,
# with nothing but whitespace around it.
_FENCED = re.compile(r"\A\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*\Z",
                     re.DOTALL | re.IGNORECASE)


# The message as JSON: the whole message, or the one fenced block that is the whole
# message. Never JSON taken out of prose or out of one of several blocks.
# Errors: ValueError when it is neither.
def _json_of(text: str):
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = _FENCED.match(text or "")
    # One block: no fence line inside it (a fence inside a JSON string, on
    # the string's own line, is not one).
    if m is None or re.search(r"^[ \t]*```", m.group(1), re.MULTILINE):
        raise ValueError("not a JSON answer")
    return json.loads(m.group(1))


