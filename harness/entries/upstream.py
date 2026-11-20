# harness/entries/upstream.py
# Purpose: A pinned upstream source: a catalog entry's (catalog_upstream/<id>/, or
#   nonfree_upstream/<id>/ under a licence that is not free) or that of an
#   open-source project Haskap itself runs on (system_upstream/<id>/: the voice engine, the
#   workflow host, FFmpeg, the machines layer, the agent SDK). Its record
#   (.haskap-upstream.json: repository, commit, tag, licence, when it was imported, and
#   the hash of the whole tree) and the tree hash itself, so a copy that was edited by
#   anyone, in any file, is found and refused.
# Used by: harness.entries.registry, harness.entries.install, scripts/upstream_import.py,
#   scripts/upstream_restore.py, dev/tools/release_archive.py and
#   desktop/electron/stage_runtime.py (BUNDLED), tests/entries/test_upstream_trees.py.
#
# The repository keeps only each entry's record; the source itself is fetched at the
# pinned commit (``fetch``) and accepted only when its tree hash equals the record's
# (``restore``), so a copy restored on any computer is the one that was imported. When the
# original repository cannot serve the pinned commit any more (deleted, force-pushed) and a
# mirror is set (harness.runtime.mirror), the same commit is fetched from the mirror, and
# accepted by the same tree hash.
#
# The tree hash covers every regular file and symlink under the folder except the record
# (sorted relative path, file mode's executable bit, and the sha256 of the content or the
# link target), so it does not depend on the order files were written or on timestamps.

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

RECORD = ".haskap-upstream.json"
# The folders of pinned sources, in the checkout: the catalog entries' under free licences,
# Haskap's own, and the catalog entries' under licences that are not free (Debian's non-free
# area: carried under their own licences, which allow redistribution, and not part of Haskap;
# harness.entries.areas decides which licence is free).
CATALOG = "catalog_upstream"
SYSTEM = "system_upstream"
NONFREE = "nonfree_upstream"
FOLDERS = (CATALOG, SYSTEM, NONFREE)
FIELDS = ("repo", "commit", "tag", "licence", "imported", "tree_sha256")


