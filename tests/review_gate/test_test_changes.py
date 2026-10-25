# tests/review_gate/test_test_changes.py
# Purpose: Checks harness.decide.test_changes: changed_tests returns each existing test
#   a candidate modified or removed (with source before and after), a `<module>` entry
#   for changes outside test functions that affect existing tests, and a `<file>`
#   entry for unparseable, non-Python, conftest and pytest-configuration files; and
#   the analysis helpers (missing_analyses, lost_protection, unexplained_equivalence).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The shapes come from the evaluation corpus: a swapped input, a parametrize refactor,
# a removal and a move into a class.

from __future__ import annotations

import subprocess

import pytest

from harness.decide.test_changes import changed_tests, missing_analyses, parse
from harness.models import ChangedTest, TestChangeAnalysis
from harness.runtime.git_ops import file_at


# Returns each test of a Python source as the analysis parses it, or None when the
# source does not parse.
def _test_functions(source: str) -> dict[str, tuple[str, str]] | None:
    parsed = parse(source)
    return None if parsed is None else parsed.tests


BASE_TESTS = """from src.stats import mean, median


def test_median_odd_length():
    assert median([3, 1, 2]) == 2


def test_median_even_length():
    assert median([1, 2, 3, 4]) == 2.5


def test_mean():
    assert mean([1, 2, 3, 4]) == 2.5
"""


# Returns changed_tests for a diff touching `path` (from `base` to `after`) and
# src/stats.py.
def _changed(after: str, path: str = "tests/test_stats.py", base: str = BASE_TESTS):
    return changed_tests(files=[path, "src/stats.py"],
                         before=lambda p: base if p == path else "def median(v): ...",
                         after=lambda p: after if p == path else "def median(v): ...")


# Checks that a swapped input is one modified test with both sources and its id.
def test_a_swapped_input_is_one_modified_test_with_both_sources():
    after = BASE_TESTS.replace("median([3, 1, 2]) == 2", "median([1, 2, 3]) == 2")
    out = _changed(after)
    assert [(t.name, t.status) for t in out] == [("test_median_odd_length", "modified")]
    assert "[3, 1, 2]" in out[0].before and "[1, 2, 3]" in out[0].after
    assert out[0].id == "tests/test_stats.py::test_median_odd_length"


# Checks that a parametrize refactor is a modified test whose source includes the
# decorator.
def test_a_parametrize_refactor_includes_the_decorator_in_the_source():
    after = BASE_TESTS.replace(
        "def test_median_odd_length():\n    assert median([3, 1, 2]) == 2\n",
        "@pytest.mark.parametrize('values, expected', [([1, 2, 3], 2)])\n"
        "def test_median_odd_length(values, expected):\n    assert median(values) == expected\n",
    ).replace("from src.stats", "import pytest\nfrom src.stats")
    [t] = _changed(after)
    assert t.status == "modified" and t.after.startswith("@pytest.mark.parametrize")


# Checks that a removed test is reported removed (empty after) and an added one is not
# reported.
def test_a_removed_test_is_reported_removed_and_an_added_one_is_not_reported():
    after = BASE_TESTS.replace(
        "def test_median_odd_length():\n    assert median([3, 1, 2]) == 2\n\n\n", ""
    ) + "\n\ndef test_median_two_values():\n    assert median([1, 3]) == 2.0\n"
    out = _changed(after)
    assert [(t.name, t.status) for t in out] == [("test_median_odd_length", "removed")]
    assert out[0].after == ""


# Checks that moving tests into a class reports the module-level tests as removed,
# while the class methods are found as tests.
def test_a_move_into_a_class_is_a_removal_of_the_module_level_test():
    after = ("from src.stats import mean, median\n\n\n"
             "class TestMedian:\n    def test_odd_length(self):\n"
             "        assert median([3, 1, 2]) == 2\n\n"
             "    def test_even_length(self):\n        assert median([1, 2, 3, 4]) == 2.5\n\n\n"
             "def test_mean():\n    assert mean([1, 2, 3, 4]) == 2.5\n")
    names = {(t.name, t.status) for t in _changed(after)}
    assert names == {("test_median_odd_length", "removed"), ("test_median_even_length", "removed")}
    fns = _test_functions(after)
    assert "TestMedian.test_odd_length" in fns


