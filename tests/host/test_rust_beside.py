# tests/host/test_rust_beside.py
# Purpose: Checks that Haskap runs the Rust tests of a change its project's own test command does
#   not run, as strictly as that command's (harness.checks.beside, harness.host.checks.run_suites):
#   new Rust and updated Rust with real Cargo builds in the real sandbox, each way of failing,
#   Python and Rust changed together with each part shown; which files are whose; one answer of
#   several; and that a project without Rust, whose Rust the change does not touch, or whose own
#   command runs it, is checked as before.
# Used by: pytest. The builds need the pinned Rust (Rust Anything in HASKAP_TOOLCHAINS), else skipped.

from __future__ import annotations

import pytest

from harness.checks import beside, efficacy
from harness.checks.efficacy import EfficacyResult
from harness.host import checks
from harness.models import SuiteResults
from harness.runtime import rust_tests, testing
from tests.host.host_world import FIXED, World, act
from tests.host.test_host_checks import SETTINGS, _wf
from tests.host.test_host_jail import _bwrap_works
from tests.support.rust_world import (
    MANIFEST,
    PROJECT,
    PY,
    PY_TEST,
    PYTEST,
    RS,
    RS_TEST,
    RUST,
    Change,
    needs_rust,
)

needs_sandbox = pytest.mark.skipif(not _bwrap_works(), reason="the sandbox the tests run in cannot start here")
RUST_ROW = beside.LANGUAGES[0]
THE_RUST = "Rust"
BOTH = {**PROJECT, **RUST}
# An update of each side with a test that catches it, and one of each that a test does not.
RS_NEW = RS.replace("t.to_lowercase()", 't.to_lowercase().replace(" ", "-")')
RS_TEST_NEW = RS_TEST + '\n#[test]\nfn dashes() {\n    assert_eq!(slug::slug("a b"), "a-b");\n}\n'
RS_TEST_IDLE = RS_TEST + '\n#[test]\nfn again() {\n    assert_eq!(slug::slug("CD"), "cd");\n}\n'
PY_NEW = PY.replace("t.lower()", 't.lower().replace(" ", "-")')
PY_TEST_NEW = PY_TEST + '\n\ndef test_dashes():\n    assert slug("a b") == "a-b"\n'
PY_TEST_IDLE = PY_TEST + '\n\ndef test_again():\n    assert slug("CD") == "cd"\n'
RS_CHANGE = {"rust/src/lib.rs": RS_NEW, "rust/tests/slug.rs": RS_TEST_NEW}
PY_CHANGE = {"slug.py": PY_NEW, "tests/test_slug.py": PY_TEST_NEW}


# ------------------------------------------------------------- real builds, real sandbox

@needs_rust()
@pytest.mark.parametrize("base, change, passes, outcome, why", [
    # The first round: the Rust is new, and its tests have now been run.
    (PROJECT, RUST, True, "new_code", ""),
    (PROJECT, {**RUST, "rust/tests/slug.rs": RS_TEST.replace('"ab"', '"no"')}, False, "", ""),
    # A later round brings it up to date: a test must catch it.
    (BOTH, RS_CHANGE, True, "verified", ""),
    (BOTH, {"rust/src/lib.rs": RS_NEW, "rust/tests/slug.rs": RS_TEST_IDLE}, True, "unverified", ""),
    (BOTH, {"rust/src/lib.rs": RS_NEW}, True, "unverified", "no test"),
    # Both sides: each has to be shown by its own tests.
    (BOTH, {**RS_CHANGE, **PY_CHANGE}, True, "verified", ""),
    (BOTH, {**RS_CHANGE, "slug.py": PY_NEW, "tests/test_slug.py": PY_TEST_IDLE}, True, "unverified",
     "the project's tests"),
    (BOTH, {**PY_CHANGE, "rust/src/lib.rs": RS_NEW, "rust/tests/slug.rs": RS_TEST_IDLE}, True,
     "unverified", "the Rust tests"),
    # A test of a function the change adds cannot be built without it, by its name alone: caught.
    (BOTH, {"rust/src/lib.rs": RS + "\npub fn twice(t: &str) -> String {\n    slug(t) + &slug(t)\n}\n",
            "rust/tests/slug.rs": RS_TEST + '\n#[test]\nfn twice() {\n    assert_eq!(slug::twice("A"), "aa");\n}\n'},
     True, "verified", "slug.rs uses twice"),
    # One that no longer fits for another reason (an argument more) is not a test that caught it.
    (BOTH, {"rust/src/lib.rs": RS.replace("t: &str", "t: &str, _n: u8"),
            "rust/tests/slug.rs": RS_TEST.replace('"AB"', '"AB", 1')}, True, "could_not_run", "E0061"),
], ids=["new", "new-failing", "updated", "updated-not-caught", "updated-no-test", "both", "both-python-not-caught",
        "both-rust-not-caught", "added-name", "other-signature"])
