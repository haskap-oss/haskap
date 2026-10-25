# tests/review_gate/test_test_first.py
# Purpose: Checks test-first coverage read by fixed rules (harness.decide.test_first):
#   which tests show behaviour and which only look for files or names or skip, which
#   untestable entries are accepted, how completeness counts existence checks, and
#   that the test engineer's stage sends shallow tests back once and gives the builder
#   the interface contract the tests use. No model judges any of it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# RUN is a recorded shallow test-first stage for an invented toy task
# (tests/fixtures/test_first_shallow.json): tests that only check existence, and
# criteria listed as untestable because the code does not exist yet.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import AcceptanceTestsOut
from harness.decide import completeness as cp
from harness.decide import test_first as tf
from harness.models import Diff, Exposure, ReviewVerdict, Role, Ticket, Verdict
from harness.specialists.engine import Hooks
from harness.specialists.runners import AcceptanceTests

RUN = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "test_first_shallow.json").read_text())


# Returns the fixture's ticket as a namespace; `kw` adds fields.
def _ticket(**kw):
    t = RUN["ticket"]
    return SimpleNamespace(id="T-1", problem=t["problem"], definition_of_done=t["definition_of_done"],
                           acceptance_criteria=t["acceptance_criteria"], new_files=t["new_files"],
                           new_symbols=t["new_symbols"], **kw)


# --------------------------------------------------------------- a shallow stage

# Checks that the fixture's five tests are all static, its criteria are existence-only
# or not implemented yet, a contract is required, nine problems are named, and its
# untestable reasons are refused whatever cause is claimed.
def test_shallow_tests_are_existence_checks_and_its_untestable_items_are_not_implemented_yet():
    kinds = tf.test_kinds(RUN["files"])
    assert len(kinds) == 5
    assert {k["kind"] for k in kinds.values()} == {"static"}, kinds
    review = tf.assess(_ticket(), RUN["files"], RUN["answer"])
    status = {c["id"]: c["status"] for c in review["criteria"]}
    # AC1 and AC7 have a file check and an untestable entry "not defined yet".
    assert {i for i, s in status.items() if s == tf.NOT_YET} == {"AC1", "AC3", "AC5", "AC6", "AC7"}
    assert {i for i, s in status.items() if s == "existence_only"} == {"AC2", "AC4", "AC8"}
    assert not [s for s in status.values() if s in ("behaviour", "other_method")]
    assert review["contract_required"] is True
    assert review["problems"][0].startswith("the task creates code that does not exist yet")
    assert len(review["problems"]) == 9
    # Both of its reasons are refused, whichever cause would be claimed for them.
    for u in RUN["answer"]["untestable"]:
        for cause in ("external_dependency", "human_judgement"):
            assert tf.untestable_refusal({**u, "cause": cause, "verification": "a review"}) \
                .startswith("not implemented yet")


# --------------------------------------------------------------- reading tests

BEHAVIOUR = '''
import json
import subprocess
import sys

import pytest


def _run(*args):
    return subprocess.run([sys.executable, "-m", "wordcount", *args], capture_output=True, text=True)


def test_counts_through_the_function():
    # covers: AC1
    from wordcount.core import tally
    assert tally("A b a") == {"a": 2, "b": 1}


def test_the_command_prints_the_most_frequent_first(tmp_path):
    # covers: AC2
    f = tmp_path / "t.txt"
    f.write_text("b a a")
    assert _run(str(f)).stdout.splitlines()[0] == "a 2"


def test_the_service_answers(client):
    # covers: AC3
    assert json.loads(client.get("/count?text=a").body) == {"a": 1}


class TestEdges:
    def setup_method(self):
        from wordcount.core import tally
        self.tally = tally

    def test_empty_text_has_no_words(self):
        # covers: AC4
        assert self.tally("") == {}
'''

CONFTEST = '''
import pytest


@pytest.fixture
def client():
    from wordcount.web import make_client
    return make_client()
'''

