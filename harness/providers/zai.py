# harness/providers/zai.py
# Purpose: What Z.ai documents for the two GLM routes: endpoints, models, business error codes and how a refusal is classified.
# Used by: harness.runtime.proxy (``finish_failure``), harness.subscription.claude_runtime and harness.ui.story
#   (``error_of``, ``status_of``, ``classify``, ``CODES``), harness.providers.limits (``classify``),
#   harness.providers.connections (``WEB_SEARCH_*``).
# Sources, read 2026-10-08 (provider rules are in docs/providers-policy.md):
# docs.z.ai /devpack/usage-policy, /devpack/tool/others, /devpack/tool/claude,
# /devpack/faq, /devpack/overview, /guides/overview/quick-start, /guides/llm/glm-5.3,
# /guides/capabilities/{streaming,function-calling,thinking-mode},
# /api-reference/api-code and /api-reference/llm/chat-completion. Two connections,
# two endpoints, two bills: the GLM Coding Plan (subscription quota) is Claude Code
# against ``https://api.z.ai/api/anthropic``, the endpoint Z.ai documents for Claude
# Code ("Incorrect endpoint configuration will result in inability to use GLM Coding
# Plan subscription quota"); the GLM API (pay-as-you-go, ``/api/paas/v4``) is billed
# to the account balance and is not a connection Haskap offers
# (``providers.GLM_API_UNSUPPORTED``; its entries stay for runs that used it). Z.ai's
# quick start says plan keys and standard API keys "are now managed separately"
# (``zai-devpack`` in harness/catalog/models.yaml), so Haskap keeps one key per
# connection and sends each only to its own endpoint. A leaf module: no harness
# imports beyond the failure kinds.

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime

from harness.subscription.classify import (
    AMBIGUOUS,
    AUTH,
    EXHAUSTED,
    LIMITED,
    OUTAGE,
    REFUSED,
    ROLE,
    UNSUPPORTED,
    Failure,
)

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
WEB_SEARCH_URL = API_BASE + "/web_search"
WEB_SEARCH_PRICE_USD = 0.01
WEB_SEARCH_ENGINE = "search-prime"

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
CODES: dict[str, tuple[str | None, str, str]] = {
    "1000": (AUTH, "zai_auth_failed", "Z.ai rejected the API key"),
    "1001": (AUTH, "zai_auth_missing", "Z.ai received no credential"),
    "1003": (AUTH, "zai_auth_expired", "Z.ai says the token expired"),
    "1005": (REFUSED, "zai_two_factor", "Z.ai asks for a second verification step"),
    "1220": (REFUSED, "zai_no_permission", "the account may not use this API"),
    "1113": (None, "zai_no_balance", "no balance or resource package"),
    "1309": (AUTH, "zai_plan_expired", "the GLM Coding Plan package has expired"),
    "1314": (AUTH, "zai_enterprise_expired", "the enterprise package has expired"),
    "1315": (REFUSED, "zai_key_scope", "this key is limited to enterprise coding scenarios"),
    "1302": (LIMITED, "zai_rate_limit", "Z.ai rate limit"),
    "1305": (OUTAGE, "zai_overloaded", "Z.ai says its service is overloaded"),
    "1313": (REFUSED, "zai_fair_usage", "the account's usage pattern breaks the Fair Usage Policy"),
    "1308": (EXHAUSTED, "zai_usage_limit", "a usage limit was reached"),
    "1310": (EXHAUSTED, "zai_weekly_limit", "the weekly or monthly limit is used up"),
    "1316": (EXHAUSTED, "zai_5h_limit", "the 5-hour limit is used up"),
    "1317": (EXHAUSTED, "zai_7d_limit", "the 7-day limit is used up"),
    "1318": (EXHAUSTED, "zai_5h_limit", "the 5-hour limit is used up"),
    "1319": (EXHAUSTED, "zai_7d_limit", "the 7-day limit is used up"),
    "1320": (EXHAUSTED, "zai_5h_limit", "the 5-hour limit is used up"),
    "1321": (EXHAUSTED, "zai_7d_limit", "the 7-day limit is used up"),
    "1211": (UNSUPPORTED, "zai_unknown_model", "Z.ai does not know this model code"),
    "1212": (UNSUPPORTED, "zai_call_method", "the model does not support this call method"),
    "1221": (UNSUPPORTED, "zai_api_offline", "the API has been taken offline"),
    "1222": (UNSUPPORTED, "zai_api_missing", "the API does not exist"),
    "1311": (UNSUPPORTED, "zai_plan_model", "the current plan does not include this model"),
    "1301": (REFUSED, "zai_content_filter", "Z.ai's content filter flagged the input or output"),
    "1261": (ROLE, "zai_prompt_too_long", "the prompt is too long for the model"),
    "1210": (REFUSED, "zai_bad_parameter", "an API parameter is invalid"),
    "1213": (REFUSED, "zai_missing_parameter", "a required parameter was not received"),
    "1214": (REFUSED, "zai_invalid_parameter", "a parameter value is invalid"),
    "1215": (REFUSED, "zai_parameter_conflict", "two parameters cannot be set together"),
    "1200": (OUTAGE, "zai_server_error", "Z.ai's API call failed on its side"),
    "1230": (OUTAGE, "zai_process_error", "Z.ai's call processing failed"),
    "1234": (OUTAGE, "zai_network_error", "Z.ai reported a transient network error"),
}
# The ones that mean a usage cap of the Coding Plan, which resets on a clock
# Z.ai gives in the refusal.
LIMIT_CODES = frozenset(c for c, (k, _, _) in CODES.items() if k == EXHAUSTED)

