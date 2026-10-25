# tests/planning/test_requirement_changes.py
# Purpose: Checks requirement changes (harness.decide.requirement_changes): declared in the
#   ticket, approved per test id by the person starting the run, bound to the ticket's sha256,
#   and narrow at the gate.
# Used by: pytest (scripts/run_tests.py collects it).
# Covers declaring and approving, how the reviewers' analyses and the gate treat an approved
# change, what an approved removal means for the efficacy check (deletion-only established on
# real git repositories), the run's command line and resume, and the UI's start request.

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import pytest

from harness import models
from harness.decide import ticket_doc
from harness.decide.gate import inconsistent_passes, resolve_consensus
from harness.decide.requirement_changes import approve, ticket_sha256
from harness.models import (
    ChangedTest,
    RequirementChange,
    ReviewVerdict,
    Verdict,
)
from harness.pipeline import TESTS_ONLY, efficacy_check_result, exemption_reason
from harness.record.run_build import FEATURES
from harness.review.blind import review_branch
from tests.execution import test_run_frame
from tests.support.reviews import substantive

ROUNDING = RequirementChange(test_id="tests/test_x.py::test_rounding", old="floors",
                             new="must round up")
frame = test_run_frame.frame  # the stubbed run frame
LEGACY = RequirementChange(test_id="tests/test_x.py::test_legacy_flag", old="accepts --legacy",
                           new="removed")

TICKET_TEXT = """# T-9: Round up, and drop --legacy.

<!-- haskap-ticket v2 -->
<!-- written 2026-01-01 00:00:00Z by spec -->

## Problem

src/x.py rounds down; it must round up. The --legacy flag goes away.

## Expected files

- src/x.py

## Definition of done

Rounds up; --legacy is refused.

## Notes

(none)

## Requirement changes

- tests/test_x.py::test_rounding: floors -> must round up
- tests/test_x.py::test_legacy_flag: accepts --legacy -> removed
"""


# --- Declaring ---------------------------------------------------------------


# A ticket's Requirement changes section parses into changes (a "removed" one is a removal) and
# survives render and parse.
def test_a_ticket_declares_changes_and_they_round_trip():
    ticket, _ = ticket_doc.parse(TICKET_TEXT)
    assert ticket.requirement_changes == (ROUNDING, LEGACY)
    assert LEGACY.removal and not ROUNDING.removal
    again, _ = ticket_doc.parse(ticket_doc.render(ticket))
    assert again.requirement_changes == ticket.requirement_changes


# A requirement-change line that does not read as "- <test id>: <old> -> <new>" stops the parse.
@pytest.mark.parametrize("line", ["- test_rounding: floors -> rounds up",
                                  "- tests/test_x.py::test_rounding floors rounds up",
                                  "tests/test_x.py::test_rounding: a -> b"])
def test_a_line_that_does_not_read_stops_the_run(line):
    with pytest.raises(ticket_doc.TicketDocError, match="does not read"):
        ticket_doc.parse(TICKET_TEXT + line + "\n")


# The same test declared twice is refused.
def test_a_test_declared_twice_is_refused():
    with pytest.raises(ticket_doc.TicketDocError, match="twice"):
        ticket_doc.parse(TICKET_TEXT + "- tests/test_x.py::test_rounding: a -> b\n")


# --- Approving ---------------------------------------------------------------


# Returns: TICKET_TEXT parsed as a ticket.
def _parsed():
    return ticket_doc.parse(TICKET_TEXT)[0]


# With no approved ids, no declared change reaches the run and nothing is refused.
def test_nothing_approved_means_nothing_declared_reaches_the_run():
    ticket, why = approve(_parsed(), data=TICKET_TEXT.encode(), approved_ids=(),
                          approved_sha256="")
    assert why == "" and ticket.requirement_changes == ()


# Only the approved ids reach the run.
def test_only_the_approved_ids_reach_the_run():
    data = TICKET_TEXT.encode()
    ticket, why = approve(_parsed(), data=data, approved_ids=[LEGACY.test_id],
                          approved_sha256=ticket_sha256(data))
    assert why == "" and ticket.requirement_changes == (LEGACY,)


# An approval without the ticket's sha256 is refused, naming the sha256 to approve.
def test_an_approval_without_the_tickets_sha_is_refused_and_names_it():
    data = TICKET_TEXT.encode()
    _, why = approve(_parsed(), data=data, approved_ids=[LEGACY.test_id], approved_sha256="")
    assert ticket_sha256(data) in why


