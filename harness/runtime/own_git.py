# harness/runtime/own_git.py
# Purpose: Haskap's own git: built from git's pinned, checked source where this computer's git is too old for Haskap;
#   on Windows, Git for Windows' pinned MinGit where this PC has no git recent enough.
# Used by: harness.runtime.host_git (binary, read_roots), harness.install (the git component),
#   harness.runtime.toolchain_install (INSTALLERS["git"]), harness.runtime.toolchains (bind),
#   desktop/windows/runtime/launcher.py (through harness.install, at the Windows app's start).
#
# Haskap runs git only at host_git.MIN_VERSION or later. Where the git on PATH is older (Ubuntu
# 24.04's 2.43), ./setup.sh builds the git that config/toolchains.yaml pins (git:) into its own
# folder under the toolchains, git-<version>:
#   1. the source tarball is downloaded and checked against its pinned sha256 before it is
#      unpacked (toolchain_install._unpack);
#   2. make builds and installs it into a temporary folder beside the destination: relocatable
#      (RUNTIME_PREFIX), https through libcurl, without Tcl/Tk, gettext, Perl, Python, OpenSSL
#      (git's own hashes) and Rust;
#   3. the built git must report the pinned version, which must be MIN_VERSION or later;
#   4. the marker (the pinned sha256) is written last and the folder renamed into place.
# A git on PATH that is recent enough is used as it is and nothing is built. Once built, host_git
# runs this git (and still checks its version). git is GPL-2.0: a separate program, built on
# this computer, never part of Haskap's source or archive (THIRD_PARTY_NOTICES.md).
#
# Windows builds nothing: there Haskap's own git is Git for Windows' MinGit, its portable zip
# pinned in config/toolchains.yaml (mingit:), downloaded from Git for Windows' release, checked
# against its pinned sha256, unpacked whole (no member outside its folder, no link) into
# mingit-<version>-<platform> under the toolchains and run unmodified. Its marker makes it public
# code that every sandboxed program may read and run (windows_jail.public_code), as Git for
# Windows in Program Files is. A Git for Windows on PATH that is recent enough still comes first
# (host_git): it has the bash a Bun build's scripts run in, which MinGit has not. MinGit, too, is
# downloaded on this computer from its publisher and never part of Haskap's archive.

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from harness.runtime import file_lock, toolchains
from harness.runtime.run_env import subprocess_env

BUILD_SECONDS = 1800
# make's settings: what is left out, and a git that finds its own parts where it is.
MAKE_FLAGS = ("NO_TCLTK=YesPlease", "NO_GETTEXT=YesPlease", "NO_PERL=YesPlease",
              "NO_PYTHON=YesPlease", "NO_EXPAT=YesPlease", "NO_OPENSSL=YesPlease",
              "NO_RUST=YesPlease", "RUNTIME_PREFIX=YesPlease", "NO_INSTALL_HARDLINKS=YesPlease",
              "INSTALL_SYMLINKS=YesPlease", "CFLAGS=-O2")
# What the build needs, each with how it is found: a command on PATH or a header file.
BUILD_NEEDS = (("a C compiler", "cc", ""), ("make", "make", ""),
               ("libcurl's headers", "curl-config", ""), ("zlib's headers", "", "/usr/include/zlib.h"))
_PIN: dict = {}


# Returns: Whether Haskap's own git here is MinGit (Windows) rather than a build from source.
def _windows() -> bool:
    return sys.platform == "win32"


# Returns: The git section of config/toolchains.yaml ({} when none), read once per process; on
#   Windows its mingit section (Git for Windows' MinGit for this PC's machine, with
#   "unavailable" saying why where it pins none).
def declared() -> dict:
    if "decl" not in _PIN:
        name = "mingit" if _windows() else "git"
        _PIN["decl"] = toolchains.declared().get(name) or {}
    return _PIN["decl"]


# Returns: The folder the pinned git is (or would be) installed in: <toolchains>/git-<version>;
#   on Windows <toolchains>/mingit-<version>-<platform tag>.
def home_dir(decl: dict | None = None) -> Path:
    decl = declared() if decl is None else decl
    if _windows():
        return (toolchains.install_root()
                / f"mingit-{decl.get('version', '')}-{toolchains.platform_tag()}")
    return toolchains.install_root() / f"git-{decl.get('version', '')}"


