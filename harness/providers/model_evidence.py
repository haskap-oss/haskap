# harness/providers/model_evidence.py
# Purpose: Keeps cautious aggregate evidence of how each model did in this computer's own Haskap runs, and the small ranking nudge it allows.
# Used by: harness.host.cli (record_run once a run has ended), harness.runtime.profile_defaults
#   (nudge, confidence words, scan_behind on summary); tests/providers/test_model_evidence.py.
# What is kept: counts per (connection, model, work kind, task class) and up to MAX_SECONDS call
# durations, nothing else: no prompt, answer, file name, task text, finding, conversation or
# repository. Run markers are short hashes of run ids, only so a run is counted once; beside a host
# run's is what was counted of it, which is taken back when it goes on and ends otherwise. The file
# is <state>/model-evidence.json (0600); nothing is sent anywhere and there is no telemetry.
# What counts of a run (a host run, harness.host: host-*), once it has ended, from its own records
# (harness/platform/shared/native/src/providers/model_evidence.rs reads them):
# * only a step whose kind of work is clear: an entry made to change code that changed the project
#   ("code"), and a review of a change or a result ("deep"). Any other step, a terminal the person
#   works in, and one that other models may have worked on too (AdapterStarted.other_models, a second
#   connection, a record from before those were noted) count nothing;
# * a step that completed counts "completed" for its model, once, by how it last ended, and one of
#   changing code only in a run that ended completed (no check and no person refused its change); of
#   two attempts at one step, the one whose change went on;
# * a model that did not do the step, as Haskap judged it then (harness.host.subcycle: it did not do
#   the work, or did not use the project it was to use), counts "competence"; one that declined for
#   safety, that lacked something, or where it is not clear why, counts nothing;
# * a step its connection ended (a limit, a refused key, an outage: AdapterFinished.cause) counts
#   "infra"; any other failure counts nothing, since nothing says that it was the model's.
#   No run says how hard its task was: its task class is "unknown".
# What counts of a run of the engine before it (run-*, whose folders may still be there), from its
# audit (run_end present):
# * a completed call (plan_call outcome "ok", call_charged "ok") counts "completed", except a
#   builder's call whose candidate was judged: that candidate counts once as "accepted" (every
#   independent verdict passed) or "blocked", for the builder's model;
# * a call that failed because the model did the role wrongly (classify ROLE) counts
#   "competence"; a reviewer's answer that was invalid twice (review_invalid attempt 2) counts
#   "invalid" for the reviewer's model;
# * infrastructure failures (limits, used-up plans, refused or expired keys, outages, unclear
#   connections, Haskap's request bound, a model the provider does not serve) count "infra" and
#   never as a failure of the model; a failure of unknown cause counts nothing.
# Task class: the run's workflow parameters "requirements.difficulty" ("routine" or "hard"), else
# "unknown". A routine success never counts for hard work, and a hard failure is compared only
# with hard results; a result of unknown class is told beside either (stats' ``unknown``) and moves
# nothing. Use in ranking (nudge): only within one suitability tier, a model moves at
# most one place, and only past a neighbour when both have at least MIN_SAMPLES results in that
# kind and class and its Wilson lower bound is above the neighbour's upper bound. Never across
# tiers, never the word "best".

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock

_native = native.part("model_evidence")

FILE = "model-evidence.json"
MIN_SAMPLES = 20
Z = 1.96
CLASSES = ("routine", "hard", "unknown")
COUNTS = ("completed", "accepted", "blocked", "competence", "invalid", "infra")
MAX_SECONDS = 50
TAIL_BYTES = 65536
# How long a scan behind the page may take, and how long the page waits for it: most have nothing new to read.
BEHIND_S, WAIT_S = 30.0, 0.2
# The jobs an entry is chosen for (its manifest's choose.needs) that are changing code, the entry points that do it, and
# those that review a change.
CODE_NEEDS, CODE_POINTS = frozenset({"change-code", "build-by-method"}), frozenset({"change", "solve", "build", "plan-and-build"})
REVIEW_NEEDS, REVIEW_POINTS = frozenset({"review-change"}), frozenset({"review", "review-change"})
# Why a step's model did not do it (harness.host.refusals.KINDS) where that is the model's, and why a step ended
# (AdapterFinished.cause, and a move for a limit) where it is its connection's.
NOT_DONE, CONNECTION = frozenset({"project", "work"}), frozenset({"limit", "key", "network", "not_offered"})