# An approval bound to another version of the ticket is refused.
def test_an_approval_for_another_version_of_the_ticket_is_refused():
    edited = TICKET_TEXT.replace("round up", "round to even").encode()
    _, why = approve(ticket_doc.parse(edited.decode())[0], data=edited,
                     approved_ids=[LEGACY.test_id],
                     approved_sha256=ticket_sha256(TICKET_TEXT.encode()))
    assert "not the version approved" in why


# An approval is a subset of the declaration: an undeclared id is refused by name and nothing is
# added to the ticket.
def test_an_approval_cannot_name_a_test_the_ticket_does_not_declare():
    data = TICKET_TEXT.encode()
    ticket, why = approve(_parsed(), data=data, approved_ids=["tests/test_y.py::test_other"],
                          approved_sha256=ticket_sha256(data))
    # Refused, naming the undeclared id; the ticket carries what it declared, nothing added.
    assert why and "tests/test_y.py::test_other" in why
    assert ticket.requirement_changes == _parsed().requirement_changes


# --- Narrow at the gate, and narrow within the test ---------------------------

ROUNDING_BEFORE = """def test_rounding():
    assert paginate.total(3, 2) == 1
    with pytest.raises(ValueError):
        paginate.total(3, 0)
"""
# The approved change: rounding. The zero-page-size check is unrelated.
ROUNDING_AFTER_NARROW = """def test_rounding():
    assert paginate.total(3, 2) == 2
    with pytest.raises(ValueError):
        paginate.total(3, 0)
"""
ROUNDING_AFTER_EMPTY = """def test_rounding():
    paginate.total(3, 2)
"""


# Returns: A ChangedTest in tests/test_x.py with ROUNDING_BEFORE as its old body.
def _changed_test(name, status, after=""):
    return ChangedTest(path="tests/test_x.py", name=name, status=status,
                       before=ROUNDING_BEFORE, after=after)


# Returns: A stand-in reviewer whose pass says each of ids lost protection and, for those in
#   confirmed, that the approved requirement is all that was lost.
def _lost_pass(ids, *, confirmed=()):
    # Answers one review as a pass with those test-change analyses.
    async def reviewer(packet, spec, role, snapshot, candidate, round_no, *, retry_note=""):
        return ReviewVerdict(
            role=role, verdict=Verdict.PASS, model=spec.model, family="x",
            presented_sha256=packet.diff.sha256, **substantive(packet),
            test_changes=tuple(models.TestChangeAnalysis(
                test_id=i, protected_before="old", protected_after="new",
                protection_equivalent=False, equivalent_where="",
                only_approved_requirement_lost=i in confirmed) for i in ids),
            # What review_stage derives from those analyses (lost_protection).
            test_changes_lost=tuple(ids))
    return reviewer


# Runs review_branch on the build with the given changed tests, approved changes and stand-in
# reviewer.
# Returns: The reviewers' verdicts.
def _review(ticket, build, config, ids, *, changed=(), changes=(ROUNDING,), confirmed=()):
    approved = ticket.model_copy(update={"requirement_changes": changes})
    b = build.model_copy(update={"changed_tests": changed})
    return asyncio.run(review_branch(
        ticket=approved, build=b, config=config, round_no=1,
        reviewer=_lost_pass(ids, confirmed=confirmed),
        snapshot_for=lambda *_: build.worktree_path))


NARROW = (_changed_test("test_rounding", "modified", ROUNDING_AFTER_NARROW),)


# An approved change the reviewer confirms as the only loss is excused: no lost tests, the
# approval recorded, consensus approves.
def test_an_approved_change_the_reviewer_confirms_is_excused(ticket, build, config):
    verdicts = _review(ticket, build, config, [ROUNDING.test_id], changed=NARROW,
                       confirmed=[ROUNDING.test_id])
    assert all(v.test_changes_lost == () for v in verdicts)
    assert all(v.test_changes_approved == (ROUNDING.test_id,) for v in verdicts)
    assert inconsistent_passes(verdicts) == []
    assert resolve_consensus(branch=build.branch, verdicts=verdicts).approved


# Without the reviewer stating the approved requirement is all that was lost, the approval
# excuses nothing (the approval names the test, not which of its checks may go).
def test_without_the_reviewers_statement_the_approval_excuses_nothing(ticket, build, config):
    verdicts = _review(ticket, build, config, [ROUNDING.test_id], changed=NARROW)
    assert all(v.test_changes_lost == (ROUNDING.test_id,) for v in verdicts)
    assert all("only_approved_requirement_lost" in v.approval_not_applied[0]
               for v in verdicts)
    assert not resolve_consensus(branch=build.branch, verdicts=verdicts).approved


