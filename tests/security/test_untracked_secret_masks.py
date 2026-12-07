# tests/security/test_untracked_secret_masks.py
# Purpose: Checks which files of a target repository the sandbox masks as secret-like
#   (harness.runtime.sandbox.untracked_secret_files).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
from pathlib import Path

from harness.runtime import sandbox


# Runs git in cwd; raises CalledProcessError on failure.
def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# What the masks cover (sandbox.untracked_secret_files): untracked and ignored
# secret-like files, under the repository as written and as resolved; not a tracked one
# (it is in the working copy anyway, and an empty file would read as a change), not a
# link, and nothing at all in a repository that holds a place the sandbox runs from
# (Haskap working on its own checkout).
def test_the_masks_cover_untracked_secret_like_files_only(tmp_path):
    from harness.config import GateConfig

    repo = tmp_path / "real"
    (repo / "certs").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "certs/tracked.pem").write_text("public test certificate\n")
    (repo / ".gitignore").write_text("build/\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@example.org", "-c", "user.name=t", "commit", "-qm", "init")
    (repo / "certs/dev.key").write_text("k\n")
    (repo / "build").mkdir()
    (repo / "build/.env.production").write_text("K=v\n")
    (repo / "certs/link.key").symlink_to("dev.key")
    (repo / "README.md").write_text("plain\n")
    link = tmp_path / "via"
    link.symlink_to(repo)
    patterns = GateConfig().secret_paths
    got = {str(p) for p in sandbox.untracked_secret_files(link, patterns, keep=[tmp_path / "x"])}
    want = {str(r / f) for r in (link, repo) for f in ("certs/dev.key", "build/.env.production")}
    assert got == want, got ^ want
    # A repository that holds a place the sandbox runs from: no masks at all.
    (repo / ".venv").mkdir()
    assert sandbox.untracked_secret_files(repo, patterns, keep=[repo / ".venv"]) == []
    assert sandbox.untracked_secret_files(link, patterns, keep=[repo]) == []
