# harness/providers/kimi_usage.py
# Purpose: Kimi Code usage read through Haskap's Kimi Code CLI server, and the Extra Usage setting Kimi gives no way to read.
# Used by: harness.providers.quota_kimi (``refresh``, ``usage_view``), harness.providers.connections (views,
#   ``settings_links``), harness.providers.accounts (``disconnect``), harness.ui.server.
# What Kimi documents (read 2026-10-07 from its Server API, Membership and Slash
# commands pages under kimi.com/code/docs/en/; not among models.yaml's sources):
# ``GET /api/v1/oauth/usage`` is a route of the Kimi Code CLI's local server, for the
# CLI's own sign-in. Haskap runs that server itself and signs the account in with
# Continue with Kimi (``kimi_server``, ``kimi_signin``); a membership key is not that
# sign-in and has no documented usage reading. Kimi marks the server API
# experimental. The answer is ``{kind: "ok", quota: {usages, extraUsage}}`` or
# ``{kind: "error", message, status?}``; ``usages`` has ``{usedRatio, resetAt?}`` for
# each window the account has (``limit5h``, ``limit7d``, ``monthTotal``,
# ``monthCode``): a share used, never an amount. ``extraUsage`` (nullable) is the
# pay-as-you-go wallet. No field says whether Extra Usage is on
# (``monthlyChargeLimitEnabled`` is the monthly cap) and no operation turns it off.
# Kept apart: usage reported by Kimi (with read time, account and staleness); the
# Extra Usage setting, never verified and never inferred; Haskap's own request count
# (``usage_windows``), which is not quota.

from __future__ import annotations

import threading
import time
from pathlib import Path

from harness.paths import kimi_code_usage_path
from harness.platform import native

_RULES = native.part("kimi_usage")

ROUTE = "kimi-code"
USAGE_PATH = "/api/v1/oauth/usage?provider=managed:kimi-code"
# Where Kimi says the Extra Usage switch and the quota are (the Membership page's
# Subscription tab), for each of Kimi's separately run services (checked
# 2026-10-11): www.kimi.ai is the international one and www.kimi.com the China one
# (Kimi Code CLI kimi-command reference); kimi.moonshot.cn redirects to www.kimi.com.
# Accounts do not cross over: the other service's page shows another account, or none.
SETTINGS_URLS = {"global": "https://www.kimi.ai/membership/subscription?tab=quota",
                 "cn": "https://www.kimi.com/membership/subscription?tab=quota"}
CONSOLE_URLS = {"global": "https://www.kimi.ai/code/console",
                "cn": "https://www.kimi.com/code/console"}
REGION_NAMES = {"global": "International (kimi.ai)", "cn": "China (kimi.com)"}
# A reading older than this is marked stale; usage moves with every request.
STALE_AFTER_S = _RULES.STALE_AFTER_S
# One writer at a time for the state file (the page's server is threaded).
_LOCK = threading.Lock()


# Why usage could not be read: ``code`` and a sentence for a person. Never carries
# the token.
class UsageError(Exception):
    # Keeps ``code``; ``message`` is the exception text.
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ storage

# The private-file helpers module (``harness.runtime.provider_keys``).
def _store():
    from harness.runtime import provider_keys

    return provider_keys


# The signed-in Kimi account (Continue with Kimi), or None.
def _who() -> dict | None:
    from harness.subscription import kimi_signin

    return kimi_signin.account()


# Forgets the last reading (the account signed out).
# Returns: ``usage_view`` afterwards.
def disconnect() -> dict:
    with _LOCK:
        _RULES.forget(kimi_code_usage_path())
    return usage_view()


# ------------------------------------------------------------------ reading

# parse_usage(data). Returns: The documented answer of ``GET /api/v1/oauth/usage`` as Haskap reports it: windows
# (``used_ratio``, ``resets_at``, ``over_limit`` above 1), the wallet, and the names
# of fields that are ``missing`` or ``unreadable``; nothing is filled in.
# Errors: UsageError ``malformed`` (not the documented shape, or no windows) or
#   ``account_error`` (Kimi's error answer).
parse_usage = _RULES.parse_usage