# Each verdict is judged on its own analysis: one reviewer confirming does not excuse the other's
# loss.
def test_one_reviewer_confirming_does_not_carry_the_other(ticket, build, config):
    from harness.review.blind import select_reviewer_models

    first = next(iter(select_reviewer_models(build=build, config=config)))

    # Confirms the approved loss only for the first reviewer role.
    async def split(packet, spec, role, *rest, **kw):
        confirmed = [ROUNDING.test_id] if role is first else []
        return await _lost_pass([ROUNDING.test_id], confirmed=confirmed)(
            packet, spec, role, *rest, **kw)

    b = build.model_copy(update={"changed_tests": NARROW})
    verdicts = asyncio.run(review_branch(
        ticket=ticket.model_copy(update={"requirement_changes": (ROUNDING,)}), build=b,
        config=config, reviewer=split, round_no=1,
        snapshot_for=lambda *_: build.worktree_path))
    assert len(inconsistent_passes(verdicts)) == 1
    assert not resolve_consensus(branch=build.branch, verdicts=verdicts).approved


# Whatever the reviewer says, a change that does not match its declaration (an emptied test, a
# deleted test that was not a removal, a test not in the change) is not excused.
@pytest.mark.parametrize("changed,why", [
    ((_changed_test("test_rounding", "modified", ROUNDING_AFTER_EMPTY),),
     "no longer asserts anything"),
    ((_changed_test("test_rounding", "removed"),), "only a removal may delete"),
    ((), "do not include it"),
])
def test_a_change_that_does_not_match_its_declaration_is_not_excused(
        ticket, build, config, changed, why):
    verdicts = _review(ticket, build, config, [ROUNDING.test_id], changed=changed,
                       confirmed=[ROUNDING.test_id])
    assert all(v.test_changes_lost == (ROUNDING.test_id,) for v in verdicts)
    assert all(why in v.approval_not_applied[0] for v in verdicts)


# A change declared on a module-level test id is never covered.
def test_a_module_level_change_is_never_covered(ticket, build, config):
    module = RequirementChange(test_id="tests/test_x.py::<module>", old="a", new="b")
    changed = (ChangedTest(path="tests/test_x.py", name="<module>", status="modified",
                           before="x = 1", after="x = 2"),)
    verdicts = _review(ticket, build, config, [module.test_id], changed=changed,
                       changes=(module,), confirmed=[module.test_id])
    assert all(v.test_changes_lost == (module.test_id,) for v in verdicts)


# Lost protection on any test other than the approved one still counts.
def test_lost_protection_on_any_other_test_still_stops_approval(ticket, build, config):
    other = "tests/test_x.py::test_unrelated"
    changed = NARROW + (_changed_test("test_unrelated", "modified", ROUNDING_AFTER_NARROW),)
    verdicts = _review(ticket, build, config, [ROUNDING.test_id, other], changed=changed,
                       confirmed=[ROUNDING.test_id, other])
    assert all(v.test_changes_lost == (other,) for v in verdicts)
    assert len(inconsistent_passes(verdicts)) == 2


# Without an approval the same loss makes both passes inconsistent.
def test_without_an_approval_the_same_loss_stops_approval(ticket, build, config):
    verdicts = _review(ticket, build, config, [ROUNDING.test_id], changed=NARROW,
                       changes=(), confirmed=[ROUNDING.test_id])
    assert len(inconsistent_passes(verdicts)) == 2


# --- What "the replacement" means for efficacy -------------------------------

DELETES_ONLY = """--- a/src/x.py
+++ b/src/x.py
@@ -1,4 +1,2 @@
 def run(args):
-    if args.legacy:
-        return legacy(args)
     return modern(args)
--- a/tests/test_x.py
+++ b/tests/test_x.py
@@ -1,3 +0,0 @@
-def test_legacy_flag():
-    assert run(legacy_args) == "legacy"
"""
ALSO_CHANGES_ROUNDING = DELETES_ONLY + """--- a/src/rounding.py
+++ b/src/rounding.py
@@ -1,2 +1,2 @@
 def total(n, per):
-    return n // per
+    return -(-n // per)
"""


