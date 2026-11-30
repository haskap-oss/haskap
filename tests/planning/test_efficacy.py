# tests/planning/test_efficacy.py
# Purpose: Checks the revert-and-rerun efficacy check (harness.decide.efficacy) against real git
#   repositories and real pytest runs.
# Used by: pytest (scripts/run_tests.py collects it).
# A test that passes on the unfixed code is the failure this check catches, so both directions
# are checked against a real git tree and a real test run.

from __future__ import annotations

import subprocess

import pytest

from harness.decide.efficacy import check, is_test_file, partition


# Runs git with args in cwd. Errors: Raises subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Provides a committed git repository with an off-by-one src/paginate.py and one smoke test.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "tests").mkdir()
    # Buggy implementation: off by one.
    (r / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return (n // per) - 1\n"
    )
    (r / "tests" / "test_smoke.py").write_text("def test_import():\n    assert True\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "init")
    return r


# Returns: The repository's HEAD commit id.
def _base(repo):
    out = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


import sys

PYTEST = f"{sys.executable} -m pytest -q"


# A source fix with a test that fails on the reverted source is verified.
def test_a_real_test_for_a_real_fix_is_verified(repo):
    base = _base(repo)
    # Fix the bug...
    (repo / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return -(-n // per) - 1\n"
    )
    # ...and add a test that only passes with the fix.
    (repo / "tests" / "test_pag.py").write_text(
        "from src.paginate import last_page\n\n"
        "def test_partial_page():\n    assert last_page(10, 3) == 3\n"
    )
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_pag.py"),
        test_command=PYTEST,
    )
    assert result.verified, result.reason


# A new test that also passes on the unfixed code is not verified ("still passes").
def test_a_trivially_passing_test_is_not_verified(repo):
    base = _base(repo)
    (repo / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return -(-n // per) - 1\n"
    )
    (repo / "tests" / "test_pag.py").write_text(
        "def test_always_true():\n    assert 1 == 1\n"
    )
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_pag.py"),
        test_command=PYTEST,
    )
    assert not result.verified
    assert "still passes" in result.reason


# A source change with no test file is not verified ("no test").
def test_no_test_added_is_not_verified(repo):
    base = _base(repo)
    result = check(
        worktree=repo, base_ref=base, files=("src/paginate.py",),
        test_command=PYTEST,
    )
    assert not result.verified
    assert "no test" in result.reason


# A change to test files only is judged unverified before anything runs: nothing reverted, no
# suite output.
def test_tests_only_change_is_not_verified(repo):
    base = _base(repo)
    result = check(
        worktree=repo, base_ref=base, files=("tests/test_smoke.py",),
        test_command=PYTEST,
    )
    assert not result.verified
    # Judged before anything ran: nothing to revert, no suite output.
    assert (result.outcome, result.reverted_files, result.output) == ("unverified", (), "")


# A documentation task (by the agent writing it, the files it names or a scope criterion)
# whose candidate changes only documentation and tests is "documentation", judged before
# anything runs, and the gate passes it as not applicable; without such a task, or when the
# candidate changes source too, the usual rule stands.
def test_a_documentation_task_is_satisfied_by_documentation_changes(repo):
    from harness.config import GateConfig
    from harness.decide.efficacy import documentation_task
    from harness.models import BuildResult, CriterionCheck, Diff, SuiteResults, Ticket
    from harness.pipeline import efficacy_check_result

    base = _base(repo)
    files = ("README.md", "docs/setup.md", "tests/test_docs.py")
    docs = Ticket(id="T-1", problem="Fix the typos", definition_of_done="No typos",
                  expected_files=("README.md", "docs/setup.md"), new_files=("tests/test_docs.py",))
    code = docs.model_copy(update={"expected_files": ("README.md", "src/paginate.py")})
    scoped = code.model_copy(update={"criteria_checks": (
        CriterionCheck(id="AC3", verify_by="records:scope", paths=("README.md", "docs/")),)})
    assert documentation_task(docs).startswith("the task names only documentation")
    assert documentation_task(code) == ""
    assert documentation_task(scoped).startswith("AC3 limits the change to documentation")
    assert "Release notes writer" in documentation_task(code, docs_agent="Release notes writer")
    why = documentation_task(docs)
    got = check(worktree=repo, base_ref=base, files=files, test_command=PYTEST, documentation=why)
    assert got.outcome == "documentation" and got.output == "", got
    assert "README.md, docs/setup.md" in got.reason and "and tests" in got.reason
    # Not a documentation task: the usual refusal.
    assert check(worktree=repo, base_ref=base, files=files, test_command=PYTEST).reason == (
        "the candidate changed no source file, only tests and documentation")
    # A documentation task whose candidate changes source with no test: the usual rule.
    assert check(worktree=repo, base_ref=base, files=("README.md", "src/paginate.py"),
                 test_command=PYTEST, documentation=why).outcome == "unverified"
    build = BuildResult(builder_id="builder-a", approach_id="A1", branch="b", model="m",
                        family="f", diff=Diff(files=files, patch="", lines_changed=3),
                        worktree_path="/nowhere", efficacy_outcome=got.outcome,
                        efficacy_detail=got.reason,
                        test_results=SuiteResults(passed=True, command="pytest", summary=""))
    ok, said = efficacy_check_result(build, GateConfig(required_checks=("efficacy",)))
    assert ok is True and said.startswith("not applicable: a documentation task")


# The check restores the candidate's source after reverting it for the rerun.
def test_the_worktree_is_restored_afterwards(repo):
    base = _base(repo)
    fixed = "def last_page(n, per):\n    return -(-n // per) - 1\n"
    (repo / "src" / "paginate.py").write_text(fixed)
    (repo / "tests" / "test_pag.py").write_text(
        "from src.paginate import last_page\n\n"
        "def test_x():\n    assert last_page(10, 3) == 3\n"
    )
    check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_pag.py"),
        test_command=PYTEST,
    )
    assert (repo / "src" / "paginate.py").read_text() == fixed


# A suite that exceeds the timeout is not a verification ("timed out").
def test_a_timeout_is_not_a_verification(repo):
    base = _base(repo)
    (repo / "src" / "paginate.py").write_text("x = 1\n")
    (repo / "tests" / "test_slow.py").write_text("def test_x():\n    assert True\n")
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_slow.py"),
        test_command="sleep 5", timeout=1,
    )
    assert not result.verified
    assert "timed out" in result.reason


