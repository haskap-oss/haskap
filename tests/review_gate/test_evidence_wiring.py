# tests/review_gate/test_evidence_wiring.py
# Purpose: Checks that the evidence re-run of a block verdict addresses the candidate's
#   recorded commit, never the repository HEAD: without a recorded commit it is
#   inconclusive, and a snapshot of a recorded commit is the candidate tree.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The re-run is driven through the real make_stages closure (stages.verify_evidence).

from __future__ import annotations

import subprocess

import pytest

from harness.agents.sdk_stages import make_stages
from harness.models import Approach, EvidenceRecord, ReviewVerdict, Role, Verdict
from harness.record.audit import AuditLog


# Runs `git -C cwd args...`. Errors: CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Provides a git repository with one base commit holding src/app.py (VALUE = 'base')
# and no MARKER file.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "__init__.py").write_text("")
    (r / "src" / "app.py").write_text("VALUE = 'base'\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# Commits a candidate (VALUE = 'candidate' and a MARKER file), then resets the branch
# back to the base so HEAD no longer shows the candidate.
# Returns: the candidate commit's sha.
def _candidate_commit(repo) -> str:
    (repo / "src" / "app.py").write_text("VALUE = 'candidate'\n")
    (repo / "MARKER").write_text("only on the candidate\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "candidate")
    out = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    )
    sha = out.stdout.strip()
    # Move the branch back so repo HEAD is the base again: if the re-run used
    # HEAD instead of the recorded sha, it would see the base tree.
    _git(repo, "reset", "--hard", "HEAD~1")
    return sha


# Builds the real review stages for `repo`, with snapshots under tmp_path; candidate_sha
# records commits as the build stage would.
# Returns: (config, stages).
def _stages(config, repo, tmp_path, candidate_sha=None):
    cfg = config.model_copy(
        update={"repo_path": repo, "snapshot_root": tmp_path / "snapshots"}
    )
    return cfg, make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="r",
        audit=AuditLog(tmp_path / "runs", "r"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
        ticket_id="T-1", candidate_sha=candidate_sha,
    )


# Returns a security reviewer's block verdict for `candidate_id` whose evidence test
# source is `source`.
def _verdict(candidate_id: str, source: str) -> ReviewVerdict:
    return ReviewVerdict(
        role=Role.SECURITY_REVIEWER, verdict=Verdict.BLOCK, reasoning="r",
        model="m", family="f", diff_sha256="abc", candidate_id=candidate_id,
        evidence=EvidenceRecord(
            claim="c", test_path="test_ev.py", command="python -m pytest -q test_ev.py",
            observed="failed", test_source=source,
        ),
    )


# Checks that a block verdict for a candidate with no recorded commit is inconclusive
# ("no commit recorded") instead of being re-run against HEAD, and that with the commit
# recorded the witness is re-run on the candidate's tree: a witness that needs the
# candidate's MARKER passes (on HEAD it would fail), one that needs it absent reproduces.
def test_evidence_reruns_against_the_candidate_commit(config, repo, tmp_path):
    sha = _candidate_commit(repo)
    _, stages = _stages(config, repo, tmp_path)
    # In a real run build_stage records the candidate's sha. Nothing has been
    # built here, so the closure holds no sha for this candidate.
    verdict = _verdict(
        "candidate-a",
        "import os\n\ndef test_marker():\n    assert os.path.exists('MARKER')\n",
    )
    # Without a recorded commit the re-run must refuse rather than use HEAD.
    outcome, detail = stages.verify_evidence(verdict, 1)
    assert outcome == "inconclusive"
    assert "no commit recorded" in detail, detail
    _, recorded = _stages(config, repo, tmp_path / "recorded", candidate_sha={"candidate-a": sha})
    outcome, detail = recorded.verify_evidence(verdict, 1)
    assert outcome == "witness_passed", (outcome, detail)
    absent = _verdict(
        "candidate-a",
        "import os\n\ndef test_marker():\n    assert not os.path.exists('MARKER')\n",
    )
    assert recorded.verify_evidence(absent, 1)[0] == "reproduced"


# Checks that snapshot.create exports the given candidate commit (MARKER present) even
# though HEAD is the base.
def test_with_a_recorded_commit_the_snapshot_is_the_candidate_tree(
    config, repo, tmp_path
):
    sha = _candidate_commit(repo)
    from harness.review import snapshot as snapshot_mod

    snap = snapshot_mod.create(
        repo=repo, sha=sha, candidate_id="candidate-a", reviewer_slot="probe",
        root=tmp_path / "snapshots", forbidden_tokens=[],
    )
    # The candidate commit is what gets exported, not repo HEAD (now base).
    assert (snap.path / "MARKER").exists()
    assert "candidate" in (snap.path / "src" / "app.py").read_text()
    snap.cleanup()


# Checks that a verdict with an empty candidate_id is inconclusive instead of being
# re-run against the wrong tree.
def test_a_verdict_without_a_candidate_id_is_refused(config, repo, tmp_path):
    _candidate_commit(repo)
    _, stages = _stages(config, repo, tmp_path)
    outcome, detail = stages.verify_evidence(_verdict("", "def test(): pass\n"), 1)
    assert outcome == "inconclusive"
    assert "no commit recorded" in detail