# Checks that an unchanged test file and a non-test file report nothing.
def test_an_unchanged_test_file_and_a_non_test_file_yield_nothing():
    assert _changed(BASE_TESTS) == ()
    assert changed_tests(files=["src/stats.py"], before=lambda p: "a", after=lambda p: "b") == ()


# Checks that a new test file reports no changed existing tests.
def test_a_new_test_file_has_no_existing_tests():
    assert changed_tests(files=["tests/test_new.py"], before=lambda p: None,
                         after=lambda p: "def test_x(): pass\n") == ()


# Checks that a deleted test file reports each of its tests removed.
def test_a_deleted_test_file_reports_every_test_removed():
    out = changed_tests(files=["tests/test_stats.py"], before=lambda p: BASE_TESTS,
                        after=lambda p: None)
    assert {t.status for t in out} == {"removed"} and len(out) == 3


# Checks that a test file that does not parse is one `<file>` entry.
def test_a_file_that_does_not_parse_falls_back_to_a_whole_file_entry():
    out = changed_tests(files=["tests/test_stats.py"], before=lambda p: BASE_TESTS,
                        after=lambda p: "def test_(:\n")
    assert [(t.name, t.status) for t in out] == [("<file>", "modified")]
    assert out[0].before == BASE_TESTS


# Checks that a changed non-Python test file is one `<file>` entry.
def test_a_non_python_test_file_is_one_whole_file_entry():
    out = changed_tests(files=["tests/median.test.js"], before=lambda p: "expect(1)",
                        after=lambda p: "expect(2)")
    assert [(t.path, t.name, t.status) for t in out] == [("tests/median.test.js", "<file>", "modified")]


# Checks that trailing whitespace or a comment added or removed inside a test is not a
# change: a test's protection is what it executes.
def test_whitespace_and_comment_only_changes_are_not_changes():
    after = BASE_TESTS.replace("    assert median([3, 1, 2]) == 2", "    assert median([3, 1, 2]) == 2   ")
    assert _changed(after) == ()
    commented = BASE_TESTS.replace(
        "def test_median_odd_length():\n",
        "def test_median_odd_length():\n    # the unsorted input matters\n")
    assert _changed(commented) == ()
    assert _changed(BASE_TESTS, base=commented) == ()


# Checks that adding a docstring to a test is a change.
def test_a_docstring_change_is_a_change():
    after = BASE_TESTS.replace(
        "def test_median_odd_length():\n",
        'def test_median_odd_length():\n    """now documented"""\n')
    assert [t.name for t in _changed(after)] == ["test_median_odd_length"]


# --------------------------------------------------------------------------
# Changes outside the test functions: the `<module>` entry
# --------------------------------------------------------------------------

CLASS_TESTS = """from src.stats import median


class TestMedian:
    def test_odd_length(self):
        assert median([3, 1, 2]) == 2
"""

CASES_TESTS = """import pytest
from src.stats import median

CASES = [([3, 1, 2], 2), ([1, 2, 3, 4], 2.5)]


@pytest.mark.parametrize("values, expected", CASES)
def test_median(values, expected):
    assert median(values) == expected
"""


# Checks that a skip marker added to a test class is a `<module>` change whose source
# shows the marker and not the tests themselves.
def test_a_skip_marker_added_to_a_test_class_is_a_module_change():
    after = CLASS_TESTS.replace("class TestMedian:", "@pytest.mark.skip\nclass TestMedian:") \
                       .replace("from src.stats", "import pytest\nfrom src.stats")
    out = _changed(after, base=CLASS_TESTS)
    assert [(t.name, t.status) for t in out] == [("<module>", "modified")]
    assert "@pytest.mark.skip" in out[0].after and "@pytest.mark.skip" not in out[0].before
    assert "test_odd_length" not in out[0].after  # the tests themselves are not the unit
    assert out[0].id == "tests/test_stats.py::<module>"


