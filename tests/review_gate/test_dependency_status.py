# tests/review_gate/test_dependency_status.py
# Purpose: Checks that the dependency check's five statuses (satisfied, failed,
#   undetermined, not checked, inapplicable; harness.decide.checks.dependency_status)
#   read the same in every reader: the answer, the gate's value, words and record, the
#   loop's final checks, the escalation facts and the Activity and Review words; and
#   which diffs count as a dependency change.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Uncertain evidence (no answer, a risk rated with nothing shown, something the check
# could not establish) is never success and never a builder's defect. The real
# pipeline, gate and loop judge run with stand-in stages (no model call); synthetic
# fixtures only.

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from harness import pipeline
from harness.agents import sdk_stages
from harness.agents.schemas import DependencyOut
from harness.config import GateConfig
from harness.decide.checks import dependency_status as ds
from harness.decide.checks.deps import extract_dependency_changes
from harness.decide.gate import evaluate, resolve_consensus
from harness.models import BuildResult, Diff, SuiteResults
from harness.record import escalation_facts, events
from harness.record.audit import AuditLog
from harness.ui import check_words, dependency_view
from tests.review_gate import test_gate_sent_back as sb

ADDS = sb.LOOSE

# (name, the check's answer, its status, the gate's value)
ANSWERS = [
    ("notes-only", DependencyOut(risk="low", notes=[
        "No advisory found for acme-slugs; finding none is not proof there is none.",
        "Upgrade note: 4.x needs Python 3.10+."]), ds.SATISFIED, True),
    ("advisory", DependencyOut(risk="high", findings=["acme-slugs 4.2.0: STANDIN-ADVISORY-0007"]),
     ds.FAILED, False),
    ("no-such-version", DependencyOut(risk="high", findings=[
        "acme-slugs 9.9.9 does not exist on the index: the change cannot install it"]),
     ds.FAILED, False),
    ("could-not-establish", DependencyOut(risk="low", unverified=[
        "acme-slugs==4.2.0: the index page was unreachable and no search was allowed"]),
     ds.UNDETERMINED, None),
    ("rated-not-shown", DependencyOut(risk="medium"), ds.UNDETERMINED, None),
]


# Returns the pipeline's DependencyAssessment for the check's answer `out`.
def _assessment(out):
    return sdk_stages.dependency_assessment(out)


# Returns the dependency_check audit record for `answer` (an incomplete record when
# there is no answer); `kw` adds fields.
def _record(answer, **kw):
    return events.DependencyCheck(
        ticket_id="T-1", round=1, branch="b", changes=["acme-slugs"],
        approved=bool(answer and answer.approved), risk=answer.risk if answer else "",
        findings=list(answer.findings) if answer else [],
        unknown_packages=list(answer.unknown_packages) if answer else [],
        notes=list(answer.notes) if answer else [],
        outcome=answer.outcome if answer else ds.INCOMPLETE, **kw).model_dump(mode="json")


# Runs the gate with dependency_scan required at `value` and `detail`.
# Returns: the gate's required_check:dependency_scan finding.
def _gate(value, detail):
    diff = Diff(patch=ADDS, files=("requirements.txt",), lines_changed=1)
    result = evaluate(diff=diff, outcome=resolve_consensus(branch="b", verdicts=(), expected=0),
                      check_results={"dependency_scan": value},
                      check_details={"dependency_scan": detail} if detail else {},
                      human_approved=True, config=GateConfig(required_checks=("dependency_scan",)))
    return next(f for f in result.findings if f.check == "required_check:dependency_scan")


