# harness/providers/limits.py
# Purpose: Classifies a provider's HTTP error answer into the shared failure kinds, and reads reset times from headers.
# Used by: harness.runtime.proxy (``classify_http``, ``reset_from_headers``), harness.runtime.provider_keys
#   (key checks), harness.subscription.kimi_runtime (``classify_http`` for the Kimi Code CLI's errors).
# Maps an HTTP status and body to the failure kinds of ``harness.subscription.classify``.
# The ChatGPT plan is classified from Codex's structured signals instead
# (``classify.classify``); GLM answers go to ``zai.classify``. Kimi Code's limits are
# matched by the exact status and message start in ``KIMI_CODE`` (the table follows
# Kimi Code's error reference, read 2026-10; it is not among models.yaml's sources):
# the 5-hour window, the legacy weekly quota and the monthly total are 403 with
# distinct messages, membership verification is 402, plan access is 401. Anything
# else at those statuses is a rate limit of unknown kind, never a confirmed usage
# limit. No Kimi Code error answer carries a reset time, so none is invented; the
# reset times Kimi reports through the CLI's server (``kimi_usage``) are only shown.

from __future__ import annotations

from harness.providers import zai
from harness.subscription.classify import (
    AMBIGUOUS,
    AUTH,
    EXHAUSTED,
    LIMITED,
    OUTAGE,
    RATE_UNKNOWN,
    REFUSED,
    ROLE,
    UNSUPPORTED,
    Failure,
)

# (status, documented message start, kind, code recorded for it)
KIMI_CODE = (
    (401, "the api key appears to be invalid", AUTH, "kimi_invalid_key"),
    (401, "invalid authentication", AUTH, "kimi_invalid_authentication"),
    (401, "your current subscription does not have access", UNSUPPORTED, "kimi_plan_access"),
    (401, "your current plan supports only", UNSUPPORTED, "kimi_plan_context"),
    (401, "your model id does not exist", UNSUPPORTED, "kimi_model_id"),
    (404, "not found the model", UNSUPPORTED, "kimi_code_model"),
    (402, "we're unable to verify your membership", AMBIGUOUS, "kimi_membership_unverified"),
    (403, "you've reached your 5-hour usage limit", EXHAUSTED, "kimi_5h_window"),
    (403, "you've reached your weekly", EXHAUSTED, "kimi_weekly_quota"),
    (403, "you've reached your monthly usage limit", EXHAUSTED, "kimi_monthly_quota"),
    (403, "you've reached your concurrent request limit", LIMITED, "kimi_concurrency"),
    (429, "we're receiving too many requests", LIMITED, "kimi_too_many_requests"),
    (429, "the engine is currently overloaded", OUTAGE, "kimi_engine_overloaded"),
)

# Kimi Platform's documented error types (platform.kimi.ai/docs/api/errors).
KIMI_PLATFORM = {
    "invalid_authentication_error": AUTH,
    "incorrect_api_key_error": AUTH,
    "permission_denied_error": REFUSED,
    "resource_not_found_error": UNSUPPORTED,
    "content_filter": REFUSED,
    "engine_overloaded_error": OUTAGE,
    "rate_limit_reached_error": LIMITED,
    # Insufficient balance: a per-token route has run out of money. Not a
    # subscription limit, and nothing to fall back from.
    "exceeded_current_quota_error": EXHAUSTED,
}


# ``(message, type or code)`` of an error body; ("", "") for a body that is not an
# object.
def _message(body) -> tuple[str, str]:
    if isinstance(body, dict):
        e = body.get("error")
        if isinstance(e, dict):
            return str(e.get("message") or ""), str(e.get("type") or e.get("code") or "")
        if isinstance(e, str):
            return e, ""
        return str(body.get("message") or ""), ""
    return "", ""


