# harness/providers/usage_windows.py
# Purpose: Keeps the usage windows a runtime reported with its answers, and Haskap's own request count, apart.
# Used by: harness.subscription.broker and harness.runtime.proxy (``note``), harness.providers.quota
#   (``reported``), harness.providers.connections (``route_view``, ``local_count``).
# Two kinds of source, never inferred and never probed. Reported by the provider in a
# response to a request Haskap made anyway: Claude Code's ``rate_limit_event``
# (``rate_limit_info``: status, reset, and per window in ``unifiedWindows`` the share
# used, 0 to 1, and ``resetsAt``), and Codex's ``account/rateLimits/updated``
# (``primary`` and ``secondary``: ``usedPercent``, ``windowDurationMins``,
# ``resetsAt``). Kimi Code and the GLM Coding Plan report nothing with a request;
# their usage is read on Refresh (``harness.providers.quota``). Each reading names the
# account it was read for (a fingerprint), and reads as stale once old or once a reset
# time it gave has passed; another account's reading is not shown. Haskap's own count:
# requests its runs and conversations sent on the connection from this computer, with
# tokens where reported, kept for 7 days. Never remaining quota: the provider counts
# every device, tool and key on the account. ``note`` is its one writer (plan turns
# from the broker, proxied subscription answers from the egress proxy). Nothing here
# decides a limit; these are what a card shows. The file is
# ``state_dir()/usage-windows.json``, private, guarded by a lock within this process.

from __future__ import annotations

import hashlib
import math
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

# A reading older than this is marked stale: usage moves with every request.
STALE_AFTER_S = 600
# Haskap's own count, by window.
LOCAL_WINDOWS = (("5h", "Last 5 hours", 5 * 3600), ("7d", "Last 7 days", 7 * 86400))
MAX_ENTRIES = 4000
# The connections whose runtime reports usage windows with its answers, and
# who reports them (the sentence names the provider, never Haskap).
REPORTED_BY = {"claude-code": "Claude", "chatgpt": "ChatGPT"}
# Claude Code's window names (``rateLimitType`` and ``unifiedWindows`` keys).
CLAUDE_WINDOWS = {"five_hour": "5-hour window", "seven_day": "Weekly window",
                  "seven_day_opus": "Weekly window (Opus)",
                  "seven_day_sonnet": "Weekly window (Sonnet)", "overage": "Usage credits"}
# What each subscription says when its provider reports nothing Haskap may show.
UNKNOWN = {
    "claude-code": "Refresh reads the plan's usage through Claude Code.",
    # Shown only while no reading is kept for the account. Seen live (2026-11-19): OpenAI's
    # answers to the pinned Codex on Sign in with ChatGPT carried no windows (Codex's
    # snapshot null in every field), so "with each answer" would promise what is not there.
    "chatgpt": ("OpenAI offers no usage reading for apps that use Sign in with ChatGPT. Codex "
                "shows the windows only when OpenAI sends them with an answer, and none came "
                "for this sign-in. ChatGPT shows them in Settings, Usage."),
    "glm-coding": "Refresh reads the plan's quota from Z.ai.",
    "kimi-code": "Refresh reads usage for the Kimi sign-in (Continue with Kimi).",
    "copilot": "Refresh reads the plan's premium requests or AI credits through the GitHub Copilot CLI.",
}

_LOCK = threading.Lock()


# The record file's path.
def _path() -> Path:
    from harness.paths import state_dir

    return state_dir() / "usage-windows.json"


# The stored windows and counts, or {} when none or unreadable.
def _read() -> dict:
    from harness.runtime import provider_keys

    return provider_keys._read_json(_path())


# Writes the stored windows and counts as a private file (provider_keys._write_private).
def _write(data: dict) -> None:
    from harness.runtime import provider_keys

    provider_keys._write_private(_path(), {**data, "version": 1})


# ------------------------------------------------------------------ whose account