# is_test_file recognises test files by path across languages (ES and CommonJS module tests,
# *.test.mjs and *.spec.cjs, included) and does not match lookalikes such as contest.py.
@pytest.mark.parametrize(
    "path,expected",
    [
        ("tests/test_a.py", True), ("src/test_helper.py", True),
        ("pkg/foo_test.go", True), ("conftest.py", True),
        ("web/Button.spec.tsx", True), ("src/app.py", False),
        ("src/contest.py", False), ("breakout.test.mjs", True),
        ("lib/a.spec.cjs", True), ("src/b.test.mts", True), ("src/game.mjs", False),
    ],
)
def test_test_file_classification(path, expected):
    assert is_test_file(path) is expected


# partition splits changed paths into source files and test files.
def test_partition_splits_source_from_tests():
    source, tests = partition(["src/a.py", "tests/test_a.py"])
    assert source == ["src/a.py"] and tests == ["tests/test_a.py"]


# A test command that cannot run is not a verification: a non-zero exit from "command not found"
# is not "tests failed", and reading it so would verify a candidate whose test never executed.
def test_a_suite_that_cannot_run_is_not_a_verification(repo):
    base = _base(repo)
    (repo / "src" / "paginate.py").write_text("x = 1\n")
    (repo / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n")
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_x.py"),
        test_command="definitely-not-a-real-command-xyz",
    )
    assert not result.verified
    # Whether it fails at the baseline run or the reverted run, the point is
    # that a runner which never executed has verified nothing.
    assert "could not" in result.reason


