# tests/github/test_test_evidence_drafts.py
# Purpose: Checks that a pull request's Verification is written from the recorded provenance
#   of the checks Haskap executed on the candidate, says a missing command as such, keeps
#   reviews apart, and that a change of that evidence makes a draft stale without replacing
#   the person's text.
# Used by: pytest (scripts/run_tests.py collects it).
# The facts are made by drafts.facts_of from a candidate record and the provenance records
# check_provenance builds (as harness.record.checks writes them); drafts are read and written
# through the real drafts.json writer under the test's isolated data folder. No model is
# called: a run with no saved team gets the records' own text.

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.github import drafts
from harness.record import check_provenance as cp

COMMIT, TREE = "a" * 40, "b" * 40
SUITE = "python -m pytest -q"


# Returns: a gated candidate record (the fields drafts.facts_of reads) of run run_id.
def _cand(run_id: str, **kw) -> SimpleNamespace:
    base = {"run_id": run_id, "candidate_id": "candidate-a", "commit": COMMIT, "tree": TREE,
            "branch": "harness/run/abc", "base_sha": "c" * 40, "diff_sha256": "d" * 64,
            "title": "Add slugify utility", "problem": "Add slugify(text) to src/strutil.py.",
            "definition_of_done": "", "incomplete": [], "criteria": [],
            "findings": [{"check": "required_check:tests", "passed": True,
                          "detail": "tests: passed"}],
            "verdicts": [{"role": "security_reviewer", "verdict": "pass"},
                         {"role": "architecture_reviewer", "verdict": "pass"}]}
    return SimpleNamespace(**{**base, **kw})


DIFF = {"files": [{"path": "src/strutil.py", "added": "4", "removed": "0"}],
        "patch": "diff --git a/src/strutil.py b/src/strutil.py\n", "tip": COMMIT}


# Returns: a provenance record of an executed check on commit (check_provenance.build).
def _ran(check="tests", command=SUITE, state="passed", counts=None, commit=COMMIT, **kw) -> dict:
    return cp.build(check=check, state=state, started_at="2026-10-19T10:00:00+00:00",
                    ended_at="2026-10-19T10:00:05+00:00", command=command, cwd=".",
                    candidate={"id": "candidate-a", "commit": commit, "tree": TREE},
                    exit_code=0 if state == "passed" else 1,
                    counts={"passed": 10, "failed": 0} if counts is None else counts,
                    counts_from="pytest_summary", **kw)


# Returns: the Verification section's lines of the records' own text for facts.
def _verification(facts: dict) -> list[str]:
    body = drafts.fallback(facts)["pr_body"]
    part = body.split("## Verification\n\n", 1)[1].split("\n\n## ", 1)[0]
    return [x.removeprefix("- ") for x in part.splitlines() if x.strip()]


# 13 (PR from evidence): the suite's recorded command and counts are the Verification line;
# the reviews are one line of their own, said as reviews, not as executed checks; nothing
# names the tool that made it.
def test_verification_names_the_recorded_command_and_counts():
    f = drafts.facts_of(_cand("run-v"), DIFF, executed=[_ran()])
    lines = _verification(f)
    assert lines[0] == f"`{SUITE}`: 10 passed.", lines
    assert drafts.NO_COMMAND not in lines
    reviews = [x for x in lines if x.startswith("Reviews")]
    assert reviews == [("Reviews (judgements, not executed checks): security review passed; "
                        "design review passed.")], lines
    assert all("haskap" not in x.lower() for x in lines)


# 13 and 2.5 (several runs; never "passed" for a failure or a skip): each executed run is its
# own line with what it recorded; a failed run says failed with its counts, a run that ran
# nothing says so, an interrupted one says so, and a pass on a second run says that.
def test_failed_skipped_and_interrupted_runs_are_never_said_as_passed():
    runs = [_ran(state="failed", counts={"passed": 9, "failed": 1}),
            _ran(check="acceptance_tests", command="python -m pytest -q -rA tests/test_ac.py",
                 state="skipped", counts={}),
            _ran(command="npm test", state="interrupted", counts={}),
            _ran(command="make check", counts={"passed": 3, "skipped": 2}, attempts=2)]
    lines = _verification(drafts.facts_of(_cand("run-f"), DIFF, executed=runs))
    assert lines[:4] == [
        f"`{SUITE}`: failed (9 passed, 1 failed).",
        "`python -m pytest -q -rA tests/test_ac.py`: no tests ran.",
        "`npm test`: interrupted before it finished.",
        "`make check`: 3 passed, 2 skipped, on a second run after a failure."], lines
    assert not any(x.endswith("all passed.") for x in lines)


