# tests/entries/test_upstream_restore.py
# Purpose: Checks restoring an entry's upstream source from its pin record (the repository
#   keeps only the record): the recorded commit is fetched (only the recorded paths for a
#   partial import) and put in place only when its tree hash is the record's; a copy that
#   is not fetched yet says so; a source served differently from the pin is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.entries import upstream
from harness.runtime.run_env import subprocess_env


def _git(cwd: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True,
                          text=True, env=subprocess_env(harness_tools=False)).stdout.strip()


@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origin"
    (repo / "pkg").mkdir(parents=True)
    (repo / "LICENSE").write_text("MIT\n")
    (repo / "pkg" / "a.py").write_text("print('a')\n")
    (repo / "docs.md").write_text("docs\n")
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    _git(repo, "config", "uploadpack.allowFilter", "true")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    return f"file://{repo}", _git(repo, "rev-parse", "HEAD")


def _pinned(tmp_path: Path, repo: str, commit: str, keep=()) -> Path:
    work = tmp_path / "fetched"
    work.mkdir()
    upstream.fetch(repo, commit, work, tuple(keep))
    upstream.write_record(work, repo=repo, commit=commit, tag="", licence="MIT",
                          imported="2026-11-14", paths=tuple(keep))
    entry = tmp_path / "upstream" / "demo"
    entry.mkdir(parents=True)
    shutil.copy2(work / upstream.RECORD, entry / upstream.RECORD)   # the record alone
    return entry


def test_a_record_alone_is_restored_to_the_pinned_tree(tmp_path, origin):
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit)
    assert upstream.missing_source(entry)
    assert "not fetched yet" in upstream.refusal(entry, commit)
    assert "restored" in upstream.restore(entry)
    assert upstream.refusal(entry, commit) == ""
    assert (entry / "pkg" / "a.py").read_text() == "print('a')\n"
    assert "unchanged" in upstream.restore(entry)


def test_a_partial_import_restores_only_its_paths(tmp_path, origin):
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit, keep=("LICENSE", "pkg"))
    upstream.restore(entry)
    assert (entry / "pkg" / "a.py").is_file() and not (entry / "docs.md").exists()
    assert upstream.refusal(entry, commit) == ""


def test_a_source_that_is_not_the_pinned_tree_is_refused(tmp_path, origin):
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit)
    rec = json.loads((entry / upstream.RECORD).read_text())
    rec["tree_sha256"] = "0" * 64
    (entry / upstream.RECORD).write_text(json.dumps(rec))
    with pytest.raises(ValueError, match="not the pinned tree"):
        upstream.restore(entry)
    assert upstream.missing_source(entry)        # nothing was put in place
