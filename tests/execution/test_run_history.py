# tests/execution/test_run_history.py
# Purpose: Checks that every file of a run is scanned for secrets when it is archived, and the
#   target repository and test command checks made before a run.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import archive
from tests.support import audit_fixture

# The repository checkout, and an Anthropic-shaped key for the secret scan.
ROOT = Path(__file__).resolve().parents[2]
SECRET = "sk-ant-" + "q" * 60


# Creates runs/run-hist with a finished ready_for_pr audit and two spans costing 1.25 and
#   0.75 USD.
# Returns: the run directory.
def _run_dir(tmp_path: Path) -> Path:
    d = tmp_path / "runs" / "run-hist"
    d.mkdir(parents=True)
    audit_fixture.finished(d, "ready_for_pr")
    (d / "spans.jsonl").write_text(
        json.dumps({"stage": "build", "cost_usd": 1.25, "grant_id": "grant-a"}) + "\n"
        + json.dumps({"stage": "review", "cost_usd": 0.75, "grant_id": "grant-b"}) + "\n")
    return d


# A secret in any file of the run directory makes archive_run refuse and write nothing: it scans
#   every file there, so a file needs no write path of its own.
def test_a_file_in_the_run_is_scanned_and_archived_like_any_artifact(tmp_path):
    run_dir = _run_dir(tmp_path)
    (run_dir / "notes.jsonl").write_text(
        json.dumps({"session_id": "spec-x", "objective": f"key is {SECRET}"}) + "\n")

    with pytest.raises(archive.SecretInArtifactError, match="ANTHROPIC_API_KEY"):
        archive.archive_run(runs_root=tmp_path / "runs", run_id="run-hist",
                            destination_root=tmp_path / "durable",
                            secrets={"ANTHROPIC_API_KEY": SECRET})
    assert not (tmp_path / "durable" / "run-hist").exists(), (
        "a refused archive still wrote something")


# --------------------------------------------------------------------------
# Pointing a run at another repository
# --------------------------------------------------------------------------

# A repo_path override goes into load_config before validation (model_copy would not re-run
#   the validators), so "/", which contains the snapshot root, is refused.
def test_a_repo_override_is_validated_not_just_applied(tmp_path):
    from harness.config import load_config

    inside = tmp_path / "repo"
    inside.mkdir()
    cfg = load_config(ROOT / "config/pipeline.yaml", repo_path=inside)
    assert Path(cfg.repo_path) == inside.resolve()

    # "/" contains the snapshot root, so containment must refuse it.
    with pytest.raises(ValueError, match="snapshot_root"):
        load_config(ROOT / "config/pipeline.yaml", repo_path="/")


# repo_target.check reports every problem of a target at once, each with a fix.
def test_every_problem_with_a_target_is_reported_not_just_the_first(tmp_path):
    from harness.checks import repo_target

    target = tmp_path / "notarepo"
    target.mkdir()
    problems = repo_target.check(
        repo_path=target, snapshot_root=target / "snaps",
        archive_root=tmp_path / "arch", test_command="definitely-not-a-runner",
    )
    checks = {p.check for p in problems}
    assert "repo_is_git" in checks
    assert "snapshot_root_outside_repo" in checks
    assert "test_command_runs" in checks
    assert all(p.fix for p in problems), "a problem was reported with no fix"


# A test command that does not split into shell words is a test_command_set problem with a fix,
#   not an exception.
def test_a_test_command_that_is_not_shell_words_is_a_problem_not_an_error(tmp_path):
    from harness.checks import repo_target

    problems = repo_target.check(repo_path=tmp_path, snapshot_root=tmp_path.parent / "s",
                                 archive_root=tmp_path.parent / "a",
                                 test_command="pytest -k 'unclosed", probe_runner=False)
    [p] = [p for p in problems if p.check == "test_command_set"]
    assert "unclosed" in p.detail and p.fix


# A repository with no commits is accepted: the run's working copy supplies an empty base
#   commit to diff and revert against (repo_copy).
def test_a_repo_with_no_commits_is_accepted(tmp_path):
    import subprocess

    from harness.checks import repo_target

    target = tmp_path / "fresh"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    problems = repo_target.check(
        repo_path=target, snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="python")
    assert "repo_has_a_commit" not in {p.check for p in problems}


