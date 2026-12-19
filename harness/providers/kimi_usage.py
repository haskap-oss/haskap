# harness/providers/kimi_usage.py
# Purpose: Kimi Code usage read through Haskap's Kimi Code CLI server, and the Extra Usage setting Kimi gives no way to read.
# Used by: harness.providers.quota_kimi (``refresh``, ``usage_view``), harness.providers.connections (views,
#   ``settings_links``), harness.providers.accounts (``disconnect``), harness.subscription.kimi_server
#   (``_proc_address``, ``_accepted_inode``), harness.ui.server.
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

import ipaddress
import math
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from harness.paths import kimi_code_usage_path

ROUTE = "kimi-code"
USAGE_PATH = "/api/v1/oauth/usage?provider=managed:kimi-code"
DOCS_URL = "https://www.kimi.com/code/docs/en/kimi-code-cli/reference/server-api.html"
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
STALE_AFTER_S = 600
TIMEOUT_S = 8.0

# The documented windows, in the order shown. Kimi documents only the keys;
# what monthCode covers beyond its name is not stated.
WINDOWS = (
    ("limit5h", "5-hour window"),
    ("limit7d", "Weekly window"),
    ("monthTotal", "Monthly total"),
    ("monthCode", "Monthly Kimi Code"),
)
# The documented wallet fields and the names Haskap reports them under.
WALLET = (
    ("balanceCents", "balance_cents", int),
    ("totalCents", "total_cents", int),
    ("monthlyChargeLimitEnabled", "monthly_charge_limit_enabled", bool),
    ("monthlyChargeLimitCents", "monthly_charge_limit_cents", int),
    ("monthlyUsedCents", "monthly_used_cents", int),
    ("currency", "currency", str),
)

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


# The stored reading, or {} when none or unreadable.
def _state() -> dict:
    return _store()._read_json(kimi_code_usage_path())


# Writes the stored reading as a private file.
def _save_state(data: dict) -> None:
    _store()._write_private(kimi_code_usage_path(), {**data, "version": 1})


# The signed-in Kimi account (Continue with Kimi), or None.
def _who() -> dict | None:
    from harness.subscription import kimi_signin

    return kimi_signin.account()


# Forgets the last reading (the account signed out).
# Returns: ``usage_view`` afterwards.
def disconnect() -> dict:
    with _LOCK:
        state = _state()
        state["usage"] = {}
        _save_state(state)
    return usage_view()


# ------------------------------------------------------------------ the connection's far end

# An address as /proc/net/tcp or tcp6 writes it (hex, host byte order) as (IP,
# port); an IPv4-mapped IPv6 address becomes IPv4. None when it cannot be read.
def _proc_address(field: str) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int] | None:
    try:
        host, port = field.split(":")
        raw = bytes.fromhex(host)
        if len(raw) == 4:
            return ipaddress.IPv4Address(raw[::-1]), int(port, 16)
        if len(raw) == 16:
            words = b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4))
            v6 = ipaddress.IPv6Address(words)
            return (v6.ipv4_mapped or v6), int(port, 16)
    except ValueError:
        return None
    return None


# The socket inode of the server side of our loopback connection from
# ``client_port`` to ``server_port``, once the server has accepted it; 0 until then.
def _accepted_inode(server_port: int, client_port: int) -> int:
    for name in ("tcp", "tcp6"):
        try:
            lines = Path(f"/proc/net/{name}").read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) < 10:
                continue
            local, remote = _proc_address(f[1]), _proc_address(f[2])
            if (local and remote and local[1] == server_port and remote[1] == client_port
                    and local[0].is_loopback and remote[0].is_loopback and f[9].isdigit()
                    and int(f[9])):
                return int(f[9])
    return 0


# ------------------------------------------------------------------ reading

