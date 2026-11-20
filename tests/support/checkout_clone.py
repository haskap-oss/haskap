# tests/support/checkout_clone.py
# Purpose: Copies this checkout's working tree so a test can run Haskap from it as from a separate clone.
# Used by: tests/security/test_checkout_data_hidden_under_another_root.py.
# The copy can live under any directory name and gets its own `haskap-data`, never this
# checkout's. It holds every tracked and untracked (not ignored) file as it is now (a
# checkout without .git, as in the desktop app's backend image: every source file), so it runs
# exactly the tree under test, and the pinned OpenHands SDK copy (system_upstream/openhands-sdk,
# which git ignores but for its record), as a release carries it. The SDK is imported from the
# copy (PYTHONPATH), as the editable install would from a clone of its own, so a sandbox that
# binds only the copy still finds it.

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENDORED = tuple(f"system_upstream/openhands-sdk/{p}" for p in (
    "openhands-sdk", "openhands-tools", "openhands-workspace", "openhands-agent-server"))


# What a checkout that is not a git work tree (the desktop app's backend image, built from
# a source-only context without .git) holds that is not part of its tree: made by setup,
# by a run or by tools. Mirrors the image context's own exclusions
# (desktop/windows/backend/desktop.py, EXCLUDED_PARTS).
UNTRACKED_PARTS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", "haskap-data", "dist", ".DS_Store"})


# Lists the working tree's files relative to ROOT: git's tracked and untracked (not
# ignored) files and the pinned copies a release carries (upstream.bundled_files), or, where ROOT is not a git work tree, every file outside
# UNTRACKED_PARTS (symlinks not followed).
# Errors: subprocess.CalledProcessError when git fails in a work tree.
def _listed() -> list[str]:
    if not (ROOT / ".git").exists():
        out = []
        for here, dirs, files in os.walk(ROOT):
            dirs[:] = sorted(d for d in dirs if d not in UNTRACKED_PARTS
                             and not os.path.islink(os.path.join(here, d)))
            rel = os.path.relpath(here, ROOT)
            out += [n if rel == "." else f"{rel}/{n}" for n in sorted(files)
                    if n not in UNTRACKED_PARTS]
            out += [d if rel == "." else f"{rel}/{d}" for d in os.listdir(here)
                    if os.path.islink(os.path.join(here, d))
                    and os.path.isdir(os.path.join(here, d))]
        return out
    from harness.entries import upstream

    return [*subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard",
                             "-z"], capture_output=True, check=True).stdout.decode().split("\0"),
            *upstream.bundled_files(ROOT)]


# Copies the working tree (_listed) to `dest`, which must not exist.
# Returns: dest. Symlinks are copied as symlinks; anything under haskap-data/ is skipped.
# Errors: subprocess.CalledProcessError from git; FileExistsError when dest exists;
#   AssertionError when setup.sh or pyproject.toml is missing from the copy.
def copy_tree(dest: Path) -> Path:
    listed = _listed()
    dest.mkdir(parents=True)
    for rel in filter(None, listed):
        src = ROOT / rel
        if not os.path.lexists(src) or rel.startswith("haskap-data/"):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            os.symlink(os.readlink(src), target)
        else:
            shutil.copy2(src, target)
    assert (dest / "setup.sh").is_file() and (dest / "pyproject.toml").is_file()
    return dest


# The PYTHONPATH for the copy: the copy itself and its OpenHands SDK packages.
def pythonpath(clone: Path) -> str:
    return os.pathsep.join([str(clone), *(str(clone / v) for v in VENDORED)])


# Returns `base` adjusted for a process of the copy's Haskap in its default layout.
# HASKAP_LAYOUT, HASKAP_HOME and HASKAP_DATA_HOME are removed so the data root is
# `<clone>/haskap-data`; PYTHONPATH is replaced with `pythonpath(clone)`.
def env(clone: Path, base: dict[str, str]) -> dict[str, str]:
    out = {k: v for k, v in base.items()
           if k not in ("HASKAP_LAYOUT", "HASKAP_HOME", "HASKAP_DATA_HOME", "PYTHONPATH")}
    out["PYTHONPATH"] = pythonpath(clone)
    return out
