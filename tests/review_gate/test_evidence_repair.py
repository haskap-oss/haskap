# tests/review_gate/test_evidence_repair.py
# Purpose: Checks the bounded repair of a block's evidence before the re-run
#   (harness.decide.evidence.repair_evidence): each rule fills one empty or refused
#   field, is named in the recorded repairs, and never invents a witness.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A block nothing can repair stays inconclusive; no repair can produce a pass. The
# second half runs the repairs through the real make_stages closure and reads the
# evidence_rerun event.

from __future__ import annotations

import subprocess
import sys

import pytest

from harness.agents.sdk_stages import make_stages
from harness.decide.evidence import Evidence, repair_evidence, rerun
from harness.models import Approach, EvidenceRecord, ReviewVerdict, Role, Verdict
from harness.record import events
from harness.record.audit import AuditLog

WITNESS = ("from src.paginate import last_page\n\n"
           "def test_partial():\n    assert last_page(10, 3) == 3\n")


# Provides a reviewer snapshot directory holding the witness at workspace/test_w.py.
@pytest.fixture
def reviewer_snapshot(tmp_path):
    s = tmp_path / "snapshots" / "candidate-a-security_reviewer"
    (s / "workspace").mkdir(parents=True)
    (s / "workspace" / "test_w.py").write_text(WITNESS)
    return s


# Returns complete Evidence for the witness; `kw` replaces fields.
def _ev(**kw):
    base = {"claim": "c", "test_path": "workspace/test_w.py",
            "command": f"{sys.executable} -m pytest -q workspace/test_w.py",
            "observed": "o", "test_source": WITNESS}
    return Evidence(**{**base, **kw})


# --------------------------------------------------------------------------
# The rules, one at a time
# --------------------------------------------------------------------------

# Checks that complete evidence is returned unchanged with no repairs.
def test_a_complete_block_is_returned_unchanged_with_no_repairs(reviewer_snapshot):
    ev, repairs = repair_evidence(_ev(), reviewer_snapshot=reviewer_snapshot)
    assert ev == _ev() and repairs == ()


# Checks that an empty test_source is read from the reviewer's snapshot at test_path
# and the repair names the path.
def test_an_empty_test_source_is_read_from_the_reviewers_own_snapshot(reviewer_snapshot):
    ev, repairs = repair_evidence(_ev(test_source=""), reviewer_snapshot=reviewer_snapshot)
    assert ev.test_source == WITNESS
    assert repairs == ("test_source: read from the reviewer's snapshot at workspace/test_w.py",)


# Checks that a test_path outside the reviewer's snapshot is not read.
def test_a_test_path_outside_the_reviewers_snapshot_is_not_read(reviewer_snapshot, tmp_path):
    outside = tmp_path / "elsewhere.py"
    outside.write_text("def test_x(): assert False\n")
    ev, repairs = repair_evidence(_ev(test_source="", test_path=str(outside)),
                                  reviewer_snapshot=reviewer_snapshot)
    assert ev.test_source == "" and not any(r.startswith("test_source") for r in repairs)


# Checks that a script, heredoc, `python -c` or empty command is replaced by
# `python -m pytest -q <test_path>`, which the runner starts with the running
# interpreter.
@pytest.mark.parametrize("bad", [
    "python workspace/test_w.py",
    "python - <<'PY'\nfrom src.paginate import last_page\nassert last_page(10, 3) == 3\nPY",
    'python3 -c "from src.paginate import last_page; assert last_page(10,3)==3"',
    "",
])
def test_a_refused_or_empty_command_becomes_a_pytest_invocation_of_the_witness(reviewer_snapshot, bad):
    ev, repairs = repair_evidence(_ev(command=bad), reviewer_snapshot=reviewer_snapshot)
    # The literal `python`; the runner rewrites it to the running interpreter.
    assert ev.command == "python -m pytest -q workspace/test_w.py"
    from harness.decide.evidence import runner_argv
    assert runner_argv(ev.command)[0] == sys.executable
    assert any(r.startswith("command: constructed pytest invocation") for r in repairs)


