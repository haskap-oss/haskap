# Purpose: Real mixed-runner acceptance results, fail-closed gaps and provenance.
# Used by: pytest; all candidate code runs through the existing untrusted runner.
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from harness.decide import completeness as cp
from harness.decide import junit
from harness.runtime import untrusted

JS = "const {test}=require('node:test');\nconst assert=require('node:assert/strict');\n"


# Fixture (per test): the pinned Node first on PATH, where a candidate's JavaScript acceptance
#   test finds `node` (the runner starts the one on PATH, as a project's own test command does).
# Errors: Skips when the pinned Node is not installed, or fails then under
#   HASKAP_NODE_TESTS=required (make test-release, make test-browser).
@pytest.fixture
def node_on_path(monkeypatch):
    from harness.runtime import toolchains

    node = toolchains.node()
    if node is None:
        if os.environ.get("HASKAP_NODE_TESTS") == "required":
            pytest.fail("the pinned Node is not installed here: ./setup.sh install node")
        pytest.skip("the pinned Node is not installed here (./setup.sh install node)")
    monkeypatch.setenv("PATH", f"{node['bin']}{os.pathsep}{os.environ.get('PATH', '')}")


def test_mixed_runner_children_receive_only_runtime_environment(monkeypatch):
    from harness.decide.marked_runner import runner_environment

    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HASKAP_CHECK", "owned-check")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:12345")
    for name in ("OPENAI_API_KEY", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "UNRELATED_SECRET"):
        monkeypatch.setenv(name, "must-not-reach-test")
    environment = runner_environment()
    assert environment["PATH"] == "/usr/bin:/bin"
    assert environment["HASKAP_CHECK"] == "owned-check"
    assert environment["HTTPS_PROXY"] == "http://127.0.0.1:12345"
    assert "must-not-reach-test" not in environment.values()


@pytest.mark.toolchain
@pytest.mark.parametrize(("body", "expected"), [
    ("test('AC1 works',()=>assert.equal(2+2,4));", "passed"),
    ("test('AC1 breaks',()=>assert.equal(2+2,5));", "failed"),
    ("test.skip('AC1 later',()=>{});", "skipped"),
    ("", "skipped"),
    ("throw Error('cannot load');", "failed"),
    ("test('ok',()=>{}); test.skip('later',()=>{});", "skipped"),
])
def test_javascript_file_requires_a_complete_real_run(tmp_path, node_on_path, body,
                                                        expected):
    tree = tmp_path / "tree"
    tree.mkdir()
    rel = "checks/acceptance.cjs"
    source = "// covers: AC1\n" + JS + body
    ran = {}
    report, note = cp.run_marked_tests(
        tree, overlay={rel: source}, files=[rel], keep=tmp_path / "kept",
        python=sys.executable, ran=ran)
    assert report is not None, note
    ids = cp.acceptance_test_ids({rel: source})
    assert ids == [f"{rel}::__haskap_file__"]
    assert cp.results_from(report, ids) == {ids[0]: expected}
    assert cp.parse_tests(rel, source)[ids[0]][0] == {"AC1"}
    assert (tmp_path / "kept" / "runner-0.xml").is_file()
    assert (tmp_path / "kept" / "runner-0.log").is_file()
    assert not (tree / rel).exists(), "overlay must not alter the candidate"


