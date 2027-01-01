# harness/runtime/own_data.py
# Purpose: Decides whether a path named in a run's records belongs to this installation and may be followed.
# Used by: harness.paths, harness.ui.conversation_list (its native part, for followed).
# A run's records name places by absolute path: the ticket it started from
# (run_start.ticket_path), its working copy and source repository (working_copy,
# working-state/index.jsonl), a relocation. Code that reads a run (the resume preview,
# harness resume, the run page, the working-copy check) would otherwise follow them
# anywhere: a run directory copied elsewhere (for example a live run read with an
# isolated HASKAP_HOME) would read the live installation's ticket and run git in its
# working copy.
# Rule: a recorded path inside another Haskap installation's folder is not followed.
# Such a folder is an ancestor named like a checkout's haskap-data folder or an XDG
# Haskap folder (haskap or the legacy name, legacy_names.LEGACY, under share, state, .config or .cache), or one that
# holds the root marker (.haskap-root.json, a custom HASKAP_HOME), and that is not one of
# this installation's own places (roots()). A path outside every Haskap folder (a ticket
# named on the command line, the person's repository, a custom copy_root) is followed.
# Paths are also judged resolved, so a symlink from this installation's folder into
# another one's does not make that one's files ours. The decision uses names, path
# resolution and lexists() of the marker only. The functions here only decide; the
# callers are what refuse to open, list or run anything under a refused path.
# Many paths are judged together (other_installations, followed): the links are followed and the
# markers looked for in Rust (harness/platform/shared/native/src/runtime/own_data.rs), which lets
# Python's other threads go first a fixed number of times for a list, never once for a path. Nothing
# is remembered between two calls.

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from harness.platform import native

_RULES = native.part("own_data")

# The XDG base directories' last components, under which ``haskap`` (or the
# earlier name) is a Haskap folder: ~/.local/share, ~/.config, ~/.local/state,
# ~/.cache.
_XDG_PARENTS = (("share", ".local"), ("state", ".local"), (".config", None), (".cache", None))


# Returns p with ~ expanded and made absolute, no link followed.
def _written(p: str | Path) -> str:
    return os.path.abspath(os.path.expanduser(str(p)))


# Tells whether path is root or lies under it (both already normalised strings).
def _within(path: str, root: str) -> bool:
    # normcase: Windows compares paths without case (a no-op elsewhere).
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# Returns this installation's own places, resolved and without duplicates.
# Returns: Haskap's home (root), settings, state, data and cache folders, each data kind's
#   default folder, and $HASKAP_TOOLCHAINS when set; the places a record may name.
def roots() -> list[str]:
    from harness import paths

    places: list[Path] = [paths.haskap_home(), paths.config_dir(), paths.state_dir(),
                          paths.data_dir(), paths.cache_dir()]
    places += [paths.default_location(kind) for kind in paths.DATA_KINDS]
    toolchains = (paths.env("TOOLCHAINS") or "").strip()
    if toolchains:
        places.append(Path(toolchains))
    written = [_written(p) for p in places]
    # (One that cannot be followed is ours as it is written: what it leads to is then judged as anyone's.)
    return list(dict.fromkeys(led[0] if led else as_written for led, as_written in
                              zip(_RULES.led(written, [], ""), written, strict=True)))


# Tells by name alone whether d is a Haskap folder: a folder named haskap-data, or
# haskap or the legacy name directly under share or state inside .local, or under .config or .cache.
# A Haskap folder under a custom XDG_*_HOME with other names is not recognised here.
def _named(d: Path) -> bool:
    from harness.paths import APP, ROOT_DIR_NAME
    from harness.runtime.legacy_names import LEGACY

    if d.name == ROOT_DIR_NAME:
        return True
    return d.name in (APP, LEGACY) and any(
        d.parent.name == parent and (grand is None or d.parent.parent.name == grand)
        for parent, grand in _XDG_PARENTS)


# Yields p and then each of its parents, stopping before the filesystem root.
def _ancestors(p: Path):
    for d in (p, *p.parents):
        if str(d) == d.anchor:
            return
        yield d


