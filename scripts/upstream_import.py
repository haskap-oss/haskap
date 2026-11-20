#!/usr/bin/env python3
# scripts/upstream_import.py
# Purpose: Imports one upstream source, unmodified, into catalog_upstream/<id>/ (a catalog entry),
#   with --system into system_upstream/<id>/ (an open-source project Haskap itself runs on,
#   not a catalog entry), or with --non-free into nonfree_upstream/<id>/ (a catalog entry whose
#   licence is not free, kept apart as Debian keeps its non-free area): fetches
#   exactly the pinned commit from its repository, copies its tree without .git, and
#   writes the upstream record (harness.entries.upstream) with the tree hash, so any
#   later edit is found.
# Used by: maintainers, when an entry is added or its pin is moved in a Haskap release.
#   Never by Haskap at run time: nothing updates itself.
#
#   .venv/bin/python scripts/upstream_import.py ID REPO_URL COMMIT --licence SPDX [--tag TAG]
#       [--keep PATH ...] [--system | --non-free] [--replace]
#
# Which folder a licence goes in is not the importer's choice (harness.entries.areas): a licence
# that is not free is imported only with --non-free, and --non-free takes only a licence that
# is not free. A non-free source must still allow redistribution; its licence files are kept
# with it, word for word, like every other.
#
# --keep (repeatable) imports only those paths of the commit (folders or files, from the
# repository's root; its licence files must be among them), for a very large repository of
# which an entry uses a small part (a skill pack's skills). A repository with no licence at its
# root that licenses each folder on its own may instead have each kept folder hold its own
# licence file at its top. Only those paths are fetched; the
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

from harness.entries import areas, upstream


# Returns: Whether folder ``d`` holds a licence file (LICENSE, LICENCE or COPYING...) at its top.
def _licensed(d: Path) -> bool:
    return any(p.is_file() and p.name.upper().startswith(("LICENSE", "LICENCE", "COPYING"))
               for p in d.iterdir())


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
    ap.add_argument("--non-free", dest="non_free", action="store_true",
                    help="import into nonfree_upstream/ (a catalog entry whose licence is not "
                         "free); refused for a free licence")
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
    if args.system and args.non_free:
        ap.error("--system and --non-free are two different folders: choose one")
    free = areas.is_free(args.licence)
    if args.non_free and free:
        ap.error(f"{args.licence} is a free licence: import it without --non-free, into "
                 f"{upstream.CATALOG}/")
    if not args.non_free and not free:
        ap.error(f"{args.licence} is not a free licence (harness/entries/areas.py): import it "
                 f"with --non-free, into {upstream.NONFREE}/, only if its licence allows "
                 "redistribution")
    folder = (upstream.SYSTEM if args.system else upstream.NONFREE if args.non_free
              else upstream.CATALOG)
    dest = ROOT / folder / args.id
    if dest.parent.resolve() != (ROOT / folder).resolve() or dest.is_symlink():
        ap.error(f"{folder}/{args.id} is not a plain folder inside {folder}/")
    for other in (f for f in upstream.FOLDERS if f != folder):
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
        # Every source carries its licence text word for word, at its root; a source imported
        # in part from a repository that licenses each folder on its own (anthropics/skills:
        # a LICENSE.txt in each skill's folder, none at the root) carries one in each folder
        # kept.
        if not (_licensed(work) or (keep and all(
                (work / k).is_dir() and _licensed(work / k) for k in keep))):
            print(f"{args.repo} at {args.commit[:12]} has no licence file at its root "
                  "(LICENSE, LICENCE or COPYING), nor one in each folder kept; keep it with "
                  "--keep", file=sys.stderr)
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
