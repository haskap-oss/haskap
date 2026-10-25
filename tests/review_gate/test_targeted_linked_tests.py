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
from harness.github import stages
from harness.record import events
from harness.runtime.git_ops import commit_all, create_worktree
from harness.ui import evidence_view
from tests.review_gate.test_criterion_evidence import _children_config
from tests.support import audit_fixture as af
from tests.support.github_world import FULL, TOKEN, approve_body, git, post, viewer_of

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


# Returns: the evidence report's rows by id.
def _rows(w) -> dict:
    return {c["id"]: c for c in evidence_view.of(w["run_dir"], where=w["where"])["criteria"]}


# Checks the recovery of evidence an older record missed: AC1-AC3 read reviewer-supported only with
# a Run verification offer; one request runs their linked tests on the candidate in the sandboxed
# child; one record per criterion is appended (linked_tests, the candidate's commit, no model
# request, the tests named by their covers: markers); the Review and Approve evidence then reads
# them verified by test, nothing needs acknowledgment and approval needs no acceptance; the
# candidate and the old completeness record are unchanged.
def test_run_verification_links_the_tests_that_name_each_criterion(ui, world, tmp_path):
    _children_config(ui, tmp_path)
    w, run_dir = world, world["run_dir"]
    audit_before = (run_dir / "audit.jsonl").read_bytes()
    before = _candidate(w)
    ev = evidence_view.of(run_dir, where=w["where"])
    assert [r["class"] for r in ev["criteria"]] == ["reviewer_supported"] * 3
    assert {r["class_label"] for r in ev["criteria"]} == {"Reviewer-supported only"}
    # The offer names the tests it would run (their covers: markers), one source for the page.
    linked = {"AC1": ["tests/test_wordtools.py::CountWordsCases::test_blank",
                      "tests/test_wordtools.py::CountWordsCases::test_runs_of_spaces"],
              "AC2": ["tests/test_wordtools.py::CountLinesCases::test_trailing_newline"],
              "AC3": ["tests/test_wordtools.py::TopWordsCases::test_ties_alphabetical"]}
    assert all(r["verification"] == {"available": True, "kind": "linked_tests", "label": "Run verification",
                                     "tests": linked[r["id"]]} for r in ev["criteria"]), ev["criteria"]
    acc = ev["acceptance"]
    assert acc["needs"] == ["AC1", "AC2", "AC3"] and acc["verification"]["available"] == acc["needs"]
    assert acc["headline"] == "3 criteria need verification"
    assert acc["line"] == "AC1, AC2, AC3 are not independently verified."
    assert acc["acknowledgment"] == ("I understand that 3 criteria have not been independently "
                                     "verified.")
    assert pub.gated_candidate(run_dir, w["where"]).incomplete == ["AC1", "AC2", "AC3"]

    status, out = post(ui, "/api/run/run-1/criterion-check", {"criteria": ["AC1", "AC2", "AC3"]})
    assert status == 200 and out["ok"], out
    assert [r["result"] for r in out["records"]] == ["passed"] * 3, out["records"]
    assert [c["class"] for c in out["criteria"]] == ["verified"] * 3, out["criteria"]
    assert out["needs_acknowledgment"] == [] and out["acceptance"]["acknowledgment"] is None
    recs = cc.recorded(run_dir)
    assert [r["criterion"] for r in recs] == ["AC1", "AC2", "AC3"]
    for r in recs:
        assert r["claims"] == [cc.LINKED] and r["commit"] == w["tip"] and r["model_requests"] == 0
        assert r["result"] == "passed" and (run_dir / r["junit"]).is_file()
        assert all(t["link"] == "marker" and t["result"] == "passed" for t in r["tests"])
    assert [t["test"] for t in recs[0]["tests"]] == [
        "tests/test_wordtools.py::CountWordsCases::test_blank",
        "tests/test_wordtools.py::CountWordsCases::test_runs_of_spaces"]
    rows = _rows(w)
    for cid in ("AC1", "AC2", "AC3"):
        assert rows[cid]["class"] == "verified" and rows[cid]["verified_how"] == "test", rows[cid]
        assert rows[cid]["state"] == "supported_by_execution"
        assert "names it (covers:)" in rows[cid]["reason"] and rows[cid]["missing"] == ""
        assert rows[cid]["verification"] is None
        # The reviewers' accounts are kept, as accounts.
        assert rows[cid]["reviewers"] == ["security reviewer", "architecture reviewer"]
    assert "run on request" in next(i["detail"] for i in rows["AC1"]["evidence"]
                                    if i["kind"] == "test")
    assert pub.gated_candidate(run_dir, w["where"]).incomplete == []
    assert _candidate(w) == before
    assert (run_dir / "audit.jsonl").read_bytes() == audit_before
    assert not list(run_dir.parent.glob("criterion-check-*"))