# A command that collects nothing does not earn the no-suite exemption while the base tree has
# test files (here tests/test_smoke.py): the outcome is could_not_run, however little the
# command selected.
def test_a_suite_collecting_no_tests_is_not_a_verification(repo):
    (repo / "tests" / "test_y.py").write_text("# no tests here\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "an empty test file")
    base = _base(repo)

    (repo / "src" / "paginate.py").write_text("x = 1\n")
    (repo / "tests" / "test_y.py").write_text(
        "def test_something():\n    assert True\n")
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_y.py"),
        test_command=f"{sys.executable} -m pytest -q tests/test_y.py",
    )
    assert not result.verified
    assert result.outcome == "could_not_run"
    assert result.base_has_no_suite is False, (
        "the base has tests/test_smoke.py; the command simply did not select it")
    assert "does contain tests" in result.reason


# A command naming a path absent at base (pytest exit 4, "no tests ran" beside "file or directory
# not found") is a usage error, never the no-suite exemption.
def test_a_command_naming_a_path_absent_at_base_is_not_an_empty_repository(repo):
    base = _base(repo)
    assert (repo / "tests" / "test_smoke.py").exists(), "the base has a suite"

    (repo / "src" / "paginate.py").write_text("x = 1\n")
    (repo / "tests" / "test_n.py").write_text("def test_n():\n    assert True\n")
    # A stale or mistyped path: it is nowhere in this repository, at base or
    # in the candidate. pytest exits 4 and says so.
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_n.py"),
        test_command=f"{sys.executable} -m pytest -q suite_that_moved/",
    )
    assert result.base_has_no_suite is False, (
        "a usage error was read as a repository with no tests")
    assert result.outcome == "could_not_run"
    assert "usage error" in result.reason, result.reason


# A base whose suite ran is never reported as having no suite, however the reverted run ends.
def test_a_baseline_that_ran_is_not_reported_as_having_no_suite(repo):
    base = _base(repo)
    (repo / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page):\n    return 1\n")
    (repo / "tests" / "test_new.py").write_text(
        "from src.paginate import total_pages\n\n"
        "def test_it():\n    assert total_pages([1, 2, 3], 2) == 1\n")
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_new.py"),
        test_command=f"{sys.executable} -m pytest -q",
    )
    assert result.base_has_no_suite is False


