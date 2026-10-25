# tests/review_gate/test_test_defects.py
# Purpose: Checks that an acceptance test broken in its own code is told apart from a
#   candidate's failure (harness.specialists.test_defects), from real pytest reports
#   and with no model: it is recorded, not counted against the candidate, named to the
#   builders and the coordinator, and sent back to the test engineer once.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _run, _hooks and the
#   APP_BASE, APP_ROUND and TESTS texts are imported by
#   tests/review_gate/test_required_evidence.py.
#
# A suspected test defect is a failure raised (not asserted) in the test's own code
# (its deepest frame outside a library), the same way on the base and on each
# candidate. An assertion about behaviour, or an exception raised in the candidate's
# code, stays the candidate's failure.

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from harness.agents.schemas import AcceptanceTestsOut
from harness.specialists import test_defects as td
from harness.specialists import test_report
from harness.specialists.engine import Hooks
from harness.specialists.runners import AcceptanceTests

# A library the tests call, written under a site-packages directory so its frames are
# not the test's.
LIB = '''class Error(Exception):
    pass


def _impl(url):
    if not url.startswith("http"):
        raise Error("APIRequestContext.get: Invalid URL")
    return "ok"


def get(url):
    return _impl(url)
'''
TESTS = '''import fakeclient


def test_ac1_tags_page():
    # covers: AC1
    fakeclient.get("/api/tags")


def test_ac2_tag_count():
    # covers: AC2
    from app import count
    assert count("a b") == 2


def test_ac3_app_raises():
    # covers: AC3
    from app import lookup
    value = lookup("x")
    assert value == 1
'''
APP_BASE = ""      # the base: nothing implemented
APP_ROUND = '''def count(text):
    return len(text.split()) + 1


def lookup(key):
    return {}[key]
'''


# Runs pytest (-q -rA) on a tree holding `app` and `tests` with the fake client on
# PYTHONPATH, as the acceptance run calls it.
# Returns: (results by test id, failures as test_report.failures reads them).
def _run(tmp_path: Path, app: str, tests: str = TESTS) -> tuple[dict, dict]:
    tree = tmp_path / f"tree-{abs(hash((app, tests)))}"
    (tree / "tests").mkdir(parents=True)
    lib = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "fakeclient.py").write_text(LIB)
    (tree / "tests" / "test_acceptance.py").write_text(tests)
    if app:
        (tree / "app.py").write_text(app)
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider",
                           "tests/test_acceptance.py"], cwd=tree, capture_output=True, text=True, check=False,
                          env={"PYTHONPATH": f"{lib}:{tree}", "PATH": "/usr/bin:/bin"})
    text = proc.stdout + proc.stderr
    results = {}
    import re

    for m in re.finditer(r"^(PASSED|FAILED|ERROR) (\S+)", text, re.MULTILINE):
        results[m.group(2)] = "passed" if m.group(1) == "PASSED" else "failed"
    return results, test_report.failures(text, results)


FILES = ["tests/test_acceptance.py"]
T1, T2, T3 = (f"tests/test_acceptance.py::{n}" for n in
              ("test_ac1_tags_page", "test_ac2_tag_count", "test_ac3_app_raises"))


# Checks that only the test raising inside its own code on the base and the candidate
# is suspected; an assertion failure or an exception in app.py is not, and fewer facts
# (no base report, a passing base, a different failure earlier) give no suspicion.
def test_a_test_that_raises_in_its_own_code_everywhere_is_a_suspected_defect_and_nothing_else_is(tmp_path):
    base = _run(tmp_path, APP_BASE)
    cand = _run(tmp_path, APP_ROUND)
    assert set(cand[0].values()) == {"failed"}
    # Where each raised, as the report shows it.
    assert cand[1][T1]["kind"] == "exception" and td.raised_in(cand[1][T1]) == "tests/test_acceptance.py"
    assert cand[1][T2]["kind"] == "assertion"
    assert cand[1][T3]["kind"] == "exception" and td.raised_in(cand[1][T3]) == "app.py"
    found = td.suspects(FILES, [cand], base)
    assert list(found) == [T1], found
    assert "Invalid URL" in found[T1]["cause"] and found[T1]["where"] == "tests/test_acceptance.py"
    # Fewer facts, no suspicion: one candidate and no base report; the base passing.
    assert td.suspects(FILES, [cand], (base[0], None)) == {}
    assert td.suspects(FILES, [cand, cand], (base[0], None)) == {T1: {**found[T1], "runs": 2}}
    assert td.suspects(FILES, [cand], ({T1: "passed"}, {})) == {}
    # It failed another way on an earlier candidate: not the same failure, not suspected.
    other = _run(tmp_path, APP_ROUND, TESTS.replace('"/api/tags"', 'None'))
    assert td.suspects(FILES, [other, cand], base) == {}


