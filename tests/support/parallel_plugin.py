# tests/support/parallel_plugin.py
# Purpose: One worker of scripts/run_tests.py: takes test units from a file-system queue and runs them.
# Used by: scripts/run_tests.py (loads it with `-p tests.support.parallel_plugin` and sets
#   HASKAP_TEST_QUEUE), tests/infra/test_test_scheduling.py.
# Inactive unless HASKAP_TEST_QUEUE is set. Every worker collects the whole selection, then takes
# units of it one at a time from a queue kept in the file system: the worker that creates
# `claims/<unit>` first runs that unit. A unit is a test file, whose tests stay together in one
# process and in order, so module fixtures and module state behave as in a serial run. A long file
# whose tests share no fixture wider than a test that the file defines (over SPLIT_SECONDS; the
# journeys, each with its own UI and runs) is split, one unit per test. Units are taken longest
# first, by the durations the runner hands over (weights.json), so the slowest do not start last.
# Per unit it writes `done/<unit>`: when it started, its time and each test's (the next run's
# order, and which units a worker ran before a failure). At the end, `summary-<worker>.json`: the
# outcome counts, the node ids that failed or errored, and a digest of the worker's selection (the
# runner checks every worker collected the same tests and that each ran once). Timings only order
# the units: a test without one gets UNKNOWN_SECONDS.

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from pathlib import Path

import pytest

QUEUE_ENV = "HASKAP_TEST_QUEUE"
WORKER_ENV = "HASKAP_TEST_WORKER"
# A file that took longer than this, and whose tests share nothing wider than
# a test, is shared out test by test.
SPLIT_SECONDS = 60.0
# A test with no recorded time: neither first nor last.
UNKNOWN_SECONDS = 2.0
_durations: dict[str, float] = {}
_collected: list[str] = []


# A SHA-256 digest of a set of node ids, the same whatever their order.
def selection_digest(nodeids) -> str:
    return hashlib.sha256("\n".join(sorted(nodeids)).encode()).hexdigest()


