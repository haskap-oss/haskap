# tests/support/checkout_clone.py
# Purpose: Copies this checkout's working tree so a test can run Haskap from it as from a separate clone.
# Used by: tests/security/test_checkout_data_hidden_under_another_root.py.
# The copy can live under any directory name and gets its own `haskap-data`, never this
# checkout's. It holds every tracked and untracked (not ignored) file as it is now, so it runs
# exactly the tree under test. The vendored SDK is imported from the copy (PYTHONPATH), as the
# editable install would from a clone of its own, so a sandbox that binds only the copy still
# finds it.

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENDORED = ("vendor/openhands-sdk/openhands-sdk", "vendor/openhands-sdk/openhands-tools",
            "vendor/openhands-sdk/openhands-workspace", "vendor/openhands-sdk/openhands-agent-server")


# Copies the working tree (git tracked and untracked, not ignored) to `dest`, which must not exist.
# Returns: dest. Symlinks are copied as symlinks; anything under haskap-data/ is skipped.
# Errors: subprocess.CalledProcessError from git; FileExistsError when dest exists;
#   AssertionError when setup.sh or pyproject.toml is missing from the copy.
def copy_tree(dest: Path) -> Path:
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard", "-z"],
                            capture_output=True, check=True).stdout.decode().split("\0")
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


# The PYTHONPATH for the copy: the copy itself and its vendored SDK packages.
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
