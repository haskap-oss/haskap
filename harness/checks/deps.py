# harness/checks/deps.py
# Purpose: Extracts which dependencies a unified diff adds or removes, and the dependency files it leaves unreadable or contradictory.
# Used by: harness.checks.candidate.
# Whether a dependency exists or is vulnerable is looked up by harness.checks.packages; which
# dependencies changed is decided here, so a builder cannot hide a new one by not mentioning it. Most manifests and lockfiles
# are read line by line from the diff. pyproject.toml, Cargo.toml, pnpm-lock.yaml and
# pnpm-workspace.yaml are read by their structure (harness.runtime.dep_files): both versions
# are parsed and compared, so the project's own version is never a package; what cannot be
# read or contradicts itself is reported in DependencyView.problems rather than guessed. The diff's lines and
# hunks are read in Rust: harness/platform/shared/native/src/checks/deps.rs.

from __future__ import annotations

from dataclasses import dataclass

from harness.platform import native

_RULES = native.part("deps")


# One dependency added (`added`) or removed in `manifest` (a manifest or lockfile path);
# `spec` is the version or range, "" when the line gives none.
@dataclass(frozen=True)
class DependencyChange:
    manifest: str
    name: str
    spec: str
    added: bool


# Returns: (file, name, spec, added) rows of the Rust reader as changes.
def _changes(rows) -> list[DependencyChange]:
    return [DependencyChange(*row) for row in rows]


# ------------------------------------------------------------------ by structure
#
# pyproject.toml, Cargo.toml and pnpm-lock.yaml are read as what they are
# (harness.runtime.dep_files): both versions of the file are parsed and their
# dependency sets compared, so the project's own version is never a package
# and a pnpm lockfile's importers and packages are told apart. The two
# versions come from the diff itself for an added or deleted file, else from
# the candidate's whole file (``read``) with the diff's hunks taken back off
# it, checked line by line against the hunks, so a file that is not the one
# the diff was taken to is never read as it. Without the whole file, each
# hunk is read on its own, by the table and array its lines are in.
# pnpm-workspace.yaml is read the same way (its catalogs and overrides).

_STRUCTURED = ("pyproject.toml", "Cargo.toml", "pnpm-lock.yaml", "pnpm-workspace.yaml")
# Files whose contradictions (dep_files.contradictions) a change can cause.
_TOGETHER = ("pyproject.toml", "uv.lock", "poetry.lock", "pnpm-lock.yaml", "package.json",
             "pnpm-workspace.yaml")


# What a change does to its dependencies: the changes the dependency check is asked about,
# and `problems` (harness.runtime.dep_files.Problem, each blocking: failed for the change's
# own error, undetermined for a format Haskap does not read).
@dataclass(frozen=True)
class DependencyView:
    changes: tuple[DependencyChange, ...]
    problems: tuple = ()


# One file's part of a patch: its old and new paths, its path (the old one for a deletion, else the new
# one) with its file name (leaf) and directory (top), and what its lines and hunks say.
_File = _RULES.PatchFile


# Returns: (before, after) text of a file (None for a side where it did not exist): from the
#   hunks for an added or deleted file, else from `read` with the hunks taken back; None when
#   they cannot be known.
def _sides(f: _File, read) -> tuple[str | None, str | None] | None:
    if f.old == "/dev/null":
        return None, f.without("-")
    if f.new == "/dev/null":
        return f.without("+"), None
    after = read(f.path) if read is not None else None
    if after is None:
        return None
    before = f.taken_back(after)
    return None if before is None else (before, after)


# Returns: A read(path) function for one side of the change: the candidate's files (after) or
#   the base's (before: a changed file taken back; an unchanged file is the same on both).
def _reader(read, files: list[_File], *, before: bool):
    sides: dict[str, tuple[str | None, str | None] | None] = {}

    # Returns: The file's text on this side, or None when it does not exist there.
    # Errors: LookupError when a changed file's sides cannot be known.
    def get(path: str) -> str | None:
        f = next((x for x in files if path in (x.old, x.new)), None)
        if f is None:
            return read(path)
        if path not in sides:
            sides[path] = _sides(f, read)
        got = sides[path]
        if got is None:
            raise LookupError(path)
        return got[0] if before else got[1]
    return get