# ``(message, type, code, details.error_code)`` of an OpenAI- or Anthropic-shaped
# error body; empty strings when there is no ``error`` object.
def _fields(body) -> tuple[str, str, str, str]:
    e = body.get("error") if isinstance(body, dict) else None
    if not isinstance(e, dict):
        return "", "", "", ""
    det = e.get("details") if isinstance(e.get("details"), dict) else {}
    return (str(e.get("message") or ""), str(e.get("type") or ""), str(e.get("code") or ""),
            str(det.get("error_code") or ""))


# OpenAI's error codes (developers.openai.com/api/docs/guides/error-codes,
# 2026-10-10): the billing 429s, which retrying does not end, by ``error.code``
# ("The broader error.type can still be insufficient_quota").
OPENAI_BALANCE = {"insufficient_quota": "openai_insufficient_quota",
                  "credit_balance_exhausted": "openai_insufficient_quota"}
OPENAI_SPEND_LIMIT = frozenset({"organization_spend_limit_exceeded",
                                "project_spend_limit_exceeded",
                                "organization_usage_limit_exceeded"})


# OpenAI answers that each need a different action, by documented code or message:
# spend limit and balance (EXHAUSTED), project or organization (AUTH), an IP not
# allowed (REFUSED), other 401 (AUTH), unsupported region (REFUSED), verification
# required and model not found (UNSUPPORTED), a 429 rate limit (RATE_UNKNOWN with the
# reset). Codes OpenAI's current error page does not list are matched where answers
# carry them.
# Returns: The Failure, or None when none of these applies.
def _openai(status: int, message: str, etype: str, code: str, reset_at) -> Failure | None:
    low = message.strip().lower()
    if code in OPENAI_SPEND_LIMIT:
        return Failure(EXHAUSTED, message, status, "openai_spend_limit")
    if code in OPENAI_BALANCE or etype in OPENAI_BALANCE:
        return Failure(EXHAUSTED, message, status, OPENAI_BALANCE.get(code) or
                       OPENAI_BALANCE[etype])
    if code == "mismatched_project" or "openai-project header" in low:
        return Failure(AUTH, message, status, "openai_project_mismatch")
    if code in ("invalid_organization", "no_organization") or low.startswith(
            ("no such organization", "you must be a member of an organization",
             "openai-organization header")):
        return Failure(AUTH, message, status, "openai_organization")
    if status == 401 and "ip" in low.split() and "not authorized" in low:
        return Failure(REFUSED, message, status, "openai_ip_not_allowed")
    if status == 401:
        return Failure(AUTH, message, status, "openai_invalid_key")
    if code == "unsupported_country_region_territory" or low.startswith(
            "country, region, or territory not supported"):
        return Failure(REFUSED, message, status, "openai_unsupported_region")
    if "must be verified" in low:
        # Organization verification (developers.openai.com/api/docs/guides/
        # image-generation, /reasoning): a model, or a feature of one, that
        # the organization may use once verified.
        return Failure(UNSUPPORTED, message, status, "openai_verification_required")
    if code == "model_not_found" or (status in (403, 404) and "model" in low):
        return Failure(UNSUPPORTED, message, status, "openai_model_not_found")
    if status == 429 and (code in ("rate_limit_exceeded", "slow_down")
                          or etype in ("rate_limit_error", "requests", "tokens")):
        # Retried by the client and kept until the reset OpenAI's headers give
        # (``reset_from_headers``); as every API 429, not taken for a plan's
        # confirmed limit.
        return Failure(RATE_UNKNOWN, message, status, "openai_rate_limit", reset_at)
    return None


