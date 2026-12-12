# harness/entries/entry_cache.py
# Purpose: The model cache a catalog entry keeps between its runs (manifest cache): files its
#   run downloads itself that Haskap cannot pin by sha256 beforehand (DeepSpot-M's gated
#   weights, whose hash Hugging Face shows only to an approved account, and which may never be
#   mirrored), so they are downloaded once, not on every run. One folder per entry, beside its
#   installations (toolchains/entries/<id>/cache/), never shared with another entry, removed
#   with them by Uninstall (harness.entries.install.uninstall) and cleared from its Setup.
#   The broker (harness.entries.broker) holds it for one launch at a time (Session): before the
#   jail starts, everything that is not a file of the manifest's pinned revisions is removed,
#   and every file is checked against the sha256 Haskap recorded after it was first downloaded
#   (a file that changed, or that Haskap never recorded, is deleted, so the run downloads it
#   again); the folder is then bound read-write at INSIDE, the only writable place it adds, with
#   the cache's own variables pointed at it; after the jail exits, what is not of the pinned
#   revisions is removed again, a file changed during the run is deleted, and each new file's
#   sha256 is recorded. What it found and did is said in the run's record (words).
# Used by: harness.entries.broker (Session, keeper, env), harness.entries.run (words, for the
#   run's record), harness.entries.setup and harness.ui.entry_setup_routes (view, clear, on the
#   entry's Setup), tests/entries/test_entry_cache.py.
#
# Nothing here follows a link: what a run left in the folder is read with lstat, a snapshot's
# link is kept only when it leads, by its own text, to a blob of the same repository's folder,
# a file is read only when it is a regular file with one link (never a FIFO, a device, or a file
# hard-linked from elsewhere), and removing a link removes the link alone. The record is kept
# beside the folder the jail sees, where the run cannot write it.
# The first download is trusted as the entry's own download always was (Haskap cannot check it
# against a published hash: there is none it can read); every later run checks it against what
# was recorded then.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import time
from pathlib import Path

from harness.entries.refusals import EntryRefused
from harness.runtime import file_lock

# The folder beside an entry's installations, the folder in it the jail sees, the record of
# what Haskap computed, and the lock one launch holds.
FOLDER = "cache"
FILES = "files"
RECORD = "record.json"
LOCK = ".lock"
# Where the cache is bound in the jail, the same for every entry.
INSIDE = "/run/haskap-cache"
# Each kind's settings in the run (manifest CACHE_HOLDS, CACHE_ENV): the Hugging Face Hub's
# cache folder. HF_HOME (where a token would be stored) is left as it is, never in the cache.
ENV = {"huggingface-hub": {"HF_HUB_CACHE": INSIDE, "HUGGINGFACE_HUB_CACHE": INSIDE}}
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_CHUNK = 1 << 20
# How deep a snapshot's folders may go.
_DEPTH = 32
# What the Hugging Face Hub client writes at the top of its cache on every download.
_HOUSEKEEPING = frozenset({".locks", "CACHEDIR.TAG"})


# (Kept as its saying: str() its English, the Setup page shows it in the person's language.)
class Busy(EntryRefused):
    pass


# Returns: Entry ``entry_id``'s cache folder (not made): toolchains/entries/<id>/cache.
def folder(entry_id: str) -> Path:
    if not _ID.match(entry_id or ""):
        raise ValueError(f"not an entry id: {entry_id!r}")
    from harness.runtime import toolchains

    return toolchains.install_root() / "entries" / entry_id / FOLDER


# Returns: The folder of entry ``entry_id``'s cache its jail sees (not made).
def files_dir(entry_id: str) -> Path:
    return folder(entry_id) / FILES


# Returns: The entry whose cache a launch of ``entry`` uses: its skill pack ``pack`` when the
#   pack keeps one (its host's jail is given the pack's), else ``entry`` when it keeps one, else
#   None.
def keeper(entry, pack=None):
    if pack is not None and getattr(pack.manifest, "cache", None) is not None:
        return pack
    if getattr(entry.manifest, "cache", None) is not None:
        return entry
    return None


# Returns: The settings the run of an entry keeping ``cache`` (manifest Cache) is given.
def env(cache) -> dict[str, str]:
    return dict(ENV[cache.holds])


# Returns: Repository ``r``'s folder name in the Hugging Face Hub cache ("models--org--name").
def _repo_folder(r) -> str:
    return f"{r.kind}s--{r.repo.replace('/', '--')}"


# Returns: The record key of file ``rel`` of revision ``r``.
def _key(r, rel: str) -> str:
    return f"{r.kind}:{r.repo}@{r.revision}/{rel}"


