# harness/providers/quota_zai.py
# Purpose: The GLM Coding Plan's quota windows and tier, read from Z.ai's quota endpoint as its own usage plugin reads it.
# Used by: harness.providers.quota (``_reader`` for route glm-coding).
# Read the way Z.ai's official ``glm-plan-usage`` plugin reads it
# (docs.z.ai/devpack/extension/usage-query-plugin, read 2026-10-11, "only available
# for the Personal plan"; source github.com/zai-org/zai-coding-plugins,
# plugins/glm-plan-usage/.../query-usage.mjs): ``GET <origin>/api/monitor/usage/quota/limit``
# with no query, origin ``https://api.z.ai`` (international) or
# ``https://open.bigmodel.cn`` (China), header ``Authorization: <the plan's key>``
# with no ``Bearer`` prefix (also Z.ai's ZCode), plus ``Accept-Language`` and
# ``Content-Type``. The answer, as Z.ai's ZCode mapper and docs describe it:
# ``{code, msg, success, data: {level, limits: [...]}}``. Per limit: ``percentage`` is
# the share used; ``currentValue`` the amount used and ``usage`` the window's total;
# ``remaining`` the tool calls left (TIME_LIMIT); ``unit`` (3 hours, 5 months, 6
# weeks) and ``number`` give a window's length, never its size; ``nextResetTime`` is
# epoch milliseconds; ``type`` is ``TOKENS_LIMIT`` or ``CREDIT_LIMIT`` (the 5-hour and
# weekly pools) or ``TIME_LIMIT`` (monthly tool calls); ``level`` is the tier. Every
# field is optional and a missing one stays unknown. The endpoint is in Z.ai's plugin
# and tools, not its API documentation. It reads the plan's quota only: no balance,
# no automatic recharge setting, no model request.

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from pathlib import Path

from harness.providers.quota import QuotaError, said_or
from harness.runtime.language import kept
from harness.ui.words import saying

PATH = "/api/monitor/usage/quota/limit"
ORIGINS = {"global": "https://api.z.ai", "cn": "https://open.bigmodel.cn"}
# A stand-in's origin (tests, the demo): honoured only in a local-only
# process, where nothing but 127.0.0.1 can be reached anyway.
ORIGIN_ENV = "HASKAP_ZAI_QUOTA_ORIGIN"
ENDPOINTS = (
    ("GET https://api.z.ai/api/monitor/usage/quota/limit (a key saved for the international "
     "platform) or https://open.bigmodel.cn/api/monitor/usage/quota/limit (China), header "
     "Authorization: <the GLM Coding Plan key>, as Z.ai's glm-plan-usage plugin sends it"),
)
# Where a person sees what this read cannot: the plan page, and the wallet (cash and
# bonus balance, automatic recharge) on the billing page.
PAGES = {"global": {"usage": "https://z.ai/manage-apikey/subscription",
                    "billing": "https://z.ai/manage-apikey/billing"},
         "cn": {"usage": "https://www.bigmodel.cn/coding-plan/personal/usage",
                "billing": "https://bigmodel.cn/finance-center/finance/overview"}}
# (Its text kept as its English with its saying, language.kept: the card says it in the
# person's language, quota.page_view.)
LIMITATION = {
    "text": kept(saying("Z.ai reports the plan's quota to its own usage tool for the Personal "
                        "plan only; balances and automatic recharge are on Z.ai's billing "
                        "page.")),
    "url": PAGES["global"]["usage"],
}
UNITS = {3: "hour", 5: "month", 6: "week"}


# ``cn`` for a key saved for the China platform, else ``global``.
def _region() -> str:
    from harness.subscription import glm_coding

    return "cn" if glm_coding.region() == "cn" else "global"


# The usage and billing pages of the key's region.
def pages() -> dict:
    return PAGES[_region()]


# The quota endpoint's origin for the key's region; ``HASKAP_ZAI_QUOTA_ORIGIN`` (a
# stand-in) only in a local-only process.
def _origin() -> str:
    from harness.paths import local_only

    override = os.environ.get(ORIGIN_ENV, "")
    if override and local_only():
        return override.rstrip("/")
    return ORIGINS[_region()]


# A finite number as a float; None for anything else (including booleans).
def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        return None
    return float(v)


# One ``limits`` item as a snapshot window: id and name from type, unit and number,
# share used and left (a percentage outside 0 to 100 is unknown), amounts, reset time
# in seconds (milliseconds converted), and ``remaining`` for TIME_LIMIT.
# Returns: The window, or None for an unknown ``type``.
def _window(item: dict) -> dict | None:
    kind = str(item.get("type") or "")
    unit, number = item.get("unit"), item.get("number")
    used_pct = _num(item.get("percentage"))
    if used_pct is not None and not 0 <= used_pct <= 100:
        used_pct = None
    reset = _num(item.get("nextResetTime"))
    if kind == "TIME_LIMIT":
        wid, name, what = "tools_month", "Monthly tool calls", "calls"
    elif kind in ("TOKENS_LIMIT", "CREDIT_LIMIT"):
        what = "credits" if kind == "CREDIT_LIMIT" else "tokens"
        if unit == 3 and number == 5:
            wid, name = "five_hour", "5-hour window"
        elif unit == 6:
            wid, name = "weekly", "Weekly window"
        else:
            n = number if isinstance(number, int) else None
            span = UNITS.get(unit if isinstance(unit, int) else -1, "")
            wid = f"{kind.lower()}_{unit}_{number}"
            name = (f"{n}-{span} window" if n and span else "Plan window")
    else:
        return None
    out = {"id": wid, "name": name, "kind": kind,
           "used_percent": used_pct,
           "remaining_percent": round(100 - used_pct, 1) if used_pct is not None else None,
           "used": _num(item.get("currentValue")), "limit": _num(item.get("usage")),
           "unit": what,
           "resets_at": reset / 1000.0 if reset and reset > 1e11 else reset}
    if kind == "TIME_LIMIT" and _num(item.get("remaining")) is not None:
        out["remaining"] = _num(item.get("remaining"))
    return out


