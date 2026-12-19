# harness/providers/quota.py
# Purpose: One shared, cached, bounded quota and plan-tier snapshot per subscription connection, read as metadata only.
# Used by: harness.ui.server, harness.providers (accounts, connections, usage_command, quota_claude, quota_codex,
#   quota_kimi, quota_zai, quota_copilot), harness.subscription.kimi_signin.
# What is read (docs/models/providers.md, "Usage and plan tier"): the ChatGPT plan's type from
# a renewed Sign in with ChatGPT token (``quota_codex``; its windows only as Codex
# reported them, ``usage_windows``); the Claude subscription through the pinned Claude
# Code's own reads (``quota_claude``); Kimi Code through the Kimi Code CLI server
# (``quota_kimi``, ``kimi_usage``); the GLM Coding Plan through Z.ai's quota query as
# its usage plugin makes it (``quota_zai``). None is a model request. A read is made
# when a person asks (the card's Refresh, ``harness usage refresh``), after a Kimi
# sign-in completes, and when a plan refuses at its usage limit without a reset time
# (``accounts.record_limit``); never when a credential is saved, and only on a
# connection ``refusal`` allows (connected, turned on, not disconnected, restricted or
# ended), checked again after the lock is taken. Each connection's snapshot is a file
# in ``<state>/quota/``; a refresh holds that connection's file lock for the read, so
# no two reads run at once, and a refresh within ``MIN_INTERVAL_S`` of the last
# attempt answers from the snapshot (``deduplicated``). A failed refresh keeps the
# last valid reading, marked stale with why; a value the provider did not give is
# None (shown as not reported, never 0). A reading is shown only for the account it
# was read for. Where no read gives the tier (a Kimi membership key; a Z.ai answer
# without one) the person may choose it on the card (``set_tier``): kept for that
# account only, shown as their choice, never inferred from quota size.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import file_lock
from harness.runtime.language import kept, shown
from harness.ui.words import Said, saying, saying_text

ROUTES = ("chatgpt", "claude-code", "kimi-code", "glm-coding", "copilot")
# Two refreshes of one connection closer than this answer from the snapshot.
MIN_INTERVAL_S = 30.0
# A reading older than this is marked stale (usage moves with every request).
STALE_AFTER_S = 15 * 60
# A read takes at most this long; the lock is waited for at most this plus a margin.
READ_TIMEOUT_S = 45.0
LOCK_WAIT_S = READ_TIMEOUT_S + 15.0


# Why a refresh read nothing, or failed: ``code`` and a sentence for a person. Never
# carries a credential. Kept as its saying (harness.ui.words.Said): str() of one is its
# English (what a log, a record and the command line read); said_error_text(exc) says it in
# the person's language (what the page shows).
class QuotaError(Said, Exception):
    # Keeps ``code``; ``message`` is a saying (harness.ui.words.saying), text kept with one
    # (language.kept), or plain text (a provider's own words), filled from ``values``.
    def __init__(self, code: str, message, /, **values):
        say = getattr(message, "say", None)
        super().__init__(say if isinstance(say, dict) else message, **values)
        self.code = code


# ------------------------------------------------------------------ storage

# ``<state>/quota``.
def _dir() -> Path:
    from harness.paths import state_dir

    return state_dir() / "quota"


# The connection's snapshot file.
def _path(route: str) -> Path:
    return _dir() / f"{route}.json"


