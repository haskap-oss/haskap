# tests/review_gate/test_gate.py
# Purpose: Checks the deterministic gate (harness.decide.gate): approval, denylisted
#   paths (including lockfiles), diff size, consensus where every cast block blocks
#   and a partial reviewer set cannot approve, required checks, verdict freshness,
#   reviewer coverage, that the shipped denylist protects the files it must, and that
#   each cast block's evidence outcome is recorded beside the decision.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.decide.gate import (
    consensus_met,
    denylisted_paths,
    evaluate,
    resolve_consensus,
)
from harness.models import Diff, ReviewVerdict, Role, Verdict


# Returns a review verdict by `role` on the diff with sha `sha`.
def _verdict(role, verdict, sha, model="m"):
    return ReviewVerdict(
        role=role, verdict=verdict, reasoning="r", model=model, family="f",
        diff_sha256=sha,
    )


# Returns a consensus of two passing reviews of `diff`.
def _passing(diff):
    return resolve_consensus(
        branch="b",
        verdicts=[
            _verdict(Role.SECURITY_REVIEWER, Verdict.PASS, diff.sha256),
            _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS, diff.sha256),
        ],
    )


# Returns passing results for the tests and secrets_scan checks.
def _ok_checks():
    return {"tests": True, "secrets_scan": True}


# Checks that a clean, approved, reviewed diff passes the gate.
def test_clean_diff_passes(config, diff):
    r = evaluate(
        diff=diff, outcome=_passing(diff), check_results=_ok_checks(),
        human_approved=True, config=config.gate,
    )
    assert r.passed, r.failures


# Checks that the gate fails human_approval without a person's approval.
def test_missing_human_approval_blocks(config, diff):
    r = evaluate(
        diff=diff, outcome=_passing(diff), check_results=_ok_checks(),
        human_approved=False, config=config.gate,
    )
    assert not r.passed
    assert any(f.check == "human_approval" for f in r.failures)


# Checks that a change to a denylisted path fails denylist_paths.
def test_denylisted_path_blocks(config):
    d = Diff(patch="p", files=("src/auth/login.py",), lines_changed=3)
    r = evaluate(
        diff=d, outcome=_passing(d), check_results=_ok_checks(),
        human_approved=True, config=config.gate,
    )
    assert not r.passed
    assert any(f.check == "denylist_paths" for f in r.failures)


# Checks that too many files and too many changed lines both fail.
def test_oversized_diff_blocks(config):
    d = Diff(
        patch="p", files=tuple(f"src/f{i}.py" for i in range(9)), lines_changed=999
    )
    r = evaluate(
        diff=d, outcome=_passing(d), check_results=_ok_checks(),
        human_approved=True, config=config.gate,
    )
    failed = {f.check for f in r.failures}
    assert {"max_diff_files", "max_diff_lines"} <= failed


# Returns: a unified diff adding each (path, lines) file, one "+" line per line.
def _added(*files: tuple[str, list[str]]) -> Diff:
    patch = "".join(f"diff --git a/{p} b/{p}\nnew file mode 100644\n--- /dev/null\n+++ b/{p}\n"
                    f"@@ -0,0 +1,{len(body)} @@\n" + "".join(f"+{x}\n" for x in body)
                    for p, body in files)
    return Diff(patch=patch, files=tuple(p for p, _ in files),
                lines_changed=sum(len(b) for _, b in files))


