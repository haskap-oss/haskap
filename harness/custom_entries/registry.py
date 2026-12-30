# harness/custom_entries/registry.py
# Purpose: The approved custom entries as catalog entries (harness.entries.registry.Entry), found
#   by their id, and why one cannot be used now.
# Used by: harness.entries.registry (get, for an id that starts with "custom-"),
#   harness.haskap_agents (what a plan may use), harness.entries.run and broker (before a run).
#
# Custom entries are one of Haskap's Experiments (harness.experiments). While those are off, entries()
# lists none and why_not refuses every one, which is what hides them everywhere: a plan, a search, the
# tools of a chat, a crew. get() still finds one, so what holds it (its sandbox, its hosts, its
# accounts, who may send what) is as strict as when they are on, and nothing of the person's is
# touched. A run that began while they were on goes on to its end (GOING).
#
# Only an entry the person approved is here, as Haskap's own copy of that version: the folder the
# person sees is never what runs. harness.entries.registry.entries() stays the built-in catalog
# alone, so code that goes through every entry meets a custom one only where it asks for it here.

from __future__ import annotations

import contextlib
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from harness.custom_entries import folder, manifest, store
from harness.custom_entries.refusals import CustomRefused
from harness.entries.registry import Entry


# One custom entry, as the entry's code sees it: adapter/ and tool/ of the approved version.
@dataclass(frozen=True)
class CustomEntry(Entry):
    slug: str = ""
    digest: str = ""
    # Whether it is the one its own checks are trying out (trial), before it may be used.
    trying: bool = False
    # The accounts of its own it declares, by their short names (harness.custom_entries.accounts).
    own_accounts: dict = field(default_factory=dict, compare=False)
    # The commands of its own tests (manifest.Authored.tests).
    tests: tuple = ()

    custom = True

    # Returns: Why it may not be installed or run now, or "".
    def source_refusal(self) -> str:
        return str(why_not(self) or "")

    # Returns: Where its part ``name`` under another licence (nonfree_parts) is: a folder of its
    #   own tool.
    def part_dir(self, name: str) -> Path:
        return self.source_dir / name


# Set in the process of a run that began while the Experiments were on (harness.ui.host_runs), which
# may use its custom entries until it ends.
GOING = "HASKAP_RUN_HAS_CUSTOM_ENTRIES"


# Returns: Whether custom entries are on here: they are one of the Experiments.
def on() -> bool:
    from harness import experiments

    return experiments.on()


# Returns: Why custom entry ``name`` cannot be used while the Experiments are off, or None.
def _off(name: str) -> CustomRefused | None:
    if on() or os.environ.get(GOING):
        return None
    return CustomRefused("“{name}” is a custom entry, one of Haskap's Experiments, and they are off. "
                         "Turn them on in Settings, System, Experiments.", name=name)


# The entries whose checks run in this process now, by id (trial).
_TRIALS: dict[str, CustomEntry] = {}
_TRIALS_LOCK = threading.Lock()


# Returns: Whether ``entry_id`` is a custom entry's id. (No built-in entry's starts so.)
def is_custom(entry_id: str) -> bool:
    return str(entry_id or "").startswith(manifest.PREFIX)


# Returns: The entry of version ``digest`` of ``slug`` in folder ``where`` (Haskap's own copy).
# Errors: CustomRefused when it is no usable entry.
def made(slug: str, digest: str, where: Path, trying: bool = False) -> CustomEntry:
    a = manifest.authored(where)
    tool = where / folder.TOOL
    return CustomEntry(manifest=manifest.completed(a, slug, digest),
                       adapter_dir=where / folder.ADAPTER,
                       # (None for one whose program is all in what it installs.)
                       source_dir=tool if tool.is_dir() else None,
                       slug=slug, digest=digest, trying=trying, own_accounts=a.own,
                       tests=a.tests)


# Entries as last read, by (slug, version): Haskap's copy of a version never changes.
_READ: dict[tuple[str, str], CustomEntry] = {}


# Returns: The custom entry ``entry_id`` as the version that runs (store.working: the one the person
#   approved), or None when there is none (also for one that is only in its folder: it is not an
#   entry before it is approved). It may not be usable now: why_not says.
def get(entry_id: str) -> CustomEntry | None:
    with _TRIALS_LOCK:
        trial = _TRIALS.get(entry_id)
    if trial is not None:
        return trial
    slug = str(entry_id or "").removeprefix(manifest.PREFIX)
    if not is_custom(entry_id) or not folder.SLUG.match(slug):
        return None
    approved = store.working(store.record(slug))
    if not approved:
        return None
    key = (slug, approved)
    kept = _READ.get(key)
    try:
        where = store.version_dir(slug, approved)
        if kept is not None and kept.adapter_dir.parent == where and where.is_dir():
            return kept
        got = made(slug, approved, where)
    except (CustomRefused, OSError):
        return None
    if len(_READ) > 256:
        _READ.clear()
    _READ[key] = got
    return got