# Checks the refusals that record nothing: a criterion no test names or shares terms with
# (no_check), one only a static test links (its pass shows no behaviour), and a mixed request
# that runs the ones that link and lists the others as refused.
@pytest.mark.parametrize("world", ["unlinked"], indirect=True)
def test_nothing_linked_or_only_static_tests_is_refused(ui, world, tmp_path):
    _children_config(ui, tmp_path)
    # Offered only where a test that shows behaviour links.
    offered = {r["id"]: r["verification"] for r in _rows(world).values()}
    assert offered["AC1"]["kind"] == "linked_tests" and offered["AC4"] is None
    assert offered["AC5"] is None
    for cid, words in (("AC4", "no test in the change names AC4"),
                       ("AC5", "only tests that inspect files or names link to AC5")):
        status, out = post(ui, "/api/run/run-1/criterion-check", {"criterion": cid})
        assert status == 200 and out["ok"] is False and out["kind"] == "no_check", out
        assert words in out["error"], out
    assert cc.recorded(world["run_dir"]) == []
    status, out = post(ui, "/api/run/run-1/criterion-check", {"criteria": ["AC1", "AC4"]})
    assert status == 200 and out["ok"], out
    assert [r["criterion"] for r in out["records"]] == ["AC1"]
    assert [r["criterion"] for r in out["refused"]] == ["AC4"]
    assert [r["criterion"] for r in cc.recorded(world["run_dir"])] == ["AC1"]


# Checks that a failing linked test is a failure, never missing evidence: the criterion reads
# failed, is not offered for acceptance, and every approval of the candidate is refused.
@pytest.mark.parametrize("world", ["failing"], indirect=True)
def test_a_failing_linked_test_fails_the_criterion_and_blocks_approval(ui, world, tmp_path):
    assert WRONG != TESTS
    _children_config(ui, tmp_path)
    w = world
    status, out = post(ui, "/api/run/run-1/criterion-check", {"criteria": ["AC1", "AC2", "AC3"]})
    assert status == 200 and out["ok"], out
    assert {r["criterion"]: r["result"] for r in out["records"]} == {
        "AC1": "passed", "AC2": "failed", "AC3": "passed"}
    ac2 = _rows(w)["AC2"]
    assert ac2["class"] == "failed" and ac2["missing"] == "" and ac2["verification"] is None
    acc = evidence_view.of(w["run_dir"])["acceptance"]
    assert acc["needs"] == [] and acc["failed"] == 1 and acc["acknowledgment"] is None
    c = pub.gated_candidate(w["run_dir"], w["where"])
    assert pub.failed_criteria(c) == ["AC2"]
    with pytest.raises(pub.PublishRefused) as refused:
        stages.authorize(w["run_dir"], {**approve_body(ui, "run-1", w["tip"]),
                                        "accept_incomplete": "AC2"},
                         where=w["where"], git_base=w["git_base"], viewer=viewer_of(w["fake"]))
    assert refused.value.kind == "criterion_failed"