# Returns the failure kinds (harness.subscription.classify) that say nothing about the model's
# competence: limits, plans, keys, outages, unclear connections, Haskap's request bound, a model
# the provider does not serve, the provider refusing the account.
def infra_kinds() -> frozenset[str]:
    from harness.subscription import classify

    return frozenset({classify.EXHAUSTED, classify.LIMITED, classify.RATE_UNKNOWN, classify.AUTH,
                      classify.UNSUPPORTED, classify.REFUSED, classify.OUTAGE, classify.AMBIGUOUS,
                      classify.BOUND, classify.SHARING_LIMIT, "limit", "unavailable", "auth",
                      "network", "turned_off"})


# Returns the evidence file's path (<state>/model-evidence.json).
def _path() -> Path:
    from harness.paths import state_dir

    return state_dir() / FILE


# Returns the store: {"version": 1, "runs": [markers], "rows": {key: counts}, "host_runs": {marker: [how
# long the run's record was, what was counted of it ([row key, count name, seconds or None] each)]}}; an
# empty one when the file is missing, unreadable or not this shape. What has a wrong shape is dropped.
def load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or data.get("version") != 1:
        return {"version": 1, "runs": [], "rows": {}, "host_runs": {}}
    rows = {}
    for k, v in (data.get("rows") or {}).items():
        if isinstance(k, str) and k.count("|") == 3 and isinstance(v, dict):
            row = {c: int(v.get(c) or 0) for c in COUNTS if isinstance(v.get(c, 0), int)}
            secs = v.get("seconds") if isinstance(v.get("seconds"), list) else []
            row["seconds"] = [int(s) for s in secs if isinstance(s, int)][-MAX_SECONDS:]
            rows[k] = row
    runs = [r for r in data.get("runs") or [] if isinstance(r, str)]
    hosts = data.get("host_runs")
    return {"version": 1, "runs": runs, "rows": rows,
            "host_runs": {k: v for k, v in hosts.items() if _sound(v)} if isinstance(hosts, dict) else {}}


# Returns: Whether ``had`` is what load says of one host run.
def _sound(had) -> bool:
    return (isinstance(had, list) and len(had) == 2 and isinstance(had[0], int) and isinstance(had[1], list)
            and all(isinstance(r, list) and len(r) == 3 and isinstance(r[0], str) and r[0].count("|") == 3
                    and r[1] in COUNTS and isinstance(r[2], int | None) for r in had[1]))


# Writes the store atomically (0600 temporary file in the same folder, then os.replace).
# Errors: OSError after removing the temporary file.
def _save(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=p.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True, separators=(",", ":"))
        file_lock.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Context manager holding the store's exclusive flock (<state>/model-evidence.lock, 0600).
@contextlib.contextmanager
def _locked():
    p = _path().with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)


# Returns the run's marker: the first 16 hex characters of the SHA-256 of its folder name.
def _marker(run_dir: Path) -> str:
    return hashlib.sha256(("run:" + Path(run_dir).name).encode()).hexdigest()[:16]


# Returns an ISO time stamp as epoch seconds, or None.
def _epoch(ts) -> float | None:
    try:
        return datetime.fromisoformat(str(ts)).timestamp() if ts else None
    except ValueError:
        return None