# 14 (PR without command) and 12 (historical records): tests that passed on a record without
# provenance are said without a command; no command is ever named that was not recorded.
def test_a_pass_without_a_recorded_command_says_so():
    f = drafts.facts_of(_cand("run-n"), DIFF, executed=[])
    lines = _verification(f)
    assert lines[0] == "Automated checks passed. The exact test command was not recorded."
    assert "`" not in lines[0] and not any(SUITE in x for x in lines)


# 2.3 (binding): a run recorded on another commit (another candidate, an earlier revision) is
# never named for this one; its pass is not this candidate's.
def test_another_commits_run_is_not_this_candidates():
    f = drafts.facts_of(_cand("run-o"), DIFF, executed=[_ran(commit="e" * 40)])
    assert f["executed"] == []
    assert _verification(f)[0] == drafts.NO_COMMAND


# A taken-up result (a resume of the same commit) is named with where it came from.
def test_a_taken_up_result_says_it_is_an_earlier_runs():
    was = cp.taken_up({"provenance": _ran()}, run_id="run-a")
    lines = _verification(drafts.facts_of(_cand("run-t"), DIFF, executed=[was]))
    assert lines[0] == f"`{SUITE}`: 10 passed (recorded by an earlier run of the same commit)."


# 16 (user-edited PR) and 17 (candidate or evidence change): a new execution record changes
# the facts; an unedited draft is made again from them, an edited one keeps the person's text
# and is marked stale, and an approved one loses its approval so it is approved again; an
# approval given after that stands.
def test_new_evidence_makes_a_draft_stale_and_never_replaces_the_persons_text(tmp_path):
    run_dir = tmp_path / "run-e"
    run_dir.mkdir()
    before = drafts.facts_of(_cand("run-e"), DIFF, executed=[])
    after = drafts.facts_of(_cand("run-e"), DIFF, executed=[_ran()])
    assert before["sha256"] != after["sha256"]
    d = drafts.get(run_dir, before)
    assert drafts.NO_COMMAND in d["pr_body"]
    d = drafts.get(run_dir, after)
    assert f"`{SUITE}`: 10 passed." in d["pr_body"] and not d.get("stale")

    mine = {"commit_message": "feat: add slugify", "pr_title": "Slugify",
            "pr_body": "## Summary\n\nMy words."}
    saved = drafts.save("run-e", "candidate-a", **mine)
    approved = drafts.approve("run-e", "candidate-a", saved["text_sha256"])
    assert approved["approved_text_sha256"] == saved["text_sha256"]
    newer = drafts.facts_of(_cand("run-e"), DIFF, executed=[
        _ran(state="failed", counts={"passed": 9, "failed": 1})])
    d = drafts.get(run_dir, newer)
    assert {k: d[k] for k in mine} == mine
    assert d["stale"] is True and d["approved_text_sha256"] is None
    assert d["approval_withdrawn"]["text_sha256"] == saved["text_sha256"]
    with pytest.raises(drafts.DraftLocked):
        drafts.regenerate(run_dir, newer)
    again = drafts.approve("run-e", "candidate-a", d["text_sha256"])
    assert drafts.get(run_dir, newer)["approved_text_sha256"] == again["approved_text_sha256"]


# POLICY: a draft recorded from facts made otherwise (an earlier text format among them) is
# not converted: unedited, it is made again from the current records through the normal path.
def test_a_draft_from_other_facts_is_made_again_not_converted(tmp_path):
    run_dir = tmp_path / "run-x"
    run_dir.mkdir()
    f = drafts.facts_of(_cand("run-x"), DIFF, executed=[_ran()])
    drafts.get(run_dir, f)
    with drafts._locked("run-x") as d:
        doc = drafts._read("run-x")
        doc["drafts"]["candidate-a"].update(facts_sha256="0" * 64, text_format=1,
                                            pr_body="## Verification\n\n- Tests: passed.")
        drafts._write(d, doc)
    got = drafts.get(run_dir, f)
    assert got["facts_sha256"] == f["sha256"] and "text_format" not in got
    assert f"`{SUITE}`: 10 passed." in got["pr_body"] and "Tests: passed" not in got["pr_body"]
