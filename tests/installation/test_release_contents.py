# tests/installation/test_release_contents.py
# Purpose: Checks what the release installs and ships: the MIT licence, the
#   excluded proprietary package, and the release archive's contents.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The MIT licence is stated in the package metadata and the notices; no package
# from config/lock-excludes.txt (lmnr-claude-code-proxy, which is proprietary) is
# in requirements.lock or installed by ./setup.sh; the SDK and Haskap work without
# it; the release archive carries the pinned SDK copy only unchanged, lists
# the files git does not track (refused by --strict unless --allow-untracked names
# them), and with --tracked-only packs exactly the last commit.

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# Returns the package names listed in config/lock-excludes.txt, without blank and
# comment lines.
def _excluded() -> list[str]:
    lines = (ROOT / "config/lock-excludes.txt").read_text().splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


# Returns the lower-cased package names pinned with "==" in requirements.lock.
def _pinned() -> set[str]:
    lock = (ROOT / "requirements.lock").read_text()
    pins = re.finditer(r"^([A-Za-z0-9._-]+)==", lock, re.MULTILINE)
    return {m.group(1).lower() for m in pins}


# Checks the Apache-2.0 licence in pyproject.toml (PEP 639 expression, no licence
# classifier), LICENSE, THIRD_PARTY_NOTICES.md and README.md.
def test_the_licence_is_apache_2_0_everywhere_it_is_stated():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == "Apache-2.0" and project["license-files"] == ["LICENSE"]
    # PEP 639: a licence expression and a licence classifier must not both be set.
    assert not [c for c in project["classifiers"] if c.startswith("License ::")]
    assert "Development Status :: 3 - Alpha" in project["classifiers"]
    licence = (ROOT / "LICENSE").read_text()
    assert licence.splitlines()[0].strip() == "Apache License"
    assert "Version 2.0, January 2004" in licence and "http://www.apache.org/licenses/" in licence
    assert "Copyright 2026 Haskap OSS" in licence
    assert "Apache License 2.0 ([`LICENSE`](LICENSE))" in (ROOT / "THIRD_PARTY_NOTICES.md").read_text()
    assert "Licence: Apache-2.0 ([LICENSE](LICENSE))" in (ROOT / "README.md").read_text()


# Checks that no excluded package is pinned (lmnr itself is), and that both the
# lock's recorded command and `make lock` pass the excludes file.
def test_the_lock_leaves_out_the_excluded_packages():
    excluded = _excluded()
    assert "lmnr-claude-code-proxy" in excluded
    pinned = _pinned()
    assert "lmnr" in pinned, "the OpenHands SDK needs lmnr itself"
    assert [p for p in excluded if p.lower() in pinned] == []
    # Regenerating the lock keeps them out: both its recorded command and
    # `make lock` pass the file.
    header = (ROOT / "requirements.lock").read_text().splitlines()[1]
    assert "--excludes config/lock-excludes.txt" in header
    lock_target = (ROOT / "Makefile").read_text().split("\nlock:", 1)[1].split("\n\n", 1)[0]
    assert "--excludes config/lock-excludes.txt" in lock_target


# Checks that setup.sh installs with the excludes file, uninstalls the excluded
# packages, and installs again when the list changes.
def test_setup_installs_without_them_and_removes_an_earlier_copy():
    script = (ROOT / "setup.sh").read_text()
    install = script.split("--require-hashes -r requirements.lock", 1)[1].split("||", 1)[0]
    # The excludes file is passed at install time too, so a package it names is
    # never installed whatever asks for it.
    assert "--excludes config/lock-excludes.txt" in install
    assert re.search(r'"\$UV" pip uninstall --quiet --python "\$PY" -r config/lock-excludes\.txt',
                     script)
    # A change to the list installs again.
    assert re.search(r"want=.*config/lock-excludes\.txt", script)