# Returns the run's task class: its workflow parameters' requirements.difficulty when it is
# "routine" or "hard", else "unknown".
def _class_of(run_dir: Path) -> str:
    try:
        doc = json.loads((Path(run_dir) / "workflow.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    req = ((doc.get("parameters") or {}) if isinstance(doc, dict) else {}).get("requirements")
    diff = req.get("difficulty") if isinstance(req, dict) else None
    return diff if diff in ("routine", "hard") else "unknown"


# Returns agent id -> profile id from the run's workflow parameters ({} when unreadable).
def _profiles_of(run_dir: Path) -> dict[str, str]:
    try:
        doc = json.loads((Path(run_dir) / "workflow.json").read_text(encoding="utf-8"))
        agents = (doc.get("parameters") or {}).get("agents") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    return {str(k): str(v.get("profile")) for k, v in agents.items()
            if isinstance(v, dict) and v.get("profile")} if isinstance(agents, dict) else {}


# Returns the ORDERS work kind of a call: the profile its agent id has in the run (else the
# agent id when it is a profile, else the profile of its engine role).
def _kind(agent_id: str, role: str, profiles: dict[str, str]) -> str:
    from harness.runtime import profile_defaults, role_setup

    pid = profiles.get(agent_id) or (agent_id if agent_id in profile_defaults.ROLE_ORDER else "")
    return profile_defaults.kind_of(pid or role_setup.profile_for_call(role))


# Returns whether the audit's last TAIL_BYTES name a run_end record: a cheap test that keeps a
# run still going (or a folder without an audit) from being read whole on every scan.
def _ended(audit: Path) -> bool:
    try:
        with open(audit, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - TAIL_BYTES))
            return b'"run_end"' in fh.read()
    except OSError:
        return False


# Reads one finished run's audit and adds its evidence to the store, once per run.
# Inputs: run_dir is the run's folder; store, when given, is updated in place and not written
#   (scan writes once).
# Returns: The number of results added (0 for a run not finished, already counted, or without a
#   readable audit).
# Side effects: Without store: reads and writes the evidence file under its lock.
def record_run(run_dir, *, store: dict | None = None) -> int:
    run_dir = Path(run_dir)
    if run_dir.name.startswith(HOST):
        return _record_host_run(run_dir, store)
    if not _ended(run_dir / "audit.jsonl"):
        return 0
    try:
        from harness.record.jsonl import read_jsonl

        audit = list(read_jsonl(run_dir / "audit.jsonl"))
    except (OSError, ValueError):
        return 0
    if not any(e.get("event") == "run_end" for e in audit):
        return 0
    if store is None:
        with _locked():
            data = load()
            before = len(data["runs"])
            n = record_run(run_dir, store=data)
            if len(data["runs"]) > before:
                _save(data)
            return n
    mark = _marker(run_dir)
    if mark in store["runs"]:
        return 0
    store["runs"].append(mark)
    rows = _results(audit, cls=_class_of(run_dir), profiles=_profiles_of(run_dir))
    _add(store, rows)
    return len(rows)


# Adds ``rows`` ((row key, count name, seconds or None) each) to the store.
def _add(store: dict, rows) -> None:
    for key, count, seconds in rows:
        row = store["rows"].setdefault(key, {**{c: 0 for c in COUNTS}, "seconds": []})
        row[count] += 1
        if seconds is not None:
            row["seconds"] = (row["seconds"] + [round(seconds)])[-MAX_SECONDS:]


# Takes what _add added for ``rows`` out of the store again.
def _take_back(store: dict, rows) -> None:
    for key, count, seconds in rows:
        row = store["rows"].get(key)
        if row is None:
            continue
        row[count] = max(0, row.get(count, 0) - 1)
        if seconds in row["seconds"]:
            row["seconds"].remove(seconds)
        if not any(row.get(c) for c in COUNTS):
            del store["rows"][key]


# ---------------------------------------------------------------- host runs

# What a host run's folder is called (harness.host.cli).
HOST = "host-"


# record_run for a host run, which may go on after it ended: it is then counted anew, each step by how it last ended.
# Returns: How many results it has that were not counted before.
def _record_host_run(run_dir: Path, store: dict | None) -> int:
    if store is None:
        with _locked():
            data = load()
            before = dict(data["host_runs"])
            n = _record_host_run(run_dir, data)
            if data["host_runs"] != before:
                _save(data)
            return n
    got = _native.results(run_dir)
    if got is None:
        return 0
    size, ended, results = got
    mark = _marker(run_dir)
    had = store["host_runs"].get(mark, [0, []])[1]
    rows, routes = [], {}
    for node_type, entry, point, ref, how, wrote, seconds in results:
        count = ("completed" if how == "completed" else "competence" if how in NOT_DONE
                 else "infra" if how in CONNECTION else "")
        kind = count and _work(node_type, entry, point, wrote, count)
        if kind == "code" and count == "completed" and ended != "completed":
            # (A check or the person did not take its change: no success, and nothing says that it was the model's doing.)
            continue
        where = kind and _model(ref, routes)
        if not where:
            continue
        took = round(seconds) if count == "completed" and seconds is not None else None
        rows.append([f"{where[0]}|{where[1]}|{kind}|unknown", count, took])
    store["host_runs"][mark] = [size, rows]
    _take_back(store, had)
    _add(store, rows)
    return (Counter((k, c) for k, c, _s in rows) - Counter((k, c) for k, c, _s in had)).total()


# Returns: The ORDERS kind of the work that a step of a host run was, or "" when that is not clear. Inputs: ``node_type``
#   (None: no step of the run's plan), ``entry`` and ``point``, what it ran ("" and "review" for a check's own reviewer);
#   ``wrote``, whether it changed the project; ``count``, what it counts as.
def _work(node_type: str | None, entry: str, point: str, wrote: bool, count: str) -> str:
    if not entry:
        return "deep" if node_type == "check" and point == "review" else ""
    if node_type not in ("entry", "agent", "extracted"):
        return ""
    from harness.entries import registry

    try:
        found = registry.get(entry)
    except ValueError:
        found = None
    needs = set(getattr(getattr(getattr(found, "manifest", None), "choose", None), "needs", ()) or ())
    if needs & REVIEW_NEEDS and point in REVIEW_POINTS:
        return "deep"
    if not needs & CODE_NEEDS or point not in CODE_POINTS:
        return ""
    # (An agent is given any task: it was one of changing code when it did that, which a step that was not done does not say.)
    return "code" if wrote or count != "completed" and node_type != "agent" else ""


# Returns: (the connection, the model as the catalogue names it) of reference ``ref`` ("route/model"), or None for one that
#   the catalogue does not have on that connection. ``routes``: what was looked up before.
def _model(ref: str, routes: dict) -> tuple[str, str] | None:
    from harness import providers
    from harness.catalog import capabilities

    route, short = providers.split(ref)
    if not route:
        return None
    if route not in routes:
        routes[route] = {providers.split(m)[1]: m for m in capabilities.models_on(route)}
    model = routes[route].get(short)
    return (route, model) if model else None


# Returns one (row key, count name, seconds or None) per result found in a run's audit, as the
# file's header describes.
def _results(audit: list[dict], *, cls: str, profiles: dict[str, str]) -> list[tuple]:
    from harness.subscription import classify

    infra = infra_kinds()
    out: list[tuple] = []

    # Returns the row key for a call.
    def key(route, model, agent_id, role) -> str:
        return f"{route}|{model}|{_kind(str(agent_id or ''), str(role or ''), profiles)}|{cls}"

    # The judged candidates: (ticket, round, candidate) -> verdicts.
    judged: dict[tuple, list[str]] = {}
    for e in audit:
        if e.get("event") == "verdict" and e.get("candidate_id"):
            judged.setdefault((e.get("ticket_id"), e.get("round"), e["candidate_id"]),
                              []).append(str(e.get("verdict")))
    built = {e.get("candidate_id"): (str(e.get("builder_id") or ""), str(e.get("model") or ""))
             for e in audit if e.get("event") == "build" and e.get("candidate_id")}
    judged_builders = {built[c] for (_t, _r, c) in judged if c in built}
    started: dict[tuple, float] = {}
    calls: list[dict] = []
    charged = {e.get("call_id"): e for e in audit if e.get("event") == "call_charged"}
    for e in audit:
        ev = e.get("event")
        ident = (e.get("stage"), e.get("role"), e.get("ticket_id"), e.get("builder_id"),
                 e.get("candidate_id"), e.get("round"))
        if ev == "role_started":
            t = _epoch(e.get("ts"))
            if t is not None:
                started[ident] = t
            continue
        if ev == "plan_call":
            outcome, failure = str(e.get("outcome") or ""), str(e.get("failure") or "")
        elif ev == "call_dispatched":
            c = charged.get(e.get("call_id")) or {}
            outcome, failure = str(c.get("outcome") or ""), ""
        else:
            continue
        route, model = str(e.get("route") or ""), str(e.get("model") or "")
        if not route or not model or outcome == "replayed":
            continue
        calls.append(e)
        end, begin = _epoch(e.get("ts")), started.get(ident)
        secs = end - begin if end is not None and begin is not None and end >= begin else None
        k = key(route, model, e.get("agent_id") or e.get("builder_id"), e.get("role"))
        if outcome == "ok":
            if (str(e.get("builder_id") or ""), model) in judged_builders \
                    and str(e.get("role")) == "builder":
                continue                  # counted once, as its candidate's judgement
            out.append((k, "completed", secs))
        elif failure in infra:
            out.append((k, "infra", None))
        elif failure == classify.ROLE:
            out.append((k, "competence", None))
    # An API entry's failure is known only from the chain step after it.
    for e in audit:
        if e.get("event") == "chain_transition" and (e.get("cause") or {}).get("kind") in infra:
            from harness.runtime import dispatch_gate

            if dispatch_gate.billing_class(str(e.get("from_route") or "")) == dispatch_gate.API:
                out.append((key(e.get("from_route"), e.get("from_model"), e.get("agent_id"),
                                e.get("role")), "infra", None))
    for (_t, _r, cand), verdicts in judged.items():
        who = built.get(cand)
        if who is None:
            continue
        route = next((str(c.get("route")) for c in reversed(calls)
                      if str(c.get("builder_id") or "") == who[0]
                      and str(c.get("model") or "") == who[1]), "")
        if not route:
            continue
        agent = next((c.get("agent_id") for c in calls if str(c.get("builder_id") or "") == who[0]
                      and c.get("agent_id")), who[0])
        out.append((key(route, who[1], agent, "builder"),
                    "accepted" if verdicts and all(v == "pass" for v in verdicts) else "blocked",
                    None))
    for e in audit:
        if e.get("event") == "review_invalid" and e.get("attempt") == 2:
            model = str(e.get("model") or "")
            c = next((c for c in reversed(calls) if str(c.get("model") or "") == model
                      and c.get("role") == e.get("role")), None)
            if c is not None:
                out.append((key(c.get("route"), model, c.get("agent_id"), e.get("role")),
                            "invalid", None))
    return out


# The host runs looked at that had nothing new to count, with how long their records were then: not read again as they are.
_LOOKED: dict[Path, int] = {}


# Returns: How long the record of run folder ``d`` is, or -1.
def _size(d: Path) -> int:
    try:
        return os.lstat(d / "audit.jsonl").st_size
    except OSError:
        return -1


# Adds every finished run under runs_roots not counted yet, newest first, within budget_s.
# Returns: {"recorded": runs counted now, "results": results added, "stopped": True when the
#   time budget ended the scan}.
# Side effects: Writes the evidence file once, under its lock, when anything was counted.
def scan(runs_roots, *, budget_s: float = 2.0) -> dict:
    start = time.monotonic()
    dated: list[tuple[float, Path]] = []
    for root in dict.fromkeys(Path(r) for r in runs_roots or ()):
        with contextlib.suppress(OSError), os.scandir(root) as entries:
            for e in entries:
                # (A folder that goes meanwhile is no run to count.)
                with contextlib.suppress(OSError):
                    if e.name.startswith(("run-", HOST)) and e.is_dir(follow_symlinks=False):
                        dated.append((e.stat(follow_symlinks=False).st_mtime, Path(e.path)))
    out = {"recorded": 0, "results": 0, "stopped": False}
    new = {d: _size(d) for _at, d in sorted(dated, key=lambda x: x[0], reverse=True)}
    new = {d: n for d, n in new.items() if n > 0 and _LOOKED.get(d) != n}
    if not new:
        return out
    looked: dict[Path, int] = {}
    with _locked():
        data = load()
        seen = set(data["runs"])
        for d, size in new.items():
            if time.monotonic() - start > budget_s:
                out["stopped"] = True
                break
            mark = _marker(d)
            if mark not in seen and data["host_runs"].get(mark, [-1])[0] != size:
                before = len(data["runs"]), dict(data["host_runs"])
                n = record_run(d, store=data)
                if (len(data["runs"]), data["host_runs"]) != before:
                    out["recorded"] += 1
                    out["results"] += n
            looked[d] = size
        if out["recorded"]:
            _save(data)
        _LOOKED.update(looked)
    return out


_BEHIND = threading.Lock()


# Has scan go through runs_roots beside what the caller does, one at a time; waits for it for WAIT_S at most.
# Side effects: A thread, which ends within about BEHIND_S; what it could not read by then is read the next time.
def scan_behind(runs_roots) -> None:
    def count() -> None:
        # (Evidence is a nudge: the proposal stands without it.)
        try:
            with contextlib.suppress(OSError):
                scan(runs_roots, budget_s=BEHIND_S)
        finally:
            _BEHIND.release()

    if not _BEHIND.acquire(blocking=False):
        return
    thread = threading.Thread(target=count, daemon=True, name="model-evidence")
    try:
        thread.start()
    except RuntimeError:
        _BEHIND.release()
        return
    thread.join(WAIT_S)


# Returns (lower, upper) of the Wilson score interval for good successes of n at Z; (0, 1) for
# n 0.
def wilson(good: int, n: int) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    p = good / n
    denom = 1 + Z * Z / n
    centre = p + Z * Z / (2 * n)
    margin = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n))
    return max(0.0, (centre - margin) / denom), min(1.0, (centre + margin) / denom)