# Checks, per answer, that its status, gate value, gate finding, gate wording kinds,
# audit record and summary words all agree.
@pytest.mark.parametrize("name,out,status,value", ANSWERS, ids=[a[0] for a in ANSWERS])
def test_each_answer_has_one_status_in_every_reader(name, out, status, value):
    answer = _assessment(out)
    assert ds.of_answer(answer) == status
    got, detail = ds.gate_entry(answer)
    assert got is value
    finding = _gate(got, detail)
    assert finding.passed is bool(value)
    assert ds.of_gate_finding(finding.model_dump()) == status
    # The gate's record as Review and the ending read it.
    kinds = check_words.gate_kinds([finding.model_dump()], [] if value else [finding.check])
    assert kinds == {"incomplete": ["dependency check"] if value is None else [],
                     "failed": ["dependency check"] if value is False else []}
    rec = _record(answer)
    assert ds.of_record(rec) == status
    word = dependency_view.summary(rec)
    assert ("approved" in word) is (status == ds.SATISFIED)
    assert ("refused" in word) is (status == ds.FAILED)
    assert ("could not complete" in word) is (status == ds.UNDETERMINED)
    if status != ds.SATISFIED:
        assert "approved" not in detail


# Checks that a high risk with no finding is incomplete and worded as could not
# complete, naming the risk and the missing finding, not as a refusal.
def test_a_risk_rated_without_a_finding_is_undecided_not_a_refusal():
    answer = _assessment(DependencyOut(risk="high"))
    assert (answer.approved, answer.incomplete, answer.outcome) == (False, True, "incomplete")
    _value, detail = ds.gate_entry(answer)
    said = dependency_view.summary(_record(answer))
    for words in (detail, said.lower()):
        assert words.startswith("the dependency check could not complete"), words
        assert "risk high" in words and "no finding" in words, words
    assert "not a refusal" in said and "refused" not in said, said


# Checks that caveats in unverified leave the answer undetermined and unsettled on resume,
# the same content as notes is satisfied and settled, and a rated risk with no finding is
# unsettled.
def test_unverified_caveats_are_undetermined_and_the_same_as_notes_pass():
    old = DependencyOut(risk="low", unverified=[
        ("Advisory status not fully confirmed: no advisory turned up; a negative, not proof. "
         "Not checked: the release artifacts and hashes."),
        "Upgrade note, not a supply-chain finding: 4.x requires Python 3.10+."])
    assert ds.of_answer(_assessment(old)) == ds.UNDETERMINED
    from harness.agents import resume_lineage

    assert resume_lineage.unsettled_answer(DependencyOut, old).startswith(
        "the dependency check could not complete")
    new = DependencyOut(risk="low", notes=old.unverified)
    assert ds.of_answer(_assessment(new)) == ds.SATISFIED
    assert resume_lineage.unsettled_answer(DependencyOut, new) == ""
    # A risk rated with nothing shown is not settled either, in its own words.
    why = resume_lineage.unsettled_answer(DependencyOut, DependencyOut(risk="medium"))
    assert why.startswith("the dependency check could not complete") and "risk medium" in why \
        and "no finding" in why, why


# ------------------------------------------------------------ the pipeline

# Returns a stand-in dependency check that answers `out`'s assessment, or answers None
# when `out` is None.
def _answer(out):
    return lambda patch: _assessment(out) if out is not None else None


