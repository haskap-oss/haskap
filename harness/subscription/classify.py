# harness/subscription/classify.py
# Purpose: Classifies a failed plan turn (or API error) into Haskap's failure kinds, from structured signals first.
# Used by: harness.subscription (plan_role, broker, continuation, policy, claude_runtime, kimi_runtime,
#   token_enforcement), harness.providers (accounts, api_limits, limits, route_policy, zai), harness.agents
#   (chain, sdk_stages, spec), harness.runtime (proxy, provider_keys), harness.research (evidence_gate,
#   helper_search), harness.ui.story, scripts.plan_check, scripts.plan_probe.
# What a failed plan turn was, and what may follow it. Decided from structured
# signals: the runtime's ``codexErrorInfo`` and its HTTP status, the provider's JSON
# error code where the runtime passes the body through, and the rate-limit snapshot
# the provider reported. Message text is read only where no code was passed, for a
# documented code named in it or the two known limit wordings (``_LIMIT_WORDS``);
# otherwise it is only shown. What the signals cannot tell is recorded as unknown.
# Whether the agent's chain moves to its next entry is ``harness.agents.chain.cause_of``;
# what the call otherwise ends on is ``plan_role.outcome_for``:
#   kind                  retried  moves along the chain           otherwise
#   allowance_exhausted   no       yes                             pause
#   rate_limited          backoff  yes, after its retries          pause
#   rate_limit_unknown    backoff  yes, after its retries          pause
#   auth_expired          no       yes                             pause: sign in
#   model_unsupported     no       yes                             the role fails
#   permission_refused    no       if it is about the account      the role fails
#   provider_outage       backoff  yes, after its retries          pause
#   connection_ambiguous  backoff  never                           pause
#   role_failed           no       never                           the role fails
#   request_bound         no       never                           pause: Resume
# ``request_bound`` is the agent using every model request its call is allowed
# without finishing (Claude Code's ``error_max_turns``, the interrupt Codex is given at
# the bound, the Kimi Code CLI's step limit, the SDK's ``MaxIterationsReached``):
# nothing about the connection, so no other chain entry is asked and the run pauses
# with its work saved. ``connection_ambiguous`` also covers a provider that went
# silent past the idle bound (``idle_bound``, code ``haskapStreamIdle``).
# ``allowance_exhausted`` is only what the provider confirmed: ``usageLimitExceeded``,
# OpenAI's ``subscription_sharing_usage_limit_exceeded`` (possibly the allowance for
# apps rather than the whole ChatGPT plan, labelled so), a reported window at 100%, or
# a reached limit in the snapshot. Codex reports a Responses API 429 as
# ``responseTooManyFailedAttempts`` with the status only, so whether it was the
# allowance is lost: that is ``rate_limit_unknown``, retried with ``BACKOFF_SECONDS``
# (Haskap assumes a refused request uses no allowance) and never recorded as a used-up
# allowance. A reset time is only ever the provider's.

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

EXHAUSTED = "allowance_exhausted"
LIMITED = "rate_limited"
RATE_UNKNOWN = "rate_limit_unknown"
AUTH = "auth_expired"
UNSUPPORTED = "model_unsupported"
REFUSED = "permission_refused"
OUTAGE = "provider_outage"
AMBIGUOUS = "connection_ambiguous"
ROLE = "role_failed"
BOUND = "request_bound"

# The codes a provider gives when its model declined the request under its own safety rules
# (Codex's for OpenAI's cyber and misalignment policies; OpenAI's content policy): REFUSED here,
# and a step moved to another model family by harness.host.refusals.
SAFETY_CODES = frozenset({"cyberPolicy", "misalignmentPolicyViolation",
                          "content_policy_violation"})
