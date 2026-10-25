# harness/subscription/claude_placeholder.py
# Purpose: Recognises Claude Code's inert deferred-tool placeholder and sorts a request's tools into Haskap's, inert and foreign.
# Used by: harness.subscription.claude_runtime (``NAME``); tests/support/claude_standin.py
#   (``offered``, on the stand-in's recorded requests).
# Observed in the pinned Claude Code 2.1.296 (its bundle, and runs against the
# stand-in): Claude Code adds ``DeferredToolPlaceholder`` (``ENTRY``) to a
# request's tools when it loads tools mid-conversation without its own tool search
# (Haskap's ``--tools ""`` removes that search tool) on a first-party Claude
# sign-in with a model that takes mid-conversation tool changes. It was not seen
# on the GLM Coding Plan, nor with ``CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS`` set
# (Haskap does not set it). It is a wire entry only: ``defer_loading`` keeps it
# from the model, it takes no input, and it is not in Claude Code's tool pool, so
# it is absent from ``system/init``'s ``tools``. A call to it is answered by
# Claude Code with ``REFUSAL`` as an error tool result.
# How Haskap treats it: ``offered`` sorts a request's tools into Haskap's, this
# exact entry, and foreign (a tool of this name in any other shape is foreign).
# ``system/init`` listing a tool of this name breaks the boundary like any other
# foreign tool; claude_runtime counts a refused call to it in ``placeholder_calls``.

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

NAME = "DeferredToolPlaceholder"
# The entry exactly as the pinned Claude Code sends it.
ENTRY = {"name": NAME,
         "description": ("Reserved placeholder that keeps deferred tool loading active; "
                         "never call this tool."),
         "input_schema": {"type": "object", "properties": {}},
         "defer_loading": True}
# What Claude Code answers a call to it with (an error tool result).
REFUSAL = f"No such tool available: {NAME}"
# Haskap's own tools on Claude Code (claude_runtime.TOOL_PREFIX) and the
# structured answer ``--json-schema`` adds.
HASKAP_PREFIX = "mcp__haskap__"
ANSWER_TOOL = "StructuredOutput"


# Whether a request's tool entry is exactly ``ENTRY`` (every field, no other).
def is_placeholder(entry: Any) -> bool:
    return isinstance(entry, dict) and entry == ENTRY


# A request's tool names sorted by ``offered``. ``deferred`` lists those of
# Haskap's own that were sent with ``defer_loading`` (not shown to the model).
@dataclass(frozen=True)
class Offered:
    haskap: tuple[str, ...]
    inert: tuple[str, ...]
    foreign: tuple[str, ...]
    deferred: tuple[str, ...]


# Sorts a request's ``tools`` entries, as sent, into Haskap's (``mcp__haskap__*``
# and ``StructuredOutput``), the inert placeholder, and foreign.
# Returns: Offered; a foreign entry without a name is named by its first 80
#   characters of ``repr``.
def offered(tools: Any) -> Offered:
    haskap, inert, foreign, deferred = [], [], [], []
    for t in tools or []:
        name = str(t.get("name") or "") if isinstance(t, dict) else ""
        if is_placeholder(t):
            inert.append(name)
        elif name.startswith(HASKAP_PREFIX) or name == ANSWER_TOOL:
            haskap.append(name)
            if t.get("defer_loading"):
                deferred.append(name)
        else:
            foreign.append(name or repr(t)[:80])
    return Offered(tuple(haskap), tuple(inert), tuple(foreign), tuple(deferred))
