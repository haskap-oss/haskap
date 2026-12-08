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
    u = ku.usage_view()
    windows = []
    for w in u.get("windows") or []:
        # A share above 1 (passed on by the CLI) is a window used past its
        # limit: shown as 100 % used, none left, and said (``over_limit``).
        over = float(w["used_ratio"]) > 1
        used = min(100.0, round(float(w["used_ratio"]) * 100, 1))
        windows.append({"id": w["id"], "name": w["name"], "used_percent": used,
                        "remaining_percent": 0.0 if over else round(100 - used, 1),
                        "over_limit": over,
                        "resets_at": ku._epoch(w["resets_at"]) if w.get("resets_at") else None})
    balances = []
    wallet = u.get("wallet")
    if isinstance(wallet, dict):
        cur = wallet.get("currency") or ""
        balances.append({"id": "extra_usage_wallet", "kind": "wallet",
                         "name": "Extra Usage wallet",
                         "balance_cents": wallet.get("balance_cents"),
                         "total_cents": wallet.get("total_cents"),
                         "monthly_used_cents": wallet.get("monthly_used_cents"),
                         "monthly_cap_cents": (wallet.get("monthly_charge_limit_cents")
                                               if wallet.get("monthly_charge_limit_enabled")
                                               else None),
                         "monthly_cap_enabled": wallet.get("monthly_charge_limit_enabled"),
                         "currency": cur})
    links = ku.settings_links(cwd)
    return {"tier": {"name": level, "raw": level} if level else None,
            "windows": windows, "balances": balances,
            "settings": [{"id": "extra_usage", "name": "Extra Usage", "state": None,
                          "verified": False, "url": links.get("settings_url") or LIMITATION["url"],
                          "note": "Kimi documents no way to read this setting."}],
            "via": "Kimi Code CLI server: GET /api/v1/oauth/usage",
            "notes": ([f"Not reported: {', '.join(u.get('missing') or [])}."]
                      if u.get("missing") else [])}
