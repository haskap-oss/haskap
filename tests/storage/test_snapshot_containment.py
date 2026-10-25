# tests/storage/test_snapshot_containment.py
# Purpose: Checks that a reviewer's snapshot is contained, not only sanitized: it lies
#   outside every git tree (no enclosing repository's history), the path guard denies reads
#   above it, the scrub redacts planted tokens in place, and each reviewer has its own
#   workspace.
# Used by: pytest (scripts/run_tests.py collects it).
# Git resolves a repository by walking upwards, so a snapshot inside any git tree answers
#   git log from the enclosing repository; with repo_path "." that is the repository under
#   review, whose branches are the competing candidates. Two failures need two fixes:
#   attribution (git log inside the snapshot) is stopped by placing snapshots outside every
#   git tree; source disclosure (reading ../../../harness/decide/gate.py is a plain file
#   read) is stopped by the PreToolUse path guard denying path escapes.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.config import load_config

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ("config/pipeline.yaml", "config/example-scratch.yaml")


# Checks for each shipped config that the snapshot root is not inside the repository under
#   review.
@pytest.mark.parametrize("config_name", CONFIGS)
def test_snapshot_root_is_not_inside_the_repo_under_review(config_name):
    config = load_config(ROOT / config_name)
    snapshots = config.resolved_snapshot_root.resolve()
    repo = Path(config.repo_path).resolve()
    assert snapshots != repo and repo not in snapshots.parents, (
        f"{config_name}: snapshots at {snapshots} are inside the repo under "
        f"review at {repo}; `git log` from a snapshot lists every candidate"
    )


# Checks for each shipped config that the snapshot root is not inside the harness source
#   tree, so a reviewer cannot read the rules it is judged by.
@pytest.mark.parametrize("config_name", CONFIGS)
def test_snapshot_root_is_not_inside_the_harness_source_tree(config_name):
    config = load_config(ROOT / config_name)
    snapshots = config.resolved_snapshot_root.resolve()
    assert snapshots != ROOT and ROOT not in snapshots.parents, (
        f"{config_name}: snapshots at {snapshots} are inside the harness tree "
        f"at {ROOT}; a reviewer with a shell could read gate.py and blind.py"
    )


# Checks that validating a config whose snapshot root is inside repo_path raises ValueError
#   ("inside repo_path"), starting from the valid config fixture.
def test_a_config_placing_snapshots_inside_the_repo_is_rejected(config, tmp_path):
    with pytest.raises(ValueError, match="inside repo_path"):
        config.model_copy(
            update={"repo_path": tmp_path, "snapshot_root": tmp_path / "snaps"}
        ).model_validate(
            {
                **config.model_dump(),
                "repo_path": tmp_path,
                "snapshot_root": tmp_path / "snaps",
            }
        )


