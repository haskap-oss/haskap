# harness/entries/services.py
# Purpose: The long-lived services of installed catalog entries (an entry point with
#   `service: true`, Hermes Agent's messaging gateway), run by Haskap on their own: one runs
#   whenever what it needs is there (at least one of its accounts connected with who may use it
#   chosen, manifest service_accounts; and a connection it works on), starts when Haskap starts,
#   is started again when it stops unexpectedly (a capped backoff, and a plain notice after
#   repeated failures), and is started again with the new set when an account is connected,
#   changed or disconnected. The person turns it off with one button on its entry's page, and it
#   stays off, across restarts too, until they turn it on. Each run of it is an ordinary run
#   started as any run from an entry's page is (harness.ui.host_runs.start): its sandbox, its
#   grant, Haskap's check before each command, the approval mode (what always asks waits for the
#   person on the run's page: its question panel, and a corner notification while they are
#   away; nothing answers it for them), its spending limit and its Activity. The limit is the
#   service's own, across all its runs: each run is given what is left of it, and at the limit
#   it pauses and says so until the person raises it (then that run resumes).
# Used by: harness.ui.server (UIState's run-control loop: tick every scan),
#   harness.ui.entry_setup_routes (an entry's Setup: status, Turn off or on, the limit; the
#   corner notifications' feed), tests/entries/test_entry_services.py,
#   tests/ui/test_entry_service_ui.py.
#
# Kept in <config dir>/entry-services.json (the person's choices):
#     {"version": 1, "services": {"<entry>/<point>": {"on": bool, "max_usd": number}}}
# and, per service, <state dir>/entry-services/<entry>--<point>.json (what Haskap did): its runs
# (newest last), what each spent, the accounts' digest its run started with, the run it stopped
# and why, its failures in a row and when it tries again, and its recent events
# ([{"at", "kind", "words", "run"}]; kinds: answering, stopped, off, limit, failing, asking,
# problem), which its page lists and the page's corner notifications show.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

NAME = "entry-services.json"
LOCK = "entry-services.lock"
FOLDER = "entry-services"
# A service's spending limit until the person sets one (US dollars, across its runs).
DEFAULT_USD = 5.0
MAX_USD = 1000.0
# How long it waits before starting again after each failure in a row (seconds; the last is
# the cap), and after how many failures in a row it says so plainly.
BACKOFF = (10, 30, 60, 120, 300)
NOTICE_AFTER = 3
# A run that stayed up this long clears the failures before it.
STEADY_S = 600
MAX_EVENTS = 40
MAX_RUNS = 200
# Events the corner notifications show (the others are listed on its page only); "skipped" and
# "finished" are a scheduled entry point's (harness.entries.schedules).
NOTIFY = ("answering", "stopped", "off", "limit", "failing", "asking", "skipped")

# Serialises a tick and the person's changes (one process; the files' own lock serialises
# writers across processes).
_LOCK = threading.RLock()
# The services this process has looked at since it started: a run that ended before then is
# not a failure (Haskap was not running), and its next start is at once.
_SEEN: set[str] = set()


def _key(entry_id: str, point: str) -> str:
    return f"{entry_id}/{point}"


# ------------------------------------------------------------------ the person's choices

