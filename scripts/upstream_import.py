#!/usr/bin/env python3
# scripts/upstream_import.py
# Purpose: Imports one upstream source, unmodified, into catalog_upstream/<id>/ (a catalog entry)
#   or, with --system, into system_upstream/<id>/ (an open-source project Haskap itself runs on,
#   not a catalog entry): fetches
#   exactly the pinned commit from its repository, copies its tree without .git, and
#   writes the upstream record (harness.entries.upstream) with the tree hash, so any
#   later edit is found.
# Used by: maintainers, when an entry is added or its pin is moved in a Haskap release.
#   Never by Haskap at run time: nothing updates itself.
#
#   .venv/bin/python scripts/upstream_import.py ID REPO_URL COMMIT --licence SPDX [--tag TAG]
#       [--keep PATH ...] [--system] [--replace]
#
# --keep (repeatable) imports only those paths of the commit (folders or files, from the
# repository's root; its licence files must be among them), for a very large repository of
# which an entry uses a small part (a skill pack's skills). Only those paths are fetched; the
# record lists them; every file kept is still byte for byte the upstream's.
#
# An existing <folder>/<id>/ is replaced only with --replace, and only after the new copy is
# complete and hashed. ID must be an id (lower-case letters, digits, dashes). Needs git
# and network access; refuses a commit that is not a full 40-character id.

from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.entries import upstream


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("id")
    ap.add_argument("repo")
    ap.add_argument("commit")
    ap.add_argument("--licence", required=True)
    ap.add_argument("--tag", default="")
    ap.add_argument("--keep", action="append", default=[],
                    help="import only this path of the repository (repeatable)")
    ap.add_argument("--system", action="store_true",
                    help="import into system_upstream/ (a project Haskap itself runs on), "
                         "not catalog_upstream/ (a catalog entry)")
    ap.add_argument("--replace", action="store_true",
                    help="replace a source already imported (moving its pin); without it an "
                         "existing <folder>/<id>/ is never touched")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.id):
        ap.error("ID must be lower-case letters, digits and dashes")
    keep = tuple(k.strip("/") for k in args.keep)
    if any(not k or ".." in Path(k).parts for k in keep):
        ap.error("--keep takes paths inside the repository")
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        ap.error("COMMIT must be a full 40-character commit id")
    if not args.repo.startswith("https://"):
        ap.error("REPO_URL must be an https URL")
    folder = upstream.SYSTEM if args.system else upstream.CATALOG
    other = upstream.CATALOG if args.system else upstream.SYSTEM
    dest = ROOT / folder / args.id
    if dest.parent.resolve() != (ROOT / folder).resolve() or dest.is_symlink():
        ap.error(f"{folder}/{args.id} is not a plain folder inside {folder}/")
    if (ROOT / other / args.id).exists():
        ap.error(f"{args.id} is already in {other}/; one id names one pinned source")
    if dest.exists() and not args.replace:
        print(f"{folder}/{args.id} is already imported; pass --replace to move its pin",
              file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="upstream-import-") as tmp:
        work = Path(tmp) / "src"
        work.mkdir()

        try:
            upstream.fetch(args.repo, args.commit, work, keep, use_mirror=False)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        record = upstream.write_record(
            work, repo=args.repo, commit=args.commit, tag=args.tag, licence=args.licence,
            imported=dt.datetime.now(dt.UTC).strftime("%Y-%m-%d"), paths=keep)
        staged = dest.with_name(dest.name + ".importing")
        shutil.rmtree(staged, ignore_errors=True)
        shutil.copytree(work, staged, symlinks=True)
        if upstream.tree_sha256(staged) != record["tree_sha256"]:
            print("the copied tree does not match what was fetched", file=sys.stderr)
            shutil.rmtree(staged)
            return 1
        shutil.rmtree(dest, ignore_errors=True)
        staged.rename(dest)
    print(f"{folder}/{args.id}: {args.repo} at {args.commit[:12]} "
          f"(tree {record['tree_sha256'][:12]}); track its record with "
          f"git add -f {folder}/{args.id}/{upstream.RECORD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