# A recorded time usable for ordering (a finite, non-negative number of seconds), else None.
def _weight(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


# The claim and done file name for a unit (16 hex characters of its SHA-1).
def _key(unit: str) -> str:
    return hashlib.sha1(unit.encode()).hexdigest()[:16]


# Creates `path` exclusively with `data` as JSON.
# Returns: True when this call created it; False when it exists (another worker's claim).
def _write_new(path: Path, data: dict) -> bool:
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    return True


# Whether no test in the file uses a fixture wider than a test that the file itself defines
# (a conftest's module fixtures run per process anyway).
def _independent(path: str, items: list) -> bool:
    for item in items:
        info = getattr(item, "_fixtureinfo", None)
        for defs in (info.name2fixturedefs.values() if info else ()):
            if defs and defs[-1].scope != "function" and defs[-1].baseid.startswith(path):
                return False
    return True


# Each test's expected seconds: its own recorded time; else its share of its file's recorded time
# (the seed, scripts/test_timings_seed.json, keeps only the long tests by name); else UNKNOWN_SECONDS.
def _seconds(path: str, tests: list, weights: dict) -> dict[str, float]:
    named = {t.nodeid: w for t in tests if (w := _weight(weights.get(t.nodeid))) is not None}
    rest = [t for t in tests if t.nodeid not in named]
    share = UNKNOWN_SECONDS
    if (total := _weight(weights.get(path))) is not None and rest:
        share = max(total - sum(named.values()), 0.0) / len(rest)
    return {**named, **{t.nodeid: share for t in rest}}


# Groups the items into units (a file, or one long independent file's single tests) in collection
# order.
# Returns: (unit to items, unit to expected seconds).
def _units(items: list, weights: dict) -> tuple[dict[str, list], dict[str, float]]:
    files: dict[str, list] = {}
    for item in items:
        files.setdefault(item.nodeid.split("::", 1)[0], []).append(item)
    units: dict[str, list] = {}
    seconds: dict[str, float] = {}
    for path, tests in files.items():
        seconds.update(_seconds(path, tests, weights))
        took = sum(seconds[t.nodeid] for t in tests)
        if len(tests) > 1 and took > SPLIT_SECONDS and _independent(path, tests):
            units.update({t.nodeid: [t] for t in tests})
        else:
            units[path] = tests
    expected = {u: sum(seconds[t.nodeid] for t in tests) for u, tests in units.items()}
    return units, expected


# Hook: records every test collected, before any is deselected, so the runner can forget the
# recorded times of tests that no longer exist.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    if os.environ.get(QUEUE_ENV):
        _collected[:] = [item.nodeid for item in items]


# Hook: replaces pytest's test loop when the queue is set. Claims units longest first and runs
# each unit's tests in order, claiming the next unit before the last test runs so pytest tears
# down only what the next item does not share.
# Returns: None when inactive (pytest's own loop runs); True otherwise.
# Errors: session.Interrupted on collection errors or a stop; session.Failed on --maxfail.
# Side effects: creates claims/, done/ and order.json (first worker only) under the queue.
@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session):
    where = os.environ.get(QUEUE_ENV)
    if not where:
        return None
    if session.testsfailed and not session.config.option.continue_on_collection_errors:
        raise session.Interrupted(f"{session.testsfailed} error(s) during collection")
    if session.config.option.collectonly:
        return True
    root = Path(where)
    worker = os.environ.get(WORKER_ENV, str(os.getpid()))
    (root / "claims").mkdir(parents=True, exist_ok=True)
    (root / "done").mkdir(parents=True, exist_ok=True)
    try:
        weights = json.loads((root / "weights.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        weights = {}
    if not isinstance(weights, dict):
        weights = {}
    units, expected = _units(session.items, weights)
    order = sorted(units, key=lambda u: -expected[u])          # stable: collection order
    _write_new(root / "order.json", {"units": order, "collected": _collected,
                                     "selected": [item.nodeid for item in session.items],
                                     "rootdir": str(session.config.rootpath)})
    claimed = (u for u in order
               if _write_new(root / "claims" / _key(u), {"unit": u, "worker": worker}))

    current = next(claimed, None)
    while current is not None:
        items, upcoming, started, at = units[current], None, time.monotonic(), time.time()
        for i, item in enumerate(items):
            if i + 1 < len(items):
                nextitem = items[i + 1]
            else:
                # The next unit is claimed before this one's last test runs:
                # pytest tears down what the next item does not share.
                upcoming = next(claimed, None)
                nextitem = units[upcoming][0] if upcoming else None
            item.config.hook.pytest_runtest_protocol(item=item, nextitem=nextitem)
            if session.shouldfail:
                raise session.Failed(session.shouldfail)
            if session.shouldstop:
                raise session.Interrupted(session.shouldstop)
        _write_new(root / "done" / _key(current),
                   {"unit": current, "worker": worker, "started": at,
                    "seconds": round(time.monotonic() - started, 2),
                    "tests": {t.nodeid: round(_durations.get(t.nodeid, 0.0), 3) for t in items}})
        current = upcoming
    return True


# Hook: adds each report's duration to its test's time (setup and teardown included).
def pytest_runtest_logreport(report):
    if os.environ.get(QUEUE_ENV):
        _durations[report.nodeid] = _durations.get(report.nodeid, 0.0) + report.duration


# Hook: writes summary-<worker>.json with outcome counts, failed node ids (plus any change to the
# person's own places that tests/conftest.py recorded) and the selection digest.
@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session):
    where = os.environ.get(QUEUE_ENV)
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if not where or reporter is None:
        return
    stats = reporter.stats
    failed = [r.nodeid for key in ("failed", "error") for r in stats.get(key, [])
              if getattr(r, "nodeid", "")]
    # The person's own places changed meanwhile (tests/conftest.py): a failure
    # of the run, whatever the tests said.
    failed += [f"<real home> {c}" for c in getattr(session.config, "_haskap_real_home_changes", [])]
    summary = {"counts": {k: len(v) for k, v in stats.items() if k and k != "warnings"},
               "failed": list(dict.fromkeys(failed)),
               "selected": selection_digest(item.nodeid for item in session.items)}
    worker = os.environ.get(WORKER_ENV, str(os.getpid()))
    Path(where, f"summary-{worker}.json").write_text(json.dumps(summary), encoding="utf-8")