TRANSIENT = frozenset({LIMITED, RATE_UNKNOWN, OUTAGE, AMBIGUOUS})
PAUSES = frozenset({EXHAUSTED, LIMITED, RATE_UNKNOWN, OUTAGE, AMBIGUOUS, AUTH})
BACKOFF_SECONDS = (60, 180)
SHARING_LIMIT = "subscription_sharing_usage_limit_exceeded"

# What a failure code is called, for the codes whose kind alone would mislead:
# Haskap's own stop codes, and the API providers' balance, key, plan and rate codes
# (Z.ai's from harness.providers.zai, the others from harness.providers.limits).
CODE_LABELS = {
    "haskapStreamIdle": "The provider stopped responding",
    # A stop at a token limit (harness.subscription.token_enforcement; its
    # codes), not at the agent's requests: harness.ui.token_pause says the same.
    "haskapContextLimit": "A request is too large for its model",
    "haskapRunInputLimit": "The task's token usage limit is reached",
    "zai_auth_failed": "Z.ai rejected the API key",
    "zai_auth_missing": "Z.ai received no API key",
    "zai_auth_expired": "Z.ai says the key expired",
    "zai_401": "Z.ai rejected the API key",
    "zai_no_balance_api": "GLM API balance used up",
    "zai_no_balance_plan": "GLM Coding Plan has no active package or balance",
    "zai_plan_expired": "GLM Coding Plan package expired",
    "zai_enterprise_expired": "Enterprise package expired",
    "zai_usage_limit": "GLM Coding Plan usage limit reached",
    "zai_weekly_limit": "GLM Coding Plan weekly or monthly limit reached",
    "zai_5h_limit": "GLM Coding Plan 5-hour limit reached",
    "zai_7d_limit": "GLM Coding Plan 7-day limit reached",
    "zai_rate_limit": "Z.ai rate limit",
    "zai_overloaded": "Z.ai service overloaded",
    "zai_stream_network_error": "Z.ai stream interrupted",
    "zai_fair_usage": "Z.ai Fair Usage Policy restriction",
    "zai_plan_model": "Model not included in this plan",
    "zai_unknown_model": "Model not available",
    "openai_insufficient_quota": "OpenAI balance used up",
    "openai_spend_limit": "OpenAI spend limit reached",
    "openai_model_not_found": "OpenAI does not offer this model to this key",
    "openai_invalid_key": "OpenAI rejected the API key",
    "openai_organization": "OpenAI refused the organization",
    "openai_project_mismatch": "OpenAI project does not match the key",
    "openai_ip_not_allowed": "OpenAI does not allow this computer's IP address",
    "openai_unsupported_region": "OpenAI is not available from this country or region",
    "openai_verification_required": "OpenAI organization verification needed",
    "openai_rate_limit": "OpenAI rate limit",
    "anthropic_credit_balance": "Anthropic credit balance used up",
    "anthropic_usage_limit": "Anthropic spend limit reached",
    "anthropic_spend_cap": "Anthropic monthly spend cap reached",
    "anthropic_model_not_found": "Anthropic does not offer this model to this key",
    "anthropic_permission": "Anthropic denied this key access",
    "anthropic_invalid_key": "Anthropic rejected the API key",
    "anthropic_workspace_required": "Anthropic needs a Workspace ID for this key",
    "anthropic_workspace_invalid": "Anthropic Workspace ID not valid",
    "anthropic_workspace_not_found": "Anthropic Workspace not found for this key",
    "anthropic_rate_limit": "Anthropic rate limit",
    "anthropic_overloaded": "Anthropic API overloaded",
    "invalid_authentication_error": "Kimi Platform rejected the API key",
    "incorrect_api_key_error": "Kimi Platform rejected the API key",
    "exceeded_current_quota_error": "Kimi Platform balance used up",
    "rate_limit_reached_error": "Kimi Platform rate limit",
    "resource_not_found_error": "Kimi Platform does not offer this model to this key",
    "permission_denied_error": "Kimi Platform denied this key access",
    "kimi_invalid_authentication": "Kimi Code rejected the key",
    "kimi_code_model": "Kimi Code does not offer this model",
    # A connection the person turned off or disconnected (harness.agents.chain: the
    # "permitted" check, TURNED_OFF, DISCONNECTED): said as that, never as a sign-in.
    "permitted": "Turned off in Model providers",
    "haskap_turned_off": "Turned off in Model providers",
    "haskap_disconnected": "Disconnected in Model providers",
}