# Checks that no command is constructed when test_path is empty or not a .py file.
def test_a_command_is_not_constructed_without_a_python_test_path(reviewer_snapshot):
    ev, repairs = repair_evidence(_ev(command="python x.py", test_path=""),
                                  reviewer_snapshot=reviewer_snapshot)
    assert ev.command == "python x.py" and repairs == ()
    ev, repairs = repair_evidence(_ev(command="python x.py", test_path="notes.txt"),
                                  reviewer_snapshot=reviewer_snapshot)
    assert ev.command == "python x.py" and not any(r.startswith("command") for r in repairs)


# Checks that an empty claim takes the first non-empty line of the reasoning.
def test_an_empty_claim_is_taken_from_the_reasoning(reviewer_snapshot):
    ev, repairs = repair_evidence(
        _ev(claim=""), reviewer_snapshot=reviewer_snapshot,
        reasoning="\n\nlast_page is off by one for partial pages.\nMore detail follows.")
    assert ev.claim == "last_page is off by one for partial pages."
    assert [r for r in repairs if r.startswith("claim:")], repairs


# Checks that an empty claim stays empty when the reasoning is empty too.
def test_an_empty_claim_with_empty_reasoning_stays_empty(reviewer_snapshot):
    ev, repairs = repair_evidence(_ev(claim=""), reviewer_snapshot=reviewer_snapshot, reasoning="")
    assert ev.claim == "" and not any(r.startswith("claim") for r in repairs)


# Checks that an empty observed becomes "(not reported)" and is named as a repair.
def test_empty_observed_is_marked_not_reported(reviewer_snapshot):
    ev, repairs = repair_evidence(_ev(observed=""), reviewer_snapshot=reviewer_snapshot)
    assert ev.observed == "(not reported)" and [r for r in repairs if r.startswith("observed:")]


# Checks that evidence without a test path gets only the claim repair and its re-run
# stays inconclusive.
def test_no_test_path_means_nothing_can_be_repaired(reviewer_snapshot):
    ev, repairs = repair_evidence(
        Evidence(claim="", test_path="", command="python x.py", observed="", test_source=""),
        reviewer_snapshot=reviewer_snapshot, reasoning="something is wrong")
    assert ev.test_path == "" and ev.test_source == "" and ev.command == "python x.py"
    assert repairs == ("claim: taken from the first line of the reviewer's reasoning",)
    assert rerun(evidence=ev, clean_snapshot=reviewer_snapshot).outcome == "inconclusive"


# --------------------------------------------------------------------------
# Through the real stage, onto the record
# --------------------------------------------------------------------------

# Runs `git -C cwd args...`. Errors: CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Provides a committed repository whose last_page has an off-by-one bug.
# Returns: (repo path, commit sha).
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "__init__.py").write_text("")
    (r / "src" / "paginate.py").write_text("def last_page(n, per):\n    return (n // per) - 1\n")
    _git(r.parent, "init", "-q", str(r)); _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t"); _git(r, "add", "-A"); _git(r, "commit", "-qm", "c")
    sha = subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"], capture_output=True,
                         text=True, check=True).stdout.strip()
    return r, sha


# Builds the real stages for `repo` with candidate-a recorded at `sha`.
# Returns: (stages, audit log).
def _stages(config, repo, sha, tmp_path):
    cfg = config.model_copy(update={"repo_path": repo, "snapshot_root": tmp_path / "snapshots"})
    audit = AuditLog(tmp_path / "runs", "r")
    return make_stages(config=cfg, config_path=tmp_path / "c.yaml", run_id="r", audit=audit,
                       approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
                       ticket_id="T-1", candidate_sha={"candidate-a": sha}), audit