# Returns: How a person reads the record key ``key`` ("ratschlab/DeepSpotM/model.safetensors").
def shown(key: str) -> str:
    repo, _, rest = key.split(":", 1)[-1].partition("@")
    return f"{repo}/{rest.partition('/')[2]}"


# Returns: What identifies the file behind ``st`` as it is now: its inode, size, modification and
#   change times (the change time cannot be set back by a program, so any write changes it).
def _signature(st: os.stat_result) -> list[int]:
    return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


# Returns: (the sha256 of regular file ``path``, its stat), read without following a link.
# Errors: OSError when it is not a regular file with one link, or cannot be read.
def _sha256(path: Path) -> tuple[str, os.stat_result]:
    fd = os.open(path, os.O_RDONLY | file_lock.NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(f"{path} is not a file of the cache's own")
        h = hashlib.sha256()
        while chunk := os.read(fd, _CHUNK):
            h.update(chunk)
        return h.hexdigest(), st
    finally:
        os.close(fd)


# Removes ``path`` (a link or file alone; a folder with everything in it, made writable first
# where a run took its permissions away). Links are removed, never followed.
def _remove(path: Path) -> None:
    try:
        st = path.lstat()
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        with contextlib.suppress(OSError):
            path.unlink()
        return

    def again(func, p, _exc):
        for d in {os.path.dirname(p), p}:
            if os.path.isdir(d) and not os.path.islink(d):
                with contextlib.suppress(OSError):
                    os.chmod(d, stat.S_IMODE(os.lstat(d).st_mode) | stat.S_IRWXU)
        with contextlib.suppress(OSError):
            func(p)

    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IMODE(st.st_mode) | stat.S_IRWXU)
    shutil.rmtree(path, onexc=again)


# Returns: The entries of folder ``d`` (never following a link), or [] when it cannot be read
#   (made readable first where a run took its permissions away).
def _entries(d: Path) -> list[os.DirEntry]:
    with contextlib.suppress(OSError):
        os.chmod(d, stat.S_IMODE(os.lstat(d).st_mode) | stat.S_IRWXU)
    try:
        with os.scandir(d) as it:
            return list(it)
    except OSError:
        return []


def _is_dir(p: Path) -> bool:
    try:
        return stat.S_ISDIR(p.lstat().st_mode)
    except OSError:
        return False


# Removes from cache folder ``files`` everything that is not a file of ``revisions`` (manifest
#   CacheRevision) as the Hugging Face Hub keeps it: models--<org>--<name>/snapshots/<revision>/
#   holding links to blobs/<name> of the same folder (or the files themselves). Other
#   repositories, other revisions, refs, locks, partial downloads, blobs no kept link leads to,
#   links leading anywhere else, and anything that is not a folder, a link or a regular file
#   with one link are removed.
# Returns: ({record key: (the snapshot's path, the blob's path)} of what is kept, how many
#   things were removed).
def _prune(files: Path, revisions) -> tuple[dict[str, tuple[Path, Path]], int]:
    wanted = {_repo_folder(r): r for r in revisions}
    kept: dict[str, tuple[Path, Path]] = {}
    removed = 0
    for e in _entries(files):
        p = Path(e.path)
        r = wanted.get(e.name)
        if r is None or not _is_dir(p):
            _remove(p)
            # The Hub client's own lock files and cache tag, made anew on every download, are
            # removed too but not counted as something the run left.
            removed += e.name not in _HOUSEKEEPING
            continue
        blobs = p / "blobs"
        for part in _entries(p):
            if part.name in ("snapshots", "blobs") and _is_dir(Path(part.path)):
                continue
            _remove(Path(part.path))
            removed += 1
        snaps = p / "snapshots"
        for s in _entries(snaps) if _is_dir(snaps) else []:
            if s.name != r.revision or not _is_dir(Path(s.path)):
                _remove(Path(s.path))
                removed += 1
                continue
            removed += _walk(Path(s.path), Path(s.path), blobs, r, kept, 0)
        used = {b for _s, b in kept.values()}
        for b in _entries(blobs) if _is_dir(blobs) else []:
            if Path(b.path) not in used:
                _remove(Path(b.path))
                removed += 1
    return kept, removed