# What to do about an API connection's failure, where the provider says
# enough to tell (``EXPLAINED``); Haskap configures the key, its region and
# identifiers, and the rest is done at the provider.
_REGION_HINT = ("If the key is right, check the region chosen with it: keys from the "
                "international and China platforms are separate and work only on their own.")

LABELS = {
    EXHAUSTED: "Plan usage limit reached",
    LIMITED: "Requests temporarily rate-limited",
    RATE_UNKNOWN: "Rate limit of unknown kind",
    AUTH: "Sign-in expired",
    UNSUPPORTED: "Model or capability not available on this plan",
    REFUSED: "The provider refused this request",
    OUTAGE: "The provider's service is failing",
    AMBIGUOUS: "Connection to the provider interrupted",
    ROLE: "The role could not finish",
    BOUND: "The agent used all the requests it was allowed",
}
EXPLAINED = {
    "haskapStreamIdle": (
        "Haskap received nothing from the provider for the time it allows a turn to stay "
        "silent (no streamed text, reasoning, item or tool call), so it ended the turn as a "
        "dropped connection: the tool calls that finished are kept and the agent goes on in its "
        "own session when the run continues. This is not a usage limit."),
    BOUND: "The agent used every model request one call may make without giving its answer. "
           "Nothing is wrong with the connection, so no backup is asked; the run is paused with "
           "its work saved and can be resumed, with a higher bound if you raise it.",
    RATE_UNKNOWN: "The provider answered 429; the runtime did not pass on whether that was the "
                  "plan's usage limit or a short rate limit.",
    SHARING_LIMIT: "OpenAI reported the usage limit for plan sharing, which can be the allowance "
                   "for apps rather than your whole ChatGPT plan.",
    "zai_no_balance_plan": (
        "Your GLM Coding Plan has no active package or balance for this region (Z.ai said: "
        "Insufficient balance or no resource package). Check the plan on z.ai or choose the "
        "other region, and that the key is a Personal Coding Plan key with an active package "
        "at z.ai/manage-apikey/apikey-list, not a Standard key. The key "
        "itself was accepted; Haskap treats this as a usage limit and moves the work to the "
        "agent's backup."),
    "zai_no_balance_api": (
        "The GLM API bills the account balance. Add balance (or a resource package) in the Z.ai "
        "console, then resume. The Coding Plan's quota does not pay for the GLM API."),
    "zai_fair_usage": (
        "Z.ai restricted the account's request rate. Haskap does not retry this: restore access "
        "through Z.ai first."),
    "openai_insufficient_quota": (
        "OpenAI answered that the API account has no balance left. Add credit in OpenAI's "
        "billing settings; the ChatGPT plan's allowance does not pay for the API."),
    "anthropic_credit_balance": (
        "Anthropic answered that the API account's credit balance is too low. Add credit in the "
        "Anthropic console; a Claude subscription does not pay for the API."),
    "openai_spend_limit": (
        "OpenAI answered that a spend or usage limit set for the organization or project is "
        "reached. Raise it in OpenAI's limits settings, then use Try again."),
    "openai_invalid_key": "Replace the key on the OpenAI card with one from OpenAI's API keys page.",
    "openai_organization": (
        "OpenAI refused the Organization ID saved with the key. Correct it, or leave it empty "
        "to use the key's default organization, and save the key again."),
    "openai_project_mismatch": (
        "The Project ID saved with the key is not the key's project. Correct it, or leave it "
        "empty (a project key already names its project), and save the key again."),
    "openai_ip_not_allowed": (
        "The OpenAI project allows only some IP addresses. Add this computer's address in "
        "OpenAI's project settings."),
    "openai_unsupported_region": (
        "OpenAI does not serve the API in this computer's country or region. Haskap cannot "
        "change that."),
    "openai_verification_required": (
        "OpenAI asks the organization to complete verification before it may use this model. "
        "Verify it in OpenAI's organization settings; other models keep working."),
    "anthropic_usage_limit": (
        "Anthropic answered that the spend limit you set is reached. Raise it in the Claude "
        "Console's limits, then use Try again."),
    "anthropic_spend_cap": (
        "Anthropic answered that the organization's monthly spend cap for its usage tier is "
        "reached. It does not reset until Anthropic raises the tier or the month ends."),
    "anthropic_invalid_key": "Replace the key on the Anthropic card with one from the Claude Console.",
    "anthropic_workspace_required": (
        "This Anthropic key is not limited to one workspace, so Anthropic needs a Workspace ID "
        "with it. Add the Workspace ID under Advanced on the Anthropic card and save the key "
        "again."),
    "anthropic_workspace_invalid": (
        "The Workspace ID saved with the key is not a valid Anthropic workspace ID. Correct it "
        "and save the key again."),
    "anthropic_workspace_not_found": (
        "Anthropic found no workspace with the saved ID that this key may use. Correct the "
        "Workspace ID, or leave it empty for a key made in a workspace, and save the key "
        "again."),
    "invalid_authentication_error": "Replace the Kimi Platform key. " + _REGION_HINT,
    "incorrect_api_key_error": "Replace the Kimi Platform key. " + _REGION_HINT,
    "exceeded_current_quota_error": (
        "Kimi answered that the account balance is used up or the account is disabled. Recharge "
        "on the Kimi Platform (at least $1 before first use); Kimi Code does not pay for it."),
    "kimi_invalid_authentication": (
        "Kimi Code refused the key: a Kimi Platform key does not work here, nor a key for the "
        "other region. Haskap's own client does not use a Kimi Code membership key: connect "
        "Kimi Code with Continue with Kimi instead."),
    "zai_auth_failed": "Replace the key. " + _REGION_HINT + " (z.ai or bigmodel.cn)",
    "zai_401": "Replace the key. " + _REGION_HINT + " (z.ai or bigmodel.cn)",
    "zai_plan_expired": (
        "Z.ai says the GLM Coding Plan has expired. Renew it in the Z.ai console, then save the "
        "key again (or wait an hour); Haskap does not move the work to the GLM API."),
    "zai_plan_model": (
        "The GLM Coding Plan does not include this model. Choose a model the plan includes; the "
        "GLM API is billed separately."),
}