# Returns: Where the pinned git's program is in its folder home: bin/git, or on Windows the
#   program its declaration names (MinGit's cmd/git.exe, the git Git for Windows puts on PATH).
def _program(home: Path, decl: dict) -> Path:
    if _windows():
        return home / str(decl.get("binary") or "cmd/git.exe")
    return home / "bin" / "git"


# Returns: Haskap's own git executable when the pinned one is installed (its folder holds its
#   program and the marker equals the pinned sha256), else None; None too when the toolchains
#   cannot be located in this process (then the git on PATH is used, with its version checked).
def binary() -> Path | None:
    try:
        decl = declared()
        if not (decl.get("version") and decl.get("sha256")):
            return None
        home = home_dir(decl)
        exe = _program(home, decl)
        if exe.is_file() and (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == decl["sha256"]:
            return exe
    except Exception:  # noqa: BLE001 - no own git found: the PATH git, version-checked, is used
        return None
    return None


# Returns: The folders a confined git run must be able to read and execute to run Haskap's own
#   git ([] when it is not installed).
def read_roots() -> list[str]:
    exe = binary()
    return [str(exe.parent.parent)] if exe is not None else []


# Returns: What this computer lacks to build git, by name ([] when nothing).
def missing_build_needs() -> list[str]:
    return [name for name, cmd, header in BUILD_NEEDS
            if (cmd and not shutil.which(cmd)) or (header and not Path(header).is_file())]


# Returns: The apt line that installs what the build needs (config/toolchains.yaml
#   build_packages).
def packages_hint() -> str:
    return "sudo apt install " + " ".join(declared().get("build_packages") or ())


# The base of the build's environment: the system's commands only. Callers pass it
# through subprocess_env, which removes credentials.
def _system_path_env() -> dict:
    base = dict(os.environ)
    base["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"])
    return base