# Keeps each file of snapshot folder ``top`` under ``d`` (a link to a blob in ``blobs`` by its
#   own text, or a regular file with one link) in ``kept``; removes everything else.
# Returns: How many things were removed.
def _walk(d: Path, top: Path, blobs: Path, r, kept: dict, depth: int) -> int:
    removed = 0
    for e in _entries(d):
        p = Path(e.path)
        try:
            st = p.lstat()
        except OSError:
            continue
        rel = p.relative_to(top).as_posix()
        if stat.S_ISDIR(st.st_mode) and depth < _DEPTH:
            removed += _walk(p, top, blobs, r, kept, depth + 1)
            continue
        if stat.S_ISLNK(st.st_mode):
            blob = _blob_of(p, blobs)
            if blob is not None:
                kept[_key(r, rel)] = (p, blob)
                continue
        elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            kept[_key(r, rel)] = (p, p)
            continue
        _remove(p)
        removed += 1
    return removed


# Returns: The blob link ``link`` leads to by its own text (relative, ending in a file directly
#   in ``blobs`` that is a regular file with one link), or None.
def _blob_of(link: Path, blobs: Path) -> Path | None:
    try:
        target = os.readlink(link)
    except OSError:
        return None
    if os.path.isabs(target):
        return None
    lands = Path(os.path.normpath(os.path.join(os.path.dirname(link), target)))
    if lands.parent != blobs or lands.name in ("", ".", ".."):
        return None
    try:
        st = lands.lstat()
    except OSError:
        return None
    return lands if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 else None