def _settings_doc() -> dict:
    from harness.runtime import private_json

    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The person's choices for ``entry_id``'s service ``point``: {"on" (True unless they
#   turned it off), "max_usd" (its spending limit across its runs)}.
def choice(entry_id: str, point: str) -> dict:
    from harness.runtime import private_json

    got = ((_settings_doc().get("services") or {}).get(_key(entry_id, point)) or {})
    got = got if isinstance(got, dict) else {}
    usd = private_json.number(got.get("max_usd"))
    return {"on": got.get("on") is not False,
            "max_usd": usd if 0 < usd <= MAX_USD else DEFAULT_USD}


# Saves ``on`` and/or ``max_usd`` for the service. Errors: ValueError for a value it cannot use.
def save_choice(entry_id: str, point: str, *, on=None, max_usd=None) -> dict:
    from harness.runtime import private_json

    if on is not None and not isinstance(on, bool):
        raise ValueError("say whether it is on or off")
    if max_usd is not None:
        try:
            max_usd = float(max_usd)
        except (TypeError, ValueError):
            raise ValueError("give the spending limit as a number of US dollars") from None
        if not 0 < max_usd <= MAX_USD:
            raise ValueError(f"the spending limit must be more than $0 and at most "
                             f"${MAX_USD:.0f}")
    with private_json.locked(LOCK):
        doc = _settings_doc()
        services = doc.get("services") if isinstance(doc.get("services"), dict) else {}
        mine = dict(services.get(_key(entry_id, point)) or {})
        if on is not None:
            mine["on"] = on
        if max_usd is not None:
            mine["max_usd"] = round(max_usd, 2)
        mine["changed_at"] = time.time()
        private_json.write_json(private_json.config_dir() / NAME, {
            "version": 1, "services": {**services, _key(entry_id, point): mine}})
    return choice(entry_id, point)


# ------------------------------------------------------------------ what Haskap did

def _state_path(entry_id: str, point: str) -> Path:
    from harness import paths

    return paths.state_dir() / FOLDER / f"{entry_id}--{point}.json"


def _load(entry_id: str, point: str) -> dict:
    try:
        doc = json.loads(_state_path(entry_id, point).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    for k, empty in (("runs", []), ("spent", {}), ("stopping", {}), ("asked", []),
                     ("events", [])):
        if not isinstance(doc.get(k), type(empty)):
            doc[k] = empty
    return doc


def _save(entry_id: str, point: str, doc: dict) -> None:
    from harness.runtime import private_json

    doc["runs"] = doc["runs"][-MAX_RUNS:]
    doc["spent"] = {r: v for r, v in doc["spent"].items() if r in doc["runs"]}
    doc["asked"] = doc["asked"][-100:]
    doc["events"] = doc["events"][-MAX_EVENTS:]
    private_json.write_json(_state_path(entry_id, point), doc)


def _event(doc: dict, kind: str, words: str, run: str = "", now: float | None = None) -> None:
    doc["events"].append({"at": time.time() if now is None else now, "kind": kind,
                          "words": words, "run": run})


# ------------------------------------------------------------------ what it needs

# Returns: Every installed entry's services: [(entry, entry point)].
def services() -> list[tuple]:
    from harness.entries import registry, setup

    out = []
    for e in registry.entries().values():
        points = [p for p in e.manifest.entry_points if getattr(p, "service", False)]
        if points and setup._installed(e):
            out += [(e, p) for p in points]
    return out


# Returns: Every installed entry's entry points that run in the background on their own and
#   keep a record here: its services and its scheduled entry point: [(entry, entry point)].
def background() -> list[tuple]:
    from harness.entries import registry, setup

    out = []
    for e in registry.entries().values():
        points = [p for p in e.manifest.entry_points
                  if getattr(p, "service", False) or getattr(p, "scheduled", False)]
        if points and setup._installed(e):
            out += [(e, p) for p in points]
    return out


# Returns: What a person calls service ``point`` ("messaging gateway"; its id when not said).
def service_name(point) -> str:
    return getattr(point, "service_name", "") or point.id


# Returns: The service's name as its words say it ("Hermes" for Hermes Agent).
def short_name(entry) -> str:
    name = entry.manifest.name
    return name[:-len(" Agent")] if name.endswith(" Agent") and len(name) > 6 else name


# Returns: Its accounts' place ("Telegram" for "Telegram bot").
def _platform(name: str) -> str:
    import re

    if not name:
        return name
    # Its account's name without what it is ("Telegram bot", "Slack app", "SMS (Twilio)"),
    # whole otherwise ("Google Chat", "Microsoft Teams", "WhatsApp Business").
    short = re.sub(r"\s*\([^)]*\)", "", name).strip()
    return re.sub(r"\s+(bot|app|account)$", "", short, flags=re.I).strip() or name


# Returns: ``items`` listed with ``last``, or, past four, the first three and how many more
#   ("Telegram, Discord, Slack or one of 23 more").
def listed_short(items, last: str = "or") -> str:
    items = [str(x) for x in items if x]
    if len(items) <= 4:
        return listed(items, last)
    return f"{', '.join(items[:3])} {last} one of {len(items) - 3} more"


# Returns: ``items`` as a person lists them: "A", "A and B", "A, B and C" (``last`` the word).
def listed(items, last: str = "and") -> str:
    items = [str(x) for x in items if x]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {last} " + items[-1]


# Returns: What the service needs and has: {"accounts": [{"id", "name", "platform", "state":
#   ready | who | none, "who": [ids]}], "ready": [platforms ready], "who": [platforms set up
#   with nobody allowed], "met" (it can run), "fingerprint" (the ready accounts' digest)}.
def needs(entry, point) -> dict:
    from harness.entries import accounts

    rows = []
    for a in accounts.status(list(point.service_accounts)) if point.service_accounts else []:
        state = "ready" if a["connected"] else "who" if a.get("needs_who") else "none"
        rows.append({"id": a["id"], "name": a["name"], "platform": _platform(a["name"]),
                     "state": state, "who": list(a.get("who") or [])})
    ready = [r["platform"] for r in rows if r["state"] == "ready"]
    return {"accounts": rows, "ready": ready,
            "who": [r["platform"] for r in rows if r["state"] == "who"],
            "met": bool(ready) or not point.service_accounts,
            "fingerprint": accounts.fingerprint(point.service_accounts)}


# ------------------------------------------------------------------ runs

def _describe(state, run_id: str) -> dict | None:
    from harness.ui import host_runs

    if not run_id:
        return None
    try:
        return host_runs._describe(host_runs.root_of(state) / run_id)
    except Exception:  # noqa: BLE001 - a run that cannot be read is not running
        return None


def _at_limit(d: dict | None) -> bool:
    st = (d or {}).get("status") or {}
    return bool(d) and d.get("state") == "paused" and st.get("reason") == "budget"


def _spent(doc: dict) -> float:
    total = 0.0
    for v in doc["spent"].values():
        try:
            total += float(v)
        except (TypeError, ValueError):
            continue
    return round(total, 4)


# Returns: The ids of what the run waits on the person for now: its entry's questions and its
#   browser's approval (harness.entries.ask_person, harness.entries.browser_approval), with the
#   words of each: [(id, words)].
def _waiting_on(state, run_id: str) -> list[tuple[str, str]]:
    from harness.ui import host_runs

    folder = host_runs.root_of(state) / run_id
    out = []
    try:
        for q in host_runs.asking_of(folder):
            out.append((q["id"], q["question"]))
        b = host_runs.browser_approval_of(folder)
        if b:
            out.append(("browser-" + b["id"], b["question"] or b["what"]))
    except Exception:  # noqa: BLE001 - what cannot be read waits on no one here
        return []
    return out


def _backoff(failures: int) -> int:
    return BACKOFF[min(max(failures, 1), len(BACKOFF)) - 1]


def _wait_words(seconds: float) -> str:
    s = max(1, round(seconds))
    return f"{s} s" if s < 60 else f"{round(s / 60)} min"


# Stops run ``run_id`` of the service (its process tree, as Stop does), remembering why so its
# end is not taken for a failure. Returns: whether it was asked to stop.
def _stop(state, doc: dict, run_id: str, why: str) -> bool:
    from harness.ui import host_runs

    doc["stopping"] = {run_id: why}
    try:
        code, _got = host_runs.stop(state, run_id)
    except Exception:  # noqa: BLE001 - said in its events; the next tick tries again
        code = 500
    return code < 300


# ------------------------------------------------------------------ the tick

# Looks at every installed entry's services and does what each needs now (see the header).
# Returns: [(key, what it did)] for the tests and the log.
def tick(state, now: float | None = None) -> list[tuple[str, str]]:
    out = []
    for e, p in services():
        try:
            did = tick_one(state, e, p, now)
        except Exception as exc:  # noqa: BLE001 - the next tick tries again
            did = f"error: {type(exc).__name__}: {exc}"
        if did:
            out.append((_key(e.id, p.id), did))
    return out


# Does what service ``point`` of ``entry`` needs now. Returns: what it did ("" for nothing).
def tick_one(state, entry, point, now: float | None = None) -> str:
    with _LOCK:
        doc = _load(entry.id, point.id)
        did = _tick(state, entry, point, doc, time.time() if now is None else now)
        _save(entry.id, point.id, doc)
        return did


def _tick(state, entry, point, doc: dict, now: float) -> str:
    key = _key(entry.id, point.id)
    name = short_name(entry)
    first = key not in _SEEN
    _SEEN.add(key)
    want = choice(entry.id, point.id)
    need = needs(entry, point)
    latest = doc["runs"][-1] if doc["runs"] else ""
    d = _describe(state, latest)
    if d is not None and d.get("spent_usd") is not None:
        doc["spent"][latest] = d["spent_usd"]
    where = listed(need["ready"])
    if d is not None and d.get("state") == "running":
        if doc.get("announced") != latest:
            doc["announced"] = latest
            _event(doc, "answering", f"{name} is answering" + (f" on {where}." if where
                                                                 else "."), latest, now)
        if not want["on"]:
            if doc["stopping"].get(latest) != "off":
                _stop(state, doc, latest, "off")
                _event(doc, "off", f"You turned {name} off. It stays off until you turn it on.",
                       latest, now)
            return "stopping: off"
        if not need["met"]:
            if doc["stopping"].get(latest) != "needs":
                _stop(state, doc, latest, "needs")
                _event(doc, "stopped", f"{name} stopped answering: no bot it may answer on "
                                       "is connected now.", latest, now)
            return "stopping: needs"
        if need["fingerprint"] != doc.get("set"):
            if doc["stopping"].get(latest) != "changed":
                _stop(state, doc, latest, "changed")
                _event(doc, "problem", f"Your bots changed: {name} starts again with "
                                       f"{where or 'them'}.", latest, now)
            return "stopping: changed"
        if now - float(doc.get("started_at") or now) >= STEADY_S:
            doc["failures"] = 0
        for qid, words in _waiting_on(state, latest):
            if qid not in doc["asked"]:
                doc["asked"].append(qid)
                _event(doc, "asking", f"{name} is waiting for your answer: "
                                      f"{' '.join(str(words).split())[:160]}", latest, now)
        return ""
    # Not running: how its last run ended, once.
    if latest and doc.get("handled") != latest and not _at_limit(d):
        why = doc["stopping"].get(latest)
        if why or first:
            # Stopped by Haskap (turned off, its bots changed), or ended while Haskap was not
            # running: not a failure, and the next start is at once.
            doc["next_try"] = 0
        else:
            doc["failures"] = int(doc.get("failures") or 0) + 1
            wait = _backoff(doc["failures"])
            doc["next_try"] = now + wait
            detail = str(((d or {}).get("status") or {}).get("detail") or "")
            _event(doc, "stopped", f"{name} stopped unexpectedly"
                   + (f" ({detail[:160]})" if detail else "")
                   + f". Haskap starts it again in {_wait_words(wait)}.", latest, now)
            if doc["failures"] >= NOTICE_AFTER:
                _event(doc, "failing", f"{name} has stopped {doc['failures']} times in a row. "
                       f"Haskap keeps trying, at most every {_wait_words(BACKOFF[-1])}. Open "
                       "its last run to see why.", latest, now)
        doc["handled"] = latest
    if not want["on"] or not need["met"]:
        return ""
    spent = _spent(doc)
    left = round(want["max_usd"] - spent, 2)
    if _at_limit(d):
        if doc.get("limit_said") != latest:
            doc["limit_said"] = latest
            _event(doc, "limit", f"{name} paused at its ${want['max_usd']:.2f} spending limit "
                                 f"(${spent:.2f} spent). Raise the limit to let it answer "
                                 "again.", latest, now)
        if left < 0.01:
            return ""
        # The limit was raised: that run goes on with what is left.
        from harness.ui import host_runs

        run_spent = float(d.get("spent_usd") or 0)
        code, got = host_runs.resume(state, latest, {"max_usd": round(run_spent + left, 2)})
        if code >= 300:
            _event(doc, "problem", f"{name} could not go on: {got.get('error')}", latest, now)
            return "resume refused"
        doc["started_at"] = now
        doc["announced"] = ""
        doc["handled"] = ""
        return "resumed"
    if left < 0.01:
        if doc.get("limit_said") != f"total:{want['max_usd']}":
            doc["limit_said"] = f"total:{want['max_usd']}"
            _event(doc, "limit", f"{name} reached its ${want['max_usd']:.2f} spending limit. "
                                 "Raise the limit to let it answer again.", latest, now)
        return ""
    if now < float(doc.get("next_try") or 0):
        return ""
    from harness.entries import schedules
    from harness.ui import host_runs

    model = schedules._model_for(state, entry.id)
    if not model:
        doc["why_not"] = "model"
        return ""
    n = len(doc["runs"]) + 1
    code, got = host_runs.start(state, entry.id, {
        "entry_point": point.id, "model": model, "works_on": "nothing", "purpose": "service",
        "max_usd": left, "request_id": f"service-{entry.id}-{point.id}-{n}-{int(now)}"})
    if code >= 300 or not got.get("run_id"):
        words = str(got.get("error") or "it could not be started")
        doc["failures"] = int(doc.get("failures") or 0) + 1
        doc["next_try"] = now + _backoff(doc["failures"])
        if doc.get("why_not") != words:
            _event(doc, "problem", f"{name} could not start: {words}", "", now)
        doc["why_not"] = words
        return "start refused"
    run = str(got["run_id"])
    doc["why_not"] = ""
    doc["runs"].append(run)
    doc["spent"][run] = 0.0
    doc["set"] = need["fingerprint"]
    doc["started_at"] = now
    doc["stopping"] = {}
    doc["next_try"] = 0
    return f"started {run}"


# ------------------------------------------------------------------ the page

# Returns: The service's status for its entry's Setup: {"id", "summary", "name" (short), "on",
#   "state" (answering | starting | asking | off | needs_bot | needs_who | needs_model | limit |
#   retrying), "line" (one sentence of where it is), "for" (what it is for), "accounts" (needs()),
#   "run_id" (its latest run), "running", "asking" ([words]), "max_usd", "spent_usd",
#   "failures", "notice" (after repeated failures), "events" (the latest, newest first)}.
def status(state, entry, point, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _LOCK:
        doc = _load(entry.id, point.id)
    want = choice(entry.id, point.id)
    need = needs(entry, point)
    name = short_name(entry)
    latest = doc["runs"][-1] if doc["runs"] else ""
    d = _describe(state, latest)
    running = bool(d) and d.get("state") == "running"
    if d is not None and d.get("spent_usd") is not None:
        doc["spent"][latest] = d["spent_usd"]
    spent = _spent(doc)
    platforms = [a["platform"] for a in need["accounts"]]
    what = (f"Message {name} from {listed_short(platforms, 'or')}." if platforms
            else f"{name} answers as a service.")
    ready = need["ready"]
    who = sorted({w for a in need["accounts"] if a["state"] == "ready" for w in a["who"]})
    for_who = (f" · for {', '.join(who[:3])}" + (f" and {len(who) - 3} more" if len(who) > 3
                                                  else "")) if who else ""
    asking = [w for _q, w in _waiting_on(state, latest)] if running else []
    if not want["on"]:
        st, line = "off", (f"Turned off. {name} is not answering"
                           + (f" on {listed(ready)}" if ready else "")
                           + ". It stays off until you turn it on.")
    elif not need["met"]:
        if need["who"]:
            st, line = "needs_who", f"Choose who may message {name} on {listed(need['who'])}."
        else:
            st, line = "needs_bot", f"{what} Connect one below to start."
    elif running and asking:
        st, line = "asking", f"{name} is waiting for your answer" + (
            f" on {listed(ready)}" if ready else "") + "."
    elif running:
        st, line = "answering", f"{name} is answering on {listed(ready)}{for_who}" if ready \
            else f"{name} is running"
    elif _at_limit(d) or want["max_usd"] - spent < 0.01:
        st, line = "limit", (f"Paused: {name} reached its ${want['max_usd']:.2f} spending "
                             "limit. It answers again when you raise the limit.")
    elif float(doc.get("next_try") or 0) > now and int(doc.get("failures") or 0):
        st, line = "retrying", (f"{name} stopped unexpectedly. Haskap starts it again in "
                                f"{_wait_words(float(doc['next_try']) - now)}.")
    elif doc.get("why_not") == "model":
        st, line = "needs_model", (f"Connect a model {name} works on (Settings, Models) for it "
                                   "to answer with.")
    elif doc.get("why_not"):
        st, line = "retrying", f"{name} could not start: {doc['why_not']}"
    else:
        st, line = "starting", f"Starting: {name} answers on {listed(ready)} in a moment."
    failures = int(doc.get("failures") or 0)
    notice = (f"{name} has stopped {failures} times in a row. Haskap keeps trying, at most "
              f"every {_wait_words(BACKOFF[-1])}. Open its last run to see why."
              if failures >= NOTICE_AFTER and st != "answering" else "")
    return {"id": point.id, "summary": " ".join(point.summary.split()), "name": name,
            "service_name": service_name(point),
            "entry": entry.id, "entry_name": entry.manifest.name, "on": want["on"],
            "state": st, "line": line, "for": what, "accounts": need["accounts"],
            "run_id": latest, "running": running, "asking": asking,
            "max_usd": want["max_usd"], "spent_usd": spent, "failures": failures,
            "notice": notice, "events": list(reversed(doc["events"][-8:]))}


# The person turns the service on or off (its one button), then does what that needs now: off
# stops its run and keeps it off, across restarts too; on lets it start at once (its failures
# forgotten). Returns: its status.
def turn(state, entry, point, on: bool) -> dict:
    save_choice(entry.id, point.id, on=on)
    with _LOCK:
        doc = _load(entry.id, point.id)
        if on:
            doc["failures"] = 0
            doc["next_try"] = 0
            doc["why_not"] = ""
            _event(doc, "problem", f"You turned {short_name(entry)} on.")
        _save(entry.id, point.id, doc)
    tick_one(state, entry, point)
    return status(state, entry, point)


# The person sets the service's spending limit (across its runs). A run paused at the limit
# goes on when the new limit leaves something. Returns: its status.
# Errors: ValueError for a limit it cannot use.
def set_limit(state, entry, point, max_usd) -> dict:
    save_choice(entry.id, point.id, max_usd=max_usd)
    tick_one(state, entry, point)
    return status(state, entry, point)


# Returns: The corner notifications' feed: every service's events after ``after`` (a Unix time)
#   that are shown there, oldest first: [{"at", "kind", "words", "run", "entry", "point",
#   "name"}], and "now" (the server's time, the next ``after``).
def notices(after: float = 0.0) -> dict:
    out = []
    for e, p in background():
        with _LOCK:
            doc = _load(e.id, p.id)
        for ev in doc["events"]:
            if ev.get("kind") in NOTIFY and float(ev.get("at") or 0) > after:
                out.append({**ev, "entry": e.id, "point": p.id, "name": short_name(e),
                            "entry_name": e.manifest.name})
    out.sort(key=lambda x: float(x.get("at") or 0))
    return {"notices": out[-20:], "now": time.time()}


__all__ = ("BACKOFF", "DEFAULT_USD", "NOTICE_AFTER", "choice", "needs", "notices", "save_choice",
           "services", "set_limit", "status", "tick", "tick_one", "turn")
