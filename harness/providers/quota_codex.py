# harness/providers/quota_codex.py
# Purpose: The ChatGPT plan's tier (from a renewed Sign in with ChatGPT token) for the shared quota snapshot; no usage read.
# Used by: harness.providers.quota (``_reader`` for route chatgpt).
# What OpenAI documents for an app that uses Sign in with ChatGPT
# (developers.openai.com/siwc, read 2026-10-11): the plan tier is the ID token's
# ``https://api.openai.com/auth`` claim ``chatgpt_plan_type``, verified against
# OpenAI's keys at sign-in and at each renewal (``openai_signin``); renewal is a
# token request to OpenAI's sign-in service, never a model request. OpenAI
# documents no usage read for these tokens and asks apps to link to ChatGPT
# Settings, Usage. Codex reports the windows (and the plan, ``planType``) with an answer
# when OpenAI sends them (``account/rateLimits/updated``); Haskap keeps those
# (``usage_windows``, ``broker``). Seen live (2026-11-19, the owner's sign-in): OpenAI sent
# neither, and the renewed ID token named no plan, so the plan is the one a person chooses.
# Not used on purpose: the pinned Codex 0.160.0's ``account/rateLimits/read``
# needs a ChatGPT login inside Codex (observed: "codex account authentication
# required to read rate limits"), and the only way to give it one from these
# tokens is ``chatgptAuthTokens``, which Codex marks "[UNSTABLE] FOR OPENAI
# INTERNAL USE ONLY - DO NOT USE" and which sends the token to ChatGPT's
# backend-api, where the Sign in with ChatGPT docs say not to point it.

from __future__ import annotations

from pathlib import Path

from harness.providers.quota import QuotaError

ENDPOINTS = (
    ("POST https://auth.openai.com/api/accounts/oauth/token (renew the Sign in with ChatGPT "
     "session; the renewed, verified ID token names the plan); no usage endpoint exists for "
     "these tokens, so windows are only those Codex reported with Haskap's last request"),
)
LIMITATION = {
    "text": ("OpenAI offers no usage reading for apps that use Sign in with ChatGPT. Codex shows "
             "the windows only when OpenAI sends them with an answer; ChatGPT shows them in "
             "Settings, Usage."),
    "url": "https://chatgpt.com/settings/usage",
}


# Renews the sign-in and reports the plan tier the renewed record names.
# Inputs: ``cwd`` and ``timeout`` are accepted for the reader interface and unused.
# Returns: A quota snapshot dict: ``tier`` ({name, raw}, or None without a plan),
#   empty ``windows``, ``balances`` and ``settings``, and ``via``.
# Errors: QuotaError("expired") or QuotaError("unreachable"), mapped from
#   openai_signin.AuthExpired and AuthUnavailable.
# Side effects: A token request to OpenAI's sign-in service (no model request);
#   the stored sign-in is updated through openai_signin.
def read(*, cwd: Path | None = None, timeout: float = 45.0) -> dict:
    from harness.subscription import openai_signin, store

    try:
        openai_signin.force_refresh()
    except openai_signin.AuthExpired as exc:
        raise QuotaError("expired", str(exc)) from None
    except openai_signin.AuthUnavailable as exc:
        raise QuotaError("unreachable", str(exc)) from None
    plan = str(store.public("openai").get("plan") or "")
    return {"tier": {"name": plan, "raw": plan} if plan else None, "windows": [],
            "balances": [], "settings": [],
            "via": "OpenAI sign-in renewal (plan); usage windows only as Codex reported them"}