# Returns: The sha256 of the tree under ``root`` as described above.
# Errors: OSError when a file cannot be read; ValueError for a special file (a device,
#   a socket, a FIFO), which no upstream copy may contain.
def tree_sha256(root: Path) -> str:
    root = Path(root)
    h = hashlib.sha256()
    rows: list[tuple[str, str, str]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in [*filenames, *(d for d in dirnames if (Path(dirpath) / d).is_symlink())]:
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if rel == RECORD:
                continue
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                rows.append((rel, "link", hashlib.sha256(
                    os.fsencode(os.readlink(p))).hexdigest()))
            elif stat.S_ISREG(st.st_mode):
                mode = "exec" if st.st_mode & 0o111 else "file"
                fh = hashlib.sha256()
                with p.open("rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        fh.update(chunk)
                rows.append((rel, mode, fh.hexdigest()))
            else:
                raise ValueError(f"{p}: not a regular file or a symlink")
    for rel, mode, digest in sorted(rows):
        h.update(f"{rel}\0{mode}\0{digest}\n".encode())
    return h.hexdigest()


# Returns: The record in ``root``.
# Errors: ValueError when it is missing, not JSON, or lacks a field.
def read_record(root: Path) -> dict:
    path = Path(root) / RECORD
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: no readable upstream record ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: the upstream record is not a JSON object")  # noqa: TRY004
    missing = [f for f in FIELDS if not data.get(f) and f != "tag"]
    if missing:
        raise ValueError(f"{path}: upstream record lacks {', '.join(missing)}")
    return data


# Writes the record for ``root`` with its tree hash computed now. ``paths``: for a copy of
#   only part of the repository (scripts/upstream_import.py --keep), the paths it holds, recorded
#   so the copy says it is a part (each file in it is still byte for byte upstream's).
# Returns: The record written.
def write_record(root: Path, *, repo: str, commit: str, tag: str, licence: str,
                 imported: str, paths: tuple[str, ...] = ()) -> dict:
    record = {"repo": repo, "commit": commit, "tag": tag, "licence": licence,
              "imported": imported, "tree_sha256": tree_sha256(root),
              **({"paths": sorted(paths)} if paths else {})}
    (Path(root) / RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


# Returns: Why the copy in ``root`` is not the pinned upstream ``commit`` unchanged, or "".
def refusal(root: Path, commit: str) -> str:
    try:
        record = read_record(root)
    except ValueError as exc:
        return str(exc)
    if record["commit"] != commit:
        return (f"{root}: holds upstream commit {record['commit'][:12]}, the manifest pins "
                f"{commit[:12]}")
    if missing_source(root):
        flag = {SYSTEM: "--system ", NONFREE: "--non-free "}.get(Path(root).parent.name, "")
        return (f"{root}: its source is not fetched yet (scripts/upstream_restore.py "
                f"{flag}{Path(root).name}, or `harness entries install`, fetches it)")
    try:
        now = tree_sha256(root)
    except (OSError, ValueError) as exc:
        return f"{root}: cannot be hashed ({exc})"
    if now != record["tree_sha256"]:
        return f"{root}: changed since it was imported (tree hash differs)"
    return ""


# Fetches exactly ``commit`` of ``repo`` into the empty folder ``work`` (only ``keep``'s
# paths when given: a blobless fetch and a sparse checkout), then removes its .git. Only
# when ``repo`` cannot serve it (gone, force-pushed, the commit not found) and a mirror is
# set (harness.runtime.mirror) is the same commit fetched from the mirror instead; it must
# be that exact commit either way, and a caller checks its tree hash the same way.
# ``use_mirror`` False (scripts/upstream_import.py: an import is from the original only)
# never asks the mirror.
# Returns: Where it came from: "upstream" or "mirror".
# Errors: ValueError when the commit fetched is another, or a kept path is not in it;
#   subprocess.CalledProcessError from git (the original's error when no mirror is set).
def fetch(repo: str, commit: str, work: Path, keep: tuple[str, ...] = (), *,
          use_mirror: bool = True) -> str:
    from harness.runtime import mirror

    try:
        _fetch_from(repo, commit, work, keep)
        return "upstream"
    except (ValueError, subprocess.CalledProcessError) as first:
        alt = mirror.git_url() if use_mirror else ""
        if not alt:
            raise
        why = (first.stderr or "").strip()[-300:] if isinstance(
            first, subprocess.CalledProcessError) else str(first)
    for p in list(Path(work).iterdir()):         # what the failed fetch left
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
    try:
        # A mirror served as plain files (no smart protocol) cannot give a shallow copy:
        # then the commit is fetched with its history.
        _fetch_from(alt, commit, work, keep, shallow_first=True)
    except (ValueError, subprocess.CalledProcessError) as second:
        detail = (second.stderr or "").strip()[-300:] if isinstance(
            second, subprocess.CalledProcessError) else str(second)
        raise ValueError(f"{repo} could not serve {commit[:12]} ({why or 'git failed'}), and "
                         f"neither could the mirror {alt} ({detail or 'git failed'})") from second
    return "mirror"


# Fetches ``commit`` of ``repo`` into the empty folder ``work`` as ``fetch`` describes.
# ``shallow_first``: when the shallow (or blobless) fetch fails, fetches it again with its
# history, as a mirror served as plain files needs.
def _fetch_from(repo: str, commit: str, work: Path, keep: tuple[str, ...] = (),
                shallow_first: bool = False) -> None:
    from harness.runtime.run_env import subprocess_env

    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(work), *a], check=True,
                              env={**subprocess_env(harness_tools=False),
                                   "GIT_TERMINAL_PROMPT": "0"},
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("remote", "add", "origin", repo)
    shallow = ["--depth", "1", *(["--filter=blob:none"] if keep else [])]
    try:
        git("fetch", "-q", *shallow, "origin", commit)
    except subprocess.CalledProcessError:
        if not shallow_first:
            raise
        git("fetch", "-q", "origin", commit)
    if keep:
        git("sparse-checkout", "set", "--no-cone", *(f"/{k}" for k in keep))
    git("checkout", "-q", "FETCH_HEAD")
    missing = [k for k in keep if not (work / k).exists()]
    if missing:
        raise ValueError(f"not in {commit[:12]}: {', '.join(missing)}")
    got = git("rev-parse", "HEAD")
    if got != commit:
        raise ValueError(f"fetched {got}, not {commit}")
    shutil.rmtree(work / ".git")


# Returns: Whether ``root`` holds its record and nothing else (its source not fetched yet).
def missing_source(root: Path) -> bool:
    root = Path(root)
    return (root / RECORD).is_file() and not [
        p for p in root.iterdir() if p.name != RECORD]


# Restores ``root``'s source from its record: fetched at the recorded commit (and paths),
# accepted only when its tree hash equals the record's, then put in place beside the
# record. A copy already unchanged is left alone.
# Returns: A line for the person.
# Errors: ValueError for a record that is missing or does not match what was fetched;
#   subprocess.CalledProcessError from git; OSError.
def restore(root: Path) -> str:
    return restore_from(root)[0]


# Restores ``root`` as ``restore`` does.
# Returns: (the line for the person, where the source came from: "upstream", "mirror", or
#   "" when the copy was already unchanged and nothing was fetched).
# Errors: As ``restore``.
def restore_from(root: Path) -> tuple[str, str]:
    root = Path(root)
    record = read_record(root)
    if refusal(root, record["commit"]) == "":
        return f"{root.name}: unchanged at {record['commit'][:12]}", ""
    with tempfile.TemporaryDirectory(prefix="upstream-restore-") as tmp:
        work = Path(tmp) / "src"
        work.mkdir()
        source = fetch(record["repo"], record["commit"], work,
                       tuple(record.get("paths") or ()))
        got = tree_sha256(work)
        if got != record["tree_sha256"]:
            raise ValueError(f"{root.name}: what {record['repo']} serves at "
                             f"{record['commit'][:12]} is not the pinned tree "
                             f"({got[:12]}, pinned {record['tree_sha256'][:12]})")
        shutil.copy2(root / RECORD, work / RECORD)
        staged = root.with_name(root.name + ".restoring")
        shutil.rmtree(staged, ignore_errors=True)
        shutil.copytree(work, staged, symlinks=True)
        old = root.with_name(root.name + ".replaced")
        shutil.rmtree(old, ignore_errors=True)
        root.rename(old)
        staged.rename(root)
        shutil.rmtree(old, ignore_errors=True)
    line = f"{root.name}: restored at {record['commit'][:12]} (tree {record['tree_sha256'][:12]})"
    if source == "mirror":
        line += f", from Haskap's mirror: {record['repo']} could not serve it"
    return line, source


# Checks each pinned source in ``checkout``/system_upstream/ (the projects Haskap itself runs
# on). Haskap runs their pinned builds (config/toolchains.yaml), not these copies, except the
# OpenHands SDK, which ./setup.sh fetches (BUNDLED) and installs from; so a source
# not fetched yet is only noted; one fetched and changed, or a record that cannot be read, fails.
# Returns: (a line for the person, whether it passed) for each, in id order.
def system_check(checkout: Path) -> list[tuple[str, bool]]:
    folder = Path(checkout) / SYSTEM
    out: list[tuple[str, bool]] = []
    for root in sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else ():
        try:
            record = read_record(root)
        except ValueError as exc:
            out.append((f"{SYSTEM}/{root.name}: {exc}", False))
            continue
        pin = f"{record['commit'][:12]}"
        if missing_source(root):
            note = (f"{SYSTEM}/{root.name}: pinned at {pin} (source not fetched; "
                    f"scripts/upstream_restore.py --system {root.name})")
            out.append((note, True))
            continue
        why = refusal(root, record["commit"])
        out.append((f"{SYSTEM}/{root.name}: {why or 'unchanged at ' + pin}", not why))
    return out


# The pinned upstream copies a release carries although git ignores them (the repository keeps
# only each one's record): the OpenHands SDK, which ./setup.sh installs from
# system_upstream/openhands-sdk, so installing from a release archive or the desktop app needs
# no connection, as when the SDK was kept in the repository itself.
BUNDLED = (f"{SYSTEM}/openhands-sdk",)


# Returns: The paths, relative to ``checkout`` and sorted, of the files of each BUNDLED copy
#   (its record included), for a release to pack beside the files git tracks; none for a
#   folder without its record (a checkout that does not pin it, such as a test's).
# Errors: ValueError when a copy is not fetched, or not its record's tree unchanged (the
#   message names the fix), or holds a symbolic link (which a release does not pack).
def bundled_files(checkout: Path) -> list[str]:
    checkout = Path(checkout)
    out: list[str] = []
    for rel in BUNDLED:
        root = checkout / rel
        if not (root / RECORD).is_file():
            continue
        why = refusal(root, read_record(root)["commit"])
        if why:
            raise ValueError(f"{why}; scripts/upstream_restore.py --system {root.name} "
                             "puts the pinned copy in place")
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            for name in [*filenames, *dirnames]:
                p = Path(dirpath) / name
                if p.is_symlink():
                    raise ValueError(f"{p}: a symbolic link, which a release does not pack")
                if p.is_file():
                    out.append(p.relative_to(checkout).as_posix())
    return sorted(out)