# Z.ai's quota answer as a reading: {tier, windows}.
# Errors: QuotaError ``no_plan`` (the message says the account has no Coding Plan),
#   ``refused`` (any other non-success code), ``malformed`` (not an object, or no data).
def parse(data: object) -> dict:
    if not isinstance(data, dict):
        raise QuotaError("malformed", saying("Z.ai's quota answer was not in the shape its own "
                                             "tool reads."))
    code = data.get("code")
    if data.get("success") is False or code not in (None, 0, 200):
        msg = str(data.get("msg") or data.get("message") or "")[:200]
        if "coding plan" in msg.lower() or "不存在coding plan" in msg.replace(" ", "").lower():
            raise QuotaError("no_plan", saying("Z.ai says this key's account has no GLM Coding "
                                               "Plan."))
        if msg and code:
            said = saying("Z.ai did not return the plan's quota: {msg} (code {code}).", msg=msg,
                          code=code)
        elif msg:
            said = saying("Z.ai did not return the plan's quota: {msg}.", msg=msg)
        elif code:
            said = saying("Z.ai did not return the plan's quota (code {code}).", code=code)
        else:
            said = saying("Z.ai did not return the plan's quota.")
        raise QuotaError("refused", said_or("Z.ai did not return the plan's quota"
                                            + (f": {msg}" if msg else "")
                                            + (f" (code {code})" if code else "") + ".", said))
    body = data.get("data") if isinstance(data.get("data"), dict) else None
    if body is None:
        raise QuotaError("malformed", saying("Z.ai's quota answer carried no data."))
    windows = [w for w in (_window(i) for i in body.get("limits") or [] if isinstance(i, dict))
               if w is not None]
    level = str(body.get("level") or "").strip()
    return {"tier": {"name": level[:1].upper() + level[1:], "raw": level} if level else None,
            "windows": windows}


# Reads the quota endpoint with the saved key: no ``Bearer``, no redirects, through
# the egress guard, a timeout of at most 20 s, at most 1 MB read.
# Returns: ``parse``'s reading with an unread automatic-recharge setting, ``via`` and
#   a note that balances are not read.
# Errors: QuotaError ``not_connected``, ``rejected`` (401, 403), ``http``,
#   ``unreachable``, ``malformed``, or through ``parse``; error text is scrubbed.
# Side effects: One HTTPS request to Z.ai (not a model request).
def read(*, cwd: Path | None = None, timeout: float = 45.0) -> dict:
    from harness.runtime import egress_guard
    from harness.runtime.credentials import scrub
    from harness.subscription import glm_coding

    key, _ = glm_coding.key()
    if not key:
        raise QuotaError("not_connected", saying("No GLM Coding Plan key is saved."))
    req = urllib.request.Request(_origin() + PATH, method="GET", headers={
        "Authorization": key, "Accept-Language": "en-US,en", "Content-Type": "application/json"})
    try:
        with egress_guard.urlopen(req, timeout=min(timeout, 20.0), redirects=False) as resp:
            raw = resp.read(1_000_000)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read(4000)
        except OSError:
            pass
        detail = ""
        try:
            j = json.loads(body or b"{}")
            detail = str(j.get("msg") or (j.get("error") or {}).get("message") or "")[:200]
        except (ValueError, AttributeError):
            pass
        if exc.code in (401, 403):
            raise QuotaError("rejected", said_or(
                "Z.ai refused the key for the quota read"
                + (f": {scrub(detail)}" if detail else "") + ".",
                saying("Z.ai refused the key for the quota read: {detail}.", detail=scrub(detail))
                if detail else saying("Z.ai refused the key for the quota read."))) from None
        raise QuotaError("http", said_or(
            f"Z.ai answered {exc.code} to the quota read"
            + (f": {scrub(detail)}" if detail else "") + ".",
            saying("Z.ai answered {code} to the quota read: {detail}.", code=exc.code,
                   detail=scrub(detail)) if detail else
            saying("Z.ai answered {code} to the quota read.", code=exc.code))) from None
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise QuotaError("unreachable", said_or(
            scrub(f"Z.ai could not be reached ({exc})."),
            saying("Z.ai could not be reached ({error}).", error=scrub(str(exc))))) from None
    finally:
        del key
    try:
        data = json.loads(raw)
    except ValueError:
        raise QuotaError("malformed", saying("Z.ai's quota answer was not JSON.")) from None
    reading = parse(data)
    pg = pages()
    return {**reading, "balances": [],
            "settings": [{"id": "auto_recharge", "name": "Automatic recharge", "state": None,
                          "verified": False, "url": pg["billing"],
                          "note": ("Tops up your Z.ai cash balance from a card when it runs low; "
                                   "the plan never draws on that balance. Not readable with the "
                                   "key.")}],
            "via": "Z.ai: GET /api/monitor/usage/quota/limit (as its glm-plan-usage plugin)",
            "notes": [("Cash and bonus balances are not part of this read; see Z.ai's billing "
                       "page.")]}
