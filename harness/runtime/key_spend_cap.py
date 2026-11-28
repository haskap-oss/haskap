# harness/runtime/key_spend_cap.py
# Purpose: The spending cap for pay-per-use keys (Settings, Models): at most so many US dollars
#   a day across every request Haskap sends on an API key, whichever run or conversation sends
#   it. A plan (a subscription) is never capped here: Haskap does not count or stop a plan's
#   use. Nothing is capped until the owner sets a cap.
# Used by: harness.runtime.proxy (_admit asks refusal() before a paid request is sent;
#   _reconcile adds its cost with add()), harness.ui.server (GET/POST /api/key-spend-cap),
#   tests/spending/test_key_spend_cap.py.
#
# The cap is kept in <config dir>/key-spend-cap.json: {"version": 1, "usd_per_day": <number or
# null>, "saved_at"}. The day's spending is kept in <data dir>/spend/<YYYY-MM-DD>.json (the
# local calendar day): {"day", "usd", "requests"}, each request's cost added once its answer is
# priced (its reservation when the answer reported no usage). A request is refused before it
# is sent when what was spent today plus the most it can cost would pass the cap, so the cap
# is never passed by a request Haskap admitted alone; requests admitted at the same moment in
# different runs are each checked against what was spent, so together they can go past it by
# at most their own bounds. A paid web search (harness.providers.search.key_search) is different:
# it holds an estimate of its cost (hold), counted in the day's spending at once, so searches at
# once are checked against each other; it is charged what its answer reports in place of that
# (settle), and the one that reports more than its estimate can end slightly past the cap, after
# which the next is not sent. A cap file that cannot be read caps at $0 (nothing is sent on a key
# until it is saved again); a day's record that cannot be read refuses while a cap is set, and
# is never written over (what an answer then costs is not added to it).
# Reading or saving sends nothing to any provider.

from __future__ import annotations

import contextlib
import json
import math
import time
from datetime import datetime
from pathlib import Path

from harness.runtime import private_json

NAME = "key-spend-cap.json"
LOCK = "key-spend-cap.lock"
DAY_LOCK = "key-spend-day.lock"
MAX_USD = 100000.0
LABEL = "Spending cap for pay-per-use keys"


def _path() -> Path:
    return private_json.config_dir() / NAME


# Returns: The folder the day's spending is kept in.
def _day_dir() -> Path:
    from harness import paths

    return paths.data_dir() / "spend"


# Returns: The cap now: {"usd_per_day" (a number, or None for no cap), "problem" (a saved value
#   that could not be used, said in words, or "")}. A file that cannot be read caps at 0.
def current() -> dict:
    try:
        raw = _path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"usd_per_day": None, "problem": ""}
    except OSError:
        return {"usd_per_day": 0.0, "problem": "The saved spending cap could not be read, so "
                                               "nothing is spent on a key until it is saved again."}
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    v = doc.get("usd_per_day") if isinstance(doc, dict) else "bad"
    if v is None:
        return {"usd_per_day": None, "problem": ""}
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) \
            or not 0 <= float(v) <= MAX_USD:
        return {"usd_per_day": 0.0, "problem": "The saved spending cap could not be used, so "
                                               "nothing is spent on a key until it is saved again."}
    return {"usd_per_day": float(v), "problem": ""}


# Saves the cap: ``usd`` US dollars a day (0 or more), or None (or "") for no cap.
# Returns: {"ok": True, "cap": view()} or {"ok": False, "error"} with nothing written.
def save(usd) -> dict:
    if usd in (None, ""):
        value = None
    else:
        try:
            value = float(usd)
        except (TypeError, ValueError):
            return {"ok": False, "error": "Give the cap as a number of US dollars, or leave it empty."}
        if isinstance(usd, bool) or not math.isfinite(value) or not 0 <= value <= MAX_USD:
            return {"ok": False, "error": f"The cap must be from $0 to ${MAX_USD:,.0f} a day."}
        value = round(value, 2)
    with private_json.locked(LOCK):
        private_json.write_json(_path(), {"version": 1, "usd_per_day": value,
                                          "saved_at": time.time()})
    return {"ok": True, "cap": view()}


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


