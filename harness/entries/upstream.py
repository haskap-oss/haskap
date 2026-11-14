# harness/entries/upstream.py
# Purpose: The pinned upstream source of a catalog entry (oss/<id>/): its record
#   (.haskap-upstream.json: repository, commit, tag, licence, when it was imported, and
#   the hash of the whole tree) and the tree hash itself, so a copy that was edited by
#   anyone, in any file, is found and refused.
# Used by: harness.entries.registry, harness.entries.install, scripts/oss_import.py,
#   tests/entries/test_upstream_trees.py.
#
# The tree hash covers every regular file and symlink under the folder except the record
# (sorted relative path, file mode's executable bit, and the sha256 of the content or the
# link target), so it does not depend on the order files were written or on timestamps.

from __future__ import annotations

import hashlib
import json
import os
import stat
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


# Writes the record for ``root`` with its tree hash computed now.
# Returns: The record written.
def write_record(root: Path, *, repo: str, commit: str, tag: str, licence: str,
                 imported: str) -> dict:
    record = {"repo": repo, "commit": commit, "tag": tag, "licence": licence,
              "imported": imported, "tree_sha256": tree_sha256(root)}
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
    try:
        now = tree_sha256(root)
    except (OSError, ValueError) as exc:
        return f"{root}: cannot be hashed ({exc})"
    if now != record["tree_sha256"]:
        return f"{root}: changed since it was imported (tree hash differs)"
    return ""
