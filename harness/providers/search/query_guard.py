# harness/providers/search/query_guard.py
# Purpose: Refuses a web search query that is too long, carries a credential or looks like pasted code.
# Used by: harness.haskap_agents.researcher (the Researcher's web search), harness.research.tools
#   (through its earlier name, harness.research.query_guard).

# Checks a query that Haskap's own web_search tool is about to send for an agent
# (through a helper turn on another subscription, or the paid Kimi Platform search).
# The query leaves the run for a provider that has not seen the repository, so it may
# carry one short line and nothing else: no credential and no pasted code.
# Searches made by an agent runtime's own built-in search tool do not pass through here.
# Deterministic: no model, network or SDK imports.

from __future__ import annotations

import re

# Longer than any query a search engine needs.
MAX_CHARS = 300

# Signs of source code rather than words to search for; one is ordinary in a
# query (an error message, a function's name), several together are a paste.
_CODE = tuple(re.compile(p) for p in (
    r"\bdef \w+\s*\(", r"\bclass \w+\s*[:(]", r"^\s*(?:import|from) [\w.]+",
    r"\bfunction\s*\w*\s*\(", r"=>", r"\breturn\b", r"[;{}]", r"#include\b",
    r"\b\w+\s*=\s*[\w\"'\[{(]", r"\b(?:const|let|var) \w+\s*="))


# Says why a query may not be sent.
# Inputs: query is normalized first (None becomes "", whitespace runs become one space).
# Returns: the reason as a sentence for the agent, or "" when the query may be sent.
#   Refused when it is longer than MAX_CHARS, when redaction would change it (a
#   credential-shaped string), or when three or more _CODE patterns match.
def problem(query: str) -> str:
    q = " ".join(str(query or "").split())
    if len(q) > MAX_CHARS:
        return (f"a search query is at most {MAX_CHARS} characters: search for what you "
                "need to know, never paste code or file contents")
    from harness.record.redaction import redact

    if redact(q) != q:
        return "the query holds what looks like a credential or a code: leave it out"
    if sum(1 for rx in _CODE if rx.search(q)) >= 3:
        return ("the query looks like pasted code: describe what you need to know in a few "
                "words instead")
    return ""


# Returns the form of a refused query that the record keeps: whitespace normalized,
# redacted, then cut to MAX_CHARS characters.
def recorded(query: str) -> str:
    from harness.record.redaction import redact

    return redact(" ".join(str(query or "").split()))[:MAX_CHARS]
