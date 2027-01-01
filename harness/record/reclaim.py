# harness/record/reclaim.py
# Purpose: Restores the harness user's access to Haskap's own files after an agent changed their mode.
# Used by: harness.cli, harness.record.{audit,jsonl}, harness.runtime.host_git,
#   harness.ui.server.
# What a confined process can do to a record it did not write (harness.runtime.confine):
# content integrity is held by Landlock, which refuses writes, truncation, rename,
# unlink and link outside the process's own directories whatever the mode says; this
# module plays no part in it. Metadata is not held by the kernel: Landlock does not
# govern chmod or utime, and the process runs as the same user. (A read-only mount view
# would prevent it, but Ubuntu's bwrap-userns-restrict AppArmor profile refuses the mount
# namespace it needs.) So modes are restored here, and no decision reads a file
# timestamp (retention ages archives by the time recorded in their marker). The
# restore gives the owner read and write on files and read, write and search on
# directories, and removes write for other users, which no umask grants.
# Why the restore cannot be turned against the harness: it works only below an anchor
# (a registered root: the runs, archive, copy, worktree and snapshot roots a config
# names, or a root the calling code passes); from the anchor down every step goes
# through a directory descriptor the harness holds (harness.runtime.anchored), each
# entry is examined and changed through its parent's descriptor without following
# symlinks, and directories are entered with O_NOFOLLOW. A symlink at any component is
# neither followed nor changed; a directory swapped after it was opened changes
# nothing, because the held descriptor is the one that was opened. Only entries owned
# by the effective user are changed.

from __future__ import annotations

import contextlib
import os
import stat
import sys
from collections.abc import Iterable
from pathlib import Path

from harness.runtime.anchored import UnsafePath, descend, open_anchor

# Registered spelling -> the real directory it names.
_ROOTS: dict[Path, Path] = {}

_FILE, _DIR = stat.S_IRUSR | stat.S_IWUSR, stat.S_IRWXU
# Other-write only: no umask grants it, so its presence means someone set it.
# Group write is what a umask of 002 gives the harness's own files.
_OTHERS_WRITE = stat.S_IWOTH


# Registers roots under which access may be restored (process-wide, in _ROOTS).
# Side effects: Adds each root's absolute spelling and its resolved real path to _ROOTS.
def register(*roots: Path | str) -> None:
    for r in roots:
        spelled = Path(os.path.abspath(Path(r).expanduser()))
        _ROOTS[spelled] = Path(os.path.realpath(spelled))


# Finds the anchor for `path` lexically, never resolving anything below the anchor; the
#   deepest matching anchor wins.
# Inputs: root, when given, is the only candidate anchor; otherwise the registered roots.
# Returns: (spelled anchor, real anchor, names below it), or None when path is not under one.
def _anchor(path: Path | str, root: Path | str | None) -> tuple[Path, Path, list[str]] | None:
    p = Path(os.path.abspath(path))
    if root is not None:
        spelled = Path(os.path.abspath(root))
        candidates = {spelled: Path(os.path.realpath(spelled))}
    else:
        candidates = _ROOTS
    for spelled in sorted(candidates, key=lambda x: len(x.parts), reverse=True):
        if p == spelled or spelled in p.parents:
            return spelled, candidates[spelled], list(p.relative_to(spelled).parts)
    return None


# Restores one entry's mode through its parent's descriptor, without following symlinks.
# Returns: (changed, enterable): changed is (shown path, old mode) or None when nothing
#   changed (missing, a symlink, owned by another user, already correct, or the chmod
#   was refused); enterable says whether it is a directory that may be entered (False for
#   a symlink or a refused change).
# Side effects: chmod of the entry.
def _fix_at(dir_fd: int, name: str, shown: Path) -> tuple[tuple[str, int] | None, bool]:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None, False
    if stat.S_ISLNK(st.st_mode):
        return None, False
    is_dir = stat.S_ISDIR(st.st_mode)
    if st.st_uid != os.geteuid():
        return None, is_dir
    mode = stat.S_IMODE(st.st_mode)
    fixed = (mode | (_DIR if is_dir else _FILE)) & ~_OTHERS_WRITE
    if fixed == mode:
        return None, is_dir
    try:
        # AT_SYMLINK_NOFOLLOW: an entry swapped for a link after the stat is
        # refused here, never followed.
        os.chmod(name, fixed, dir_fd=dir_fd, follow_symlinks=False)
    except (OSError, NotImplementedError, ValueError):
        # ValueError: how CPython reports the kernel refusing to change a
        # link's mode through a directory descriptor: the refusal we want.
        return None, False
    return (str(shown), mode), is_dir


# Restores the anchor directory's own mode by name (the harness named it), never through a symlink.
# Returns: (path, old mode) when changed, else None (missing, not a directory, another
#   user's, already correct, or refused).
def _fix_anchor(real: Path) -> tuple[str, int] | None:
    try:
        st = os.lstat(real)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        return None
    mode = stat.S_IMODE(st.st_mode)
    fixed = (mode | _DIR) & ~_OTHERS_WRITE
    if fixed == mode:
        return None
    try:
        os.chmod(real, fixed, follow_symlinks=False)
    except (OSError, NotImplementedError, ValueError):
        return None
    return str(real), mode


