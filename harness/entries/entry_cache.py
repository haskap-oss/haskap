# harness/entries/entry_cache.py
# Purpose: The model cache a catalog entry keeps between its runs (manifest cache): files its
#   run downloads itself that Haskap can neither install nor pin by sha256 beforehand (DeepSpot-M's gated
#   weights, whose sha256 Hugging Face shows only to an approved account, and which may never be
#   mirrored), so they are downloaded once, not on every run. One folder per entry, beside its
#   installations (toolchains/entries/<id>/cache/), never shared with another entry, removed
#   with them by Uninstall (harness.entries.install.uninstall) and cleared from its Setup.
#   The broker (harness.entries.broker) holds it for one launch at a time (Session): before the
#   jail starts, everything that is not a file of the manifest's pinned revisions is removed,
#   and every file is checked against the sha256 Haskap recorded after it was first downloaded
#   (a file that changed, or that Haskap never recorded, is deleted, so the run downloads it
#   again), and given the one time and permissions all have, no extended attribute, and a place on the disk of
#   Haskap's choosing: each file is copied once (after the run that wrote it, else before the next:
#   _copies_later), each folder made anew, so nothing there says anything of an earlier run but what the files
#   hold, which of the pinned files are there (one bit a file), and on a full disk, until there is room, how what an
#   earlier run wrote lies on it; the folder is then bound read-write at INSIDE, the only writable place it adds, with
#   the cache's own variables pointed at it; after the jail exits, what is not of the pinned
#   revisions is removed again, a file changed during the run is deleted, and so is a new one that is not
#   the file git has for the revision (listed: its adapter's cache_files.yaml); each other new file's
#   sha256 is recorded. What it found and did is said in the run's record (words).
#   One that also keeps its other downloads (cache keep_other_downloads: Scientific Skills,
#   whose other skills download models and datasets from the Hub as they work) keeps them as a
#   person's own Hugging Face cache keeps them between sessions, in a folder of their own
#   beside the pinned files, one for each project (HUBS: a run can write anything there and nothing
#   can check it, so what a run on one project leaves is never given to a run on another); that
#   folder is bound at INSIDE and each pinned repository's
#   folder of the checked files over its place in it, so the pinned revisions are kept and
#   checked as above while every other repository the run's Hub client downloads stays for that
#   project's later runs; nothing of those can be checked against a record (none can be made), so only
#   the Hub's own layout is kept: no link leading out of its repository's folder, no partial
#   download, no hard link, FIFO or device.
# Used by: harness.entries.broker (Session, keeper, env), harness.entries.run (words, for the
#   run's record), harness.entries.setup and harness.ui.entry_setup_routes (view, clear, on the
#   entry's Setup), tests/entries/test_entry_cache.py.
#
# Nothing here follows a link: what a run left in the folder is read with lstat, a snapshot's
# link is kept only when it leads, by its own text, to a blob of the same repository's folder,
# a file is read only when it is a regular file with one link (never a FIFO, a device, or a file
# hard-linked from elsewhere), and removing a link removes the link alone. The record is kept
# beside the folder the jail sees, where the run cannot write it.
# A file is the pinned revision's when its git id is the listed one (_as_listed), whoever wrote it, the
# first time and also where an earlier version recorded it unchecked, and a blob is called what the Hub
# calls it. An entry with no such list would have its first download trusted: none of the catalog's is
# without.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from harness.entries import project_names
from harness.entries.refusals import EntryRefused
from harness.platform import native
from harness.runtime import file_lock
from harness.runtime.text_words import named

# What is in the folder is gone through, put in order and held against the record in Rust
# (harness/platform/shared/native/src/entries/entry_cache.rs).
_RULES = native.part("entry_cache")

