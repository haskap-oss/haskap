# harness/providers/quota_kimi.py
# Purpose: Kimi Code's usage windows, Extra Usage wallet and membership tier for the shared quota snapshot.
# Used by: harness.providers.quota (``_reader`` for route kimi-code).
# Read through Haskap's own Kimi Code CLI server for the account signed in there
# with Continue with Kimi: ``GET /api/v1/oauth/usage`` (each window as a used
# share, and the Extra Usage wallet) as ``kimi_usage`` parses it, and the
# membership tier the CLI reports (``kimi_signin.refresh_level``,
# ``userLevelName``). No model request. A membership key has no documented usage
# or tier read.

from __future__ import annotations

from pathlib import Path

from harness.platform import native
from harness.providers.quota import QuotaError
from harness.runtime.language import kept
from harness.ui.words import saying

ENDPOINTS = (
    ("GET /api/v1/oauth/usage?provider=managed:kimi-code on Haskap's own Kimi Code CLI server "
     "(127.0.0.1); the CLI asks Kimi for the signed-in account's usage"),
    ("GET /api/v1/oauth/userinfo?provider=managed:kimi-code on the same server (membership "
     "tier, userLevelName)"),
)
# (Its text kept as its English with its saying, language.kept: the card says it in the
# person's language, quota.page_view.)
LIMITATION = {
    "text": kept(saying("Kimi reports usage only for its own sign-in (Continue with Kimi); a "
                        "membership key has no documented usage reading.")),
    "url": "https://www.kimi.ai/membership/subscription?tab=quota",
}


# Reads the signed-in account's usage and tier into the shared snapshot shape.
# Inputs: ``cwd`` selects the region for the settings link (kimi_usage.settings_links);
#   ``timeout`` is unused.
# Returns: A snapshot dict: ``tier`` (or None), ``windows`` (a share above 1 is
#   shown as 100 % used, 0 left, ``over_limit`` true), ``balances`` (the Extra Usage
#   wallet when reported), ``settings`` (Extra Usage, state unread), ``via``, ``notes``.
# Errors: QuotaError("no_reading") without a Kimi sign-in; QuotaError with the
#   UsageError's code when the usage read fails (through kimi_usage.refresh). A
#   failed tier refresh falls back to the stored level and does not raise.
# Side effects: Requests to the local Kimi Code CLI server, which asks Kimi;
#   kimi_usage keeps the reading.
def read(*, cwd: Path | None = None, timeout: float = 45.0) -> dict:
    from harness.providers import kimi_usage as ku
    from harness.subscription import kimi_signin

    if kimi_signin.account() is None:
        raise QuotaError("no_reading", LIMITATION["text"])
    try:
        ku.refresh()
    except ku.UsageError as exc:
        raise QuotaError(exc.code, getattr(exc, "say", None) or str(exc)) from None
    level = ""
    try:
        level = kimi_signin.refresh_level()
    except Exception:  # noqa: BLE001 - the windows stand without the tier
        level = str((kimi_signin.account() or {}).get("level") or "")
    return native.part("quota").kimi_reading(
        ku.usage_view(), str(level or ""), ku.settings_links(cwd).get("settings_url") or LIMITATION["url"])
