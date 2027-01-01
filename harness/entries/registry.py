# harness/entries/registry.py
# Purpose: The catalog's entries: the closed list in adapters/index.yaml, each with its
#   checked manifest, its adapter folder and its pinned upstream folder.
# Used by: harness.entries.support, harness.entries.install, harness.cli (`harness
#   entries`), harness.ui (the library listing), tests/entries.
#
# The index also names the vendor programs listed entries need (its ``requirements``: Google's
# Android SDK for Android Skills), each a checked manifest with
# its own pins, licence, account and installation, and never a card, a plan's step or a run of
# its own (requirement, requirements_of); and the entries that were replaced (its ``replaced``:
# {old id: new id}), so what a person saved under an old id is the new entry's (get, current).
#
# Only the entries index.yaml lists exist: an adapter folder that is not listed is never
# loaded or imported unless asked for by its id (load_one: its own tests). The Catalog orders
# each shelf group by stars (harness.entries.stars), the index's order breaking ties; each
# listed manifest names its shelf. Loading checks each manifest and that its upstream folder holds the
# pinned commit; the (slower) tree hash is checked by ``source_refusal`` when an entry is
# installed or run, and by the test suite for every entry.

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from harness.entries import manifest as manifest_mod
from harness.entries import upstream
from harness.paths import harness_root
from harness.platform import native
from harness.runtime import file_lock

INDEX = "index.yaml"


# One listed entry: its manifest, its adapter folder (adapters/<id>_adapter) and its
# upstream folder (catalog_upstream/<id>).
@dataclass(frozen=True)
class Entry:
    manifest: manifest_mod.EntryManifest
    adapter_dir: Path
    # catalog_upstream/<id>; None for a binary-pinned proprietary program (manifest.source None).
    source_dir: Path | None
    # Where the lockfiles of a release the person upgraded it to are (harness.entries.local_pins),
    # used in place of the adapter's of the same name; None: the adapter's own.
    lock_dir: Path | None = None

    # Whether it is one of the person's custom entries (harness.custom_entries.registry
    # .CustomEntry): its code never runs in Haskap's own process.
    custom = False

    @property
    def id(self) -> str:
        return self.manifest.id

    # Returns: Why the upstream copy is not the pinned commit unchanged, or "".
    def source_refusal(self) -> str:
        if self.source_dir is None:
            # Nothing copied: the pin is the toolchain's hash-checked binary, whose
            # version must be the one this adapter was tested with, or on a Mac or Windows PC the
            # one its parts there were made for (upstream.other_systems).
            from harness.entries import install

            want = install.declared_version(self.manifest.install.toolchain)
            if want != self.manifest.upstream.tag and not (
                    want and want == self.manifest.made_for(install.platform_key())):
                return (f"{self.manifest.name} {self.manifest.upstream.tag} is the version "
                        f"its adapter was tested with, but {want or 'no version'} is pinned")
            return ""
        why = upstream.refusal(self.source_dir, self.manifest.upstream.commit)
        for name in () if why else self.manifest.nonfree_parts:
            # Each non-free part's own copy, at the entry's commit (manifest NonFreePart).
            why = upstream.refusal(self.part_dir(name), self.manifest.upstream.commit)
            if why:
                break
        return why

    # Returns: Where non-free part ``name`` of this entry (manifest nonfree_parts) keeps its
    #   pinned source: nonfree_upstream/<id>/<name> of the checkout, or with
    #   $HASKAP_UPSTREAM_ROOT set and that source not fetched there, its place under that root.
    def part_dir(self, name: str) -> Path:
        here = self.adapter_dir.parent.parent / manifest_mod.part_path(self.manifest, name)
        return _writable_source(here, self.manifest, manifest_mod.part_path(self.manifest, name))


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
    ids = _index(base).get("entries")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError(f"{path}: 'entries' must be a list of entry ids")
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: an entry is listed twice")
    return list(ids)


# adapters/index.yaml as last parsed, by (path, mtime, size): listed()/required()/replaced()
# are asked on every entry look-up, and the index changes only with a new Haskap (or a
# test's own checkout, whose edits are picked up by the mtime and size).
_INDEXED: dict[tuple[str, int, int], dict] = {}
_INDEXED_LOCK = threading.Lock()


def _index(base: Path | None) -> dict:
    path = root(base) / "adapters" / INDEX
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _INDEXED_LOCK:
        got = _INDEXED.get(key)
    if got is not None:
        return got
    data = native.yaml(path.read_text(encoding="utf-8")) or {}
    made = data if isinstance(data, dict) else {}
    with _INDEXED_LOCK:
        if len(_INDEXED) > 64:
            _INDEXED.clear()
        _INDEXED[key] = made
    return made


