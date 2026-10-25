# tests/review_gate/test_failing_tests.py
# Purpose: Checks that failing test ids are parsed from a real pytest run and carried
#   through run_ticket into the audit log, so the correlated-failure rate is computed
#   from recorded ids.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The tests drive the production path: a real failing suite through run_tests, its
# parsed ids into the build event through the real run_ticket, and the signature
# computed from the log by harness.record.aggregates.compute.

from __future__ import annotations

import asyncio
import dataclasses
import shlex
import sys
from pathlib import Path

import pytest

from harness.models import BuildResult, Diff
from harness.pipeline import run_ticket
from harness.record.aggregates import compute
from harness.record.audit import AuditLog
from harness.runtime.testing import SUMMARY_LINES, failing_test_ids, run_tests
from tests.execution.test_pipeline import _approaches, _stages

# This interpreter, not whichever `python` is first on PATH.
PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider"


# Writes test_suite.py under `root` with `passing` passing tests and one failing test
# per name in `failing`. Returns: root.
def _suite(root: Path, failing: list[str], passing: int = 1) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    body = [f"def test_ok_{i}():\n    assert True\n" for i in range(passing)]
    body += [f"def {name}():\n    assert False, '{name}'\n" for name in failing]
    (root / "test_suite.py").write_text("\n".join(body))
    return root


# Checks that run_tests reports the node ids of the failing tests of a real suite.
def test_the_ids_of_a_real_failing_suite_are_parsed(tmp_path):
    root = _suite(tmp_path / "s", ["test_empty_list", "test_remainder"])
    results = run_tests(command=PYTEST, cwd=root)
    assert results.passed is False
    assert set(results.failing_tests) == {"test_suite.py::test_empty_list",
                                          "test_suite.py::test_remainder"}


# Checks that every failing id is parsed even when the kept summary is cut to
# SUMMARY_LINES lines.
def test_ids_survive_the_summary_being_truncated(tmp_path):
    names = [f"test_case_{i:02d}" for i in range(SUMMARY_LINES + 10)]
    root = _suite(tmp_path / "s", names)
    results = run_tests(command=PYTEST, cwd=root)
    assert len(results.summary.splitlines()) <= SUMMARY_LINES
    assert len(results.failing_tests) == len(names)


# Checks that a passing suite reports no failing tests.
def test_a_green_suite_names_nothing(tmp_path):
    root = _suite(tmp_path / "s", [])
    results = run_tests(command=PYTEST, cwd=root)
    assert results.passed and results.failing_tests == ()


# Checks that FAILED and ERROR short-summary lines, with or without a message or
# parameters, yield the test id.
@pytest.mark.parametrize("line,expected", [
    ("FAILED tests/a.py::test_x - AssertionError: boom", "tests/a.py::test_x"),
    ("FAILED tests/a.py::test_y[1-2]", "tests/a.py::test_y[1-2]"),
    ("ERROR tests/a.py::test_z - fixture 'db' not found", "tests/a.py::test_z"),
])
def test_the_short_summary_line_forms(line, expected):
    assert failing_test_ids(f"...\n{line}\n1 failed") == (expected,)


# Runs one round of the real run_ticket with three stand-in builders, each carrying
# the result of running one of `suites` with pytest.
# Returns: the aggregates compute() derives from the round's audit log.
def _round_with(config, ticket, tmp_path, suites: list[Path]):
    base, _ = _stages(synth_action="revise")
    config = config.model_copy(update={"max_rounds": 1})
    results = [run_tests(command=PYTEST, cwd=s)
               for s in suites]
    order = {a.id: i for i, a in enumerate(_approaches())}

    # Stand-in build stage: returns a BuildResult for the approach carrying its suite's
    # real test results.
    async def build(t, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}", model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch=f"p{approach.id}", files=("src/a.py",), lines_changed=1),
            test_results=results[order[approach.id]], worktree_path="/tmp/x",
        )

    audit = AuditLog(tmp_path, "run-corr")
    asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                           stages=dataclasses.replace(base, build=build),
                           audit=audit, human_approved=True))
    return compute(spans=[], audit=audit.entries())


# Checks that three builders failing the same test make the round a correlated failure.
def test_builders_failing_the_same_tests_are_correlated(config, ticket, tmp_path):
    suites = [_suite(tmp_path / f"s{i}", ["test_remainder"]) for i in range(3)]
    agg = _round_with(config, ticket, tmp_path, suites)
    assert agg.correlated_failure_rate.as_dict() == {"n": 1, "of": 1, "rate": 1.0}


# Checks that three builders failing different tests are not counted as correlated.
def test_builders_failing_different_tests_are_not(config, ticket, tmp_path):
    suites = [_suite(tmp_path / f"s{i}", [f"test_case_{i}"]) for i in range(3)]
    agg = _round_with(config, ticket, tmp_path, suites)
    assert agg.correlated_failure_rate.as_dict() == {"n": 0, "of": 1, "rate": 0.0}
