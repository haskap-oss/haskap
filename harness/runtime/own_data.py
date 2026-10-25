# harness/runtime/own_data.py
# Purpose: Decides whether a path named in a run's records belongs to this installation and may be followed.
# Used by: harness.cli, harness.paths, harness.github.publish, harness.loop.engine,
#   harness.decide.execution_evidence, and 10 other modules.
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

from __future__ import annotations

import os
from pathlib import Path

# The XDG base directories' last components, under which ``haskap`` (or the
# earlier name) is a Haskap folder: ~/.local/share, ~/.config, ~/.local/state,
# ~/.cache.
_XDG_PARENTS = (("share", ".local"), ("state", ".local"), (".config", None), (".cache", None))


# Returns p with ~ expanded, made absolute and resolved (symlinks followed).
def _real(p: str | Path) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(p))))


# Tells whether path is root or lies under it (both already normalised strings).
def _within(path: str, root: str) -> bool:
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
    out: list[str] = []
    for p in places:
        r = _real(p)
        if r not in out:
            out.append(r)
    return out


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


# Tells whether d holds the root marker; checked with lexists (lstat), never opened.
def _marked(d: Path) -> bool:
    from harness.runtime.root_move import MARKER

    try:
        return os.path.lexists(d / MARKER)
    except OSError:
        return False


# Yields p and then each of its parents, stopping before the filesystem root.
def _ancestors(p: Path):
    for d in (p, *p.parents):
        if str(d) == d.anchor:
            return
        yield d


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
    text = str(path or "")
    if not text or not os.path.isabs(os.path.expanduser(text)):
        return ""
    own = roots()
    written = os.path.abspath(os.path.expanduser(text))
    if not any(_within(written, r) for r in own):
        hit = next((d for d in _ancestors(Path(written)) if _named(d)), None)
        if hit is not None:
            return str(hit)
    real = _real(text)
    if any(_within(real, r) for r in own):
        return ""
    return next((str(d) for d in _ancestors(Path(real)) if _named(d) or _marked(d)), "")


# Returns where a recorded path is now (harness.paths.current_path), as a string.
# Returns: "" for an empty path and for one refusal() refuses; otherwise the current place,
#   or the path as recorded when no mapped place exists.
def followed(recorded: str | Path | None) -> str:
    from harness.paths import current_path

    text = str(recorded or "")
    if not text or refusal(text):
        return ""
    return str(current_path(text))


# Explains why a path named by a run's records is not followed.
# Inputs: what names the path in the message.
# Returns: The reason as one sentence, or "" when the path may be followed.
# A path in another installation's folder as recorded is judged again where it is now
# (harness.paths.current_path), so this installation's own folder, moved since the record
# was written, is still its own. A path that is fine as recorded is not judged again.
def refusal(path: str | Path, what: str = "the path") -> str:
    from harness.paths import current_path

    text = str(path or "")
    other = other_installation(text) if text else ""
    if other and str(current_path(text)) != text:
        other = other_installation(current_path(text))
    if not other:
        return ""
    return (f"{what} {path} is in another Haskap installation's data ({other}), not this "
            "one's: it is not read (a run's records copied from elsewhere name the places "
            "of the installation they came from)")


# Returns the run directory a record names by run id (resumed_from, a helper's origin).
# Returns: runs_root / name for a plain name; None for an empty name, "." or "..", or one
#   with a path separator or NUL. Existence is not checked.
# Such a value would join to wherever it names (another installation's runs, a live
# instance's), so it is not followed.
def run_named(runs_root: str | Path, name) -> Path | None:
    text = str(name or "")
    if not text or text in (".", "..") or "/" in text or os.sep in text or "\0" in text:
        return None
    return Path(runs_root) / text


# Returns base / rel for a path a record names relative to base (a checkpoint's file, a
# measurement's output), or None where it would leave base.
# Returns: None for an empty rel, one starting with "/" or "~", one containing NUL, or one
#   with a ".." part; otherwise base / rel.
# Judged by name only, so nothing is touched; a symlink inside base is not detected.
def inside(base: str | Path, rel) -> Path | None:
    text = str(rel or "")
    if not text or text.startswith(("/", "~")) or "\0" in text:
        return None
    if any(part == ".." for part in Path(text).parts):
        return None
    return Path(base) / text
