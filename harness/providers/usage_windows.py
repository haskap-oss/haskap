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
import threading
import time
from pathlib import Path

from harness.platform import native

_RULES = native.part("usage_windows")

# The connections whose runtime reports usage windows with its answers, and
# who reports them (the sentence names the provider, never Haskap).
REPORTED_BY = {"claude-code": "Claude", "chatgpt": "ChatGPT"}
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

# windows_of_claude(info). Returns: Claude Code's ``rate_limit_info`` as windows: each ``unifiedWindows`` entry with
# its share used and reset (the one named by ``rateLimitType`` also gets ``status``);
# without them, the one window the request counted against, with status and reset only.
windows_of_claude = _RULES.windows_of_claude
# windows_of_codex(limits). Returns: Codex's ``rateLimits`` ``primary`` and ``secondary`` as windows.
windows_of_codex = _RULES.windows_of_codex


# Records, after a turn or proxied request on a subscription, the windows its runtime
# reported (``snapshot``: Claude Code's or Codex's; ignored for other routes) for the
# account signed in now, and Haskap's own count of ``requests`` with their tokens
# (``input_tokens`` None: not reported, kept as such, never 0). Entries older than
# 7 days are dropped and at most 4,000 kept.
# Returns: Nothing. Writes nothing when no windows and no requests are given.
# Side effects: Rewrites the record file under the process lock.
def note(route: str, snapshot: dict | None, *, requests: int = 0,
         input_tokens: int | None = None, output_tokens: int | None = None,
         at: float | None = None) -> None:
    read = {"claude-code": windows_of_claude, "chatgpt": windows_of_codex}.get(route)
    windows = read(snapshot) if read and isinstance(snapshot, dict) and snapshot else []
    requests = max(0, int(requests or 0))
    if not windows and not requests:
        return
    with _LOCK:
        _RULES.note(_path(), route, (account_of(route), windows) if windows else None, requests,
                    None if input_tokens is None else (int(input_tokens), int(output_tokens or 0)),
                    time.time() if at is None else at)


# Drops the route's provider reading (its account signed out); Haskap's own count
# stays.
def forget(route: str) -> None:
    with _LOCK:
        _RULES.forget(_path(), route)


# ------------------------------------------------------------------ views

# Haskap's own requests on ``route`` from this computer in the last 5 hours and 7
# days, with their tokens and ``without_usage`` (requests whose tokens were not
# reported). Depends only on the records and ``now``, so the page redraws a card
# only when its count changed.
def local_count(route: str, now: float | None = None) -> dict:
    return _RULES.local_count(_path(), route, now)


# What the provider last reported of the account's usage windows, for the account
# signed in now.
# Returns: {"source": "provider" | "none", "by", "read_at", "stale",
#   "stale_reasons", "windows" (with ISO reset times and ``reset_passed``),
#   "unknown"}; source "none" for a route without reported windows, no reading, or a
#   reading of another account.
def reported(route: str, now: float | None = None) -> dict:
    by = REPORTED_BY.get(route, "")
    found = _RULES.reported(_path(), route, by, lambda: account_of(route), now) if by else None
    return found or {"source": "none", "by": by, "read_at": None, "stale": False,
                     "stale_reasons": [], "windows": [], "unknown": UNKNOWN.get(route, "")}


# The card's usage block (the provider's report and Haskap's own count, apart) for
# claude-code, chatgpt and glm-coding; None for any other route, Kimi Code included.
def route_view(route: str, now: float | None = None) -> dict | None:
    if route not in ("claude-code", "chatgpt", "glm-coding"):
        return None
    return {"reported": reported(route, now), "local": local_count(route, now)}