# Returns: The ids of the vendor programs adapters/index.yaml names for listed entries to need.
# Errors: ValueError for a list that is not of unique ids, or one that is listed as an entry.
def required(base: Path | None = None) -> list[str]:
    ids = _index(base).get("requirements") or []
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) \
            or len(ids) != len(set(ids)) or set(ids) & set(listed(base)):
        raise ValueError(f"{root(base) / 'adapters' / INDEX}: 'requirements' must be a list of "
                         "unique ids, none of them an entry's")
    return list(ids)


# Returns: {an entry's old id: the listed entry that replaced it}, from adapters/index.yaml.
# Errors: ValueError for one whose old id is still listed or whose replacement is not.
def replaced(base: Path | None = None) -> dict[str, str]:
    got = _index(base).get("replaced") or {}
    if not isinstance(got, dict):
        raise ValueError(f"{root(base) / 'adapters' / INDEX}: 'replaced' must map ids to ids")  # noqa: TRY004
    here = set(listed(base))
    bad = [o for o, n in got.items() if o in here or n not in here]
    if bad:
        raise ValueError(f"{root(base) / 'adapters' / INDEX}: 'replaced' names {bad}, listed "
                         "still or replaced by no listed entry")
    return {str(o): str(n) for o, n in got.items()}


# Returns: The id ``entry_id`` goes by now: its replacement's when it was replaced, else itself.
def current(entry_id: str, base: Path | None = None) -> str:
    got = _checkout_replaced() if base is None else replaced(base)
    return got.get(entry_id, entry_id)


@cache
def _checkout_replaced() -> dict[str, str]:
    return replaced()


# Returns: The ids ``entry_id`` went by before: those adapters/index.yaml says it replaced.
def formerly(entry_id: str) -> tuple[str, ...]:
    return tuple(o for o, n in _checkout_replaced().items() if n == entry_id)


# Returns: The entry a record of ``entry_id`` is of: the listed one, or for one that was replaced,
#   what it was then (its manifest, kept as a vendor program other entries need: Android SDK), so a
#   past run is credited to what ran, never to its replacement; None when neither is here.
def ran(entry_id: str) -> Entry | None:
    if entry_id in _checkout_replaced():
        return requirement(entry_id)
    return get(entry_id)


# Returns: ``steps`` (a plan's steps, or a workflow's nodes: dicts) with each that names an entry
#   that was replaced (itself, or as the second agent that tries it: its "race") naming its
#   replacement, and the old id as its "was_entry" when ``note`` (a plan's steps, whose card says so);
#   the same list when none does.
def renamed(steps, note: bool = False):
    old = _checkout_replaced()

    def one(s):
        if not isinstance(s, dict):
            return s
        r = s.get("race")
        if isinstance(r, dict) and r.get("entry") in old:
            s = {**s, "race": {**r, "entry": old[r["entry"]]}}
        if s.get("entry") in old:
            s = {**s, "entry": old[s["entry"]], **({"was_entry": s["entry"]} if note else {})}
        return s

    if not isinstance(steps, list):
        return steps
    out = [one(s) for s in steps]
    return steps if all(a is b for a, b in zip(out, steps, strict=True)) else out


# Returns: Workflow document ``doc`` (haskap-host/1) with ``renamed`` nodes; as it is otherwise.
def renamed_workflow(doc):
    if not isinstance(doc, dict):
        return doc
    nodes = renamed(doc.get("nodes"))
    return doc if nodes is doc.get("nodes") else {**doc, "nodes": nodes}


# Returns: The vendor program ``entry_id`` (adapters/index.yaml requirements), or None.
# Errors: ValueError when it does not load.
def requirement(entry_id: str, base: Path | None = None) -> Entry | None:
    if base is None:
        return dict(_checkout_requirements()).get(entry_id)
    return load_one(entry_id, base) if entry_id in required(base) else None


@cache
def _checkout_requirements() -> tuple[tuple[str, Entry], ...]:
    return tuple((i, load_one(i)) for i in required())


# Returns: The vendor programs ``entry``'s manifest needs (pack.requires), in its order.
# Errors: ValueError for one adapters/index.yaml does not name.
def requirements_of(entry: Entry, base: Path | None = None) -> tuple[Entry, ...]:
    pack = entry.manifest.pack
    out = []
    for i in (pack.requires if pack is not None else ()):
        e = requirement(i, base)
        if e is None:
            raise ValueError(f"{entry.id} needs {i!r}, which adapters/{INDEX} does not name "
                             "among its requirements")
        out.append(e)
    return tuple(out)


# Returns: Where the manifest of ``entry_id`` is under ``r``.
def _manifest_path(r: Path, entry_id: str) -> Path:
    return r / "adapters" / f"{entry_id.replace('-', '_')}_adapter" / "manifest.yaml"


