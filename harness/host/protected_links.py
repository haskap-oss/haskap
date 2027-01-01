# harness/host/protected_links.py
# Purpose: What a protected link leads to: a file a run may not change can be a link to another file of the project,
#   and a change to that other file changes what is read at the protected one. So each such target inside the project
#   is protected as well: the links are read in the run's fresh copy, before any step runs in it.
# Used by: harness/host/cli.py (reads them), harness/host/checks.py and race.py (protect what they lead to).

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from harness.checks import gate

# As many links as one path may lead through before it is no path (Linux has the same number).
HOPS = 40


# Returns: The paths inside ``folder`` that reading its link ``link`` goes through after the link itself: other links
#   on the way, and where it ends, there or not. What is outside the project is left out, and so is a folder the link
#   itself is in (that would be everything beside it).
def targets_of(folder: Path, link: str) -> list[str]:
    at, ahead, found = [], link.split("/")[::-1], []
    for _ in range(HOPS):
        here = None
        while ahead and here is None:
            part = ahead.pop()
            if part == ".." and not at:
                return found
            if part == "..":
                at.pop()
            elif part not in ("", "."):
                at.append(part)
                full = os.path.join(folder, *at)
                here = os.readlink(full) if os.path.islink(full) else None
        path = "/".join(at)
        if path != link and path not in found and not f"{link}/".startswith(f"{path}/" if path else ""):
            found.append(path)
        if here is None:
            return found
        if os.path.isabs(here):
            return found
        at.pop()
        ahead += here.split("/")[::-1]
    return found


# Returns: ``protected`` and what its ``links`` ({link: its targets}, as links_of's) lead to, and the links in there.
def with_targets(protected: Iterable[str], links: Mapping[str, list[str]]) -> list[str]:
    out, left = list(dict.fromkeys(protected)), dict(links)
    while hit := gate.protected_hits(left, out) if left else ():
        out = list(dict.fromkeys([*out, *(t for p, _ in hit for t in left.pop(p, ()))]))
    return out


# Returns: {link: its targets} of those of ``files``, all files of the project in ``folder``, that are links and
#   protected by ``protected``, or by what such a link leads to.
def links_of(folder: Path, files: Iterable[str], protected: Iterable[str]) -> dict[str, list[str]]:
    links: dict[str, list[str]] = {}
    for p in files:
        if os.path.islink(os.path.join(folder, p)) and (got := targets_of(folder, p)):
            links.setdefault(gate.canonical_path(p), []).extend(got)
    hit = gate.protected_hits(links, with_targets(protected, links)) if links else ()
    return {p: links[p] for p, _ in hit}


__all__ = ("links_of", "targets_of", "with_targets")
