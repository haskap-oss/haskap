# tests/installation/test_release_contents.py
# Purpose: Checks what the release installs and ships: the licence, the lock's overrides and
#   how ./setup.sh installs the lock, and the release archive's contents.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The licence is stated in the package metadata and the notices; Haskap's environment is
# requirements.lock exactly, with no catalog entry's packages in it; the release archive
# carries a pinned upstream copy's record only, lists the files git does not track (refused
# by --strict unless --allow-untracked names them), and with --tracked-only packs exactly the
# last commit.

from __future__ import annotations

import importlib.util
import re
import subprocess
import tarfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# Returns {lower-cased package name: version} pinned with "==" in the lock file named.
def _pinned(name: str = "requirements.lock") -> dict[str, str]:
    lock = (ROOT / name).read_text(encoding="utf-8")
    pins = re.finditer(r"^([A-Za-z0-9._-]+)==([^\s\\;]+)", lock, re.MULTILINE)
    return {m.group(1).lower(): m.group(2) for m in pins}


# Checks the Apache-2.0 licence in pyproject.toml (PEP 639 expression, no licence
# classifier), LICENSE, THIRD_PARTY_NOTICES.md.
def test_the_licence_is_apache_2_0_everywhere_it_is_stated():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "Apache-2.0" and project["license-files"] == ["LICENSE"]
    # PEP 639: a licence expression and a licence classifier must not both be set.
    assert not [c for c in project["classifiers"] if c.startswith("License ::")]
    assert "Development Status :: 3 - Alpha" in project["classifiers"]
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert licence.splitlines()[0].strip() == "Apache License"
    assert "Version 2.0, January 2004" in licence and "http://www.apache.org/licenses/" in licence
    assert "Copyright 2026 Haskap OSS" in licence
    assert "Apache License 2.0 ([`LICENSE`](LICENSE))" in (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")


# Checks that Haskap's environment holds no catalog entry: the OpenHands SDK's packages (the
# OpenHands entry installs them in its own installation, from catalog_upstream/openhands) and
# the packages only they needed are neither declared nor locked.
def test_the_lock_holds_no_catalog_entrys_packages():
    pinned = _pinned()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = project["project"]["optional-dependencies"].values()
    declared = " ".join([*project["project"]["dependencies"], *(r for e in extras for r in e)])
    for name in ("openhands-sdk", "openhands-tools", "openhands-workspace",
                 "openhands-agent-server", "lmnr", "browser-use", "fastmcp",
                 "google-api-python-client"):
        assert name not in pinned and name not in declared, name
    assert "sources" not in project.get("tool", {}).get("uv", {})


# Checks that the lock ./setup.sh and the desktop app install holds the runtime alone:
# the development packages (ruff, and the KeyGate tests' Google/gRPC clients with the
# ASN.1 packages only they needed) are in requirements-dev.lock and not in
# requirements.lock, while pytest and websockets, which Haskap itself imports
# (harness.extract.clone, harness.runtime.browser_relay), stay in the runtime; and
# every runtime package is in the development lock at the same version, so the two
# locks are one tested matrix, not two.
def test_the_runtime_lock_holds_no_development_packages():
    runtime = _pinned()
    dev = _pinned("requirements-dev.lock")
    for name in ("ruff", "grpcio", "google-auth", "pyasn1", "pyasn1-modules"):
        assert name not in runtime and name in dev, name
    for name in ("pytest", "websockets", "hatchling", "editables"):
        assert name in runtime, name
    assert runtime.items() <= dev.items()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = " ".join(project["dependencies"])
    assert "pytest==" in declared and "websockets==" in declared
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text()
    assert f"Python packages in `requirements.lock` ({len(runtime)})" in notices
    dev_extra = " ".join(project["optional-dependencies"]["dev"])
    for name in ("ruff==", "grpcio==", "google-auth=="):
        assert name in dev_extra, name


# Returns {name: requirement} of config/lock-overrides.txt's lines (no comments).
def _overrides() -> dict[str, str]:
    lines = (ROOT / "config/lock-overrides.txt").read_text(encoding="utf-8").splitlines()
    reqs = [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    return {re.split(r"[\[=<>!~ ]", r, maxsplit=1)[0].lower(): r for r in reqs}


# Checks that each override is an exact pin, held in requirements.lock and in
# pyproject.toml at that version, that `make lock` and the lock's recorded command
# pass the file, and that setup.sh installs the lock as it is (uv pip sync, which does not
# resolve again; a resolving install would refuse what the override holds) and so removes
# what an earlier install left that the lock no longer holds.
def test_the_lock_holds_its_overrides_and_setup_installs_it_as_it_is():
    overrides = _overrides()
    assert overrides, "config/lock-overrides.txt holds no override"
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    for name, req in overrides.items():
        version = req.split("==", 1)[1].strip()
        assert re.fullmatch(r"[0-9][0-9A-Za-z.]*", version), req
        assert re.search(rf"^{re.escape(name)}=={re.escape(version)} ", lock, re.MULTILINE), req
        assert f"{name}=={version}" in declared, req
    for name in ("requirements.lock", "requirements-dev.lock"):
        header = (ROOT / name).read_text(encoding="utf-8").splitlines()[1]
        assert "--overrides config/lock-overrides.txt" in header, name
    lock_target = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nlock:", 1)[1].split("\n\n", 1)[0]
    assert "--overrides config/lock-overrides.txt" in lock_target
    script = (ROOT / "setup.sh").read_text(encoding="utf-8")
    assert re.search(r'"\$UV" pip sync --quiet --python "\$PY" --require-hashes requirements\.lock',
                     script)
    assert re.search(r'"\$UV" pip install --quiet --python "\$PY" --no-deps --no-build-isolation -e \.',
                     script)
    # A change to the lock or pyproject.toml installs again.
    assert re.search(r"want=.*requirements\.lock pyproject\.toml", script)


# Loads scripts/release_archive.py as a module by file path and returns it.
def _release_archive():
    spec = importlib.util.spec_from_file_location("release_archive",
                                                  ROOT / "scripts/release_archive.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# A pinned upstream copy, which git ignores but for its record, is not packed: a release
# carries the record, and the copy is fetched from it where it is needed.
def test_the_release_archive_carries_a_pinned_copys_record_only(tmp_path):
    from harness.entries import upstream

    ra = _release_archive()
    repo = _checkout(tmp_path)
    pinned = repo / "system_upstream/langmem"
    (pinned / "pkg").mkdir(parents=True)
    (pinned / "LICENSE").write_bytes(b"MIT\n")
    (pinned / "pkg/a.py").write_bytes(b"print('a')\n")
    upstream.write_record(pinned, repo="https://example.invalid/langmem", commit="a" * 40,
                          tag="", licence="MIT", imported="2026-11-19")
    (repo / ".gitignore").write_bytes(b"/system_upstream/*/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "add", "-f", f"system_upstream/langmem/{upstream.RECORD}")
    _git(repo, "commit", "-q", "-m", "pin langmem")
    want = [".gitignore", "harness/cli.py", "setup.sh", f"system_upstream/langmem/{upstream.RECORD}"]
    assert _packed(ra.build(tmp_path / "out", root=repo)) == want
    assert _packed(ra.build(tmp_path / "out2", root=repo, tracked_only=True)) == want


# Runs git in repo with a fixed identity and a minimal environment (no system configuration:
# Git for Windows' turns core.autocrlf on, which would check files out with CRLF).
# Returns: its stdout.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
                                          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
                                          "PATH": "/usr/bin:/bin", "HOME": str(repo),
                                          "GIT_CONFIG_NOSYSTEM": "1"}).stdout


# Makes tmp/repo with setup.sh and harness/cli.py committed, and returns it. (Its files, here and
#   in the tests, are written as bytes: text mode writes CRLF on Windows, which git then shows as
#   changed against the LF it committed.)
def _checkout(tmp: Path) -> Path:
    repo = tmp / "repo"
    (repo / "harness").mkdir(parents=True)
    (repo / "setup.sh").write_bytes(b"#!/bin/sh\n")
    (repo / "harness/cli.py").write_bytes(b"# harness/cli.py\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


# Returns: The paths in the archive at path, without its top folder.
def _packed(path: Path) -> list[str]:
    with tarfile.open(path) as tar:
        return sorted(n.split("/", 1)[1] for n in tar.getnames())


# A stray file git does not track (an extracted script at the top) is listed by
# every build; without --strict it is packed.
def test_an_untracked_file_is_listed_and_packed_without_strict(tmp_path, capsys):
    repo = _checkout(tmp_path)
    (repo / "s0.js").write_bytes(b"scratch\n")
    archive = _release_archive().build(tmp_path / "out", root=repo)
    out = capsys.readouterr().out
    assert "not tracked by git, packed from the working tree:\n  s0.js" in out
    assert _packed(archive) == ["harness/cli.py", "s0.js", "setup.sh"]


# --strict refuses an untracked file that --allow-untracked does not name, and
# writes nothing; the same file named in the list builds, and a tracked file is
# never refused.
def test_strict_refuses_an_untracked_file_the_allow_list_does_not_name(tmp_path, capsys):
    ra = _release_archive()
    repo = _checkout(tmp_path)
    (repo / "s0.js").write_bytes(b"scratch\n")
    (repo / "harness/new.py").write_bytes(b"# harness/new.py\n")
    out_dir = tmp_path / "out"
    listed = tmp_path / "allow.txt"
    listed.write_bytes(b"# new modules of this release\n\nharness/new.py\n")
    with pytest.raises(SystemExit) as refused:
        ra.build(out_dir, root=repo, strict=True, allowed=ra.allow_list(listed))
    assert "not named in --allow-untracked:\n  s0.js" in str(refused.value)
    assert "harness/new.py" not in str(refused.value)
    assert not out_dir.exists(), "nothing is written when the build is refused"
    listed.write_bytes(b"harness/new.py\ns0.js\n")
    archive = ra.build(out_dir, root=repo, strict=True, allowed=ra.allow_list(listed))
    assert _packed(archive) == ["harness/cli.py", "harness/new.py", "s0.js", "setup.sh"]
    (repo / "s0.js").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "new module")
    assert _packed(ra.build(tmp_path / "out2", root=repo, strict=True)) == [
        "harness/cli.py", "harness/new.py", "setup.sh"]


# --tracked-only stops on an untracked file, an unstaged change and a staged
# change, naming each; on a clean tree it packs exactly the commit's files with
# the commit's contents.
def test_tracked_only_refuses_a_dirty_tree_and_packs_exactly_the_commit(tmp_path, capsys):
    ra = _release_archive()
    repo = _checkout(tmp_path)

    # A staged change: the working tree equals the index, not the commit.
    def staged():
        (repo / "harness/cli.py").write_bytes(b"# staged\n")
        _git(repo, "add", "harness/cli.py")

    for make, shown in ((lambda: (repo / "s0.js").write_bytes(b"x\n"), "s0.js"),
                        (lambda: (repo / "setup.sh").write_bytes(b"#!/bin/sh\nedited\n"),
                         "setup.sh"),
                        (staged, "harness/cli.py")):
        make()
        with pytest.raises(SystemExit) as refused:
            ra.build(tmp_path / "out", root=repo, tracked_only=True)
        assert "--tracked-only: not built" in str(refused.value)
        assert shown in str(refused.value)
        assert not (tmp_path / "out").exists()
        _git(repo, "reset", "-q", "--hard")
        _git(repo, "clean", "-q", "-fd")
    (repo / "ignored.log").write_bytes(b"ignored by .gitignore\n")
    (repo / ".gitignore").write_bytes(b"*.log\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore logs")
    head = _git(repo, "rev-parse", "HEAD").strip()
    archive = ra.build(tmp_path / "out", root=repo, tracked_only=True)
    assert f"--tracked-only: packing commit {head}" in capsys.readouterr().out
    committed = sorted(_git(repo, "ls-tree", "-r", "--name-only", "HEAD").split())
    assert _packed(archive) == committed == [".gitignore", "harness/cli.py", "setup.sh"]
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            rel = member.name.split("/", 1)[1]
            assert tar.extractfile(member).read().decode() == _git(repo, "show", f"HEAD:{rel}")
