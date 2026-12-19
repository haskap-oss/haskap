# tests/storage/test_archive.py
# Purpose: Checks where the configuration may keep Haskap's data: never an archive root inside
#   the repository, and Haskap's data inside it only while git ignores it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest


# Checks that a config whose archive_root is inside repo_path is rejected (ValueError
#   "inside repo_path").
def test_archive_root_must_not_be_inside_the_repo(config, tmp_path):
    with pytest.raises(ValueError, match="inside repo_path"):
        type(config).model_validate({
            **config.model_dump(),
            "repo_path": tmp_path,
            "archive_root": tmp_path / "archived",
        })


# Checks that an archive in the checkout's haskap-data is allowed only while the checkout's
#   .gitignore excludes that folder, and any other place inside the repository is refused.
def test_haskap_data_inside_the_repo_is_allowed_only_while_git_ignores_it(
        config, tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    home = repo / "haskap-data"
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))

    # Returns: the config validated with repo as repo_path and archive_root.
    # Errors: Raises ValueError through model validation.
    def load(archive_root):
        return type(config).model_validate({**config.model_dump(), "repo_path": repo,
                                            "archive_root": archive_root})

    with pytest.raises(ValueError, match="inside repo_path"):
        load(home / "runs-archive")
    (repo / ".gitignore").write_text("/haskap-data/\n", encoding="utf-8")
    assert load(home / "runs-archive").resolved_archive_root == home / "runs-archive"
    with pytest.raises(ValueError, match="inside repo_path"):
        load(repo / "archived")


# Checks that in an unpacked release (not a git repository) the data folder inside it may
#   hold the archive, while any other place inside it is refused.
def test_haskap_data_inside_an_unpacked_release_archive_is_allowed(config, tmp_path, monkeypatch):
    repo = tmp_path / "haskap"
    repo.mkdir()
    home = repo / "haskap-data"
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))

    # Returns: the config validated with repo as repo_path and archive_root.
    # Errors: Raises ValueError through model validation.
    def load(archive_root):
        return type(config).model_validate({**config.model_dump(), "repo_path": repo,
                                            "archive_root": archive_root})

    assert load(home / "runs-archive").resolved_archive_root == home / "runs-archive"
    with pytest.raises(ValueError, match="inside repo_path"):
        load(repo / "archived")


# --------------------------------------------------------------------------
# The archive records its own archival, durably
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# The archived copy carries the run's verdict on itself
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Secrets we were never configured with
# --------------------------------------------------------------------------
# The identity check knows our provider values and nothing else. The spec agent
# reads the repository under maintenance and can quote it into a ticket, and
# tickets and transcripts are archived: a committed secrets file, a private key
# in fixtures or credentials in test data would be copied into the archive
# unnoticed. "Not our key" is not "not a secret".


