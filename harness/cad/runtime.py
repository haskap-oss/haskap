# harness/cad/runtime.py
# Purpose: Finds the installed CAD tools (their own Python with numpy and smlibpy, the viewer files) and says whether they are ready.
# Used by: harness.install (the CAD component), harness.cad.install, harness.cad.confined,
#   harness.cad.check, harness.agents.cad_tools, harness.runtime.toolchains (bind).
#
# The CAD tools are part of every installation: ./setup.sh installs them as it installs the other
# pinned toolchains. config/toolchains.yaml pins them (section cad); harness.cad.install builds them into install_root()/cad-<digest>, where digest covers the pins, the hash-pinned
# requirement files and the viewer lockfile, so a changed pin is a new folder and an
# installation of other pins is never used. A folder counts only when its .haskap-sha256 marker
# equals the digest (the installer writes it last). preflight() adds a check that the CAD
# Python imports the kernel, cached per installation.

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import toolchains

PREFIX = "cad-"
# Changes when the installed folder's layout changes (a new folder then).
LAYOUT = 1
# runtime.json in the folder: versions, the base interpreter, what is installed.
INFO = "runtime.json"
# The files of the viewer the review tools load.
VIEWER_FILES = ("three-cad-viewer.esm.js", "three-cad-viewer.esm.min.js", "three-cad-viewer.css")
# What a person runs to install or repair them, and what the build needs on Ubuntu (./setup.sh
# installs it with apt).
INSTALL_HINT = "./setup.sh"
COMPILER_HINT = "sudo apt install gcc g++"
# What a workflow, an agent or a check says when the CAD tools are not ready: a component of the
# installation is missing, as for any other component.
MISSING = "The CAD tools are missing from this installation: run ./setup.sh to repair it."


# One installed CAD tools folder.
@dataclass(frozen=True)
class Runtime:
    home: Path
    python: Path                       # the CAD tools' own interpreter (a venv's bin/python)
    viewer: Path | None                # the viewer's built files, or None
    versions: dict = field(default_factory=dict)
    base_prefix: str = ""              # the interpreter the venv runs on


# Returns: The cad section of config/toolchains.yaml ({} when none).
def declared() -> dict:
    return toolchains.declared().get("cad") or {}


# Returns: The sha256 hex digest of the pins: the cad section, LAYOUT, and the contents of the
#   files it names (build tools, viewer lockfile and its package.json). A
#   file that cannot be read counts as empty.
def digest(decl: dict | None = None) -> str:
    from harness.paths import harness_root

    decl = declared() if decl is None else decl
    h = hashlib.sha256(json.dumps({"layout": LAYOUT, "cad": decl}, sort_keys=True).encode())
    viewer = decl.get("viewer") or {}
    lock = str(viewer.get("lockfile") or "")
    for rel in (decl.get("build_tools"), lock,
                str(Path(lock).with_name("package.json")) if lock else ""):
        if not rel:
            continue
        try:
            h.update((harness_root() / str(rel)).read_bytes())
        except OSError:
            h.update(b"")
    return h.hexdigest()


# Returns: The folder the declared CAD tools are installed in: install_root()/cad-<digest[:12]>.
def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


# Returns: The digest recorded in a folder's marker (stripped), or "" when unreadable.
def _marker(home: Path) -> str:
    try:
        return (home / toolchains.MARKER).read_text().strip()
    except OSError:
        return ""