# A subdirectory of a repository is refused, with the repository root named in the fix.
def test_a_subdirectory_of_a_repo_is_refused_with_the_root_named(tmp_path):
    import subprocess

    from harness.checks import repo_target

    target = tmp_path / "repo"
    (target / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    problems = repo_target.check(
        repo_path=target / "sub", snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="python")
    named = [p for p in problems if p.check == "repo_is_the_root"]
    assert named and str(target.resolve()) in named[0].fix


# Targeting this harness (what the shipped config's repo_path "." gives when run from this
#   checkout without --repo) is a target_is_the_harness problem unless allow_self is set.
def test_forgetting_the_repo_flag_does_not_run_against_the_harness(tmp_path):
    from harness.checks import repo_target

    problems = repo_target.check(
        repo_path=repo_target.harness_root(),
        snapshot_root=tmp_path / "s", archive_root=tmp_path / "a",
        test_command="python")
    checks = {p.check for p in problems}
    assert "target_is_the_harness" in checks

    allowed = repo_target.check(
        repo_path=repo_target.harness_root(),
        snapshot_root=tmp_path / "s", archive_root=tmp_path / "a",
        test_command="python", allow_self=True)
    assert "target_is_the_harness" not in {p.check for p in allowed}


# Another git repository is not reported as the harness.
def test_another_repository_is_never_mistaken_for_the_harness(tmp_path):
    import subprocess

    from harness.checks import repo_target

    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    problems = repo_target.check(
        repo_path=other, snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="python")
    assert "target_is_the_harness" not in {p.check for p in problems}


# load_config's test_command argument overrides the config's test command.
def test_the_test_command_can_be_named_without_editing_the_config():
    from harness.config import load_config

    cfg = load_config(ROOT / "config/pipeline.yaml", test_command="npm test")
    assert cfg.test_command == "npm test"


# The test command probed in the target is the overriding one.
def test_an_overridden_test_command_is_the_one_checked_in_the_target(tmp_path):
    import subprocess

    from harness.checks import repo_target

    target = tmp_path / "js"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    problems = repo_target.check(
        repo_path=target, snapshot_root=tmp_path / "s",
        archive_root=tmp_path / "a", test_command="definitely-not-installed x")
    runner = [p for p in problems if p.check == "test_command_runs"]
    assert runner and "definitely-not-installed" in runner[0].detail


# _config_for passes --repo and --test-command through to the loaded config; a flag dropped
#   before the loader would report success for a setting that never took effect.
def test_the_cli_threads_both_overrides_into_the_config(tmp_path):
    import argparse
    import subprocess

    from harness.cli import _config_for

    target = tmp_path / "elsewhere"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)

    args = argparse.Namespace(
        config=str(ROOT / "config/pipeline.yaml"),
        repo=str(target), test_command="npm test")
    cfg = _config_for(args)
    assert Path(cfg.repo_path) == target.resolve()
    assert cfg.test_command == "npm test"


# --tickets-root is a global option, given before the command, that the UI receives (run,
#   spec and resume did too until M13 S5).
@pytest.mark.parametrize("argv", [["ui"]])
def test_every_command_that_reads_tickets_can_find_them(argv):
    from harness.cli import build_parser

    parsed = build_parser().parse_args(["--tickets-root", "/elsewhere", *argv])
    assert parsed.tickets_root == "/elsewhere"

# harness.config.harness_root equals pathguard's own root, and repo_target uses the same
#   function. pathguard computes the root to put it on sys.path, which makes `harness` importable,
#   so it cannot import the shared one; this test ties the two (as tests/storage/test_archive.py
#   does for ARCHIVE_MARKER).
def test_one_definition_of_the_harness_root():
    from harness.checks.repo_target import harness_root as via_repo_target
    from harness.config import harness_root
    from harness.runtime import pathguard

    assert harness_root() == pathguard._REPO_ROOT
    assert via_repo_target is harness_root, (
        "repo_target derives the root again instead of using the one definition")


# test_command has no default in harness/config.py (read from its syntax tree) and is declared
#   in config/pipeline.yaml, so the two files cannot disagree.
def test_the_test_command_is_declared_in_one_place():
    import ast

    src = (ROOT / "harness/config.py").read_text()
    field = next(
        n for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.AnnAssign)
        and getattr(n.target, "id", "") == "test_command")
    assert field.value is None, (
        "test_command has a default in config.py as well as a value in "
        "config/pipeline.yaml")

    import yaml
    raw = yaml.safe_load((ROOT / "config/pipeline.yaml").read_text())
    assert "test_command" in raw, "nothing declares test_command"


# The probe looks past leading VAR=value assignments to the runner, since the suite runs as
#   `/bin/sh -c <test_command>` (a src-layout project needs `PYTHONPATH=src python -m pytest`);
#   an unknown runner after them is still a problem.
def test_a_test_command_with_leading_shell_assignments_is_probed_by_its_runner(tmp_path):
    import subprocess

    from harness.checks import repo_target

    target = tmp_path / "repo"
    target.mkdir()
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    (target / "f").write_text("x")
    subprocess.run(["git", "-C", str(target), "add", "f"], check=True)
    subprocess.run(["git", "-C", str(target), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-qm", "c"], check=True)
    ok = repo_target.check(repo_path=target, snapshot_root=tmp_path / "s",
                           archive_root=tmp_path / "a",
                           test_command="PYTHONPATH=src LC_ALL=C python -m pytest -q tests")
    assert "test_command_runs" not in {p.check for p in ok}, [p.detail for p in ok]
    bad = repo_target.check(repo_path=target, snapshot_root=tmp_path / "s",
                            archive_root=tmp_path / "a",
                            test_command="PYTHONPATH=src definitely-not-a-runner")
    assert "test_command_runs" in {p.check for p in bad}
