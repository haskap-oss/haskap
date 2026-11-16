# tests/review_gate/test_targeted_linked_tests.py
# Purpose: Checks Run verification for criteria no objective form fits: the targeted check runs the
#   tests linked to them (covers: markers, in unittest test cases not named Test*) on the immutable
#   candidate, appends a record and links the evidence, and refuses when nothing links, when only a
#   static test links, while a publication runs or an approval is open; a failing linked test fails
#   the criterion; an approval page read before the verification cannot authorize.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The candidate is a small synthetic repository (a word counting module and its unittest tests)
# in the GitHub stand-in world (tests/support/github_world.py: a bare repository, FakeGitHub). Its
# completeness record is written as an older run wrote it: the tests' classes were not read, so
# AC1-AC3 hold only the reviewers' accounts. The tests run through the real UI server in a
# sandboxed `harness criterion-check` child. The records are synthetic.

from __future__ import annotations

import json
import subprocess

import pytest

from harness.decide import criterion_checks as cc
from harness.github import publish as pub
from harness.record import events
from harness.runtime.git_ops import commit_all, create_worktree
from tests.support import audit_fixture as af
from tests.support.github_world import FULL, git

MODULE = '''\
import re


def count_words(text):
    return len(text.split())


def count_lines(text):
    return len(text.splitlines())


def top_words(text, n):
    if n <= 0:
        return []
    seen = {}
    for w in re.findall(r"[a-z']+", text.lower()):
        seen[w] = seen.get(w, 0) + 1
    return sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
'''
TESTS = '''\
import unittest

from wordtools import count_lines, count_words, top_words


class CountWordsCases(unittest.TestCase):
    # covers: AC1
    def test_runs_of_spaces(self):
        self.assertEqual(count_words("one  two\\tthree\\nfour"), 4)

    # covers: AC1
    def test_blank(self):
        self.assertEqual(count_words(" \\n "), 0)


class CountLinesCases(unittest.TestCase):
    # covers: AC2
    def test_trailing_newline(self):
        self.assertEqual(count_lines("a\\nb\\n"), 2)


class TopWordsCases(unittest.TestCase):
    # covers: AC3
    def test_ties_alphabetical(self):
        self.assertEqual(top_words("b a B a c", 2), [("a", 2), ("b", 2)])
'''
CRITERIA = ["count_words counts words separated by any whitespace.",
            "count_lines counts a final line ending as no extra line.",
            "top_words gives the most common words, ties in alphabetical order."]


# Returns: a completeness row a reviewer's account alone supports (as the older record holds it).
def _review_row(cid: str, text: str) -> dict:
    return {"id": cid, "text": text, "status": "review_only", "basis": "review", "verified_by": "",
            "kind": "behaviour", "aspects": [], "verify_by": "tests", "notes": [],
            "evidence": [{"kind": "review", "role": "security_reviewer", "result": "verified"},
                         {"kind": "review", "role": "architecture_reviewer",
                          "result": "verified"}]}


# Builds a finished run awaiting approval whose candidate adds wordtools.py, tests/__init__.py
#   and the test files `files` (path -> text), with a completeness record of `rows`.
# Returns: the world dict the ui fixture reads (tests/support/github_world.py's keys).
def _world(tmp_path, files: dict, rows: list[dict]) -> dict:
    from harness.github.clones import ensure_clone
    from tests.support.github_world import FakeGitHub, _ident
    from tests.support.probes import capture_diff

    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    _ident(seed)
    (seed / "README.md").write_text("# words\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "seed")
    git(seed, "push", "-q", "origin", "main")
    clone = ensure_clone(FULL, "main", token=None, root=tmp_path / "clones", git_base=f"file://{gh}")
    base_sha = git(clone, "rev-parse", "HEAD")
    copy = tmp_path / "copies" / "words"
    subprocess.run(["git", "clone", "-q", str(clone), str(copy)], check=True, capture_output=True)
    _ident(copy)
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch="harness/run-1/abc1234567", base_ref=base_sha)
    _ident(wt.path)
    (wt.path / "tests").mkdir()
    (wt.path / "wordtools.py").write_text(MODULE)
    (wt.path / "tests" / "__init__.py").write_text("")
    for rel, text in files.items():
        (wt.path / rel).write_text(text)
    diff = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="candidate")
    tip = git(copy, "rev-parse", wt.branch)
    tree = git(copy, "rev-parse", f"{tip}^{{tree}}")
    run_dir = tmp_path / "runs" / "run-1"
    scrubs = [events.ScrubVerified(ticket_id="T-1", round=1, candidate_id="candidate-a", role=r,
                                   files_scrubbed=0, tokens_checked=4, verified=True,
                                   paths_in_scope=1, paths_out_of_scope=0, commit=tip, tree=tree)
              for r in ("security_reviewer", "architecture_reviewer")]
    af.write(run_dir, af.run_start(objective="word counts"),
             events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=base_sha, reused=False),
             events.Plan(tickets=[{"id": "T-1", "problem": "count words", "definition_of_done": "d",
                                   "new_files": ["wordtools.py"]}], ticket_path=""),
             af.build(branch=wt.branch, diff_sha256=diff.sha256, files=list(diff.files)),
             af.verdict(branch=wt.branch, role="security_reviewer", reasoning="Correct.\nMore."),
             *scrubs,
             events.Completeness(ticket_id="T-1", round=1, branch=wt.branch,
                                 candidate_id="candidate-a", criteria_source="listed",
                                 criteria=rows, covered=0, total=len(rows),
                                 incomplete=[r["id"] for r in rows], complete=False,
                                 tests_ran=False,
                                 note="no test names an acceptance criterion or shares its terms"),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "tests", "passed": True, "detail": "suite passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(run_dir)
    return {"gh": gh, "bare": bare, "git_base": f"file://{gh}", "clone": clone, "copy": copy,
            "wt": wt, "run_dir": run_dir, "fake": FakeGitHub(bare), "tip": tip, "tree": tree,
            "base_sha": base_sha, "tmp": tmp_path,
            "where": pub.Locations(copy_roots=(tmp_path / "copies",),
                                   agent_writable=(tmp_path / "runs", tmp_path / "copies"))}


