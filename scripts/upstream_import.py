#!/usr/bin/env python3
# scripts/upstream_import.py
# Purpose: Imports one upstream source, unmodified, into catalog_upstream/<id>/ (a catalog entry),
#   with --system into system_upstream/<id>/ (an open-source project Haskap itself runs on,
#   not a catalog entry), or with --non-free into nonfree_upstream/<id>/ (a catalog entry whose
#   licence is not free, kept apart as Debian keeps its non-free area): fetches
#   exactly the pinned commit from its repository, copies its tree without .git, and
#   writes the upstream record (harness.entries.upstream) with the tree hash, so any
#   later edit is found. Then it says which systems' parts of the entry were made for the pin
#   before (scripts/other_systems.py).
# Used by: maintainers, when an entry is added or its pin is moved in a Haskap release.
#   Never by Haskap at run time: nothing updates itself.
#
#   .venv/bin/python scripts/upstream_import.py ID REPO_URL COMMIT --licence SPDX [--tag TAG]
#       [--keep PATH ...] [--system | --non-free [--part PART]] [--replace]
#   .venv/bin/python scripts/upstream_import.py ID TERMS_URL --vendor-terms --non-free
#       --licence LICENSEREF --extract JSON --date YYYY-MM-DD [--sha256 HEX] [--replace]
#
# --vendor-terms is for a vendor with no licensed repository at all (a program published only as
# downloads under the vendor's own terms: Google's Android SDK under its licence agreement): instead of a commit, the record pins the
# terms' URL, how their text is taken from that page (--extract: '{"whole": true}' or
# '{"xml_element": "license", "id": "android-sdk-license"}'), the sha256 of that text
# and the date the vendor gives the terms (--date, as the text states it). The folder holds the
# text alone (TERMS.txt), restored by harness.entries.upstream only while the
# vendor serves the same text. --sha256, when given, must be what is fetched (the text read and
# pinned beforehand). Only in nonfree_upstream/: terms that are a vendor's own are not free.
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
# --part PART (with --non-free) imports a part of the free entry ID whose licence is not free
# (Scientific Skills' rowan skill) into nonfree_upstream/ID/PART, at the entry's own repository
# and commit, with its own record (harness.entries.manifest.NonFreePart).
#
# A project that is both a catalog entry and a part of Haskap itself (Homelab Diagram) is imported
# into catalog_upstream/ and system_upstream/, at one commit: an id held by another folder at
# another commit is refused.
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


# Returns: Why source ``eid`` cannot also be kept in ``folder``: another folder holds that id, and
#   not as the same commit ``commit`` of the same repository ``repo`` (one id names one pinned
#   source: a project that is a catalog entry and a part of Haskap itself is kept in both, at one
#   pin); "" when it can.
def _taken(eid: str, folder: str, repo: str = "", commit: str = "") -> str:
    for other in (f for f in upstream.FOLDERS if f != folder):
        at = ROOT / other / eid
        if not at.exists():
            continue
        try:
            pin = upstream.read_record(at)
        except ValueError:
            pin = {}
        if not commit or upstream.NONFREE in (folder, other) \
                or (pin.get("repo"), pin.get("commit")) != (repo, commit):
            return f"{eid} is already in {other}/; one id names one pinned source"
    return ""