# Returns: Every approved custom entry by id, with the usable ones alone when ``usable``; none while the
#   Experiments are off, unless ``hidden`` asks for those there are all the same (to stop what one runs
#   in the background, or to keep what one needs; never to offer or start one).
def entries(usable: bool = False, hidden: bool = False) -> dict[str, CustomEntry]:
    out = {}
    if not (hidden or on()):
        return out
    for slug in folder.slugs():
        e = get(manifest.PREFIX + slug)
        if e is not None and (not usable or _unsound(e, quick=True) is None):
            out[e.id] = e
    return out


# Returns: Who made entry ``e``, as it is said wherever it is named (store.maker).
def maker(e: CustomEntry) -> dict:
    return store.maker(store.record(e.slug), e.manifest.upstream.authors)


# Returns: The name of entry ``e`` as a run's page says it: always with that it is custom and who
#   made it.
def named(e: CustomEntry) -> str:
    from harness.ui.words import tr

    who = maker(e)
    if who["who"] == "you":
        return tr("{name} (custom, made by you)", name=e.manifest.name)
    if who["name"]:
        return tr("{name} (custom, made by {maker})", name=e.manifest.name, maker=who["name"])
    return tr("{name} (custom)", name=e.manifest.name)


# Returns: Why ``e`` may not be used now (a CustomRefused), or None: the Experiments are off (_off), or it
#   is not sound (_unsound). Its own checks (trial) go on either way.
def why_not(e: CustomEntry, quick: bool = False) -> CustomRefused | None:
    return (None if e.trying else _off(e.manifest.name)) or _unsound(e, quick)


# Returns: Why ``e`` is not as it may be used (a CustomRefused), or None: its folder is not as it was
#   approved (for one somebody else made: one made here goes on as its last good version while
#   its folder is edited), its checks have not passed, or Haskap's copy is not whole. ``quick``:
#   without reading Haskap's copy again (a list; a run always reads it).
def _unsound(e: CustomEntry, quick: bool = False) -> CustomRefused | None:
    if e.trying:
        with _TRIALS_LOCK:
            mine = _TRIALS.get(e.id) is e
        try:
            if mine and folder.digest(e.adapter_dir.parent) == e.digest:
                return None
        except CustomRefused as exc:
            return exc
        return CustomRefused("There is no such custom entry.")
    name = e.manifest.name
    try:
        v = store.view(e.slug)
    except CustomRefused as exc:
        return exc
    mine = v.record.get("origin") == "made" and v.works == e.digest
    if v.state == "broken" and not mine:
        return v.problem
    if not mine and (v.digest != e.digest or v.state in ("new", "changed")):
        return CustomRefused("The files of “{name}” changed since you approved it. Look at what "
                             "changed in the Catalog and approve it again.", name=name)
    if not (v.record.get("checks") or {}).get(e.digest, {}).get("ok"):
        return CustomRefused("“{name}” has not passed Haskap's checks, so it cannot run yet.",
                             name=name)
    if not quick:
        try:
            if folder.digest(e.adapter_dir.parent) != e.digest:
                raise CustomRefused("Its folder is not there.")
        except CustomRefused:
            return CustomRefused("Haskap's own copy of “{name}” is not what you approved. "
                                 "Approve it again in the Catalog.", name=name)
    return None


# Adds each custom entry of ``ids`` to ``good`` (the catalog's entries by id), or why it cannot be
#   used now to ``bad`` ({id: why}): for code that reads the whole catalog and then a plan's steps.
def add_to(good: dict, bad: dict, ids) -> None:
    from harness.ui.words import said_error_text, tr

    for i in {str(x) for x in ids if is_custom(str(x or ""))}:
        e = get(i)
        why = why_not(e, quick=True) if e is not None else None
        if e is None:
            bad[i] = tr("this custom entry was removed, or is not approved")
        elif why is not None:
            bad[i] = said_error_text(why)
        else:
            good[i] = e


# Returns: Why entry ``entry_id`` cannot be used now, in the person's language; "" when it can, or is no
#   custom entry.
def missing(entry_id: str) -> str:
    bad: dict = {}
    add_to({}, bad, [entry_id])
    return bad.get(str(entry_id), "")


# Makes ``e`` the entry this process finds by its id: in the sandbox of its own adapter
#   (adapters/_shared/injail/custom_runner.py) and on a machine's Haskap, which have none of
#   the person's records.
def known_here(e: CustomEntry) -> None:
    with _TRIALS_LOCK:
        _TRIALS[e.id] = e


# Makes the entry in ``where`` (version ``digest`` of ``slug``) usable in this process alone
#   while the block runs, for its own checks.
@contextlib.contextmanager
def trial(slug: str, digest: str, where: Path):
    e = made(slug, digest, where, trying=True)
    with _TRIALS_LOCK:
        if e.id in _TRIALS:
            raise CustomRefused("Its checks are running already.")
        _TRIALS[e.id] = e
    try:
        yield e
    finally:
        with _TRIALS_LOCK:
            _TRIALS.pop(e.id, None)