# Reads a pyproject.toml, Cargo.toml, pnpm-lock.yaml or pnpm-workspace.yaml in the change by structure.
# Returns: (manifest changes, lockfile changes, problems). Both sides are parsed when they can
#   be known, else the hunks alone are read (_by_hunk); only the candidate's side being
#   unreadable is a problem, and then no changes are returned.
def _structured(f: _File, read) -> tuple[list[DependencyChange], list[DependencyChange], list]:
    from harness.runtime import dep_files

    sides = _sides(f, read)
    if sides is None:
        return _by_hunk(f)
    parse = {"pyproject.toml": dep_files.pyproject, "Cargo.toml": dep_files.cargo,
             "pnpm-lock.yaml": dep_files.pnpm_lock,
             "pnpm-workspace.yaml": dep_files.pnpm_workspace_pins}[f.leaf]
    got: list = []
    problems: list = []
    for side, text in enumerate(sides):
        try:
            got.append(parse(text) if text is not None else None)
        except dep_files.Unreadable as exc:
            got.append(None)
            if side == 1:
                # The candidate's file: what it declares cannot be told.
                problems.append(dep_files.Problem(f.path, exc.status, exc.words))
    if problems:
        return [], [], problems
    if f.leaf in ("pyproject.toml", "Cargo.toml"):
        rows = dep_files.requirement_changes(got[0], got[1])
        return [DependencyChange(f.path, n, s, a) for a, n, s in rows], [], []
    if f.leaf == "pnpm-workspace.yaml":
        # Its catalogs and overrides: a version a catalog gives changed is a
        # dependency change of every package naming it (catalog:).
        a, b = got[0] or {}, got[1] or {}
        return ([DependencyChange(f.path, k[1], v, False) for k, v in sorted(a.items())
                 if b.get(k) != v]
                + [DependencyChange(f.path, k[1], v, True) for k, v in sorted(b.items())
                   if a.get(k) != v]), [], []
    rows = dep_files.locked_changes(got[0], got[1])
    return [], [DependencyChange(f.path, n, v, a) for a, n, v in rows], []


# Returns: _structured's result read from the hunks alone (no whole file). A new-side lockfileVersion of
#   a pnpm-lock.yaml that Haskap does not read is a problem, and then no changes are returned.
def _by_hunk(f: _File) -> tuple[list[DependencyChange], list[DependencyChange], list]:
    from harness.runtime import dep_files

    changes, locked, versions = f.by_hunk()
    problems: list = []
    for version in versions:
        try:
            dep_files.pnpm_lock(f"lockfileVersion: '{version}'\n")
        except dep_files.Unreadable as exc:
            problems.append(dep_files.Problem(f.path, exc.status, exc.words))
    if problems:
        return [], [], problems
    return _changes(changes), _changes(locked), []


# Returns: The contradictions among dependency files (harness.runtime.dep_files.contradictions,
#   e.g. a pnpm lockfile out of sync with package.json) that the change creates and that did
#   not exist before it, in each touched directory and its pnpm workspace root; [] without
#   `read`. A side that cannot be known is skipped.
def _contradictions(files: list[_File], read) -> list:
    from harness.runtime import dep_files

    if read is None:
        return []
    tops = {f.top for f in files if f.leaf in _TOGETHER}
    # A workspace package's package.json is locked by the lockfile at the
    # workspace's root (the nearest pnpm-workspace.yaml above it).
    for top in list(tops):
        d = top
        while d:
            d = d.rsplit("/", 1)[0] if "/" in d else ""
            try:
                if read(f"{d}/pnpm-workspace.yaml" if d else "pnpm-workspace.yaml") is not None:
                    tops.add(d)
                    break
            except LookupError:
                break
    out: list = []
    for top in sorted(tops):
        try:
            now = [p for p in dep_files.contradictions(_reader(read, files, before=False), top)
                   if p.kind == "contradiction"]
            if not now:
                continue
            was = {p.words for p in dep_files.contradictions(_reader(read, files, before=True),
                                                             top)}
        except LookupError:
            continue                     # a side that cannot be known: nothing said of it
        out += [p for p in now if p.words not in was]
    return out


