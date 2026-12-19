#!/usr/bin/env python3
# adapters/godogen_adapter/shim/rsync.py
# Purpose: `rsync` for godogen's publish.sh on Windows, which has none (nor has BusyBox, whose
#   shell runs it there): what that script asks of it and nothing else, a local copy of a
#   folder (-a) that can also remove what its source does not hold (--delete) and leave names
#   out (--exclude=<name> or --exclude='<name>/', a folder). Anything else is refused, never
#   done otherwise than rsync would.
# Used by: harness.entries.packs.tools (manifest pack.platform_adapter_tools, windows-x64), as
#   `rsync` on its host's PATH; tests/entries/test_godogen_adapter.py.

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


# Returns: (whether what the source lacks is removed, the names left out, the two folders) of
#   rsync's arguments ``args``. Errors: ValueError for any other use of it.
def parsed(args: list[str]) -> tuple[bool, list[str], str, str]:
    archive, delete, exclude, places = False, False, [], []
    for a in args:
        if a in ("-a", "--archive"):
            archive = True
        elif a == "--delete":
            delete = True
        elif a.startswith("--exclude="):
            name = a.partition("=")[2]
            if not name.rstrip("/") or any(c in name.rstrip("/") for c in "/\\*?["):
                raise ValueError(f"--exclude={name}: only a plain name can be left out")
            exclude.append(name)
        elif a.startswith("-"):
            raise ValueError(f"{a} is not supported")
        else:
            places.append(a)
    if not archive or len(places) != 2:
        raise ValueError("only `rsync -a [--delete] [--exclude=<name>] <folder> <folder>` is "
                         "supported")
    return delete, exclude, places[0], places[1]


# Returns: Whether ``p`` is left out: its name is one of ``exclude`` (one ending in / is a
#   folder's alone).
def left_out(p: Path, exclude: list[str]) -> bool:
    return any(p.name == name.rstrip("/") and (not name.endswith("/") or p.is_dir())
               for name in exclude)


# Copies what folder ``src`` holds into folder ``dst`` (made when it is not there), each file
# with its time and mode; with ``delete``, what ``dst`` holds that ``src`` does not is removed,
# except what is left out, which rsync leaves alone there too.
def mirror(src: Path, dst: Path, delete: bool, exclude: list[str]) -> None:
    if dst.is_symlink() or (dst.exists() and not dst.is_dir()):
        dst.unlink()
    dst.mkdir(parents=True, exist_ok=True)
    held = {p.name: p for p in src.iterdir() if not left_out(p, exclude)}
    if delete:
        for p in list(dst.iterdir()):
            if p.name in held or left_out(p, exclude):
                continue
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            else:
                p.unlink()
    for name, p in sorted(held.items()):
        to = dst / name
        if p.is_dir() and not p.is_symlink():
            mirror(p, to, delete, exclude)
            continue
        if to.is_dir() and not to.is_symlink():
            shutil.rmtree(to)
        shutil.copy2(p, to, follow_symlinks=False)


# Runs it with rsync's arguments ``args``: a source folder written with a / at its end is
# copied as what it holds, else as itself inside the other, as rsync does.
# Returns: The exit status: 0, 1 for a use it does not support, 23 when it could not copy.
def main(args: list[str]) -> int:
    try:
        delete, exclude, src, dst = parsed(args)
    except ValueError as exc:
        print(f"rsync: {exc} (Haskap's rsync for godogen on Windows)", file=sys.stderr)
        return 1
    source, target = Path(src), Path(dst)
    if not source.is_dir():
        print(f"rsync: {src} is not a folder", file=sys.stderr)
        return 23
    if not src.endswith(("/", os.sep)):
        target = target / source.name
    try:
        mirror(source, target, delete, exclude)
    except OSError as exc:
        print(f"rsync: {exc}", file=sys.stderr)
        return 23
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