# Checks through the pipeline that no answer, a rated risk with nothing shown, or an
# unestablished package ends escalated_gate as could not complete, is not sent back,
# and is recorded and worded as undetermined everywhere with no unbacked claim.
@pytest.mark.parametrize("which", ["no-answer", "rated-not-shown", "could-not-establish"])
def test_an_undecided_check_ends_as_could_not_complete_never_refused(config, ticket, tmp_path,
                                                                     which):
    out = None if which == "no-answer" else {a[0]: a[1] for a in ANSWERS}[which]
    stages, seen = sb._stages(answer=_answer(out))
    outcome, entries = sb._go(config, ticket, stages, tmp_path, rounds=2)
    assert outcome.status == "escalated_gate"
    why = outcome.escalated.detail
    assert why.startswith("the dependency check could not complete") and "did not refuse" in why, why
    # Never sent back to the builders: round 2 was not run.
    assert not [e for e in entries if e["event"] == "gate_sent_back"] and len(seen) == 1
    gate = [e for e in entries if e["event"] == "gate"][-1]
    finding = next(f for f in gate["findings"] if f["check"] == "required_check:dependency_scan")
    assert finding["detail"].startswith("dependency_scan: incomplete")
    assert ds.of_gate_finding(finding) == ds.UNDETERMINED
    [rec] = [e for e in entries if e["event"] == "dependency_check"]
    assert rec["outcome"] == "incomplete" and ds.of_record(rec) == ds.UNDETERMINED
    if which == "no-answer":
        assert finding["detail"].endswith(ds.NO_ANSWER)
        assert dependency_view.summary(rec).startswith(
            "The dependency check could not complete: it gave no answer;")
    facts = escalation_facts.facts(tmp_path / "run-test" / "audit.jsonl")
    assert [d["outcome"] for d in facts["dependency_checks"]] == ["incomplete"]
    from harness.record import truthful

    assert truthful.unbacked(tmp_path / "run-test") == []


# Checks that with no dependency check stage the run says it did not run and did not
# refuse, and the gate finding and candidate view read not checked.
def test_an_unwired_check_is_not_checked_never_not_needed(config, ticket, tmp_path):
    stages, _seen = sb._stages(answer=_answer(None))
    stages = replace(stages, dependency_check=None)
    outcome, entries = sb._go(config, ticket, stages, tmp_path, rounds=1)
    assert outcome.escalated.detail == ("the dependency check did not run; it did not refuse "
                                        "the change on evidence")
    gate = [e for e in entries if e["event"] == "gate"][-1]
    finding = next(f for f in gate["findings"] if f["check"] == "required_check:dependency_scan")
    assert ds.of_gate_finding(finding) == ds.NOT_CHECKED
    seen = dependency_view.for_candidate(entries, 1, "")
    assert (seen["word"], seen["state"]) == ("not checked", "not_reached")


# Checks that a refusal on evidence is still sent back to the builders.
def test_a_refusal_on_evidence_is_still_the_builders_to_fix(config, ticket, tmp_path):
    stages, seen = sb._stages(answer=sb._refuses_loose)
    _outcome, entries = sb._go(config, ticket, stages, tmp_path, rounds=2)
    assert [e for e in entries if e["event"] == "gate_sent_back"] and len(seen) == 2


# Checks that a change touching no dependency manifest gives the gate a passing value
# worded "not applicable", read as inapplicable.
def test_no_changed_manifest_is_said_not_applicable_never_passed():
    build = BuildResult(
        builder_id="b", approach_id="A1", branch="b", model="m", family="f",
        diff=Diff(patch="diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"
                        "@@ -1 +1,2 @@\n x = 1\n+y = 2\n", files=("app.py",), lines_changed=1),
        test_results=SuiteResults(passed=True, command="t", summary="ok"),
        worktree_path="/tmp/x", commit_sha="1" * 40, efficacy_outcome="verified")
    checks = pipeline.automated_checks(build, GateConfig())
    assert checks["dependency_scan"] is True
    finding = _gate(True, checks["_details"]["dependency_scan"])
    assert finding.passed and finding.detail == (
        "dependency_scan: not applicable — no dependency manifest changed")
    assert ds.of_gate_finding(finding.model_dump()) == ds.INAPPLICABLE


# Checks that an older record without an outcome but with unknown packages is
# incomplete in the escalation facts and undetermined.
def test_an_older_record_s_could_not_complete_is_not_refused_in_the_facts(tmp_path):
    old = {"event": "dependency_check", "ticket_id": "T-1", "round": 1, "branch": "b",
           "changes": ["acme-slugs"], "approved": False, "risk": "low", "findings": [],
           "unknown_packages": ["acme-slugs==4.2.0"]}
    path = tmp_path / "audit.jsonl"
    path.write_text(json.dumps(old) + "\n")
    facts = escalation_facts.facts(path)
    assert facts["dependency_checks"][0]["outcome"] == "incomplete"
    assert ds.of_record(old) == ds.UNDETERMINED


