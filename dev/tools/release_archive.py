# dev/tools/release_archive.py
# Purpose: Builds the reproducible source archive of this checkout, with its checksum and manifest.
# Used by: run directly (`.venv/bin/python scripts/release_archive.py --out DIR`); no Makefile target.
#   tests/installation/test_release_contents.py loads it by file path.
#
# The module docstring below is kept: main() uses its first line as the
# argparse description (--help).
"""Build the release archive: a source archive of this checkout, not published.

    .venv/bin/python scripts/release_archive.py --out DIR [--strict]
        [--allow-untracked FILE] [--tracked-only]

Haskap runs from a checkout (an installed wheel without one is not
supported: the configuration in config/ is not packaged), so the release is
the checkout's files as a tarball, ``haskap-<version>.tar.gz``, with one
top folder ``haskap-<version>/``. It holds the files git tracks and the
new files git does not ignore (``git ls-files --cached --others
--exclude-standard``) that exist as regular files (symbolic links are left
out), less ``EXCLUDE``, and the pinned upstream copies a release carries though
git ignores them (harness.entries.upstream.BUNDLED: the OpenHands SDK, so a
release installs with no connection), each only unchanged at its record's tree
hash, otherwise the build stops. A file that matches
``REFUSE`` (a credential, Haskap's data) stops the build. The version is
``[project] version`` in pyproject.toml.

The archive is reproducible: files in name order, mode 0755 for a file with
an executable bit and 0644 otherwise, owner 0, and the time of the last
commit. Beside it: ``<name>.tar.gz.sha256`` and ``<name>.manifest`` (each
file's sha256, mode and path).

The files are read from the working tree, so a new file that git does not
track is packed too: the build always lists those files. ``--strict`` stops
on each of them that the list file ``--allow-untracked FILE`` does not name
(one path per line; blank lines and lines starting with # are skipped), and on
a name that looks like internal development material (``SUSPECT``); without
``--strict`` both are listed only.

``--tracked-only`` packs exactly the last commit: it stops when the working
tree differs from it (``git status`` lists a change, a staged change or an
untracked file) and packs only the files git tracks. Use it for a published
release.
"""

from __future__ import annotations

import argparse
import fnmatch
import gzip
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness.entries import upstream
from harness.runtime.run_env import subprocess_env

# Left out of the archive: generated, local or editor files.
EXCLUDE = (
    "*/__pycache__/*", "__pycache__/*", "*.pyc", "*/.pytest_cache/*", "*/.ruff_cache/*",
    ".pytest_cache/*", ".ruff_cache/*", ".venv/*", "*.egg-info/*", "*/.~lock.*#", ".~lock.*#",
    "*.swp", "*~", "*/.DS_Store", ".DS_Store", "*.log", ".demo/*", ".dev-state/*",
    ".scratch/*", "worktrees/*", "runs/*", "tickets/*", "snapshots/*", "traces/*",
    ".conversations/*", ".harness/*",
)
# Never in a release: the build stops and names the file.
REFUSE = (
    "haskap-data/*", "haskap-data.*/*", ".env", "*/.env", "*.pem", "*.key", "*.p12", "*.pfx",
    "credentials.json", "*/credentials.json", "secrets.yaml", "*/secrets.yaml", ".netrc",
    "*/.netrc", ".git-credentials", "*/.git-credentials", "*id_rsa*", "*id_ed25519*",
    "*id_ecdsa*",
)
# Names that read as internal development material (reports of a
# development round, live-test plans), outside the pinned upstream copies.
SUSPECT = re.compile(r"^(?!system_upstream/)(.*/)?(live-test-plan|round-?\d+|r\d{2}-|W-[a-z]+\d{2})[^/]*$",
                     re.IGNORECASE)


# Returns: [project] version from pyproject.toml.
def version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


# Returns: The names git -C root lists with args, NUL-separated, as a set.
# Errors: subprocess.CalledProcessError when git fails.
def _git_names(root: Path, *args: str) -> set[str]:
    out = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                         capture_output=True, check=True, env=subprocess_env()).stdout
    return {n.decode() for n in out.split(b"\0") if n}


# Returns: The paths, relative to root and sorted, of the files git tracks
#   (with tracked_only) or tracks or does not ignore (otherwise) that exist as
#   regular files (not symbolic links), and the files of the pinned upstream copies
#   a release carries (upstream.bundled_files).
# Errors: subprocess.CalledProcessError when git fails; SystemExit when a bundled
#   copy is not fetched or not unchanged at its record.
def candidates(root: Path = ROOT, *, tracked_only: bool = False) -> list[str]:
    extra = () if tracked_only else ("--others", "--exclude-standard")
    names = _git_names(root, "ls-files", "-z", "--cached", *extra)
    try:
        names |= set(upstream.bundled_files(root))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"not built: {exc}") from exc
    return [n for n in sorted(names) if (root / n).is_file() and not (root / n).is_symlink()]


# Returns: The paths, relative to root, of the files git does not track and
#   does not ignore.
# Errors: subprocess.CalledProcessError when git fails.
def untracked(root: Path = ROOT) -> set[str]:
    return _git_names(root, "ls-files", "-z", "--others", "--exclude-standard")