# Only the CAD exports Haskap's CAD check of this candidate made (Diff.generated, from its
# record) are left out of the size limits, and the findings say so. The same STEP files beside
# Haskap's manifest with no such record (a forged manifest), the manifest itself and a STEP
# file without a manifest are counted like any file.
def test_only_the_cad_exports_haskaps_check_made_do_not_count_against_the_diff_size(config):
    step = ["ISO-10303-21;"] + [f"#{i}=CARTESIAN_POINT('',(0.,0.,{i}.));" for i in range(2105)]
    manifest = ["{", ' "format": "haskap-cad-assembly/1",', ' "name": "joint"', "}"]
    model = ["from build123d import Box", "PARTS = {'a': Box(1, 1, 1)}"]
    d = _added(("cad/model.py", model), ("cad/exports/assembly.step", step),
               ("cad/exports/a.step", step), ("cad/exports/assembly.json", manifest))
    forged = evaluate(diff=d, outcome=_passing(d), check_results=_ok_checks(),
                      human_approved=True, config=config.gate)
    lines = next(f for f in forged.findings if f.check == "max_diff_lines")
    assert not lines.passed and "not counted" not in lines.detail, lines.detail
    made = d.model_copy(update={"generated": (("cad/exports/a.step", "cad/model.py"),
                                              ("cad/exports/assembly.step", "cad/model.py"))})
    r = evaluate(diff=made, outcome=_passing(made), check_results=_ok_checks(),
                 human_approved=True, config=config.gate)
    lines = next(f for f in r.findings if f.check == "max_diff_lines")
    assert lines.passed and lines.detail.startswith("6 lines changed"), lines.detail
    assert "4212 lines of CAD exports Haskap's CAD check made in 2 files not counted" \
        in lines.detail
    files = next(f for f in r.findings if f.check == "max_diff_files")
    assert files.detail.startswith("2 files changed"), files.detail
    hand = _added(("cad/model.py", model), ("joint.step", step))
    r2 = evaluate(diff=hand, outcome=_passing(hand), check_results=_ok_checks(),
                  human_approved=True, config=config.gate)
    assert any(f.check == "max_diff_lines" for f in r2.failures)


# Checks that one block beside a pass blocks the consensus and the gate; votes are
# never averaged.
def test_single_block_fails_closed_despite_a_pass(config, diff):
    outcome = resolve_consensus(
        branch="b",
        verdicts=[
            _verdict(Role.SECURITY_REVIEWER, Verdict.BLOCK, diff.sha256),
            _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS, diff.sha256),
        ],
    )
    assert not outcome.approved
    assert outcome.blocking_roles == (Role.SECURITY_REVIEWER,)
    r = evaluate(
        diff=diff, outcome=outcome, check_results=_ok_checks(),
        human_approved=True, config=config.gate,
    )
    assert not r.passed


# Checks that no verdicts means no approval and a failed gate.
def test_empty_verdict_set_fails_closed(config, diff):
    outcome = resolve_consensus(branch="b", verdicts=[])
    assert not outcome.approved
    r = evaluate(
        diff=diff, outcome=outcome, check_results=_ok_checks(),
        human_approved=True, config=config.gate,
    )
    assert not r.passed


# Checks that a required check with no result (secrets_scan) fails the gate.
def test_missing_required_check_blocks(config, diff):
    r = evaluate(
        diff=diff, outcome=_passing(diff), check_results={"tests": True},
        human_approved=True, config=config.gate,
    )
    assert not r.passed
    assert any("secrets_scan" in f.check for f in r.failures)


# Checks that passes recorded for another diff fail verdict_freshness.
def test_verdicts_for_a_different_diff_are_rejected(config, diff):
    stale = resolve_consensus(
        branch="b",
        verdicts=[
            _verdict(Role.SECURITY_REVIEWER, Verdict.PASS, "deadbeef"),
            _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS, "deadbeef"),
        ],
    )
    r = evaluate(
        diff=diff, outcome=stale, check_results=_ok_checks(),
        human_approved=True, config=config.gate,
    )
    assert not r.passed
    assert any(f.check == "verdict_freshness" for f in r.failures)


# Checks that every failing check is reported together, not only the first.
def test_all_failures_reported_at_once(config):
    d = Diff(patch="p", files=(".github/workflows/ci.yml",), lines_changed=5)
    r = evaluate(
        diff=d, outcome=resolve_consensus(branch="b", verdicts=[]),
        check_results={}, human_approved=False, config=config.gate,
    )
    checks = {f.check for f in r.failures}
    assert {"denylist_paths", "reviewer_consensus", "human_approval"} <= checks


# --------------------------------------------------------------------------
# Lockfiles
# --------------------------------------------------------------------------

LOCKFILES = ("uv.lock", "poetry.lock", "package-lock.json", "yarn.lock",
             "Cargo.lock")