# Returns: The entry ``entry_id`` from the folders under ``base`` (listed or not: an unlisted
#   adapter is loaded only by asking for it here, never by entries() or get()).
# Errors: ValueError when its manifest is missing or refused, names another id, is listed
#   with no catalog shelf, or its upstream folder does not record the pinned commit.
def load_one(entry_id: str, base: Path | None = None) -> Entry:
    # Kept by the manifest's and index's (mtime, size) and rechecked against its upstream
    # records' (below): loading re-parses and re-validates the manifest and re-reads the
    # records, and one catalog answer asks for the same entries again and again (a card's
    # hosts, needs and requirements). A changed manifest, index or record loads afresh.
    # (And afresh once what is used from another device is offered: manifest.near.)
    from harness.runtime import remote_access

    r = root(base)
    manifest_path = _manifest_path(r, entry_id)
    key = (entry_id, str(r), _sig(manifest_path), _sig(r / "adapters" / INDEX),
           os.environ.get(upstream.UPSTREAM_ROOT_ENV) or "", remote_access.offered())
    with _LOADED_LOCK:
        kept = _LOADED.get(key)
    if kept is not None and all(_sig(Path(p)) == s for p, s in kept[1]):
        return kept[0]
    made = _load_one(entry_id, base)
    records = []
    if made.source_dir is not None:
        records.append(made.source_dir / upstream.RECORD)
        records += [r / manifest_mod.part_path(made.manifest, name) / upstream.RECORD
                    for name in made.manifest.nonfree_parts]
    with _LOADED_LOCK:
        if len(_LOADED) > 512:
            _LOADED.clear()
        _LOADED[key] = (made, tuple((str(p), _sig(p)) for p in records))
    return made


# Loaded entries by load_one's key, each with its upstream records' signatures.
_LOADED: dict[tuple, tuple[Entry, tuple[tuple[str, tuple[int, int] | None], ...]]] = {}
_LOADED_LOCK = threading.Lock()


# Returns: (mtime, size) of ``path``, or None when it cannot be stat'ed.
def _sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _load_one(entry_id: str, base: Path | None = None) -> Entry:
    r = root(base)
    path = _manifest_path(r, entry_id)
    adapter_dir = path.parent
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
    for name in m.nonfree_parts:
        # Each non-free part's record, at the entry's own commit.
        part = r / manifest_mod.part_path(m, name)
        try:
            got = upstream.read_record(part)
        except ValueError as exc:
            raise ValueError(f"entry {entry_id!r}: {exc}") from exc
        if got["commit"] != m.upstream.commit or got.get("licence") != m.nonfree_parts[name].licence:
            raise ValueError(f"entry {entry_id!r}: its part {name}'s record ({part}) is not at its "
                             "commit under the part's licence")
    return Entry(manifest=m, adapter_dir=adapter_dir, source_dir=_writable_source(source_dir, m))


# Returns: Every listed entry by id, from the checkout (cached; an entry the person upgraded on
#   this computer at its own pin: harness.entries.local_pins) or from ``base`` (as shipped).
# Errors: ValueError naming the first entry that does not load.
def entries(base: Path | None = None) -> dict[str, Entry]:
    if base is not None:
        return {i: load_one(i, base) for i in listed(base)}
    # With an entry upgraded on this computer by the person (harness.entries.local_pins:
    # gstack's gstack-upgrade), its own pin in place of the shipped one. The whole mapping
    # is kept until a local pin's record changes: one catalog answer asks for it thousands
    # of times (each card's hosts, needs, sizes and accounts look entries up), and
    # rebuilding it re-applied every pin to every entry each time. A copy is returned, so
    # a caller may do what it likes with its own.
    global _APPLIED
    from harness.entries import local_pins

    key = _pins_signature(local_pins)
    with _APPLIED_LOCK:
        if _APPLIED is not None and _APPLIED[0] == key:
            return dict(_APPLIED[1])
    made = {i: local_pins.applied(e) for i, e in _checkout_entries()}
    with _APPLIED_LOCK:
        _APPLIED = (key, made)
    return dict(made)


# entries() as last built, with the local-pin signature it was built under.
_APPLIED: tuple[tuple, dict[str, Entry]] | None = None
_APPLIED_LOCK = threading.Lock()


# Returns: What entries() is kept under: whether local pins are switched off, and each
#   upgradable entry's pin record's (mtime, size) (None when it has none or its folder
#   cannot be read, as applied() then keeps the shipped pin).
def _pins_signature(local_pins) -> tuple:
    out: list = [bool(os.environ.get(local_pins.OFF_ENV)),
                 tuple((i, id(e)) for i, e in local_pins._TRYING.items())]
    for i, e in _checkout_entries():
        if local_pins.upgradable(e):
            try:
                out.append((i, _sig(local_pins.record_path(i))))
            except Exception:  # noqa: BLE001 - no data folder here: the shipped pin
                out.append((i, None))
    return tuple(out)