# Builds engine Hooks without __init__ for a test engineer whose stand-in call writes
# `answer_files` into its workspace and commits with real git in `repo`.
# Returns: (hooks, recorded audit events, messages sent to the test engineer).
def _hooks(tmp_path, repo, answer_files: dict[str, str]):
    recorded, seen = [], []

    # Stand-in test engineer call: records the message, writes the answer files,
    # returns an empty acceptance-tests answer.
    async def traced(**kw):
        seen.append(kw["message"])
        for rel, text in answer_files.items():
            (Path(kw["workspace"]) / rel).write_text(text)
        return AcceptanceTestsOut.model_validate({"tests": [], "contract": []}), None

    # Runs git in `repo`. Returns: its stdout. Errors: CalledProcessError on failure.
    def git(*a):
        return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True,
                              text=True).stdout

    # Commits everything in `repo` with `message`. Returns: the new commit sha.
    def commit_all(*, worktree, message):
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", message)
        return git("rev-parse", "HEAD").strip()

    h = Hooks.__new__(Hooks)
    h.team = SimpleNamespace(get=lambda r: SimpleNamespace(model=None) if r == "test_engineer" else None,
                             specialists=[SimpleNamespace(role="test_engineer",
                                                          profile=SimpleNamespace(id="test-engineer"))],
                             shares=lambda s, t: True, app={})
    h.repo, h.traced, h.config, h.config_path = repo, traced, None, None
    h.commit_all, h.audit = commit_all, SimpleNamespace(record=recorded.append)
    h.results, h.test_runs, h.test_failures, h.suspects = {}, {}, {}, {}
    h.tests_since_round, h.tests_repaired = 1, 0
    h.te_worktree = SimpleNamespace(path=str(repo), base_ref="HEAD", branch="main")
    return h, recorded, seen


# Checks that the suspected test is left out of the coordinator's count with its cause,
# flagged to the next round's builders as suspected, sent to the test engineer once
# before round 2 (the fix committed and recorded), and not sent again before round 3.
def test_the_stage_records_it_keeps_it_from_the_candidate_and_sends_it_back_once(tmp_path):
    base = _run(tmp_path, APP_BASE)
    cand = _run(tmp_path, APP_ROUND)
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "README.md").write_text("x\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost",
                    "commit", "-qm", "base"], check=True)
    base_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    (repo / "tests" / "test_acceptance.py").write_text(TESTS)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost",
                    "commit", "-qm", "acceptance tests"], check=True)
    fixed = TESTS.replace('"/api/tags"', '"http://127.0.0.1/api/tags"')
    h, recorded, seen = _hooks(tmp_path, repo, {"tests/test_acceptance.py": fixed})
    h.te_base = base_sha
    h.tests = AcceptanceTests(files={"tests/test_acceptance.py": TESTS}, tests=[], untestable=[],
                              base_results=base[0], commit="c")
    h.base_failures = base[1]
    h.test_failures[(1, "candidate-a")] = {"failures": cand[1]}
    found = h._suspected(1, "candidate-a", cand[0], {"failures": cand[1]})
    assert list(found) == [T1]
    # The coordinator: counted without it, and told which and why.
    h.test_runs["candidate-a"] = cand[0]
    told = h.coordinator_brief("candidate-a")
    assert "0 of 2 pass (1 more, suspected test defects, not counted)" in told
    assert "SUSPECTED ACCEPTANCE TEST DEFECTS" in told and "Invalid URL" in told
    # The genuine failures stay the candidate's, with why.
    assert "test_ac2_tag_count" in told and "test_ac3_app_raises" in told
    # The next round's builders are told it is suspected, not that it is theirs.
    brief = h.builder_brief(2)
    flagged = brief.split("SUSPECTED ACCEPTANCE TEST DEFECTS", 1)[1]
    assert T1 in flagged
    assert T1 not in brief.split("SUSPECTED ACCEPTANCE TEST DEFECTS", 1)[0].split("ACCEPTANCE TESTS (", 1)[0]
    # Before round 2: the test engineer, once, told which test and why, under the same rules.
    asyncio.run(h.between_rounds(SimpleNamespace(id="T-1", problem="p", definition_of_done="d",
                                                 acceptance_criteria=["a", "b", "c"]), 2))
    assert len(seen) == 1 and "FAIL IN THEIR OWN CODE" in seen[0] and T1 in seen[0]
    assert "TEST-FIRST CONTRACT" in seen[0]
    [rep] = [e for e in recorded if e.EVENT == "acceptance_tests_repaired"]
    assert rep.fixed == [T1] and rep.rejected == "" and rep.commit
    assert h.tests.files["tests/test_acceptance.py"] == fixed
    assert h.tests_since_round == 2
    # Bounded: not sent back again.
    asyncio.run(h.between_rounds(SimpleNamespace(id="T-1", problem="p", definition_of_done="d",
                                                 acceptance_criteria=["a", "b", "c"]), 3))
    assert len(seen) == 1