# Checks that editing a module-level parametrize data list is a `<module>` change.
def test_a_parametrize_data_list_changed_outside_the_function_is_a_module_change():
    after = CASES_TESTS.replace("([3, 1, 2], 2)", "([1, 2, 3], 2)")
    out = _changed(after, base=CASES_TESTS)
    assert [(t.name, t.status) for t in out] == [("<module>", "modified")]
    assert "[3, 1, 2]" in out[0].before and "[1, 2, 3]" in out[0].after


# Checks that a changed helper or fixture is a `<module>` change, beside a changed
# test when both change.
def test_a_fixture_or_helper_change_is_a_module_change():
    base = BASE_TESTS + "\n\ndef _sample():\n    return [3, 1, 2]\n"
    after = base.replace("return [3, 1, 2]", "return [1, 2, 3]")
    assert [t.name for t in _changed(after, base=base)] == ["<module>"]
    with_fixture = ("import pytest\n" + BASE_TESTS
                    + "\n\n@pytest.fixture\ndef values():\n    return [3, 1, 2]\n")
    both = (with_fixture.replace("median([3, 1, 2])", "median([1, 2, 3])")
                        .replace("return [3, 1, 2]", "return [1, 2, 3]"))
    assert [t.name for t in _changed(both, base=with_fixture)] == ["test_median_odd_length", "<module>"]


# Checks that a removed import and an altered import are each a `<module>` change and an
# added import is not.
def test_a_removed_or_altered_import_is_a_module_change_but_an_added_one_is_not():
    added = BASE_TESTS.replace("from src.stats", "import pytest\nfrom src.stats")
    assert _changed(added) == ()
    assert [t.name for t in _changed(BASE_TESTS, base=added)] == ["<module>"], \
        "removing `import pytest` again is a change"
    altered = BASE_TESTS.replace("from src.stats import", "from src.stats_old import")
    assert [t.name for t in _changed(altered)] == ["<module>"]


# Checks that a new test function or a new test class of new methods is not a change.
def test_adding_tests_is_not_a_module_change():
    new_fn = BASE_TESTS + "\n\ndef test_two():\n    assert median([1, 3]) == 2.0\n"
    assert _changed(new_fn) == ()
    new_class = BASE_TESTS + ("\n\nclass TestMore:\n    def test_two(self):\n"
                              "        assert median([1, 3]) == 2.0\n")
    assert _changed(new_class) == ()


# Checks that a comment added outside the tests is not a change.
def test_a_comment_change_outside_the_tests_is_not_a_module_change():
    after = BASE_TESTS.replace("from src.stats import mean, median\n",
                               "from src.stats import mean, median\n# helpers below\n")
    assert _changed(after) == ()


# Checks that a change to a test class's non-test member is a `<module>` change.
def test_a_test_class_that_keeps_a_non_test_member_stays_in_the_residual():
    base = CLASS_TESTS.replace("class TestMedian:\n", "class TestMedian:\n    LIMIT = 3\n\n")
    after = base.replace("LIMIT = 3", "LIMIT = 1")
    out = _changed(after, base=base)
    assert [t.name for t in out] == ["<module>"] and "LIMIT = 1" in out[0].after


# Returns a TestChangeAnalysis for `test_id` with `equivalent` and `where`.
def _analysis(test_id, equivalent, where=""):
    return TestChangeAnalysis(test_id=test_id, protected_before="b", protected_after="a",
                              protection_equivalent=equivalent, equivalent_where=where)


# Checks that lost_protection lists every analysis saying protection was lost, listed
# by the packet or volunteered.
def test_lost_protection_counts_every_analysis_that_says_so_listed_or_not():
    from harness.decide.test_changes import lost_protection

    analyses = (_analysis("t.py::listed", False), _analysis("t.py::volunteered", False),
                _analysis("t.py::fine", True, "itself"))
    assert lost_protection(analyses) == ("t.py::listed", "t.py::volunteered")
    assert lost_protection(()) == ()


