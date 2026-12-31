# harness/providers/zai.py
# Purpose: What Z.ai documents for the two GLM routes: endpoints, models, business error codes and how a refusal is classified.
# Used by: harness.runtime.proxy (``finish_failure``), harness.subscription.claude_runtime
#   (``error_of``, ``status_of``, ``classify``, ``CODES``), harness.providers.limits (``classify``).
# Sources, read 2026-10-08 (provider rules are in docs/models/providers-policy.md):
# docs.z.ai /devpack/usage-policy, /devpack/tool/others, /devpack/tool/claude,
# /devpack/faq, /devpack/overview, /guides/overview/quick-start, /guides/llm/glm-5.3,
# /guides/capabilities/{streaming,function-calling,thinking-mode},
# /api-reference/api-code and /api-reference/llm/chat-completion. Two connections,
# two endpoints, two bills: the GLM Coding Plan (subscription quota) is Claude Code
# against ``https://api.z.ai/api/anthropic``, the endpoint Z.ai documents for Claude
# Code ("Incorrect endpoint configuration will result in inability to use GLM Coding
# Plan subscription quota"); the GLM API (pay-as-you-go, ``/api/paas/v4``) is billed
# per token to the account balance, through Haskap's egress proxy (``providers``
# adapter ``glm``; Haskap does not use Z.ai's paid web search tool). Z.ai's
# quick start says plan keys and standard API keys "are now managed separately"
# (``zai-devpack`` in harness/catalog/models.yaml), so Haskap keeps one key per
# connection and sends each only to its own endpoint. A leaf module: no harness
# imports beyond the failure kinds. The codes and what they mean are Rust
# (harness/platform/shared/native/src/providers/zai.rs).

from __future__ import annotations

from harness.platform import native
from harness.subscription.classify import Failure

_RULES = native.part("zai")

HOST = "api.z.ai"
# Z.ai documents three endpoints (2026-10-22, docs.z.ai Claude Code guide and the
# console at ``DOCS["keys"]``):
#   * Anthropic (Messages) ``/api/anthropic``: the Claude Code path, drawing on
#     the Coding Plan's quota. This is what Claude Code and Haskap use.
#   * Coding (OpenAI shape) ``/api/coding/paas/v4``: also Coding Plan quota.
#   * General (OpenAI shape) ``/api/paas/v4``: billed on demand to the balance.
# The coding endpoint for Claude Code (Anthropic Messages): usage counts against
# the Coding Plan's quota. It MUST stay ``/api/anthropic`` for the Coding Plan
# flow: swapping it for the general endpoint (``API_BASE``) would charge the
# account balance instead of the plan and break the working Claude Code path.
CODING_ANTHROPIC_BASE = "https://api.z.ai/api/anthropic"
# The general API (OpenAI Chat Completions shape): usage is billed to the
# account balance.
API_BASE = "https://api.z.ai/api/paas/v4"

DOCS = {
    "keys": "https://z.ai/manage-apikey/apikey-list",
    "billing": "https://z.ai/manage-apikey/billing",
    "plan": "https://z.ai/manage-apikey/subscription",
    "usage_policy": "https://docs.z.ai/devpack/usage-policy",
    "supported_tools": "https://docs.z.ai/devpack/tool/others",
    "claude_code": "https://docs.z.ai/devpack/tool/claude",
    "coding_faq": "https://docs.z.ai/devpack/faq",
    "api_quick_start": "https://docs.z.ai/guides/overview/quick-start",
    "errors": "https://docs.z.ai/api-reference/api-code",
    "pricing": "https://docs.z.ai/guides/overview/pricing",
}

# Every Z.ai business code Haskap acts on: (kind, code Haskap records, what it
# is). Anything else is classified by its HTTP status alone (``classify``: a
# rate limit of unknown kind, an outage or a refusal), never as a usage limit.
# ``None`` for the kind means "decided by the route" (see ``classify``).
CODES: dict[str, tuple[str | None, str, str]] = dict(_RULES.codes())

# How a streamed answer ends abnormally: ``finish_reason`` values the Chat
# Completions reference lists beside stop, tool_calls and length. A client
# library may read any of them as a normal stop, so the egress proxy ends such
# a stream with an error instead (harness.runtime.proxy).
ABNORMAL_FINISH = dict(_RULES.abnormal_finish())


# ``(business code, message)`` from an error body: a decoded JSON object, or text
# carrying one, as Claude Code prints a refusal (``API Error: 429 {"error": ...}``).
# Without parsable JSON the code is taken from a ``"code": NNNN`` in the text and the
# message is the first 400 characters. Nothing is inferred from wording.
# Returns: ("", "") when no code or message is found.
def error_of(body) -> tuple[str, str]:
    return _RULES.error_of(body)


# The HTTP status Claude Code printed with a refusal, or None.
def status_of(text: str) -> int | None:
    return _RULES.status_of(text)


# The reset time a limit refusal states, as a Unix time, only when unambiguous: an
# RFC 3339 time with its offset, or a Unix timestamp after "reset at". Z.ai documents
# the text but not the time's format or zone, so a time without an offset is not
# guessed at.
# Returns: The time, or None when absent, invalid or not in the future.
def reset_in(message: str, now: float | None = None) -> float | None:
    return _RULES.reset_in(message, now)


# The failure a Z.ai answer is, or None for a status below 400.
# Inputs: ``route`` is ``glm`` (API) or ``glm-coding`` (Coding Plan): 1113 is no
#   balance (EXHAUSTED) on the API, and on the plan no active package or balance for the
#   region (EXHAUSTED too, with no reset time: a usage limit the chain moves past, never a
#   refused key), and a usage-window code
#   on the API is REFUSED (only the plan has usage windows). ``retry_after`` is the
#   provider's own, as a Unix time.
# Returns: A Failure from ``CODES`` (status 429 when none was given), else one from
#   the HTTP status alone (401 AUTH; 429 rate limit of unknown kind; 5xx OUTAGE; 404
#   UNSUPPORTED; 400, 403, 413, 422 REFUSED; otherwise AMBIGUOUS).
def classify(status: int | None, body, *, route: str, retry_after: float | None = None,
             now: float | None = None) -> Failure | None:
    found = _RULES.classify(status, body, route, retry_after, now)
    return None if found is None else Failure(*found)


# The failure a streamed answer's abnormal ``finish_reason`` is, or None for a
# normal one.
def finish_failure(finish_reason: str) -> Failure | None:
    hit = ABNORMAL_FINISH.get(finish_reason or "")
    if hit is None:
        return None
    kind, code, text = hit
    return Failure(kind, text, None, code)