# One classified failure: its ``kind`` (the table above), the detail shown to people,
# and the provider's status, code and reset time where given; ``idle_seconds`` only
# for ``haskapStreamIdle``.
@dataclass(frozen=True)
class Failure:
    kind: str
    detail: str
    http_status: int | None = None
    code: str = ""
    reset_at: float | None = None
    # The idle bound that ended the turn, in seconds (``idle_bound``): only
    # for ``haskapStreamIdle``.
    idle_seconds: float | None = None

    # The failure's name for people: its code's label, else its kind's.
    @property
    def label(self) -> str:
        if self.code == SHARING_LIMIT:
            return "Usage limit for apps on this plan reached"
        return CODE_LABELS.get(self.code) or LABELS[self.kind]

    # Whether the kind is retried with backoff (``TRANSIENT``).
    @property
    def transient(self) -> bool:
        return self.kind in TRANSIENT

    # Whether the provider itself said what this was (not RATE_UNKNOWN or AMBIGUOUS).
    @property
    def confirmed(self) -> bool:
        return self.kind != RATE_UNKNOWN and self.kind != AMBIGUOUS

    # The failure as records and pages keep it (detail cut to 400 characters), with its
    # label, explanation and ``confirmed``.
    def view(self) -> dict:
        out = {"kind": self.kind, "label": self.label, "detail": self.detail[:400],
               "explained": EXPLAINED.get(self.code) or EXPLAINED.get(self.kind, ""),
               "confirmed": self.confirmed, "http_status": self.http_status,
               "code": self.code, "reset_at": self.reset_at}
        if self.idle_seconds is not None:
            out["idle_seconds"] = self.idle_seconds
        return out

    # A failure from its ``view``; a missing kind is AMBIGUOUS.
    @classmethod
    def from_view(cls, v: dict | None) -> Failure:
        v = v or {}
        return cls(v.get("kind") or AMBIGUOUS, v.get("detail") or "", v.get("http_status"),
                   v.get("code") or "", v.get("reset_at"), v.get("idle_seconds"))