PRESENCE = '''
import importlib.util
import os
from pathlib import Path

import pytest



def test_package_exists():
    # covers: AC1
    assert importlib.util.find_spec("wordcount") is not None


def test_cli_module_present():
    # covers: AC2
    assert Path("wordcount/__main__.py").is_file()
    assert "argparse" in Path("wordcount/__main__.py").read_text()


def test_skips_while_missing():
    # covers: AC3
    core = pytest.importorskip("wordcount.core")
    assert core.tally("a") == {"a": 1}


@pytest.mark.xfail(reason="not implemented yet")
def test_expected_to_fail():
    # covers: AC4
    from wordcount.core import tally
    assert tally("") == {}


def test_hasattr_only():
    # covers: AC4
    import wordcount
    assert hasattr(wordcount, "tally") and os.path.exists("README.md")
'''


# Checks test_kinds: tests that run the code (directly, through a helper, a conftest
# fixture or setup_method) are behaviour; presence checks are static; importorskip and
# xfail tests skip.
def test_tests_that_run_the_code_are_behaviour_and_those_that_look_or_skip_are_not():
    got = tf.test_kinds({"tests/test_b.py": BEHAVIOUR, "tests/conftest.py": CONFTEST,
                         "tests/test_p.py": PRESENCE})
    kind = {t.split("::", 1)[1]: ("skips" if k["skips"] else k["kind"]) for t, k in got.items()}
    assert kind == {
        "test_counts_through_the_function": "behaviour",
        "test_the_command_prints_the_most_frequent_first": "behaviour",     # through its helper
        "test_the_service_answers": "behaviour",                            # through a conftest fixture
        "TestEdges::test_empty_text_has_no_words": "behaviour",             # set up by setup_method
        "test_package_exists": "static", "test_cli_module_present": "static",
        "test_skips_while_missing": "skips", "test_expected_to_fail": "skips",
        "test_hasattr_only": "static"}


UNITTEST = """
import os
import unittest

from textstats import word_count


class WordCountTests(unittest.TestCase):
    def test_counts_words(self):
        self.assertEqual(word_count("a b c"), 3)

    def test_module_file_exists(self):
        self.assertTrue(os.path.exists("textstats.py"))
        self.assertIn("word_count", open("textstats.py").read())
"""


# Checks that unittest's assert methods count as assert statements: a TestCase test that
# only looks at files is static, one that runs the code is behaviour, whatever the class name.
def test_unittest_assert_methods_are_asserts_not_behaviour():
    got = tf.test_kinds({"tests/test_textstats.py": UNITTEST})
    kind = {t.split("::", 1)[1]: k["kind"] for t, k in got.items()}
    assert kind == {"WordCountTests::test_counts_words": "behaviour",
                    "WordCountTests::test_module_file_exists": "static"}


# --------------------------------------------------------------- untestable items

# Checks that an untestable entry is accepted only with a cause of human judgement or
# an external dependency and a stated verification, and refused when its reason says
# the code is not written yet.
@pytest.mark.parametrize(("item", "accepted"), [
    ({"item": "AC4 the layout looks balanced", "reason": "a matter of taste",
      "cause": "human_judgement", "verification": "a reviewer reads the screenshot"}, True),
    ({"item": "AC5 sends the report by email", "reason": "needs a real mail account",
      "cause": "external_dependency", "verification": "the person, after delivery"}, True),
    ({"item": "AC5 sends the report by email", "reason": "needs a real mail account",
      "cause": "external_dependency", "verification": ""}, False),
    ({"item": "AC2", "reason": "it needs a server", "cause": "not_implemented_yet",
      "verification": "review"}, False),
    ({"item": "AC2", "reason": "The command is not implemented yet.",
      "cause": "external_dependency", "verification": "review"}, False),
    ({"item": "AC2", "reason": "There is no CLI entry point yet to call.",
      "cause": "human_judgement", "verification": "review"}, False),
    ({"item": "AC2", "reason": "Builders should add these once the interface exists.",
      "cause": "human_judgement", "verification": "review"}, False),
])
def test_only_genuinely_unavailable_verification_is_accepted_as_untestable(item, accepted):
    assert (tf.untestable_refusal(item) == "") is accepted, tf.untestable_refusal(item)