def test_a_changes_rust_is_run_and_shown_by_its_own_tests(tmp_path, base, change, passes, outcome, why):
    c = Change(tmp_path, base, change)
    ran, eff = c.check()
    assert set(ran) == {beside.PROJECT, THE_RUST} and ran[beside.PROJECT].passed, ran
    r = ran[THE_RUST]
    assert r.passed is passes, r.summary
    if not passes:
        assert r.failing_tests == ("rust/tests/slug.rs::lowers",) and r.counts["failed"] == 1
        assert "assertion" in r.output                 # what the fixing step is given
    if outcome:
        assert eff.outcome == outcome and why in eff.reason, (eff.outcome, eff.reason)
    # What was built and fetched is gone.
    assert not (c.folder / "rust").exists()


# Failing Python with passing Rust, and Rust with no test at all, each do not pass.
@needs_rust()
def test_neither_suite_covers_for_the_other(tmp_path):
    ran, _eff = Change(tmp_path / "a", BOTH, {**RS_CHANGE, "slug.py": "def slug(t):\n    return t\n"}).check()
    assert not ran[beside.PROJECT].passed and ran[THE_RUST].passed
    ok, why = beside.tests_check(list(ran.items()))
    assert not ok and "test_slug.py::test_slug" in why
    ran, _eff = Change(tmp_path / "b", PROJECT, {k: v for k, v in RUST.items() if "tests" not in k}).check()
    assert ran[THE_RUST].collected_nothing and not ran[THE_RUST].passed
    assert not beside.tests_check(list(ran.items()))[0]
    assert beside.together(list(ran.items())).collected_nothing


# ----------------------------------------------------------------- as before, for the rest

# Records each command the checks run, answering every one as passed. Returns: the record.
def _stand_in(monkeypatch) -> list:
    said = []
    monkeypatch.setattr(testing, "run_tests", lambda **kw: said.append(("tests", kw["command"])) or SuiteResults(
        passed=True, command=kw["command"], summary="ok"))
    monkeypatch.setattr(efficacy, "check", lambda **kw: said.append(
        ("efficacy", kw["test_command"], tuple(kw["files"]), kw.get("suite"))) or EfficacyResult(
        outcome="verified", reason="r"))
    monkeypatch.setattr(rust_tests, "toolchain", lambda: pytest.fail("Rust was looked for"))
    return said


# No Rust; Rust the change does not touch; a Rust file of no crate; and a command that runs Rust.
@pytest.mark.parametrize("base, change, command", [
    (PROJECT, PY_CHANGE, PYTEST),
    (BOTH, PY_CHANGE, PYTEST),
    (PROJECT, {"rust/app.rs": RS}, PYTEST),
    (PROJECT, {"tests/fixtures/x/Cargo.toml": MANIFEST, "tests/fixtures/x/src/lib.rs": RS}, PYTEST),
    (BOTH, RS_CHANGE, "cargo test --manifest-path rust/Cargo.toml"),
    (BOTH, RS_CHANGE, "maturin develop && pytest"),
], ids=["no-rust", "untouched", "no-crate", "fixture", "cargo", "maturin"])
def test_other_changes_are_checked_exactly_as_before(tmp_path, monkeypatch, base, change, command):
    said = _stand_in(monkeypatch)
    ran, _eff = Change(tmp_path, base, change).check(command)
    assert list(ran) == [beside.PROJECT]
    assert said == [("tests", command), ("efficacy", command, tuple(change), None)]


# A command that may run the Rust (its script says cargo) decides alone while it shows the change;
# when no test of it catches the change, the Rust is shown by its own tests.
@needs_rust()
def test_a_command_that_may_run_the_rust_decides_first(tmp_path):
    base = {**BOTH, "ci.sh": f"{PYTEST}  # and cargo test\n"}
    ran, eff = Change(tmp_path / "a", base, RS_CHANGE).check("sh ci.sh")
    assert set(ran) == {beside.PROJECT, THE_RUST} and eff.outcome == "verified", eff
    sees = "def test_rust():\n    assert 'replace' in open('rust/src/lib.rs').read()\n"
    ran, eff = Change(tmp_path / "b", base, {**RS_CHANGE, "tests/test_rust.py": sees}).check("sh ci.sh")
    assert set(ran) == {beside.PROJECT} and eff.outcome == "verified", eff


@pytest.mark.parametrize("command, files, runs", [
    ("pytest -q", {}, False),
    ("cargo test", {}, True),
    ("pytest && cargo nextest run", {}, True),
    ("make test", {"Makefile": "test:\n\tpytest\n"}, False),
    ("make test", {"Makefile": "test:\n\tcargo test\n"}, None),
    ("./ci.sh", {"ci.sh": "cd rust && cargo test\n"}, None),
    ("npm test", {"package.json": '{"scripts": {"test": "napi build && node --test"}}'}, None),
    ("pytest", {"conftest.py": "import subprocess  # cargo build\n"}, None),
])
def test_what_a_command_runs_is_read_from_the_project_before_the_change(command, files, runs):
    assert beside.runs(command, RUST_ROW, lambda p: files.get(p, "")) is runs