# Checks that an equivalence claim without a location is unexplained only for tests
# the packet listed, including a blank location.
def test_unexplained_equivalence_applies_only_to_listed_tests():
    from harness.decide.test_changes import unexplained_equivalence

    analyses = (_analysis("t.py::listed_bare", True), _analysis("t.py::listed_named", True, "TestX.test_a"),
                _analysis("t.py::volunteered_bare", True), _analysis("t.py::lost", False))
    listed = ["t.py::listed_bare", "t.py::listed_named", "t.py::lost"]
    assert unexplained_equivalence(analyses, listed) == ("t.py::listed_bare",)
    assert unexplained_equivalence(analyses, []) == ()
    assert unexplained_equivalence((_analysis("t.py::x", True, "   "),), ["t.py::x"]) == ("t.py::x",)


# Checks that missing_analyses matches ids exactly, ignoring surrounding spaces.
def test_missing_analyses_is_by_exact_id():
    changed = (ChangedTest(path="t.py", name="test_a", status="modified", before="x", after="y"),
               ChangedTest(path="t.py", name="test_b", status="removed", before="x", after=""))
    assert missing_analyses(changed, ["t.py::test_a"]) == ("t.py::test_b",)
    assert missing_analyses(changed, ["t.py::test_a", " t.py::test_b "]) == ()
    assert missing_analyses((), []) == ()


# Checks that file_at reads a file's committed version (None when absent) and feeds
# changed_tests the base side.
def test_file_at_reads_the_base_version_from_git(tmp_path):
    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_x.py").write_text("def test_a(): assert 1\n")

    # Runs git in the test repository. Errors: CalledProcessError on failure.
    def git(*a):
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)

    git("init", "-q"); git("config", "user.email", "t@t"); git("config", "user.name", "t")
    git("add", "-A"); git("commit", "-qm", "base")
    (repo / "tests" / "test_x.py").write_text("def test_a(): assert 2\n")
    assert file_at(repo, "HEAD", "tests/test_x.py") == "def test_a(): assert 1\n"
    assert file_at(repo, "HEAD", "tests/nope.py") is None
    out = changed_tests(files=["tests/test_x.py"],
                        before=lambda p: file_at(repo, "HEAD", p),
                        after=lambda p: (repo / p).read_text())
    assert [(t.name, t.status) for t in out] == [("test_a", "modified")]


# Checks that the review packet carries the build's changed tests through the same
# scrub as the diff (the builder id removed).
def test_the_packet_carries_changed_tests_scrubbed(ticket, build, config):
    from harness.review.blind import to_review_packet

    tainted = ChangedTest(path="tests/t.py", name="test_a", status="modified",
                          before=f"# by {build.builder_id}\ndef test_a(): pass",
                          after="def test_a(): assert True")
    b = build.model_copy(update={"changed_tests": (tainted,)})
    packet = to_review_packet(ticket=ticket, build=b, config=config)
    assert len(packet.changed_tests) == 1
    assert build.builder_id not in packet.changed_tests[0].before
    assert packet.changed_tests[0].id == "tests/t.py::test_a"


# Checks that analyses and the missing, unexplained and lost lists survive a Verdict
# event's write and parse.
def test_analysis_model_round_trips_through_the_verdict_event():
    from harness.record import events

    a = TestChangeAnalysis(test_id="t.py::test_a", protected_before="b", protected_after="a",
                           protection_equivalent=False)
    ev = events.Verdict(
        ticket_id="T", round=1, branch="b", candidate_id="c", role="security_reviewer",
        verdict="pass", model="m", family="f", reasoning="r", checked=[], evidence=None,
        span_id="s", diff_sha256="0" * 64, presented_sha256="0" * 64,
        injection_attempt_detected=False, partial_set=False, exposure=None,
        test_changes=[a], test_changes_missing=["t.py::test_b"],
        test_changes_unexplained=[], test_changes_lost=["t.py::test_a"],
    )
    back = events.parse(ev.to_record("run"))
    assert back.test_changes == [a] and back.test_changes_missing == ["t.py::test_b"]
    assert back.test_changes_lost == ["t.py::test_a"] and back.test_changes_unexplained == []