# Returns {name: requirement} of config/lock-overrides.txt's lines (no comments).
def _overrides() -> dict[str, str]:
    lines = (ROOT / "config/lock-overrides.txt").read_text().splitlines()
    reqs = [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    return {re.split(r"[\[=<>!~ ]", r, maxsplit=1)[0].lower(): r for r in reqs}


# Checks that each override is an exact pin, held in requirements.lock and in
# pyproject.toml at that version, that `make lock` and the lock's recorded command
# pass the file, and that setup.sh installs the lock as it is (--no-deps): uv's
# hashed install would otherwise resolve again and refuse what the override holds.
def test_the_lock_holds_its_overrides_and_setup_installs_it_as_it_is():
    overrides = _overrides()
    assert overrides, "config/lock-overrides.txt holds no override"
    lock = (ROOT / "requirements.lock").read_text()
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    for name, req in overrides.items():
        version = req.split("==", 1)[1].strip()
        assert re.fullmatch(r"[0-9][0-9A-Za-z.]*", version), req
        assert re.search(rf"^{re.escape(name)}=={re.escape(version)} ", lock, re.MULTILINE), req
        assert f"{name}=={version}" in declared, req
    header = lock.splitlines()[1]
    assert "--overrides config/lock-overrides.txt" in header
    lock_target = (ROOT / "Makefile").read_text().split("\nlock:", 1)[1].split("\n\n", 1)[0]
    assert "--overrides config/lock-overrides.txt" in lock_target
    script = (ROOT / "setup.sh").read_text()
    install = script.split("--require-hashes -r requirements.lock", 1)[1].split("||", 1)[0]
    assert "--no-deps" in install


_WITHOUT_PROXY = r"""
import importlib.abc, importlib.metadata, sys

PROXY = "lmnr_claude_code_proxy"
tried = []

class Absent(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == PROXY or name.startswith(PROXY + "."):
            tried.append(name)
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None

sys.meta_path.insert(0, Absent())
_all = importlib.metadata.distributions
importlib.metadata.distributions = lambda *a, **k: [
    d for d in _all(*a, **k) if (d.metadata["Name"] or "").lower() != "lmnr-claude-code-proxy"]

import harness, harness.cli, harness.agents.sdk_stages
import openhands.sdk, openhands.sdk.agent.agent, openhands.tools
from lmnr.opentelemetry_lib.tracing import _instrument_initializers as inits
assert inits.ClaudeAgentInstrumentorInitializer().init_instrumentor() is None
assert not tried and PROXY not in sys.modules, f"tried to import {tried}"
print("ok")
"""


# Checks, in a child process where the proxy package cannot be imported or found
# in metadata, that Haskap and the SDK import, the Claude instrumentor initializer
# returns None, and nothing tried to import the proxy.
def test_haskap_and_the_sdk_work_without_the_proxy():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LMNR_", "OTEL_"))} | {"OPENHANDS_SUPPRESS_BANNER": "1"}
    out = subprocess.run([sys.executable, "-c", _WITHOUT_PROXY], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120, check=False)
    assert out.returncode == 0 and out.stdout.strip().endswith("ok"), out.stderr[-3000:]


# Loads scripts/release_archive.py as a module by file path and returns it.
def _release_archive():
    spec = importlib.util.spec_from_file_location("release_archive",
                                                  ROOT / "scripts/release_archive.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The pinned OpenHands SDK copy (system_upstream/openhands-sdk), which git ignores but for
# its record, is packed whole, so a release installs with no connection; with --tracked-only
# too. A copy changed since it was imported, or not fetched, stops the build and names the fix.
def test_the_release_archive_carries_the_pinned_sdk_copy_only_unchanged(tmp_path):
    from harness.entries import upstream

    ra = _release_archive()
    repo = _checkout(tmp_path)
    sdk = repo / "system_upstream/openhands-sdk"
    (sdk / "pkg").mkdir(parents=True)
    (sdk / "LICENSE").write_text("MIT\n")
    (sdk / "pkg/a.py").write_text("print('a')\n")
    upstream.write_record(sdk, repo="https://example.invalid/sdk", commit="a" * 40, tag="",
                          licence="MIT", imported="2026-11-19")
    (repo / ".gitignore").write_text("/system_upstream/*/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "add", "-f", f"system_upstream/openhands-sdk/{upstream.RECORD}")
    _git(repo, "commit", "-q", "-m", "pin the sdk")
    want = [".gitignore", "harness/cli.py", "setup.sh",
            *(f"system_upstream/openhands-sdk/{n}" for n in (upstream.RECORD, "LICENSE",
                                                              "pkg/a.py"))]
    assert _packed(ra.build(tmp_path / "out", root=repo)) == want
    assert _packed(ra.build(tmp_path / "out2", root=repo, tracked_only=True)) == want
    (sdk / "pkg/__pycache__").mkdir()
    (sdk / "pkg/__pycache__/a.cpython-312.pyc").write_bytes(b"\0")
    with pytest.raises(SystemExit) as refused:
        ra.build(tmp_path / "out3", root=repo)
    assert "changed since it was imported" in str(refused.value)
    assert "scripts/upstream_restore.py --system openhands-sdk" in str(refused.value)
    assert not (tmp_path / "out3").exists()


# Runs git in repo with a fixed identity and a minimal environment.
# Returns: its stdout.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
                                          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
                                          "PATH": "/usr/bin:/bin", "HOME": str(repo)}).stdout


# Makes tmp/repo with setup.sh and harness/cli.py committed, and returns it.
def _checkout(tmp: Path) -> Path:
    repo = tmp / "repo"
    (repo / "harness").mkdir(parents=True)
    (repo / "setup.sh").write_text("#!/bin/sh\n")
    (repo / "harness/cli.py").write_text("# harness/cli.py\n")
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
    (repo / "s0.js").write_text("scratch\n")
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
    (repo / "s0.js").write_text("scratch\n")
    (repo / "harness/new.py").write_text("# harness/new.py\n")
    out_dir = tmp_path / "out"
    listed = tmp_path / "allow.txt"
    listed.write_text("# new modules of this release\n\nharness/new.py\n")
    with pytest.raises(SystemExit) as refused:
        ra.build(out_dir, root=repo, strict=True, allowed=ra.allow_list(listed))
    assert "not named in --allow-untracked:\n  s0.js" in str(refused.value)
    assert "harness/new.py" not in str(refused.value)
    assert not out_dir.exists(), "nothing is written when the build is refused"
    listed.write_text("harness/new.py\ns0.js\n")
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
        (repo / "harness/cli.py").write_text("# staged\n")
        _git(repo, "add", "harness/cli.py")

    for make, shown in ((lambda: (repo / "s0.js").write_text("x\n"), "s0.js"),
                        (lambda: (repo / "setup.sh").write_text("#!/bin/sh\nedited\n"),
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
    (repo / "ignored.log").write_text("ignored by .gitignore\n")
    (repo / ".gitignore").write_text("*.log\n")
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
