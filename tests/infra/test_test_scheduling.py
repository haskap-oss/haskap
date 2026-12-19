# tests/infra/test_test_scheduling.py
# Purpose: Checks that the parallel runner's timing data (scripts/run_tests.py,
#   tests/support/parallel_plugin.py) only orders the work: missing, damaged or stale
#   timings never leave a test out, and a run fails when the tests its workers ran differ
#   from those collected.
# Used by: pytest (scripts/run_tests.py collects it).
# The end-to-end tests run scripts/run_tests.py with three workers on a small synthetic
#   suite in tmp_path, with their own cache and seed paths.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import run_tests
from tests.support import parallel_plugin, testroot

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "scripts" / "run_tests.py"
CONFTEST = ("from tests.support.rootplugin import *  # noqa: F401,F403\n"
            "from tests.support.rootplugin import _browsers_end_with_their_module, "
            "_browsers_end_with_their_test  # noqa: F401\n")
SUITE = {
    "alpha": ("import pytest\n"
              "@pytest.mark.parametrize('n', [1, 2, 3])\n"
              "def test_p(n):\n    assert n\n"
              "def test_plain():\n    pass\n"),
    "beta": ("class TestGroup:\n"
             "    def test_one(self):\n        pass\n"
             "    def test_two(self):\n        pass\n"),
    "gamma": "def test_renamed_now():\n    pass\ndef test_kept():\n    pass\n",
}


# Per test: a synthetic suite of eight tests in tmp_path, a base for the runs' roots, and
#   cache and seed paths, none of them the checkout's.
@pytest.fixture
def where(tmp_path):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "conftest.py").write_text(CONFTEST, encoding="utf-8")
    for name, body in SUITE.items():
        (suite / f"test_{name}.py").write_text(body, encoding="utf-8")
    (tmp_path / "base").mkdir()
    return SimpleNamespace(suite=suite, cache=tmp_path / "cache", seed=tmp_path / "seed.json", tmp=tmp_path)


# Returns: the current environment without the test root and worker variables, pointed at
#   the fixture's base, cache and seed.
def _env(w) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in (testroot.ENV_ROOT, "HASKAP_TEST_QUEUE", "HASKAP_TEST_WORKER")}
    return {**env, testroot.ENV_BASE: str(w.tmp / "base"), "HASKAP_TEST_CACHE": str(w.cache),
            "HASKAP_TEST_SEED": str(w.seed), "PYTHONUNBUFFERED": "1"}


# The suite's folder as the root of its collection on Windows: pytest otherwise collects down
#   from the folder holding both the checkout and the temporary folder (the home folder there),
#   listing the temporary folder, where other test runs' roots come and go while it lists them.
def _rooted(w) -> tuple[str, ...]:
    return ("--rootdir", str(w.suite)) if sys.platform == "win32" else ()


# The warnings run_tests printed, but the read guard's (Windows has no Linux namespaces, so every
#   run there says the person's data is not hidden).
def _warnings(out: str) -> list[str]:
    return [line for line in out.splitlines() if "warning" in line
            and not (sys.platform == "win32" and "the read guard needs Linux namespaces" in line)]


# Runs scripts/run_tests.py with three workers on the fixture's suite.
# Returns: (exit code, stdout plus stderr).
def _run(w, *args: str) -> tuple[int, str]:
    done = subprocess.run([sys.executable, str(RUNNER), "-n", "3", "-q", *_rooted(w), *args,
                           str(w.suite)], cwd=ROOT,
                          env=_env(w), capture_output=True, text=True, timeout=180, check=False)
    return done.returncode, done.stdout + done.stderr


# Returns: the node ids that a plain pytest --collect-only -q finds in the same suite with
#   args.
# Errors: Raises AssertionError when collection fails or finds nothing.
def _collected(w, *args: str) -> set[str]:
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                           *_rooted(w), *args, str(w.suite)], cwd=ROOT, env=_env(w),
                          capture_output=True, text=True,
                          timeout=120, check=False)
    ids = {line for line in done.stdout.splitlines() if "::" in line}
    assert done.returncode == 0 and ids, done.stdout + done.stderr
    return ids


# Returns: the node ids the workers ran, read from the durations cache (it keeps each test's
#   time).
def _ran(w) -> set[str]:
    return set(json.loads((w.cache / "haskap-durations.json").read_text(encoding="utf-8")))