# A turn Haskap ended at the idle bound: an AMBIGUOUS failure with code
# ``haskapStreamIdle`` and the bound that fired (from ``error["haskapIdle"]``).
def idle_failure(error: dict) -> Failure:
    fired = error.get("haskapIdle") or {}
    seconds = fired.get("bound_seconds")
    return Failure(AMBIGUOUS, str(error.get("message") or "the provider stopped responding"),
                   None, "haskapStreamIdle", None,
                   float(seconds) if isinstance(seconds, int | float) else None)


# The turn error's ``codexErrorInfo`` name and the HTTP status it carries (None
# when absent).
def _info(error: dict) -> tuple[str, int | None]:
    info = error.get("codexErrorInfo")
    if isinstance(info, str):
        return info, None
    if isinstance(info, dict) and info:
        name, body = next(iter(info.items()))
        status = (body or {}).get("httpStatusCode") if isinstance(body, dict) else None
        return name, int(status) if status is not None else None
    return "", None


# When the plan's exhausted windows reset, from the provider's snapshot: the latest
# future ``resetsAt`` among the ``primary`` and ``secondary`` windows at 100%, or None.
def exhausted_reset(rate_limits: dict, now: float | None = None) -> float | None:
    now = now or time.time()
    resets = []
    for key in ("primary", "secondary"):
        w = (rate_limits or {}).get(key) or {}
        if float(w.get("usedPercent") or 0) >= 100 and w.get("resetsAt"):
            resets.append(float(w["resetsAt"]))
    later = [r for r in resets if r > now]
    return max(later) if later else None


SIWC_CODES = {
    SHARING_LIMIT: EXHAUSTED,
    "subscription_sharing_usage_unavailable": OUTAGE,
    "subscription_sharing_user_unavailable": OUTAGE,
    "subscription_sharing_user_not_eligible": REFUSED,
    "subscription_sharing_invalid_user": AUTH,
    "subscription_sharing_unsupported_capability": UNSUPPORTED,
}


# ``error.code`` from a JSON error body the runtime passed on verbatim, or "".
def _body_code(detail: str) -> str:
    try:
        body = json.loads(detail)
    except ValueError:
        return ""
    err = body.get("error") if isinstance(body, dict) else None
    return str(err.get("code") or "") if isinstance(err, dict) else ""


# What the provider said in words where the runtime passed on no code. Codex turns a
# response stream that ends in ``response.failed`` into "stream disconnected before
# completion: <the provider's message>" (codexErrorInfo ``other``). For the ChatGPT
# plan's allowance for apps, OpenAI's message was observed through the pinned Codex
# 0.160.0 as "The ChatGPT user has reached their Subscription Sharing usage limit..."; and
# Codex's own words for a plan at its limit are "You've hit your usage limit. ...",
# where its ``usageLimitExceeded`` did not reach Haskap. A disconnect that says none of
# this stays ambiguous.
_LIMIT_WORDS = (
    (re.compile(r"\breached (?:their|your) Subscription Sharing usage limit\b",
                re.IGNORECASE), SHARING_LIMIT),
    (re.compile(r"\bYou(?:'|\u2019)ve hit your usage limit\b", re.IGNORECASE),
     "usageLimitExceeded"),
)


