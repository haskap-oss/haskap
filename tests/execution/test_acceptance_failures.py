# tests/execution/test_acceptance_failures.py
# Purpose: Checks that the reason each acceptance test failed is kept: its kind and pytest
#   excerpt, the redacted output log beside results.json, and the bounded failures section
#   in the coordinator's and the next round's builder's briefs.
# Used by: pytest (scripts/run_tests.py collects it).
# Failure kinds are assertion, exception, environment, setup_error and collection_error. The
# sandboxed tests run the synthetic suites below for real on a copy of a candidate tree,
# confined like the acceptance tests, and skip without bubblewrap.

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.specialists import test_report

# Synthetic acceptance suite: one pass, an assertion failure, a missing import that prints a
#   bearer token (environment, and redaction), a raised KeyError, and a failing fixture.
SUITE = '''import os
import pytest


def test_ok():
    assert 1 + 1 == 2


def test_wrong_total():
    total = 2 + 2
    assert total == 5, "the total shown on the page"


def test_needs_a_browser():
    print("Authorization: Bearer abcd1234efgh5678ijkl9012")
    import playwright_not_here  # noqa: F401


def test_raises():
    {}["missing"]


@pytest.fixture
def server():
    raise RuntimeError("the fixture could not start its server")


def test_with_server(server):
    assert server
'''
# A test file that fails at collection.
BROKEN = "import does_not_exist_anywhere\n\ndef test_never():\n    pass\n"


# Skips the test when bubblewrap is unavailable, or fails it when HASKAP_SANDBOX_TESTS is
#   "required".
def _need_sandbox():
    from harness.machines import capabilities as exec_hosts

    if "bubblewrap" not in exec_hosts.local_capabilities():
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail("this computer lacks bubblewrap")
        pytest.skip("no bubblewrap here")


# Writes files (relative path to text) under tmp_path/candidate.
# Returns: the candidate root.
def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "candidate"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


# Each failing test gets its kind, cause and excerpt; the runner's end, the redacted output log,
#   failures.json and results.json are written to the artifact directory.
def test_each_failing_test_says_why_and_the_output_is_kept(tmp_path):
    _need_sandbox()
    from harness.specialists import engine

    root = _tree(tmp_path, {"README.md": "x\n"})
    art = tmp_path / "run" / "specialists" / "tests" / "candidate-a-r1"
    results, report = engine._overlay_and_report(root, {"tests/test_acc.py": SUITE}, art)
    assert results["tests/test_acc.py::test_ok"] == "passed"
    f = report["failures"]
    assert f["tests/test_acc.py::test_wrong_total"]["kind"] == "assertion"
    assert "the total shown on the page" in f["tests/test_acc.py::test_wrong_total"]["excerpt"]
    env = f["tests/test_acc.py::test_needs_a_browser"]
    assert env["kind"] == "environment" and "playwright_not_here" in env["cause"]
    assert f["tests/test_acc.py::test_raises"]["kind"] == "exception"
    assert "KeyError" in f["tests/test_acc.py::test_raises"]["cause"]
    setup = f["tests/test_acc.py::test_with_server"]
    assert setup["kind"] == "setup_error" and "could not start its server" in setup["excerpt"]
    assert "tests/test_acc.py::test_ok" not in f
    # How the runner ended, as witness re-runs say it.
    assert report["runner"]["end"] == "tests_failed"
    # Beside results.json: the output, redacted, and the failures.
    log = (art / "output.log").read_text()
    assert "test_wrong_total" in log and "abcd1234efgh5678ijkl9012" not in log
    assert "abcd1234efgh5678ijkl9012" not in json.dumps(report)
    saved = json.loads((art / "failures.json").read_text())
    assert saved["failures"] == f and saved["runner"]["end"] == "tests_failed"
    assert json.loads((art / "results.json").read_text()) == results


# A file that cannot be imported is reported as a collection_error, and the brief says it could
#   not be collected.
def test_a_file_that_cannot_be_collected_says_so(tmp_path):
    _need_sandbox()
    from harness.specialists import engine

    root = _tree(tmp_path, {"README.md": "x\n"})
    art = tmp_path / "run" / "specialists" / "tests" / "candidate-a-r1"
    results, report = engine._overlay_and_report(
        root, {"tests/test_acc.py": SUITE, "tests/test_broken.py": BROKEN}, art)
    assert results == {"tests/test_broken.py": "failed"}, "pytest stops at a collection error"
    f = report["failures"]["tests/test_broken.py"]
    assert f["kind"] == "collection_error" and "does_not_exist_anywhere" in f["cause"]
    assert report["runner"]["end"] == "collection_error"
    assert "could not be collected" in engine.failures_brief(report)


# A long excerpt is cut to EXCERPT_CHARS keeping its tail; a failed test with no FAILURES
#   section gets kind "unknown" and its summary line; passed tests are not listed.
def test_excerpts_are_bounded_and_a_missing_section_is_said():
    long = "\n".join(f"E   line {i}" for i in range(5000))
    text = ("=================================== FAILURES ===================================\n"
            "_________________________________ test_big _________________________________\n"
            + long + "\nE   AssertionError: big\n"
            "=========================== short test summary info ============================\n"
            "FAILED t.py::test_big - AssertionError: big\nFAILED t.py::test_gone\n")
    got = test_report.failures(text, {"t.py::test_big": "failed", "t.py::test_gone": "failed",
                                      "t.py::test_fine": "passed"})
    assert len(got["t.py::test_big"]["excerpt"]) <= test_report.EXCERPT_CHARS + 80
    assert "characters cut" in got["t.py::test_big"]["excerpt"]
    assert "AssertionError: big" in got["t.py::test_big"]["excerpt"], "the tail is kept"
    assert got["t.py::test_gone"]["kind"] == "unknown" and got["t.py::test_gone"]["excerpt"] == "FAILED t.py::test_gone"
    assert set(got) == {"t.py::test_big", "t.py::test_gone"}