REPO = Path(__file__).resolve().parents[2]


# Provides, for the module, the denylist of the shipped config/pipeline.yaml.
@pytest.fixture(scope="module")
def shipped_denylist():
    from harness.config import load_config
    root = Path(__file__).resolve().parents[2]
    return load_config(root / "config/pipeline.yaml").gate.denylist_paths


# Checks that each common lockfile name is denylisted: builder tooling regenerates
# them, and a large lockfile in a diff makes review expensive.
@pytest.mark.parametrize("name", LOCKFILES)
def test_a_lockfile_is_denylisted(shipped_denylist, name):
    assert denylisted_paths([name], shipped_denylist), f"{name} is not blocked"


# Checks that lockfile names match at any depth.
@pytest.mark.parametrize("name", LOCKFILES)
def test_a_lockfile_in_a_subproject_is_denylisted(shipped_denylist, name):
    assert denylisted_paths([f"services/api/{name}"], shipped_denylist)


# Checks that lockfile names match regardless of case.
@pytest.mark.parametrize("name", LOCKFILES)
def test_lockfile_matching_is_case_insensitive(shipped_denylist, name):
    assert denylisted_paths([name.upper()], shipped_denylist)


# Checks that dependency manifests and look-alike source names are not denylisted.
@pytest.mark.parametrize("name", [
    # Manifests stay editable: a dependency change is legitimate work, and
    # dependency_scan exists to look at it. Only the resolver output is barred.
    "pyproject.toml", "package.json", "requirements.txt", "Cargo.toml",
    # And the pattern must not spill onto ordinary source.
    "src/lock.py", "harness/locking.py", "uvxlock", "my-uv.lock", "uv.lock.bak",
])
def test_the_lockfile_patterns_do_not_over_match(shipped_denylist, name):
    hits = denylisted_paths([name], shipped_denylist)
    assert not hits, f"{name} was blocked by {hits[0][1] if hits else ''}"


# Checks through evaluate() that a candidate changing uv.lock fails denylist_paths.
def test_a_candidate_touching_a_lockfile_is_refused_by_the_gate(config, build):
    from harness.models import Diff

    tainted = build.model_copy(update={"diff": Diff(
        patch="--- a/uv.lock\n+++ b/uv.lock\n+ 7330 lines of resolver output\n",
        files=("src/paginate.py", "uv.lock"), lines_changed=4)})
    gate = config.gate.model_copy(update={
        "denylist_paths": (*config.gate.denylist_paths, "uv.lock")})
    result = evaluate(
        diff=tainted.diff,
        outcome=resolve_consensus(branch=tainted.branch, verdicts=[]),
        check_results={"tests": True, "secrets_scan": True},
        human_approved=True, config=gate,
    )
    assert not result.passed
    failed = {f.check for f in result.failures}
    assert "denylist_paths" in failed


# --------------------------------------------------------------------------
# Partial reviewer sets: blocks are monotone, passes are not
# --------------------------------------------------------------------------

# Returns a verdict by `role` with its evidence `outcome` on diff sha `sha`.
def _v(role, verdict, *, outcome=None, sha="abc"):
    return ReviewVerdict(role=role, verdict=verdict, model="m", family="f",
                         reasoning="r", diff_sha256=sha,
                         evidence_outcome=outcome)


# Checks that one pass with the other reviewer missing does not approve and says
# which reviewer is missing.
def test_a_partial_set_cannot_approve(config):
    outcome = resolve_consensus(
        branch="b", verdicts=[_v(Role.SECURITY_REVIEWER, Verdict.PASS)],
        expected=2, missing_roles=(Role.ARCHITECTURE_REVIEWER,))
    assert outcome.approved is False
    assert outcome.complete is False
    ok, detail = consensus_met(outcome)
    assert not ok
    assert "1/2" in detail and "architecture_reviewer" in detail


