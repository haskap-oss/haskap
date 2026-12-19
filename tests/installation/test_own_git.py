# tests/installation/test_own_git.py
# Purpose: Checks that where this computer's git is too old Haskap runs its own git build, and that setup says so truthfully.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins: the "computer's git" is a script on PATH that reports an old version; "Haskap's own
# git" is a script in the toolchains folder with the pinned marker. Both run the real git for
# anything but --version and log what they ran. Nothing is downloaded or built.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import install, setup_cli
from harness.runtime import host_git, own_git, toolchains

ROOT = Path(__file__).resolve().parents[2]
REAL_GIT = shutil.which("git")
# Haskap's own git is built from source with make where the computer's is too old: Linux and
# macOS. Windows runs Git for Windows as it is, and its stand-ins here are shell scripts.
POSIX_BUILD = pytest.mark.skipif(sys.platform == "win32",
                                 reason="Haskap's own git is built from source (make) on Linux "
                                        "and macOS only; Windows has no such build")


# Writes a git stand-in at path that answers --version with "git version <says>" and logs every
# other call to log before running the real git.
def _git_script(path: Path, says: str, log: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo "git version {says}"; '
                    f'exit 0; fi\necho "$@" >> {log}\nexec {REAL_GIT} "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


# Puts a computer's git reporting `says` first on PATH and the toolchains in tmp_path.
# Returns: the log of the computer's git.
def _old_computer_git(tmp_path: Path, monkeypatch, says: str = "2.43.0") -> Path:
    log = tmp_path / "computer-git.log"
    bin_dir = _git_script(tmp_path / "bin" / "git", says, log).parent
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    return log


# Installs a stand-in of Haskap's own git (reporting `says`) where own_git looks for it, with the
# pinned marker unless marker is given. Returns: its log.
def _own_git(tmp_path: Path, says: str | None = None, marker: str | None = None) -> Path:
    decl = own_git.declared()
    home = own_git.home_dir()
    log = tmp_path / "own-git.log"
    _git_script(home / "bin" / "git", says or decl["version"], log)
    (home / toolchains.MARKER).write_text((marker or decl["sha256"]) + "\n", encoding="utf-8")
    return log


# Returns: a repository with one commit.
def _repo(path: Path) -> Path:
    path.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                  "commit", "-q", "--allow-empty", "-m", "one"]):
        subprocess.run([REAL_GIT, "-C", str(path), *args], check=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(path)})
    return path


# An old computer git (Ubuntu 24.04's 2.43.0) is never run once Haskap's own git is built: every
# git call, confined ones too, runs the pinned build, and the git line says which git and why.
@POSIX_BUILD
def test_an_old_computer_git_makes_haskap_run_its_own_build(tmp_path, monkeypatch):
    computer = _old_computer_git(tmp_path, monkeypatch)
    repo = _repo(tmp_path / "copy")
    with pytest.raises(host_git.GitUnsafe, match="2.43.0"):
        host_git.run(repo, "rev-parse", "HEAD")
    c = next(x for x in install.components() if x.id == "git")
    assert (c.state, c.installable) == ("missing", True)
    pinned = own_git.declared()["version"]
    assert c.detail.startswith(f"Too old (2.43.0); Haskap builds its own git {pinned}"), c.detail
    own = _own_git(tmp_path)
    assert host_git.run(repo, "rev-parse", "HEAD").returncode == 0
    assert host_git.run_confined(repo, "status", writable=[repo]).returncode == 0
    # A read scope that hides the toolchains (an agent's) still lets it run Haskap's git.
    hidden = host_git.run_confined(repo, "log", "--oneline", hidden=[str(tmp_path / "toolchains")])
    assert hidden.returncode == 0 and "one" in hidden.stdout, hidden.stderr
    assert own.read_text(encoding="utf-8").count("rev-parse") == 1 and "status" in own.read_text(encoding="utf-8")
    assert not computer.exists(), f"the old git ran: {computer.read_text(encoding="utf-8")}"
    c = next(x for x in install.components() if x.id == "git")
    assert c.state == "ready"
    assert install.report([c]).startswith(
        f"  ok  git {pinned}, Haskap's own (this computer's git 2.43.0 is too old)")


# Haskap's own build is still version-checked, and counts only with the pinned marker: a build
# reporting an old version, or one without the marker, is never run.
@POSIX_BUILD
@pytest.mark.parametrize("says, marker", [("2.44.0", None), (None, "0" * 64)])
def test_haskaps_own_git_is_still_checked(tmp_path, monkeypatch, says, marker):
    computer = _old_computer_git(tmp_path, monkeypatch)
    own = _own_git(tmp_path, says=says, marker=marker)
    repo = _repo(tmp_path / "copy")
    with pytest.raises(host_git.GitUnsafe):
        host_git.run(repo, "rev-parse", "HEAD")
    assert not own.exists() and not computer.exists()
    assert next(x for x in install.components() if x.id == "git").state == "missing"