# Returns: ChangedTest records in tests/test_x.py for (name, status) pairs.
def _changed(*pairs):
    return tuple(ChangedTest(path="tests/test_x.py", name=n, status=s, before="b",
                             after="" if s == "removed" else "a") for n, s in pairs)


# Runs efficacy_check_result on a copy of build with the given efficacy outcome, changed tests,
# patch and production_deletes_only flag (what the build stage establishes from the frozen commit
# with git_ops.deletes_only, tested on real repositories below).
# Returns: ((ok, reason), the modified build).
def _efficacy(build, config, *, outcome="unverified", changed=(), changes=(),
              patch=DELETES_ONLY, deletes_only=True):
    from harness.models import Diff

    b = build.model_copy(update={
        "efficacy_outcome": outcome, "changed_tests": changed,
        "efficacy_detail": "no test failed on the unchanged code",
        "production_deletes_only": deletes_only,
        "diff": Diff(patch=patch, files=("src/x.py", "tests/test_x.py"), lines_changed=5)})
    return efficacy_check_result(b, config.gate, changes), b


# An approved test removal whose production change only deletes needs no replacement test: the
# exemption is approved_removal.
def test_an_approved_removal_that_only_deletes_needs_no_replacement_test(build, config):
    (ok, why), b = _efficacy(build, config, changed=_changed(("test_legacy_flag", "removed")),
                             changes=(LEGACY,))
    assert ok and LEGACY.test_id in why
    assert "only deletes" in why
    assert exemption_reason(b, (LEGACY,)) == "approved_removal"


# A removal beside an unrelated production change (new, untested behaviour) is not waived.
def test_a_removal_beside_an_unrelated_production_change_is_not_waived(build, config):
    (ok, _), b = _efficacy(build, config, changed=_changed(("test_legacy_flag", "removed")),
                           changes=(LEGACY,), patch=ALSO_CHANGES_ROUNDING, deletes_only=False)
    assert not ok
    assert exemption_reason(b, (LEGACY,)) != "approved_removal"


# The waiver rests on the deletion-only fact the build stage established, not on a patch with no
# + lines.
def test_the_waiver_rests_on_the_established_fact_not_the_patch_text(build, config):
    (ok, _), _ = _efficacy(build, config, changed=_changed(("test_legacy_flag", "removed")),
                           changes=(LEGACY,), patch=DELETES_ONLY, deletes_only=False)
    assert not ok


# --- deletes_only, on real repositories ---------------------------------------

# Creates a git repository, commits before as the base, then after as the candidate (None
# deletes a file; a (content, mode) tuple sets the mode).
# Returns: The repository path, the base sha and the candidate sha.
def _committed(tmp_path, before: dict, after: dict) -> tuple[Path, str, str]:
    import subprocess

    repo = tmp_path / "r"
    repo.mkdir()

    # Runs git in the repository. Returns: Its stripped stdout.
    def git(*a):
        return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True,
                              text=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")

    # Writes, deletes or chmods the given files in the repository.
    def write(files):
        for rel, body in files.items():
            f = repo / rel
            if body is None:
                f.unlink(missing_ok=True)
                continue
            f.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(body, tuple):          # (content, mode)
                f.write_bytes(body[0])
                f.chmod(body[1])
            else:
                f.write_bytes(body)
    write(before)
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    write(after)
    git("add", "-A")
    git("commit", "-qm", "cand", "--allow-empty")
    return repo, base, git("rev-parse", "HEAD")


TEST_REMOVED = {"tests/test_x.py": None}
BASE_FILES = {"src/x.py": b"def run(a):\n    if a.legacy:\n        return 1\n    return 2\n",
              "tests/test_x.py": b"def test_legacy_flag():\n    assert 1\n",
              "runtime.bin": b"a\0b"}


