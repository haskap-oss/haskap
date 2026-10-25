# tests/review_gate/test_evidence_record_boundary.py
# Purpose: Checks that the counts the evidence re-run produces (witness cases, unrelated
#   failures and errors, fileless attribution, whether a runner was launched) reach the
#   evidence_rerun audit event intact.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The temporary JUnit report is deleted, so the event is the only durable copy of
# those counts. The tests drive the real make_stages closure and read its audit log.

from __future__ import annotations

import subprocess
import sys

import pytest

from harness.agents.sdk_stages import make_stages
from harness.decide import evidence as evidence_mod
from harness.models import Approach, EvidenceRecord, ReviewVerdict, Role, Verdict
from harness.record import events
from harness.record.audit import AuditLog

PYTEST = f"{sys.executable} -m pytest -q"


# Runs `git -C cwd args...`. Errors: CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Provides a committed candidate repository whose last_page has an off-by-one bug and
# whose suite passes. Returns: (repo path, commit sha).
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "__init__.py").write_text("")
    (r / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return (n // per) - 1\n")
    (r / "tests").mkdir()
    (r / "tests" / "__init__.py").write_text("")
    (r / "tests" / "test_green.py").write_text("def test_green():\n    assert True\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "candidate")
    sha = subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
    return r, sha


# Builds the real stages for `repo` with candidate-a recorded at `sha`.
# Returns: (stages, audit log).
def _stages(config, repo, sha, tmp_path):
    cfg = config.model_copy(update={"repo_path": repo, "snapshot_root": tmp_path / "snapshots"})
    audit = AuditLog(tmp_path / "runs", "r")
    stages = make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="r", audit=audit,
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")], ticket_id="T-1",
        candidate_sha={"candidate-a": sha},
    )
    return stages, audit


# Returns a security reviewer's block verdict on candidate-a whose evidence is
# `command` and `source` at `test_path`.
def _block(*, command, source, test_path="workspace/test_w.py"):
    return ReviewVerdict(
        role=Role.SECURITY_REVIEWER, verdict=Verdict.BLOCK, reasoning="r",
        model="m", family="f", diff_sha256="abc", candidate_id="candidate-a",
        evidence=EvidenceRecord(claim="c", test_path=test_path, command=command,
                                observed="o", test_source=source),
    )


# Returns the single evidence_rerun event in `audit`.
# Errors: AssertionError when there is not exactly one.
def _rerun_event(audit) -> events.EvidenceRerun:
    typed = [events.parse(e) for e in audit.entries()]
    reruns = [e for e in typed if isinstance(e, events.EvidenceRerun)]
    assert len(reruns) == 1, reruns
    return reruns[0]


# Checks that a refused witness command is recorded with ran and witness_ran false, no
# exit code and all counts zero.
def test_a_refused_command_is_recorded_as_never_launched(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    # A .txt witness: the repair step constructs pytest commands only for .py
    # paths, so this command stays refused and nothing is launched.
    outcome, detail = stages.verify_evidence(
        _block(command="python workspace/witness.txt", source="assert False\n",
               test_path="workspace/witness.txt"), 1)
    ev = _rerun_event(audit)
    assert outcome == "inconclusive" and "refused" in detail
    assert ev.ran is False and ev.witness_ran is False
    assert ev.exit_code is None
    assert ev.outcome == "inconclusive"
    assert (ev.witness_cases, ev.witness_passed, ev.witness_failed, ev.witness_errored,
            ev.witness_skipped, ev.other_failed, ev.other_errored,
            ev.attributed_without_file) == (0, 0, 0, 0, 0, 0, 0, 0)


# Checks that evidence with no test source is recorded as not run and inconclusive.
def test_incomplete_evidence_is_recorded_as_never_launched(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    stages.verify_evidence(_block(command=f"{PYTEST} workspace/test_w.py", source=""), 1)
    ev = _rerun_event(audit)
    assert ev.ran is False and ev.outcome == "inconclusive" and "incomplete" in ev.detail


# Checks that a witness with one passing and one skipped case is recorded with those
# counts and exit code 0.
def test_mixed_passed_and_skipped_cases_reach_the_event(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    source = (
        "import pytest\n\n"
        "def test_runs():\n    assert True\n\n"
        "@pytest.mark.skip(reason='later')\n"
        "def test_later():\n    assert False\n"
    )
    outcome, _ = stages.verify_evidence(
        _block(command=f"{PYTEST} workspace/test_w.py", source=source), 1)
    ev = _rerun_event(audit)
    assert outcome == "witness_passed"
    assert ev.ran is True and ev.witness_ran is True and ev.exit_code == 0
    assert (ev.witness_cases, ev.witness_passed, ev.witness_skipped) == (2, 1, 1)
    assert ev.witness_failed == 0 and ev.attributed_without_file == 0


# Checks that a failing witness beside an unrelated failing test is recorded as one
# witness failure and one other failure.
def test_a_reproduced_witness_beside_an_unrelated_failure_reaches_the_event(config, repo, tmp_path):
    r, sha = repo
    (r / "tests" / "test_red.py").write_text("def test_red():\n    assert False\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "red")
    sha = subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
    stages, audit = _stages(config, r, sha, tmp_path)
    source = ("from src.paginate import last_page\n\n"
              "def test_partial():\n    assert last_page(10, 3) == 3\n")
    outcome, _ = stages.verify_evidence(_block(command=PYTEST, source=source), 1)
    ev = _rerun_event(audit)
    assert outcome == "reproduced"
    assert ev.witness_failed == 1 and ev.other_failed == 1 and ev.exit_code == 1


# Checks that attributed_without_file from the rerun result reaches the event. A real
# xunit1 report always carries `file`, so the count is injected at the rerun seam.
def test_fallback_attribution_is_carried_onto_the_event(config, repo, tmp_path, monkeypatch):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    fake = evidence_mod.RerunResult(
        "reproduced", "1 of 1 witness case(s) fail against this candidate, as claimed",
        exit_code=1, witness_ran=True, witness_cases=1, witness_failed=1,
        attributed_without_file=1, ran=True,
    )
    monkeypatch.setattr(evidence_mod, "rerun", lambda **kw: fake)
    outcome, _ = stages.verify_evidence(
        _block(command=f"{PYTEST} workspace/test_w.py", source="def test_a(): assert False\n"), 1)
    ev = _rerun_event(audit)
    assert outcome == "reproduced"
    assert ev.attributed_without_file == 1 and ev.ran is True and ev.witness_ran is True


# Checks that every RerunResult field except reason, output, argv, stdout and stderr
# is a field of the EvidenceRerun event.
def test_the_event_field_set_matches_the_rerun_result(config):
    import dataclasses

    # argv, stdout and stderr go to the run's `evidence_reruns.jsonl` row the
    # event names by `log_id`, not onto the event.
    counted = {f.name for f in dataclasses.fields(evidence_mod.RerunResult)} - {
        "reason", "output", "argv", "stdout", "stderr"}
    on_event = set(events.EvidenceRerun.model_fields)
    assert counted <= on_event, counted - on_event


# Checks that a witness pytest cannot collect (exit 2) is inconclusive and the event
# keeps the runner's output naming the missing module.
def test_a_run_that_did_not_complete_keeps_what_the_runner_said(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    source = "from src.no_such_module import thing\n\ndef test_w():\n    assert thing\n"
    outcome, _ = stages.verify_evidence(
        _block(command=f"{PYTEST} workspace/test_w.py", source=source), 1)
    ev = _rerun_event(audit)
    assert outcome == "inconclusive" and ev.exit_code == 2
    assert "no_such_module" in ev.output, ev.output