# Builds an engine Hooks without running its constructor: empty results, test runs and
#   failures, no acceptance tests, and a team with no specialists.
def _hooks():
    from harness.specialists.engine import Hooks

    h = Hooks.__new__(Hooks)
    h.results, h.test_runs, h.test_failures, h.tests = {}, {}, {}, None
    h.team = SimpleNamespace(specialists=[], app={}, shares=lambda s, t: False)
    return h


# A recorded test report for candidate-a: one environment failure (no browser executable).
REPORTED = {"failures": {
    "tests/test_browser.py::test_browser_generate_preview_download": {
        "kind": "environment", "cause": "playwright._impl._errors.Error: Executable doesn't exist",
        "excerpt": "_ test_browser_generate_preview_download _\nE   playwright._impl._errors.Error: "
                   "Executable doesn't exist at /ms-playwright/chromium"}},
    "runner": {"end": "tests_failed", "words": "the tests ran and at least one failed"},
    "log": "specialists/tests/candidate-a-r1/output.log"}


# The coordinator's brief and the builder brief of the round right after carry the failures;
#   other rounds, and a candidate with no recorded reasons, get no failures section.
def test_the_coordinator_and_the_next_builder_are_told_why():
    from harness.specialists import engine

    h = _hooks()
    h.test_runs["candidate-a"] = {"tests/test_browser.py::test_browser_generate_preview_download": "failed",
                                  "tests/test_browser.py::test_other": "passed"}
    h.test_failures[(1, "candidate-a")] = REPORTED
    coord = h.coordinator_brief("candidate-a")
    assert "1 of 2 pass" in coord
    assert "environment problem (not the change's behaviour)" in coord
    assert "Executable doesn't exist" in coord and coord.rstrip().endswith(engine.FAILURES_END)
    assert h.builder_brief(1) == "", "round 1 has no earlier round"
    told = h.builder_brief(2)
    assert "candidate candidate-a, round 1" in told and "Executable doesn't exist" in told
    assert h.builder_brief(3) == "", "only the round just before"
    # Nothing recorded of why (an older record, or taken up from the origin): nothing said.
    h2 = _hooks()
    h2.test_runs["candidate-a"] = {"x": "failed"}
    h2.test_failures[(1, "candidate-a")] = {}
    assert engine.FAILURES_HEAD not in h2.coordinator_brief("candidate-a") + h2.builder_brief(2)


# test_report.brief stays near its size limit and says that it left failing tests out.
def test_the_brief_is_bounded_and_says_what_it_left_out():
    many = {f"t.py::test_{i}": {"kind": "assertion", "cause": "AssertionError", "excerpt": "E " * 400}
            for i in range(40)}
    text = test_report.brief(many, None, limit=4000)
    assert len(text) < 4800 and "more failing test(s), not shown here for size" in text


# Hooks._check_candidate records the failures, the runner's end and the output log on
#   acceptance_tests_run, the check's detail and the coordinator's brief carry them, and the
#   check's end records what was executed (check_provenance).
def test_check_candidate_records_why_on_acceptance_tests_run(tmp_path):
    _need_sandbox()
    import asyncio

    from harness.models import Diff
    from harness.record import events
    from harness.specialists import runners
    from harness.specialists.engine import Hooks

    root = _tree(tmp_path, {"README.md": "x\n"})
    recorded: list = []
    h = _hooks()
    h.run_dir = tmp_path / "run"
    h.origin_dir, h.by_diff, h.tests_from_origin = None, {}, False
    h.config = SimpleNamespace(gate=SimpleNamespace(denylist_paths=[]))
    h.audit = SimpleNamespace(record=recorded.append)
    h.team = SimpleNamespace(specialists=[], app={}, shares=lambda s, t: False, get=lambda r: None)
    h.tests = runners.AcceptanceTests(files={"tests/test_acc.py": SUITE}, tests=[], untestable=[],
                                      base_results={}, commit="0" * 40)
    build = SimpleNamespace(candidate_id="candidate-a", worktree_path=str(root), commit_sha="1" * 40,
                            builder_id="builder-a", diff=Diff(patch="", files=(), lines_changed=0))
    asyncio.run(Hooks._check_candidate(h, SimpleNamespace(id="T-1"), build, 1))
    [run] = [e for e in recorded if isinstance(e, events.AcceptanceTestsRun)]
    assert run.failures["tests/test_acc.py::test_needs_a_browser"]["kind"] == "environment"
    assert run.runner["end"] == "tests_failed"
    assert run.log == "specialists/tests/candidate-a-r1/output.log" and (h.run_dir / run.log).is_file()
    [ended] = [e for e in recorded if isinstance(e, events.CheckEnded)]
    assert "environment problem" in ended.detail and ended.detail.rstrip().endswith("FAILURES.")
    # Its provenance: the command the runner ran on the candidate's commit, its exit status,
    # the counts of its report lines and the kept log.
    p = ended.provenance
    assert p["source"] == "executed_by_haskap" and p["check"] == "acceptance_tests"
    assert p["command"] == "python -m pytest -q -rA tests/test_acc.py" and p["exit_code"] == 1
    assert p["state"] == "failed" and p["candidate"]["commit"] == "1" * 40
    assert p["evidence_path"] == run.log and p["counts"]["failed"] >= 1
    assert "playwright_not_here" in h.coordinator_brief("candidate-a")