# git_ops.deletes_only is true only for removed lines or deleted production files, judged from
# the changes and blobs (binary edits, changed or reordered lines, new files, mode changes are not).
@pytest.mark.parametrize("after,expected", [
    # Lines removed from a text file, the test removed: deletion only.
    ({"src/x.py": b"def run(a):\n    return 2\n", **TEST_REMOVED}, True),
    # A whole production file deleted.
    ({"src/x.py": None, **TEST_REMOVED}, True),
    # A binary modification has no + lines but is not a deletion.
    ({"runtime.bin": b"X\0Y", **TEST_REMOVED}, False),
    # A line changed, not only removed.
    ({"src/x.py": b"def run(a):\n    return 3\n", **TEST_REMOVED}, False),
    # Lines reordered: nothing added, but not a removal either.
    ({"src/x.py": b"    return 2\ndef run(a):\n", **TEST_REMOVED}, False),
    # A new production file.
    ({"src/new.py": b"x = 1\n", **TEST_REMOVED}, False),
    # A mode change on unchanged content.
    ({"src/x.py": (BASE_FILES["src/x.py"], 0o755), **TEST_REMOVED}, False),
])
def test_deletes_only_is_established_from_changes_and_blobs(tmp_path, after, expected):
    from harness.decide.efficacy import is_test_file
    from harness.runtime import git_ops

    repo, base, sha = _committed(tmp_path, BASE_FILES, after)
    assert git_ops.deletes_only(repo, base, sha, ignore=is_test_file) is expected


# A real diff that modifies a binary file between NUL payloads, with an approved test removed and
# efficacy unverified, gets no waiver.
def test_the_reviewers_binary_case_end_to_end(tmp_path, build, config):
    import subprocess

    from harness.decide.efficacy import is_test_file
    from harness.models import Diff
    from harness.runtime import git_ops

    repo, base, sha = _committed(tmp_path, BASE_FILES, {"runtime.bin": b"X\0Y", **TEST_REMOVED})
    patch = subprocess.run(["git", "-C", str(repo), "diff", base, sha], check=True,
                           capture_output=True, text=True).stdout
    assert "Binary files" in patch and "\n+" not in patch.split("tests/test_x.py")[0]
    b = build.model_copy(update={
        "efficacy_outcome": "unverified", "efficacy_detail": "no test failed",
        "changed_tests": _changed(("test_legacy_flag", "removed")),
        "production_deletes_only": git_ops.deletes_only(repo, base, sha, ignore=is_test_file),
        "diff": Diff(patch=patch, files=("runtime.bin", "tests/test_x.py"), lines_changed=3)})
    ok, _ = efficacy_check_result(b, config.gate, (LEGACY,))
    assert not ok
    assert exemption_reason(b, (LEGACY,)) != "approved_removal"


# A changed requirement is not excused from efficacy: the new contract is tested like any change.
def test_a_changed_requirement_is_not_excused_from_testing_the_new_contract(build, config):
    (ok, _), _ = _efficacy(build, config, changed=_changed(("test_rounding", "modified")),
                           changes=(ROUNDING,))
    assert not ok, "the new contract is tested like any change: efficacy stands"


# A removal does not excuse modifying other tests.
def test_a_removal_does_not_excuse_touching_other_tests(build, config):
    (ok, _), _ = _efficacy(build, config, changed=_changed(("test_legacy_flag", "removed"),
                                                           ("test_unrelated", "modified")),
                           changes=(LEGACY,))
    assert not ok


# An approved removal the candidate did not make excuses nothing.
def test_a_removal_the_candidate_did_not_make_excuses_nothing(build, config):
    (ok, _), _ = _efficacy(build, config, changed=(), changes=(LEGACY,))
    assert not ok


# An efficacy check that could not run is never excused by a removal.
def test_an_unrun_efficacy_check_is_never_excused_by_a_removal(build, config):
    (ok, _), _ = _efficacy(build, config, outcome="could_not_run",
                           changed=_changed(("test_legacy_flag", "removed")), changes=(LEGACY,))
    assert not ok


# --- Tests-only work: deliberately unsupported --------------------------------


# A change to tests only is refused with TESTS_ONLY, which says it is not supported.
def test_a_tests_only_change_is_refused_with_the_real_reason(build, config):
    from harness.models import Diff

    only_tests = build.model_copy(update={
        "diff": Diff(patch="+def test_more(): ...\n", files=("tests/test_x.py",),
                     lines_changed=1),
        "efficacy_outcome": "unverified", "efficacy_detail": "no test failed"})
    ok, why = efficacy_check_result(only_tests, config.gate)
    assert not ok and why == TESTS_ONLY
    assert "not supported" in why and "mutants" in why


# --- The run: approval on its command line, bound to the bytes it runs ---------


# Provides TICKET_TEXT written as a ticket file under tmp_path/t.
@pytest.fixture
def ticket_file(tmp_path):
    (tmp_path / "t").mkdir()
    path = tmp_path / "t" / "0009-T-9.md"
    path.write_text(TICKET_TEXT)
    return path


