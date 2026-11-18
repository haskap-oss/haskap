# harness/documents/runtime.py
# Purpose: Finds the installed document readers (pypdf, openpyxl) of the Documents tools and says whether they are ready.
# Used by: harness.install (the documents component), harness.documents.install,
#   harness.documents.confined, harness.agents.document_tools, harness.runtime.toolchains (bind),
#   harness.machines.capabilities (host need "documents").
#
# The readers are part of every installation: ./setup.sh installs them as it installs the other
# pinned toolchains. config/toolchains.yaml pins them (section documents, naming a hash-pinned
# requirement file); harness.documents.install puts them into install_root()/documents-<digest>
# /readers, where digest covers the section, requirement file and licence policy, so a change
# makes a new folder. A
# folder counts only when its .haskap-sha256 marker equals the digest (the installer writes it
# last). The readers are pure Python and run on the interpreter Haskap runs on (driver.py
# adds the folder to its path); Word, OpenDocument and CSV files, queries and charts use only
# Python's standard library and work without them.

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import toolchains

PREFIX = "documents-"
# Changes when the installed folder's layout changes (a new folder then).
LAYOUT = 1
INFO = "runtime.json"
READERS = "readers"
INSTALL_HINT = "./setup.sh"
MISSING = ("The document readers are missing from this installation: run ./setup.sh to "
           "repair it.")


# One installed document readers folder.
@dataclass(frozen=True)
class Runtime:
    home: Path
    readers: Path                      # the folder driver.py adds to its path
    versions: dict = field(default_factory=dict)


# Returns: The documents section of config/toolchains.yaml ({} when none).
def declared() -> dict:
    return toolchains.declared().get("documents") or {}


# Returns: The sha256 hex digest of the pins: the section, LAYOUT and the requirement file
#   it names (an unreadable file counts as empty).
def digest(decl: dict | None = None) -> str:
    from harness.paths import harness_root

    decl = declared() if decl is None else decl
    h = hashlib.sha256(json.dumps({"layout": LAYOUT, "documents": decl}, sort_keys=True).encode())
    for rel in (decl.get("readers"), decl.get("licence_policy")):
        try:
            h.update((harness_root() / str(rel or "")).read_bytes())
        except OSError:
            h.update(b"")
    return h.hexdigest()


# Returns: The folder the declared readers are installed in: install_root()/documents-<12>.
def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


# Returns: The digest in a folder's marker (stripped), or "" when unreadable.
def _marker(home: Path) -> str:
    try:
        return (home / toolchains.MARKER).read_text().strip()
    except OSError:
        return ""


# Returns: The installed readers of the declared pins, or None (files only; nothing is run).
def find() -> Runtime | None:
    decl = declared()
    if not decl:
        return None
    home = home_dir(decl)
    if _marker(home) != digest(decl) or not (home / READERS).is_dir():
        return None
    try:
        meta = json.loads((home / INFO).read_text())
    except (OSError, ValueError):
        meta = {}
    return Runtime(home=home, readers=home / READERS,
                   versions=dict((meta if isinstance(meta, dict) else {}).get("versions") or {}))


# Imports the readers from their folder on Haskap's interpreter (isolated, no site packages)
# and prints their versions as JSON; argv[1] is the folder.
PROBE = ("import json, sys\nsys.path.append(sys.argv[1])\n"
         "from importlib.metadata import version\nimport pypdf, openpyxl\n"
         "print(json.dumps({n: version(n) for n in ('pypdf', 'openpyxl', 'et-xmlfile')}))\n")
_PROBED: dict[tuple[str, int], tuple[bool, str]] = {}


# Runs PROBE once per installation (cached by its marker's modification time).
# Returns: (ok, why not).
def _probe(rt: Runtime) -> tuple[bool, str]:
    from harness.runtime.run_env import subprocess_env

    try:
        key = (str(rt.home), (rt.home / toolchains.MARKER).stat().st_mtime_ns)
    except OSError:
        return False, "its folder cannot be read"
    if key in _PROBED:
        return _PROBED[key]
    try:
        done = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", PROBE, str(rt.readers)],
                              capture_output=True, text=True, timeout=60, check=False,
                              cwd=str(rt.home), env=subprocess_env(harness_tools=False))
        ok = done.returncode == 0 and "pypdf" in json.loads(done.stdout.strip().splitlines()[-1])
        why = "" if ok else ("they could not be imported: " + (
            (done.stderr or done.stdout).strip().splitlines() or ["no output"])[-1][:300])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        ok, why = False, f"they could not be checked ({type(exc).__name__})"
    _PROBED[key] = (ok, why)
    return ok, why


# Says whether the document readers can be used here.
# Inputs: probe=False skips importing them (files only).
# Returns: {"state": "ready"|"not_installed"|"broken", "detail", "fix", "home", "versions"}.
def preflight(*, probe: bool = True) -> dict:
    decl = declared()
    if not decl:
        return {"state": "not_installed", "detail": "This Haskap pins no document readers.",
                "fix": "", "home": "", "versions": {}}
    rt = find()
    if rt is None:
        return {"state": "not_installed",
                "detail": f"Document readers: not installed. Run {INSTALL_HINT} to repair the "
                          "installation.", "fix": INSTALL_HINT, "home": str(home_dir(decl)),
                "versions": {}}
    base = {"home": str(rt.home), "versions": rt.versions}
    if probe:
        ok, why = _probe(rt)
        if not ok:
            return {"state": "broken", "detail": f"Document readers: broken ({why}). "
                    "./setup.sh install documents installs them again.",
                    "fix": "./setup.sh install documents", **base}
    return {"state": "ready", "detail": "Document readers: ready.", "fix": "", **base}


# Mounts the installed readers read-only in a sandbox (binds.add_ro); nothing when they are
# not installed.
def bind(binds) -> None:
    rt = find()
    if rt is not None:
        binds.add_ro(rt.home)