# Returns: package.json changes as a pnpm workspace means them: `workspace:` packages and
#   `link:` paths inside the tree are dropped (the candidate's own code), and a `catalog:`
#   specifier is shown with the range its catalog gives on that side of the change.
def _workspace_specs(changes: list[DependencyChange], files: list[_File],
                     read) -> list[DependencyChange]:
    import posixpath

    from harness.runtime import dep_files

    # Returns: The catalog pins of the nearest pnpm-workspace.yaml above the manifest on the
    #   given side, or {} when there is none or it cannot be read.
    def pins_for(manifest: str, added: bool) -> dict:
        if read is None:
            return {}
        get = _reader(read, files, before=not added)
        d = manifest.rsplit("/", 1)[0] if "/" in manifest else ""
        while True:
            try:
                text = get(f"{d}/pnpm-workspace.yaml" if d else "pnpm-workspace.yaml")
            except LookupError:
                return {}
            if text is not None:
                try:
                    return dep_files.pnpm_workspace_pins(text)
                except dep_files.Unreadable:
                    return {}
            if not d:
                return {}
            d = d.rsplit("/", 1)[0] if "/" in d else ""

    out = []
    for c in changes:
        if c.manifest.endswith("package.json"):
            if c.spec.startswith("workspace:"):
                continue
            if c.spec.startswith("link:"):
                d = c.manifest.rsplit("/", 1)[0] if "/" in c.manifest else ""
                target = posixpath.normpath(posixpath.join(d or ".", c.spec[5:]))
                if not (target.startswith(("/", "..")) or c.spec[5:].startswith("/")):
                    continue
            if c.spec.startswith("catalog:"):
                got = dep_files.catalog_spec(c.spec, c.name, pins_for(c.manifest, c.added))
                c = DependencyChange(c.manifest, c.name, f"{got} ({c.spec})" if got else c.spec,
                                     c.added)
        out.append(c)
    return out


_VIEWS: dict[str, DependencyView] = {}


# Computes the dependency changes of a unified diff and its problems.
# Inputs: read(path) returns the candidate's whole file (None when it has none), for the
#   structured files and contradictions; without it, a view cached for the same patch (made
#   with a reader, such as the gate's) is returned, else each hunk is read on its own.
# Returns: DependencyView; lockfile version changes count only when no manifest changed.
# Side effects: A view made with `read` is cached in-process (64 entries) by the patch's SHA-256.
def dependency_view(patch: str, read=None) -> DependencyView:
    import hashlib

    key = hashlib.sha256(patch.encode("utf-8", "replace")).hexdigest()
    if read is None and key in _VIEWS:
        return _VIEWS[key]
    files = _RULES.files(patch)
    changes: list[DependencyChange] = []
    locked: list[DependencyChange] = []
    problems: list = []
    for f in files:
        if f.leaf in _STRUCTURED:
            c, lk, pr = _structured(f, read)
        else:
            c, lk = map(_changes, f.line_changes())
            pr = []
        changes += c
        locked += lk
        problems += pr
    problems += _contradictions(files, read)
    changes = _workspace_specs(changes, files, read)
    seen: set = set()
    view = DependencyView(tuple(changes) or tuple(
        c for c in locked if not ((c.added, c.name, c.spec) in seen
                                  or seen.add((c.added, c.name, c.spec)))), tuple(problems))
    if read is not None:
        _VIEWS[key] = view
        while len(_VIEWS) > 64:
            _VIEWS.pop(next(iter(_VIEWS)))
    return view


# Returns: A read(path) function over a candidate's committed tree
#   (harness.runtime.git_ops.candidate_tree), giving text (first 8 MB, invalid UTF-8
#   replaced) or None for a missing file, a symlink or a path resolving outside the tree;
#   None when the build has no worktree.
def reader_of(build):
    from pathlib import Path

    where = str(getattr(build, "worktree_path", "") or "")
    if not where or not Path(where).is_dir():
        return None
    from harness.runtime.git_ops import candidate_tree

    tree = candidate_tree(where).resolve()

    # Returns: The file's text, or None (see reader_of).
    def read(path: str) -> str | None:
        p = (tree / path)
        try:
            if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(tree):
                return None
            return p.read_bytes()[:_READ_MAX].decode("utf-8", "replace")
        except OSError:
            return None
    return read


_READ_MAX = 8_000_000