# How a streamed answer ends abnormally: ``finish_reason`` values the Chat
# Completions reference lists beside stop, tool_calls and length. A client
# library may read any of them as a normal stop, so the egress proxy ends such
# a stream with an error instead (harness.runtime.proxy).
ABNORMAL_FINISH = {
    "network_error": (OUTAGE, "zai_stream_network_error",
                      "Z.ai ended the stream with a network error before the answer was complete"),
    "model_context_window_exceeded": (ROLE, "zai_context_exceeded",
                                      "the model's context window was exceeded"),
    "sensitive": (REFUSED, "zai_content_filter",
                  "Z.ai's content filter ended the answer"),
}

_JSON_BODY = re.compile(r"\{.*\}", re.DOTALL)
_CODE = re.compile(r'"code"\s*:\s*"?(\d{4})"?')
_STATUS = re.compile(r"\b(?:API Error|HTTP|status)[: ]+(\d{3})\b", re.IGNORECASE)
_ISO = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s*(Z|[+-]\d{2}:?\d{2})")


# ``(business code, message)`` from an error body: a decoded JSON object, or text
# carrying one, as Claude Code prints a refusal (``API Error: 429 {"error": ...}``).
# Without parsable JSON the code is taken from a ``"code": NNNN`` in the text and the
# message is the first 400 characters. Nothing is inferred from wording.
# Returns: ("", "") when no code or message is found.
def error_of(body) -> tuple[str, str]:
    doc = body
    if isinstance(body, str | bytes):
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        doc = None
        m = _JSON_BODY.search(text)
        if m:
            try:
                doc = json.loads(m.group(0))
            except ValueError:
                doc = None
        if doc is None:
            c = _CODE.search(text)
            return (c.group(1) if c else ""), text[:400]
    if isinstance(doc, dict):
        err = doc.get("error")
        if isinstance(err, dict):
            return str(err.get("code") or ""), str(err.get("message") or "")
        if isinstance(err, str):
            return "", err
        if "code" in doc:
            return str(doc.get("code") or ""), str(doc.get("message") or doc.get("msg") or "")
    return "", ""


# The HTTP status Claude Code printed with a refusal, or None.
def status_of(text: str) -> int | None:
    m = _STATUS.search(text or "")
    return int(m.group(1)) if m else None


# The reset time a limit refusal states, as a Unix time, only when unambiguous: an
# RFC 3339 time with its offset, or a Unix timestamp after "reset at". Z.ai documents
# the text but not the time's format or zone, so a time without an offset is not
# guessed at.
# Returns: The time, or None when absent, invalid or not in the future.
def reset_in(message: str, now: float | None = None) -> float | None:
    now = time.time() if now is None else now
    m = _ISO.search(message or "")
    if m:
        stamp, zone = m.groups()
        zone = "+00:00" if zone == "Z" else (zone if ":" in zone else zone[:3] + ":" + zone[3:])
        try:
            at = datetime.fromisoformat(stamp.replace(" ", "T") + zone).astimezone(UTC).timestamp()
        except ValueError:
            return None
        return at if at > now else None
    m2 = re.search(r"reset at\s+(\d{10}|\d{13})\b", message or "")
    if m2:
        v = float(m2.group(1))
        v = v / 1000 if v > 1e11 else v
        return v if v > now else None
    return None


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
    if status is not None and status < 400:
        return None
    code, message = error_of(body)
    detail = message or (f"HTTP {status}" if status else "the request failed")
    if code in CODES:
        kind, recorded, _ = CODES[code]
        if code == "1113":
            kind = EXHAUSTED
            recorded = "zai_no_balance_api" if route == "glm" else "zai_no_balance_plan"
        reset = reset_in(message, now) if kind == EXHAUSTED else None
        if kind == LIMITED and retry_after:
            reset = retry_after
        if kind == EXHAUSTED and route == "glm" and code in LIMIT_CODES:
            # A usage window is the Coding Plan's; on the API the same code
            # is not a subscription limit and nothing may fall back from it.
            kind = REFUSED
        return Failure(kind, detail, status or 429, recorded, reset)
    if status == 401:
        return Failure(AUTH, detail, 401, "zai_401")
    if status == 429:
        return Failure("rate_limit_unknown", detail, 429, "zai_429_unknown", retry_after)
    if status is not None and status >= 500:
        return Failure(OUTAGE, detail, status, "zai_5xx")
    if status in (400, 403, 404, 413, 422):
        return Failure(UNSUPPORTED if status == 404 else REFUSED, detail, status,
                       f"zai_{status}")
    if status is None:
        return Failure(AMBIGUOUS, detail, None, "zai_unknown")
    return Failure(AMBIGUOUS, detail, status, "zai_unknown")


# The failure a streamed answer's abnormal ``finish_reason`` is, or None for a
# normal one.
def finish_failure(finish_reason: str) -> Failure | None:
    hit = ABNORMAL_FINISH.get(finish_reason or "")
    if hit is None:
        return None
    kind, code, text = hit
    return Failure(kind, text, None, code)
