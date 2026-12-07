# harness/runtime/dep_set.py
# Purpose: The exact pins of a tree's Python lockfile, read as data.
# Used by: adapters._shared.project_deps.
# A project's lockfile pins are what an entry installs for it instead of its manifests'
# ranges (adapters._shared.project_deps). Everything is read as data: nothing in the tree is
# run.

from __future__ import annotations

import json
import re
from pathlib import Path

# Python lockfiles, in the order they are read.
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
