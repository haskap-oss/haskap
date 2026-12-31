# harness/entries/stars.py
# Purpose: How popular each catalog entry is: its repository's star count, kept in
#   config/entry-stars.json with the day it was read; the order of a shelf group's cards (most
#   stars first); and the popular entries setup installs by default (DEFAULT_STARS).
# Used by: harness.ui.catalog_needs (the Catalog's order within each group, after its rule that
#   entries with a requirement go last), harness.haskap_agents.opening, harness.setup_sizes
#   (the entries ./setup.sh installs by default), scripts/entry_stars.py (which writes the file),
#   tests/entries/test_entry_stars.py.
#
# The rule for the default installs: an entry installs with Haskap when its repository has at
# least DEFAULT_STARS stars, and in each shelf group the most-starred entry does too, so no group
# starts with nothing installed (the most-starred of those that need nothing from outside beyond
# a model connection, when the group has one: harness.entries.needs.external). An entry that
# waits for something only the person can give (a required account or sign-in, a licence
# accepted, a GPU: needs.from_person) is not installed by default. The entries Haskap's own
# agents need install whatever their stars (harness.setup_sizes.popular). The rest stay in the
# Catalog, greyed, with Install. An entry whose stars were not read, or that has no repository to
# read them from (a vendor-terms entry, recorded with forge null), is not installed by default
# and is ordered last in its group, in adapters/index.yaml's order.

from __future__ import annotations

import json
from pathlib import Path

from harness.paths import harness_root
from harness.runtime import once

# The star counts, written by scripts/entry_stars.py.
DATA = harness_root() / "config" / "entry-stars.json"
# An entry with at least this many stars installs with Haskap by default.
DEFAULT_STARS = 20_000

_cache: dict = {"mtime": None, "data": {}}


# Returns: The stars file as data ({"read", "entries": {id: {"repo", "forge", "stars",
#   "read"}}}), read again when it changed; {} when it is missing or cannot be read.
def data(path: Path | None = None) -> dict:
    p = Path(path or DATA)
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    if path is None and _cache["mtime"] == mtime:
        return _cache["data"]
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = {}
    got = got if isinstance(got, dict) else {}
    if path is None:
        _cache.update(mtime=mtime, data=got)
    return got


# Returns: Entry ``entry_id``'s star count, or None when it was not read, or when it has no
#   repository to read (a vendor-terms entry, recorded with forge null).
def count(entry_id: str) -> int | None:
    row = (once.of(data).get("entries") or {}).get(entry_id) or {}
    if not row.get("forge"):
        return None
    n = row.get("stars")
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None


# Returns: ``ids`` ordered by stars, most first; those not read last, each tie in the order given.
def order(ids) -> list[str]:
    ids = list(ids)
    return sorted(ids, key=lambda i: (count(i) is None, -(count(i) or 0), ids.index(i)))


# Returns: Whether ``manifest``'s licence limits what it may be used for (non-commercial only,
#   or its maker's terms: harness.entries.areas.question asks before a plan uses it). Such an
#   entry is never installed by default, however many stars it has: a person installs it by
#   name, knowing its terms. Claude Code, used on the person's own plan, is not limited here.
def limited(manifest) -> bool:
    if getattr(manifest, "upstream", None) is None:
        return False
    from harness.entries import areas

    return bool(areas.question(manifest))


# Returns: The ids of ``entries`` ({id: Entry}, the catalog's) that install with Haskap by default,
#   in the catalog's order: at least DEFAULT_STARS stars, or the most-starred of its shelf group;
#   never an entry whose licence limits its use (``limited``) or that waits for something only
#   the person can give (harness.entries.needs.from_person).
def defaults(entries: dict) -> list[str]:
    from harness.entries import needs

    groups: dict[tuple, list[str]] = {}
    for i, e in entries.items():
        if limited(e.manifest) or needs.from_person(e.manifest):
            continue
        groups.setdefault((e.manifest.shelf, e.manifest.group), []).append(i)
    keep = set()
    for ids in groups.values():
        ranked = [i for i in order(ids) if count(i) is not None]
        keep.update(i for i in ranked if count(i) >= DEFAULT_STARS)
        if ranked:
            plain = [i for i in ranked if not needs.external(entries[i].manifest)]
            keep.add((plain or ranked)[0])
    return [i for i in entries if i in keep]
