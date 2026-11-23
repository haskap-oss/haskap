# tests/entries/test_upstream_restore.py
# Purpose: Checks restoring an entry's upstream source from its pin record (the repository
#   keeps only the record): the recorded commit is fetched (only the recorded paths for a
#   partial import) and put in place only when its tree hash is the record's; a copy that
#   is not fetched yet says so; a source served differently from the pin is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import errno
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
    entry = tmp_path / "catalog_upstream" / "demo"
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


def test_a_folder_rename_that_answers_exdev_is_done_by_copying(tmp_path, origin, monkeypatch):
    # Overlayfs answers EXDEV when a folder from an image's lower layer is renamed (a checkout
    # inside a container): the restore still puts the pinned tree in place.
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit)
    real = Path.rename

    def no_folder_renames(self, target):
        if self.is_dir():
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", no_folder_renames)
    assert "restored" in upstream.restore(entry)
    assert upstream.refusal(entry, commit) == ""
    assert not entry.with_name("demo.replaced").exists()
    assert not entry.with_name("demo.restoring").exists()


def test_move_dir_raises_other_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        upstream.move_dir(tmp_path / "absent", tmp_path / "there")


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


def test_a_system_source_is_checked_but_need_not_be_fetched(tmp_path, origin):
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit)
    co = tmp_path / "co"
    sys_src = co / upstream.SYSTEM / "demo"
    sys_src.parent.mkdir(parents=True)
    shutil.copytree(entry, sys_src)
    [(line, ok)] = upstream.system_check(co)
    assert ok and "not fetched" in line and "--system demo" in line
    upstream.restore(sys_src)
    [(line, ok)] = upstream.system_check(co)
    assert ok and "unchanged" in line
    (sys_src / "pkg" / "a.py").write_text("print('edited')\n")
    [(line, ok)] = upstream.system_check(co)
    assert not ok and "changed since it was imported" in line


def test_the_checkout_s_system_sources_are_well_formed_and_not_entries():
    root = Path(__file__).resolve().parents[2]
    system = {p.name for p in (root / upstream.SYSTEM).iterdir() if p.is_dir()}
    catalog = {p.name for p in (root / upstream.CATALOG).iterdir() if p.is_dir()}
    assert {"sherpa-onnx", "langgraph", "langmem", "ffmpeg", "incus", "ansible-core",
            "openhands-sdk"} <= system
    assert not system & catalog
    for name in system:
        rec = upstream.read_record(root / upstream.SYSTEM / name)
        assert rec["repo"].startswith("https://") and len(rec["commit"]) == 40
    assert all(ok for _line, ok in upstream.system_check(root))


# The OpenHands SDK is installed from its pinned copy (system_upstream/openhands-sdk), built
# from a copy of it by ./setup.sh: the installed modules are the pinned tree's files, and the
# pinned tree itself is not where Python imports them from (nothing is written into it).
def test_the_openhands_sdk_is_installed_from_its_pinned_copy_which_stays_unchanged():
    import openhands.sdk
    import openhands.tools

    root = Path(__file__).resolve().parents[2]
    sdk = root / upstream.SYSTEM / "openhands-sdk"
    for module, package in ((openhands.sdk, "openhands-sdk"), (openhands.tools, "openhands-tools")):
        installed = Path(module.__file__).resolve()
        assert not installed.is_relative_to(sdk.resolve()), installed
        pinned = sdk / package / "openhands" / installed.parent.name / "__init__.py"
        assert installed.read_bytes() == pinned.read_bytes(), installed
    assert upstream.refusal(sdk, upstream.read_record(sdk)["commit"]) == ""