# Builds and installs the pinned git unless it is installed.
# Returns: A line for the person.
# Errors: InstallError when nothing is pinned, something the build needs is missing, the
#   download does not match its sha256, make fails, or the built git does not report the
#   pinned version or is older than host_git.MIN_VERSION (nothing is installed then).
#   Network errors and OSError propagate; subprocess.TimeoutExpired after BUILD_SECONDS.
# Side effects: Downloads and builds in a temporary folder under the toolchains, renamed into
#   place when complete; an earlier folder of that name is replaced.
def install() -> str:
    from harness.runtime import host_git
    from harness.runtime.toolchain_install import InstallError, _unpack

    if _windows():
        return install_windows()
    decl = declared()
    if not (decl.get("version") and decl.get("url") and decl.get("sha256")):
        raise InstallError("refused: config/toolchains.yaml pins no git")
    version, dest = str(decl["version"]), home_dir(decl)
    if binary() is not None:
        return f"Haskap's git {version} is installed at {dest}"
    missing = missing_build_needs()
    if missing:
        from harness import desktop_host

        raise InstallError(desktop_host.say(
            f"git {version} is built here and needs {', '.join(missing)}, which "
            "this computer lacks: run ./setup.sh, which installs them with apt "
            f"(or: {packages_hint()})", "rebuild",
            f"git {version} is built here and needs {', '.join(missing)}, which the backend lacks"))
    started = time.monotonic()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".git-") as tmp:
        work = Path(tmp)
        archive = work / Path(decl["url"]).name
        with urllib.request.urlopen(decl["url"], timeout=300) as resp, open(archive, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        got = hashlib.sha256(archive.read_bytes()).hexdigest()
        if got != decl["sha256"]:
            raise InstallError(f"refused: {archive.name} has sha256 {got}, not the pinned "
                               f"{decl['sha256']}")
        _unpack(archive, work / "src")
        tops = [p for p in (work / "src").iterdir() if p.is_dir()]
        if len(tops) != 1:
            raise InstallError(f"refused: {archive.name} does not unpack to one folder")
        home = work / "home"
        print(f"    git {version}: building from its checked source (a minute or two)", flush=True)
        done = subprocess.run(["make", f"-j{min(os.cpu_count() or 1, 16)}", f"prefix={home}",
                               *MAKE_FLAGS, "install"], cwd=str(tops[0]),
                              env=subprocess_env(_system_path_env(), harness_tools=False),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=BUILD_SECONDS, check=False)
        if done.returncode != 0:
            tail = " | ".join((done.stderr or done.stdout).strip().splitlines()[-4:])[-600:]
            raise InstallError(f"refused: building git {version} failed: {tail or 'no output'}")
        built = home / "bin" / "git"
        said = subprocess.run([str(built), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=30, check=False, cwd="/",
                              env=subprocess_env(_system_path_env(),
                                                 harness_tools=False)).stdout.strip()
        problem = host_git.version_problem(str(built))
        if said != f"git version {version}" or problem:
            raise InstallError(f"refused: the built git says {said!r}"
                               + (f" ({problem})" if problem else "")
                               + f", not git version {version}; nothing was installed")
        (home / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return (f"git {version} built for Haskap at {dest} (source checked against its pinned "
            f"sha256; {int(time.monotonic() - started)} s)")


# Windows: installs the pinned MinGit (config/toolchains.yaml mingit:) unless it is installed:
#   its zip downloaded into a temporary folder beside the destination (from Git for Windows'
#   release, or Haskap's mirror by the same sha256), checked against the pinned sha256, unpacked
#   whole with toolchain_install's rules (no member outside its folder, no link); its program
#   must report the pinned version, which must be host_git.MIN_VERSION or later. The marker is
#   written last, the folder renamed into place and given the toolchains' access list, so the
#   sandbox's grants reach it.
# Returns: A line for the person.
# Errors: InstallError where it is not pinned for this PC, the download is not the pinned file,
#   it holds no git program, or that git does not report the pinned version (nothing is
#   installed then). Network errors and OSError propagate.
def install_windows() -> str:
    from harness.runtime import host_git, toolchain_install

    decl = declared()
    toolchain_install._require_pin("Git for Windows (MinGit)", decl)
    if not (decl.get("version") and decl.get("url") and decl.get("sha256")):
        toolchain_install._refuse("refused: config/toolchains.yaml pins no MinGit for this PC")
    version, dest = str(decl["version"]), home_dir(decl)
    if binary() is not None:
        return f"Haskap's git {version} (MinGit) is installed at {dest}"
    started = time.monotonic()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".mingit-") as tmp:
        archive = Path(tmp) / Path(decl["url"]).name

        def attempt(url: str) -> None:
            with urllib.request.urlopen(url, timeout=300) as resp, open(archive, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            with archive.open("rb") as source:
                got = hashlib.file_digest(source, "sha256").hexdigest()
            if got != decl["sha256"]:
                toolchain_install._refuse(f"refused: {archive.name} has sha256 {got}, not the "
                                          f"pinned {decl['sha256']}")

        came = toolchain_install._original_or_mirror(decl["url"], decl["sha256"], attempt)
        home = Path(tmp) / "home"
        home.mkdir()
        toolchain_install._unzip(archive, home)
        exe = _program(home, decl)
        if not exe.is_file():
            toolchain_install._refuse(f"refused: {archive.name} does not hold "
                                      f"{decl.get('binary') or 'cmd/git.exe'}; nothing was "
                                      "installed")
        said = subprocess.run([str(exe), "--version"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30, check=False,
                              cwd=str(home), env=subprocess_env(harness_tools=False)).stdout.strip()
        problem = host_git.version_problem(str(exe))
        if said != f"git version {version}" or problem:
            toolchain_install._refuse(f"refused: {archive.name}'s git says {said!r}"
                                      + (f" ({problem})" if problem else "")
                                      + f", not git version {version}; nothing was installed")
        (home / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        toolchain_install._note_fetched(home, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
        toolchain_install._inherit(dest)
    return (f"Git for Windows {version} (MinGit) installed for Haskap at {dest} (sha256 checked; "
            f"{int(time.monotonic() - started)} s)")