# Anthropic answers by ``error.type`` and the documented messages
# (platform.claude.com/docs/en/api/errors, /rate-limits, read 2026-10-10): workspace
# header problems (AUTH), credit balance, usage limits and the spend cap (EXHAUSTED),
# authentication (AUTH), not found (UNSUPPORTED), permission (REFUSED), rate limit
# (RATE_UNKNOWN with the reset), overloaded (OUTAGE).
# Returns: The Failure, or None when none of these applies.
def _anthropic(status: int, message: str, etype: str, detail_code: str,
               reset_at) -> Failure | None:
    low = message.strip().lower()
    if low.startswith("anthropic-workspace-id is required"):
        return Failure(AUTH, message, status, "anthropic_workspace_required")
    if low.startswith("anthropic-workspace-id header must be"):
        return Failure(AUTH, message, status, "anthropic_workspace_invalid")
    if etype == "not_found_error" and low.startswith("workspace "):
        return Failure(AUTH, message, status, "anthropic_workspace_not_found")
    if etype == "billing_error" or (status in (400, 402)
                                    and low.startswith("your credit balance is too low")):
        return Failure(EXHAUSTED, message, status, "anthropic_credit_balance")
    if status == 400 and low.startswith("you have reached your specified api usage limits"):
        return Failure(EXHAUSTED, message, status, "anthropic_usage_limit")
    if etype == "rate_limit_error" and detail_code == "enforced_spend_limit_reached":
        # The tier's monthly spend cap: no retry-after, nothing to wait for.
        return Failure(EXHAUSTED, message, status, "anthropic_spend_cap")
    if etype == "authentication_error" or status == 401:
        return Failure(AUTH, message, status, "anthropic_invalid_key")
    if etype == "not_found_error":
        return Failure(UNSUPPORTED, message, status, "anthropic_model_not_found")
    if etype == "permission_error":
        return Failure(REFUSED, message, status, "anthropic_permission")
    if etype == "rate_limit_error":
        # A rate limit, or the tier's spend cap when the answer carries no
        # detail: kept until the provider's ``retry-after`` or reset headers.
        return Failure(RATE_UNKNOWN, message or "429 Too Many Requests", status,
                       "anthropic_rate_limit", reset_at)
    if etype == "overloaded_error":
        return Failure(OUTAGE, message, status, "anthropic_overloaded")
    return None


# For the OpenAI and Anthropic API routes, the answers that decide whether a role can
# run on the route at all (a refused key, organization or workspace, a used-up balance
# or spend limit, a model not given, a named rate limit); the status alone would call
# a used-up balance a rate limit or a bad request.
# Returns: The Failure, or None for another adapter or no match.
def _balance_or_model(adapter_id: str, status: int, body, reset_at=None) -> Failure | None:
    message, etype, code, detail_code = _fields(body)
    if adapter_id == "openai":
        return _openai(status, message, etype, code, reset_at)
    if adapter_id == "anthropic":
        return _anthropic(status, message, etype, detail_code, reset_at)
    return None


