# scripts/merge_locks.py
# Purpose: Merges an entry's per-platform hash-locked lockfiles (each made by `uv pip compile
#   --python-platform ...` for one of Haskap's platforms) into the one lockfile its manifest
#   names, which harness.entries.install installs on every platform (--require-hashes,
#   --no-deps): a package pinned the same on every platform given (the same requirement and the
#   same hashes) is written once, exactly as the first platform's lock writes it; one pinned
#   otherwise is written once per pin, each with the environment marker of the platforms that
#   pin is for. So the first platform's packages, versions and hashes are its own lock's
#   exactly, and each other platform installs what its own compile chose. For an entry whose
#   universal resolution (uv pip compile --universal) would fork on Python versions it never
#   runs on (a dependency's python_version markers), where each platform's compile does not.
# Used by: maintainers, by hand, when an entry's pins move (its requirements.in names the
#   commands): python scripts/merge_locks.py -o requirements.lock linux-x64=x64.lock
#   linux-arm64=arm64.lock darwin-arm64=mac.lock. Standard library only.

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Each platform's environment marker, as uv writes markers (manifest.PLATFORMS).
MARKERS = {
    "linux-x64": "platform_machine == 'x86_64' and sys_platform == 'linux'",
    "linux-arm64": "platform_machine == 'aarch64' and sys_platform == 'linux'",
    "darwin-arm64": "sys_platform == 'darwin'",
}
# The shorter marker of both Linux platforms together.
LINUX = "sys_platform == 'linux'"


# Returns: The requirement blocks of lockfile text ``text`` (a requirement line, its hashes and
#   its "# via" lines), by package name, in order; a requirement of its own with a marker is
#   refused, as its platforms are what this script decides.
# Errors: ValueError for a block that is not a requirement, or one with a marker.
def blocks(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for block in re.split(r"\n(?=[A-Za-z0-9])", text.strip("\n")):
        if block.startswith("#"):
            continue
        head = block.split("\n", 1)[0]
        if " ; " in head:
            raise ValueError(f"a lock for one platform has a marker: {head}")
        name = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", head)
        if not name or not head.endswith(" \\"):
            raise ValueError(f"not a hash-locked requirement: {head}")
        out[name.group(0).lower()] = block
    return out


# Returns: What a block pins: its requirement and its sorted hashes (not its annotations).
def pin(block: str) -> tuple[str, tuple[str, ...]]:
    return (block.split("\n", 1)[0][:-2].strip(),
            tuple(sorted(re.findall(r"sha256:[0-9a-f]{64}", block))))


# Returns: The environment marker of ``platforms`` (a subset of MARKERS), as one expression.
def marker(platforms: list[str]) -> str:
    if set(platforms) == {"linux-x64", "linux-arm64"}:
        return LINUX
    if len(platforms) == 1:
        return MARKERS[platforms[0]]
    return " or ".join(f"({MARKERS[p]})" if " and " in MARKERS[p] else MARKERS[p]
                       for p in platforms)


# Returns: Lockfile ``block`` with ``mark`` added to its requirement line.
def marked(block: str, mark: str) -> str:
    head, _, rest = block.partition("\n")
    return f"{head[:-2]} ; {mark} \\\n{rest}"


# Returns: The merged lockfile text of ``locks`` (platform -> lockfile text, the first one
#   first), sorted by package name as uv sorts it.
def merge(locks: dict[str, str]) -> str:
    parsed = {p: blocks(t) for p, t in locks.items()}
    names = sorted({n for b in parsed.values() for n in b})
    out: list[str] = []
    for name in names:
        groups: dict[tuple, list[str]] = {}
        for p, b in parsed.items():
            if name in b:
                groups.setdefault(pin(b[name]), []).append(p)
        if len(groups) == 1 and len(next(iter(groups.values()))) == len(parsed):
            out.append(parsed[next(iter(parsed))][name])
            continue
        for platforms in groups.values():
            out.append(marked(parsed[platforms[0]][name], marker(platforms)))
    return "\n".join(out) + "\n"


# Returns: Exit status 0 when the merged lock was written. Errors: argparse's usage, ValueError.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Merge per-platform hash-locked lockfiles.")
    ap.add_argument("-o", "--output", required=True, type=Path)
    ap.add_argument("locks", nargs="+", help="PLATFORM=LOCKFILE, the first one's pins kept as is")
    args = ap.parse_args(argv)
    locks: dict[str, str] = {}
    for spec in args.locks:
        platform, _, path = spec.partition("=")
        if platform not in MARKERS or not path:
            ap.error(f"{spec}: PLATFORM=LOCKFILE, PLATFORM one of {', '.join(MARKERS)}")
        locks[platform] = Path(path).read_text(encoding="utf-8")
    args.output.write_text(merge(locks), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