# Returns the evidence for a model in one work kind: on one connection (route "" for all of
# them) and one task class (cls None for all classes; ``unknown``: with the results whose class is not known).
# Returns: {"n", "good", "completed", "accepted", "blocked", "competence", "invalid", "infra",
#   "median_s", "confidence": "none"|"low"|"medium", "line"}. n counts results that say something
#   about the model (infra failures are not among them); good = completed + accepted.
def stats(route: str, model: str, kind: str, cls: str | None = None, *,
          store: dict | None = None, unknown: bool = False) -> dict:
    store = load() if store is None else store
    tot = {c: 0 for c in COUNTS}
    secs: list[int] = []
    for k, row in store["rows"].items():
        r, m, kd, c = k.split("|")
        if m != model or kd != kind or (route and r != route) or (
                cls and c != cls and not (unknown and c == "unknown")):
            continue
        for name in COUNTS:
            tot[name] += row.get(name, 0)
        secs += row.get("seconds") or []
    n = tot["completed"] + tot["accepted"] + tot["blocked"] + tot["competence"] + tot["invalid"]
    good = tot["completed"] + tot["accepted"]
    secs.sort()
    conf = "none" if n == 0 else "low" if n < MIN_SAMPLES else "medium"
    line = ("" if n == 0 else "Few Haskap runs here." if n < MIN_SAMPLES
            else f"Finished {good} steps here and did not do {n - good}; steps that failed for a reason Haskap cannot "
                 "tell are not counted.")
    return {"n": n, "good": good, **tot,
            "median_s": secs[len(secs) // 2] if secs else None, "confidence": conf, "line": line}


# Returns tiers with local evidence applied: within each tier, a model moves one place ahead of
# its neighbour only when both have at least MIN_SAMPLES results for kind and cls and its
# Wilson lower bound is above the neighbour's upper bound; each model moves at most once.
# Returns tiers unchanged for cls "unknown" or None, or an empty store.
def nudge(tiers, kind: str, cls: str | None, *, store: dict | None = None) -> tuple:
    store = load() if store is None else store
    if not store.get("rows") or cls not in ("routine", "hard"):
        return tuple(tuple(t) for t in tiers)
    out = []
    for tier in tiers:
        t = list(tier)
        bounds = {}
        for m in t:
            s = stats("", m, kind, cls, store=store)
            bounds[m] = (s["n"], *wilson(s["good"], s["n"]))
        i, moved = 0, set()
        while i < len(t) - 1:
            a, b = t[i], t[i + 1]
            na, _la, ua = bounds[a]
            nb, lb, _ub = bounds[b]
            if a not in moved and b not in moved and na >= MIN_SAMPLES and nb >= MIN_SAMPLES \
                    and lb > ua:
                t[i], t[i + 1] = b, a
                moved |= {a, b}
                i += 2
            else:
                i += 1
        out.append(tuple(t))
    return tuple(out)