# Checks that Run verification is refused while an approval is recorded and not finished, and while
# a publication of the run runs (its publish lock held): nothing runs and nothing is recorded.
def test_verification_is_refused_while_an_approval_is_open_or_publishing(ui, world, tmp_path):
    from harness.github.record import hold_lock

    _children_config(ui, tmp_path)
    w = world
    with hold_lock("run-1", wait=5.0) as taken:
        assert taken
        status, out = post(ui, "/api/run/run-1/criterion-check", {"criterion": "AC1"})
        assert status == 200 and out["ok"] is False and out["kind"] == "busy", out
        assert "publication of this run is running" in out["error"]
        assert evidence_view.of(w["run_dir"])["acceptance"]["verification"]["busy"]
    stages.authorize(w["run_dir"], {**approve_body(ui, "run-1", w["tip"]),
                                    "accept_incomplete": "AC1,AC2,AC3"},
                     where=w["where"], git_base=w["git_base"], viewer=viewer_of(w["fake"]))
    status, out = post(ui, "/api/run/run-1/criterion-check", {"criteria": ["AC1", "AC2"]})
    assert status == 200 and out["ok"] is False and out["kind"] == "busy", out
    assert "approval of this run is recorded" in out["error"]
    assert cc.recorded(w["run_dir"]) == []


# Checks that an approval read before Run verification cannot be authorized: the preview accepted
# AC1-AC3 as not independently verified; after they are verified, the same request (its words
# and their digest echoed) is refused and records nothing, the old words with the new decision
# are refused, and a new preview no longer accepts anything.
def test_an_approval_read_before_verification_is_refused(ui, world, tmp_path):
    _children_config(ui, tmp_path)
    w, state = world, ui["state"]
    post(ui, "/api/github/connect", {"token": TOKEN})
    body = {**approve_body(ui, "run-1", w["tip"]), "accept_incomplete": "AC1,AC2,AC3"}
    _, seen = state.git_preview("run-1", body)
    assert seen["ok"], seen
    assert seen["sentence"].endswith("You accept AC1, AC2, AC3 as not independently verified.")
    assert seen["summary"]["accepts"] == ["AC1", "AC2", "AC3"]
    status, out = post(ui, "/api/run/run-1/criterion-check", {"criteria": ["AC1", "AC2", "AC3"]})
    assert status == 200 and out["ok"] and out["needs_acknowledgment"] == [], out
    echoed = {**body, "sentence": seen["sentence"], "sentence_sha256": seen["sentence_sha256"],
              "commit_time": seen["commit_time"]}
    _, again = state.git_authorize("run-1", echoed)
    assert again["started"] is False and again["kind"] == "approval_mismatch", again
    _, again = state.git_authorize("run-1", {**echoed, "accept_incomplete": ""})
    assert again["started"] is False and again["kind"] == "approval_mismatch", again
    assert [r for r in stages.read_publication("run-1") if r.get("event") == "authorized"] == []
    _, fresh = state.git_preview("run-1", {**body, "accept_incomplete": ""})
    assert fresh["ok"] and "You accept" not in fresh["sentence"], fresh
    assert fresh["summary"]["accepts"] == []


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


# Checks that the Approve tab's draft (the Git plan's) is the current one: a draft recorded
# before Run verification names AC1-AC3 as reviewer-supported only; after the verification the
# plan's draft is made again from the records without a model call (no draft is started), and
# its pull request text no longer says so. A plan read never creates a draft.
def test_the_plan_reads_the_draft_made_again_after_verification(ui, world, tmp_path):
    from harness.github import drafts
    from tests.support.github_world import get

    _children_config(ui, tmp_path)
    state = ui["state"]
    assert get(ui, "/api/run/run-1/git")["drafts"] is None
    assert drafts.peek("run-1", "candidate-a") is None
    run_dir, facts = state._draft_facts("run-1")
    before = drafts.get(run_dir, facts, drafter=None)
    assert "AC1, AC2, AC3 are supported only by a reviewer's account" in before["pr_body"]
    status, out = post(ui, "/api/run/run-1/criterion-check", {"criteria": ["AC1", "AC2", "AC3"]})
    assert status == 200 and out["ok"], out
    spawned = []
    state.spawn = lambda *a, **kw: spawned.append(a)
    plan = get(ui, "/api/run/run-1/git")
    d = plan["drafts"]
    assert d["status"] == "ready" and d["source"] == before["source"] and spawned == []
    assert "supported only by a reviewer's account" not in d["pr_body"], d["pr_body"]
    assert "AC1, AC2, AC3" in d["pr_body"].split("## Verification")[1].split("##")[0]
    assert d["facts_sha256"] != before["facts_sha256"]