# The list of an entry's pinned files, beside its manifest.
LISTED = "cache_files.yaml"
# The folder beside an entry's installations, the folder in it the jail sees, the record of
# what Haskap computed, and the lock one launch holds.
FOLDER = "cache"
FILES = "files"
# The folder of its other Hub downloads (cache keep_other_downloads), beside FILES: one folder in it
# for each project (harness.entries.project_names). Earlier versions kept every project's together
# in EARLIER, where no one can say which run wrote what: it is removed.
HUBS, EARLIER = "hubs", "hub"
_PROJECT = re.compile(r"[A-Za-z0-9_-]{1,64}")
# What all that is in FILES lies in for a moment, beside it, while Haskap makes that folder anew, and until the next start where it
# ended or the disk was full just then (entry_cache.rs, WHOLE).
_WHOLE = re.compile(r"haskap-whole-[0-9]+")
RECORD = "record.json"
LOCK = ".lock"
# Where the cache is bound in the jail, the same for every entry.
INSIDE = "/run/haskap-cache"
# What its record says of a file that is as Haskap copied it. The lock Haskap holds while it makes those copies between two
# runs; from how many bytes on it does so then, and says that a run waits for it: less is done in a moment.
COPIED, COPYING, LARGE = "copied", ".copying", 64 << 20
# Each kind's settings in the run (manifest CACHE_HOLDS, CACHE_ENV): the Hugging Face Hub's
# cache folder. HF_HOME (where a token would be stored) is left as it is, never in the cache.
ENV = {"huggingface-hub": {"HF_HUB_CACHE": INSIDE, "HUGGINGFACE_HUB_CACHE": INSIDE}}
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_CHUNK = 1 << 20
# How many seconds go by between two looks for whether the person stopped the run, while files are read.
_LOOKS = 0.1


# (Kept as its saying: str() its English, the Setup page shows it in the person's language.)
class Busy(EntryRefused):
    pass


# The person stopped the run while it waited for Haskap's copies.
class Stopped(Exception):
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


# Returns: The files of ``entry``'s pinned revisions, by their record keys, each as git has it ({"git", "size",
#   "lfs"}: its adapter's cache_files.yaml), or None for an entry with no such list.
# Errors: ValueError when the list leaves out one of its manifest's revisions; OSError.
def listed(entry) -> dict[str, dict] | None:
    try:
        text = (Path(entry.adapter_dir) / LISTED).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    said = {(r["repo"], r["revision"]): r["files"] for r in native.part("manifest").yaml(text)["revisions"]}
    out = {}
    for r in entry.manifest.cache.revisions:
        if (r.repo, r.revision) not in said:
            raise ValueError(f"{LISTED} does not list the files of {r.repo} at {r.revision}")
        out.update({_key(r, rel): one for rel, one in said[r.repo, r.revision].items()})
    return out


# Returns: Whether the file ``blob`` of sha256 ``sha`` and ``size`` is the one git has (``one``, of listed): its
#   git id is that one's, or for one in Git LFS the id of the pointer that names this sha256 and size.
# Errors: OSError when it cannot be read.
def _as_listed(one: dict | None, blob: Path, sha: str, size: int) -> bool:
    if one is None or one["size"] != size:
        return False
    if one.get("lfs"):
        data = f"version https://git-lfs.github.com/spec/v1\noid sha256:{sha}\nsize {size}\n".encode()
    else:
        data = blob.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            return False
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest() == one["git"]


# Returns: What identifies the file behind ``st`` as it is now: its inode, size, modification and
#   change times (the change time cannot be set back by a program, so any write changes it).
def _signature(st: os.stat_result) -> list[int]:
    return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


