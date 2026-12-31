# tests/entries/test_upstream_restore.py
# Purpose: Checks restoring an entry's upstream source from its pin record (the repository
#   keeps only the record): the recorded commit is fetched (only the recorded paths for a
#   partial import) and put in place only when its tree hash is the record's; a copy that
#   is not fetched yet says so; a source served differently from the pin is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import threading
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
    (repo / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (repo / "pkg" / "a.py").write_text("print('a')\n", encoding="utf-8")
    (repo / "docs.md").write_text("docs\n", encoding="utf-8")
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
    assert (entry / "pkg" / "a.py").read_text(encoding="utf-8") == "print('a')\n"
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
    rec = json.loads((entry / upstream.RECORD).read_text(encoding="utf-8"))
    rec["tree_sha256"] = "0" * 64
    (entry / upstream.RECORD).write_text(json.dumps(rec), encoding="utf-8")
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
    (sys_src / "pkg" / "a.py").write_text("print('edited')\n", encoding="utf-8")
    [(line, ok)] = upstream.system_check(co)
    assert not ok and "changed since it was imported" in line


def test_the_checkout_s_system_sources_are_well_formed_and_share_an_entry_s_pin():
    root = Path(__file__).resolve().parents[2]
    system = {p.name for p in (root / upstream.SYSTEM).iterdir() if (p / upstream.RECORD).exists()}
    catalog = {p.name for p in (root / upstream.CATALOG).iterdir() if p.is_dir()}
    assert {"sherpa-onnx", "langgraph", "langmem", "ffmpeg", "incus", "ansible-core"} <= system
    # One id names one pinned source: a project that is a part of Haskap and a catalog entry too is
    # at one commit of one repository in both.
    for name in system & catalog:
        ours, entry = (upstream.read_record(root / f / name) for f in (upstream.SYSTEM, upstream.CATALOG))
        assert (ours["repo"], ours["commit"]) == (entry["repo"], entry["commit"]), name
    for name in system:
        rec = upstream.read_record(root / upstream.SYSTEM / name)
        assert rec["repo"].startswith("https://") and len(rec["commit"]) == 40
    assert all(ok for _line, ok in upstream.system_check(root))


# A folder in system_upstream/ with no record (what a source that has left Haskap leaves behind:
# git tracks only the records) is not checked as a pinned source.
def test_a_system_folder_without_a_record_is_not_a_pinned_source(tmp_path):
    (tmp_path / upstream.SYSTEM / "gone" / "pkg").mkdir(parents=True)
    (tmp_path / upstream.SYSTEM / "gone" / "pkg" / "a.py").write_text("print('a')\n", encoding="utf-8")
    assert upstream.system_check(tmp_path) == []
    (tmp_path / upstream.SYSTEM / "gone" / upstream.RECORD).write_text("not json", encoding="utf-8")
    [(line, ok)] = upstream.system_check(tmp_path)
    assert not ok and "no readable upstream record" in line


def test_a_fetch_is_the_repositorys_own_checkout_whatever_this_computers_git_says(tmp_path,
                                                                                monkeypatch):
    # A repository's .gitattributes apply as its own checkout applies them (impeccable's
    # `*.cmd text eol=crlf`: its launchers have CRLF, and its pinned tree holds them so); this
    # computer's own git settings do not: Git for Windows' core.autocrlf, and Git LFS's filter
    # (which Git for Windows, and any git with git-lfs installed, runs at checkout, putting the
    # large file in place of the pointer the commit holds: vhs, HyperFrames and Roo Code were
    # refused so on Windows).
    from harness.runtime import run_env

    repo = tmp_path / "origin"
    repo.mkdir()
    (repo / ".gitattributes").write_bytes(b"*.cmd text eol=crlf\n*.bin filter=lfs\n")
    (repo / "a.txt").write_bytes(b"one\ntwo\n")
    (repo / "run.cmd").write_bytes(b"@echo off\necho hi\n")
    pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 9\n"
    (repo / "big.bin").write_bytes(pointer)
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    commit = _git(repo, "rev-parse", "HEAD")
    # This computer's git: Windows' line-end conversion on, and an LFS filter that puts the
    # large file in place of the pointer unless told to skip (as git-lfs does), required.
    real = run_env.subprocess_env
    smudge = "sh -c 'if [ -n \"$GIT_LFS_SKIP_SMUDGE\" ]; then cat; else echo the-large-file; fi'"
    monkeypatch.setattr(run_env, "subprocess_env", lambda **kw: {
        **real(**kw), "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "true",
        "GIT_CONFIG_KEY_1": "filter.lfs.smudge", "GIT_CONFIG_VALUE_1": smudge,
        "GIT_CONFIG_KEY_2": "filter.lfs.required", "GIT_CONFIG_VALUE_2": "true"})
    work = tmp_path / "fetched"
    work.mkdir()
    upstream.fetch(f"file://{repo}", commit, work)
    assert (work / "a.txt").read_bytes() == b"one\ntwo\n"
    assert (work / "run.cmd").read_bytes() == b"@echo off\r\necho hi\r\n"
    assert (work / "big.bin").read_bytes() == pointer


def test_two_restores_of_one_source_at_once(tmp_path, origin):
    # An install and scripts/upstream_restore.py restoring one source at once: one
    # fetches and swaps it in, the other waits and finds it unchanged; neither
    # deletes the other's staging.
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit)
    lines, errors = [], []

    def restore():
        try:
            lines.append(upstream.restore(entry))
        except BaseException as exc:            # noqa: BLE001 - reported below
            errors.append(exc)

    workers = [threading.Thread(target=restore) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=60)
    assert not errors and len(lines) == 2
    assert upstream.refusal(entry, commit) == ""
    assert (entry / "pkg" / "a.py").read_text() == "print('a')\n"
    assert not list(entry.parent.glob(".demo.restoring-*"))
    assert not list(entry.parent.glob(".demo.replaced-*"))