# A test already failing at base does not verify a trivial new test: only a newly failing test
# counts, and the pre-existing failure is listed as already failing.
def test_a_pre_existing_failing_test_does_not_verify_a_trivial_new_test(repo):
    base = _base(repo)
    # Add a red regression test for the bug, as a real repo would have.
    (repo / "tests" / "test_bug.py").write_text(
        "from src.paginate import last_page\n\n"
        "def test_partial_page():\n    assert last_page(10, 3) == 3\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "add failing regression test")
    base = _base(repo)

    # Builder fixes the bug but adds only a trivial test of its own.
    (repo / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return -(-n // per) - 1\n"
    )
    (repo / "tests" / "test_trivial.py").write_text(
        "def test_always_true():\n    assert 1 == 1\n"
    )
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_trivial.py"),
        test_command=PYTEST,
    )
    assert not result.verified, result.reason
    assert result.outcome == "unverified" and not result.new_failures, result
    assert any("test_partial_page" in t for t in result.already_failing), result.already_failing


# A genuine new test is verified even though the base already has a failing test.
def test_a_genuine_new_test_is_verified_despite_a_pre_existing_failure(repo):
    base = _base(repo)
    (repo / "tests" / "test_bug.py").write_text(
        "from src.paginate import last_page\n\n"
        "def test_partial_page():\n    assert last_page(10, 3) == 3\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "add failing regression test")
    base = _base(repo)

    (repo / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return -(-n // per) - 1\n"
    )
    (repo / "tests" / "test_own.py").write_text(
        "from src.paginate import last_page\n\n"
        "def test_exact_multiple():\n    assert last_page(9, 3) == 2\n"
        "def test_partial():\n    assert last_page(11, 3) == 3\n"
    )
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "tests/test_own.py"),
        test_command=PYTEST,
    )
    assert result.verified, result.reason
    assert "test_own.py" in result.reason


# A command scoped to a directory that is empty at base (pytest exit 5) does not waive efficacy
# when the tree has a suite elsewhere: the exemption asks the tree, not the command.
def test_a_command_scoped_to_an_empty_subdir_is_not_a_suiteless_repository(repo):
    (repo / "scoped").mkdir()
    (repo / "scoped" / ".keep").write_text("")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "an empty scoped directory")
    base = _base(repo)
    assert (repo / "tests" / "test_smoke.py").exists(), "the base has a suite"

    (repo / "src" / "paginate.py").write_text("x = 1\n")
    (repo / "scoped" / "test_new.py").write_text("def test_n():\n    assert True\n")
    result = check(
        worktree=repo, base_ref=base,
        files=("src/paginate.py", "scoped/test_new.py"),
        test_command=f"{sys.executable} -m pytest -q scoped/",
    )
    assert result.base_has_no_suite is False, (
        "a scoped command waived efficacy on a repository with a suite")
    assert result.outcome == "could_not_run"
    assert "does contain tests" in result.reason, result.reason


# base_has_tests answers from the tree at the given commit, in both directions.
def test_the_tree_is_asked_rather_than_the_command(repo):
    from harness.decide.efficacy import base_has_tests

    base = _base(repo)
    assert base_has_tests(repo, base) is True, "tests/test_smoke.py is at base"

    bare = repo.parent / "bare"
    (bare / "src").mkdir(parents=True)
    (bare / "src" / "only.py").write_text("x = 1\n")
    _git(bare.parent, "init", "-q", str(bare))
    _git(bare, "config", "user.email", "t@t.t")
    _git(bare, "config", "user.name", "t")
    _git(bare, "add", "-A")
    _git(bare, "commit", "-qm", "no tests here")
    assert base_has_tests(bare, _base(bare)) is False


# base_has_tests fails closed: a ref git cannot list counts as having tests.
def test_a_tree_that_cannot_be_listed_refuses_the_exemption(repo):
    from harness.decide.efficacy import base_has_tests

    assert base_has_tests(repo, "not-a-real-ref-xyz") is True