# Checks that a block with the other reviewer missing still blocks, and the reason
# given is the block.
def test_a_partial_set_can_still_block(config):
    outcome = resolve_consensus(
        branch="b",
        verdicts=[_v(Role.SECURITY_REVIEWER, Verdict.BLOCK, outcome="reproduced")],
        expected=2, missing_roles=(Role.ARCHITECTURE_REVIEWER,))
    assert outcome.approved is False
    assert outcome.blocking_roles == (Role.SECURITY_REVIEWER,)
    ok, detail = consensus_met(outcome)
    assert not ok
    # The block is the reason, not the shortfall: a cast block is a block.
    assert "blocked" in detail


# Checks that two passes with both reviewers present approve.
def test_a_complete_unanimous_set_still_approves():
    outcome = resolve_consensus(
        branch="b",
        verdicts=[_v(Role.SECURITY_REVIEWER, Verdict.PASS),
                  _v(Role.ARCHITECTURE_REVIEWER, Verdict.PASS)],
        expected=2)
    assert outcome.approved is True
    ok, _ = consensus_met(outcome)
    assert ok


# Checks that a consensus_rule in GateConfig or in a pipeline.yaml copy is refused
# when read, whatever rule it names: there is one rule (every cast block blocks).
@pytest.mark.parametrize("rule", ["majority", "unanimous", "some-rule-we-never-implemented"])
def test_a_configured_consensus_rule_is_refused_not_given_a_meaning(tmp_path, rule):
    import shutil

    import yaml
    from pydantic import ValidationError

    from harness.config import GateConfig, load_config

    with pytest.raises(ValidationError, match="consensus_rule"):
        GateConfig(consensus_rule=rule)
    shutil.copytree(Path(__file__).resolve().parents[2] / "config", tmp_path / "config")
    path = tmp_path / "config" / "pipeline.yaml"
    load_config(path)
    cfg = yaml.safe_load(path.read_text())
    cfg["gate"]["consensus_rule"] = rule
    path.write_text(yaml.safe_dump(cfg))
    with pytest.raises(ValueError, match="consensus_rule"):
        load_config(path)


# Checks that a missing reviewer is a failed reviewer_coverage finding naming it, and
# the consensus detail does not claim no verdicts were recorded.
def test_coverage_is_a_finding_of_its_own(config):
    outcome = resolve_consensus(
        branch="b", verdicts=[_v(Role.SECURITY_REVIEWER, Verdict.PASS)],
        expected=2, missing_roles=(Role.ARCHITECTURE_REVIEWER,))
    result = evaluate(
        diff=Diff(patch="", files=("src/paginate.py",), lines_changed=1),
        outcome=outcome,
        check_results={"tests": True, "secrets_scan": True},
        human_approved=True, config=config.gate)
    checks = {f.check: f for f in result.findings}
    assert "reviewer_coverage" in checks
    assert checks["reviewer_coverage"].passed is False
    assert "architecture_reviewer" in checks["reviewer_coverage"].detail
    # And the consensus reason no longer claims nothing was recorded.
    assert "no reviewer verdicts were recorded" not in \
        checks["reviewer_consensus"].detail


# Checks that reviewer_coverage passes when every expected reviewer answered.
def test_coverage_passes_when_everyone_answered(config):
    outcome = resolve_consensus(
        branch="b",
        verdicts=[_v(Role.SECURITY_REVIEWER, Verdict.PASS),
                  _v(Role.ARCHITECTURE_REVIEWER, Verdict.PASS)],
        expected=2)
    result = evaluate(
        diff=Diff(patch="", files=("src/paginate.py",), lines_changed=1),
        outcome=outcome,
        check_results={"tests": True, "secrets_scan": True},
        human_approved=True, config=config.gate)
    coverage = next(f for f in result.findings if f.check == "reviewer_coverage")
    assert coverage.passed


# --------------------------------------------------------------------------
# A glob that matches nothing protects nothing
# --------------------------------------------------------------------------
#
# The denylist must not name paths this repository no longer has: such an entry
# looks like a working one and protects nothing.
#
# Some globs name paths this repository owns, and those must match something.
# Others are prophylactic (`Jenkinsfile`, `**/*.tf`, `k8s/**`): they guard file
# types that do not exist here but would be dangerous if an agent created them, and
# need not match. So the rule is scoped to globs rooted in a directory this
# repository has.


