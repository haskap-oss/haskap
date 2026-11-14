#!/usr/bin/env python3
# scripts/oss_import.py
# Purpose: Imports one catalog entry's upstream source into oss/<id>/, unmodified: fetches
#   exactly the pinned commit from its repository, copies its tree without .git, and
#   writes the upstream record (harness.entries.upstream) with the tree hash, so any
#   later edit is found.
# Used by: maintainers, when an entry is added or its pin is moved in a Haskap release.
#   Never by Haskap at run time: nothing updates itself.
#
#   .venv/bin/python scripts/oss_import.py ID REPO_URL COMMIT --licence SPDX [--tag TAG]
#
# The folder is replaced only after the new copy is complete and hashed. Needs git and
# network access; refuses a commit that is not a full 40-character id.

from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.entries import upstream
from harness.runtime.run_env import subprocess_env


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("id")
    ap.add_argument("repo")
    ap.add_argument("commit")
    ap.add_argument("--licence", required=True)
    ap.add_argument("--tag", default="")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        ap.error("COMMIT must be a full 40-character commit id")
    if not args.repo.startswith("https://"):
        ap.error("REPO_URL must be an https URL")
    dest = ROOT / "oss" / args.id
    with tempfile.TemporaryDirectory(prefix="oss-import-") as tmp:
        work = Path(tmp) / "src"
        work.mkdir()

        def git(*a: str) -> str:
            return subprocess.run(["git", "-C", str(work), *a], check=True,
                                  env=subprocess_env(harness_tools=False),
                                  capture_output=True, text=True).stdout.strip()

        git("init", "-q")
        git("remote", "add", "origin", args.repo)
        git("fetch", "-q", "--depth", "1", "origin", args.commit)
        git("checkout", "-q", "FETCH_HEAD")
        got = git("rev-parse", "HEAD")
        if got != args.commit:
            print(f"fetched {got}, not {args.commit}", file=sys.stderr)
            return 1
        shutil.rmtree(work / ".git")
        record = upstream.write_record(
            work, repo=args.repo, commit=args.commit, tag=args.tag, licence=args.licence,
            imported=dt.datetime.now(dt.UTC).strftime("%Y-%m-%d"))
        staged = dest.with_name(dest.name + ".importing")
        shutil.rmtree(staged, ignore_errors=True)
        shutil.copytree(work, staged, symlinks=True)
        if upstream.tree_sha256(staged) != record["tree_sha256"]:
            print("the copied tree does not match what was fetched", file=sys.stderr)
            shutil.rmtree(staged)
            return 1
        shutil.rmtree(dest, ignore_errors=True)
        staged.rename(dest)
    print(f"oss/{args.id}: {args.repo} at {args.commit[:12]} "
          f"(tree {record['tree_sha256'][:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