# Returns: What was spent on keys on ``day`` (today by default), in US dollars.
# Errors: OSError or ValueError when the day's record exists and cannot be read.
def spent(day: str = "") -> float:
    p = _day_dir() / f"{day or _today()}.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0.0
    usd = doc.get("usd") if isinstance(doc, dict) else None
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) \
            or usd < 0:
        raise ValueError(f"the spending record {p.name} cannot be read")
    return float(usd)


# Adds ``usd`` (a request's cost) to today's spending. Never raises: a record that cannot be
# written is passed over (the request was already answered).
def add(usd: float | None) -> None:
    try:
        usd = float(usd or 0.0)
    except (TypeError, ValueError):
        return
    if not usd > 0:
        return
    with contextlib.suppress(Exception), private_json.locked(DAY_LOCK):
        _count(_today(), usd, 1)


# Holds ``usd`` (a paid search's estimate) of the day's cap: counted in today's spending until it is
# settled, the check and the count made together, across every process.
# Returns: ((day, usd), "") or (None, why it may not be sent: as refusal).
def hold(usd: float | None) -> tuple[tuple[str, float] | None, str]:
    if usd is None:
        return None, refusal(None) or "this search's cost cannot be estimated; not sent"
    with private_json.locked(DAY_LOCK):
        why = refusal(usd, estimate=True)
        if why:
            return None, why
        day = _today()
        _count(day, float(usd), 1)
    return (day, float(usd)), ""


# Puts what a held search cost (``usd``) in place of what it held. Never raises.
def settle(held: tuple[str, float] | None, usd: float | None) -> None:
    if not held:
        return
    with contextlib.suppress(Exception), private_json.locked(DAY_LOCK):
        _count(held[0], float(usd or 0.0) - held[1], 0)


# Adds ``usd`` and ``n`` requests to the record of ``day``; DAY_LOCK is held.
# Errors: OSError or ValueError when the day's record exists and cannot be read (spent): it is
#   left as it is, never written over from $0, so refusal keeps refusing while a cap is set
#   (add and settle pass the error over).
def _count(day: str, usd: float, n: int) -> None:
    p = _day_dir() / f"{day}.json"
    before = spent(day)
    try:
        had = int((json.loads(p.read_text(encoding="utf-8")) or {}).get("requests") or 0)
    except (OSError, ValueError, AttributeError):
        had = 0
    private_json.write_json(p, {"day": day, "usd": round(max(0.0, before + usd), 6),
                                "requests": had + n})


# Returns: Why a paid request that may cost up to ``worst_usd`` may not be sent now (one
#   sentence), or "" when it may. ``worst_usd`` None is a cost that cannot be bounded.
#   ``estimate``: it is what the request is expected to cost (a paid search), not its most.
def refusal(worst_usd: float | None, estimate: bool = False) -> str:
    cap = current()
    limit = cap["usd_per_day"]
    if limit is None:
        return ""
    if cap["problem"]:
        return cap["problem"].rstrip(".") + "; not sent"
    try:
        today = spent()
    except (OSError, ValueError):
        return ("today's spending on keys could not be read, so the spending cap for pay-per-use "
                "keys cannot be checked; not sent")
    if worst_usd is not None and float(worst_usd) <= 0:
        return ""        # it costs nothing (a local server): nothing to cap
    if worst_usd is None:
        return (f"this request's cost cannot be bounded, and pay-per-use keys are capped at "
                f"${limit:,.2f} a day; not sent")
    if today + float(worst_usd) > limit + 1e-9:
        return (f"the spending cap for pay-per-use keys (${limit:,.2f} a day) would be passed: "
                f"${today:,.2f} spent today and this "
                + ("search is expected to cost about " if estimate else
                   "request could cost up to ") +
                f"${float(worst_usd):,.2f}; not sent. Raise the cap in Settings, Models, or wait "
                "until tomorrow")
    return ""


# Returns: What Settings shows: {"usd_per_day", "spent_today" (None when unreadable), "day",
#   "problem"}.
def view() -> dict:
    cap = current()
    try:
        today = spent()
    except (OSError, ValueError):
        today = None
    return {"usd_per_day": cap["usd_per_day"], "spent_today": today, "day": _today(),
            "problem": cap["problem"]}


__all__ = ("LABEL", "MAX_USD", "add", "current", "hold", "refusal", "save", "settle", "spent",
           "view")
