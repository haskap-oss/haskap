# harness/entries/registry.py
# Purpose: The catalog's entries: the closed list in adapters/index.yaml, each with its
#   checked manifest, its adapter folder and its pinned upstream folder.
# Used by: harness.entries.support, harness.entries.install, harness.cli (`harness
#   entries`), harness.ui (the library listing), tests/entries.
#
# Only the entries index.yaml lists exist: an adapter folder that is not listed is never
# loaded or imported unless asked for by its id (load_one: its own tests). The Catalog orders
# each shelf group by stars (harness.entries.stars), the index's order breaking ties; each
# listed manifest names its shelf. Loading checks each manifest and that its upstream folder holds the
# pinned commit; the (slower) tree hash is checked by ``source_refusal`` when an entry is
# installed or run, and by the test suite for every entry.

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

from harness.entries import manifest as manifest_mod
from harness.entries import upstream
from harness.paths import harness_root

INDEX = "index.yaml"


# One listed entry: its manifest, its adapter folder (adapters/<id>_adapter) and its
# upstream folder (catalog_upstream/<id>).
@dataclass(frozen=True)
class Entry:
    manifest: manifest_mod.EntryManifest
    adapter_dir: Path
    # catalog_upstream/<id>; None for a binary-pinned proprietary program (manifest.source None).
    source_dir: Path | None

    @property
    def id(self) -> str:
        return self.manifest.id

    # Returns: Why the upstream copy is not the pinned commit unchanged, or "".
    def source_refusal(self) -> str:
        if self.source_dir is None:
            # Nothing copied: the pin is the toolchain's hash-checked binary, whose
            # version must be the one this adapter was tested with.
            from harness.entries import install

            want = install.declared_version(self.manifest.install.toolchain)
            if want != self.manifest.upstream.tag:
                return (f"{self.manifest.name} {self.manifest.upstream.tag} is the version "
                        f"its adapter was tested with, but {want or 'no version'} is pinned")
            return ""
        return upstream.refusal(self.source_dir, self.manifest.upstream.commit)


# Returns: The folder holding adapters/ and catalog_upstream/ (the checkout, or ``root``
#   when given).
def root(override: Path | None = None) -> Path:
    return Path(override) if override is not None else harness_root()


# Returns: The ids adapters/index.yaml lists, in its order.
# Errors: ValueError for an index that is not a list of unique ids.
def listed(base: Path | None = None) -> list[str]:
    path = root(base) / "adapters" / INDEX
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    ids = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError(f"{path}: 'entries' must be a list of entry ids")
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: an entry is listed twice")
    return list(ids)


# Returns: The entry ``entry_id`` from the folders under ``base`` (listed or not: an unlisted
#   adapter is loaded only by asking for it here, never by entries() or get()).
# Errors: ValueError when its manifest is missing or refused, names another id, is listed
#   with no catalog shelf, or its upstream folder does not record the pinned commit.
def load_one(entry_id: str, base: Path | None = None) -> Entry:
    r = root(base)
    adapter_dir = r / "adapters" / f"{entry_id.replace('-', '_')}_adapter"
    path = adapter_dir / "manifest.yaml"
    if not path.is_file():
        raise ValueError(f"entry {entry_id!r} is listed but {path} does not exist")
    m = manifest_mod.load(path)
    if m.id != entry_id:
        raise ValueError(f"{path}: id {m.id!r} is not the listed {entry_id!r}")
    if m.shelf is None and entry_id in listed(base):
        raise ValueError(f"{path}: a listed entry names its catalog shelf (shelf, and on a "
                         "shelf with groups its group: harness.entries.shelves)")
    if m.source is None:
        return Entry(manifest=m, adapter_dir=adapter_dir, source_dir=None)
    source_dir = r / m.source.path
    try:
        record = upstream.read_record(source_dir)
    except ValueError as exc:
        raise ValueError(f"entry {entry_id!r}: {exc}") from exc
    if (record.get("kind") or "git") != m.upstream.kind:
        raise ValueError(f"entry {entry_id!r}: {source_dir} holds a {record.get('kind') or 'git'}"
                         f" record, the manifest's upstream is {m.upstream.kind}")
    if record["commit"] != m.upstream.commit:
        raise ValueError(f"entry {entry_id!r}: {source_dir} holds commit "
                         f"{record['commit'][:12]}, the manifest pins "
                         f"{m.upstream.commit[:12]}")
    return Entry(manifest=m, adapter_dir=adapter_dir, source_dir=_writable_source(source_dir, m))


# Returns: Every listed entry by id, from the checkout (cached) or from ``base``.
# Errors: ValueError naming the first entry that does not load.
def entries(base: Path | None = None) -> dict[str, Entry]:
    if base is None:
        return dict(_checkout_entries())
    return {i: load_one(i, base) for i in listed(base)}


@cache
def _checkout_entries() -> tuple[tuple[str, Entry], ...]:
    return tuple((i, load_one(i)) for i in listed())


# Returns: The entry ``entry_id``, or None when it is not listed.
def get(entry_id: str, base: Path | None = None) -> Entry | None:
    return entries(base).get(entry_id)


# Where an entry's pinned source is fetched when the folder holding adapters/ may not be
# written (the Mac app's signed bundle, whose seal any added file breaks): $HASKAP_UPSTREAM_ROOT,
# set by the app's launcher to a folder in its data. The bundle keeps the record alone; the
# record is copied there and the source fetched beside it, accepted by the same tree hash.
UPSTREAM_ROOT_ENV = "HASKAP_UPSTREAM_ROOT"


# Returns: ``source_dir`` itself, or with $HASKAP_UPSTREAM_ROOT set and the source not in
#   ``source_dir``, its place under that root (made, holding a copy of the record).
# Errors: OSError when the folder or the record copy cannot be written.
def _writable_source(source_dir: Path, m) -> Path:
    import os
    import shutil

    alt_root = os.environ.get(UPSTREAM_ROOT_ENV)
    if not alt_root or not upstream.missing_source(source_dir):
        return source_dir
    alt = Path(alt_root) / m.source.path
    record = source_dir / upstream.RECORD
    mine = alt / upstream.RECORD
    if not mine.is_file() or mine.read_bytes() != record.read_bytes():
        # A changed pin: the old fetched copy is another commit's; it is replaced.
        if alt.exists():
            shutil.rmtree(alt)
        alt.mkdir(parents=True)
        shutil.copyfile(record, mine)
    return alt