# Checks that a snapshot created outside the repository has no .git and git finds no
#   repository from inside it.
def test_git_cannot_resolve_a_repository_inside_a_snapshot(tmp_path):
    from harness.review import snapshot as snapshot_mod

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], check=True, capture_output=True)

    out = tmp_path / "elsewhere" / "snaps"
    snap = snapshot_mod.create(
        repo=repo, sha="HEAD", candidate_id="candidate-a",
        reviewer_slot="security_reviewer", root=out, forbidden_tokens=[],
    )
    assert not (snap.path / ".git").exists()
    proc = subprocess.run(
        ["git", "-C", str(snap.path), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode != 0, (
        f"git resolved a repository from inside the snapshot: {proc.stdout.strip()}"
    )


# Runs the path guard hook (python -m harness.runtime.pathguard) on a tool input with
#   sandbox as its root and cwd as the working directory.
# Returns: (exit code, stdout).
def _hook(tool_input: dict, sandbox: Path, cwd: Path) -> tuple[int, str]:
    env = dict(
        os.environ,
        HARNESS_CONFIG=str(ROOT / "config/example-scratch.yaml"),
        HARNESS_SANDBOX_ROOT=str(sandbox),
    )
    proc = subprocess.run(
        [sys.executable, "-m", "harness.runtime.pathguard"],
        input=json.dumps({"tool_input": tool_input, "working_dir": str(cwd)}),
        capture_output=True, text=True, env=env, cwd=str(ROOT), check=False,
    )
    return proc.returncode, proc.stdout


# Checks that the hook denies (exit 2, "escapes the sandbox") a command reading a file above
#   the snapshot.
def test_the_hook_denies_reading_above_the_snapshot(tmp_path):
    sandbox = tmp_path / "snap"
    (sandbox / "src").mkdir(parents=True)
    code, out = _hook(
        {"command": "cat ../../../harness/decide/gate.py"}, sandbox, sandbox
    )
    assert code == 2, out
    assert "escapes the sandbox" in out


# Checks that the hook allows running the tests inside the snapshot.
def test_the_hook_allows_ordinary_work_inside_the_snapshot(tmp_path):
    sandbox = tmp_path / "snap"
    (sandbox / "tests").mkdir(parents=True)
    code, out = _hook(
        {"command": "python -m pytest -q tests/test_stats.py"}, sandbox, sandbox
    )
    assert code == 0, out


# ------------------------------------------------------------ the scrub itself
# These plant a forbidden token deliberately, so the redaction path that makes
# reviews blind is exercised rather than merely present: ordinary repositories
# rarely contain one.

# Returns: a git repository in tmp_path with one commit holding content at name.
def _repo_with(tmp_path: Path, content: str, name: str = "src/a.py") -> Path:
    repo = tmp_path / "repo"
    (repo / Path(name).parent).mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(content)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-qm", "init"], check=True, capture_output=True,
    )
    return repo


# Checks that a planted builder id is replaced by REDACTED, counted as one scrubbed file,
#   and the snapshot verifies.
def test_a_planted_builder_id_is_redacted_from_the_snapshot(tmp_path):
    from harness.review import snapshot as snapshot_mod

    repo = _repo_with(tmp_path, "# written by builder-google\nx = 1\n")
    snap = snapshot_mod.create(
        repo=repo, sha="HEAD", candidate_id="candidate-a",
        reviewer_slot="security_reviewer", root=tmp_path / "out",
        forbidden_tokens=["builder-google", "gemini/gemini-3.1-pro-preview"],
    )
    body = (snap.path / "src" / "a.py").read_text()
    assert "builder-google" not in body
    assert "REDACTED" in body
    assert snap.files_scrubbed == 1 and snap.verified


# Checks that a planted model reference and provider name are removed from the snapshot.
def test_a_planted_model_name_is_redacted_from_the_snapshot(tmp_path):
    from harness.review import snapshot as snapshot_mod

    repo = _repo_with(tmp_path, 'MODEL = "anthropic/claude-opus-4-5"\n')
    snap = snapshot_mod.create(
        repo=repo, sha="HEAD", candidate_id="candidate-b",
        reviewer_slot="architecture_reviewer", root=tmp_path / "out",
        forbidden_tokens=["anthropic/claude-opus-4-5", "anthropic"],
    )
    assert "anthropic" not in (snap.path / "src" / "a.py").read_text().lower()


# Checks that a forbidden token in a file name makes snapshot creation raise, so no
#   identifying snapshot is shipped.
def test_a_token_surviving_in_a_filename_fails_the_run(tmp_path):
    from harness.review import snapshot as snapshot_mod

    repo = _repo_with(tmp_path, "x = 1\n", name="src/builder-google-notes.py")
    with pytest.raises(Exception, match="(?i)builder-google|survive"):
        snapshot_mod.create(
            repo=repo, sha="HEAD", candidate_id="candidate-c",
            reviewer_slot="security_reviewer", root=tmp_path / "out",
            forbidden_tokens=["builder-google"],
        )


# Checks that _scrub_text keeps every line, leaves ordinary source such as model keys alone,
#   and replaces attribution lines in place with "[attribution redacted]".
def test_the_scrub_redacts_in_place_and_never_deletes_a_line(tmp_path):
    from harness.review.snapshot import _scrub_text

    source = (
        'roles:\n'
        '  planner:\n'
        '    model: "some/model-name"\n'
        '    temperature: 0.2\n'
        '# Auto-generated by protoc\n'
        'Co-Authored-By: Someone <x@y>\n'
    )
    out = _scrub_text(source, [])
    assert len(out.splitlines()) == len(source.splitlines()), "a line was dropped"
    # Untouched: these are ordinary source, not attribution.
    assert '    model: "some/model-name"' in out
    assert "  planner:" in out
    # Redacted in place, leaving the line structurally intact.
    assert "Co-Authored-By" not in out
    assert "[attribution redacted]" in out


# ------------------------------------------------------------ agent workspace
# A reviewer constructing evidence must write its test somewhere, so each
# snapshot has a named workspace of its own.

# Checks that each reviewer slot's snapshot has its own workspace directory under its own
#   root.
def test_each_reviewer_gets_its_own_workspace(tmp_path):
    from harness.review import snapshot as snapshot_mod

    repo = _repo_with(tmp_path, "x = 1\n")
    snaps = tmp_path / "out"
    a = snapshot_mod.create(repo=repo, sha="HEAD", candidate_id="candidate-a",
                            reviewer_slot="security_reviewer", root=snaps,
                            forbidden_tokens=[])
    b = snapshot_mod.create(repo=repo, sha="HEAD", candidate_id="candidate-a",
                            reviewer_slot="architecture_reviewer", root=snaps,
                            forbidden_tokens=[])
    assert (a.path / "workspace").is_dir()
    assert (b.path / "workspace").is_dir()
    assert a.path != b.path, "two reviewers must not share a root"


# Checks that the hook denies reading another reviewer's workspace and allows writing to its
#   own.
def test_a_reviewer_cannot_reach_another_reviewers_workspace(tmp_path):
    from harness.review import snapshot as snapshot_mod

    repo = _repo_with(tmp_path, "x = 1\n")
    snaps = tmp_path / "out"
    mine = snapshot_mod.create(repo=repo, sha="HEAD", candidate_id="candidate-a",
                               reviewer_slot="security_reviewer", root=snaps,
                               forbidden_tokens=[])
    theirs = snapshot_mod.create(repo=repo, sha="HEAD", candidate_id="candidate-a",
                                 reviewer_slot="architecture_reviewer", root=snaps,
                                 forbidden_tokens=[])
    (theirs.path / "workspace" / "secret.py").write_text("leak = 1\n")

    code, out = _hook({"command": f"cat {theirs.path}/workspace/secret.py"},
                      mine.path, mine.path)
    assert code == 2, out
    assert "escapes the sandbox" in out

    # ...while its own workspace is writable.
    ok, _ = _hook({"command": "echo x > workspace/mine.py"}, mine.path, mine.path)
    assert ok == 0


# Checks that the workspace is created empty after the scrub and does not change
#   files_scrubbed.
def test_the_workspace_is_empty_and_not_scrubbed(tmp_path):
    from harness.review import snapshot as snapshot_mod

    repo = _repo_with(tmp_path, "# written by builder-google\nx = 1\n")
    snap = snapshot_mod.create(repo=repo, sha="HEAD", candidate_id="candidate-a",
                               reviewer_slot="security_reviewer",
                               root=tmp_path / "out",
                               forbidden_tokens=["builder-google"])
    assert list((snap.path / "workspace").iterdir()) == []
    assert snap.files_scrubbed == 1 and snap.verified