# Checks that a test engineer correction that changes app.py is rejected, nothing is
# committed, and the earlier tests stand.
def test_a_correction_that_touches_anything_but_its_tests_is_not_used(tmp_path):
    base = _run(tmp_path, APP_BASE)
    cand = _run(tmp_path, APP_ROUND)
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "app.py").write_text("")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost",
                    "commit", "-qm", "base"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                         text=True, check=True).stdout.strip()
    h, recorded, _seen = _hooks(tmp_path, repo, {"app.py": "def count(t):\n    return 0\n"})
    h.te_base = sha
    h.tests = AcceptanceTests(files={"tests/test_acceptance.py": TESTS}, tests=[], untestable=[],
                              base_results=base[0], commit="c")
    h.base_failures = base[1]
    h.test_failures[(1, "candidate-a")] = {"failures": cand[1]}
    h._suspected(1, "candidate-a", cand[0], {"failures": cand[1]})
    asyncio.run(h.between_rounds(SimpleNamespace(id="T-1", problem="p", definition_of_done="d",
                                                 acceptance_criteria=["a"]), 2))
    [rep] = [e for e in recorded if e.EVENT == "acceptance_tests_repaired"]
    assert "not its tests: app.py" in rep.rejected and rep.commit == ""
    assert h.tests.files == {"tests/test_acceptance.py": TESTS}, "the earlier tests stand"


# Checks that completeness reports a criterion covered only by a suspected test as
# unverified (blocking, with a note) and a genuine failure as failing.
def test_completeness_counts_a_suspected_test_neither_way_and_keeps_a_genuine_failure(tmp_path):
    from harness.decide import completeness as cp
    from harness.models import Diff, Ticket

    cand = tmp_path / "cand"
    cand.mkdir()
    (cand / "app.py").write_text("def count(text):\n    return len(text.split()) + 1\n")
    tests = {"tests/test_acceptance.py": (
        "def test_ac1_page():\n    # covers: AC1\n    raise ValueError('unknown url type: /tags')\n\n\n"
        "def test_ac2_count():\n    # covers: AC2\n    from app import count\n    assert count('a b') == 2\n")}
    build = SimpleNamespace(worktree_path=str(cand), candidate_id="candidate-a",
                            gate_diff=Diff(patch="p", files=("app.py",), lines_changed=1))
    t1 = "tests/test_acceptance.py::test_ac1_page"
    specialists = SimpleNamespace(
        tests=AcceptanceTests(files=tests, tests=[], untestable=[], base_results={}, commit="c"),
        results={}, suspects={"candidate-a": {t1: {"cause": "ValueError: unknown url type",
                                                    "where": "tests/test_acceptance.py", "runs": 1}}})
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d",
                    acceptance_criteria=("The tags page lists tags", "Counting 'a b' gives 2"))
    out = cp.evaluate_run(ticket=ticket, build=build, outcome=None, specialists=specialists,
                          run_dir=tmp_path / "run", round_no=1)
    by = {c["id"]: c for c in out.criteria}
    # Not counted against the candidate, but no result either: a required check
    # whose result is unknown until it is corrected and runs again.
    assert by["AC1"]["status"] == "unverified" and by["AC1"]["evidence"][0]["result"] == "suspect_test"
    assert out.blocking == ["AC1", "AC2"]
    assert any("suspected to be defective" in n for n in by["AC1"]["notes"])
    assert by["AC2"]["status"] == "failing", "a genuine failure stays the candidate's"