# Returns the files git tracks in the repository.
def _tracked_files():
    import subprocess
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True,
                         text=True, check=True)
    return [f for f in out.stdout.splitlines() if f.strip()]


# Returns the globs in `patterns` rooted in a directory this repository has.
def _repo_owned(patterns):
    dirs = {p.name for p in REPO.iterdir() if p.is_dir()}
    return [p for p in patterns if p.split("/")[0] in dirs]


# Checks that every denylist glob rooted in a repository directory matches at least
# one tracked file.
def test_the_repo_owned_denylist_globs_all_match_something(shipped_denylist):
    tracked = _tracked_files()
    owned = _repo_owned(shipped_denylist)
    assert owned, "no denylist glob is rooted in a repo directory; test is vacuous"

    dead = [p for p in owned if not denylisted_paths(tracked, [p])]
    assert not dead, (
        f"these denylist globs match no tracked file, so they protect nothing: "
        f"{dead}"
    )


# What the denylist is for, named as coverage rather than as spelling: these trees
# must end up protected however the globs are written. A renamed root (for example
# `vendored/**` for `vendor/**`) is not a real directory, so the match test above
# reads it as prophylactic; this coverage check catches it.
MUST_BE_PROTECTED = {
    "harness/decide": "the layer that refuses the agent's work; it must not be "
                      "editable by the agent it refuses",
    "harness/checks": "the gate and the candidate checks moved here from harness/decide, "
                      "and the result checks: no more editable by the agent than before",
    # vendor/ is gone: the OpenHands SDK moved to system_upstream/openhands-sdk, unmodified at
    # its pin (0fa19cbe); vendor/** stays on the denylist for a target's own vendored code.
    "system_upstream": "the SDK and the other system sources are kept with zero modifications "
                       "at their pins, and that claim is only true if nothing can modify them",
    "catalog_upstream": "the catalog's entries run their pinned upstream source unmodified",
    "nonfree_upstream": "the non-free entries run their pinned upstream source unmodified",
}


# Checks, per protected tree, that every tracked file under it is denylisted, however
# the glob is written.
@pytest.mark.parametrize("tree", sorted(MUST_BE_PROTECTED))
def test_every_tracked_file_in_a_protected_tree_is_denylisted(shipped_denylist,
                                                              tree):
    files = [f for f in _tracked_files() if f.startswith(tree + "/")]
    assert files, f"{tree}/ has no tracked files; the check would be vacuous"

    unprotected = [f for f in files if not denylisted_paths([f], shipped_denylist)]
    assert not unprotected, (
        f"{len(unprotected)} file(s) under {tree}/ are editable by an agent, "
        f"e.g. {unprotected[:3]} — {MUST_BE_PROTECTED[tree]}")


# Checks that every module under harness/decide/ (at least 12), and under harness/checks/
# (the gate and the candidate checks moved there), is denylisted, so an agent cannot edit the
# layer that refuses its work.
def test_every_deterministic_module_is_denylisted(shipped_denylist):
    modules = [str(p.relative_to(REPO))
               for p in (REPO / "harness" / "decide").rglob("*.py")]
    assert len(modules) >= 12, f"only {len(modules)} modules found under decide/"
    modules += [str(p.relative_to(REPO)) for p in (REPO / "harness" / "checks").rglob("*.py")]
    modules.append("harness/documents/attachments.py")

    unprotected = [m for m in modules if not denylisted_paths([m], shipped_denylist)]
    assert not unprotected, f"an agent could edit these: {unprotected}"


# Checks that most denylist globs are prophylactic, so the repo-owned rule is not
# applied to them.
def test_the_prophylactic_globs_are_left_alone(shipped_denylist):
    owned = set(_repo_owned(shipped_denylist))
    prophylactic = [p for p in shipped_denylist if p not in owned]
    assert len(prophylactic) > len(owned), (
        "most of the denylist should be prophylactic; if that inverted, the "
        "classification below it is probably wrong"
    )


# --------------------------------------------------------------------------
# Every cast block counts; its evidence outcome is recorded beside the decision
# --------------------------------------------------------------------------

