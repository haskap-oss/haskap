# tests/support/rootplugin.py
# Purpose: The pytest side of tests/support/testroot.py: every pytest run works in a root.
# Used by: tests/conftest.py (imports its hooks and fixtures); tests/infra/test_test_infra.py and
#   tests/infra/test_test_scheduling.py load it with `import *` in the scratch suites they run.
# A suite outside tests/ loads it the same way in its own conftest. Under scripts/run_tests.py the
# run's root is already made ($HASKAP_TEST_ROOT) and this attaches to it; under plain pytest it makes
# a root of its own, and ends it: removed when the run passes or is interrupted; after failures only
# the failing tests' directories stay (the newest two such roots are kept, at the next start the
# older ones go).
# Both ways: $TMPDIR is the root's tmp, so what the code under test makes with tempfile is the
# run's; every child process is recorded; a server asking for port 0 gets a port no server of this
# run bound lately; a browser a test started stops with the test; SIGTERM ends the run the way
# Ctrl-C does.

from __future__ import annotations

import atexit
import contextlib
import json
import os
import signal
import tempfile
import threading
import time
from pathlib import Path

import pytest

from tests.support import testroot

_state: dict = {"root": None, "own": False, "keep": [], "failed": [], "done": False, "kept": None}


# The SIGTERM and SIGHUP handler: ends the run the way Ctrl-C does.
# Errors: KeyboardInterrupt, always.
def _terminate(signum, frame):
    raise KeyboardInterrupt


# The watcher thread of a worker in someone else's root: when the run's creator has gone (killed),
# the worker ends itself and its children instead of running on with nobody to collect the result.
# Side effects: signals this process, stops its tracked and recorded children, and exits (143).
def _watch(root: Path, owner: dict) -> None:
    while True:
        time.sleep(2.0)
        if not testroot.owner_alive(owner):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(30.0)
            testroot.stop_tracked(grace=1.0)
            testroot.stop_recorded(root, by=os.getpid(), grace=1.0)
            os._exit(143)


# Hook: attaches to the run's root or makes one (pruning dead runs' roots first; on Windows,
# where no leftover can be verified by pid, joining a job that ends them when this exits), sets
# HASKAP_TEST_MODE, points TMPDIR and tempfile at its tmp, installs the process tracker and port
# quarantine, the exit and signal handlers, and the creator watcher for a worker. Once per process.
@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if _state["root"] is not None:
        return
    root = testroot.current_root()
    own = root is None
    if own:
        with contextlib.suppress(Exception):
            testroot.prune_stale()          # dead runs' roots (the marked ones only)
        root = testroot.create_root(kind="session")
        os.environ[testroot.ENV_ROOT] = str(root)
        testroot.end_children_with_this_process()     # Windows: a run_tests worker's job is its own
        if getattr(config.option, "basetemp", None) is None:
            config.option.basetemp = str(root / "pt")
    tmp = root / "tmp"
    tmp.mkdir(exist_ok=True)
    (root / "failed").mkdir(exist_ok=True)
    # Under test mode, for this process and every child (harness.paths.test_mode).
    os.environ["HASKAP_TEST_MODE"] = "1"
    os.environ["TMPDIR"] = str(tmp)
    tempfile.tempdir = str(tmp)
    _state.update(root=root, own=own)
    testroot.install_process_tracker()
    testroot.install_port_quarantine()
    atexit.register(_at_exit)
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is None:                                # Windows has no SIGHUP
            continue
        with contextlib.suppress(ValueError):          # not the main thread
            signal.signal(sig, _terminate)
    if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:      # started in a script's background
        with contextlib.suppress(ValueError):
            signal.signal(signal.SIGINT, signal.default_int_handler)
    owner = testroot.read_owner(root)
    if not own and owner and owner["pid"] != os.getpid():
        threading.Thread(target=_watch, args=(root, owner), daemon=True).start()


# Records a failed test's tmp_path to keep and its node id, also in the root's failed/<pid>.jsonl
# for the runner.
def _note_failure(item) -> None:
    root = _state["root"]
    path = (getattr(item, "funcargs", None) or {}).get("tmp_path")
    if root is None or not path:
        return
    path = Path(path)
    if path not in _state["keep"]:
        _state["keep"].append(path)
        _state["failed"].append(item.nodeid)
    with contextlib.suppress(OSError), open(root / "failed" / f"{os.getpid()}.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"nodeid": item.nodeid, "path": str(path)}) + "\n")


# Windows' error when this user may not create a symbolic link (ERROR_PRIVILEGE_NOT_HELD: only
# an administrator, or anyone with Developer Mode on, may).
_NO_SYMLINK_PRIVILEGE = 1314


# Hook wrapper: notes each failing report's test. On Windows, a test that failed only because it
# could not create a symbolic link is reported skipped, with that reason (as CPython's own tests
# skip_unless_symlink): it says nothing about the code under test there.
@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    exc = call.excinfo.value if call.excinfo is not None else None
    if (report.failed and testroot._PLATFORM == "win32" and isinstance(exc, OSError)
            and getattr(exc, "winerror", None) == _NO_SYMLINK_PRIVILEGE):
        report.outcome = "skipped"
        why = ("Skipped: it makes a symbolic link, which Windows allows only an administrator "
               "or with Developer Mode on")
        report.longrepr = (str(item.path), item.location[1] or 0, why)
        return report
    if report.failed:
        _note_failure(item)
    return report


# Ends the run (exit status `code`): what it started stops, and a root of its own is removed or
# reduced to its failing tests' directories. Only the first call acts.
def _end(code: int) -> None:
    if _state["done"] or _state["root"] is None:
        return
    _state["done"] = True
    root = _state["root"]
    testroot.stop_tracked(grace=2.0)
    testroot.stop_recorded(root, by=os.getpid(), grace=2.0)
    if not _state["own"]:
        return
    # Only a failing test's directory inside the root is kept (one under a
    # --basetemp of the person's own is theirs to keep or remove).
    keep = [p for p in _state["keep"] if p.exists() and testroot.inside(p, root)]
    if code == 1 and keep:
        _state["kept"] = testroot.finish(root, "failed", keep=keep, failed=_state["failed"])
    else:
        testroot.finish(root, "passed" if code in (0, 5) else "interrupted")


# At interpreter exit, ends the run as interrupted if nothing ended it before.
def _at_exit() -> None:
    _end(2)


# Hook: ends the run with the session's exit status.
@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    _end(int(exitstatus))


# Hook: says where the failing tests' directories are kept, when they are.
def pytest_terminal_summary(terminalreporter):
    if _state["kept"]:
        terminalreporter.write_line(
            f"haskap tests: the failing tests' directories are kept in {_state['kept']} "
            f"(the newest {testroot.KEEP_FAILED} such runs stay; older ones are removed at the next start)")


# Fixture (autouse, function scope): a browser (or other helper process of kind chrome) a test or
# its function-scoped fixtures started stops when the test ends, passed or failed: no page outlives
# its test to poll a port a later test binds.
@pytest.fixture(autouse=True)
def _browsers_end_with_their_test():
    mark = testroot.tracked_mark()
    yield
    testroot.stop_tracked("chrome", mark, grace=2.0)


# Fixture (autouse, module scope): the same for browsers a module-scoped fixture started.
@pytest.fixture(autouse=True, scope="module")
def _browsers_end_with_their_module():
    mark = testroot.tracked_mark()
    yield
    testroot.stop_tracked("chrome", mark, grace=2.0)
