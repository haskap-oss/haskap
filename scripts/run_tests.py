# scripts/run_tests.py
# Purpose: Runs the test suite in parallel pytest workers, each behind the read guard, and reports the results together.
# Used by: the Makefile's test targets (test, test-fast, test-release, test-browser, test-group,
#   test-prelive, test-seed, test-prune); tests/infra/test_test_scheduling.py imports it.
#
# The module docstring below is kept: main() uses its first paragraph as the
# argparse description (--help).
"""The test suite in parallel: ``-n`` pytest processes share the selected test
files (tests/support/parallel_plugin.py), longest first, and their results are
reported together. ``make test`` and the other ``make test-*`` targets run
it, except ``make test-serial``, which is plain pytest.

    .venv/bin/python scripts/run_tests.py [-n 8] [--keep-tmp] [pytest arguments]
    .venv/bin/python scripts/run_tests.py --prune-stale

Arguments other than ``-n``, ``--keep-tmp``, ``--min-free-gb`` and
``--prune-stale`` go to every worker (default ``tests/``). ``--lf`` reruns
what failed last time (serial or parallel); ``--junitxml=PATH`` merges the
workers' reports into PATH. Workers get no credentials (``subprocess_env``);
the live provider tests run under plain pytest. Each worker runs in a mount
namespace of its own in which the person's Haskap data, live instances' data
and the provider sign-ins are empty (tests/support/readguard.py): the tests
cannot read them, let alone change them. Where that namespace cannot be made,
the run warns and goes on without it, or refuses to start when
``HASKAP_SANDBOX_TESTS=required``; with ``HASKAP_LIVE_PROVIDER_TESTS=1`` it is
not made.

A file's tests run together in one worker, in order, except a long file
whose tests share nothing (tests/support/parallel_plugin.py).

Everything a run makes is under one root, ``<temp>/haskap-tests-<id>``, with an
ownership marker (tests/support/testroot.py): each worker's temporary directory and
``$TMPDIR``, the queue and the logs (``logs/``), the browsers' profiles, the
ports and the processes the tests started. The root is removed when the run
passes, fails to start, or is interrupted (Ctrl-C, SIGTERM). After a failed run
only the logs and the failing tests' directories stay; the newest two such roots
are kept and older ones are removed at the next start, as are those of runs that
were killed: only a root with the marker whose creator no longer runs, and only
the processes the run recorded (same pid, start time and boot, checked through a
pidfd before each signal) or that carry its root in their environment; never a
process found by its name or command line.
``--prune-stale`` removes all of them now. A run refuses to start when the
temporary directory has less than 6 GB free (``--min-free-gb``,
``HASKAP_TEST_MIN_FREE_GB``); ``HASKAP_TEST_TMP`` puts the roots elsewhere.
During a run the free space is read again every 10 seconds: below 2 GB it says
so once, and below 0.5 GB it stops the workers and returns 3, before a full disk
fails every test at once.

Each test's time is kept in ``.pytest_cache/haskap-durations.json`` (generated,
not tracked) and orders the next run, longest first; the checked-in seed
``scripts/test_timings_seed.json`` (``--write-seed`` regenerates it) orders a
checkout that has none yet. Timings only order the work: a test with no time,
or a renamed or moved one, gets a default weight and runs all the same, and a
missing or damaged timing file is ignored with a warning (the cache is
rewritten whole at the end). After the run, the tests the workers ran must be
exactly the tests they collected, else the run fails and names the difference.
Concurrent runs share only the cache files (read at the start; merged under a
lock, written atomically at the end); ``HASKAP_TEST_CACHE`` names another
directory for them, ``HASKAP_TEST_SEED`` another seed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from harness.runtime import file_lock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.runtime import run_control
from harness.runtime.run_env import subprocess_env
from tests.support import readguard, testroot
from tests.support.parallel_plugin import selection_digest

CACHE = Path(os.environ.get("HASKAP_TEST_CACHE") or ROOT / ".pytest_cache")
DURATIONS = CACHE / "haskap-durations.json"
SEED = Path(os.environ.get("HASKAP_TEST_SEED") or ROOT / "scripts" / "test_timings_seed.json")
LASTFAILED = CACHE / "v" / "cache" / "lastfailed"


# Returns: The default worker count: HASKAP_TEST_WORKERS when a positive
#   integer, else half the cores, at least 2 and at most 12 (a journey's worker
#   spends much of its time waiting on its UI's children).
def _workers() -> int:
    env = os.environ.get("HASKAP_TEST_WORKERS", "")
    return int(env) if env.isdigit() and int(env) > 0 else max(2, min(12, (os.cpu_count() or 2) // 2))


# Returns: A JSON file's object, or {} when it is missing, unreadable or not an
#   object.
def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Returns: A timing file's {node id or file: seconds}: {} when missing; when
#   damaged (not JSON, not an object, or entries that are not a finite number
#   of seconds), what is usable, with a warning. Timings only order the work.
def _load_weights(path: Path) -> dict[str, float]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        print(f"run_tests: warning: cannot read the timing file {path} ({e}); "
              "tests without a time get the default weight", file=sys.stderr)
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        data, problem = None, f"not JSON: {e}"
    else:
        problem = "" if isinstance(data, dict) else f"a JSON {type(data).__name__}, not an object"
    if not isinstance(data, dict):
        print(f"run_tests: warning: ignoring the damaged timing file {path} ({problem}); "
              "tests without a time get the default weight", file=sys.stderr)
        return {}
    good = {k: float(v) for k, v in data.items()
            if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v) and v >= 0}
    if len(good) < len(data):
        print(f"run_tests: warning: ignoring {len(data) - len(good)} damaged entries of the timing file "
              f"{path}", file=sys.stderr)
    return good


# Replaces path whole (temporary file, rename), so a run reading it never sees
# a half-written file.
def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# Holds an exclusive lock for a read-modify-write of the shared cache files by
# concurrent runs.
@contextlib.contextmanager
def _locked():
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / "haskap-cache.lock", "w", encoding="utf-8") as fh:
        file_lock.flock(fh, file_lock.LOCK_EX)
        yield


# Returns: The workers' arguments, with --lf resolved to node ids and
#   --junitxml taken out (it is merged here).
def _pytest_args(rest: list[str]) -> tuple[list[str], str]:
    args, junit = [], ""
    it = iter(rest)
    for a in it:
        if a in ("--lf", "--last-failed"):
            failed = sorted(_load(LASTFAILED))
            if not failed:
                print("run_tests: nothing failed last time; running the selection")
            args.extend(failed)
        elif a.startswith(("--junitxml=", "--junit-xml=")):
            junit = a.split("=", 1)[1]
        elif a in ("--junitxml", "--junit-xml"):
            junit = next(it, "")
        else:
            args.append(a)
    if not any(not a.startswith("-") for a in args):
        args.append("tests/")
    return args, junit


# Writes one <testsuites> file at out from the workers' JUnit files; a missing
# or unreadable part is skipped.
def _merge_junit(parts: list[Path], out: str) -> None:
    suites = ET.Element("testsuites")
    for p in parts:
        try:
            tree = ET.parse(p)
        except (OSError, ET.ParseError):
            continue
        r = tree.getroot()
        suites.extend(r.findall("testsuite") if r.tag == "testsuites" else [r])
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suites).write(out, encoding="utf-8", xml_declaration=True)


# Writes scripts/test_timings_seed.json: each file's total and, by name, the
# tests that take long seconds or more, for the checkout's test files that
# still exist (enough to order a first run).
# Returns: 0, or 1 when there are no times of this checkout's tests yet.
def _write_seed(long: float = 2.0) -> int:
    tests = {n: t for n, t in _load_weights(DURATIONS).items()
             if n.startswith("tests/") and (ROOT / n.split("::", 1)[0]).is_file()}
    if not tests:
        print(f"run_tests: no times of this checkout's tests yet in {DURATIONS}; run the suite first")
        return 1
    files: dict[str, float] = {}
    for nodeid, sec in tests.items():
        path = nodeid.split("::", 1)[0]
        files[path] = files.get(path, 0.0) + sec
    seed = {**{f: round(t, 1) for f, t in files.items()},
            **{n: round(t, 1) for n, t in tests.items() if t >= long}}
    _write_atomic(SEED, json.dumps(seed, indent=0, sort_keys=True) + "\n")
    print(f"run_tests: wrote {SEED} ({len(files)} files, {len(seed) - len(files)} long tests)")
    return 0


# Returns: The progress line: elapsed seconds, files done (of n_files) and
#   workers running.
def _status(start: float, n_done: int, n_files: int, running: int) -> str:
    total = f"/{n_files}" if n_files else ""
    return f"run_tests: {time.monotonic() - start:6.0f} s  {n_done}{total} done, {running} workers running"


# --prune-stale: removes every owned test root whose creator is gone, the kept
# failed runs' included; nothing without the marker or whose creator runs.
# Returns: 0.
def _prune_all(base: Path) -> int:
    owned, unmarked = testroot.list_roots(base)
    gone = testroot.prune_stale(base, everything=True)
    for path in gone:
        print(f"run_tests: removed {path}")
    left = [r for r in owned if r["path"] not in gone]
    for r in left:
        print(f"run_tests: kept {r['path']} ({'its run is still going' if r['alive'] else 'could not be removed'})")
    if unmarked:
        print(f"run_tests: {len(unmarked)} {testroot.PREFIX}* directories have no ownership marker and "
              "were not touched; remove them by hand if they are yours")
    if not gone and not left:
        print(f"run_tests: no stale test root under {base}")
    return 0


# Runs cmd (one pytest, with a root of its own) and ends it as this process is
# told to: SIGTERM and SIGHUP are passed on as SIGTERM, Ctrl-C reaches it
# directly; a child that does not end within a minute is killed.
# Returns: Its exit status, or 2 when interrupted.
def _call(cmd: list[str]) -> int:
    if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:       # started in a script's background
        signal.signal(signal.SIGINT, signal.default_int_handler)
    proc = subprocess.Popen(
        cmd, cwd=ROOT,
        env=subprocess_env({k: v for k, v in os.environ.items() if k != testroot.ENV_ROOT}))
    told: list[int] = []

    # Notes the signal and raises KeyboardInterrupt.
    def on_term(signum, frame):
        told.append(signum)
        raise KeyboardInterrupt

    old = [signal.signal(s, on_term) for s in _HANGUPS]
    try:
        return proc.wait()
    except KeyboardInterrupt:
        if told:
            proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        return 2
    finally:
        for sig, handler in zip(_HANGUPS, old, strict=True):
            signal.signal(sig, handler)


# Parses the options, removes stale roots, checks free space and the read
# guard, then runs pytest serially (-n 1 or less) or in parallel.
# Returns: 3 when the run refuses to start (free space, read guard) or stops
#   because the free space ran out during it; pytest's
#   exit status in the serial case (2 when interrupted); otherwise 0 when all
#   passed, 1 on any failure or mismatch, 2 when interrupted, 5 when no test
#   ran. --write-seed returns _write_seed()'s status and --prune-stale 0, before
#   anything runs.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], add_help=True)
    ap.add_argument("-n", type=int, default=_workers(), help="worker processes (default %(default)s)")
    ap.add_argument("--keep-tmp", action="store_true", help="keep the run's whole root")
    ap.add_argument("--prune-stale", action="store_true",
                    help="remove the roots of finished or killed runs (the marked ones whose creator is "
                         "gone), and exit")
    ap.add_argument("--min-free-gb", type=float, default=None,
                    help=f"refuse to start with less free space than this under the temp directory "
                         f"(default {testroot.DEFAULT_MIN_FREE_GB:g}, or ${testroot.ENV_MIN_FREE})")
    ap.add_argument("--write-seed", action="store_true",
                    help=f"write the timing seed ({SEED}) from this checkout's recorded times, and exit")
    opts, rest = ap.parse_known_args(argv)
    # The workers' output is UTF-8 and quoted as it is; a console or file in another code page
    # (Windows' cp1252) shows what it cannot hold escaped rather than ending the report.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    # Every worker, and everything it starts, under test mode: the person's own
    # Haskap data is refused even where the read guard cannot be made
    # (harness.paths.test_mode).
    os.environ["HASKAP_TEST_MODE"] = "1"
    if opts.write_seed:
        return _write_seed()
    base = testroot.base_dir()
    if opts.prune_stale:
        return _prune_all(base)
    args, junit = _pytest_args(rest)

    # What earlier runs left that is theirs to remove (killed runs; failed ones
    # beyond the newest two), then the free space the run needs.
    for path in testroot.prune_stale(base):
        print(f"run_tests: removed the stale root {path}")
    problem = testroot.preflight(base, min_free_gb=opts.min_free_gb)
    if problem:
        print(f"run_tests: not starting: {problem}", file=sys.stderr)
        return 3
    guard = _read_guard()
    if guard is None:
        return 3
    if opts.n <= 1:
        return _call(_guarded([sys.executable, "-m", "pytest", *args] + ([f"--junitxml={junit}"] if junit else []),
                              guard))
    return _parallel(opts, args, junit, base, guard)


# Returns: What the workers may not read (tests/support/readguard.py): the
#   person's Haskap places, live instances' data and the provider sign-ins,
#   masked in a namespace of the workers' own; {} where it cannot be made and
#   is not required; None when required and missing.
def _read_guard() -> dict | None:
    if os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") == "1":
        return {}
    why = readguard.usable()
    if not why:
        return readguard.host_plan(str(ROOT), tmp=str(testroot.base_dir()))
    if os.environ.get("HASKAP_SANDBOX_TESTS", "") == "required":
        print(f"run_tests: not starting: the read guard cannot be made here ({why})", file=sys.stderr)
        return None
    print(f"run_tests: warning: the person's data is not hidden from the tests ({why})", file=sys.stderr)
    return {}


# Returns: cmd wrapped in the read guard, or unchanged when guard is empty.
def _guarded(cmd: list[str], guard: dict) -> list[str]:
    return readguard.command(cmd, guard) if guard else cmd


# The signals that ask the run to end besides Ctrl-C, and the one that kills a worker: Windows
# has neither SIGHUP nor SIGKILL (there a worker is ended outright, _signal_worker).
_HANGUPS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))
_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


# Signal handler: raises KeyboardInterrupt.
def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


# Creates the run's root, starts opts.n pytest workers that share one queue
# (each in its own session and process group, pinned with a pidfd as it starts,
# output in logs/), shows progress until they end, stops any process the tests
# left running, and reports. However the run ends, every worker's group is
# killed through its pidfd (what a worker that ended left in its group too, and
# never a group that took the number since) and the root is finished by
# testroot.finish() (removed, or kept in part after a failure).
# Returns: The exit status main() describes.
def _parallel(opts, args: list[str], junit: str, base: Path, guard: dict) -> int:
    root = testroot.create_root(base, kind="run")
    queue, logs = root / "queue", root / "logs"
    queue.mkdir()
    logs.mkdir()
    (root / "tmp").mkdir()
    procs: list[tuple[subprocess.Popen, object]] = []
    pins: dict[int, int] = {}                  # worker pid -> its pidfd
    # Windows: every worker, and all it starts, in one job that ends them when it is closed
    # (below): what each worker's own process group is elsewhere.
    job = run_control.kill_on_close_job() if sys.platform == "win32" else None
    old = {s: signal.getsignal(s) for s in (signal.SIGINT, *_HANGUPS)}
    # SIGINT too, though it is the default: started in the background of a script
    # it is ignored, and so would be the workers' (they inherit what is ignored).
    for sig in (signal.SIGINT, *_HANGUPS):
        signal.signal(sig, _raise_interrupt)
    outcome, rc, keep_args = "interrupted", 2, {}
    try:
        weights = {**_load_weights(SEED), **_load_weights(DURATIONS)}
        (queue / "weights.json").write_text(json.dumps(weights), encoding="utf-8")
        env = {**os.environ, "HASKAP_TEST_QUEUE": str(queue), "PYTHONUNBUFFERED": "1",
               testroot.ENV_ROOT: str(root), "TMPDIR": str(root / "tmp")}
        start = time.monotonic()
        for i in range(opts.n):
            log = open(logs / f"w{i}.log", "w", encoding="utf-8")  # noqa: SIM115 - the worker's, closed below
            cmd = [sys.executable, "-m", "pytest", "-p", "tests.support.parallel_plugin", "-p", "no:cacheprovider",
                   "-o", "console_output_style=classic", f"--basetemp={root / f'w{i}'}",
                   f"--junitxml={logs / f'w{i}.xml'}", *args]
            p = subprocess.Popen(_guarded(cmd, guard), cwd=ROOT,
                                 env=subprocess_env({**env, "HASKAP_TEST_WORKER": str(i)}),
                                 stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 start_new_session=True,
                                 # Windows: suspended until it is in the job, so nothing it
                                 # starts (a virtual environment's python.exe starts the
                                 # interpreter at once) is outside it.
                                 creationflags=run_control.CREATE_SUSPENDED if job else 0)
            procs.append((p, log))
            if job is not None:
                run_control.join_job(job, p)
                run_control.resume_started(p)
            pinned = run_control.pin_child(p)
            if pinned is not None:
                pins[p.pid] = pinned[0]
            testroot.register_process(p.pid, "worker", root)
        print(f"run_tests: {opts.n} workers; logs in {logs}/", flush=True)
        tty, last = sys.stdout.isatty(), 0.0
        space_said: set = set()
        last_space, out_of_space = 0.0, False
        ended: set[int] = set()
        while any(p.poll() is None for p, _ in procs):
            time.sleep(0.5)
            now = time.monotonic()
            # A worker that ends while others run is said at once, with its exit status: the
            # report comes only when all are done, and what ended it is easiest to find now.
            for n, (p, _) in enumerate(procs):
                if p.poll() is not None and n not in ended:
                    ended.add(n)
                    print(("\n" if tty else "") + f"run_tests: worker {n} ended with "
                          f"{p.returncode} at {time.monotonic() - start:.0f} s", flush=True)
            # The free space, again every 10 seconds: the temp directory is shared.
            if now - last_space >= 10 and not out_of_space:
                last_space = now
                note, stop = testroot.space_check(base, space_said)
                if note:
                    print(("\n" if tty else "") + "run_tests: " + note, flush=True)
                if stop:
                    out_of_space = True
                    _stop_workers(procs, pins)
            if (tty and now - last >= 1) or now - last >= 60:
                last = now
                n_files = len(_load(queue / "order.json").get("units", []))
                n_done = len(list((queue / "done").glob("*"))) if (queue / "done").exists() else 0
                line = _status(start, n_done, n_files, sum(p.poll() is None for p, _ in procs))
                print(("\r" + line) if tty else line, end="" if tty else "\n", flush=True)
        if tty:
            print()
        wall = time.monotonic() - start
        stopped = testroot.stop_recorded(root)
        if stopped:
            print(f"run_tests: stopped {len(stopped)} process(es) the tests left running: "
                  + "; ".join(f"{pid} {head[:60]}" for pid, head in stopped), flush=True)
        rc, ok, failed = _report(procs, wall, queue, logs, junit)
        if out_of_space:
            rc, ok = 3, False
        outcome = "kept" if opts.keep_tmp else "passed" if ok else "failed"
        keep, ids = testroot.failing_dirs(root)
        keep_args = {"keep": keep, "failed": ids or failed}
    except KeyboardInterrupt:
        # A second Ctrl-C or SIGTERM while the workers end: they are killed below.
        with contextlib.suppress(KeyboardInterrupt):
            _stop_workers(procs, pins)
        print("\nrun_tests: interrupted; everything this run made is removed")
        rc, outcome, keep_args = 2, "interrupted", {}
    finally:
        # Whatever ended the run, it leaves nothing running and nothing of its own.
        for sig in (signal.SIGINT, *_HANGUPS):
            signal.signal(sig, signal.SIG_IGN)
        for p, log in procs:
            _signal_worker(p, pins, _KILL)
            p.wait()
            log.close()
        if job is not None:
            run_control.close_job(job)         # and what the tests left running with them
        for fd in pins.values():
            os.close(fd)
        left = testroot.finish(root, outcome, **keep_args)
        for sig, handler in old.items():
            signal.signal(sig, handler)
    if left is not None:
        what = "everything" if outcome == "kept" else "the logs and the failing tests' directories"
        print(f"run_tests: kept {what} in {left} (the newest {testroot.KEEP_FAILED} such runs stay; "
              "`run_tests.py --prune-stale` removes them)")
    return rc


# Sends sig to worker p's process group through the pidfd pinned when it
# started (run_control.signal_group): the group it leads, also after it ended
# while a member is left, never a group that took the number later. A worker
# that could not be pinned is signalled alone, and only while unreaped.
def _signal_worker(p: subprocess.Popen, pins: dict[int, int], sig: int) -> None:
    fd = pins.get(p.pid)
    if fd is not None:
        run_control.signal_group(fd, p.pid, sig)
    elif p.poll() is None:
        with contextlib.suppress(OSError):
            if sys.platform == "win32":
                # A Windows process takes no signal but its end (TerminateProcess); what the
                # worker started is stopped by testroot.stop_recorded.
                p.kill()
            else:
                p.send_signal(sig)


# On Ctrl-C or SIGTERM, asks each worker to end as a Ctrl-C ends a pytest, and
# kills one that does not within a minute.
def _stop_workers(procs, pins: dict[int, int]) -> None:
    for p, _ in procs:
        if p.poll() is None:
            _signal_worker(p, pins, signal.SIGINT)
    for p, _ in procs:
        try:
            p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            _signal_worker(p, pins, _KILL)


# Merges the run's times into the cache (a damaged cache is replaced). A test
# renamed or removed in a file the run collected loses its time; so does any
# test of a file gone from this checkout when node ids are relative to it.
def _save_durations(ordered: dict, done: list[dict]) -> None:
    with _locked():
        saved = _load_weights(DURATIONS)
        collected = set(ordered.get("collected", []))
        if collected:
            files = {n.split("::", 1)[0] for n in collected}
            saved = {n: t for n, t in saved.items() if n in collected or n.split("::", 1)[0] not in files}
        if ordered.get("rootdir") == str(ROOT):
            saved = {n: t for n, t in saved.items()
                     if not n.startswith("tests/") or (ROOT / n.split("::", 1)[0]).is_file()}
        for d in done:
            saved.update(d.get("tests") or {})
        _write_atomic(DURATIONS, json.dumps(saved, indent=0, sort_keys=True))


# Returns: What differs between the tests collected for running and the tests
#   the workers ran (every worker must have collected the same selection and
#   each selected test run exactly once); empty when they match.
def _unaccounted(ordered: dict, done: list[dict], summaries: list[dict]) -> list[str]:
    selected = ordered.get("selected")
    if selected is None:
        return []                       # nothing was scheduled (collection errors, --collect-only)
    problems = []
    digest = selection_digest(selected)
    differ = [str(i) for i, s in enumerate(summaries) if s.get("selected") not in (None, digest)]
    if differ:
        problems.append(f"workers {', '.join(differ)} collected a different selection than the "
                        f"{len(selected)} tests scheduled")
    ran: dict[str, int] = {}
    for d in done:
        for n in d.get("tests") or {}:
            ran[n] = ran.get(n, 0) + 1
    want = set(selected)
    if not_run := sorted(want - set(ran)):
        problems.append(f"{len(not_run)} collected tests not run: " + ", ".join(not_run[:20])
                        + (" ..." if len(not_run) > 20 else ""))
    if extra := sorted(set(ran) - want):
        problems.append(f"{len(extra)} tests run that were not scheduled: " + ", ".join(extra[:20]))
    if twice := sorted(n for n, k in ran.items() if k > 1):
        problems.append(f"{len(twice)} tests run more than once: " + ", ".join(twice[:20]))
    return problems


# Prints the workers' failures and combined counts, checks that every
# scheduled unit and test ran exactly once, saves the durations and the
# last-failed list, and merges the JUnit files when asked.
# Returns: (exit status, ok, failed node ids).
def _report(procs, wall: float, queue: Path, logs: Path, junit: str) -> tuple[int, bool, list[str]]:
    counts: dict[str, int] = {}
    failed: list[str] = []
    broken = []
    summaries = []
    for i, (p, _) in enumerate(procs):
        s = _load(queue / f"summary-{i}.json")
        summaries.append(s)
        if not s or p.returncode not in (0, 1, 5):
            broken.append(i)
        for k, v in s.get("counts", {}).items():
            # Every worker deselects the same tests; the rest are its own.
            counts[k] = max(counts.get(k, 0), v) if k == "deselected" else counts.get(k, 0) + v
        failed.extend(s.get("failed", []))
        text = (logs / f"w{i}.log").read_text(errors="replace", encoding="utf-8")
        marks = [text.find(m) for m in ("= FAILURES =", "= ERRORS =") if m in text]
        if marks and not (i and "during collection" in text):
            print(text[text.rfind("\n", 0, min(marks)) + 1:])
    for i in broken:
        tail = (logs / f"w{i}.log").read_text(errors="replace", encoding="utf-8")[-3000:]
        print(f"run_tests: worker {i} ended with {procs[i][0].returncode}; its log ends:\n{tail}")

    ordered = _load(queue / "order.json")
    order = ordered.get("units", [])
    done = [_load(p) for p in (queue / "done").glob("*")] if (queue / "done").exists() else []
    missing = sorted(set(order) - {d.get("unit") for d in done})
    if missing and not broken and not failed:
        print("run_tests: not run:", ", ".join(missing))
    # A failure that stopped the run early (-x) explains tests not run; a
    # different selection in some worker is wrong whatever else happened.
    problems = [p for p in _unaccounted(ordered, done, summaries)
                if not (broken or failed) or "different selection" in p]
    for p in problems:
        print(f"run_tests: collected and run differ: {p}")
    _save_durations(ordered, done)
    if order:
        with _locked():
            _write_atomic(LASTFAILED, json.dumps({n: True for n in sorted(set(failed))}, indent=2))
    if junit:
        _merge_junit(sorted(logs.glob("w*.xml")), junit)

    words = [f"{counts[k]} {k}" for k in ("passed", "failed", "error", "skipped", "xfailed", "xpassed",
                                          "deselected") if counts.get(k)]
    print(f"run_tests: {', '.join(words) or 'no tests ran'} in {wall:.1f} s with {len(procs)} workers")
    if failed:
        print("run_tests: failed:\n  " + "\n  ".join(dict.fromkeys(failed)))
    ok = not failed and not broken and not missing and not problems
    if not ok:
        return 1, False, failed
    return (0 if counts.get("passed") or counts.get("skipped") else 5), True, failed


if __name__ == "__main__":
    sys.exit(main())