# Returns a security reviewer's block on candidate-a with empty claim, observed and
# source and a script command; `ev` replaces evidence fields.
def _block(**ev):
    base = {"claim": "", "test_path": "workspace/test_w.py",
            "command": "python workspace/test_w.py", "observed": "", "test_source": ""}
    return ReviewVerdict(
        role=Role.SECURITY_REVIEWER, verdict=Verdict.BLOCK,
        reasoning="last_page is off by one; see my test.\nDetails.", model="m", family="f",
        diff_sha256="abc", candidate_id="candidate-a",
        evidence=EvidenceRecord(**{**base, **ev}),
    )


# Returns the single evidence_rerun event in `audit`.
# Errors: AssertionError when there is not exactly one.
def _event(audit):
    reruns = [e for e in (events.parse(x) for x in audit.entries())
              if isinstance(e, events.EvidenceRerun)]
    assert len(reruns) == 1
    return reruns[0]


# Checks that a block with an empty claim, a script command and no pasted source, but
# a witness file in the reviewer's snapshot, is repaired four ways, reproduces, and
# the repairs are on the event and in its detail.
def test_a_baseline_shaped_block_is_repaired_reproduced_and_the_repairs_recorded(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    # In the run's own folder of the snapshot root (run id "r", as _stages makes it).
    reviewer_snap = tmp_path / "snapshots" / "r" / "candidate-a-security_reviewer" / "workspace"
    reviewer_snap.mkdir(parents=True)
    (reviewer_snap / "test_w.py").write_text(WITNESS)
    outcome, detail = stages.verify_evidence(_block(), 1)
    ev = _event(audit)
    assert outcome == "reproduced", detail
    assert ev.ran is True and ev.witness_ran is True and ev.witness_failed == 1
    assert len(ev.repairs) == 4
    assert any(x.startswith("test_source: read from") for x in ev.repairs)
    assert any(x.startswith("command: constructed") for x in ev.repairs)
    assert any(x.startswith("claim: taken") for x in ev.repairs)
    assert any(x.startswith("observed: not reported") for x in ev.repairs)
    assert ev.repairs and all(r in ev.detail for r in ev.repairs), "the repairs are on the record"


# Checks that a block with no test path stays inconclusive, launches nothing, and
# records only the claim repair.
def test_a_block_with_no_witness_anywhere_stays_inconclusive_and_never_launches(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    outcome, _detail = stages.verify_evidence(_block(test_path=""), 1)
    ev = _event(audit)
    assert outcome == "inconclusive" and ev.ran is False and ev.witness_ran is False
    assert ev.repairs == ["claim: taken from the first line of the reviewer's reasoning"]


# Checks that verify_evidence leaves the verdict's own evidence as the reviewer gave it
# (empty claim and source, the script command).
def test_the_original_block_is_preserved_on_the_verdict(config, repo, tmp_path):
    r, sha = repo
    stages, _audit = _stages(config, r, sha, tmp_path)
    v = _block()
    stages.verify_evidence(v, 1)
    assert v.evidence.claim == "" and v.evidence.command == "python workspace/test_w.py"
    assert v.evidence.test_source == ""


# Checks that the constructed command runs the current interpreter even when its name
# is not python/python3 or its path contains a space.
@pytest.mark.parametrize("interpreter", ["/opt/py/bin/python3.12", "/home/a b/venv/bin/python"])
def test_a_constructed_command_runs_whatever_the_interpreter_is_called(interpreter, monkeypatch,
                                                                      reviewer_snapshot):
    from harness.decide.evidence import runner_argv

    monkeypatch.setattr(sys, "executable", interpreter)
    ev, _ = repair_evidence(_ev(command=""), reviewer_snapshot=reviewer_snapshot)
    argv = runner_argv(ev.command)
    assert argv[0] == interpreter and argv[1:3] == ["-m", "pytest"]
    assert runner_argv("python3.12 -m pytest -q x.py")[1:3] == ["-m", "pytest"]