# A short fingerprint (sha256 prefix) of the account signed in on ``route`` now, so a
# reading is shown only for the account it was read for; never the name or id.
# Returns: The fingerprint for claude-code (email or account) and chatgpt (email
#   when connected); "" for other routes, no account, or an error.
def account_of(route: str) -> str:
    who = ""
    try:
        if route == "claude-code":
            from harness.subscription import claude_signin

            acc = claude_signin.account() or {}
            who = str(acc.get("email") or acc.get("account") or "")
        elif route == "chatgpt":
            from harness.subscription import store

            pub = store.public("openai")
            who = str(pub.get("email") or "") if pub.get("connected") else ""
    except Exception:  # noqa: BLE001 - no account known: nothing is shown as its
        who = ""
    return hashlib.sha256(("usage-windows:" + who).encode()).hexdigest()[:16] if who else ""


# ------------------------------------------------------------------ what a runtime reported

# A reset time as Unix seconds (milliseconds are converted), or None when not a
# plausible time.
def _epoch(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    v = float(value)
    if v > 1e11:
        v /= 1000.0
    return v if v > 1e9 else None


# ``value * scale`` as a percentage rounded to 0.1, or None outside 0 to 100.
def _share(value, scale: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    v = float(value) * scale
    return round(v, 1) if 0 <= v <= 100 else None


# Claude Code's ``rate_limit_info`` as windows: each ``unifiedWindows`` entry with its
# share used and reset (the one named by ``rateLimitType`` also gets ``status``);
# without them, the one window the request counted against, with status and reset only.
def windows_of_claude(info: dict) -> list[dict]:
    out = []
    uw = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
    for key, w in uw.items():
        if not isinstance(w, dict):
            continue
        out.append({"id": str(key), "name": CLAUDE_WINDOWS.get(str(key), str(key).replace("_", " ")),
                    "used_percent": _share(w.get("utilization"), 100.0),
                    "resets_at": _epoch(w.get("resetsAt"))})
    kind = str(info.get("rateLimitType") or "")
    status = str(info.get("status") or "")
    for w in out:
        if w["id"] == kind and status:
            w["status"] = status
    if not out and kind:
        out.append({"id": kind, "name": CLAUDE_WINDOWS.get(kind, kind.replace("_", " ")),
                    "used_percent": None, "resets_at": _epoch(info.get("resetsAt")),
                    **({"status": status} if status else {})})
    return out


# A Codex window's name from its length in minutes ("" when not a number).
def _codex_name(minutes) -> str:
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        return ""
    if m == 300:
        return "5-hour window"
    if m == 10080:
        return "Weekly window"
    if m % 1440 == 0:
        return f"{m // 1440}-day window"
    if m % 60 == 0:
        return f"{m // 60}-hour window"
    return f"{m}-minute window"


# Codex's ``rateLimits`` ``primary`` and ``secondary`` as windows.
def windows_of_codex(rl: dict) -> list[dict]:
    out = []
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        out.append({"id": key, "name": _codex_name(w.get("windowDurationMins"))
                    or ("Main window" if key == "primary" else "Second window"),
                    "used_percent": _share(w.get("usedPercent"), 1.0),
                    "resets_at": _epoch(w.get("resetsAt"))})
    return out


# Records, after a turn or proxied request on a subscription, the windows its runtime
# reported (``snapshot``: Claude Code's or Codex's; ignored for other routes) for the
# account signed in now, and Haskap's own count of ``requests`` with their tokens
# (``input_tokens`` None: not reported, kept as such, never 0). Entries older than
# 7 days are dropped and at most ``MAX_ENTRIES`` kept.
# Returns: Nothing. Writes nothing when no windows and no requests are given.
# Side effects: Rewrites the record file under the process lock.
def note(route: str, snapshot: dict | None, *, requests: int = 0,
         input_tokens: int | None = None, output_tokens: int | None = None,
         at: float | None = None) -> None:
    now = time.time() if at is None else at
    windows: list[dict] = []
    if isinstance(snapshot, dict) and snapshot:
        if route == "claude-code":
            windows = windows_of_claude(snapshot)
        elif route == "chatgpt":
            windows = windows_of_codex(snapshot)
    requests = max(0, int(requests or 0))
    if not windows and not requests:
        return
    with _LOCK:
        data = _read()
        routes = data.get("routes") if isinstance(data.get("routes"), dict) else {}
        rec = dict(routes.get(route) or {})
        if windows:
            rec["reported"] = {"for": account_of(route), "read_at": now, "windows": windows}
        if requests:
            horizon = now - max(span for _, _, span in LOCAL_WINDOWS)
            local = [x for x in rec.get("local") or [] if isinstance(x, dict)
                     and float(x.get("at") or 0) >= horizon]
            local.append({"at": now, "requests": requests,
                          **({"input": max(0, int(input_tokens)), "output": max(0, int(output_tokens or 0))}
                             if input_tokens is not None else {})})
            rec["local"] = local[-MAX_ENTRIES:]
        routes[route] = rec
        _write({**data, "routes": routes})


# Drops the route's provider reading (its account signed out); Haskap's own count
# stays.
def forget(route: str) -> None:
    with _LOCK:
        data = _read()
        routes = data.get("routes") if isinstance(data.get("routes"), dict) else {}
        if isinstance(routes.get(route), dict) and "reported" in routes[route]:
            routes[route] = {k: v for k, v in routes[route].items() if k != "reported"}
            _write({**data, "routes": routes})


# ------------------------------------------------------------------ views

# A Unix time as ISO 8601 UTC text, or None.
def _iso(t: float | None) -> str | None:
    return datetime.fromtimestamp(t, UTC).isoformat().replace("+00:00", "Z") if t else None


# Haskap's own requests on ``route`` from this computer in the last 5 hours and 7
# days, with their tokens and ``without_usage`` (requests whose tokens were not
# reported). Depends only on the records and ``now``, so the page redraws a card
# only when its count changed.
def local_count(route: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    rows = [x for x in ((_read().get("routes") or {}).get(route) or {}).get("local") or []
            if isinstance(x, dict)]
    windows = []
    for wid, name, span in LOCAL_WINDOWS:
        inside = [x for x in rows if 0 <= now - float(x.get("at") or 0) <= span]
        known = [x for x in inside if "input" in x]
        windows.append({"id": wid, "name": name,
                        "requests": sum(int(x.get("requests") or 0) for x in inside),
                        "input_tokens": sum(int(x.get("input") or 0) for x in known),
                        "output_tokens": sum(int(x.get("output") or 0) for x in known),
                        "without_usage": sum(int(x.get("requests") or 0) for x in inside
                                             if "input" not in x)})
    return {"label": "Haskap's own requests", "provider_quota": False, "windows": windows,
            "scope": ("Requests Haskap sent on this connection from this computer. Not "
                      "remaining quota: the provider counts every device, tool and key on the "
                      "account.")}


# What the provider last reported of the account's usage windows, for the account
# signed in now.
# Returns: {"source": "provider" | "none", "by", "read_at", "stale",
#   "stale_reasons", "windows" (with ISO reset times and ``reset_passed``),
#   "unknown"}; source "none" for a route without reported windows, no reading, or a
#   reading of another account.
def reported(route: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    out = {"source": "none", "by": REPORTED_BY.get(route, ""), "read_at": None, "stale": False,
           "stale_reasons": [], "windows": [], "unknown": UNKNOWN.get(route, "")}
    if route not in REPORTED_BY:
        return out
    rec = ((_read().get("routes") or {}).get(route) or {}).get("reported") or {}
    who = account_of(route)
    if not rec or not who or rec.get("for") != who:
        return out
    read_at = float(rec.get("read_at") or 0)
    reasons = ["old"] if now - read_at > STALE_AFTER_S else []
    windows = []
    for w in rec.get("windows") or []:
        reset = w.get("resets_at")
        passed = bool(reset) and float(reset) <= now
        if passed and "reset_passed" not in reasons:
            reasons.append("reset_passed")
        windows.append({**w, "resets_at": _iso(reset), "reset_passed": passed})
    out.update(source="provider", read_at=read_at, stale=bool(reasons), stale_reasons=reasons,
               windows=windows, unknown="")
    return out


# The card's usage block (the provider's report and Haskap's own count, apart) for
# claude-code, chatgpt and glm-coding; None for any other route, Kimi Code included.
def route_view(route: str, now: float | None = None) -> dict | None:
    if route not in ("claude-code", "chatgpt", "glm-coding"):
        return None
    return {"reported": reported(route, now), "local": local_count(route, now)}