# ------------------------------------------------------------ the loop's final checks

# Runs the loop judge's dependency check on a build adding flask>=2.2 with the check
# answering `answer`. Returns: (checks dict, audit entries).
def _loop_judge(tmp_path, answer):
    from harness.loop import judge as judge_mod

    # Stand-in dependency check returning `answer`.
    async def dependency_check(diff):
        return answer

    build = SimpleNamespace(gate_diff=Diff(patch=ADDS, files=("requirements.txt",),
                                           lines_changed=1), branch="b1", candidate_id="c")
    checks: dict = {"_details": {}}
    audit = AuditLog(tmp_path, "run-loop")
    asyncio.run(judge_mod._dependency_check(build, SimpleNamespace(id="T-1"),
                                            SimpleNamespace(dependency_check=dependency_check),
                                            checks, audit, 1))
    return checks, audit.entries()


# Checks, per answer, that the loop's final checks record the same value, detail and
# status as the gate.
@pytest.mark.parametrize("name,out,status,value", ANSWERS, ids=[a[0] for a in ANSWERS])
def test_the_loop_s_final_checks_say_the_same(tmp_path, name, out, status, value):
    checks, entries = _loop_judge(tmp_path, _assessment(out))
    assert checks["dependency_scan"] is value
    assert checks["_details"].get("dependency_scan", "") == ds.gate_entry(_assessment(out))[1]
    [rec] = [e for e in entries if e["event"] == "dependency_check"]
    assert ds.of_record(rec) == status and rec["specs"] == ["added flask >=2.2 (requirements.txt)"]


# Checks through the real loop judge that an undecided check is on the checker's side
# with no blocking repair, and a refusal on evidence blocks with its finding.
def test_the_loop_routes_an_undecided_check_to_the_checker_never_the_builder(tmp_path):
    from harness.loop import judge as judge_mod
    from tests.support import loop_world as lw

    repo = lw.make_repo(tmp_path, {"README.md": "A tool.\n"})
    (repo / "requirements.txt").write_text("flask>=2.2\n")
    lw.git(repo, "add", "-A")
    lw.git(repo, "commit", "-q", "-m", "adds flask")
    commit = lw.git(repo, "rev-parse", "HEAD")
    outcome = SimpleNamespace(
        build=BuildResult(builder_id="b", approach_id="c", branch="c", model="m", family="f",
                          diff=Diff(patch=ADDS, files=("requirements.txt",), lines_changed=1),
                          test_results=SuiteResults(passed=True, command="t", summary="ok"),
                          worktree_path=str(repo), candidate_id="c", commit_sha=commit,
                          efficacy_outcome="verified"))
    ticket = SimpleNamespace(id="T-1", requirement_changes=(), protected_files=(),
                             expected_files=("requirements.txt",), new_files=(),
                             acceptance_criteria=(), definition_of_done="", problem="")

    # Runs the final judge with the dependency check answering `answer`.
    def run(answer, name):
        # Stand-in dependency check returning `answer`.
        async def dependency_check(diff):
            return answer
        return asyncio.run(judge_mod.judge(
            ticket=ticket, outcome=outcome, audit=AuditLog(tmp_path, name), round_no=1,
            stages=SimpleNamespace(dependency_check=dependency_check), final=True,
            efficacy=(True, "shown"), config=SimpleNamespace(
                gate=GateConfig(required_checks=("dependency_scan",)))))

    undecided = run(_assessment(DependencyOut(risk="low", unverified=["flask>=2.2: unreachable"])),
                    "run-u")
    assert "required_check:dependency_scan" in undecided.gate_failures
    assert any("required_check:dependency_scan" in x for x in undecided.checker_side)
    assert not any("dependency_scan" in x for x in undecided.blocking)
    refused = run(_assessment(DependencyOut(risk="high", findings=["STANDIN-ADVISORY-0002"])),
                  "run-r")
    assert any("required_check:dependency_scan" in x and "STANDIN-ADVISORY-0002" in x
               for x in refused.blocking)