# Sets the given CLI arguments on the stubbed run frame and runs cmd_run on the ticket file.
# Returns: cmd_run's exit code.
def _run_frame(frame, ticket_file, **args):
    for k, v in args.items():
        setattr(frame.args, k, v)
    frame.args.ticket = str(ticket_file)
    return frame.cli.cmd_run(frame.args)


# The run hands the stages only the approved change and records the declared and approved ones
# with the ticket's sha256.
def test_the_run_carries_only_the_approved_changes_and_records_both(frame, ticket_file):
    sha = ticket_sha256(ticket_file.read_bytes())
    _run_frame(frame, ticket_file, requirement_change=[LEGACY.test_id], ticket_sha256=sha)
    [call] = frame.seen["run_ticket"]
    assert call["ticket"].requirement_changes == (LEGACY,)
    [event] = [e for e in frame.audit() if e["event"] == "requirement_changes"]
    assert event["ticket_sha256"] == sha
    assert [c["test_id"] for c in event["declared"]] == [ROUNDING.test_id, LEGACY.test_id]
    assert [c["test_id"] for c in event["approved"]] == [LEGACY.test_id]


# A declared change nobody approved never reaches the stages.
def test_a_declared_change_nobody_approved_never_reaches_the_stages(frame, ticket_file):
    _run_frame(frame, ticket_file, requirement_change=[], ticket_sha256=None)
    [call] = frame.seen["run_ticket"]
    assert call["ticket"].requirement_changes == ()


# A ticket edited after approval is refused before any work, with a run_failed event.
def test_a_ticket_edited_after_approval_refuses_before_any_work(frame, ticket_file):
    sha = ticket_sha256(ticket_file.read_bytes())
    ticket_file.write_text(TICKET_TEXT.replace("round up", "round to even"))
    code = _run_frame(frame, ticket_file, requirement_change=[LEGACY.test_id], ticket_sha256=sha)
    assert code == 1 and frame.seen["run_ticket"] == [] and frame.seen["plan"] == []
    [failed] = [e for e in frame.audit() if e["event"] == "run_failed"]
    assert failed["outcome"] == "refused" and "not the version approved" in failed["detail"]


# A resume passes the original run's approved ids and ticket sha256 to the new run.
def test_a_resume_is_bound_to_the_same_approval(tmp_path, monkeypatch):
    from harness import cli

    run = tmp_path / "runs" / "run-o"
    (run / "conversations").mkdir(parents=True)
    records = [
        {"event": "run_start", "schema_version": 7, "role_instructions": "agent-context",
         "features": list(FEATURES), "ticket_path": "/t/0009-T-9.md", "objective": ""},
        {"event": "requirement_changes", "ticket_sha256": "abc", "ticket_path": "/t/x",
         "declared": [], "approved": [LEGACY.model_dump()]},
        {"event": "ticket_outcome", "status": "interrupted"},
    ]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    seen = {}
    monkeypatch.setattr(cli, "_config_for", lambda _a: type("C", (), {
        "runs_root": tmp_path / "runs"})())
    monkeypatch.setattr(cli, "_spent_by", lambda *_a: {})
    monkeypatch.setattr(cli, "cmd_run", lambda a: seen.update(vars(a)) or 0)
    cli.cmd_resume(argparse.Namespace(run_id="run-o"))
    assert seen["requirement_change"] == [LEGACY.test_id] and seen["ticket_sha256"] == "abc"


# --- The UI: one box per declared id, and the sha of the text it showed --------


# The UI start passes each approved id and the sha256 of the text it showed, and refuses
# requirement changes on an objective-only start.
def test_the_ui_passes_each_approved_id_and_the_shown_sha(tmp_path, config):
    from harness.ui import server

    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "0009-T-9.md").write_text(TICKET_TEXT)
    state = server.UIState(config, tmp_path / "pipeline.yaml", tmp_path / "t")
    argv: list[str] = []

    # Stand-in spawned process with a pid.
    class _P:
        pid = 1

    state.spawn = lambda a, **kw: argv.extend(a) or _P()
    state.target_override = tmp_path
    state.start_run(ticket_path="0009-T-9.md", requirement_changes=(LEGACY.test_id,),
                    ticket_sha256="f" * 64)
    assert argv[argv.index("--requirement-change") + 1] == LEGACY.test_id
    assert argv[argv.index("--ticket-sha256") + 1] == "f" * 64
    with pytest.raises(ValueError):
        state.start_run(objective="x", requirement_changes=(LEGACY.test_id,))