# Checks that a first run with no seed and no cache runs every collected test without a
#   warning.
def test_with_no_timings_at_all_every_collected_test_runs(where):
    assert not where.seed.exists() and not where.cache.exists()
    code, out = _run(where)
    assert code == 0, out
    assert not _warnings(out), "no timings is the normal first run, not damage"
    assert _ran(where) == _collected(where)
    assert len(_ran(where)) == 8


# Checks that a -k selection runs exactly what the same selection collects.
def test_a_selection_runs_exactly_what_the_same_selection_collects(where):
    code, out = _run(where, "-k", "not plain and not two")
    assert code == 0, out
    assert _ran(where) == _collected(where, "-k", "not plain and not two")
    assert len(_ran(where)) == 6


# Checks that a damaged seed or cache file is named in a warning, every collected test still
#   runs, and the cache is rewritten as a valid map of numbers.
@pytest.mark.parametrize("damage", [b"\x00{not json", b"[1, 2, 3]", b'"just a string"',
                                    b'{"x": "slow", "y": -4, "z": NaN, "w": true, "": 1}'])
@pytest.mark.parametrize("which", ["seed", "cache"])
def test_a_damaged_timing_file_is_ignored_with_a_warning_and_nothing_is_left_out(where, damage, which):
    target = where.seed if which == "seed" else where.cache / "haskap-durations.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(damage)
    code, out = _run(where)
    assert code == 0, out
    assert "warning" in out and str(target) in out, out
    assert _ran(where) == _collected(where)
    saved = json.loads((where.cache / "haskap-durations.json").read_text(encoding="utf-8"))
    assert isinstance(saved, dict) and all(isinstance(v, float | int) for v in saved.values()), \
        "the cache is rewritten whole and valid"


# Checks that timings for moved files and renamed tests do not stop any collected test from
#   running, and that a renamed test's old entry is not kept.
def test_renamed_and_moved_tests_still_run_and_the_renamed_ones_lose_their_old_time(where):
    gamma = os.path.relpath(where.suite / "test_gamma.py", where.suite)
    where.seed.write_text(json.dumps({
        "tests/test_moved_away.py": 500.0,                     # a file that is somewhere else now
        "tests/test_moved_away.py::test_x": 400.0,
        "test_alpha.py": 0.1,                                   # a file total that undercounts its tests
    }), encoding="utf-8")
    where.cache.mkdir()
    (where.cache / "haskap-durations.json").write_text(json.dumps({
        f"{gamma}::test_renamed_before": 90.0,                  # the test's old name, in a collected file
        f"{gamma}::test_kept": 1.0,
    }), encoding="utf-8")
    code, out = _run(where)
    assert code == 0, out
    ran = _ran(where)
    assert ran == _collected(where), "every collected test ran; the cache holds nothing else"
    assert f"{gamma}::test_kept" in ran and f"{gamma}::test_renamed_now" in ran, "same node ids as recorded"
    assert f"{gamma}::test_renamed_before" not in ran, "a renamed test's old time goes with it"


# Checks that the run fails, naming a different selection, when one worker collects a test
#   the others do not.
def test_a_worker_that_collects_a_different_selection_fails_the_run(where):
    (where.suite / "test_delta.py").write_text(
        "import os\n"
        "def test_everywhere():\n    pass\n"
        "if os.environ.get('HASKAP_TEST_WORKER') == '1':\n"
        "    def test_only_in_one_worker():\n        pass\n", encoding="utf-8")
    code, out = _run(where)
    assert code == 1, out
    assert "collected and run differ" in out and "different selection" in out, out


# ------------------------------------------------------------ the pieces


# Checks that _load_weights returns {} for a missing file without a warning, keeps only
#   non-negative numbers, and warns about damaged entries or an unreadable file.
def test_loading_weights_keeps_what_is_usable_and_says_what_is_not(tmp_path, capsys):
    assert run_tests._load_weights(tmp_path / "absent.json") == {}
    assert capsys.readouterr().err == "", "a missing file is not damage"
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"a.py": 3, "a.py::t": 1.5, "b.py": "x", "c.py": -1, "d.py": None}), encoding="utf-8")
    assert run_tests._load_weights(f) == {"a.py": 3.0, "a.py::t": 1.5}
    assert "3 damaged entries" in capsys.readouterr().err
    f.write_text("{truncated", encoding="utf-8")
    assert run_tests._load_weights(f) == {}
    assert "damaged" in capsys.readouterr().err