# The failure an error answer from adapter ``adapter_id`` is.
# Returns: None for a status below 400. GLM routes through ``zai.classify``; Kimi Code
#   through ``KIMI_CODE`` then 401 AUTH, 5xx OUTAGE, undocumented 402, 403, 429
#   RATE_UNKNOWN, else REFUSED or AMBIGUOUS; Kimi Platform by its error type; OpenAI and
#   Anthropic through ``_balance_or_model``; then by status: 401 AUTH, 429
#   RATE_UNKNOWN (with ``reset_at``), 404 UNSUPPORTED, 400, 403, 413, 422 REFUSED, 5xx
#   OUTAGE, 408 ROLE, otherwise AMBIGUOUS.
def classify_http(adapter_id: str, status: int, body, reset_at: float | None = None) -> Failure | None:
    if status < 400:
        return None
    if adapter_id in ("glm", "glm-coding"):
        return zai.classify(status, body, route=adapter_id, retry_after=reset_at)
    message, etype = _message(body)
    if adapter_id == "openrouter" and status == 402:
        # OpenRouter's documented insufficient-credit refusal. Keep it as a
        # balance limit, so repeatedly retrying never burns the request budget.
        return Failure(EXHAUSTED, message or "OpenRouter has insufficient credits.",
                       status, "openrouter_insufficient_credits")
    low = message.strip().lower().replace("’", "'")
    if adapter_id == "kimi-code":
        for st, start, kind, code in KIMI_CODE:
            if status == st and low.startswith(start):
                return Failure(kind, message, status, code, reset_at if kind == EXHAUSTED else None)
        if status in (401,):
            return Failure(AUTH, message or "authentication refused", status, "kimi_401")
        if status >= 500:
            return Failure(OUTAGE, message, status, "")
        # A 402, 403 or 429 whose message is not a documented one could be a
        # limit, or not: recorded as unknown, never as a confirmed limit.
        if status in (402, 403, 429):
            return Failure(RATE_UNKNOWN, message or f"HTTP {status}", status, "kimi_undocumented")
        return Failure(REFUSED if status in (400, 404, 413, 422) else AMBIGUOUS, message, status, "")
    if adapter_id == "kimi" and etype in KIMI_PLATFORM:
        return Failure(KIMI_PLATFORM[etype], message, status, etype,
                       reset_at if KIMI_PLATFORM[etype] == LIMITED else None)
    found = _balance_or_model(adapter_id, status, body, reset_at)
    if found is not None:
        return found
    if status == 401:
        return Failure(AUTH, message, status, etype)
    if status == 429:
        # Which limit it was is not said; a time to retry, when the provider
        # gave one, is still the provider's.
        return Failure(RATE_UNKNOWN, message or "429 Too Many Requests", status, etype, reset_at)
    if status in (400, 403, 404, 413, 422):
        return Failure(UNSUPPORTED if status == 404 else REFUSED, message, status, etype)
    if status >= 500 or status == 529:
        return Failure(OUTAGE, message, status, etype)
    return Failure(ROLE if status == 408 else AMBIGUOUS, message, status, etype)


# Seconds in an OpenAI reset duration (``1s``, ``6m0s``, ``20ms``, ``1h2m3.5s``), or
# None when the text is not exactly one.
def _duration(raw: str) -> float | None:
    import re

    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", raw or "")
    if not parts or "".join(n + u for n, u in parts) != (raw or "").strip():
        return None
    scale = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
    return sum(float(n) * scale[u] for n, u in parts)


# When the provider says a limit resets, from its response headers, as a Unix time.
# Read in order: ``X-RateLimit-Reset`` (Kimi Platform, a Unix time); ``Retry-After``
# (seconds or an HTTP date); then, for a limit whose remaining count is 0, OpenAI's
# ``x-ratelimit-reset-requests`` and ``-tokens`` durations and Anthropic's
# ``anthropic-ratelimit-*-reset`` times, the latest of them.
# Returns: The time, or None when the headers say nothing usable.
def reset_from_headers(headers, now: float | None = None) -> float | None:
    if headers is None:
        return None
    import time
    from datetime import datetime
    from email.utils import parsedate_to_datetime

    now = time.time() if now is None else now

    # A header value by name or lower-case name, stripped ("" when absent).
    def get(name: str) -> str:
        return str(headers.get(name) or headers.get(name.lower()) or "").strip()

    raw = get("X-RateLimit-Reset")
    try:
        value = float(raw)
        if value > 1_000_000_000:
            return value
    except ValueError:
        pass
    raw = get("Retry-After")
    if raw:
        try:
            return now + max(0.0, float(raw))
        except ValueError:
            try:
                return parsedate_to_datetime(raw).timestamp()
            except (TypeError, ValueError):
                pass
    found: list[float] = []
    for kind in ("requests", "tokens"):
        if get(f"x-ratelimit-remaining-{kind}") == "0":
            d = _duration(get(f"x-ratelimit-reset-{kind}"))
            if d is not None:
                found.append(now + d)
    for kind in ("requests", "tokens", "input-tokens", "output-tokens"):
        if get(f"anthropic-ratelimit-{kind}-remaining") == "0":
            try:
                found.append(datetime.fromisoformat(
                    get(f"anthropic-ratelimit-{kind}-reset")).timestamp())
            except ValueError:
                pass
    return max(found) if found else None