# The no-suite exemption asks the base commit, not the candidate's own commit: the builder has
# committed its first test, so HEAD has tests while the base has none.
def test_the_base_commit_is_asked_not_the_candidates_own_commit(tmp_path):
    from harness.decide.efficacy import base_has_tests

    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "m.py").write_text("def half(n):\n    return n // 2\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base: no tests anywhere")
    base = _base(r)

    # The builder adds the first test and commits it, as a real builder does.
    (r / "src" / "m.py").write_text("def half(n):\n    return round(n / 2)\n")
    (r / "tests").mkdir()
    (r / "tests" / "test_m.py").write_text(
        "from src.m import half\n\ndef test_h():\n    assert half(5) == 2\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "candidate: the first test")

    assert base_has_tests(r, "HEAD") is True, "the candidate's commit has tests"
    assert base_has_tests(r, base) is False, (
        "the base commit has none; asking HEAD would refuse the exemption the "
        "no-suite case exists for")

    result = check(worktree=r, base_ref=base,
                   files=("src/m.py", "tests/test_m.py"),
                   test_command=f"{sys.executable} -m pytest -q")
    assert result.base_has_no_suite is True, result.reason


# The test-first shape of "add a function to an existing module": the tests import the new name
# at module level, so with the module reverted pytest cannot collect them (exit 2).

_TEXTSTATS = "def word_count(text):\n    return len(text.split())\n"


# Creates and commits a textstats package repository with the given __init__.py and test file.
# Returns: The repository path and its base commit id.
def _textstats(tmp_path, init=_TEXTSTATS, tests="from textstats import word_count\n\n"
               "def test_wc():\n    assert word_count('a b') == 2\n"):
    r = tmp_path / "textstats-repo"
    (r / "textstats").mkdir(parents=True)
    (r / "tests").mkdir()
    (r / "textstats" / "__init__.py").write_text(init)
    (r / "tests" / "test_textstats.py").write_text(tests)
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r, _base(r)


_READING_TIME = (_TEXTSTATS + "\n\ndef reading_time(text, words_per_minute=200):\n"
                 "    return -(-word_count(text) // words_per_minute)\n")
_READING_TESTS = ("from textstats import reading_time, word_count\n\n"
                  "def test_wc():\n    assert word_count('a b') == 2\n\n"
                  "def test_rt():\n    assert reading_time('w ' * 201) == 2\n")
_FILES = ("textstats/__init__.py", "tests/test_textstats.py")


# Tests importing a name the change adds count as newly failing when collection fails on that
# import with the change reverted; the source is restored afterwards.
def test_tests_importing_the_name_the_change_adds_count_as_failing_without_it(tmp_path):
    r, base = _textstats(tmp_path)
    (r / "textstats" / "__init__.py").write_text(_READING_TIME)
    (r / "tests" / "test_textstats.py").write_text(_READING_TESTS)
    result = check(worktree=r, base_ref=base, files=_FILES, test_command=PYTEST)
    assert result.outcome == "verified", result.reason
    assert "cannot import reading_time from textstats" in result.reason
    assert "textstats/__init__.py" in result.reason and "pass with the change" in result.reason
    assert result.new_failures == ("tests/test_textstats.py",)
    assert (r / "textstats" / "__init__.py").read_text() == _READING_TIME


# A test reading a module attribute the change adds counts as newly failing too.
def test_a_module_attribute_the_change_adds_counts_too(tmp_path):
    r, base = _textstats(tmp_path)
    (r / "textstats" / "__init__.py").write_text(_READING_TIME)
    (r / "tests" / "test_textstats.py").write_text(
        "import textstats\n\nRT = textstats.reading_time\n\n"
        "def test_rt():\n    assert RT('w ' * 201) == 2\n")
    result = check(worktree=r, base_ref=base, files=_FILES, test_command=PYTEST)
    assert result.outcome == "verified", result.reason


# A base module that does not parse is not an import of an added name: the suite could not run.
def test_a_syntax_error_in_the_reverted_source_still_cannot_run(tmp_path):
    r, base = _textstats(tmp_path, init="def word_count(text:\n",
                         tests="def test_x():\n    assert True\n")
    (r / "textstats" / "__init__.py").write_text(_READING_TIME)
    (r / "tests" / "test_textstats.py").write_text(_READING_TESTS)
    result = check(worktree=r, base_ref=base, files=_FILES, test_command=PYTEST)
    assert result.outcome == "could_not_run", result.reason
    assert result.reason == "could not verify: the suite was interrupted"


# A base module importing a missing third-party module still means the suite could not run.
def test_a_missing_third_party_module_still_cannot_run(tmp_path):
    r, base = _textstats(tmp_path, init="import not_installed_xyz_r28\n" + _TEXTSTATS,
                         tests="def test_x():\n    assert True\n")
    (r / "textstats" / "__init__.py").write_text(_READING_TIME)
    (r / "tests" / "test_textstats.py").write_text(_READING_TESTS)
    result = check(worktree=r, base_ref=base, files=_FILES, test_command=PYTEST)
    assert result.outcome == "could_not_run", result.reason


# An import error on a name the base tree already binds (behind a false condition) does not count:
# the name is read from the base, not taken on the error message's word.
def test_a_name_the_base_already_binds_is_not_taken_on_the_messages_word(tmp_path):
    r, base = _textstats(tmp_path, init=_TEXTSTATS + (
        "\nimport sys\nif sys.version_info > (99,):\n"
        "    def reading_time(text, words_per_minute=200):\n        return 0\n"))
    (r / "textstats" / "__init__.py").write_text(_READING_TIME)
    (r / "tests" / "test_textstats.py").write_text(_READING_TESTS)
    result = check(worktree=r, base_ref=base, files=_FILES, test_command=PYTEST)
    assert result.outcome == "could_not_run", result.reason


# Tests that fail on the candidate itself do not count as newly failing.
def test_tests_that_do_not_pass_on_the_candidate_do_not_count(tmp_path):
    r, base = _textstats(tmp_path)
    (r / "textstats" / "__init__.py").write_text(_READING_TIME)
    (r / "tests" / "test_textstats.py").write_text(
        _READING_TESTS + "\ndef test_wrong():\n    assert reading_time('w') == 5\n")
    result = check(worktree=r, base_ref=base, files=_FILES, test_command=PYTEST)
    assert result.outcome == "could_not_run", result.reason
    assert "did not pass on the candidate (its tests failed)" in result.reason


_IMPORT_ERROR_OUTPUT = """\
==================================== ERRORS ====================================
___________________ ERROR collecting tests/test_textstats.py ___________________
tests/test_textstats.py:1: in <module>
    from textstats import {name}
E   {line}
=========================== short test summary info ============================
ERROR tests/test_textstats.py
!!!!!!!!!!!!!!!!!!!! Interrupted: {n} error during collection !!!!!!!!!!!!!!!!!!!!
"""


# _collection_errors_on_added_names accepts only a collection ImportError of a name the change
# adds, from a reverted module, in a changed test file, with consistent counts and exit code 2.
@pytest.mark.parametrize(("line", "n", "tests", "expected"), [
    ("ImportError: cannot import name 'reading_time' from 'textstats' (x)", 1,
     ["tests/test_textstats.py"], True),
    # A name the change does not add.
    ("ImportError: cannot import name 'other' from 'textstats' (x)", 1,
     ["tests/test_textstats.py"], False),
    # A module the change does not revert.
    ("ImportError: cannot import name 'reading_time' from 'statistics' (x)", 1,
     ["tests/test_textstats.py"], False),
    # A test file the candidate did not change.
    ("ImportError: cannot import name 'reading_time' from 'textstats' (x)", 1,
     ["tests/test_other.py"], False),
    # The count disagrees with the sections.
    ("ImportError: cannot import name 'reading_time' from 'textstats' (x)", 2,
     ["tests/test_textstats.py"], False),
    ("ModuleNotFoundError: No module named 'textstats.reading_time'", 1,
     ["tests/test_textstats.py"], False),
    (("ImportError: cannot import name 'reading_time' from partially initialized module "
      "'textstats' (most likely due to a circular import) (x)"), 1,
     ["tests/test_textstats.py"], False),
    ("SyntaxError: invalid syntax", 1, ["tests/test_textstats.py"], False),
])
def test_only_imports_of_names_the_change_adds_qualify(tmp_path, line, n, tests, expected):
    from harness.decide.efficacy import _collection_errors_on_added_names

    r, base = _textstats(tmp_path)
    output = _IMPORT_ERROR_OUTPUT.format(name="reading_time", line=line, n=n)
    found = _collection_errors_on_added_names(
        code=2, output=output, worktree=r, base_ref=base, git_dir=None, tests=tests,
        reverted=["textstats/__init__.py"],
        saved={"textstats/__init__.py": _READING_TIME.encode()})
    assert (found is not None) is expected, found
    assert _collection_errors_on_added_names(
        code=1, output=output, worktree=r, base_ref=base, git_dir=None, tests=tests,
        reverted=["textstats/__init__.py"],
        saved={"textstats/__init__.py": _READING_TIME.encode()}) is None