# `harness setup run` builds Haskap's own git before anything else, even with --required-only,
# saying why, and then reports it ready; a recent computer git is left alone (nothing built).
@POSIX_BUILD
def test_setup_builds_haskaps_own_git_first_and_says_why(tmp_path, monkeypatch, capsys):
    _old_computer_git(tmp_path, monkeypatch)
    asked: list[str] = []

    # Stand-in for install_component: "builds" the own git.
    def build(cid, **_kw):
        asked.append(cid)
        _own_git(tmp_path)
        return True, "git built (stand-in)"

    monkeypatch.setattr(install, "install_component", build)
    args = SimpleNamespace(port=None, no_browser=True, no_start=True, required_only=True,
                           restart=False)
    assert setup_cli._run(args) == 0
    out = capsys.readouterr().out
    assert asked == ["git"]
    assert "git (Every run works in a git copy): Too old (2.43.0); Haskap builds its own git" in out
    assert "ok  git " + own_git.declared()["version"] + ", Haskap's own" in out
    # A computer git recent enough: nothing is built and it is the git that runs.
    shutil.rmtree(own_git.home_dir())
    _old_computer_git(tmp_path / "new", monkeypatch, says="2.45.1")
    asked.clear()
    assert setup_cli._run(args) == 0
    assert asked == [] and host_git.git_binary() == str(tmp_path / "new" / "bin" / "git")


# ./setup.sh's MIN_GIT is host_git.MIN_VERSION.
def test_setup_sh_minimum_git_is_host_gits():
    line = next(x for x in (ROOT / "setup.sh").read_text(encoding="utf-8").splitlines()
                if x.startswith("MIN_GIT="))
    assert line == "MIN_GIT=" + ".".join(map(str, host_git.MIN_VERSION))


# On Debian and Ubuntu, ./setup.sh with a git older than MIN_GIT asks apt (through sudo) for
# the packages the pinned build needs that are not installed, and says why; a stand-in sudo
# records it and apt fails, so nothing else changes.
def test_setup_sh_installs_what_the_git_build_needs(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    root = tmp_path / "checkout"
    (root / "config").mkdir(parents=True)
    shutil.copy(ROOT / "setup.sh", root / "setup.sh")
    shutil.copy(ROOT / "config/toolchains.yaml", root / "config/toolchains.yaml")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "uname", "id", "dirname", "cat", "cut", "sort", "head", "awk", "curl",
                 "tar", "sha256sum", "ss", "bwrap", "python3", "mktemp", "mkdir", "mv", "rm",
                 "printf", "env", "apt-get", "gpgv", "cc", "c++", "grep", "realpath", "tr", "true"):
        found = shutil.which(name)
        if found:
            (bin_dir / name).symlink_to(found)
    _git_script(bin_dir / "git", "2.43.0", tmp_path / "git.log")
    # dpkg-query: make is installed, nothing else.
    (bin_dir / "dpkg-query").write_text('#!/bin/sh\n[ "$3" = make ] && printf "install ok '
                                        'installed"\nexit 0\n', encoding="utf-8")
    asked = tmp_path / "sudo-asked"
    (bin_dir / "sudo").write_text(f'#!/bin/sh\necho "$*" >> {asked}\n[ "$1" = -v ] && exit 0\n'
                                  'exit 1\n', encoding="utf-8")
    for name in ("dpkg-query", "sudo"):
        (bin_dir / name).chmod(0o755)
    out = subprocess.run(["bash", str(root / "setup.sh"), "--no-start"], cwd=tmp_path,
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                         env={"PATH": str(bin_dir), "HOME": str(tmp_path / "home"),
                              "TMPDIR": str(tmp_path)}, check=False)
    pinned = own_git.declared()["version"]
    assert f"git: 2.43.0 is older than 2.45.1, which Haskap needs; setup builds git {pinned}" \
        in out.stdout, out.stdout + out.stderr
    want = [p for p in own_git.declared()["build_packages"] if p != "make"]
    assert f"Installing {' '.join(want)} with apt" in out.stdout
    assert asked.read_text(encoding="utf-8").splitlines() == ["-v", "apt-get -o DPkg::Lock::Timeout=120 update -qq"]
    assert out.returncode == 1 and not (root / ".venv").exists()