# Returns: (the sha256 of regular file ``path``, its stat), read without following a link.
# Errors: OSError when it is not a regular file with one link, or cannot be read.
def _sha256(path: Path, step: Callable[[], None] = lambda: None) -> tuple[str, os.stat_result]:
    fd = os.open(path, os.O_RDONLY | file_lock.NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(f"{path} is not a file of the cache's own")
        h = hashlib.sha256()
        while chunk := os.read(fd, _CHUNK):
            h.update(chunk)
            step()
        return h.hexdigest(), st
    finally:
        os.close(fd)


# Returns: Whether ``st`` (an lstat) is a folder of its own: not a link, nor on Windows a
#   junction or any other reparse point, which leads elsewhere as a link does (a run in its
#   jail may make a junction to any folder of this computer, needing no right to it) and which
#   lstat reports as a folder there.
def _own_dir(st: os.stat_result) -> bool:
    return stat.S_ISDIR(st.st_mode) and not getattr(st, "st_reparse_tag", 0)


def _is_dir(p: Path) -> bool:
    try:
        return _own_dir(p.lstat())
    except OSError:
        return False


def _save(where: Path, holds: str, files: dict) -> None:
    tmp = where / f".{RECORD}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"holds": holds, "files": files}, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    file_lock.replace(tmp, where / RECORD)


# Returns: The space the files of cache folder ``files`` take: 0 when it holds none, whatever its
#   empty folders take on this disk.
def _bytes(files: Path) -> int:
    from harness.entries import sizes

    if not _is_dir(files) or not any(names for _d, _dirs, names in os.walk(files)):
        return 0
    return sizes.usage([files])


# Returns: The folders in ``where`` that hold its checked files: FILES, and what of it a start left beside it (_WHOLE).
def _checked(where: Path) -> list[Path]:
    try:
        left = [p for p in where.iterdir() if _WHOLE.fullmatch(p.name) and _is_dir(p)]
    except OSError:
        left = []
    return [where / FILES, *left]


# Makes entry folder ``where`` and its cache folder, each private (0700); a cache folder that
# is not a folder (a link) is replaced by an empty one.
def _make(where: Path) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    os.chmod(where, 0o700)
    files = where / FILES
    if files.is_symlink() or (files.exists() and not _is_dir(files)):
        _RULES.remove(files)
    files.mkdir(exist_ok=True)
    os.chmod(files, 0o700)
    return files


# Returns: The descriptor holding entry folder ``where``'s lock (``name``), taken without waiting.
# Errors: Busy when another launch holds it.
def _lock(where: Path, name: str = LOCK) -> int:
    from harness.runtime import file_lock

    fd = os.open(where / name, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Busy("another run of it is using its model cache") from None
    return fd


# Returns: Whether Haskap makes its copies there now (_copies_later).
def _copying(where: Path) -> bool:
    if (where / COPYING).is_file():
        try:
            os.close(_lock(where, COPYING))
        except Busy:
            return True
    return False


# Returns: As _lock, once Haskap has made its copies there (``waits`` is called when that is to be waited for, ``step``
#   again and again meanwhile).
def _lock_after_copies(where: Path, waits: Callable[[], None] = lambda: None, step: Callable[[], None] = lambda: None) -> int:
    unseen = 0
    while True:
        copies = _copying(where)
        try:
            return _lock(where)
        except Busy:
            # (It may have begun since that look.)
            unseen = 0 if copies else unseen + 1
            if unseen > 1:
                raise
            if unseen:
                continue
        waits()
        waits = lambda: None
        step()
        time.sleep(0.1)


# What Haskap found when it made its copies (Session._begin), by the cache's folder, until a run is told.
_FOUND: dict[Path, dict] = {}
# The names of files in it, by what was wrong with them.
_NOTHING = {"replaced": (), "unrecorded": (), "foreign": (), "missing": ()}


# Has Haskap make its copies of what a run on ``entry`` (``project``) downloaded, with the lowest priority, so that the next
# run's start has nothing to wait for. (Haskap may end meanwhile: that start makes what is left.) ``waited``: a run waits
# for it now.
def _copies_later(entry, project: str, where: Path, waited: bool = False) -> threading.Thread:
    def make() -> None:
        with contextlib.suppress(Exception), contextlib.ExitStack() as held:
            if sys.platform.startswith("linux") and not waited:
                os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
            held.callback(os.close, _lock(where, COPYING))
            one = Session(entry, project)
            held.callback(one.release)
            one._fd = _lock(where)
            _FOUND[where] = one._begin()

    thread = threading.Thread(target=make, name="haskap-model-cache", daemon=True)
    thread.start()
    return thread


# Returns: How much must be free for a copy of a file ``size`` long (entry_cache.rs, SPARE).
def _for_a_copy(size: int) -> int:
    return size + min(size, 1 << 30)


# One launch's hold on an entry's cache (the broker's: begin before its jail starts, finish
# after it exits). Only one launch of the entry holds it at a time.
class Session:

    # project: The name of the project the launch works on (harness.entries.project_names; "" for none).
    def __init__(self, entry, project: str = "") -> None:
        self.entry, self.project = entry, project
        self.cache = entry.manifest.cache
        self.where = folder(entry.id)
        self.files = self.where / FILES
        # Its project's other Hub downloads' folder (cache keep_other_downloads), or None.
        self.hub = None
        if getattr(self.cache, "keep_other_downloads", False):
            name = project or project_names.NONE
            if not _PROJECT.fullmatch(name):
                raise ValueError(f"{name!r} is not a project's name")
            self.hub = self.where / HUBS / name
        self._fd: int | None = None
        self._record: dict = {}
        # How many things were removed before its copies were made.
        self._removed = 0
        self._listed = listed(entry)

    # Returns: The binds of this launch's jail ("--bind", here, in the jail), in order: its
    #   checked files' folder at INSIDE; or, keeping its other downloads, their folder at
    #   INSIDE and each pinned repository's folder of checked files over its place in it.
    def binds(self) -> list[tuple[str, str, str]]:
        if self.hub is None:
            return [("--bind", str(self.files.resolve()), INSIDE)]
        out = [("--bind", str(self.hub.resolve()), INSIDE)]
        for name in sorted({_repo_folder(r) for r in self.cache.revisions}):
            out.append(("--bind", str((self.files / name).resolve()), f"{INSIDE}/{name}"))
        return out

    # Prepares its other downloads' folder (when it keeps them) for a launch, or after one:
    #   tidied, each pinned repository's folder of checked files there to be bound.
    # Returns: How many things were removed from it.
    def _others(self) -> int:
        if self.hub is None:
            return 0
        _RULES.remove(self.where / EARLIER)
        for d in (self.hub.parent, self.hub):
            if d.is_symlink() or (d.exists() and not _is_dir(d)):
                _RULES.remove(d)
            d.mkdir(exist_ok=True)
            os.chmod(d, 0o700)
        pinned = {_repo_folder(r) for r in self.cache.revisions}
        for name in pinned:
            (self.files / name).mkdir(exist_ok=True)
            if sys.platform == "win32" and os.path.isjunction(self.hub / name):
                os.rmdir(self.hub / name)       # (the link alone, _link_pinned's: not counted)
        return _RULES.tidy(self.hub, list(pinned))

    # Windows: its jail cannot show a folder over a place in another it shows (bwrap's bind
    #   over a bind, binds), so for a launch each pinned repository's place in its other
    #   downloads' folder is a junction to its folder of checked files instead (removed again,
    #   never followed, by _others; Haskap's walks take a junction for a link, _own_dir).
    def _link_pinned(self) -> None:
        if sys.platform != "win32" or self.hub is None:
            return
        import _winapi

        for name in sorted({_repo_folder(r) for r in self.cache.revisions}):
            place = self.hub / name
            os.rmdir(place)                     # (tidying left it empty)
            _winapi.CreateJunction(str((self.files / name).resolve()), str(place))

    # Returns: Whether the file ``key`` read as ``got`` (_sha256) is its pinned revision's (always, for an entry
    #   with no list of them).
    def _pinned(self, key: str, blob: Path, got: tuple[str, os.stat_result]) -> bool:
        if self._listed is None:
            return True
        try:
            return _as_listed(self._listed.get(key), blob, got[0], got[1].st_size)
        except OSError:
            return False

    # Takes the cache for this launch: removes what is not of its pinned revisions, checks
    #   every file against the sha256 recorded for it, and deletes one that changed or was never
    #   recorded, or that is not its pinned revision's.
    # Returns: What it found ({"phase": "checked", "what", "checked", "unchanged", "replaced",
    #   "unrecorded", "foreign", "missing", "removed", "bytes"}).
    #   ``waits`` is given what is waited for, {"phase": "copies", "what", "bytes"}, when that takes long; ``stop`` tells
    #   whether the person stopped the run, and is asked again and again.
    # Errors: Busy when another launch of it holds the cache (nothing is changed then); Stopped (Haskap goes on with its
    #   copies, for the next run).
    def begin(self, waits: Callable[[dict], None] = lambda _said: None, stop: Callable[[], bool] = lambda: False) -> dict:
        self.where.mkdir(parents=True, exist_ok=True)

        def told(size: int = 0) -> None:
            waits({"phase": "copies", "what": self.cache.what, "bytes": size or _bytes(self.files)})

        def step() -> None:
            if stop():
                raise Stopped("stopped by the person")

        looked = time.monotonic()

        def seldom() -> None:
            nonlocal looked
            if time.monotonic() - looked >= _LOOKS:
                step()
                looked = time.monotonic()

        self._fd = _lock_after_copies(self.where, told, step)
        try:
            if size := self._to_copy():
                told(size)
                # (Beside it, as the person may stop the run.)
                self.release()
                copies = _copies_later(self.entry, self.project, self.where, waited=True)
                while copies.is_alive():
                    step()
                    copies.join(0.1)
                self._fd = _lock_after_copies(self.where, step=step)
            found = self._with(self._begin(seldom), _FOUND.pop(self.where, {}))
            try:
                step()
            except Stopped:
                _FOUND[self.where] = found
                raise
            return found
        except BaseException:
            self.release()
            raise

    # Returns: ``found``, with what ``earlier`` says that was removed then.
    def _with(self, found: dict, earlier: dict) -> dict:
        found["removed"] += self._removed + earlier.get("removed", 0)
        for k in _NOTHING:
            found[k] = list(dict.fromkeys([*earlier.get(k, ()), *found[k]]))
        if "no_room" in earlier:
            found.setdefault("no_room", earlier["no_room"])
        return found

    # Returns: How many bytes Haskap has to copy before this launch, 0 where that takes a moment only.
    def _to_copy(self) -> int:
        _make(self.where)
        seen = self._seen()
        self._removed = seen.removed
        size = self._uncopied(seen, self._recorded())
        return size if size >= LARGE else 0

    # Returns: Its folder with only the files of its pinned revisions left in it; ``given``: the record of them, when they are
    #   to be given to a run, which finds no extended attribute, access list, permissions or time there that an earlier one set.
    def _seen(self, given: dict | None = None):
        return _RULES.Cache(self.files, [(r.kind, r.repo, r.revision) for r in self.cache.revisions], given)

    def _recorded(self) -> dict:
        pinned = tuple(_key(r, "") for r in self.cache.revisions)
        return {k: v for k, v in _RULES.record(self.where / RECORD).items() if k.startswith(pinned)}

    # Reads ``files`` ([(one below its folder, its record keys)]).
    # Returns: {file: (its sha256, _signature, the keys it is the pinned revision's file for), or None for one
    #   that cannot be read}. ``step`` is called again and again meanwhile.
    def _read(self, files: list[tuple[Path, list[str]]], step: Callable[[], None] = lambda: None) -> dict:
        out = {}
        for name, keys in files:
            blob = self.files / name
            try:
                got = _sha256(blob, step)
            except OSError:
                out[name] = None
                continue
            # (The Hub names the file a snapshot's link leads to by its sha256 or git id. Every project's runs see it.)
            named_by = None if len(name.parts) != 3 or name.parts[1] != "blobs" or self._listed is None else {
                got[0], *(self._listed[k]["git"] for k in keys if k in self._listed)}
            is_its = named_by is None or name.name in named_by
            out[name] = (got[0], _signature(got[1]), {k for k in keys if is_its and self._pinned(k, blob, got)})
        return out

    # Keeps ``record`` of its files. Returns: What its other downloads' folder held, and the space both take.
    def _settle(self, record: dict) -> dict:
        _save(self.where, self.cache.holds, record)
        others = self._others()
        return {"bytes": _bytes(self.files),
                **({"others_removed": others, "others_bytes": _bytes(self.hub)}
                   if self.hub is not None else {})}

    # Returns: How many bytes of the files in ``seen`` Haskap has still to write, by ``record``: a copy of each, or where
    #   there is no room for that what fills its holes.
    def _uncopied(self, seen, record: dict) -> int:
        if os.name == "nt":
            return 0
        changed, free, out = {blob for blob, _ in seen.files(record)}, shutil.disk_usage(self.files).free, 0
        for blob, keys in seen.files():
            # (What is not in the record is not given to a run.)
            if keys[0] in record and (blob in changed or not any(record.get(k, {}).get(COPIED) for k in keys)):
                with contextlib.suppress(OSError):
                    st = (self.files / blob).lstat()
                    out += st.st_size if free >= _for_a_copy(st.st_size) else max(0, st.st_size - st.st_blocks * 512)
        return out

    # Returns: What is said of the files of ``first`` that were deleted for want of room, ``lost`` ({one: its size}).
    def _no_room(self, first, lost: dict) -> dict:
        listed_as, needs, names = self._listed or {}, 0, []
        for blob, keys in first.files():
            if blob in lost:
                needs += (listed_as.get(keys[0]) or {"size": lost[blob]})["size"]
                names += [f"{k.split(':', 1)[1].split('@')[0]}/{k.split('@', 1)[1].split('/', 1)[1]}" for k in keys]
        return {"entry": self.entry.manifest.name, "files": names, "bytes": needs,
                "short": max(0, needs - shutil.disk_usage(self.files).free)}

    # ``step``: called again and again while it reads the files. What was found is kept for the next run when that raises.
    def _begin(self, step: Callable[[], None] = lambda: None) -> dict:
        _make(self.where)
        recorded, first, free = self._recorded(), self._seen(), shutil.disk_usage(self.files).free
        sizes = {blob: (self.files / blob).lstat().st_size for blob, _ in first.files()}
        seen = self._seen(given=recorded)
        # (One whose place on the disk a run chose, and that Haskap has no room to write anew, is given to no run.)
        lost = {blob: n for blob, n in sizes.items() if free < _for_a_copy(n) and not os.path.lexists(self.files / blob)}
        os.chmod(self.files, 0o700)
        also = {"no_room": self._no_room(first, lost)} if lost else {}
        try:
            read = self._read(seen.files(), step)
        except Stopped:
            _FOUND[self.where] = self._with({"removed": first.removed + seen.removed - len(lost), **_NOTHING, **also},
                                            _FOUND.pop(self.where, {}))
            raise
        found, self._record = seen.begin(recorded, read)
        found["removed"] += first.removed - len(lost)
        found = {"phase": "checked", "what": self.cache.what, **found, **self._settle(self._record), **also}
        if lost:
            for k in ("replaced", "unrecorded", "missing"):
                found[k] = [n for n in found[k] if n not in also["no_room"]["files"]]
        self._link_pinned()
        return found

    # Ends this launch's hold (once; later calls answer None): removes what is not of its
    #   pinned revisions, deletes a file that changed during the run or is not the revision's, records each
    #   new file's sha256, then lets the cache go.
    # Returns: What it did ({"phase": "recorded", "what", "recorded": [{"file", "sha256",
    #   "size"}], "changed", "foreign", "removed", "files", "bytes"}), or None when it held nothing.
    def finish(self) -> dict | None:
        if self._fd is None:
            return None
        later = False
        try:
            done, later = self._finish()
            return done
        finally:
            self.release()
            if later:
                _copies_later(self.entry, self.project, self.where)

    # Returns: (what finish does, whether enough is left to copy that Haskap does it before the next run).
    def _finish(self) -> tuple[dict, bool]:
        if not _is_dir(self.files):
            _make(self.where)
        seen = self._seen()
        done, record = seen.finish(self._record, self._read(seen.files(self._record)), time.time())
        later = self._uncopied(seen, record) >= LARGE
        return {"phase": "recorded", "what": self.cache.what, **done, **self._settle(record)}, later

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
    names = [named(n.rsplit("/", 1)[-1]) for n in names]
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
    if phase == "copies":
        return (f"Haskap makes its own copy of its model cache ({what}, {_size(report.get('bytes') or 0)}), once after a "
                "download or a change, so that nothing but the files themselves reaches this run from an earlier one. It "
                "starts after that.")
    if phase == "unavailable":
        return f"Its model cache ({what}): {report.get('why') or 'it could not be used'}."
    out: list[str] = []
    if phase == "checked":
        if not report.get("checked") and not report.get("missing") and not report.get("no_room"):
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
        if no_room := report.get("no_room"):
            out.append(f"The disk has no room for Haskap to write {_list(no_room['files'])} of {no_room['entry']} anew, which an "
                       "earlier run left with parts of it not on the disk, so it was deleted. "
                       + (f"Free at least {_size(no_room['short'])} on the disk, or the download of it fails."
                          if no_room["short"] else
                          f"This run downloads it again, which needs {_size(no_room['bytes'])} on the disk."))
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
        if not out and not report.get("foreign"):
            out.append(f"Its model cache ({what}) was kept as it was "
                       f"({_size(report.get('bytes') or 0)}).")
    if report.get("foreign"):
        names, one = _list(report["foreign"]), len(report["foreign"]) == 1
        out.append(f"{names} {'is not the file' if one else 'are not the files'} Hugging Face has for the pinned "
                   f"revision: deleted, so {'this' if phase == 'checked' else 'the next'} run downloads "
                   f"{'it' if one else 'them'} again."
                   + (f" This run may have used {'it' if one else 'them'}." if phase == "recorded" else ""))
    if report.get("removed"):
        n = int(report["removed"])
        out.append(f"{n} thing{'s' if n != 1 else ''} outside its pinned revisions "
                   f"{'were' if n != 1 else 'was'} removed from its cache.")
    if phase == "recorded" and report.get("others_bytes"):
        out.append("Its other Hugging Face downloads are kept for later runs on this project "
                   f"({_size(report['others_bytes'])}).")
    if report.get("others_removed"):
        n = int(report["others_removed"])
        out.append(f"{n} thing{'s' if n != 1 else ''} among its other downloads that the Hub's "
                   "own layout does not hold (a link leading out of its repository, a partial "
                   f"download, a stray file) {'were' if n != 1 else 'was'} removed.")
    return " ".join(out)


# Returns: What entry ``entry``'s cache holds, for its Setup ({"what", "bytes", "size_words"
#   ("about 5.4 GB", "" when empty; all it holds), "pinned_bytes" and "pinned_words" (its
#   checked files'), "others_bytes" and "others_words" (its other downloads'), "files"
#   (recorded), "recorded_at", "revisions": [{"repo", "revision"}], "in_use"}); None for an
#   entry that keeps none. Never a path.
def view(entry) -> dict | None:
    c = getattr(entry.manifest, "cache", None)
    if c is None:
        return None
    from harness.entries import sizes

    where = folder(entry.id)
    rec = _RULES.record(where / RECORD)
    pinned, others = sum(map(_bytes, _checked(where))), _bytes(where / HUBS) + _bytes(where / EARLIER)
    held = pinned + others
    return {"what": c.what, "bytes": held, "size_words": sizes.words(held) if held else "",
            # Its checked files' share, and its other downloads' (keep_other_downloads).
            "pinned_bytes": pinned, "pinned_words": sizes.words(pinned) if pinned else "",
            "others_bytes": others, "others_words": sizes.words(others) if others else "",
            "files": len(rec),
            "recorded_at": max((float(v.get("recorded_at") or 0) for v in rec.values()),
                               default=0.0),
            "revisions": [{"repo": r.repo, "revision": r.revision} for r in c.revisions],
            "in_use": in_use(entry.id)}


# Returns: Whether a launch of entry ``entry_id`` holds its cache now (Haskap's own copying is none).
def in_use(entry_id: str) -> bool:
    where = folder(entry_id)
    if not (where / LOCK).is_file():
        return False
    try:
        fd = _lock(where)
    except (Busy, OSError):
        return not _copying(where)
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
        fd = _lock_after_copies(where)
    except Busy:
        raise Busy("a run of it is using its model cache now: clear it once that run "
                   "ends") from None
    try:
        held = [*_checked(where), where / HUBS, where / EARLIER]
        freed = sum(map(_bytes, held))
        for d in held:
            _RULES.remove(d)
        freed -= sum(map(_bytes, held))
        with contextlib.suppress(OSError):
            (where / RECORD).unlink()
        _FOUND.pop(where, None)
        _make(where)
        return freed
    finally:
        os.close(fd)