# An RFC 3339 time with a zone as UTC ISO text, or None when it is not one.
def _when(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


# The documented answer of ``GET /api/v1/oauth/usage`` as Haskap reports it: windows
# (``used_ratio``, ``resets_at``, ``over_limit`` above 1), the wallet, and the names
# of fields that are ``missing`` or ``unreadable``; nothing is filled in.
# Errors: UsageError ``malformed`` (not the documented shape, or no windows) or
#   ``account_error`` (Kimi's error answer).
def parse_usage(data: object) -> dict:
    if not isinstance(data, dict) or data.get("kind") not in ("ok", "error"):
        raise UsageError("malformed", "The usage answer is not in the documented shape.")
    if data["kind"] == "error":
        status = data.get("status")
        detail = str(data.get("message") or "no reason given")[:300]
        raise UsageError("account_error", "Kimi did not return usage for this sign-in: "
                                          + detail + (f" (HTTP {status})"
                                                      if isinstance(status, int) else "")
                                          + ". If the sign-in ended, choose Continue with Kimi "
                                            "again.")
    quota = data.get("quota")
    usages = quota.get("usages") if isinstance(quota, dict) else None
    if not isinstance(usages, dict):
        raise UsageError("malformed", "The usage answer has no quota windows.")
    windows, missing, unreadable = [], [], []
    for key, name in WINDOWS:
        entry = usages.get(key)
        if entry is None:
            missing.append(key)
            continue
        ratio = entry.get("usedRatio") if isinstance(entry, dict) else None
        # The pinned CLI passes any finite number on (ratioValue, main.mjs
        # 61387-61393): above 1 is a window used past its limit (said so,
        # ``over_limit``); below 0 or not a number is not a share used.
        if (not isinstance(ratio, (int, float)) or isinstance(ratio, bool)
                or not math.isfinite(ratio) or ratio < 0):
            unreadable.append(f"{key}.usedRatio")
            continue
        raw_reset = entry.get("resetAt")
        resets_at = _when(raw_reset)
        if raw_reset not in (None, "") and resets_at is None:
            unreadable.append(f"{key}.resetAt")
        windows.append({"id": key, "name": name, "used_ratio": round(float(ratio), 4),
                        "resets_at": resets_at, "over_limit": ratio > 1})
    wallet = None
    reported = "extraUsage" in quota
    raw = quota.get("extraUsage")
    if raw is not None and not isinstance(raw, dict):
        unreadable.append("extraUsage")
    elif isinstance(raw, dict):
        wallet = {}
        for src, dst, kind in WALLET:
            v = raw.get(src)
            ok = (isinstance(v, bool) if kind is bool
                  else isinstance(v, int) and not isinstance(v, bool) if kind is int
                  else isinstance(v, str) and bool(v))
            wallet[dst] = v if ok else None
            if not ok:
                unreadable.append(f"extraUsage.{src}")
    elif not reported:
        missing.append("extraUsage")
    return {"windows": windows, "wallet": wallet, "missing": missing, "unreadable": unreadable}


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
        state = _state()
        usage = state.get("usage") or {}
        if usage.get("for") != who.get("account"):
            usage = {}
        state["usage"] = {**usage, **update, "for": who.get("account")}
        _save_state(state)


# ------------------------------------------------------------------ views

# What Kimi last reported, when, and whether it is stale (old, a failed refresh
# since, or a reset time passed). Local records only, for the account signed in now.
# Returns: A view dict with ``source`` "provider" or "unavailable" and the reason.
def usage_view(now: float | None = None) -> dict:
    now = time.time() if now is None else now
    who = _who()
    usage = _state().get("usage") or {}
    if who is None or usage.get("for") != who.get("account"):
        usage = {}
    ok, attempt = usage.get("ok"), usage.get("attempt") or {}
    error = attempt.get("error") if isinstance(attempt.get("error"), dict) else None
    out = {"connected": who is not None,
           "via": "Kimi Code CLI server, GET /api/v1/oauth/usage", "docs_url": DOCS_URL,
           "experimental": True, "source": "unavailable", "read_at": None, "stale": False,
           "stale_reasons": [], "stale_after_s": STALE_AFTER_S, "windows": [], "wallet": None,
           "missing": [], "unreadable": [], "account": None, "server_version": None,
           "error": error, "scope": "Reported by Kimi for the account signed in with Continue "
                                    "with Kimi.",
           "wallet_note": ("The Extra Usage wallet. Its balance and spending cap do not say "
                           "whether Extra Usage is on.")}
    if not isinstance(ok, dict):
        out["reason"] = (error["message"] if error else
                         "Not read yet." if who is not None else
                         "Kimi reports usage only for its own sign-in, not for a membership key. "
                         "Continue with Kimi to show it here.")
        return out
    read_at = float(ok.get("read_at") or 0)
    reasons = []
    if now - read_at > STALE_AFTER_S:
        reasons.append("old")
    if error and float(attempt.get("at") or 0) >= read_at:
        reasons.append("refresh_failed")
    windows = []
    for w in ok.get("windows") or []:
        passed = bool(w.get("resets_at")) and _epoch(w["resets_at"]) <= now
        windows.append({**w, "reset_passed": passed})
        if passed and "reset_passed" not in reasons:
            reasons.append("reset_passed")
    out.update(source="provider", read_at=read_at, stale=bool(reasons), stale_reasons=reasons,
               windows=windows, wallet=ok.get("wallet"), missing=ok.get("missing") or [],
               unreadable=ok.get("unreadable") or [], account=ok.get("account"),
               server_version=ok.get("server_version"),
               error=error if "refresh_failed" in reasons else None,
               reason="" if windows else "Kimi reported no usage windows for this account.")
    return out


# An ISO 8601 time as a Unix time; infinity when it cannot be read.
def _epoch(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return math.inf


# ``global`` or ``cn`` for a region as Haskap or Kimi wrote it (Kimi's account answer
# says ``REGION_OVERSEA`` or ``REGION_CN``; the pinned CLI 2.1.1 maps them to
# ``oversea`` and ``cn``), or "".
def _region_word(value: object) -> str:
    v = str(value or "").strip().lower()
    if v in ("global", "overseas", "oversea", "region_oversea", "international", "intl",
             "kimi.ai"):
        return "global"
    if v in ("cn", "region_cn", "mainland-cn", "mainland", "china", "zh-cn", "kimi.com"):
        return "cn"
    return ""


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
