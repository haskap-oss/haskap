# harness/runtime/key_spend_cap.py
# Purpose: The spending cap for pay-per-use keys (Settings, Models): at most so many US dollars
#   a day across every request Haskap sends on an API key, whichever run or conversation sends
#   it. A plan (a subscription) is never capped here: Haskap does not count or stop a plan's
#   use. Nothing is capped until the owner sets a cap.
# Used by: harness.runtime.proxy and its Rust (src/runtime/proxy_ask.rs), which hold() a paid request
#   before it is sent and settle() it once it is answered, harness.runtime.realtime and
#   harness.providers.search.key_search (the same for a voice's response and for a paid search),
#   harness.ui.server (GET/POST /api/key-spend-cap), tests/spending/test_key_spend_cap.py.
#
# The cap is kept in <config dir>/key-spend-cap.json: {"version": 1, "usd_per_day": <number or
# null>, "saved_at"}. The day's spending is kept in <data dir>/spend/<YYYY-MM-DD>.json (the
# local calendar day): {"day", "usd", "requests"}, each request's cost added once its answer is
# priced (its reservation when the answer reported no usage).
#
# A request is refused before it is sent when what was spent today plus the most it can cost
# would pass the cap. While a cap is set each request on its way is held at that most
# (<data dir>/spend/in-flight.json: {<hold>: {"usd", "pid", "start", "boot"}}, whose it is by its
# process), and the check and the hold are made together under one lock, across every process: so
# requests at once cannot pass the cap together. Held is not spent: what Settings shows is without it,
# and a request that finds room for itself but for what others are held at waits until they cost what
# they cost. What a process that has ended still held is let go of. A paid web search is held at an
# estimate of its cost, so the one that reports more than that can end slightly past the cap, after
# which the next is not sent.
#
# A cap file that cannot be read caps at $0 (nothing is sent on a key until it is saved again); a
# day's record that cannot be read, or the requests on their way, refuses while a cap is set. A day's
# record is never written over then (what an answer then costs is not added to it); the requests on
# their way are, when the cap is saved again. Without a cap nothing is held, and a request writes once.
# Reading or saving sends nothing to any provider.

from __future__ import annotations

import contextlib
import json
import math
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from harness.platform import native
from harness.runtime import private_json
from harness.ui.words import tr

NAME = "key-spend-cap.json"
LOCK = "key-spend-cap.lock"
DAY_LOCK = "key-spend-day.lock"
IN_FLIGHT = "in-flight.json"
MAX_USD = 100000.0
LABEL = "Spending cap for pay-per-use keys"
# How long a request waits for room before it looks again (another process tells nobody when it settles).
WAIT_S = 0.25

# The holds this process has in flight, and what those that wait for room are told by when one ends.
_ours: set[str] = set()
_settled = threading.Condition()


# What gathers the holds and the settlings asked for at once (src/runtime/rounds.rs of the native library).
_ROUNDS = native.part("rounds").Rounds()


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
            return {"ok": False, "error": tr("Give the cap as a number of US dollars, or leave it empty.")}
        if isinstance(usd, bool) or not math.isfinite(value) or not 0 <= value <= MAX_USD:
            return {"ok": False, "error": tr("The cap must be from $0 to ${max} a day.",
                                                  max=f"{MAX_USD:,.0f}")}
        value = round(value, 2)
    with private_json.locked(LOCK):
        private_json.write_json(_path(), {"version": 1, "usd_per_day": value,
                                          "saved_at": time.time()})
    with private_json.locked(DAY_LOCK):
        try:
            _in_flight()
        except ValueError:
            (_day_dir() / IN_FLIGHT).unlink(missing_ok=True)
    return {"ok": True, "cap": view()}


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


# Returns: What was spent on keys on ``day`` (today by default), in US dollars.
# Errors: OSError or ValueError when the day's record exists and cannot be read.
def spent(day: str = "") -> float:
    return _record(day or _today())[0]


# Returns: What was spent on keys on ``day``, and in how many requests. Errors: spent's.
def _record(day: str) -> tuple[float, int]:
    p = _day_dir() / f"{day}.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0.0, 0
    usd = doc.get("usd") if isinstance(doc, dict) else None
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) \
            or usd < 0:
        raise ValueError(f"the spending record {p.name} cannot be read")
    try:
        had = int(doc.get("requests") or 0)
    except (TypeError, ValueError, OverflowError):
        had = 0
    return float(usd), had