# Checks that assess() reads a behaviour test, an accepted other method and an unnamed
# criterion, names the problem, and summarizes the coverage.
def test_a_criterion_verified_another_way_is_covered_and_one_never_named_is_not():
    ticket = SimpleNamespace(acceptance_criteria=["`tally(text)` counts each word",
                                                  "The page layout looks balanced on a phone",
                                                  "Words are counted case-insensitively"],
                             definition_of_done="d", new_files=["wordcount/core.py"],
                             new_symbols=["tally"])
    files = {"tests/test_b.py": "def test_ac1():\n    from wordcount.core import tally\n"
                                "    assert tally('a a') == {'a': 2}\n"}
    answer = {"tests": [{"test_id": "tests/test_b.py::test_ac1", "behaviour": "tally('a a') is {'a': 2}"}],
              "untestable": [{"item": "AC2", "reason": "a matter of judgement", "cause": "human_judgement",
                              "verification": "visual inspection of the screenshots"}],
              "contract": [{"surface": "python", "name": "wordcount.core.tally", "behaviour": "counts"}]}
    review = tf.assess(ticket, files, answer)
    rows = {c["id"]: c for c in review["criteria"]}
    assert rows["AC1"]["status"] == "behaviour" and rows["AC1"]["behaviour"] == ["tally('a a') is {'a': 2}"]
    assert rows["AC2"]["status"] == "other_method" and "visual" in rows["AC2"]["method"]
    assert rows["AC3"]["status"] == "uncovered"
    assert review["problems"] == ["AC3 has no test that names it; name it in a test (`# covers: AC3`)"]
    assert tf.summary(review["criteria"]) == ("behaviour tested for 1 of 3 criteria, 1 verified another "
                                              "way; not tested by behaviour: AC3")


# --------------------------------------------------------------- completeness

# Runs `git -C cwd args...`. Returns: stdout. Errors: CalledProcessError on failure.
def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True,
                          text=True).stdout


# Checks that completeness counts a behaviour test as covered, a passing existence
# check as uncovered with a note, a reviewer's account as review only, a failing
# existence check as failing, and an untestable "not yet" entry as not accepted.
def test_completeness_does_not_count_a_passing_existence_check_as_delivering_a_criterion(tmp_path):
    cand = tmp_path / "cand"
    (cand / "wordcount").mkdir(parents=True)
    (cand / "wordcount" / "__init__.py").write_text("")
    (cand / "wordcount" / "core.py").write_text(
        "def tally(text):\n    out = {}\n    for w in text.lower().split():\n"
        "        out[w] = out.get(w, 0) + 1\n    return out\n")
    (cand / "README.md").write_text("Counts words.\n")
    acceptance = {"tests/test_acceptance.py": (
        "from pathlib import Path\n\n\n"
        "def test_counts():\n    # covers: AC1\n    from wordcount.core import tally\n"
        "    assert tally('A b a') == {'a': 2, 'b': 1}\n\n\n"
        "def test_module_there():\n    # covers: AC2\n    assert Path('wordcount/core.py').is_file()\n\n\n"
        "def test_readme_there():\n    # covers: AC3\n    assert 'words' in Path('README.md').read_text()\n\n\n"
        "def test_missing_file():\n    # covers: AC4\n    assert Path('wordcount/__main__.py').is_file()\n")}
    build = SimpleNamespace(worktree_path=str(cand), candidate_id="candidate-a",
                            gate_diff=Diff(patch="p", files=("wordcount/core.py",), lines_changed=1))
    review = ReviewVerdict(role=Role.ARCHITECTURE_REVIEWER, verdict=Verdict.PASS,
                           reasoning="I read README.md and wordcount/core.py; the README says words "
                                     "are counted and the module counts them.",
                           checked=("README.md", "wordcount/core.py"), criteria_verified=("AC3",),
                           exposure=Exposure(tool_calls=2, files_viewed=("README.md", "wordcount/core.py")),
                           model="m", family="x", presented_sha256="0" * 64)
    reviewed = SimpleNamespace(verdicts=[review])
    specialists = SimpleNamespace(tests=AcceptanceTests(files=acceptance, tests=[], untestable=[
        {"item": "AC5", "reason": "The CLI does not exist yet.", "cause": "external_dependency",
         "verification": "review"}], base_results={}, commit="c"), results={})
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d", acceptance_criteria=(
        "Counting 'A b a' gives a: 2 and b: 1", "The counting module is importable",
        "The README says what is counted", "Running the module prints the counts",
        "The command reads standard input"))
    out = cp.evaluate_run(ticket=ticket, build=build, outcome=reviewed, specialists=specialists,
                          run_dir=tmp_path / "run", round_no=1)
    by = {c["id"]: c for c in out.criteria}
    assert {i: c["status"] for i, c in by.items()} == {
        "AC1": "covered", "AC2": "uncovered", "AC3": "review_only", "AC4": "failing",
        "AC5": "uncovered"}
    assert by["AC1"]["basis"] == "test"
    # Its existence check passed, and is kept as evidence, but delivers nothing.
    [ev] = by["AC2"]["evidence"]
    assert ev["result"] == "passed" and ev["static"] is True
    assert any("do not show its behaviour" in n for n in by["AC2"]["notes"])
    assert by["AC3"]["basis"] == "review"            # a reviewer read it: their account, not met
    assert by["AC4"]["evidence"][0]["result"] == "failed"   # a failing look still fails
    assert any(n.startswith("Listed as untestable, not accepted: not implemented yet")
               for n in by["AC5"]["notes"])


