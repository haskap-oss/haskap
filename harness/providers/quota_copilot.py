# harness/providers/quota_copilot.py
# Purpose: GitHub Copilot's plan and usage (premium requests or AI credits) for the shared quota
#   snapshot, as the GitHub Copilot CLI reports them.
# Used by: harness.providers.quota (``_reader`` for route copilot).
# Read through Haskap's own GitHub Copilot CLI, signed in there with GitHub's device flow: its
# SDK server's ``account.getQuota`` (each quota as the client reports it: entitlement, used,
# remaining share, overage, reset date) and the account's plan (``copilot_plan``,
# ``access_type_sku``), shown as GitHub names them. No model request.

from __future__ import annotations

import time
from pathlib import Path

from harness.platform import native
from harness.providers.quota import QuotaError
from harness.runtime.language import kept
from harness.ui.words import saying

ENDPOINTS = (("account.getQuota and account.getCurrentAuth on Haskap's own GitHub Copilot CLI "
              "(its SDK server, `copilot --headless --stdio`); the CLI asks GitHub for the "
              "signed-in account"),)
# (Its text kept as its English with its saying, language.kept: the card says it in the
# person's language, quota.page_view.)
LIMITATION = {
    "text": kept(saying("GitHub reports Copilot's usage for the whole account: your other "
                        "Copilot apps (an editor, github.com) use the same premium requests or "
                        "AI credits.")),
    "url": "https://github.com/settings/billing",
}
# A reading of the account this recent is not read again.
FRESH_S = 30.0


# Reads the signed-in account's plan and usage into the shared snapshot shape.
# Returns: ``tier`` (the plan as reported, or None), ``windows`` (one per quota with a limit:
#   used and remaining share, reset, ``over_limit``), ``balances`` (unlimited quotas and
#   overage, as reported), ``settings`` (paid usage past the plan, as reported), ``via``,
#   ``notes``.
# Errors: QuotaError("no_reading") without a sign-in; QuotaError("failed") when the CLI cannot
#   be read.
def read(*, cwd: Path | None = None, timeout: float = 45.0) -> dict:
    from harness.subscription import copilot_cli, copilot_signin

    if copilot_signin.account() is None:
        raise QuotaError("no_reading", saying("Sign in to GitHub Copilot first."))
    try:
        # (A reading the sign-in or a refresh made in the last half minute is used as it is.)
        if time.time() - float((copilot_signin.account() or {}).get("read_at") or 0) > FRESH_S:
            copilot_signin.refresh()
    except (copilot_cli.Unavailable, copilot_cli.RpcError) as exc:
        raise QuotaError("failed", saying("The GitHub Copilot CLI could not be read: {error}",
                                          error=str(exc)[:200])) from None
    rec = copilot_signin.account() or {}
    if rec.get("state") == "expired":
        raise QuotaError("expired", saying("The GitHub Copilot sign-in has ended; sign in again."))
    return native.part("quota").copilot_reading(rec, str(copilot_signin.plan_name(rec) or ""),
                                                 copilot_signin.SETTINGS_URL)