# Imports a vendor terms record (--vendor-terms, see the header) for ``args``.
# Returns: The exit code.
def _vendor_terms(ap: argparse.ArgumentParser, args) -> int:
    import json

    if args.commit or args.keep or args.tag or args.system:
        ap.error("--vendor-terms takes no COMMIT, --keep, --tag or --system: its terms are its pin")
    if not args.non_free or areas.is_free(args.licence):
        ap.error("--vendor-terms is for a vendor's own terms: a licence that is not free, "
                 "with --non-free")
    if not args.repo.startswith("https://"):
        ap.error("TERMS_URL must be an https URL")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        ap.error("--date is the date the vendor gives the terms, YYYY-MM-DD")
    try:
        extract = json.loads(args.extract)
    except ValueError:
        ap.error("--extract is JSON (see the header)")
    if not isinstance(extract, dict):
        ap.error("--extract is a JSON object")
    dest = ROOT / upstream.NONFREE / args.id
    if why := _taken(args.id, upstream.NONFREE):
        ap.error(why)
    if dest.exists() and not args.replace:
        print(f"{upstream.NONFREE}/{args.id} is already imported; pass --replace to move its "
              "pin", file=sys.stderr)
        return 1
    try:
        text = upstream.fetch_terms(args.repo, extract)
    except (ValueError, OSError) as exc:
        print(f"the terms could not be taken from {args.repo}: {exc}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="upstream-import-") as tmp:
        work = Path(tmp) / "src"
        work.mkdir()
        name, digest = upstream.place_terms(work, extract, text)
        if args.sha256 and digest != args.sha256:
            print(f"the terms fetched have sha256 {digest}, not the {args.sha256} given",
                  file=sys.stderr)
            return 1
        record = upstream.write_terms_record(
            work, terms={"url": args.repo, "extract": extract, "file": name, "sha256": digest,
                         "date": args.date},
            licence=args.licence, imported=dt.datetime.now(dt.UTC).strftime("%Y-%m-%d"))
        staged = dest.with_name(dest.name + ".importing")
        shutil.rmtree(staged, ignore_errors=True)
        shutil.copytree(work, staged, symlinks=True)
        shutil.rmtree(dest, ignore_errors=True)
        staged.rename(dest)
    print(f"{upstream.NONFREE}/{args.id}: the terms at {args.repo} of {args.date} ({name}, "
          f"sha256 {digest}; tree {record['tree_sha256'][:12]}); track its record with "
          f"git add -f {upstream.NONFREE}/{args.id}/{upstream.RECORD}")
    _other_systems(args.id, args.date)
    return 0


# Says which systems' parts of catalog entry ``entry_id`` were made for another pin than the one
# just imported (``pin``: its commit, or its terms' date), and what to do about them
# (scripts/other_systems.py). Nothing for a source that is not an entry's. Read from its manifest
# alone: until that names the new pin, the entry itself does not load.
def _other_systems(entry_id: str, pin: str) -> None:
    from harness.entries import manifest
    from scripts import other_systems

    path = ROOT / "adapters" / f"{entry_id.replace('-', '_')}_adapter" / "manifest.yaml"
    said = other_systems.moved(manifest.load(path), pin) if path.is_file() else ""
    if said:
        print(said)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("id")
    ap.add_argument("repo")
    ap.add_argument("commit", nargs="?", default="")
    ap.add_argument("--licence", required=True)
    ap.add_argument("--vendor-terms", dest="vendor_terms", action="store_true",
                    help="pin a vendor's terms page (no repository): REPO_URL is the terms' "
                         "URL, with --extract and --date; only with --non-free")
    ap.add_argument("--extract", default="",
                    help="with --vendor-terms: how the terms' text is taken from the page, as "
                         "JSON")
    ap.add_argument("--date", default="",
                    help="with --vendor-terms: the date the vendor gives the terms (YYYY-MM-DD)")
    ap.add_argument("--sha256", default="",
                    help="with --vendor-terms: the sha256 the terms' text must have")
    ap.add_argument("--tag", default="")
    ap.add_argument("--keep", action="append", default=[],
                    help="import only this path of the repository (repeatable)")
    ap.add_argument("--system", action="store_true",
                    help="import into system_upstream/ (a project Haskap itself runs on), "
                         "not catalog_upstream/ (a catalog entry)")
    ap.add_argument("--non-free", dest="non_free", action="store_true",
                    help="import into nonfree_upstream/ (a catalog entry whose licence is not "
                         "free); refused for a free licence")
    ap.add_argument("--part", default="",
                    help="with --non-free: a part of the free entry ID that is not free, into "
                         "nonfree_upstream/ID/PART (manifest nonfree_parts), at the entry's "
                         "own commit")
    ap.add_argument("--replace", action="store_true",
                    help="replace a source already imported (moving its pin); without it an "
                         "existing <folder>/<id>/ is never touched")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.id):
        ap.error("ID must be lower-case letters, digits and dashes")
    keep = tuple(k.strip("/") for k in args.keep)
    if any(not k or ".." in Path(k).parts for k in keep):
        ap.error("--keep takes paths inside the repository")
    if args.vendor_terms:
        return _vendor_terms(ap, args)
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
    if args.part:
        # A non-free part of a free entry (harness.entries.manifest.NonFreePart): beside the
        # entry's own copy in catalog_upstream/, apart in nonfree_upstream/<id>/<part>.
        if not args.non_free or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", args.part):
            ap.error("--part names a folder, with --non-free (a part that is not free)")
        try:
            pin = upstream.read_record(ROOT / upstream.CATALOG / args.id)
        except ValueError:
            ap.error(f"--part is a part of an entry imported in {upstream.CATALOG}/{args.id}")
        if (pin["repo"], pin["commit"]) != (args.repo, args.commit):
            ap.error(f"a part is of the entry's repository at its commit ({pin['repo']} at "
                     f"{pin['commit'][:12]})")
        (ROOT / folder / args.id).mkdir(parents=True, exist_ok=True)
        args.id = f"{args.id}/{args.part}"
    dest = ROOT / folder / args.id
    if dest.parent.resolve() != (ROOT / folder / Path(args.id).parent).resolve() \
            or dest.is_symlink():
        ap.error(f"{folder}/{args.id} is not a plain folder inside {folder}/")
    if not args.part and (why := _taken(args.id, folder, args.repo, args.commit)):
        ap.error(why)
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
    _other_systems(args.id, args.commit[:12])
    return 0


if __name__ == "__main__":
    sys.exit(main())
