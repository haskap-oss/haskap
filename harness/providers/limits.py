# harness/providers/limits.py
# Purpose: Classifies a provider's HTTP error answer into the shared failure kinds, and reads reset times from headers.
# Used by: harness.runtime.proxy (``classify_http``, ``reset_from_headers``), harness.runtime.provider_keys
#   (key checks), harness.subscription.kimi_runtime (``classify_http`` for the Kimi Code CLI's errors).
# Maps an HTTP status and body to the failure kinds of ``harness.subscription.classify``.
# The ChatGPT plan is classified from Codex's structured signals instead
# (``classify.classify``); GLM answers go to ``zai.classify``. Kimi Code's limits are
# matched by the exact status and message start in ``KIMI_CODE`` (http_errors.rs; the table follows
# Kimi Code's error reference, read 2026-10; it is not among models.yaml's sources):
# the 5-hour window, the legacy weekly quota and the monthly total are 403 with
# distinct messages, membership verification is 402, plan access is 401. Anything
# else at those statuses is a rate limit of unknown kind, never a confirmed usage
# limit. No Kimi Code error answer carries a reset time, so none is invented; the
# reset times Kimi reports through the CLI's server (``kimi_usage``) are only shown.

from __future__ import annotations

from harness.platform import native
from harness.subscription.classify import Failure

_RULES = native.part("http_errors")


# The failure an error answer from adapter ``adapter_id`` is.
# Returns: None for a status below 400. GLM routes through ``zai.classify``; Kimi Code
#   through ``KIMI_CODE`` then 401 AUTH, 5xx OUTAGE, undocumented 402, 403, 429
#   RATE_UNKNOWN, else REFUSED or AMBIGUOUS; Kimi Platform by its error type; OpenAI and
#   Anthropic through the codes and messages they document; then by status: 401 AUTH, 429
#   RATE_UNKNOWN (with ``reset_at``), 404 UNSUPPORTED, 400, 403, 413, 422 REFUSED, 5xx
#   OUTAGE, 408 ROLE, otherwise AMBIGUOUS.
def classify_http(adapter_id: str, status: int, body, reset_at: float | None = None) -> Failure | None:
    found = _RULES.classify(adapter_id, status, body, reset_at)
    return None if found is None else Failure(*found)


# When the provider says a limit resets, from its response headers, as a Unix time.
# Read in order: ``X-RateLimit-Reset`` (Kimi Platform, a Unix time); ``Retry-After``
# (seconds or an HTTP date); then, for a limit whose remaining count is 0, OpenAI's
# ``x-ratelimit-reset-requests`` and ``-tokens`` durations and Anthropic's
# ``anthropic-ratelimit-*-reset`` times, the latest of them.
# Returns: The time, or None when the headers say nothing usable.
def reset_from_headers(headers, now: float | None = None) -> float | None:
    return None if headers is None else _RULES.reset_from_headers(headers, now)
