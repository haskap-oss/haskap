# harness/runtime/dep_set.py
# Purpose: A tree's dependency set: declared and locked dependencies, what an environment holds, and what differs.
# Used by: adapters._shared.project_deps.
# A tree's dependency set: what it declares and locks, and what an environment built for
# it holds. A candidate is reproducible only from what its tree declares: a package an agent
# installed without declaring it passes by accident and is missing when the tree is rebuilt.
# For a tree this reads its manifests and lockfiles by digest (files, digest), the names it
# declares and the exact pins of its Python lockfile (declared, lock_pins; the pins are what
# run_python.install_declared installs), what an environment holds beyond the run's own
# environment and the tree's declarations (record: undeclared), and what of its files cannot
# be rebuilt from (problems, through dep_files.contradictions). compare says what differs
# between the set a candidate was verified with and the set rebuilt from its tree.
# Everything is read as data: nothing in the tree or the environment is run.

from __future__ import annotations

import json
import re
from pathlib import Path

# Manifests: what a tree declares (Python, then JavaScript).
MANIFESTS = ("requirements.txt", "requirements-dev.txt", "requirements-test.txt",
             "requirements_test.txt", "test-requirements.txt", "pyproject.toml", "setup.cfg",
             "setup.py", "Pipfile", "package.json", "pnpm-workspace.yaml")
# Lockfiles: the exact versions resolved. The Python ones are installed from
# (``lock_pins``); npm's by ``npm ci`` and pnpm's by ``pnpm install
# --frozen-lockfile`` where an application is started (``node_install``,
# harness.specialists.launch), and are part of the digest here, with a pnpm
# workspace's packages' package.json files.
LOCKS = ("uv.lock", "pylock.toml", "poetry.lock", "Pipfile.lock", "pdm.lock",
         "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml")
PYTHON_LOCKS = ("uv.lock", "pylock.toml", "poetry.lock", "Pipfile.lock")
_MAX = 2_000_000
_PIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+!_-]{0,63}$")


# Returns a distribution name normalised as the installed listing has it (runs of -_. become -, lowercased).
def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name or "").strip()).lower()


# Returns the first _MAX bytes of a regular file, or b"" when it is missing, not a regular
# file, a symbolic link (final component only) or unreadable. The whole file is read before
# it is cut.
def _read(p: Path) -> bytes:
    if not p.is_file() or p.is_symlink():
        return b""
    try:
        return p.read_bytes()[:_MAX]
    except OSError:
        return b""


# Reads the exact registry pins of the tree's Python lockfile.
# Returns: (lockfile name, sorted ["name==version", ...]) from the first of PYTHON_LOCKS
# (uv.lock, pylock.toml, poetry.lock, Pipfile.lock) that yields at least one pin; ("", [])
# when none does. A lockfile that does not parse is skipped. Virtual, editable, path and
# directory sources are not pins; names and versions that do not match _PIN and _VERSION are
# dropped, so a lockfile value can never become an installer option.
def lock_pins(tree: Path) -> tuple[str, list[str]]:
    import tomllib

    tree = Path(tree)
    for name in PYTHON_LOCKS:
        raw = _read(tree / name)
        if not raw:
            continue
        pairs: list[tuple[str, str]] = []
        try:
            if name == "Pipfile.lock":
                data = json.loads(raw.decode("utf-8", "replace"))
                for section in ("default", "develop"):
                    for n, v in (data.get(section) or {}).items():
                        ver = str((v or {}).get("version") or "").lstrip("=")
                        if ver:
                            pairs.append((n, ver))
            else:
                data = tomllib.loads(raw.decode("utf-8", "replace"))
                for pkg in data.get("packages" if name == "pylock.toml" else "package") or ():
                    if not isinstance(pkg, dict):
                        continue
                    src = pkg.get("source") or {}
                    local = {"virtual", "editable", "path", "directory"}
                    # uv.lock names the source; pylock.toml has the key itself.
                    if (isinstance(src, dict) and local & set(src)) or local & set(pkg):
                        continue
                    if pkg.get("name") and pkg.get("version"):
                        pairs.append((str(pkg["name"]), str(pkg["version"])))
        except (ValueError, TypeError, AttributeError):
            continue
        pins = sorted({f"{norm(n)}=={v}" for n, v in pairs
                       if _PIN.match(str(n)) and _VERSION.match(str(v))})
        if pins:
            return name, pins
    return "", []


# Returns the sorted normalised names the tree declares: its manifests' (run_python.declared) and its lockfile pins'.
def declared(tree: Path) -> list[str]:
    from harness.runtime import run_python

    names = {norm(n) for n in run_python.declared(Path(tree))[2]}
    names |= {p.split("==", 1)[0] for p in lock_pins(tree)[1]}
    return sorted(names)