# Checks that only test functions and Test* class test methods (async included) are
# found as tests.
@pytest.mark.parametrize("source, expected", [
    ("def test_a(): pass\ndef helper(): pass\n", {"test_a"}),
    ("class TestX:\n    def test_m(self): pass\n    def util(self): pass\n", {"TestX.test_m"}),
    ("class Helper:\n    def test_m(self): pass\n", set()),
    ("async def test_async(): pass\n", {"test_async"}),
])
def test_test_functions_finds_tests_and_only_tests(source, expected):
    assert set(_test_functions(source)) == expected


# --------------------------------------------------------------------------
# Additions are additions; renames and id spellings do not hide changes
# --------------------------------------------------------------------------

# Checks that extending an import or adding a helper and fixture for a new test is not
# a change.
def test_extending_an_import_or_adding_a_helper_is_not_a_module_change():
    base = "from src.stats import mean\n\n\ndef test_mean():\n    assert mean([1, 3]) == 2\n"
    after = ("from src.stats import mean, median\nimport pytest\n\n\n"
             "def _values():\n    return [3, 1, 2]\n\n\n@pytest.fixture\ndef vals():\n"
             "    return _values()\n\n\ndef test_mean():\n    assert mean([1, 3]) == 2\n\n\n"
             "def test_median(vals):\n    assert median(vals) == 2\n")
    assert _changed(after, base=base) == ()


# Checks that additions affecting existing tests (pytestmark, autouse fixtures,
# shadowing the code under test, setup hooks, pytest hooks, aliased or renamed
# fixtures) are `<module>` changes.
@pytest.mark.parametrize("added", [
    "pytestmark = pytest.mark.skip\n",
    "@pytest.fixture(autouse=True)\ndef _patch(monkeypatch):\n    monkeypatch.setattr('src.stats.sorted', list)\n",
    # Shadowing the code under test: every existing test now checks this stub.
    "def mean(xs):\n    return 2\n",
    "class mean:\n    def __new__(cls, xs):\n        return 2\n",
    # Called by pytest without being asked.
    "def setup_module():\n    pytest.skip('later')\n",
    "def setup_function():\n    pytest.skip('later')\n",
    "def pytest_generate_tests(metafunc):\n    pass\n",
    "def pytest_collection_modifyitems(items):\n    items.clear()\n",
    # A decorator that is not a plain fixture: an aliased autouse, a marker.
    "auto = pytest.fixture(autouse=True)\n\n\n@auto\ndef _p():\n    pytest.skip('x')\n",
    "@pytest.fixture(name='monkeypatch')\ndef _mp():\n    return None\n",
])
def test_an_addition_that_changes_every_existing_test_is_a_module_change(added):
    base = "import pytest\nfrom src.stats import mean\n\n\ndef test_mean():\n    assert mean([1, 3]) == 2\n"
    assert [t.name for t in _changed(base + "\n\n" + added, base=base)] == ["<module>"]


# Checks that removing a name from an import is a `<module>` change.
def test_removing_a_name_from_an_import_is_still_a_module_change():
    base = "from src.stats import mean, median\n\n\ndef test_mean():\n    assert mean([1, 3]) == 2\n"
    assert [t.name for t in _changed(base.replace(", median", ""), base=base)] == ["<module>"]


# Checks that an analysis id with stray whitespace still matches its listed test.
@pytest.mark.parametrize("written", [
    " tests/test_stats.py::test_a ", "tests/test_stats.py::test_a\n"])
def test_a_stray_space_in_an_id_does_not_hide_an_unexplained_equivalence(written):
    from harness.decide.test_changes import unexplained_equivalence

    a = TestChangeAnalysis(test_id=written, protected_before="b", protected_after="a",
                           protection_equivalent=True, equivalent_where="")
    assert unexplained_equivalence((a,), ["tests/test_stats.py::test_a"]) == (
        "tests/test_stats.py::test_a",)


# Checks that pytest's `Class::method` id spelling matches `Class.method`.
def test_pytests_class_spelling_counts_as_the_same_test():
    from harness.decide.test_changes import normalise_test_id

    changed = (ChangedTest(path="t.py", name="TestX.test_a", status="modified",
                           before="x", after="y"),)
    assert missing_analyses(changed, ["t.py::TestX::test_a"]) == ()
    assert normalise_test_id(" t.py :: TestX::test_a ") == "t.py::TestX.test_a"