# A documented Sign in with ChatGPT code named in the error text, else a known limit
# wording's code; "" otherwise.
def _words_code(detail: str) -> str:
    for code in SIWC_CODES:
        # A documented code named in the text itself (also a JSON body after
        # the runtime's own prefix).
        if re.search(r"(?<![A-Za-z0-9_])" + code + r"(?![A-Za-z0-9_])", detail):
            return code
    for words, code in _LIMIT_WORDS:
        if words.search(detail):
            return code
    return ""


# A Codex turn's failure from its ``TurnError`` (``codexErrorInfo``, HTTP status, a
# JSON body passed through, the known wordings) and the rate-limit snapshot.
# Returns: A Failure, in this order: idle bound; Sign in with ChatGPT codes; usage
#   limit (code, a window at 100%, or a reached type) as EXHAUSTED; rate limit;
#   other 429 as RATE_UNKNOWN; 401 AUTH; 403 and policy codes REFUSED; 404
#   UNSUPPORTED; 400 REFUSED; server errors OUTAGE; Haskap's own codes (request
#   bound, search limit, tool boundary, time limit) and session errors; otherwise
#   AMBIGUOUS.
def classify(error: dict, rate_limits: dict | None = None) -> Failure:
    code, status = _info(error or {})
    if code == "haskapStreamIdle":
        return idle_failure(error or {})
    detail = str((error or {}).get("message") or "")
    reset = exhausted_reset(rate_limits or {})
    body = _body_code(detail) or _words_code(detail)
    if body in SIWC_CODES:
        kind = SIWC_CODES[body]
        return Failure(kind, detail, status, body, reset if kind == EXHAUSTED else None)
    reached = (rate_limits or {}).get("rateLimitReachedType") or ""
    if body == "usageLimitExceeded":
        code = body
    if code == "usageLimitExceeded" or reset is not None or reached:
        return Failure(EXHAUSTED, detail, status or 429, code or reached, reset)
    if code == "rateLimitExceeded":
        return Failure(LIMITED, detail, status or 429, code)
    if status == 429:
        return Failure(RATE_UNKNOWN, detail or "429 Too Many Requests", 429, code)
    if code == "unauthorized" or status == 401:
        return Failure(AUTH, detail, status or 401, code)
    if status == 403 or code in SAFETY_CODES:
        return Failure(REFUSED, detail, status, code)
    if status == 404:
        return Failure(UNSUPPORTED, detail, status, code)
    if status == 400:
        return Failure(REFUSED, detail, status, code)
    if code in ("serverOverloaded", "internalServerError", "flexUnavailable") or (
            status is not None and status >= 500):
        return Failure(OUTAGE, detail, status, code)
    if code == "haskapRequestBound":
        return Failure(BOUND, detail, status, code)
    if code == "haskapSearchLimit":
        # Stopped by Haskap at a search past the session's allowance
        # (harness.subscription.search_cap): the role's, never the account's.
        return Failure(ROLE, detail, status, code)
    if code == "haskapToolBoundary":
        # The runtime ran a tool its session was not granted (a web search
        # without the grant): refused, never retried as a transport error.
        return Failure(REFUSED, detail, status, code)
    if code in ("contextWindowExceeded", "sessionBudgetExceeded", "tooManyDenials",
                "sandboxError", "threadRollbackFailed",
                # The turn's own time limit: the role's, as on Claude Code and
                # the Kimi Code CLI (Codex makes no retries it could have been in).
                "haskapTimeout"):
        return Failure(ROLE, detail, status, code)
    return Failure(AMBIGUOUS, detail or "the turn failed without a reason", status, code)