# --------------------------------------------------------------- the stage

# Creates a repository with one base commit. Returns: its path.
def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "base")
    return repo


SHALLOW = ("from pathlib import Path\n\n\ndef test_ac1_there():\n"
           "    assert Path('wordcount/core.py').is_file()\n")
REAL = ("def test_ac1_counts():\n    from wordcount.core import tally\n"
        "    assert tally('A b a') == {'a': 2, 'b': 1}\n\n\n"
        "def test_ac2_empty():\n    from wordcount.core import tally\n    assert tally('') == {}\n")


# Builds engine Hooks without __init__ for the test engineer's stage, with a stand-in
# model that writes the next test file and gives the next answer of `answers`.
# Inputs: shares sets whether tests are shared with builders.
# Returns: (hooks, recorded audit events, messages sent to the test engineer).
def _hooks(tmp_path, repo, answers, shares=True):
    recorded, seen = [], []

    # Stand-in test engineer call: records the message, writes the next tests,
    # returns the next answer.
    async def traced(**kw):
        seen.append(kw["message"])
        text, answer = answers[min(len(seen), len(answers)) - 1]
        (Path(kw["workspace"]) / "tests").mkdir(exist_ok=True)
        (Path(kw["workspace"]) / "tests" / "test_acceptance.py").write_text(text)
        return AcceptanceTestsOut.model_validate(answer), None

    # Commits everything in the worktree with `message`. Returns: the new commit sha.
    def commit_all(*, worktree, message):
        _git(worktree.path, "add", "-A")
        _git(worktree.path, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", message)
        return _git(worktree.path, "rev-parse", "HEAD").strip()

    h = Hooks.__new__(Hooks)
    h.team = SimpleNamespace(get=lambda r: SimpleNamespace(model=None) if r == "test_engineer" else None,
                             specialists=[SimpleNamespace(role="test_engineer",
                                                          profile=SimpleNamespace(id="test-engineer"))],
                             shares=lambda s, t: shares, app={})
    h.tests = None
    h.repo, h.traced, h.config, h.config_path = repo, traced, None, None
    h.worktree_root = tmp_path / "wt"
    h.create_worktree = lambda **kw: SimpleNamespace(path=str(repo), base_ref="HEAD", branch="main")
    h.commit_all, h.audit = commit_all, SimpleNamespace(record=recorded.append)
    h._take_up_partial = lambda wt, role: False
    return h, recorded, seen


NEW_APP = SimpleNamespace(id="T-1", problem="A word counter.", definition_of_done="d",
                          acceptance_criteria=["Counting 'A b a' gives a: 2 and b: 1",
                                               "An empty text has no words"],
                          new_files=["wordcount/__init__.py", "wordcount/core.py"], new_symbols=["wordcount"])
CONTRACT = [{"surface": "python", "name": "wordcount.core.tally", "signature": "tally(text: str) -> dict[str, int]",
             "behaviour": "counts each word, case-insensitively", "criteria": ["AC1", "AC2"]}]


# Checks that shallow tests are sent back once with the problems by criterion and that
# record precedes the turn; the corrected tests cover by behaviour, fail on the base
# as expected, and their contract and decisions reach the builder even when tests are
# not shared.
def test_shallow_tests_are_sent_back_once_and_the_corrected_contract_reaches_the_builder(tmp_path):
    repo = _repo(tmp_path)
    shallow = {"tests": [{"test_id": "tests/test_acceptance.py::test_ac1_there", "file": "x",
                          "covers": "AC1", "expectation": "the module exists"}],
               "untestable": [{"item": "AC2", "reason": "There is no application code yet.",
                               "cause": "external_dependency", "verification": "review"}]}
    good = {"tests": [{"test_id": "tests/test_acceptance.py::test_ac1_counts", "file": "x", "covers": "AC1",
                       "expectation": "counts", "behaviour": "tally('A b a') == {'a': 2, 'b': 1}"},
                      {"test_id": "tests/test_acceptance.py::test_ac2_empty", "file": "x", "covers": "AC2",
                       "expectation": "empty", "behaviour": "tally('') == {}"}],
            "contract": CONTRACT,
            "decisions": [{"criterion": "AC1", "question": "Case?", "decision": "lower-case every word"}]}
    h, recorded, seen = _hooks(tmp_path, repo, [(SHALLOW, shallow), (REAL, good)])
    asyncio.run(h.before_rounds(NEW_APP))
    assert len(seen) == 2, "one correction turn"
    assert "fixed rules" in seen[0] and "`contract`" in seen[0]
    # Told exactly what was wrong, by criterion.
    told = seen[1].split("THESE PROBLEMS REMAIN:", 1)[1]
    assert "no interface contract was given" in told
    assert "AC1 is covered only by tests that only check that files or names exist" in told
    assert "AC2 was listed as untestable because the code does not exist yet" in told
    # Why it was sent back is on the record, by criterion, before the turn it was sent back for.
    [back, ev] = recorded
    assert back.EVENT == "acceptance_tests_sent_back" and back.attempt == 1
    assert {c["id"]: c["status"] for c in back.criteria} == {"AC1": "existence_only", "AC2": tf.NOT_YET}
    assert all(c["problems"] and c["problems"][0].startswith(c["id"] + " ") for c in back.criteria)
    assert any("no interface contract was given" in g for g in back.general)
    assert back.problems == told.strip().split("Correct the test files")[0].strip("- \n").split("\n- ")
    assert ev.revised is True and ev.problems == [] and ev.rejected == ""
    assert {c["id"]: c["status"] for c in ev.coverage} == {"AC1": "behaviour", "AC2": "behaviour"}
    assert ev.contract[0]["name"] == "wordcount.core.tally" and ev.decisions[0]["criterion"] == "AC1"
    # The tests fail on the base because the code is not written yet: expected.
    assert set(ev.base_results.values()) == {"failed"}, ev.base_results
    brief = h.builder_brief()
    assert "INTERFACE CONTRACT" in brief and "wordcount.core.tally -- tally(text: str)" in brief
    assert "lower-case every word" in brief
    assert brief.count("fails on the base: not implemented yet") == 2
    # The contract is the task's now: given to the builder even when the tests are not shared.
    h.team.shares = lambda s, t: False
    unshared = h.builder_brief()
    assert "wordcount.core.tally" in unshared and "ACCEPTANCE TESTS" not in unshared


# Checks that tests still shallow after the one correction are recorded with their
# problems and flagged to the builder by criterion.
def test_tests_still_shallow_after_the_correction_are_recorded_and_flagged_to_the_builder(tmp_path):
    repo = _repo(tmp_path)
    shallow = {"tests": [{"test_id": "tests/test_acceptance.py::test_ac1_there", "file": "x",
                          "covers": "AC1", "expectation": "the module exists"}],
               "untestable": [{"item": "AC2", "reason": "the app does not exist yet",
                               "cause": "not_implemented_yet", "verification": ""}]}
    h, recorded, seen = _hooks(tmp_path, repo, [(SHALLOW, shallow)])
    asyncio.run(h.before_rounds(NEW_APP))
    assert len(seen) == 2, "corrected once, never more"
    [back, ev] = recorded
    assert back.EVENT == "acceptance_tests_sent_back" and len(back.problems) == 3
    assert ev.revised is True and ev.rejected == "" and ev.files == ["tests/test_acceptance.py"]
    assert {c["id"]: c["status"] for c in ev.coverage} == {"AC1": "existence_only", "AC2": tf.NOT_YET}
    assert len(ev.problems) == 3 and "no interface contract" in ev.problems[0]
    brief = h.builder_brief()
    flagged = brief.split("CRITERIA THESE TESTS DO NOT CHECK BY BEHAVIOUR", 1)[1]
    assert "- AC1:" in flagged and "- AC2: listed as untestable: not implemented yet" in flagged


# Checks that work with behaviour tests and a contract is recorded once and not sent
# back.
def test_work_that_needs_no_correction_is_not_sent_back(tmp_path):
    repo = _repo(tmp_path)
    good = {"tests": [], "contract": CONTRACT}
    h, recorded, seen = _hooks(tmp_path, repo, [(REAL, good)])
    asyncio.run(h.before_rounds(NEW_APP))
    assert len(seen) == 1
    assert [e.EVENT for e in recorded] == ["acceptance_tests"], "nothing sent back, nothing said"
    assert recorded[0].revised is False and recorded[0].problems == []


# Checks that on a resume a test engineer's answer replayed from the run being resumed, whose
# tests the fixed rules find shallow, gets the one correction turn like any answer: sent back
# once, on the record, and recorded as revised.
def test_a_replayed_answer_with_shallow_tests_is_sent_back_once(tmp_path):
    repo = _repo(tmp_path)
    shallow = {"tests": [{"test_id": "tests/test_acceptance.py::test_ac1_there", "file": "x",
                          "covers": "AC1", "expectation": "the module exists"}]}
    good = {"tests": [{"test_id": "tests/test_acceptance.py::test_ac1_counts", "file": "x", "covers": "AC1",
                       "expectation": "counts", "behaviour": "tally('A b a') == {'a': 2, 'b': 1}"},
                      {"test_id": "tests/test_acceptance.py::test_ac2_empty", "file": "x", "covers": "AC2",
                       "expectation": "empty", "behaviour": "tally('') == {}"}],
            "contract": CONTRACT}
    h, recorded, seen = _hooks(tmp_path, repo, [(SHALLOW, shallow), (REAL, good)])
    stand_in = h.traced

    # The first call's answer is replayed from the run being resumed (as resume_lineage marks it).
    async def traced(**kw):
        if not seen:
            kw["replayed_sink"].append(True)
        return await stand_in(**kw)
    h.traced = traced
    origin = tmp_path / "runs" / "run-origin"
    origin.mkdir(parents=True)
    (origin / "audit.jsonl").write_text("")
    h.origin_dir = origin
    h._take_up_finished = lambda wt, ticket: None
    asyncio.run(h.before_rounds(NEW_APP))
    assert len(seen) == 2, "the replayed answer gets its correction turn"
    assert [e.EVENT for e in recorded] == ["acceptance_tests_sent_back", "acceptance_tests"]
    assert recorded[-1].revised is True and recorded[-1].problems == []


# Checks that results are read correctly from a tree holding pytest bytecode from an
# earlier run of the same tests.
def test_a_tree_whose_tests_already_ran_still_has_its_results_read(tmp_path):
    import sys

    tree = tmp_path / "check"
    (tree / "tests").mkdir(parents=True)
    (tree / "tests" / "test_x.py").write_text("def test_ac1_counts():\n    assert 1 + 1 == 2\n")
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_x.py"],
                   cwd=tree, check=True, capture_output=True)
    assert list((tree / "tests" / "__pycache__").glob("*-pytest-*.pyc")), "the earlier run's bytecode"
    report, note = cp.run_marked_tests(tree, overlay={}, files=["tests/test_x.py"], keep=tmp_path / "keep")
    assert note == ""
    assert cp.results_from(report, ["tests/test_x.py::test_ac1_counts"]) == {
        "tests/test_x.py::test_ac1_counts": "passed"}
