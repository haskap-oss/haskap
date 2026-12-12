# harness/runtime/own_git.py
# Purpose: Haskap's own git: built from git's pinned, checked source where this computer's git is too old for Haskap.
# Used by: harness.runtime.host_git (binary, read_roots), harness.install (the git component),
#   harness.runtime.toolchain_install (INSTALLERS["git"]), harness.runtime.toolchains (bind).
#
# Haskap runs git only at host_git.MIN_VERSION or later. Where the git on PATH is older (Ubuntu
# 24.04's 2.43), ./setup.sh builds the git that config/toolchains.yaml pins (git:) into its own
# folder under the toolchains, git-<version>:
#   1. the source tarball is downloaded and checked against its pinned sha256 before it is
#      unpacked (tarfile's data filter);
#   2. make builds and installs it into a temporary folder beside the destination: relocatable
#      (RUNTIME_PREFIX), https through libcurl, without Tcl/Tk, gettext, Perl, Python, OpenSSL
#      (git's own hashes) and Rust;
#   3. the built git must report the pinned version, which must be MIN_VERSION or later;
#   4. the marker (the pinned sha256) is written last and the folder renamed into place.
# A git on PATH that is recent enough is used as it is and nothing is built. Once built, host_git
# runs this git (and still checks its version). git is GPL-2.0: a separate program, built on
# this computer, never part of Haskap's source or archive (THIRD_PARTY_NOTICES.md).

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tarfile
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


# Returns: The git section of config/toolchains.yaml ({} when none), read once per process.
def declared() -> dict:
    if "decl" not in _PIN:
        _PIN["decl"] = toolchains.declared().get("git") or {}
    return _PIN["decl"]


# Returns: The folder the pinned git is (or would be) installed in: <toolchains>/git-<version>.
def home_dir(decl: dict | None = None) -> Path:
    decl = declared() if decl is None else decl
    return toolchains.install_root() / f"git-{decl.get('version', '')}"


# Returns: Haskap's own git executable when the pinned one is installed (its folder holds
#   bin/git and the marker equals the pinned sha256), else None; None too when the toolchains
#   cannot be located in this process (then the git on PATH is used, with its version checked).
def binary() -> Path | None:
    try:
        decl = declared()
        if not (decl.get("version") and decl.get("sha256")):
            return None
        home = home_dir(decl)
        exe = home / "bin" / "git"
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
    from harness.runtime.toolchain_install import InstallError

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
        with tarfile.open(archive) as tar:
            tar.extractall(work / "src", filter="data")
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