@pytest.mark.toolchain
def test_mixed_python_and_javascript_keep_individual_python_results(tmp_path, node_on_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    sources = {"test_py.py": "def test_ac1():\n    assert 1 == 1\n",
               "acceptance.mjs": "import {test} from 'node:test';\ntest('AC2',()=>{});"}
    report, note = cp.run_marked_tests(
        tree, overlay=sources, files=list(sources), keep=tmp_path / "kept",
        python=sys.executable)
    assert report is not None, note
    assert cp.results_from(report, cp.acceptance_test_ids(sources)) == {
        "test_py.py::test_ac1": "passed", "acceptance.mjs::__haskap_file__": "passed"}


def test_unsupported_acceptance_is_required_not_silently_dropped(tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    sources = {"acceptance.ts": "// covers: AC1\ntest('works',()=>{});"}
    report, note = cp.run_marked_tests(
        tree, overlay=sources, files=list(sources), keep=tmp_path / "kept",
        python=sys.executable)
    assert report is not None, note
    assert cp.results_from(report, cp.acceptance_test_ids(sources)) == {
        "acceptance.ts::__haskap_file__": "failed"}


def test_unavailable_runner_does_not_pass(tmp_path, monkeypatch):
    tree = tmp_path / "tree"
    tree.mkdir()

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("missing runtime")

    monkeypatch.setattr(untrusted, "run", unavailable)
    ran = {}
    report, note = cp.run_marked_tests(
        tree, overlay={}, files=["acceptance.js"], keep=tmp_path / "kept",
        python=sys.executable, ran=ran)
    assert report is None and "FileNotFoundError" in note
    assert ran["exit_code"] is None and ran["ended_at"]


def test_missing_node_produces_an_error_case(tmp_path, monkeypatch):
    from harness.decide import marked_runner

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("node")

    monkeypatch.setattr(subprocess, "run", unavailable)
    assert marked_runner.run(sys.executable, str(tmp_path), str(tmp_path), ["x.js"]) == 1
    report = junit.parse_report(tmp_path / "junit.xml")
    assert report.count("error") == 1


@pytest.mark.toolchain
@pytest.mark.parametrize(("body", "passed"), [
    ("test('works',()=>assert.equal(2,2));", True),
    ("test('breaks',()=>assert.equal(2,3));", False),
    ("", False),
])
def test_evaluate_run_never_drops_javascript_acceptance(tmp_path, ticket, node_on_path, body,
                                                        passed):
    from harness.models import BuildResult, Diff, SuiteResults
    from harness.specialists.runners import AcceptanceTests

    tree = tmp_path / "tree"
    tree.mkdir()
    build = BuildResult(
        builder_id="a", approach_id="A0", branch="candidate", model="test", family="test",
        diff=Diff(patch="", files=(), lines_changed=0),
        test_results=SuiteResults(passed=True, command="test", summary="ok"),
        worktree_path=str(tree), commit_sha="1" * 40)
    tests = AcceptanceTests(files={"acceptance.cjs": "// covers: AC1\n" + JS + body},
                            tests=[], untestable=[], base_results={}, commit="")
    report = cp.evaluate_run(
        ticket=ticket.model_copy(update={"acceptance_criteria": ("The calculation works",)}),
        build=build, outcome=None, specialists=SimpleNamespace(tests=tests),
        run_dir=tmp_path / "run", round_no=1)
    assert report.acceptance["total"] == 1
    assert (report.acceptance["passed"] == 1) is passed
    assert bool(report.required_failed) is not passed


def test_timeout_is_interrupted_not_passed(tmp_path, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)

    monkeypatch.setattr(untrusted, "run", timeout)
    ran = {}
    report, note = cp.run_marked_tests(
        tmp_path, overlay={}, files=["acceptance.js"], keep=tmp_path / "kept",
        python=sys.executable, ran=ran)
    assert report is None and "TimeoutExpired" in note
    record = cp.marked_provenance(ran, report, check="completeness", candidate={})
    assert record["state"] == "interrupted" and record["exit_code"] is None


@pytest.mark.parametrize(("cases", "code", "state"), [
    ((), 0, "skipped"),
    ((junit.TestCase("", "test", "x", "passed"),), 1, "failed"),
    ((junit.TestCase("", "test", "x", "skipped"),), 0, "skipped"),
])
def test_empty_skipped_or_nonzero_run_provenance_never_passes(cases, code, state):
    record = cp.marked_provenance(
        {"argv": ["runner"], "exit_code": code}, junit.Report(cases),
        check="completeness", candidate={})
    assert record["state"] == state