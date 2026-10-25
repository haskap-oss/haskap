# tests/review_gate/test_witness_attribution.py
# Purpose: Checks that the evidence re-run attributes its result to the reviewer's own
#   test (the witness) from the runner's JUnit report, not from the exit code alone,
#   with exactly three outcomes: reproduced, witness_passed and inconclusive.
# Used by: pytest (scripts/run_tests.py collects it).
#
# pytest exits 1 when any collected test fails, so an unrelated red test must not
# reproduce a block, and a witness that never ran (wrong path, import error, all
# skipped) must not read as one that ran and passed. Real pytest runs on real files are
# held to the precedence rules of harness.decide.evidence.classify_rerun. A passing
# witness is called witness_passed: a test that passes does not refute its claim.

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from harness.decide.evidence import Evidence, classify_rerun, rerun, runner_argv
from harness.decide.junit import MalformedReport, attribute, parse_report

PYTEST = f"{sys.executable} -m pytest -q"

WITNESS_FAILS = (
    "from src.paginate import last_page\n\n"
    "def test_partial():\n    assert last_page(10, 3) == 3\n"
)
WITNESS_PASSES = "def test_nothing():\n    assert True\n"


# Provides a clean candidate snapshot whose last_page is off by one, with a green
# existing test.
@pytest.fixture
def snapshot(tmp_path):
    s = tmp_path / "candidate-a-clean"
    (s / "src").mkdir(parents=True)
    (s / "src" / "__init__.py").write_text("")
    (s / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return (n // per) - 1\n"
    )
    (s / "tests").mkdir()
    (s / "tests" / "__init__.py").write_text("")
    (s / "tests" / "test_existing.py").write_text(
        "def test_existing_green():\n    assert 1 == 1\n"
    )
    return s


# Returns Evidence whose witness at workspace/test_witness.py fails on the bug; `kw`
# replaces fields.
def _ev(**kw):
    base = {
        "claim": "last_page is off by one",
        "test_path": "workspace/test_witness.py",
        "command": f"{PYTEST} workspace/test_witness.py",
        "observed": "assert 2 == 3",
        "test_source": WITNESS_FAILS,
    }
    return Evidence(**{**base, **kw})


# --------------------------------------------------------------------------
# The three outcomes
# --------------------------------------------------------------------------

# Checks that a failing witness reproduces with one attributed failed case and exit 1.
def test_a_failing_witness_reproduces_and_is_attributed(snapshot):
    r = rerun(evidence=_ev(), clean_snapshot=snapshot)
    assert r.outcome == "reproduced", r.reason
    assert r.witness_ran and r.witness_cases == 1 and r.witness_failed == 1
    assert r.exit_code == 1


# Checks that a passing witness is witness_passed and the reason does not call it a
# refutation.
def test_a_passing_witness_is_called_witness_passed_not_refuted(snapshot):
    r = rerun(evidence=_ev(test_source=WITNESS_PASSES), clean_snapshot=snapshot)
    assert r.outcome == "witness_passed"
    assert r.witness_ran and r.witness_passed == 1
    assert "refut" not in r.reason.lower()


# Checks that with a bare `pytest` command, an unrelated failing test makes exit 1 but
# the passing witness stays witness_passed with the failure counted as unrelated.
def test_an_unrelated_failure_does_not_reproduce_a_passing_witness(snapshot):
    (snapshot / "tests" / "test_red.py").write_text(
        "def test_unrelated_red():\n    assert False\n"
    )
    r = rerun(evidence=_ev(command=PYTEST, test_source=WITNESS_PASSES),
              clean_snapshot=snapshot)
    assert r.exit_code == 1, "pytest exits 1 for the unrelated failure"
    assert r.outcome == "witness_passed", r.reason
    assert r.other_failed == 1 and r.witness_failed == 0
    assert "unrelated" in r.reason


# Checks that a command running a red file other than the witness is inconclusive:
# the witness did not run.
def test_a_failure_in_a_different_file_than_test_path_is_inconclusive(snapshot):
    (snapshot / "tests" / "test_red.py").write_text(
        "def test_unrelated_red():\n    assert False\n"
    )
    r = rerun(evidence=_ev(command=f"{PYTEST} tests/test_red.py"),
              clean_snapshot=snapshot)
    assert r.outcome == "inconclusive", r.reason
    assert not r.witness_ran and r.witness_cases == 0
    assert "did not run" in r.reason


# --------------------------------------------------------------------------
# Shapes a witness can take
# --------------------------------------------------------------------------

# Checks that a parametrized witness reproduces when one case fails, counting both.
def test_a_parametrised_witness_reproduces_when_any_parameter_fails(snapshot):
    source = (
        "import pytest\n"
        "from src.paginate import last_page\n\n"
        "@pytest.mark.parametrize('n,per,want', [(9, 3, 2), (10, 3, 3)])\n"
        "def test_last(n, per, want):\n    assert last_page(n, per) == want\n"
    )
    r = rerun(evidence=_ev(test_source=source), clean_snapshot=snapshot)
    assert r.outcome == "reproduced", r.reason
    assert r.witness_cases == 2 and r.witness_failed == 1 and r.witness_passed == 1


# Checks that a witness with a failing and a skipped case reproduces and names the
# skip.
def test_a_witness_that_fails_and_also_skips_reproduces_and_says_so(snapshot):
    source = (
        "import pytest\n"
        "from src.paginate import last_page\n\n"
        "@pytest.mark.skip(reason='later')\n"
        "def test_later():\n    assert False\n\n"
        "def test_partial():\n    assert last_page(10, 3) == 3\n"
    )
    r = rerun(evidence=_ev(test_source=source), clean_snapshot=snapshot)
    assert r.outcome == "reproduced"
    assert r.witness_skipped == 1 and "1 skipped" in r.reason


# Checks that a setup error in the witness makes it inconclusive even beside a
# failure: error outranks failure.
def test_a_witness_that_errors_in_setup_is_inconclusive_even_beside_a_failure(snapshot):
    source = (
        "import pytest\n"
        "from src.paginate import last_page\n\n"
        "@pytest.fixture\n"
        "def broken():\n    raise RuntimeError('setup boom')\n\n"
        "def test_needs_fixture(broken):\n    assert False\n\n"
        "def test_partial():\n    assert last_page(10, 3) == 3\n"
    )
    r = rerun(evidence=_ev(test_source=source), clean_snapshot=snapshot)
    assert r.outcome == "inconclusive", r.reason
    assert r.witness_errored == 1 and r.witness_failed == 1
    assert "errored" in r.reason


# Checks that a witness whose every case is skipped did not run and is inconclusive.
def test_a_witness_whose_every_case_is_skipped_is_inconclusive(snapshot):
    source = (
        "import pytest\n\n"
        "@pytest.mark.skip(reason='not now')\n"
        "def test_later():\n    assert False\n"
    )
    r = rerun(evidence=_ev(test_source=source), clean_snapshot=snapshot)
    assert r.outcome == "inconclusive"
    assert not r.witness_ran and "skipped" in r.reason


# Checks that a witness that fails to import (a collection error) is inconclusive.
def test_a_witness_that_fails_to_import_is_inconclusive(snapshot):
    r = rerun(evidence=_ev(test_source="import no_such_module_xyz\n"),
              clean_snapshot=snapshot)
    assert r.outcome == "inconclusive", r.reason
    assert not r.witness_ran


# Checks that a witness test inside a class is attributed and reproduces.
def test_a_witness_inside_a_class_is_attributed(snapshot):
    source = (
        "from src.paginate import last_page\n\n"
        "class TestPaging:\n"
        "    def test_partial(self):\n        assert last_page(10, 3) == 3\n"
    )
    r = rerun(evidence=_ev(test_source=source), clean_snapshot=snapshot)
    assert r.outcome == "reproduced", r.reason


# --------------------------------------------------------------------------
# The report itself
# --------------------------------------------------------------------------

# Checks that disabling the junitxml plugin leaves no report and the re-run is
# inconclusive.
def test_a_run_that_writes_no_report_is_inconclusive(snapshot):
    r = rerun(evidence=_ev(command=f"{PYTEST} -p no:junitxml workspace/test_witness.py"),
              clean_snapshot=snapshot)
    assert r.outcome == "inconclusive", r.reason
    assert not r.witness_ran


# Checks that the reviewer's own --junitxml does not replace Haskap's report, which
# comes last on the command line.
def test_a_reviewers_own_junitxml_flag_does_not_replace_the_harness_report(snapshot, tmp_path):
    theirs = tmp_path / "theirs.xml"
    r = rerun(evidence=_ev(command=f"{PYTEST} --junitxml={theirs} workspace/test_witness.py"),
              clean_snapshot=snapshot)
    assert r.outcome == "reproduced", r.reason
    assert not theirs.exists(), "the harness's report destination came last and won"


# Checks that each re-run writes its report to a new temporary directory that is
# removed afterwards, and never inside the snapshot.
def test_the_report_destination_is_fresh_and_removed(snapshot, tmp_path, monkeypatch):
    made: list[Path] = []
    import tempfile as _tempfile

    real = _tempfile.mkdtemp

    # Wrapper around tempfile.mkdtemp that records each directory made.
    def spy(*a, **kw):
        d = real(*a, **kw)
        made.append(Path(d))
        return d

    monkeypatch.setattr("harness.decide.evidence.tempfile.mkdtemp", spy)
    rerun(evidence=_ev(), clean_snapshot=snapshot)
    rerun(evidence=_ev(), clean_snapshot=snapshot)
    # Only the report directories: the confined run makes a scratch dir too.
    made = [d for d in made if d.name.startswith("haskap-witness-")]
    assert len(made) == 2 and made[0] != made[1]
    assert not any(d.exists() for d in made)
    assert not any(snapshot.rglob("*.xml")), "no report is written inside the snapshot"


# Checks that an empty, non-XML, non-JUnit, truncated or missing report raises
# MalformedReport.
@pytest.mark.parametrize("body", ["", "not xml at all", "<notjunit/>", "<testsuite><testcase"])
def test_a_missing_or_malformed_report_is_refused(tmp_path, body):
    path = tmp_path / "r.xml"
    if body is not None:
        path.write_text(body)
    with pytest.raises(MalformedReport):
        parse_report(path)
    with pytest.raises(MalformedReport):
        parse_report(tmp_path / "does-not-exist.xml")


# Checks that a report with a failing witness beside exit 0 is inconclusive because
# they disagree.
def test_classify_treats_a_report_with_a_failing_witness_beside_exit_0_as_a_contradiction(tmp_path):
    path = tmp_path / "r.xml"
    path.write_text(
        '<testsuites><testsuite tests="1"><testcase classname="workspace.test_w" '
        'name="test_a" file="workspace/test_w.py"><failure message="m"/></testcase>'
        "</testsuite></testsuites>"
    )
    r = classify_rerun(exit_code=0, output="", report_path=path, witness="workspace/test_w.py")
    assert r.outcome == "inconclusive" and "disagree" in r.reason


# Checks that exit codes for an interrupted or killed session are inconclusive whatever
# the report shows.
def test_classify_treats_an_interrupted_session_as_inconclusive_whatever_the_report_says(tmp_path):
    path = tmp_path / "r.xml"
    path.write_text(
        '<testsuites><testsuite tests="1"><testcase classname="workspace.test_w" '
        'name="test_a" file="workspace/test_w.py"><failure message="m"/></testcase>'
        "</testsuite></testsuites>"
    )
    for code in (2, 3, 4, 5, -9, 137):
        r = classify_rerun(exit_code=code, output="", report_path=path,
                           witness="workspace/test_w.py")
        assert r.outcome == "inconclusive", (code, r.reason)


# Checks that without a `file` attribute only the exact module classname is attributed
# to the witness, and the fallback is counted.
def test_attribution_without_a_file_attribute_accepts_only_an_exact_module_match(tmp_path):
    path = tmp_path / "r.xml"
    path.write_text(
        '<testsuites><testsuite tests="3">'
        '<testcase classname="workspace.test_w" name="test_a"><failure message="m"/></testcase>'
        '<testcase classname="workspace.test_w.TestX" name="test_b"/>'
        '<testcase classname="other.test_o" name="test_c"/>'
        "</testsuite></testsuites>"
    )
    a = attribute(parse_report(path), "workspace/test_w.py")
    assert a.witness_cases == 1 and a.witness_failed == 1 and a.other_cases == 2
    assert a.attributed_without_file == 1


# --------------------------------------------------------------------------
# What may be run
# --------------------------------------------------------------------------

# Checks that scripts, `python -c`, shells and chained commands are refused before
# running and are inconclusive with no exit code.
@pytest.mark.parametrize("command", [
    "python workspace/test_witness.py",
    "python3 -c 'import sys; sys.exit(1)'",
    "bash -c 'exit 1'",
    "pytest a.py && rm -rf /",
])
def test_anything_but_a_pytest_invocation_is_refused_and_inconclusive(snapshot, command):
    r = rerun(evidence=_ev(command=command), clean_snapshot=snapshot)
    assert r.outcome == "inconclusive"
    assert "refused" in r.reason
    assert r.exit_code is None


# Checks that `python -m pytest` runs under the current interpreter and a `cd` and
# environment prefix are dropped.
def test_python_dash_m_pytest_is_rewritten_to_the_running_interpreter():
    argv = runner_argv("python -m pytest -q x.py")
    assert argv[0] == sys.executable and argv[1:] == ["-m", "pytest", "-q", "x.py"]
    assert runner_argv("cd /tmp && PYTHONPATH=. pytest x.py") == ["pytest", "x.py"]


# --------------------------------------------------------------------------
# Mixed results: the matrix the precedence rules have to hold on
# --------------------------------------------------------------------------

# Checks that a passing witness with a skipped case is witness_passed and names the
# skip.
def test_a_passing_witness_with_skipped_cases_is_witness_passed_and_says_so(snapshot):
    source = (
        "import pytest\n\n"
        "def test_runs():\n    assert True\n\n"
        "@pytest.mark.skip(reason='not on this platform')\n"
        "def test_skipped():\n    assert False\n"
    )
    r = rerun(evidence=_ev(test_source=source), clean_snapshot=snapshot)
    assert r.outcome == "witness_passed"
    assert r.witness_cases == 2 and r.witness_passed == 1 and r.witness_skipped == 1
    assert "1 skipped" in r.reason


# Checks that a failing witness with a teardown error is inconclusive: the error
# outranks the failure.
def test_a_failing_witness_with_a_teardown_error_is_inconclusive(snapshot):
    source = (
        "import pytest\n"
        "from src.paginate import last_page\n\n"
        "@pytest.fixture\n"
        "def fx():\n    yield 1\n    raise RuntimeError('teardown boom')\n\n"
        "def test_partial(fx):\n    assert last_page(10, 3) == 3\n"
    )
    r = rerun(evidence=_ev(test_source=source), clean_snapshot=snapshot)
    assert r.exit_code == 1
    assert r.outcome == "inconclusive", r.reason
    assert r.witness_failed == 1 and r.witness_errored == 1
    assert "errored" in r.reason


# Checks that an unrelated test's setup error (exit 1) leaves a passing witness
# witness_passed, with the error counted as unrelated.
def test_a_passing_witness_beside_an_unrelated_error_is_witness_passed(snapshot):
    (snapshot / "tests" / "test_broken_setup.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture\n"
        "def broken():\n    raise RuntimeError('setup boom')\n\n"
        "def test_needs(broken):\n    pass\n"
    )
    r = rerun(evidence=_ev(command=PYTEST, test_source=WITNESS_PASSES),
              clean_snapshot=snapshot)
    assert r.exit_code == 1
    assert r.outcome == "witness_passed", r.reason
    assert r.other_errored == 1 and r.witness_errored == 0
    assert "unrelated" in r.reason


# Checks the outcome of each witness and unrelated-file combination with real pytest
# runs against the same candidate.
def test_the_outcome_matrix(snapshot):
    matrix = {
        # (witness source, extra unrelated file or None) -> expected outcome
        "fail":                    (WITNESS_FAILS, None, "reproduced"),
        "pass":                    (WITNESS_PASSES, None, "witness_passed"),
        "pass + unrelated fail":   (WITNESS_PASSES, "def test_x(): assert False\n", "witness_passed"),
        "fail + unrelated fail":   (WITNESS_FAILS, "def test_x(): assert False\n", "reproduced"),
        "all skipped":             ("import pytest\n@pytest.mark.skip\ndef test_s(): pass\n", None, "inconclusive"),
        "setup error":             (("import pytest\n@pytest.fixture\ndef b(): raise RuntimeError\n"
                                     "def test_e(b): pass\n"), None, "inconclusive"),
        "import error":            ("import no_such_module_xyz\n", None, "inconclusive"),
    }
    for name, (source, extra, expected) in matrix.items():
        other = snapshot / "tests" / "test_extra.py"
        if extra is None:
            other.unlink(missing_ok=True)
        else:
            other.write_text(extra)
        r = rerun(evidence=_ev(command=PYTEST, test_source=source), clean_snapshot=snapshot)
        assert r.outcome == expected, f"{name}: {r.outcome} ({r.reason})"


# --------------------------------------------------------------------------
# Attribution without a `file` attribute must not guess
# --------------------------------------------------------------------------

# Checks that a classname that could be a submodule is not attributed to the witness
# by prefix, leaving the re-run inconclusive.
def test_a_submodule_classname_is_not_attributed_to_the_witness_by_prefix(tmp_path):
    path = tmp_path / "r.xml"
    path.write_text(
        '<testsuites><testsuite tests="2">'
        '<testcase classname="tests.test_api.test_other" name="test_x"><failure message="m"/></testcase>'
        '<testcase classname="tests.test_api.TestApi" name="test_y"><failure message="m"/></testcase>'
        "</testsuite></testsuites>"
    )
    a = attribute(parse_report(path), "tests/test_api.py")
    assert a.witness_cases == 0 and a.other_cases == 2
    r = classify_rerun(exit_code=1, output="", report_path=path, witness="tests/test_api.py")
    assert r.outcome == "inconclusive" and "did not run" in r.reason


# Checks that an exact module classname without `file` is attributed, reproduces, and
# is counted as attributed without a file.
def test_an_exact_module_classname_without_file_is_attributed_and_flagged(tmp_path):
    path = tmp_path / "r.xml"
    path.write_text(
        '<testsuites><testsuite tests="2">'
        '<testcase classname="tests.test_api" name="test_a"><failure message="m"/></testcase>'
        '<testcase classname="tests.test_api_extra" name="test_b"/>'
        "</testsuite></testsuites>"
    )
    a = attribute(parse_report(path), "tests/test_api.py")
    assert a.witness_cases == 1 and a.attributed_without_file == 1 and a.other_cases == 1
    r = classify_rerun(exit_code=1, output="", report_path=path, witness="tests/test_api.py")
    assert r.outcome == "reproduced" and r.attributed_without_file == 1


# Checks that the `file` attribute attributes a class test in the witness and not a
# same-prefixed submodule.
def test_the_file_attribute_settles_a_class_test_and_a_same_named_submodule(tmp_path):
    path = tmp_path / "r.xml"
    path.write_text(
        '<testsuites><testsuite tests="2">'
        '<testcase classname="tests.test_api.TestApi" name="test_y" file="tests/test_api.py">'
        '<failure message="m"/></testcase>'
        '<testcase classname="tests.test_api.test_other" name="test_x" '
        'file="tests/test_api/test_other.py"><failure message="m"/></testcase>'
        "</testsuite></testsuites>"
    )
    a = attribute(parse_report(path), "tests/test_api.py")
    assert a.witness_cases == 1 and a.witness_failed == 1 and a.other_cases == 1
    assert a.attributed_without_file == 0


# Checks that a real pytest report (xunit1) is attributed by file, never by the
# fallback.
def test_a_real_pytest_report_attributes_by_file_never_by_fallback(snapshot):
    r = rerun(evidence=_ev(), clean_snapshot=snapshot)
    assert r.outcome == "reproduced" and r.attributed_without_file == 0


# Checks that confine_paths maps a test path in the reviewer's snapshot to the clean
# one, leaves an output path alone, and refuses a path outside both.
def test_a_command_naming_the_reviewers_own_snapshot_runs_in_the_clean_one(tmp_path):
    from harness.decide.evidence import CommandRefused, confine_paths

    clean, mine = tmp_path / "clean", tmp_path / "mine"
    for d in (clean, mine):
        (d / "tests").mkdir(parents=True)
    argv = confine_paths(["pytest", "-q", f"{mine}/tests/test_w.py::test_a",
                          "--junitxml=/tmp/out.xml"], clean=clean, reviewer=mine)
    assert argv[2] == f"{clean.resolve()}/tests/test_w.py::test_a"
    assert argv[3] == "--junitxml=/tmp/out.xml", "an output path is not code to run"
    with pytest.raises(CommandRefused):
        confine_paths(["pytest", "/etc/elsewhere/test_x.py"], clean=clean, reviewer=mine)


# Checks that the candidate's own test resubmitted at its own path is refused as a
# copy and the file is left unchanged.
def test_a_candidate_test_resubmitted_at_its_own_path_is_a_copy(tmp_path):
    from harness.decide.evidence import Evidence, rerun

    snap = tmp_path / "clean"
    (snap / "tests").mkdir(parents=True)
    source = "def test_a():\n    assert False\n"
    (snap / "tests" / "test_a.py").write_text(source)
    result = rerun(evidence=Evidence(
        claim="c", test_path="tests/test_a.py", command="pytest tests/test_a.py",
        observed="FAILED", test_source=source), clean_snapshot=snap, timeout=60)
    assert result.outcome == "inconclusive" and "tests/test_a.py" in result.reason
    assert (snap / "tests" / "test_a.py").read_text() == source
