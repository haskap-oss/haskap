# tests/infra/test_upstream_records_tracked.py
# Purpose: Every catalog entry's upstream record (.haskap-upstream.json in its
#   catalog_upstream/<id>/ or nonfree_upstream/<id>/ folder) is tracked by git. Each <id>/ folder
#   is ignored whole (.gitignore: a restored tree's own .gitignore would otherwise bring its files
#   back), so a new entry's record is added with `git add -f`, which is easy to forget; without it
#   a fresh checkout has no pin for that entry. This test fails while any record is untracked.
# Used by: scripts/run_tests.py (the whole suite).

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_every_entrys_upstream_record_is_tracked_by_git():
    from harness.entries import registry, upstream

    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--",
                          f"{upstream.CATALOG}/*/{upstream.RECORD}",
                          f"{upstream.NONFREE}/*/{upstream.RECORD}"],
                         capture_output=True, check=True, env={"PATH": "/usr/bin:/bin"})
    tracked = {p for p in out.stdout.decode().split("\0") if p}
    missing = []
    for eid, e in registry.entries().items():
        src = getattr(e, "source_dir", None)
        if src is None:
            continue
        try:
            rel = (Path(src) / upstream.RECORD).resolve().relative_to(ROOT).as_posix()
        except ValueError:
            continue  # (a source outside the checkout: an app's own upstream root)
        if rel.startswith((f"{upstream.CATALOG}/", f"{upstream.NONFREE}/")) and rel not in tracked:
            missing.append(f"{eid}: {rel}")
    assert not missing, ("these upstream records are not tracked by git; add each with "
                         "`git add -f <path>`:\n  " + "\n  ".join(sorted(missing)))
