#!/usr/bin/env python3
# scripts/other_systems.py
# Purpose: Says what of Haskap's catalog and tools is still made for an older version on a Mac or
#   Windows PC than the one pinned now, and records an entry's parts there as made for the pinned
#   one. Haskap is developed on Linux: a pin moved there leaves each manifest's
#   upstream.other_systems as it was, and until it is recorded here the new version runs in that
#   computer's Linux VM, or natively with a notice (harness.machines.vm_session).
# Used by: maintainers, after looking at an entry's Mac or Windows parts;
#   scripts/upstream_import.py (moved), tests/installation/test_other_systems.py.
#
#   .venv/bin/python scripts/other_systems.py                         what waits, per system
#   .venv/bin/python scripts/other_systems.py checked ID [SYSTEM ...]
#       records entry ID's parts as made for its pin now: on every Mac and Windows platform it
#       names, or only on each SYSTEM (macos, windows, or a platform such as windows-arm64)
#
# What it writes says which pin the parts were made for, not that somebody ran them on a real Mac
# or PC. Haskap's own tools (config/toolchains.yaml) need no command: a platform whose download
# stays older says its own ``version`` in its block, which is all this lists of them.

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SYSTEMS = {"macos": "darwin-", "windows": "windows-"}


# Returns: The Mac and Windows platforms manifest ``m`` has a build for, or those of them each of
#   ``systems`` names (a system of SYSTEMS or one platform).
# Errors: ValueError for a system it has no build for.
def platforms(m, systems: tuple[str, ...] = ()) -> list[str]:
    own = [p for p in m.platforms if not p.startswith("linux-")]
    if not systems:
        return own
    out = []
    for s in systems:
        named = [p for p in own if p == s or p.startswith(SYSTEMS.get(s, "\0"))]
        if not named:
            raise ValueError(f"{m.name} has no build for {s} (it has: {', '.join(own) or 'none'})")
        out += named
    return list(dict.fromkeys(out))


# Returns: ``text`` (a manifest's) with ``made`` (a pin, or {platform: pin}) as its
#   upstream.other_systems: the line replaced, or added after the pin's own lines.
def recorded(text: str, made: str | dict[str, str]) -> str:
    value = (json.dumps(made) if isinstance(made, str) else
             "{" + ", ".join(f"{p}: {json.dumps(v)}" for p, v in made.items()) + "}")
    line = f"  other_systems: {value}\n"
    # (The last one, which is the one read, where a manifest gives its upstream twice.)
    start = [m.end() for m in re.finditer(r"^upstream:.*\n", text, re.MULTILINE)][-1]
    end = re.search(r"^\S", text[start:], re.MULTILINE)
    stop = start + end.start() if end else len(text)
    block = text[start:stop]
    new, n = re.subn(r"^  other_systems:.*\n", lambda _m: line, block, count=1, flags=re.MULTILINE)
    if not n:
        at = max(m.end() for m in re.finditer(r"^  (?:commit|tag):.*\n", block, re.MULTILINE))
        new = block[:at] + line + block[at:]
    return text[:start] + new + text[stop:]


# Records ``entry``'s parts on ``systems`` (every one it names without any) as made for its pin.
# Returns: The platforms recorded.
# Errors: ValueError for a system it has no build for.
def checked(entry, systems: tuple[str, ...] = ()) -> list[str]:
    m = entry.manifest
    now, own, these = m.upstream.short_pin, platforms(m), platforms(m, systems)
    if not own:
        raise ValueError(f"{m.name} has no Mac or Windows build to record")
    made = {p: now if p in these else m.made_for(p) for p in own}
    path = entry.adapter_dir / "manifest.yaml"
    path.write_text(recorded(path.read_text(encoding="utf-8"),
                             now if set(made.values()) == {now}
                             else {p: v for p, v in made.items() if v}), encoding="utf-8")
    return these


# Returns: The lines that say what waits: each platform with the entries whose parts there were
#   made for another pin, then the tools older on some platform.
def waiting(entries: dict, declared: dict) -> list[str]:
    from harness.runtime import toolchains

    out = []
    for p in sorted({p for e in entries.values() for p in platforms(e.manifest)}):
        behind = [e.manifest for e in entries.values() if e.manifest.behind_on(p)]
        out += [f"{p}: {m.id} is pinned at {m.upstream.short_pin}, its parts there were made for "
                f"{m.made_for(p)}" for m in behind]
    for name, decl in sorted(declared.items()):
        for tag in sorted(toolchains.BLOCK_KEYS & set(decl if isinstance(decl, dict) else ())):
            own = (decl[tag] or {}).get("version") if isinstance(decl[tag], dict) else None
            if own and decl.get("version") and str(own) != str(decl["version"]):
                out.append(f"{tag}: the tool {name} is {own} there, {decl['version']} elsewhere")
    return out


# Returns: What to say once the source of the entry of manifest ``m`` is imported at the pin whose
#   short form is ``pin``: the systems whose parts were made for another one, or "".
def moved(m, pin: str) -> str:
    behind = [p for p in platforms(m) if m.made_for(p) and m.made_for(p) != pin]
    if not behind:
        return ""
    return (f"{m.name}'s parts on {', '.join(behind)} were made for "
            f"{' and '.join(sorted({m.made_for(p) for p in behind}))}. Leave upstream.other_systems "
            f"in its manifest as it is: with the new pin it runs there in the Linux VM, or "
            f"natively with a notice, until you have looked at those parts and run "
            f"scripts/other_systems.py checked {m.id} [macos|windows]")


# Lists what waits, or records an entry (see the header). Returns: The exit code.
def main(argv: list[str] | None = None) -> int:
    from harness.entries import registry

    args = sys.argv[1:] if argv is None else argv
    if not args:
        import yaml

        declared = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text(encoding="utf-8"))
        # (As this Haskap ships them, whatever this computer upgraded for itself.)
        lines = waiting({i: registry.load_one(i) for i in registry.listed()}, declared)
        print("\n".join(lines) or "Nothing waits: every Mac and Windows part was made for the "
                                  "version pinned now.")
        return 0
    if args[0] != "checked" or len(args) < 2:
        print("usage: other_systems.py [checked ID [SYSTEM ...]]", file=sys.stderr)
        return 2
    entry = registry.load_one(args[1]) if args[1] in registry.listed() else None
    if entry is None:
        print(f"{args[1]} is not in the catalog", file=sys.stderr)
        return 1
    try:
        done = checked(entry, tuple(args[2:]))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{args[1]}: its parts on {', '.join(done)} are recorded as made for "
          f"{entry.manifest.upstream.short_pin}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