LAYOUT = ("import os\n\n\n# covers: AC5\ndef test_module_is_present():\n"
          "    assert os.path.exists('wordtools.py')\n")
# One linked test fails: AC2's.
WRONG = TESTS.replace('count_lines("a\\nb\\n"), 2', 'count_lines("a\\nb\\n"), 3')
# The candidates a test may ask for (indirect parametrization of world): test files and rows.
SHAPES = {
    "covered": ({"tests/test_wordtools.py": TESTS},
                [_review_row(f"AC{i + 1}", t) for i, t in enumerate(CRITERIA)]),
    "unlinked": ({"tests/test_wordtools.py": TESTS, "tests/test_layout.py": LAYOUT},
                 [_review_row("AC1", CRITERIA[0]),
                  _review_row("AC4", "The names in the module read clearly."),
                  _review_row("AC5", "The package layout is tidy.")]),
    "failing": ({"tests/test_wordtools.py": WRONG},
                [_review_row(f"AC{i + 1}", t) for i, t in enumerate(CRITERIA)]),
}


# Fixture (function scope), replacing the shared GitHub world for this module: by default AC1-AC3
# with covering tests in unittest test cases named *Cases, held as a reviewer's account only;
# request.param names another of SHAPES.
@pytest.fixture
def world(tmp_path, request):
    files, rows = SHAPES[getattr(request, "param", "covered")]
    return _world(tmp_path, files, rows)


# Returns: what must not change in the candidate: its branch head, its worktree's status and files.
def _candidate(w) -> dict:
    return {"tip": git(w["copy"], "rev-parse", w["wt"].branch),
            "status": git(w["wt"].path, "status", "--porcelain"),
            "files": sorted(str(p.relative_to(w["wt"].path)) for p in w["wt"].path.rglob("*")
                            if p.is_file() and ".git" not in p.parts)}


# Checks that the overlay never rewrites history: the recorded completeness event is the same
# before and after, a no_result linked check changes no state, and a later record of the same
# criterion is the one applied.
def test_the_overlay_applies_the_latest_linked_record_only(world):
    w, run_dir = world, world["run_dir"]
    lines = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    record = next(e for e in lines if e["event"] == "completeness")
    base = {"event": "criterion_check", "branch": record["branch"], "round": record["round"],
            "candidate_id": record["candidate_id"], "commit": w["tip"], "claims": [cc.LINKED],
            "evidence": {}, "model_requests": 0, "by": cc.BY}
    test = {"kind": "test", "test": "tests/test_wordtools.py::CountLinesCases::test_trailing_newline",
            "link": "marker", "origin": "candidate"}
    cc._append(run_dir, {**base, "ts": "t1", "criterion": "AC2", "result": "no_result",
                         "tests": [{**test, "result": "not_run"}]})
    met = cc.overlay(run_dir, record, commit=w["tip"])
    ac2 = next(c for c in met["criteria"] if c["id"] == "AC2")
    assert ac2["status"] == "review_only" and met["incomplete"] == ["AC1", "AC2", "AC3"]
    cc._append(run_dir, {**base, "ts": "t2", "criterion": "AC2", "result": "passed",
                         "tests": [{**test, "result": "passed"}]})
    met = cc.overlay(run_dir, record, commit=w["tip"])
    ac2 = next(c for c in met["criteria"] if c["id"] == "AC2")
    assert ac2["status"] == "covered" and ac2["basis"] == "test" and ac2["state"] == \
        "supported_by_execution"
    assert [e["result"] for e in ac2["evidence"] if e["kind"] == "test"] == ["passed"]
    assert met["incomplete"] == ["AC1", "AC3"]
    # Another commit's record applies to nothing.
    assert cc.overlay(run_dir, record, commit="f" * 40) is record
    assert next(e for e in (json.loads(x) for x in (run_dir / "audit.jsonl").read_text()
                            .splitlines()) if e["event"] == "completeness") == record


