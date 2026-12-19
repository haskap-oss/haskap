# harness/documents/install.py
# Purpose: Installs the pinned document readers of the Documents tools into their own folder, checked by hash and by licence.
# Used by: harness.runtime.toolchain_install (INSTALLERS["documents"], through harness.install:
#   `./setup.sh` installs them with the other toolchains; `./setup.sh install documents` again).
#
# What it does, in this order: uv installs the wheels config/documents/readers.txt pins
# (--require-hashes, wheels only, no dependencies of their own beyond that file) into a
# temporary folder beside the destination; the interpreter Haskap runs on imports them from
# there (isolated, without site packages); harness.runtime.licences.scan checks every installed
# file (declared licences, licence texts, no compiled library, no font); then runtime.json and
# the marker are written and the folder is renamed into place. The previous state stays until
# then.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from harness.documents import runtime
from harness.runtime import file_lock, toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import InstallError


# Returns: The environment for uv and the import check, before subprocess_env strips the
#   credentials at each spawn: the system PATH, uv never downloading a Python.
def _env() -> dict:
    base = dict(os.environ)
    base["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"])
    base["UV_PYTHON_DOWNLOADS"] = "never"
    base.pop("VIRTUAL_ENV", None)
    return base


# Returns: The problems of an installed readers folder: the licence scan's, and any compiled
#   library (the readers are pure Python; one would be a build of something else).
def scan(home: Path) -> list[str]:
    from harness.runtime import licences

    problems = licences.scan(home)
    for f in sorted(Path(home).rglob("*")):
        if f.is_file() and (".so" in f.name or f.suffix in (".pyd", ".dll", ".dylib", ".a")):
            problems.append(f"{f.relative_to(home)} is a compiled library; the readers are "
                            "pure Python")
    return problems


# Installs the declared readers unless they are installed and import.
# Returns: A line for the person.
# Errors: InstallError when nothing is pinned, uv is missing, uv fails (a hash mismatch
#   included), they do not import, or the scan finds a part outside the declared policy
#   (then nothing is installed). OSError propagates.
def install_documents() -> str:
    from harness.paths import harness_root

    decl = runtime.declared()
    if not decl:
        raise InstallError("refused: config/toolchains.yaml pins no document readers")
    found = runtime.find()
    if found is not None and runtime.preflight()["state"] == "ready":
        return f"Document readers are installed at {found.home}"
    uv = toolchains.uv()
    if uv is None:
        raise InstallError("refused: uv is not installed; run ./setup.sh first")
    dest = runtime.home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = runtime.digest(decl)
    print("    document readers: installing pypdf and openpyxl (each checked by its hash)",
          flush=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".documents-") as tmp:
        home = Path(tmp) / "home"
        readers = home / runtime.READERS
        readers.mkdir(parents=True)
        done = subprocess.run(
            [str(uv), "pip", "install", "--quiet", "--python", sys.executable, "--target",
             str(readers), "--link-mode", "copy", "--no-cache", "--require-hashes", "--only-binary", ":all:",
             "--no-deps", "--no-compile", "-r", str(harness_root() / decl["readers"])],
            cwd=tmp, env=subprocess_env({**_env(), "UV_CACHE_DIR": str(Path(tmp) / "uv-cache")},
                                        harness_tools=False),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, check=False)
        if done.returncode != 0:
            tail = " | ".join((done.stderr or done.stdout).strip().splitlines()[-4:])[-600:]
            raise InstallError(f"refused: installing the document readers failed: "
                               f"{tail or 'no output'}")
        probe = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", runtime.PROBE,
                                str(readers)],
                               cwd=tmp, env=subprocess_env(_env(), harness_tools=False), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                               check=False)
        try:
            versions = json.loads(probe.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise InstallError("refused: the document readers do not import: "
                               + (probe.stderr.strip().splitlines() or ["no output"])[-1][:300]
                               ) from None
        file_lock.rmtree(readers / "bin", ignore_errors=True)
        problems = scan(home)
        if problems:
            raise InstallError("refused: the document readers would hold parts outside the "
                               "declared licence policy: " + "; ".join(problems[:5]))
        from harness.runtime import licences

        licences.write_notices(home)
        (home / runtime.INFO).write_text(json.dumps(
            {"format": 1, "digest": digest, "versions": versions}, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    runtime._PROBED.clear()
    return (f"Document readers installed at {dest} (pypdf {versions.get('pypdf')}, openpyxl "
            f"{versions.get('openpyxl')}; wheels checked against their sha256, licence scan "
            "clean)")