# Returns the nearest of path and its parents that is a Haskap folder by name, or "".
def _nearest_named(path: str) -> str:
    return next((str(d) for d in _ancestors(Path(path)) if _named(d)), "")


# Finds the other Haskap installation's folder that path lies in.
# Inputs: path as named by a record; a relative or empty path is never judged.
# Returns: That folder as a string, or "" when path is empty, relative, inside one of
#   roots(), or in no Haskap folder.
# Side effects: Resolves path (symlinks) and calls lexists for the root marker on the
#   resolved path's ancestors.
# First by the path as written: if it is not inside this installation's places, the
# nearest ancestor that is a Haskap folder by name is returned, before anything is
# resolved. Then by the resolved path: inside our places is "", else the nearest ancestor
# that is a Haskap folder by name or holds the root marker.
def other_installation(path: str | Path) -> str:
    found = other_installations([path])[0]
    if found is None:
        raise OSError(f"{path} cannot be followed")
    return found


# other_installation for each of paths, None for one that cannot be followed.
def other_installations(paths: Iterable[str | Path]) -> list[str | None]:
    from harness.runtime.root_move import MARKER

    texts = [str(path or "") for path in paths]
    found: dict[str, str | None] = dict.fromkeys(texts, "")
    written: dict[str, str] = {}
    for text in found:
        try:
            if text and os.path.isabs(os.path.expanduser(text)):
                written[text] = _written(text)
        except (OSError, ValueError):
            found[text] = None
    if written:
        own = roots()
        for text, place in written.items():
            if not any(_within(place, r) for r in own):
                found[text] = _nearest_named(place)
        left = [text for text in written if not found[text]]
        for text, led in zip(left, _RULES.led([written[text] for text in left], own, MARKER) if left else (),
                             strict=True):
            if led is None:
                found[text] = None
            elif not any(_within(led[0], r) for r in own):
                # (Both are the path or above it: the longer is the nearer.)
                found[text] = max(_nearest_named(led[0]), led[1], key=len)
    return [found[text] for text in texts]


# Returns where each recorded path is now (harness.runtime.storage.current_paths), as a string.
# Returns: "" for an empty path and for one in another installation's folder (refusal's rule);
#   otherwise the current place, or the path as recorded when no mapped place exists; None for
#   one that cannot be followed.
def followed(recorded: Iterable[object]) -> list[str | None]:
    return ["" if other else None if other is None else now for other, now in _judged(recorded)]


# Returns for each path as recorded the other installation's folder it is in (other_installations)
#   and where it is now, both "" for an empty one.
# A path in another installation's folder as recorded is judged again where it is now
# (harness.runtime.storage.current_paths), so this installation's own folder, moved since the record
# was written, is still its own. A path that is fine as recorded is not judged again.
def _judged(recorded: Iterable[object]) -> list[tuple[str | None, str]]:
    from harness.runtime import storage

    texts = [str(path or "") for path in recorded]
    each = [text for text in dict.fromkeys(texts) if text]
    now = {"": "", **dict(zip(each, map(str, storage.current_paths(each)), strict=True))}
    other = {"": "", **dict(zip(each, other_installations(each), strict=True))}
    moved = [text for text in each if other[text] and now[text] != text]
    other.update(zip(moved, other_installations([now[text] for text in moved]), strict=True))
    return [(other[text], now[text]) for text in texts]


# Explains why a path named by a run's records is not followed.
# Inputs: what names the path in the message.
# Returns: The reason as one sentence, or "" when the path may be followed.
# Errors: OSError for one that cannot be followed.
def refusal(path: str | Path, what: str = "the path") -> str:
    other = _judged([path])[0][0]
    if other is None:
        raise OSError(f"{path} cannot be followed")
    if not other:
        return ""
    return (f"{what} {path} is in another Haskap installation's data ({other}), not this "
            "one's: it is not read (a run's records copied from elsewhere name the places "
            "of the installation they came from)")