# Returns: The record of entry folder ``where`` ({"files": {key: {"sha256", "size",
#   "recorded_at", "stat"}}}); an empty one when there is none or it cannot be read.
def _load(where: Path) -> dict:
    try:
        got = json.loads((where / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"files": {}}
    files = got.get("files") if isinstance(got, dict) else None
    return {"files": {str(k): v for k, v in files.items() if isinstance(v, dict)}
            if isinstance(files, dict) else {}}


def _save(where: Path, holds: str, files: dict) -> None:
    tmp = where / f".{RECORD}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"holds": holds, "files": files}, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    file_lock.replace(tmp, where / RECORD)


# Returns: The space the files of cache folder ``files`` take.
def _bytes(files: Path) -> int:
    from harness.entries import sizes

    return sizes.usage([files]) if _is_dir(files) else 0


# Makes entry folder ``where`` and its cache folder, each private (0700); a cache folder that
# is not a folder (a link) is replaced by an empty one.
def _make(where: Path) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    os.chmod(where, 0o700)
    files = where / FILES
    if files.is_symlink() or (files.exists() and not _is_dir(files)):
        _remove(files)
    files.mkdir(exist_ok=True)
    os.chmod(files, 0o700)
    return files


# Returns: The descriptor holding entry folder ``where``'s lock, taken without waiting.
# Errors: Busy when another launch holds it.
def _lock(where: Path) -> int:
    from harness.runtime import file_lock

    fd = os.open(where / LOCK, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Busy("another run of it is using its model cache") from None
    return fd


# One launch's hold on an entry's cache (the broker's: begin before its jail starts, finish
# after it exits). Only one launch of the entry holds it at a time.
class Session:

    def __init__(self, entry) -> None:
        self.entry = entry
        self.cache = entry.manifest.cache
        self.where = folder(entry.id)
        self.files = self.where / FILES
        self._fd: int | None = None
        self._record: dict = {}

    # Takes the cache for this launch: removes what is not of its pinned revisions, checks
    #   every file against the sha256 recorded for it, and deletes one that changed or was never
    #   recorded.
    # Returns: What it found ({"phase": "checked", "what", "checked", "unchanged", "replaced",
    #   "unrecorded", "missing", "removed", "bytes"}).
    # Errors: Busy when another launch of it holds the cache (nothing is changed then).
    def begin(self) -> dict:
        self.where.mkdir(parents=True, exist_ok=True)
        self._fd = _lock(self.where)
        try:
            return self._begin()
        except BaseException:
            self.release()
            raise

    def _begin(self) -> dict:
        _make(self.where)
        pinned = {_key(r, "") for r in self.cache.revisions}
        recorded = {k: v for k, v in _load(self.where)["files"].items()
                    if any(k.startswith(p) for p in pinned)}
        kept, removed = _prune(self.files, self.cache.revisions)
        missing = sorted(shown(k) for k in recorded if k not in kept)
        replaced, unrecorded = [], []
        hashed: dict[Path, tuple[str, os.stat_result] | None] = {}
        bad: set[Path] = set()
        for key, (_snap, blob) in sorted(kept.items()):
            rec = recorded.get(key)
            if blob not in hashed:
                try:
                    hashed[blob] = _sha256(blob)
                except OSError:
                    hashed[blob] = None
            got = hashed[blob]
            if rec is not None and got is not None and got[0] == rec.get("sha256"):
                rec["stat"] = _signature(got[1])
                continue
            # Changed since it was recorded, or never recorded by Haskap: deleted, so the run
            # downloads it again.
            (replaced if rec is not None else unrecorded).append(shown(key))
            bad.add(blob)
        # A blob deleted takes every file of the snapshot that leads to it (each downloaded
        # again: one that matched its record is missing now).
        for key, (snap, blob) in kept.items():
            if blob in bad:
                if key in recorded and shown(key) not in replaced:
                    missing.append(shown(key))
                recorded.pop(key, None)
                _remove(snap)
                if blob != snap:
                    _remove(blob)
        unchanged = sum(1 for k in kept if k in recorded)
        recorded = {k: v for k, v in recorded.items() if k in kept}
        missing.sort()
        _save(self.where, self.cache.holds, recorded)
        self._record = recorded
        return {"phase": "checked", "what": self.cache.what, "checked": len(kept),
                "unchanged": unchanged, "replaced": replaced, "unrecorded": unrecorded,
                "missing": missing, "removed": removed, "bytes": _bytes(self.files)}

    # Ends this launch's hold (once; later calls answer None): removes what is not of its
    #   pinned revisions, deletes a file that changed during the run, records each new file's
    #   sha256, then lets the cache go.
    # Returns: What it did ({"phase": "recorded", "what", "recorded": [{"file", "sha256",
    #   "size"}], "changed", "removed", "files", "bytes"}), or None when it held nothing.
    def finish(self) -> dict | None:
        if self._fd is None:
            return None
        try:
            return self._finish()
        finally:
            self.release()

    def _finish(self) -> dict:
        if not _is_dir(self.files):
            _make(self.where)
        kept, removed = _prune(self.files, self.cache.revisions)
        recorded = {k: v for k, v in self._record.items() if k in kept}
        new, changed = [], []
        now = time.time()
        hashed: dict[Path, tuple[str, os.stat_result] | None] = {}
        bad: set[Path] = set()
        for key, (_snap, blob) in sorted(kept.items()):
            rec = recorded.get(key)
            try:
                st = blob.lstat()
            except OSError:
                bad.add(blob)
                continue
            if rec is not None and rec.get("stat") == _signature(st):
                continue
            if blob not in hashed:
                try:
                    hashed[blob] = _sha256(blob)
                except OSError:
                    hashed[blob] = None
            got = hashed[blob]
            if rec is not None and got is not None and got[0] == rec.get("sha256"):
                rec["stat"] = _signature(got[1])
                continue
            if rec is not None or got is None:
                # Changed during the run: it no longer matches what was recorded.
                changed.append(shown(key))
                bad.add(blob)
                continue
            sha, st = got
            recorded[key] = {"sha256": sha, "size": st.st_size, "recorded_at": now,
                             "stat": _signature(st)}
            new.append({"file": shown(key), "sha256": sha, "size": st.st_size})
        # A blob deleted takes every file of the snapshot that leads to it.
        for key, (snap, blob) in kept.items():
            if blob in bad:
                if key in recorded and shown(key) not in changed:
                    changed.append(shown(key))
                recorded.pop(key, None)
                new = [n for n in new if n["file"] != shown(key)]
                _remove(snap)
                if blob != snap:
                    _remove(blob)
        _save(self.where, self.cache.holds, recorded)
        return {"phase": "recorded", "what": self.cache.what, "recorded": new,
                "changed": changed, "removed": removed, "files": len(recorded),
                "bytes": _bytes(self.files)}

    # Lets the cache go without recording anything (a launch refused before its jail started).
    def release(self) -> None:
        if self._fd is not None:
            with contextlib.suppress(OSError):
                os.close(self._fd)
            self._fd = None


# Returns: How a person reads a size ("5.0 GB").
def _size(n: int) -> str:
    from harness.entries import sizes

    return sizes.amount(int(n)) if n >= 1_000_000 else "under 1 MB"


# Returns: ``names`` as a person reads them ("a, b and c").
def _list(names: list[str]) -> str:
    names = [n.rsplit("/", 1)[-1] for n in names]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# Returns: What ``report`` (a Session's begin or finish, or {"phase": "busy" | "machine",
#   "what"}) says, in words, for the run's record.
def words(report: dict) -> str:
    what = str(report.get("what") or "its files")
    phase = report.get("phase")
    if phase == "busy":
        return (f"Another run of it is using its model cache ({what}), so this run does not "
                "use it and downloads its own copy.")
    if phase == "machine":
        return (f"Its model cache ({what}) is kept on this computer, so this run on a machine "
                "downloads its own copy there.")
    if phase == "unavailable":
        return f"Its model cache ({what}): {report.get('why') or 'it could not be used'}."
    out: list[str] = []
    if phase == "checked":
        if not report.get("checked") and not report.get("missing"):
            out.append(f"Its model cache ({what}) is empty: this run downloads them, and Haskap "
                       "keeps them for later runs.")
        elif report.get("unchanged"):
            n = int(report["unchanged"])
            out.append(f"Its model cache ({what}): {n} file{'s' if n != 1 else ''} checked "
                       "against the sha256 Haskap recorded, unchanged "
                       f"({_size(report.get('bytes') or 0)}), used by this run.")
        if report.get("replaced"):
            out.append(f"{_list(report['replaced'])} changed since Haskap recorded "
                       f"{'it' if len(report['replaced']) == 1 else 'them'}: deleted, so this "
                       "run downloads "
                       f"{'it' if len(report['replaced']) == 1 else 'them'} again.")
        if report.get("unrecorded"):
            out.append(f"{_list(report['unrecorded'])} in its cache "
                       f"{'was' if len(report['unrecorded']) == 1 else 'were'} not recorded by "
                       "Haskap: deleted, so this run downloads "
                       f"{'it' if len(report['unrecorded']) == 1 else 'them'} again.")
        gone = list(report.get("missing") or [])
        if gone:
            out.append(f"{_list(gone)} {'was' if len(gone) == 1 else 'were'} missing from its "
                       "cache; this run downloads "
                       f"{'it' if len(gone) == 1 else 'them'} again.")
    elif phase == "recorded":
        new = report.get("recorded") or []
        if new:
            out.append(f"Haskap recorded the sha256 of {len(new)} file"
                       f"{'s' if len(new) != 1 else ''} it downloaded into its model cache "
                       f"({_list([n['file'] for n in new])}, "
                       f"{_size(sum(int(n['size']) for n in new))}), checked before each "
                       "later run.")
        if report.get("changed"):
            out.append(f"{_list(report['changed'])} changed during the run and no longer "
                       "matched what Haskap recorded: deleted, so the next run downloads "
                       f"{'it' if len(report['changed']) == 1 else 'them'} again.")
        if not out:
            out.append(f"Its model cache ({what}) was kept as it was "
                       f"({_size(report.get('bytes') or 0)}).")
    if report.get("removed"):
        n = int(report["removed"])
        out.append(f"{n} thing{'s' if n != 1 else ''} outside its pinned revisions "
                   f"{'were' if n != 1 else 'was'} removed from its cache.")
    return " ".join(out)


# Returns: What entry ``entry``'s cache holds, for its Setup ({"what", "bytes", "size_words"
#   ("about 5.4 GB", "" when empty), "files" (recorded), "recorded_at", "revisions": [{"repo",
#   "revision"}], "in_use"}); None for an entry that keeps none. Never a path.
def view(entry) -> dict | None:
    c = getattr(entry.manifest, "cache", None)
    if c is None:
        return None
    from harness.entries import sizes

    where = folder(entry.id)
    rec = _load(where)["files"]
    held = _bytes(where / FILES)
    return {"what": c.what, "bytes": held, "size_words": sizes.words(held) if held else "",
            "files": len(rec),
            "recorded_at": max((float(v.get("recorded_at") or 0) for v in rec.values()),
                               default=0.0),
            "revisions": [{"repo": r.repo, "revision": r.revision} for r in c.revisions],
            "in_use": in_use(entry.id)}


# Returns: Whether a launch of entry ``entry_id`` holds its cache now.
def in_use(entry_id: str) -> bool:
    where = folder(entry_id)
    if not (where / LOCK).is_file():
        return False
    try:
        fd = _lock(where)
    except (Busy, OSError):
        return True
    os.close(fd)
    return False


# Clears entry ``entry``'s cache (Clear on its Setup): everything in it and its record, so its
# next run downloads its files again.
# Returns: The space freed.
# Errors: Busy when a run of it is using the cache now; ValueError for an entry with none.
def clear(entry) -> int:
    if getattr(entry.manifest, "cache", None) is None:
        raise EntryRefused("{name} keeps no model cache", name=entry.manifest.name)
    where = folder(entry.id)
    if not where.is_dir():
        return 0
    try:
        fd = _lock(where)
    except Busy:
        raise Busy("a run of it is using its model cache now: clear it once that run "
                   "ends") from None
    try:
        freed = _bytes(where / FILES)
        _remove(where / FILES)
        with contextlib.suppress(OSError):
            (where / RECORD).unlink()
        _make(where)
        return freed
    finally:
        os.close(fd)