# Checks that unknown or damaged per-test weights get UNKNOWN_SECONDS and that splitting
#   into units keeps every test exactly once.
def test_unknown_or_damaged_weights_give_the_default_and_every_test_a_unit():
    tests = [SimpleNamespace(nodeid=f"t.py::test_{i}", _fixtureinfo=None) for i in range(3)]
    weights = {"t.py::test_0": "slow", "t.py": float("nan"), "t.py::test_1": 4.0}
    seconds = parallel_plugin._seconds("t.py", tests, weights)
    assert seconds == {"t.py::test_0": parallel_plugin.UNKNOWN_SECONDS, "t.py::test_1": 4.0,
                       "t.py::test_2": parallel_plugin.UNKNOWN_SECONDS}
    units, _ = parallel_plugin._units(tests, {"t.py": 10_000.0})
    assert sorted(t.nodeid for u in units.values() for t in u) == sorted(t.nodeid for t in tests)


# Checks that _unaccounted reports workers with a different selection, tests not run, tests
#   not scheduled and tests run more than once, and nothing when all agree.
def test_the_selection_check_names_every_difference():
    sel = ["a.py::x", "a.py::y", "b.py::z"]
    digest = parallel_plugin.selection_digest(reversed(sel))
    ok = run_tests._unaccounted({"selected": sel}, [{"tests": {"a.py::x": 1, "a.py::y": 1}}, {"tests": {"b.py::z": 1}}],
                                [{"selected": digest}, {"selected": digest}])
    assert ok == []
    bad = run_tests._unaccounted({"selected": sel},
                                 [{"tests": {"a.py::x": 1}}, {"tests": {"a.py::x": 1, "c.py::q": 1}}],
                                 [{"selected": digest}, {"selected": "other"}])
    text = "\n".join(bad)
    assert "workers 1 collected a different selection" in text
    assert "not run: a.py::y, b.py::z" in text and "not scheduled: c.py::q" in text
    assert "more than once: a.py::x" in text
    assert run_tests._unaccounted({}, [], []) == [], "nothing scheduled, nothing to compare"


# Checks that _save_durations leaves the cache unchanged for a run from another root, and
#   for this checkout's run drops entries whose file under tests/ no longer exists, keeping
#   entries outside tests/ and adding the run's new times.
def test_saving_forgets_files_gone_from_the_checkout_only_for_its_own_runs(tmp_path, monkeypatch):
    here = Path(__file__).resolve().relative_to(ROOT).as_posix()
    cache = tmp_path / "haskap-durations.json"
    monkeypatch.setattr(run_tests, "CACHE", tmp_path)
    monkeypatch.setattr(run_tests, "DURATIONS", cache)
    before = {f"{here}::test_old": 2.0, "tests/test_moved_somewhere_else.py::test_x": 9.0,
              "test_elsewhere.py::test_y": 1.0}
    cache.write_text(json.dumps(before), encoding="utf-8")
    run_tests._save_durations({"rootdir": "/somewhere/else"}, [])
    assert json.loads(cache.read_text(encoding="utf-8")) == before, "another root's node ids are not this checkout's files"
    run_tests._save_durations({"rootdir": str(ROOT)}, [{"tests": {f"{here}::test_new": 1.0}}])
    assert json.loads(cache.read_text(encoding="utf-8")) == {f"{here}::test_old": 2.0, f"{here}::test_new": 1.0,
                                             "test_elsewhere.py::test_y": 1.0}


# Checks that _write_seed returns 1 and writes nothing without recorded times, and otherwise
#   writes file totals and long tests (2 seconds or more) for existing test files only.
def test_the_seed_names_only_test_files_that_exist(tmp_path, monkeypatch, capsys):
    here = Path(__file__).resolve().relative_to(ROOT).as_posix()
    cache, seed = tmp_path / "haskap-durations.json", tmp_path / "seed.json"
    monkeypatch.setattr(run_tests, "DURATIONS", cache)
    monkeypatch.setattr(run_tests, "SEED", seed)
    assert run_tests._write_seed() == 1 and not seed.exists(), "nothing recorded: no seed"
    cache.write_text(json.dumps({f"{here}::test_a": 3.0, f"{here}::test_b": 0.5,
                                 "tests/test_gone_away.py::test_c": 7.0, "../x/test_d.py::test_d": 1.0}), encoding="utf-8")
    assert run_tests._write_seed() == 0
    assert json.loads(seed.read_text(encoding="utf-8")) == {here: 3.5, f"{here}::test_a": 3.0}
