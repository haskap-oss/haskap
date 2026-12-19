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
#   linux-arm64=arm64.lock darwin-arm64=mac.lock (darwin-x64=intel-mac.lock too, for an entry
#   that runs on an Intel Mac). Standard library only.
#   With --onto LOCK, one Windows platform's lock is added to LOCK, a lockfile already merged
#   (or one platform's): every pin LOCK has stays as it is for the platforms it was for, so
#   nothing changes where it already installed; a package Windows pins the same is left
#   unmarked, one it pins otherwise gets Windows' own pin marked for Windows and LOCK's marked
#   for every other platform, and one LOCK has alone is marked for every other platform:
#   python scripts/merge_locks.py --onto requirements.lock -o requirements.lock \
#     windows-x64=win.lock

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
    "darwin-x64": "platform_machine == 'x86_64' and sys_platform == 'darwin'",
}
# The Windows platforms a lock may be added for (--onto), with the markers of that platform and
# of every other one. Python's platform_machine on x86-64 Windows is "AMD64"; Windows on Arm is
# not one of Haskap's Python platforms, so Windows' marker is the platform alone.
ONTO = {"windows-x64": ("sys_platform == 'win32'", "sys_platform != 'win32'")}
# The shorter marker of both Linux platforms together, and of both Macs together.
LINUX = "sys_platform == 'linux'"
DARWIN = "sys_platform == 'darwin'"
# An Apple silicon Mac alone, when an Intel Mac's lock is merged too (Python's
# platform_machine there is "arm64").
DARWIN_ARM = "platform_machine == 'arm64' and sys_platform == 'darwin'"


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


# Returns: The environment marker of ``platforms`` (a subset of MARKERS), as one expression;
#   with ``every`` (all the platforms merged) holding darwin-x64, darwin-arm64 alone is Apple
#   silicon's (DARWIN_ARM), and both Macs together are DARWIN.
def marker(platforms: list[str], every: tuple[str, ...] = ()) -> str:
    if set(platforms) == {"linux-x64", "linux-arm64"}:
        return LINUX
    marks = {p: MARKERS[p] for p in platforms}
    if "darwin-x64" in every and "darwin-arm64" in marks:
        marks["darwin-arm64"] = DARWIN_ARM
    if {"darwin-x64", "darwin-arm64"} <= set(marks):
        del marks["darwin-x64"]
        marks["darwin-arm64"] = DARWIN
    if {"linux-x64", "linux-arm64"} <= set(marks):
        del marks["linux-arm64"]
        marks["linux-x64"] = LINUX
    if len(marks) == 1:
        return next(iter(marks.values()))
    return " or ".join(f"({m})" if " and " in m else m for m in marks.values())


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
            out.append(marked(parsed[platforms[0]][name], marker(platforms, tuple(parsed))))
    return "\n".join(out) + "\n"


# Returns: The requirement blocks of lockfile text ``text`` (merged: a requirement line may carry
#   a marker), in order, each as (package name, its marker or "", the block).
# Errors: ValueError for a block that is not a hash-locked requirement.
def marked_blocks(text: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for block in re.split(r"\n(?=[A-Za-z0-9])", text.strip("\n")):
        if block.startswith("#"):
            continue
        head = block.split("\n", 1)[0]
        name = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", head)
        if not name or not head.endswith(" \\"):
            raise ValueError(f"not a hash-locked requirement: {head}")
        mark = head[:-2].partition(" ; ")[2].strip()
        out.append((name.group(0).lower(), mark, block))
    return out


# Returns: The lockfile text of ``lock`` (already merged, or one platform's) with Windows
#   platform ``platform``'s own lock ``added`` merged in (see --onto above), sorted by package
#   name as uv sorts it, each package's blocks in their order.
# Errors: ValueError for an unknown platform, a block of ``lock`` whose marker could already
#   hold on Windows (it names win32), or a marker in ``added``.
def onto(lock: str, platform: str, added: str) -> str:
    if platform not in ONTO:
        raise ValueError(f"--onto adds one of {', '.join(ONTO)}, not {platform}")
    here, others = ONTO[platform]
    new = blocks(added)
    same: set[str] = set()
    out: list[tuple[str, str]] = []
    for name, mark, block in marked_blocks(lock):
        if "win32" in mark:
            raise ValueError(f"{name} is already pinned for Windows: {mark}")
        if mark:
            out.append((name, block))     # Linux's or a Mac's alone: never Windows'
        elif name in new and pin(new[name]) == pin(block):
            same.add(name)
            out.append((name, block))
        else:
            out.append((name, marked(block, others)))
    for name, block in new.items():
        if name not in same:
            out.append((name, marked(block, here)))
    order = {name: i for i, name in enumerate(sorted({n for n, _ in out}))}
    out.sort(key=lambda nb: order[nb[0]])
    return "\n".join(b for _, b in out) + "\n"


# Returns: Exit status 0 when the merged lock was written. Errors: argparse's usage, ValueError.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Merge per-platform hash-locked lockfiles.")
    ap.add_argument("-o", "--output", required=True, type=Path)
    ap.add_argument("--onto", type=Path, help="a lockfile to add one Windows platform's lock to")
    ap.add_argument("locks", nargs="+", help="PLATFORM=LOCKFILE, the first one's pins kept as is")
    args = ap.parse_args(argv)
    if args.onto is not None:
        if len(args.locks) != 1 or "=" not in args.locks[0]:
            ap.error("--onto takes one PLATFORM=LOCKFILE")
        platform, _, path = args.locks[0].partition("=")
        if platform not in ONTO:
            ap.error(f"--onto adds one of {', '.join(ONTO)}")
        text = onto(args.onto.read_text(encoding="utf-8"), platform,
                    Path(path).read_text(encoding="utf-8"))
        args.output.write_text(text, encoding="utf-8", newline="\n")
        return 0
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