# Returns a verdict by `role` with evidence outcome `outcome`, and an evidence record
# when `claim` is given.
def _reviewed(role, verdict, outcome=None, claim=""):
    from harness.models import EvidenceRecord, ReviewVerdict

    return ReviewVerdict(
        role=role, verdict=verdict, reasoning="r",
        model="gemini/gemini-pro-latest", family="google", diff_sha256="0" * 64,
        evidence_outcome=outcome, rerun_detail="the witness passed",
        evidence=(EvidenceRecord(claim=claim, test_path="t.py",
                                 command="pytest t.py", observed="o",
                                 test_source="s") if claim else None),
    )


# Checks that a block whose witness passed still blocks, and the consensus records the
# cast block with its evidence outcome, claim and detail.
def test_a_block_whose_witness_passed_still_blocks_and_is_recorded_as_such():
    from harness.decide.gate import resolve_consensus
    from harness.models import Role, Verdict

    out = resolve_consensus(branch="br", verdicts=[
        _reviewed(Role.SECURITY_REVIEWER, Verdict.PASS),
        _reviewed(Role.ARCHITECTURE_REVIEWER, Verdict.BLOCK, outcome="witness_passed",
                 claim="the rewrite is iterative"),
    ])
    assert out.approved is False
    assert out.blocking_roles == (Role.ARCHITECTURE_REVIEWER,)
    assert out.blocks_cast == 1
    assert out.blocks_reproduced == 0
    assert len(out.block_evidence) == 1
    held = out.block_evidence[0]
    assert held.role is Role.ARCHITECTURE_REVIEWER
    assert held.outcome == "witness_passed"
    assert held.claim == "the rewrite is iterative"
    assert held.detail == "the witness passed"


# Checks that a reproduced block is counted as cast and reproduced.
def test_a_reproduced_block_is_counted_and_recorded_as_reproduced():
    from harness.decide.gate import resolve_consensus
    from harness.models import Role, Verdict

    out = resolve_consensus(branch="br", verdicts=[
        _reviewed(Role.SECURITY_REVIEWER, Verdict.PASS),
        _reviewed(Role.ARCHITECTURE_REVIEWER, Verdict.BLOCK, outcome="reproduced",
                 claim="it really is broken"),
    ])
    assert out.approved is False
    assert out.blocks_cast == 1 and out.blocks_reproduced == 1
    assert [b.outcome for b in out.block_evidence] == ["reproduced"]


# Checks that a block whose evidence was never re-run still blocks, its outcome
# recorded as None.
def test_a_block_whose_evidence_was_never_rerun_still_blocks():
    from harness.decide.gate import resolve_consensus
    from harness.models import Role, Verdict

    out = resolve_consensus(branch="br", verdicts=[
        _reviewed(Role.ARCHITECTURE_REVIEWER, Verdict.BLOCK, outcome=None),
    ])
    assert out.approved is False
    assert out.blocks_cast == 1 and out.blocks_reproduced == 0
    assert [b.outcome for b in out.block_evidence] == [None]


# Checks that the consensus audit event carries the decision policy, the blocking
# role and each block's evidence outcome.
def test_the_audit_event_carries_the_policy_and_the_evidence_outcome():
    from types import SimpleNamespace

    from harness.decide.gate import DECISION_POLICY
    from harness.pipeline import _consensus_event

    outcome = resolve_consensus(branch="b", verdicts=[
        _v(Role.SECURITY_REVIEWER, Verdict.BLOCK, outcome="witness_passed"),
        _v(Role.ARCHITECTURE_REVIEWER, Verdict.PASS),
    ])
    event = _consensus_event(
        SimpleNamespace(id="T-1"), 1,
        SimpleNamespace(branch="b", candidate_id="candidate-a"), outcome)
    assert event.policy == DECISION_POLICY
    assert event.approved is False and event.blocking == [Role.SECURITY_REVIEWER]
    assert [(b.role, b.outcome) for b in event.blocks] == [
        (Role.SECURITY_REVIEWER, "witness_passed")]
