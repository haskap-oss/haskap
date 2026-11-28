# harness/runtime/plain_copy.py
# Purpose: Copies a folder that confined code could write, without ever following a link in it.
# Used by: harness.loop.measure, harness.host.graph.
# Copies the regular files and folders of src into dest and leaves out every link (dangling
# or not) and every other kind of entry (a pipe, a socket, a device), so the host never reads
# through a link the confined code made to some file outside the folder.
# Errors: OSError when src cannot be read or dest written.

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path


def _skip(folder: str, names: list[str]) -> list[str]:
    left_out = []
    for name in names:
        try:
            mode = os.lstat(os.path.join(folder, name)).st_mode
        except OSError:
            left_out.append(name)
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            left_out.append(name)
    return left_out


# Returns: Nothing; dest has the plain files and folders of src.
def copy_plain(src: Path, dest: Path, *, dirs_exist_ok: bool = False) -> None:
    shutil.copytree(src, dest, symlinks=True, ignore=_skip, dirs_exist_ok=dirs_exist_ok)