# Returns: runtime.json of a folder as a dict ({} when missing or not JSON).
def info(home: Path) -> dict:
    try:
        got = json.loads((home / INFO).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# Returns: The installed CAD tools of the declared pins, or None: the folder's marker equals
#   the digest and its Python exists. Files only; nothing is run.
def find() -> Runtime | None:
    decl = declared()
    if not decl:
        return None
    home = home_dir(decl)
    python = home / "python" / "bin" / "python"
    if _marker(home) != digest(decl) or not python.exists():
        return None
    meta = info(home)
    viewer = home / "viewer"
    return Runtime(home=home, python=python,
                   viewer=viewer if all((viewer / f).is_file() for f in VIEWER_FILES) else None,
                   versions=dict(meta.get("versions") or {}),
                   base_prefix=str(meta.get("base_prefix") or ""))


# Returns: The cad-* folders under install_root() that hold a marker but are not the declared
#   pins' (an earlier version), newest first by modification time.
def others() -> list[Path]:
    root = toolchains.install_root()
    want = home_dir()
    try:
        found = [p for p in root.glob(f"{PREFIX}*") if p.is_dir() and p != want and _marker(p)]
    except OSError:
        return []
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


# Returns: The compiler commands the build needs that are not on PATH ("cc", "c++").
def missing_compilers() -> list[str]:
    return [c for c, alt in (("cc", "gcc"), ("c++", "g++"))
            if not (shutil.which(c) or shutil.which(alt))]


# Returns: ["Python.h"] when the Python Haskap runs on has no C headers (the CAD tools are built
#   against them: a Python from uv has them; a system Python needs its -dev package), else [].
def missing_headers() -> list[str]:
    import sysconfig

    inc = sysconfig.get_paths().get("include") or ""
    return [] if inc and (Path(inc) / "Python.h").is_file() else ["Python.h"]


# Returns: The apt command that installs the headers missing_headers() reports.
def headers_hint() -> str:
    import sys

    return f"sudo apt install python{sys.version_info[0]}.{sys.version_info[1]}-dev"


# The import check of an installation, by (home, marker modification time): (ok, why).
_PROBED: dict[tuple[str, int], tuple[bool, str]] = {}
_PROBE = ("import json, numpy, smlibpy\n"
          "b = smlibpy.Box(1, 2, 3)\n"
          "print(json.dumps({'numpy': numpy.__version__, 'smlibpy': smlibpy.__version__,"
          " 'volume': b.volume, 'valid': b.is_valid()}))\n")


# Runs the CAD Python once on a unit box (isolated mode, 60 s), cached per installation.
# Returns: (ok, why not); ok when it printed the expected volume and validity.
def _probe(rt: Runtime) -> tuple[bool, str]:
    from harness.runtime.run_env import subprocess_env

    try:
        key = (str(rt.home), (rt.home / toolchains.MARKER).stat().st_mtime_ns)
    except OSError:
        return False, "its folder cannot be read"
    if key in _PROBED:
        return _PROBED[key]
    try:
        done = subprocess.run([str(rt.python), "-I", "-c", _PROBE], capture_output=True,
                              text=True, timeout=60, check=False, cwd=str(rt.home),
                              env=subprocess_env(harness_tools=False))
        got = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else {}
        ok = abs(float(got.get("volume", 0)) - 6.0) < 1e-6 and got.get("valid") is True
        why = "" if ok else ("its Python could not use the kernel: "
                             + ((done.stderr or done.stdout).strip().splitlines() or ["no output"])[-1][:300])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        ok, why = False, f"its Python could not be run ({type(exc).__name__}: {str(exc)[:200]})"
    _PROBED[key] = (ok, why)
    return ok, why


# Says whether the CAD tools can be used here.
# Inputs: probe=False skips running the CAD Python (files only).
# Returns: {"state": "ready"|"not_installed"|"broken", "detail": str, "fix": str, "home": str,
#   "versions": dict}. not_installed when the declared pins' folder is not complete (an
#   earlier version, missing compilers and missing Python headers are said; ./setup.sh
#   installs them and repairs the installation); broken when it is complete but its Python does
#   not run the kernel or the viewer files are missing. When ready, "reference" is the CAD
#   reference's state (harness.cad.reference.state: ready, stale or missing), which ./setup.sh
#   builds; the CAD tools work without it.
def preflight(*, probe: bool = True) -> dict:
    decl = declared()
    if not decl:
        return {"state": "not_installed", "detail": "This Haskap pins no CAD tools.", "fix": "",
                "home": "", "versions": {}}
    rt = find()
    if rt is None:
        need = []
        if missing_compilers():
            need.append(f"a C and C++ compiler ({COMPILER_HINT})")
        if missing_headers():
            need.append(f"the C headers of Python ({headers_hint()})")
        said = (f" Their build needs {' and '.join(need)}, which this computer lacks; "
                f"{INSTALL_HINT} installs them with apt." if need else "")
        earlier = (" An earlier version of the CAD tools is installed; this Haskap uses "
                   "another one." if others() else "")
        return {"state": "not_installed",
                "detail": f"CAD tools: not installed. Run {INSTALL_HINT} to repair the "
                          f"installation.{earlier}{said}",
                "fix": INSTALL_HINT, "home": str(home_dir(decl)), "versions": {}}
    base = {"home": str(rt.home), "versions": rt.versions}
    if rt.viewer is None:
        return {"state": "broken", "detail": "CAD tools: broken (the viewer files are missing). "
                "./setup.sh install cad installs them again.", "fix": "./setup.sh install cad",
                **base}
    if probe:
        ok, why = _probe(rt)
        if not ok:
            return {"state": "broken", "detail": f"CAD tools: broken ({why}). ./setup.sh install "
                    "cad installs them again.", "fix": "./setup.sh install cad", **base}
    from harness.cad import reference

    return {"state": "ready", "detail": "CAD tools: ready.", "fix": "", **base,
            "reference": reference.state(rt.home)}


# Mounts the installed CAD tools read-only in a sandbox (binds.add_ro), with the interpreter
# their Python runs on when it is not already shown. Nothing when they are not installed.
def bind(binds) -> None:
    rt = find()
    if rt is None:
        return
    binds.add_ro(rt.home)
    if rt.base_prefix and Path(rt.base_prefix).is_dir():
        binds.add_ro(Path(rt.base_prefix))