@cache
def _checkout_entries() -> tuple[tuple[str, Entry], ...]:
    ids = listed()
    manifest_mod.read_ahead([_manifest_path(root(), i) for i in ids])
    return tuple((i, _checkout_one(i)) for i in ids)


# Returns: The listed entry ``entry_id`` of the checkout, or None when it is not listed. Each is
#   loaded once, when it is first asked for: a run needs one or two of them, and loading all of
#   them took it two seconds and 20 MB.
# Errors: ValueError when it does not load.
@cache
def _checkout_one(entry_id: str) -> Entry | None:
    return load_one(entry_id) if entry_id in _checkout_listed() else None


# Returns: The listed entries whose manifest gives field ``fields[0]``, or another of them, anywhere ("service:"),
#   as entries() has them. Only those are loaded, for what looks for the few that have it.
# Errors: ValueError when one of them does not load.
def naming(*fields: str) -> dict[str, Entry]:
    found = ((i, get(i)) for i in _checkout_naming(fields))
    return {i: e for i, e in found if e is not None}


@cache
def _checkout_naming(fields: tuple[str, ...]) -> tuple[str, ...]:
    names = [f"{f}:".encode() for f in fields]

    def is_one(entry_id: str) -> bool:
        try:
            text = _manifest_path(root(), entry_id).read_bytes()
        except OSError:
            return True                            # (Loading it says what is wrong.)
        return any(n in text for n in names)

    return tuple(i for i in listed() if is_one(i))


@cache
def _checkout_listed() -> frozenset[str]:
    return frozenset(listed())


# Returns: The entry ``entry_id`` (or the one that replaced it), or None when it is not listed.
#   Only that entry is loaded and has its local pin applied: asking for one entry used to
#   rebuild the whole catalog (entries()), thousands of times a catalog answer. An id that starts
#   with "custom-" is one of the person's custom entries (harness.custom_entries), as they
#   approved it; none is ever in entries() or listed().
def get(entry_id: str, base: Path | None = None) -> Entry | None:
    if str(entry_id).startswith("custom-"):
        from harness.custom_entries import registry as custom

        return custom.get(entry_id)
    if base is None:
        from harness.entries import local_pins

        e = _checkout_one(entry_id) or _checkout_one(current(entry_id))
        return local_pins.applied(e) if e is not None else None
    ids = listed(base)
    target = entry_id if entry_id in ids else current(entry_id, base)
    return load_one(target, base) if target in ids else None


# Where an entry's pinned source is fetched when the folder holding adapters/ may not be
# written (the Mac app's signed bundle, whose seal any added file breaks): $HASKAP_UPSTREAM_ROOT,
# set by the app's launcher to a folder in its data. The bundle keeps the record alone; the
# record is copied there and the source fetched beside it, accepted by the same tree hash.
# Defined in harness.entries.upstream (which has no third-party imports) and re-exported here,
# so bootstrap-stage code can read it before the environment has PyYAML.
UPSTREAM_ROOT_ENV = upstream.UPSTREAM_ROOT_ENV


# Returns: ``source_dir`` itself, or with $HASKAP_UPSTREAM_ROOT set and the source not in
#   ``source_dir``, its place under that root (made, holding a copy of the record): ``rel``
#   under it, the manifest's source.path by default.
# Errors: OSError when the folder or the record copy cannot be written.
def _writable_source(source_dir: Path, m, rel: str = "") -> Path:
    import os
    import shutil

    alt_root = os.environ.get(UPSTREAM_ROOT_ENV)
    if not alt_root or not upstream.missing_source(source_dir):
        return source_dir
    alt = Path(alt_root) / (rel or m.source.path)
    record = source_dir / upstream.RECORD
    mine = alt / upstream.RECORD
    if not mine.is_file() or mine.read_bytes() != record.read_bytes():
        # A changed pin: the old fetched copy is another commit's; it is replaced.
        if alt.exists():
            file_lock.rmtree(alt)
        alt.mkdir(parents=True)
        shutil.copyfile(record, mine)
    return alt


# Returns: ``path`` relative to the checkout (``base`` when given), as forward-slashed text: a
#   place in a source fetched under $HASKAP_UPSTREAM_ROOT (_writable_source) named where it
#   stands in the checkout, as that root holds each source at the checkout's own path.
# Errors: ValueError for a path in neither.
def checkout_path(path: Path, base: Path | None = None) -> str:
    import os

    path = Path(path)
    try:
        return path.relative_to(root(base)).as_posix()
    except ValueError:
        alt_root = os.environ.get(UPSTREAM_ROOT_ENV)
        if not alt_root:
            raise
        return path.relative_to(alt_root).as_posix()