# ------------------------------------------------------------ what counts as a change

# Returns a one-file git diff of `path` with hunk `body`; `deleted` marks the file
# deleted.
def _diff(path, body, *, deleted=False):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ "
            f"{'/dev/null' if deleted else 'b/' + path}\n{body}")


# Returns (manifest, name, spec, added) for each dependency change found in `patch`.
def _said(patch):
    return [(c.manifest, c.name, c.spec, c.added) for c in extract_dependency_changes(patch)]


# Checks that a removed requirement and every requirement of a deleted manifest are
# found as removals.
def test_a_removed_dependency_and_a_deleted_manifest_are_changes():
    removed = _diff("requirements.txt", "@@ -1,2 +1 @@\n flask==3.0.3\n-acme-slugs==4.2.0\n")
    assert _said(removed) == [("requirements.txt", "acme-slugs", "==4.2.0", False)]
    deleted = _diff("requirements.txt", "@@ -1,2 +0,0 @@\n-flask==3.0.3\n-acme-slugs==4.2.0\n",
                    deleted=True)
    assert _said(deleted) == [("requirements.txt", "flask", "==3.0.3", False),
                              ("requirements.txt", "acme-slugs", "==4.2.0", False)]


# Checks that package.json devDependencies and hunks without a visible section count,
# while scripts and the package's own version do not.
def test_package_json_dependencies_count_and_its_scripts_and_version_do_not():
    dev = _diff("package.json", '@@ -8,6 +8,7 @@\n   "devDependencies": {\n'
                '     "eslint": "^9.0.0",\n+    "vitest": "^2.1.0",\n   }\n')
    assert _said(dev) == [("package.json", "vitest", "^2.1.0", True)]
    scripts = _diff("package.json", '@@ -3,7 +3,7 @@\n   "scripts": {\n     "build": "tsc",\n'
                    '-    "test": "jest"\n+    "test": "vitest run"\n   },\n'
                    '   "dependencies": {\n     "express": "^4.19.0"\n')
    assert _said(scripts) == []
    own = _diff("package.json", '@@ -1,4 +1,4 @@\n {\n   "name": "notes",\n'
                '-  "version": "1.0.0",\n+  "version": "1.0.1",\n')
    assert _said(own) == []
    # A hunk that does not show its section is counted, as before.
    unseen = _diff("package.json", '@@ -20,3 +20,4 @@\n     "a": "^1.0.0",\n'
                   '+    "left-pad": "^1.3.0",\n     "c": "^1.0.0"\n')
    assert _said(unseen) == [("package.json", "left-pad", "^1.3.0", True)]


# Checks that lockfile-only changes (uv.lock, package-lock.json, go.sum) are their
# version changes, hash-only changes are nothing, and with a manifest change only the
# manifest's lines are reported.
def test_a_lockfile_only_change_is_its_versions_and_a_manifest_change_is_unchanged():
    uv = _diff("uv.lock", '@@ -40,5 +40,5 @@\n [[package]]\n name = "jinja2"\n'
               '-version = "3.1.5"\n+version = "3.1.6"\n source = { registry = "x" }\n')
    assert _said(uv) == [("uv.lock", "jinja2", "3.1.5", False), ("uv.lock", "jinja2", "3.1.6", True)]
    npm = _diff("package-lock.json", '@@ -100,4 +100,4 @@\n     "node_modules/express": {\n'
                '-      "version": "4.19.0",\n+      "version": "4.21.2",\n')
    assert _said(npm)[-1] == ("package-lock.json", "express", "4.21.2", True)
    gosum = _diff("go.sum", "@@ -1,2 +1,2 @@\n-golang.org/x/text v0.3.7 h1:a=\n"
                  "-golang.org/x/text v0.3.7/go.mod h1:b=\n+golang.org/x/text v0.14.0 h1:c=\n"
                  "+golang.org/x/text v0.14.0/go.mod h1:d=\n")
    assert _said(gosum) == [("go.sum", "golang.org/x/text", "v0.3.7", False),
                            ("go.sum", "golang.org/x/text", "v0.14.0", True)]
    hashes = _diff("uv.lock", '@@ -40,4 +40,4 @@\n name = "jinja2"\n version = "3.1.6"\n'
                   '-sdist = { hash = "sha256:aa" }\n+sdist = { hash = "sha256:bb" }\n')
    assert _said(hashes) == []
    # With a manifest change, the check is asked about the manifest's lines
    # alone, as before (its call, and so its identity, are unchanged).
    both = ADDS + _diff("uv.lock", '@@ -1,0 +1,3 @@\n+[[package]]\n+name = "flask"\n'
                        '+version = "3.1.3"\n')
    assert _said(both) == [("requirements.txt", "flask", ">=2.2", True)]