# The connection's snapshot, or {} when missing, unreadable or not an object.
def _read(route: str) -> dict:
    try:
        data = json.loads(_path(route).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Writes the snapshot atomically (0600 temporary file, ``os.replace``).
# Errors: Re-raises a write error after removing the temporary file.
def _write(route: str, data: dict) -> None:
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({**data, "version": 1}, fh, indent=1, sort_keys=True)
        file_lock.replace(tmp, _path(route))
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Context manager holding this connection's refresh lock (``flock``, across threads
# and processes), polled every 0.1 s.
# Errors: QuotaError ``busy`` after ``wait`` seconds.
@contextlib.contextmanager
def _locked(route: str, wait: float = LOCK_WAIT_S):
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{route}.lock"
    with open(p, "a", encoding="utf-8") as fh:
        os.chmod(p, 0o600)
        until = time.monotonic() + wait
        while True:
            try:
                file_lock.flock(fh.fileno(), file_lock.LOCK_EX | file_lock.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise QuotaError("busy", saying("Another refresh of this connection is "
                                                    "still running; try again shortly.")) from None
                time.sleep(0.1)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# ------------------------------------------------------------------ whose account

# A short fingerprint of the account (or key) ``route`` uses now, so a reading or a
# chosen tier applies to that account only; never the name, id or key itself.
# Returns: "" when no account is known or reading it fails.
def account_key(route: str, cwd: Path | None = None) -> str:
    who = ""
    try:
        if route == "claude-code":
            from harness.subscription import claude_signin

            acc = claude_signin.account() or {}
            who = f"{acc.get('email') or ''}|{acc.get('org') or ''}" if acc.get("email") else ""
        elif route == "chatgpt":
            from harness.subscription import store

            pub = store.public("openai")
            who = str(pub.get("email") or "") if pub.get("connected") else ""
        elif route == "kimi-code":
            from harness.subscription import kimi_signin

            acc = kimi_signin.account()
            if acc is not None:
                who = "account:" + str(acc.get("account") or "")
            else:
                from harness.runtime import provider_keys

                key, _ = provider_keys.effective_key(route)
                who = "key:" + provider_keys.fingerprint(key) if key else ""
        elif route == "glm-coding":
            from harness.subscription import glm_coding

            fp = glm_coding.fingerprint()
            who = "key:" + fp if fp else ""
        elif route == "copilot":
            from harness.subscription import copilot_signin

            acc = copilot_signin.account()
            who = "account:" + str(acc.get("account") or "") if acc else ""
    except Exception:  # noqa: BLE001 - no account known: nothing is shown as its
        who = ""
    return hashlib.sha256((f"quota:{route}:" + who).encode()).hexdigest()[:16] if who else ""


# ------------------------------------------------------------------ may it be read

# Why ``route`` may not be read now: not a subscription route, not connected or
# disconnected, turned off, restricted or unsupported, or ended (expired, another
# sign-in method, not installed, rejected).
# Returns: (code, sentence kept as its English with its saying, language.kept: the command
#   line reads the English, the card and its Refresh say it in the person's language,
#   page_view), or None when it may be read.
def refusal(route: str, cwd: Path | None = None) -> tuple[str, str] | None:
    if route not in ROUTES:
        return "unsupported", kept(saying("Haskap reads quota only for subscription "
                                          "connections."))
    from harness.providers import accounts

    r = accounts.routes(cwd=cwd).get(route)
    if r is None:
        return "unsupported", kept(saying("That connection does not exist."))
    name = r.adapter.name
    if r.disconnected or not r.connected:
        return "not_connected", kept(saying("{name} is not connected, so nothing is read.",
                                            name=name))
    if not r.switch:
        return "turned_off", kept(saying("{name} is turned off, so nothing is read.",
                                         name=name))
    if r.state in ("restricted", "unsupported"):
        return r.state, r.reason or kept(saying("{name} is not available in Haskap.", name=name))
    if r.state in ("expired", "other_method", "not_installed", "rejected"):
        return r.state, r.reason or kept(saying("{name} cannot be read now.", name=name))
    return None


# ------------------------------------------------------------------ readers

# The reader module for ``route``.
# Errors: QuotaError ``unsupported`` for another route.
def _reader(route: str):
    if route == "chatgpt":
        from harness.providers import quota_codex as m
    elif route == "claude-code":
        from harness.providers import quota_claude as m
    elif route == "kimi-code":
        from harness.providers import quota_kimi as m
    elif route == "glm-coding":
        from harness.providers import quota_zai as m
    elif route == "copilot":
        from harness.providers import quota_copilot as m
    else:
        raise QuotaError("unsupported",
                         saying("Haskap reads quota only for subscription connections."))
    return m


# Reads ``route``'s tier and quota now through its provider's metadata path and keeps
# it as the connection's one snapshot. Within ``min_interval`` of the last attempt for
# the same account (in any process) it answers from the snapshot instead.
# Returns: ``view(route)`` plus ``deduplicated``.
# Errors: QuotaError when ``refusal`` says no (nothing sent, checked before and after
#   the lock), when the lock is busy, or when the read fails (any other exception is
#   turned into QuotaError ``failed``, scrubbed); the failure is kept as the
#   snapshot's last attempt.
# Side effects: The reader's metadata requests; writes the snapshot; then
#   ``accounts.apply_usage_reading`` (its errors ignored).
def refresh(route: str, *, cwd: Path | None = None, now: float | None = None,
            min_interval: float = MIN_INTERVAL_S) -> dict:
    if (why := refusal(route, cwd)) is not None:
        raise QuotaError(*why)
    with _locked(route):
        at = time.time() if now is None else now
        snap = _read(route)
        who = account_key(route, cwd)
        last = float((snap.get("attempt") or {}).get("at") or 0)
        if snap.get("for") == who and 0 <= at - last < min_interval:
            return {**view(route, cwd=cwd, now=at), "deduplicated": True}
        # Turned off or disconnected while this waited: still nothing is sent.
        if (why := refusal(route, cwd)) is not None:
            raise QuotaError(*why)
        if snap.get("for") != who:
            snap = {}
        try:
            reading = _reader(route).read(cwd=cwd, timeout=READ_TIMEOUT_S)
        except QuotaError as exc:
            snap.update({"for": who, "attempt": {"at": at, "error": _kept_error(
                exc.code, str(exc)[:400], exc.say)}})
            _write(route, snap)
            raise
        except Exception as exc:  # noqa: BLE001 - any failure of a read is said, never raised raw
            from harness.runtime.credentials import scrub

            message = scrub(f"The read failed ({type(exc).__name__}: {exc})")[:400]
            said = saying("The read failed ({kind}: {error})", kind=type(exc).__name__,
                          error=scrub(str(exc)))
            snap.update({"for": who, "attempt": {"at": at, "error": _kept_error(
                "failed", message, said)}})
            _write(route, snap)
            raise QuotaError("failed", snap["attempt"]["error"].get("say") or message) from None
        snap.update({"for": who, "ok": {**reading, "read_at": at},
                     "attempt": {"at": at, "error": None}})
        _write(route, snap)
    # A limit the provider refused with and gave no reset time for takes the
    # reset this reading shows (``accounts.apply_usage_reading``).
    with contextlib.suppress(Exception):
        from harness.providers import accounts

        accounts.apply_usage_reading(route, cwd=cwd)
    # A tier the provider reports changes what the plan includes at once:
    # accounts.plan_limits reads it fresh (``tier``).
    return {**view(route, cwd=cwd, now=at), "deduplicated": False}


# Returns: said (a saying) when its English is english exactly, else english as it is: for a
#   reader's error whose words (a provider's, scrubbed) the saying might say otherwise.
def said_or(english: str, said: dict):
    return said if saying_text(said, english=True) == english else english


# Returns: A failed read as the snapshot keeps it: {"code", "message" (its English, at most
#   400 characters), "say" (its saying, so the card says it in the person's language later;
#   only when the message is all of it)}.
def _kept_error(code: str, message: str, said: dict | None) -> dict:
    out = {"code": code, "message": message}
    if isinstance(said, dict) and saying_text(said, english=True) == message:
        out["say"] = said
    return out


# Deletes the connection's reading (disconnected, or its account replaced); a chosen
# tier stays with its account. Lock and file errors are ignored.
def forget(route: str) -> None:
    if route not in ROUTES:
        return
    with contextlib.suppress(OSError, QuotaError), _locked(route, wait=5.0):
        _path(route).unlink(missing_ok=True)


# ------------------------------------------------------------------ the person's tier choice

# The file of tiers people chose, by route and account key.
def _tiers_path() -> Path:
    return _dir() / "tiers.json"


# The tiers a person may choose for ``route``: the catalogue's plan ladders
# (``models.yaml`` ``plans``), each name once.
def tier_choices(route: str) -> list[str]:
    from harness.catalog.enforcement import plan_ladders

    out: list[str] = []
    for names in plan_ladders(route).values():
        out += [n for n in names if n not in out]
    return out


# The {"tier", "at"} a person chose for the account ``route`` uses now, or None.
def chosen_tier(route: str, cwd: Path | None = None) -> dict | None:
    who = account_key(route, cwd)
    if not who:
        return None
    try:
        data = json.loads(_tiers_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rec = ((data.get(route) or {}) if isinstance(data, dict) else {}).get(who)
    return dict(rec) if isinstance(rec, dict) and rec.get("tier") else None


# Records which plan the account ``route`` uses now has (``""`` clears it). Only a
# tier on the catalogue's ladders; nothing is sent.
# Returns: ``chosen_tier`` afterwards.
# Errors: QuotaError ``bad_tier`` or ``not_connected``; ``busy`` through the lock.
# Side effects: Rewrites the tiers file (0600) under its lock.
def set_tier(route: str, tier: str, cwd: Path | None = None) -> dict | None:
    tier = str(tier or "").strip()
    if tier and tier not in tier_choices(route):
        raise QuotaError("bad_tier", saying("Choose one of the listed plans."))
    who = account_key(route, cwd)
    if not who:
        raise QuotaError("not_connected",
                         saying("Connect it first: the plan is kept for that account."))
    with _locked("tiers", wait=10.0):
        try:
            data = json.loads(_tiers_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        mine = dict(data.get(route) or {})
        if tier:
            mine[who] = {"tier": tier, "at": time.time()}
        else:
            mine.pop(who, None)
        data[route] = mine
        d = _dir()
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
        os.chmod(tmp, 0o600)
        file_lock.replace(tmp, _tiers_path())
    return chosen_tier(route, cwd)


# The tier the provider reported in the last valid reading for the account ``route``
# uses now, or "".
def reported_tier(route: str, cwd: Path | None = None) -> str:
    snap = _read(route)
    if not snap or snap.get("for") != account_key(route, cwd):
        return ""
    return str(((snap.get("ok") or {}).get("tier") or {}).get("name") or "")


# The account's tier and where it comes from: {"name", "source": "provider" |
# "owner" | "", "choices"}. ``recorded`` is what the sign-in recorded (Kimi's
# ``userLevelName``, Claude's subscription type, the ChatGPT plan claim). The
# provider's word wins when the catalogue knows it; otherwise the person's choice
# (source "owner").
def tier(route: str, cwd: Path | None = None, *, recorded: str = "") -> dict:
    from harness.providers import availability

    name = recorded or reported_tier(route, cwd)
    if name:
        # What the provider (its client) reports is the plan, exactly as it names it, on the
        # catalogue's ladders or not (a new tier, a team or enterprise plan): never refused or
        # replaced because Haskap's list lacks it. The ladders only order the tiers they know
        # (``known``).
        known = availability.plan_tier(route, name) is not None or not tier_choices(route)
        return {"name": name, "source": "provider", "choices": [], **({} if known else {"known": False})}
    # Not reported: the person's choice.
    mine = chosen_tier(route, cwd)
    if mine:
        return {"name": mine["tier"], "source": "owner", "at": mine.get("at"),
                "provider_name": name, "choices": tier_choices(route)}
    return {"name": "", "source": "", "provider_name": name, "choices": tier_choices(route)}


# ------------------------------------------------------------------ the view

# A Unix time as ISO 8601 UTC text, or None when absent or invalid.
def _iso(t) -> str | None:
    try:
        return datetime.fromtimestamp(float(t), UTC).isoformat().replace("+00:00", "Z") if t else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# What a provider does not report, and its one usage page (the reader's
# ``LIMITATION``).
# Errors: QuotaError through ``_reader`` for a route without a reader.
def limitation(route: str) -> dict:
    return _reader(route).LIMITATION


# The connections whose usage reading can say when a used-up plan window resets
# (the ChatGPT plan's limit comes with its reset from Codex itself).
RESET_ROUTES = ("claude-code", "kimi-code", "glm-coding", "copilot")
# Who reads, in the words a limit's reset source is said in.
READER_NAME = {"claude-code": "Claude", "kimi-code": "Kimi", "glm-coding": "Z.ai",
               "copilot": "GitHub"}


# When the plan windows the kept usage reading shows used up reset; nothing is read.
# Only a reading of the account in use now, made after ``since`` (the refusal) or
# still fresh, with at least one window at or over 100 % whose reset is ahead
# (Z.ai's ``TIME_LIMIT`` tool-call allowance does not count).
# Returns: {"reset_at" (the latest such reset), "read_at", "windows"}, or None.
def used_up_reset(route: str, *, cwd: Path | None = None, now: float | None = None,
                  since: float | None = None) -> dict | None:
    if route not in RESET_ROUTES:
        return None
    now = time.time() if now is None else now
    snap = _read(route)
    who = account_key(route, cwd)
    ok = snap.get("ok") if who and snap.get("for") == who else None
    if not isinstance(ok, dict):
        return None
    read_at = float(ok.get("read_at") or 0)
    if not (now - read_at <= STALE_AFTER_S or (since is not None and read_at >= since)):
        return None
    used = [w for w in ok.get("windows") or [] if isinstance(w, dict)
            and w.get("kind") != "TIME_LIMIT"
            and (w.get("over_limit") or float(w.get("used_percent") or 0) >= 100)
            and w.get("resets_at") and float(w["resets_at"]) > now]
    if not used:
        return None
    return {"reset_at": max(float(w["resets_at"]) for w in used), "read_at": read_at,
            "windows": [str(w.get("name") or w.get("id") or "") for w in used]}


# The kept reading of the account ``route`` uses now, from the local file only: read
# time, staleness and reasons, windows (with ISO resets), balances, settings, tier and the
# last attempt's error. It never works out the connections (``refusal``), so a limit's
# sentence (accounts.limit_reason) can read it while the connections are worked out.
# Errors: ValueError or TypeError for a kept reading whose times are not numbers.
def reading(route: str, *, cwd: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    snap = _read(route) if route in ROUTES else {}
    who = account_key(route, cwd)
    if snap.get("for") != who or not who:
        snap = {}
    ok, attempt = snap.get("ok"), snap.get("attempt") or {}
    error = attempt.get("error") if isinstance(attempt.get("error"), dict) else None
    out = {"read_at": None, "stale": False, "stale_reasons": [],
           "windows": [], "balances": [], "settings": [], "tier": None, "via": "",
           "attempted_at": attempt.get("at"), "error": error}
    if isinstance(ok, dict):
        read_at = float(ok.get("read_at") or 0)
        reasons = []
        if now - read_at > STALE_AFTER_S:
            reasons.append("old")
        if error and float(attempt.get("at") or 0) >= read_at:
            reasons.append("refresh_failed")
        if ok.get("earlier"):
            # The runtime answered from its own earlier copy (Claude Code's, up
            # to an hour old, with no date of its own).
            reasons.append("earlier_reading")
        windows = []
        for w in ok.get("windows") or []:
            reset = w.get("resets_at")
            passed = bool(reset) and float(reset) <= now
            if passed and "reset_passed" not in reasons:
                reasons.append("reset_passed")
            windows.append({**w, "resets_at": _iso(reset), "reset_passed": passed})
        out.update(read_at=read_at, stale=bool(reasons), stale_reasons=reasons,
                   windows=windows, balances=list(ok.get("balances") or []),
                   settings=list(ok.get("settings") or []), tier=ok.get("tier"),
                   via=str(ok.get("via") or ""), notes=list(ok.get("notes") or []))
    return out


# The connection's snapshot as the card shows it, from the local file only: the kept
# reading (``reading``), whether a refresh is allowed now, the limitation, and for Claude
# Code and ChatGPT the windows reported with the last request (``with_last_request``),
# kept apart.
def view(route: str, *, cwd: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    blocked = refusal(route, cwd)
    out = {"route": route, **reading(route, cwd=cwd, now=now),
           "can_refresh": blocked is None,
           "refresh_blocked": blocked[1] if blocked else "",
           "min_interval_s": MIN_INTERVAL_S,
           "limitation": limitation(route) if route in ROUTES else {}}
    # What the runtime itself reported with Haskap's last real request (Codex,
    # Claude Code), kept apart with its own time: never a read, never merged.
    from harness.providers import usage_windows

    if route in usage_windows.REPORTED_BY:
        rep = usage_windows.reported(route, now)
        out["with_last_request"] = rep if rep.get("source") == "provider" else None
    return out


# Returns: view's answer as the page shows it: why Refresh is not offered, the limitation
#   and a failed read's message in the person's language (each kept with its saying:
#   language.shown, saying_text), the failed read's saying itself left out.
def page_view(v: dict) -> dict:
    out = {**v, "refresh_blocked": shown(v.get("refresh_blocked"))}
    if isinstance(v.get("limitation"), dict) and v["limitation"].get("text"):
        out["limitation"] = {**v["limitation"], "text": shown(v["limitation"]["text"])}
    err = v.get("error")
    if isinstance(err, dict):
        say = err.get("say")
        out["error"] = {k: x for k, x in err.items() if k != "say"}
        if isinstance(say, dict):
            out["error"]["message"] = saying_text(say) or str(err.get("message") or "")
    return out