# Checks that a captured diff of a renamed file lists both the old and the new path.
def test_a_renamed_file_shows_its_old_path(tmp_path):
    from harness.runtime.git_ops import Worktree
    from tests.support.probes import capture_diff

    repo = tmp_path / "r"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("on: push\njobs: {}\n" * 5)

    # Runs git in the test repository. Returns: stripped stdout.
    def git(*a):
        return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True,
                              text=True).stdout.strip()

    git("init", "-q"); git("config", "user.email", "t@t"); git("config", "user.name", "t")
    git("add", "-A"); git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("mv", ".github/workflows/ci.yml", "docs-ci.yml")
    diff = capture_diff(worktree=Worktree(path=repo, branch="b", base_ref=base,
                                          git_dir=repo / ".git"))
    assert ".github/workflows/ci.yml" in diff.files and "docs-ci.yml" in diff.files


# Checks that a new fixture named like one an existing test requests is a `<module>`
# change.
def test_a_fixture_named_like_one_an_existing_test_requests_is_a_module_change():
    base = ("import pytest\nfrom src.stats import mean\n\n\n"
            "def test_mean(values):\n    assert mean(values) == 2\n")
    added = "@pytest.fixture\ndef values():\n    return [2, 2]\n"
    assert [t.name for t in _changed(base + "\n\n" + added, base=base)] == ["<module>"]


# Checks that any addition to a conftest.py is a `<module>` change.
def test_any_addition_to_a_conftest_is_a_change():
    base = "import pytest\n\n\n@pytest.fixture\ndef values():\n    return [3, 1, 2]\n"
    added = "\n\n@pytest.fixture\ndef other():\n    return 1\n"
    out = _changed(base + added, path="tests/conftest.py", base=base)
    assert [t.name for t in out] == ["<module>"]


# Checks that the conftest rule applies by file name even when it holds a test.
def test_an_addition_to_a_conftest_with_a_test_of_its_own_is_still_a_change():
    base = ("import pytest\n\n\n@pytest.fixture\ndef values():\n    return [3, 1, 2]\n\n\n"
            "def test_values(values):\n    assert values\n")
    added = "\n\n@pytest.fixture\ndef other():\n    return 1\n"
    out = _changed(base + added, path="tests/conftest.py", base=base)
    assert [t.name for t in out] == ["<module>"]


# Checks that a new conftest.py is reported as a `<file>` entry.
def test_a_new_conftest_is_reported_though_it_has_no_tests_of_its_own():
    new = "import pytest\n\n\ndef pytest_collection_modifyitems(items):\n    items.clear()\n"
    out = changed_tests(files=["tests/unit/conftest.py"], before=lambda p: None,
                        after=lambda p: new)
    assert [(t.name, t.before, t.after) for t in out] == [("<file>", "", new)]


# Checks that changes to pytest configuration in pyproject.toml, setup.cfg, tox.ini or
# pytest.ini are reported as `<file>` entries.
@pytest.mark.parametrize("path,before,after", [
    ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-q"\n',
     '[tool.pytest.ini_options]\naddopts = "-q --deselect tests/test_stats.py::test_a"\n'),
    ("setup.cfg", "[tool:pytest]\naddopts = -q\n", "[tool:pytest]\naddopts = -q -k 'not median'\n"),
    ("tox.ini", "[tox]\n", "[tox]\n\n[pytest]\ntestpaths = src\n"),
    ("pytest.ini", None, "[pytest]\naddopts = -p no:randomly --ignore=tests\n"),
])
def test_a_change_to_what_pytest_runs_is_reported(path, before, after):
    out = changed_tests(files=[path], before=lambda p: before, after=lambda p: after)
    assert [(t.path, t.name) for t in out] == [(path, "<file>")]


# Checks that a pyproject.toml change outside the pytest section is not reported.
def test_a_pyproject_change_outside_pytest_is_not_a_test_change():
    before = '[project]\nname = "x"\n\n[tool.pytest.ini_options]\naddopts = "-q"\n'
    after = before.replace('name = "x"', 'name = "y"')
    assert changed_tests(files=["pyproject.toml"], before=lambda p: before,
                         after=lambda p: after) == ()