def test_a_restore_killed_between_the_moves_recovers(tmp_path, origin):
    # Killed after the old folder was renamed aside and before the staged one was
    # renamed in: the source is missing and the old folder stands beside it. The
    # next restore puts it back and goes on, instead of dying on the missing record.
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit)
    aside = entry.with_name(".demo.replaced-killed")
    shutil.copytree(entry, aside)
    shutil.rmtree(entry)
    assert "restored" in upstream.restore(entry)
    assert upstream.refusal(entry, commit) == ""
    assert not aside.exists()


def test_a_staged_tree_left_by_a_killed_restore_is_put_in_place(tmp_path, origin):
    # Killed with the checked tree staged and the old folder already gone: the
    # staged tree is the pinned source whole, so it is renamed in as it stands.
    repo, commit = origin
    entry = _pinned(tmp_path, repo, commit)
    staged = entry.with_name(".demo.restoring-killed")
    work = tmp_path / "staged-src"
    work.mkdir()
    upstream.fetch(repo, commit, work)
    shutil.copy2(entry / upstream.RECORD, work / upstream.RECORD)
    shutil.copytree(work, staged)
    shutil.rmtree(entry)
    assert "unchanged" in upstream.restore(entry)
    assert upstream.refusal(entry, commit) == ""
    assert not staged.exists()


# Before the library is built (scripts/upstream_restore.py, a maintainer's first step) Python works the tree
# hash out itself: the same, and refusing the same.
def test_the_tree_hash_is_the_same_before_the_library_is_built(tmp_path, monkeypatch):
    src = tmp_path / "src"
    (src / "pkg" / "É").mkdir(parents=True)
    for name in (upstream.RECORD, "a.py", "pkg/b", f"pkg/{upstream.RECORD}", "pkg-c", "pkg/É/日本"):
        (src / name).write_text(name, encoding="utf-8")
    (src / "pkg" / "b").chmod(0o755)
    (src / "big").write_bytes(b"x" * (1 << 20) + b"y")
    (src / "here").symlink_to("pkg")
    (src / "nowhere").symlink_to("not/there")

    def both() -> tuple:
        out = []
        for rules in (upstream._RULES, None):
            monkeypatch.setattr(upstream, "_RULES", rules)
            try:
                out.append(upstream.tree_sha256(src))
            except ValueError as exc:
                out.append(str(exc))
        monkeypatch.undo()
        return tuple(out)

    assert upstream._RULES is not None
    first, plain = both()
    assert first == plain and len(first) == 64
    (src / upstream.RECORD).write_text("another", encoding="utf-8")
    assert both() == (first, first)
    (src / "a.py").chmod(0o755)
    changed, plain = both()
    assert changed == plain != first
    os.mkfifo(src / "pkg" / "pipe")
    assert both() == (f"{src / 'pkg' / 'pipe'}: not a regular file or a symlink",) * 2