# Checks that go.mod and Gemfile additions are found as dependency changes.
def test_go_mod_and_gemfile_changes_are_assessed_not_inapplicable():
    gomod = _diff("go.mod", "@@ -1,4 +1,5 @@\n module example.com/app\n \n go 1.22\n require (\n"
                  "+\tgithub.com/acme/slugs v1.4.0\n )\n")
    assert _said(gomod) == [("go.mod", "github.com/acme/slugs", "v1.4.0", True)]
    gem = _diff("Gemfile", "@@ -1 +1,2 @@\n source 'https://rubygems.org'\n+gem 'rails', '~> 7.1'\n")
    assert _said(gem) == [("Gemfile", "rails", "~> 7.1", True)]


# Checks that the Activity sentence for an undetermined check says could not complete
# with what it could not establish, and for a refusal says refused.
def test_the_activity_sentence_says_could_not_complete_never_refused():
    from harness.ui import reader

    undecided = events.DependencyCheck.model_validate(_record(_assessment(ANSWERS[3][1])))
    said = reader._phrase(undecided)
    assert said.startswith("the dependency check could not complete"), said
    for fact in ("acme-slugs==4.2.0", "unreachable", "no search was allowed", "not a refusal"):
        assert fact in said, (fact, said)
    refused = events.DependencyCheck.model_validate(_record(_assessment(ANSWERS[1][1])))
    assert reader._phrase(refused).startswith("the dependency check refused the dependency changes")


# Checks that DependencyOut's schema descriptions tell the check that a missing
# package version is a finding and what belongs in unverified.
def test_the_check_is_told_a_package_that_does_not_exist_is_a_finding():
    props = DependencyOut.model_json_schema()["properties"]
    assert "does not exist on its index is one (risk high)" in props["findings"]["description"]
    assert "could not establish either way" in props["unverified"]["description"]


# Checks that the loop judge with no dependency check stage records no result,
# NOT_WIRED as its detail (read as not checked) and a stage_skipped event.
def test_the_loop_s_unwired_check_is_not_checked_as_the_gate_says(tmp_path):
    from harness.loop import judge as judge_mod

    build = SimpleNamespace(gate_diff=Diff(patch=ADDS, files=("requirements.txt",),
                                           lines_changed=1), branch="b1", candidate_id="c")
    checks: dict = {"_details": {}}
    audit = AuditLog(tmp_path, "run-loop")
    asyncio.run(judge_mod._dependency_check(build, SimpleNamespace(id="T-1"), SimpleNamespace(),
                                            checks, audit, 1))
    assert (checks["dependency_scan"], checks["_details"]["dependency_scan"]) == (None, ds.NOT_WIRED)
    assert ds.of_gate_finding(_gate(None, ds.NOT_WIRED).model_dump()) == ds.NOT_CHECKED
    [skip] = [e for e in audit.entries() if e["event"] == "stage_skipped"]
    assert skip["condition"] == "no dependency-check stage was wired"