# Returns: The lines of `git status --porcelain` for root (every change from
#   the last commit, staged or not, and every untracked file git does not
#   ignore); empty for a clean working tree.
# Errors: subprocess.CalledProcessError when git fails.
def changes(root: Path = ROOT) -> list[str]:
    out = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "status",
                          "--porcelain", "--untracked-files=all"],
                         capture_output=True, text=True, check=True,
                         env=subprocess_env()).stdout
    return [line for line in out.splitlines() if line.strip()]


# Returns: The paths a --allow-untracked list file names: one per line, with
#   blank lines and lines starting with # skipped.
# Errors: OSError when the file cannot be read.
def allow_list(path: Path) -> set[str]:
    lines = (ln.strip() for ln in path.read_text().splitlines())
    return {ln for ln in lines if ln and not ln.startswith("#")}


# Returns: True when name matches any of the fnmatch patterns
#   (case-sensitive).
def _matches(name: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


# Returns: (kept, excluded, refused, suspect): REFUSE is checked before
#   EXCLUDE, and suspect is the kept names that match SUSPECT.
def select(names: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    kept, excluded, refused = [], [], []
    for n in names:
        if _matches(n, REFUSE):
            refused.append(n)
        elif _matches(n, EXCLUDE):
            excluded.append(n)
        else:
            kept.append(n)
    return kept, excluded, refused, [n for n in kept if SUSPECT.search(n)]


# Returns: The last commit's time (Unix seconds), or 0 without one.
def _commit_time(root: Path) -> int:
    out = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%ct"],
                         capture_output=True, text=True, check=False,
                         env=subprocess_env()).stdout.strip()
    return int(out) if out.isdigit() else 0


# Writes haskap-<version>.tar.gz (reproducible: name order, normalised
# modes and owners, the last commit's time, gzip mtime 0), its .sha256 file
# and its .manifest into out_dir (created if missing).
# Inputs: allowed is the set of untracked paths --allow-untracked names;
#   tracked_only packs the last commit only.
# Returns: The archive's path.
# Errors: Raises SystemExit before writing anything when tracked_only and the
#   working tree has changes, when a file matches REFUSE, or with strict when a
#   kept name matches SUSPECT or a kept file git does not track is not in
#   allowed (otherwise those are only printed).
def build(out_dir: Path, *, strict: bool = False, root: Path = ROOT,
          allowed: set[str] | None = None, tracked_only: bool = False) -> Path:
    if tracked_only:
        dirty = changes(root)
        if dirty:
            raise SystemExit("--tracked-only: not built: the working tree differs from the last "
                             "commit (commit or remove these first):\n  " + "\n  ".join(dirty))
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True, env=subprocess_env()).stdout.strip()
        print(f"--tracked-only: packing commit {head}")
    kept, excluded, refused, suspect = select(candidates(root, tracked_only=tracked_only))
    if refused:
        raise SystemExit("refused, not built: these files must not be released:\n  "
                         + "\n  ".join(refused))
    if suspect:
        print("looks like internal development material:\n  " + "\n  ".join(suspect))
        if strict:
            raise SystemExit("--strict: not built")
    loose = [] if tracked_only else sorted(set(kept) & untracked(root))
    if loose:
        print("not tracked by git, packed from the working tree:\n  " + "\n  ".join(loose))
        unnamed = [n for n in loose if n not in (allowed or set())]
        if strict and unnamed:
            raise SystemExit("--strict: not built: these files git does not track are not named "
                             "in --allow-untracked:\n  " + "\n  ".join(unnamed))
    name = f"haskap-{version()}"
    mtime = _commit_time(root)
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{name}.tar.gz"
    manifest = []
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for n in kept:
            data = (root / n).read_bytes()
            mode = 0o755 if os.stat(root / n).st_mode & 0o111 else 0o644
            info = tarfile.TarInfo(f"{name}/{n}")
            info.size, info.mode, info.mtime = len(data), mode, mtime
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
            manifest.append(f"{hashlib.sha256(data).hexdigest()}  {mode:o}  {n}")
    with open(archive, "wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh,
                                                   mtime=0) as gz:
        gz.write(raw.getvalue())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out_dir / f"{name}.tar.gz.sha256").write_text(f"{digest}  {archive.name}\n")
    (out_dir / f"{name}.manifest").write_text("\n".join(manifest) + "\n")
    print(f"{archive}: {len(kept)} files, {len(excluded)} left out, sha256 {digest}")
    return archive


# Parses --out, --strict, --allow-untracked and --tracked-only and builds the
# archive.
# Returns: 0.
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True, help="the folder for the archive")
    p.add_argument("--strict", action="store_true",
                   help="stop on names that look like internal development material and on "
                        "files git does not track that --allow-untracked does not name")
    p.add_argument("--allow-untracked", type=Path, metavar="FILE",
                   help="a file naming, one per line, the untracked files --strict may pack")
    p.add_argument("--tracked-only", action="store_true",
                   help="pack exactly the last commit; stop when the working tree differs")
    args = p.parse_args(argv)
    allowed = allow_list(args.allow_untracked) if args.allow_untracked else set()
    build(args.out.resolve(), strict=args.strict, allowed=allowed,
          tracked_only=args.tracked_only)
    return 0


if __name__ == "__main__":
    sys.exit(main())