# Reads usage now through Haskap's Kimi Code CLI server for the account signed in
# there, and keeps the outcome for that account (an earlier reading stays, shown as
# stale on failure).
# Returns: ``usage_view`` after the read.
# Errors: UsageError ``not_connected`` without a sign-in; UsageError from the read
#   (a ``kimi_server.ServerError`` is turned into one). On ``account_error`` the
#   sign-in status is asked again before raising.
# Side effects: Requests to the local Kimi Code CLI server, which asks Kimi; writes
#   the state file.
def refresh(now: float | None = None) -> dict:
    from harness.subscription import kimi_server as ks

    who = _who()
    at = time.time() if now is None else now
    if who is None:
        raise UsageError("not_connected", "Sign in with Continue with Kimi first: Kimi reports "
                                          "usage only for its own sign-in.")
    try:
        try:
            reading = parse_usage(ks.request("GET", USAGE_PATH))
        except ks.ServerError as exc:
            raise UsageError(exc.code, str(exc)) from None
    except UsageError as exc:
        _record(who, {"attempt": {"at": at, "error": {"code": exc.code, "message": str(exc)}}})
        if exc.code == "account_error":
            # Whether the sign-in itself ended: the CLI says, for free.
            from harness.subscription import kimi_signin

            try:
                kimi_signin.status()
            except ks.ServerError:
                pass
        raise
    _record(who, {"ok": {**reading, "read_at": at, "account": {
        k: who[k] for k in ("nickname", "level") if who.get(k)} or None,
        "server_version": ks.pinned_version()}, "attempt": {"at": at, "error": None}})
    return usage_view(now=at)


# Keeps a refresh's outcome for the account it was read for, dropping a reading of
# another account first; under the module lock.
def _record(who: dict, update: dict) -> None:
    with _LOCK:
        _RULES.record(kimi_code_usage_path(), who.get("account"), update)


# ------------------------------------------------------------------ views

# What Kimi last reported, when, and whether it is stale (old, a failed refresh
# since, or a reset time passed). Local records only, for the account signed in now.
# Returns: A view dict with ``source`` "provider" or "unavailable" and the reason.
def usage_view(now: float | None = None) -> dict:
    return _RULES.usage_view(kimi_code_usage_path(), _who(), now)


# _region_word(value). Returns: ``global`` or ``cn`` for a region as Haskap or Kimi wrote it (Kimi's account answer
# says ``REGION_OVERSEA`` or ``REGION_CN``; the pinned CLI 2.1.1 maps them to
# ``oversea`` and ``cn``), or "".
_region_word = _RULES.region_word


# The Kimi service the connection in use belongs to: ``global`` (www.kimi.ai) or
# ``cn`` (www.kimi.com), or "" when Haskap has no record of it. With a sign-in, the
# service chosen at Continue with Kimi, else the region Kimi's account answer gave;
# without one, the region the membership key was saved for (``global`` unless China
# was chosen). Never guessed. ``cwd`` is unused.
def region(cwd: Path | None = None) -> str:
    who = _who()
    if who is not None:
        return _region_word(who.get("signin_region")) or _region_word(who.get("region"))
    pk = _store()
    key, _ = pk.effective_key(ROUTE)
    if not key:
        return ""
    return _region_word(pk.settings(ROUTE).get("region") or "global")


# Kimi's usage settings and console pages for the connected service: {"region",
# "settings_url", "console_url", "links"}; both services' pages, named, when the
# service is not known.
def settings_links(cwd: Path | None = None) -> dict:
    reg = region(cwd)
    links = [{"region": r, "label": REGION_NAMES[r], "url": SETTINGS_URLS[r]}
             for r in ((reg,) if reg else ("global", "cn"))]
    return {"region": reg, "settings_url": SETTINGS_URLS.get(reg),
            "console_url": CONSOLE_URLS.get(reg), "links": links}


# The Extra Usage setting as far as Haskap can tell: always ``not_verified`` (Kimi
# documents no way to read or change it), with the service's settings page. Nothing
# looks at the wallet or local counts, and no statement of the person's is asked for.
def extra_usage_view(cwd: Path | None = None) -> dict:
    return {"state": "not_verified", "source": "none", "label": "Not verified",
            "provider_readable": False, "can_disable": False,
            # The connected service's page (kimi.ai or kimi.com); both, named,
            # when Haskap has no record of which one it is.
            **settings_links(cwd),
            "why": ("Kimi documents no way to read or change the Extra Usage setting; check it "
                    "on Kimi's Subscription page.")}
