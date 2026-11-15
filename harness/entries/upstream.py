# harness/entries/upstream.py
# Purpose: The pinned upstream source of a catalog entry (upstream/<id>/): its record
#   (.haskap-upstream.json: repository, commit, tag, licence, when it was imported, and
#   the hash of the whole tree) and the tree hash itself, so a copy that was edited by
#   anyone, in any file, is found and refused.
# Used by: harness.entries.registry, harness.entries.install, scripts/upstream_import.py,
#   scripts/upstream_restore.py, tests/entries/test_upstream_trees.py.
#
# The repository keeps only each entry's record; the source itself is fetched at the
# pinned commit (``fetch``) and accepted only when its tree hash equals the record's
# (``restore``), so a copy restored on any computer is the one that was imported.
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
        return (f"{root}: its source is not fetched yet (scripts/upstream_restore.py "
                f"{Path(root).name}, or `harness entries install`, fetches it)")
    try:
        now = tree_sha256(root)
    except (OSError, ValueError) as exc:
        return f"{root}: cannot be hashed ({exc})"
    if now != record["tree_sha256"]:
        return f"{root}: changed since it was imported (tree hash differs)"
    return ""


# Fetches exactly ``commit`` of ``repo`` into the empty folder ``work`` (only ``keep``'s
# paths when given: a blobless fetch and a sparse checkout), then removes its .git.
# Errors: ValueError when the commit fetched is another, or a kept path is not in it;
#   subprocess.CalledProcessError from git.
def fetch(repo: str, commit: str, work: Path, keep: tuple[str, ...] = ()) -> None:
    from harness.runtime.run_env import subprocess_env

    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(work), *a], check=True,
                              env=subprocess_env(harness_tools=False),
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("remote", "add", "origin", repo)
    if keep:
        git("fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", commit)
        git("sparse-checkout", "set", "--no-cone", *(f"/{k}" for k in keep))
    else:
        git("fetch", "-q", "--depth", "1", "origin", commit)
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
    root = Path(root)
    record = read_record(root)
    if refusal(root, record["commit"]) == "":
        return f"{root.name}: unchanged at {record['commit'][:12]}"
    with tempfile.TemporaryDirectory(prefix="upstream-restore-") as tmp:
        work = Path(tmp) / "src"
        work.mkdir()
        fetch(record["repo"], record["commit"], work, tuple(record.get("paths") or ()))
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
    return f"{root.name}: restored at {record['commit'][:12]} (tree {record['tree_sha256'][:12]})"
