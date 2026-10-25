# tests/execution/test_resume_keeps_its_repository.py
# Purpose: Checks that resuming a run with no work in its copy is refused against any repository
#   other than the one the run was made from.
# Used by: pytest (scripts/run_tests.py collects it).
# A run that stopped before any candidate holds no work in its copy, so any copy of its
# repository will do; another repository will not, because the page's target may have
# changed since and the resume would build the task on the wrong code. The refusal names
# the repository to resume with.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from harness import cli
from harness.config import load_config

ROOT = Path(__file__).resolve().parents[2]


# Creates `path` and initialises an empty git repository in it.
def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


# A run whose audit records only a working copy (no candidates) is refused for another
# repository, with a reason naming the original, and accepted for the original with no copy.
def test_a_run_without_candidates_resumes_only_on_the_repository_it_was_made_from(tmp_path):
    made_from, other = _repo(tmp_path / "made-from"), _repo(tmp_path / "other")
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={
        "runs_root": tmp_path / "runs", "copy_root": tmp_path / "copies"})
    run = tmp_path / "runs" / "run-stopped"
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps({
        "event": "working_copy", "path": str(tmp_path / "copies" / "x"), "origin": str(made_from),
        "base_sha": "a" * 40, "reused": False}) + "\n")
    why, where = cli._resume_copy(config, "run-stopped", other.resolve())
    assert "was made from" in why and str(made_from) in why and where is None
    assert cli._resume_copy(config, "run-stopped", made_from.resolve()) == ("", None)