# ------------------------------------------------------------------------ whose file is it

@pytest.mark.parametrize("files, project, packages", [
    # The crate's code, manifest and lockfile, and what else lies in its top folder that is no code.
    (["rust/a/src/lib.rs", "rust/a/Cargo.toml", "rust/log.jsonl", "rust/RULES.md", ".gitignore"], [], ("rust/a",)),
    # Its Python wrapper is the project's when the project changes too, else goes with the crate.
    (["rust/a/src/lib.rs", "rust/a/python/a.py", "pkg.py"], ["pkg.py", "rust/a/python/a.py"], ("rust/a",)),
    (["rust/a/src/lib.rs", "rust/a/python/a.py"], [], ("rust/a",)),
    # Python of the project in the same top folder is never the crate's.
    (["src/a/src/lib.rs", "src/app.py", "README.md"], ["src/app.py", "README.md"], ("src/a",)),
    # A crate a test keeps as data, and Rust in no crate, are the project's.
    (["tests/data/c/src/lib.rs", "x/y.rs"], ["tests/data/c/src/lib.rs", "x/y.rs"], None),
])
def test_each_file_of_a_change_has_one_suite(tmp_path, files, project, packages):
    for crate in ("rust/a", "src/a", "tests/data/c"):
        (tmp_path / crate).mkdir(parents=True)
        (tmp_path / crate / "Cargo.toml").write_text(MANIFEST, encoding="utf-8")
    left, part = beside.split(files, tmp_path, RUST_ROW)
    assert sorted(left) == sorted(project)
    assert (part.packages if part else None) == packages
    assert sorted([*left, *(part.files if part else ())]) == sorted(files)


# The answer that counts most against the change is the change's: none hides behind another's.
def test_one_part_never_covers_another():
    def e(outcome, **kw):
        return EfficacyResult(outcome=outcome, reason=outcome, **kw)

    worst = [e("unverified"), e("could_not_run"), e("unverified", already_failing=("t",)),
             e("could_not_run", base_has_no_suite=True), e("new_code"), e("verified")]
    for k, bad in enumerate(worst):
        for other in worst[k:]:
            for pair in ([("a", bad), ("b", other)], [("a", other), ("b", bad)]):
                got = beside.efficacy(pair)
                assert (got.outcome, got.base_has_no_suite) == (bad.outcome, bad.base_has_no_suite)
    assert beside.efficacy([("a", worst[0]), ("b", worst[5])]).reason == "the a tests: unverified"


# The tests a task names stand for revert-and-rerun of what the project's command covers, never of
# the Rust: that has to be shown by its own.
@needs_sandbox
@pytest.mark.parametrize("rust, passes", [("verified", True), ("unverified", False)])
def test_the_tasks_named_tests_do_not_stand_for_the_rust(tmp_path, monkeypatch, rust, passes):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": lambda _n: act(workspace={"app.py": FIXED})}
    ok = SuiteResults(passed=True, command=PYTEST, summary="ok", counts={"passed": 1})
    shown = [(beside.PROJECT, EfficacyResult(outcome="unverified", reason="nothing caught it")),
             (THE_RUST, EfficacyResult(outcome=rust, reason="the Rust answer"))]
    monkeypatch.setattr(checks, "run_suites", lambda *_a: (
        [(beside.PROJECT, ok), (THE_RUST, ok)], beside.efficacy(shown), shown))
    status = w.host(_wf(), **SETTINGS).start()
    res = w.host(_wf(), **SETTINGS).results()["check"]
    assert res["checks"]["required_check:fail_to_pass"] == "passed"
    assert res["checks"]["required_check:efficacy"] == ("passed" if passes else "failed"), res["detail"]
    assert (status["status"] == "waiting") is passes
    assert res["checks"]["the Rust tests"] == res["checks"]["the project's tests"] == "passed"


# The check of a run says which tests ran, and memory still learns the project's own command.
def test_the_suites_are_joined_with_the_projects_command():
    ran = [(beside.PROJECT, SuiteResults(passed=True, command=PYTEST, summary="1 passed", counts={"passed": 1})),
           (THE_RUST, SuiteResults(passed=False, command="cargo test in rust", summary="boom", exit_code=1,
                                   counts={"passed": 2, "failed": 1}, failing_tests=("rust/tests/slug.rs::x",)))]
    one = beside.together(ran)
    assert not one.passed and one.command == PYTEST and one.counts == {"passed": 3, "failed": 1}
    assert one.failing_tests == ("rust/tests/slug.rs::x",) and one.exit_code == 1
    assert one.summary.index("1 passed") < one.summary.index("boom")
    assert checks.TEST_TIMEOUT