# Adds ``usd`` (a request's cost) to today's spending. Never raises: a record that cannot be
# written is passed over (the request was already answered).
def add(usd: float | None) -> None:
    try:
        usd = float(usd or 0.0)
    except (TypeError, ValueError):
        return
    if not math.isfinite(usd) or not usd > 0:
        return          # a NaN is not > 0 either; an infinity is not a cost
    with contextlib.suppress(Exception):
        _change(_Settling("", usd))


# Returns: What requests on their way are held at: {hold: {"usd", "pid", "start", "boot"}}, without
#   those of a process that has ended; DAY_LOCK is held.
# Errors: OSError or ValueError when they cannot be read.
def _in_flight() -> dict[str, dict]:
    from harness.runtime import run_control

    try:
        doc = json.loads((_day_dir() / IN_FLIGHT).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    held, lives = {}, {}
    try:
        for key, h in doc.items():
            whose = run_control.Identity(int(h["pid"]), str(h["start"]), str(h["boot"]))
            if not 0 <= h["usd"] < math.inf:
                raise ValueError
            if whose not in lives:
                lives[whose] = whose.pid == os.getpid() or run_control.alive(whose)
            if lives[whose] and (whose.pid != os.getpid() or key in _ours):
                held[key] = h
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError(f"the record {IN_FLIGHT} cannot be read") from None
    return held


# Holds ``usd``, the most a request can cost, under the day's cap until it is settled: the check
# and the hold are made together, across every process. Where only what other requests are held at is in
# the way it waits for them, as long as ``stop`` returns "" (else why it is not to be sent any more, or
# waits no longer here).
# Inputs: ``estimate`` as refusal's: such a cost must be a number of dollars, cap or no cap.
# Returns: (the hold, "" when nothing needs one: no cap, or it costs nothing), "") or (None, why it may
#   not be sent: as refusal, or stop's).
def hold(usd: float | None, estimate: bool = True,
         stop: Callable[[], str] = lambda: "") -> tuple[str | None, str]:
    try:
        amount = None if usd is None else float(usd)
    except (TypeError, ValueError):
        amount = None
    if amount is not None and not math.isfinite(amount):
        amount = None
    if amount is None or amount < 0:
        why = refusal(amount, estimate)
        if estimate and not why:
            why = "this search's cost cannot be estimated; not sent"
        return (None, why) if why else ("", "")
    why = refusal(amount, estimate)
    if why:
        return None, why
    if amount == 0 or current()["usd_per_day"] is None:
        return "", ""
    while True:
        try:
            told = _change(_Holding(amount, estimate))
        except (OSError, ValueError):
            return None, UNREADABLE
        if told != NO_ROOM:
            return told
        why = stop()
        if not why:
            with _settled:
                _settled.wait(WAIT_S)
            why = stop()
        if why:
            return None, why


# Ends a hold: adds what its request cost (``usd``; nothing when it was not sent) to today's
# spending in place of it. A cost that is no number of dollars counts as it was held. "" and None hold
# nothing: the cost is added alone. A hold that was settled is left as it is. Never raises.
def settle(held: str | None, usd: float | None) -> None:
    if not held:
        add(usd)
        return
    try:
        cost = float(usd or 0.0)
    except (TypeError, ValueError):
        cost = math.nan
    with contextlib.suppress(Exception):
        _change(_Settling(held, cost))
    _ours.discard(held)
    with _settled:
        _settled.notify_all()


# A hold of ``usd`` that is asked for (hold), and the end of hold ``key`` ("": there was none) whose request cost
# ``usd`` (settle, add).
@dataclass(frozen=True)
class _Holding:
    usd: float
    estimate: bool


@dataclass(frozen=True)
class _Settling:
    key: str
    usd: float


# What a hold is told when only what others are held at is in its way.
NO_ROOM: tuple[None, str] = (None, "")


# Makes ``change`` with those asked for by other threads meanwhile. Returns: What it is told (_round).
# Errors: _round's.
def _change(change: _Holding | _Settling) -> tuple[str | None, str]:
    return _ROUNDS.change(f"{private_json.config_dir()}\n{_day_dir()}", change, _round)


# Makes ``changes`` to today's spending and to what is in flight, as if each came alone, in their order, under
# DAY_LOCK; each file is written once. A day's record that cannot be read is left as it is, never written over from
# $0, so refusal keeps refusing while a cap is set.
# Returns: What each is told: a hold what hold() returns, or NO_ROOM; a settling nothing of use.
# Errors: OSError where the lock cannot be taken: nothing is changed.
def _round(changes: list[_Holding | _Settling]) -> list[tuple[str | None, str]]:
    told, made = [], []
    with private_json.locked(DAY_LOCK):
        day = _today()
        try:
            usd, requests = _record(day)
        except (OSError, ValueError):
            usd = requests = None
        flying, holding = None, any(isinstance(c, _Holding) for c in changes)
        if holding or any(c.key for c in changes):
            with contextlib.suppress(OSError, ValueError):
                flying = _in_flight()
        cap, counted, ended = current() if holding else {}, 0, False
        for c in changes:
            if isinstance(c, _Holding):
                now = _hold(c, cap, usd, flying)
                if now[0]:
                    made.append(len(told))
                told.append(now)
                continue
            told.append(("", ""))
            cost = c.usd
            if c.key:
                if c.key not in _ours:
                    continue
                _ours.discard(c.key)
                was = (flying or {}).pop(c.key, None)
                ended = ended or was is not None
                if not math.isfinite(cost):
                    cost = was["usd"] if was else 0.0
            # (Never a total that is no number: it would read back as $0 spent.)
            if cost > 0 and usd is not None and math.isfinite(usd + cost):
                usd, counted = round(max(0.0, usd + cost), 6), counted + 1
        # (A request is counted before it is let go of: in between it counts twice, never not at all.)
        if counted:
            with contextlib.suppress(OSError, ValueError):
                private_json.write_json(_day_dir() / f"{day}.json",
                                        {"day": day, "usd": usd, "requests": requests + counted})
        if made or ended:
            try:
                private_json.write_json(_day_dir() / IN_FLIGHT, flying)
                _ours.update(told[i][0] for i in made)
            except (OSError, ValueError):
                for i in made:
                    told[i] = (None, UNREADABLE)
    return told


# Adds hold ``c`` to those in ``flying`` where the cap has room for it beside ``usd``, what was spent today (each
# None: it cannot be read). Returns: What _round tells it.
def _hold(c: _Holding, cap: dict, usd: float | None, flying: dict[str, dict] | None) -> tuple[str | None, str]:
    from harness.runtime import run_control

    limit = cap["usd_per_day"]
    if limit is None:
        return "", ""
    why = _over(cap, usd, c.usd, c.estimate)
    if why:
        return None, why
    me = run_control.identify(os.getpid())
    if flying is None or me is None:        # (or this process cannot be told from another)
        return None, UNREADABLE
    if usd + sum(h["usd"] for h in flying.values()) + c.usd > limit + 1e-9:
        return NO_ROOM
    key = secrets.token_hex(8)
    flying[key] = {"usd": c.usd, "pid": me.pid, "start": me.start, "boot": me.boot}
    return key, ""


# Why nothing is sent while what the cap is checked against cannot be read.
UNREADABLE = ("today's spending on keys could not be read, so the spending cap for pay-per-use "
              "keys cannot be checked; not sent")


# Returns: Why a paid request that may cost up to ``worst_usd`` may not be sent now (one
#   sentence), or "" when it may. ``worst_usd`` None is a cost that cannot be bounded.
#   ``estimate``: it is what the request is expected to cost (a paid search), not its most.
def refusal(worst_usd: float | None, estimate: bool = False) -> str:
    cap = current()
    if cap["usd_per_day"] is None:
        return ""
    try:
        today = spent()
    except (OSError, ValueError):
        today = None
    return _over(cap, today, worst_usd, estimate)


# Returns: refusal's answer under the cap ``cap``, with ``today`` spent (None: it cannot be read).
def _over(cap: dict, today: float | None, worst_usd: float | None, estimate: bool) -> str:
    limit = cap["usd_per_day"]
    if limit is None:
        return ""
    if cap["problem"]:
        return cap["problem"].rstrip(".") + "; not sent"
    if today is None:
        return UNREADABLE
    try:
        worst = None if worst_usd is None else float(worst_usd)
    except (TypeError, ValueError):
        worst = None
    if worst is not None and not math.isfinite(worst):
        worst = None     # a NaN or an infinity bounds nothing: as unbounded, below
    if worst is not None and worst <= 0:
        return ""        # it costs nothing (a local server): nothing to cap
    if worst is None:
        return (f"this request's cost cannot be bounded, and pay-per-use keys are capped at "
                f"${limit:,.2f} a day; not sent")
    if today + worst > limit + 1e-9:
        return (f"the spending cap for pay-per-use keys (${limit:,.2f} a day) would be passed: "
                f"${today:,.2f} spent today and this "
                + ("search is expected to cost about " if estimate else
                   "request could cost up to ") +
                f"${worst:,.2f}; not sent. Raise the cap in Settings, Models, or wait "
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