# Restores the anchor and each directory down to the parent of names[-1], entering each
#   only through the descriptor of the one above it.
# Returns: An open descriptor of names[-1]'s parent (the caller closes it), or None when a
#   component is a symlink, missing, not a directory or cannot be opened.
# Side effects: Appends each change to `changed`; chmod of the directories on the way.
def _walk_to(real: Path, spelled: Path, names: list[str], changed: list) -> int | None:
    if (c := _fix_anchor(real)):
        changed.append(c)
    try:
        fd = open_anchor(real)
    except OSError:
        return None
    shown = spelled
    for name in names[:-1]:
        shown = shown / name
        c, is_dir = _fix_at(fd, name, shown)
        if c:
            changed.append(c)
        try:
            child = descend(fd, name) if is_dir else None
        except (UnsafePath, OSError):
            child = None
        os.close(fd)
        if child is None:
            return None
        fd = child
    return fd


# Restores access along the path from the anchor to `path`, parents first (a directory
#   without search permission hides everything below it).
# Inputs: root is the anchor; without it, the registered root that holds path.
# Returns: The (path, old mode) pairs changed; [] when path is under no anchor.
def restore(path: Path | str, *, root: Path | str | None = None) -> list[tuple[str, int]]:
    if sys.platform == "win32":
        return []           # (no mode bits there: a jail's access list is restored by its launcher)
    found = _anchor(path, root)
    if found is None:
        return []
    spelled, real, names = found
    changed: list[tuple[str, int]] = []
    if not names:
        if (c := _fix_anchor(real)):
            changed.append(c)
        return changed
    fd = _walk_to(real, spelled, names, changed)
    if fd is not None:
        try:
            c, _ = _fix_at(fd, names[-1], spelled.joinpath(*names))
            if c:
                changed.append(c)
        finally:
            os.close(fd)
    return changed


# Restores access to `target` and everything under it, below an anchor (root, or the
#   registered root that holds target). No symlink (the target, a parent or an entry
#   within) is followed.
# Returns: The (path, old mode) pairs changed.
def restore_tree(target: Path | str, *, root: Path | str | None = None) -> list[tuple[str, int]]:
    if sys.platform == "win32":
        return []           # (no mode bits there: a jail's access list is restored by its launcher)
    found = _anchor(target, root)
    if found is None:
        return []
    spelled, real, names = found
    changed: list[tuple[str, int]] = []
    if names:
        parent = _walk_to(real, spelled, names, changed)
        if parent is None:
            return changed
        try:
            c, is_dir = _fix_at(parent, names[-1], spelled.joinpath(*names))
            if c:
                changed.append(c)
            try:
                top = descend(parent, names[-1]) if is_dir else None
            except (UnsafePath, OSError):
                top = None
        finally:
            os.close(parent)
        if top is None:
            return changed
    else:
        if (c := _fix_anchor(real)):
            changed.append(c)
        try:
            top = open_anchor(real)
        except OSError:
            return changed
    stack = [(top, spelled.joinpath(*names))]
    while stack:
        fd, shown = stack.pop()
        try:
            with os.scandir(fd) as entries:
                listed = [e.name for e in entries]
        except OSError:
            listed = []
        for name in listed:
            c, is_dir = _fix_at(fd, name, shown / name)
            if c:
                changed.append(c)
            if is_dir:
                with contextlib.suppress(UnsafePath, OSError):
                    stack.append((descend(fd, name), shown / name))
        os.close(fd)
    return changed


# Restores access below the registered root that holds `path`, for a reader that was
#   refused access, and prints a note on stderr for each change.
# Returns: The (path, old mode) pairs changed; empty when nothing could be restored, in
#   which case the caller re-raises its PermissionError.
def after_denied(path: Path | str) -> list[tuple[str, int]]:
    from harness.runtime.text_words import named

    changed = restore(path)
    for p, mode in changed:
        print(f"note: restored owner access to {named(p, 400)} (its mode had been changed to "
              f"{mode:04o} after the harness wrote it; its content is unaffected)",
              file=sys.stderr)
    return changed


# Registers the roots a config names: runs, archive, copies, worktrees and snapshots
#   (attributes that are missing or empty are skipped).
def register_config(config) -> None:
    register(*(p for p in (
        getattr(config, "runs_root", None),
        getattr(config, "resolved_archive_root", None),
        getattr(config, "resolved_copy_root", None),
        getattr(config, "worktree_root", None),
        getattr(config, "resolved_snapshot_root", None)) if p))


# Returns: Each change as {"path", "mode_found"} with the old mode in octal.
def describe(changed: Iterable[tuple[str, int]]) -> list[dict]:
    return [{"path": p, "mode_found": f"{m:04o}"} for p, m in changed]
