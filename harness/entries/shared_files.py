# harness/entries/shared_files.py
# Purpose: Keeps a file that several installations hold byte for byte (the same torch, numpy or
#   Node package in two entries' environments, the same pinned runtime unpacked twice) on disk
#   once. After an installation is made, each of its files is looked up by its content in a
#   store beside the installations (toolchains/.shared-files/objects/, named by sha256 and
#   mode, as the data store names its files). Where the file system makes copy-on-write clones
#   (a reflink: btrfs or XFS on Linux, APFS on macOS), the first file of a content is cloned
#   into the store and each later one is replaced by a clone of the store's: every file stays a
#   file of its own, sharing blocks but no inode. Where it makes none (ext4), on Linux only, the
#   first file becomes the store's (a second name for it there) and each later one is replaced
#   by a hard link to it. Removing an installation removes its own names only: the store's
#   file nothing uses any more is removed (prune: a hard link's link count, a clone's record of
#   the places that use it).
# Used by: harness.entries.install (each new installation and environment; prune after an
#   uninstall), harness.cli (`harness entries share`), harness.runtime.confine_check.jailed,
#   harness.runtime.confine.command, harness.runtime.sandbox.bwrap_argv and
#   harness.platform.macos.macos_seatbelt.profile (writable_refusal), harness.entries.remote (shipped
#   in a machine's kit, where it refuses nothing: nothing is installed there),
#   tests/entries/test_shared_files.py.
#
# Why this is safe. A clone is a file of its own: a write to it, a chmod, a change of its times
# or extended attributes never reaches the file it was cloned from. A hard link is the same file
# under two names, so it is made only where nothing can write it, and each condition is checked
# here, never assumed:
# * Only inside a finished installation (an entry's folder under toolchains/entries/<id>/ that
#   holds its marker, or a pinned toolchain's folder that holds its sha256 marker), and only
#   to the store's file. No confined process is ever given anything under the toolchains' root
#   writable but an entry's cache and its install's staging folders (writable_refusal, checked
#   by every jail, Landlock, Seatbelt and build sandbox launcher before it starts), so the
#   kernel refuses a write to a linked file from every one of them. What else they can do to
#   it differs. A jail binds an installation read-only (bubblewrap's --ro-bind: a read-only
#   mount), so there a chmod, a change of its times or of its extended attributes is refused
#   too. Landlock restricts what a process may write, not a file's metadata: a process confined
#   by Landlock alone (confine.command, a check's or a worker's) that can see a linked file can
#   still chmod it, change its times or set a user extended attribute on it, which every other
#   name for that file then shows (its bytes never change). A store file whose mode no longer
#   matches its name is dropped from the store (prune; it is never linked to again), and one
#   with extended attributes is never linked to.
# * Only a regular file of this user, not set-user-ID, set-group-ID or sticky, with no
#   extended attributes and with one link (a file the installer already linked, such as a
#   data file of the shared data store, is left as it is); only to a store file of the same
#   mode, owner, size and device; never a file Haskap itself writes into an installation
#   (.haskap*, _haskap*).
# * The two files are compared byte for byte just before, and the file is replaced by a rename
#   only when it is unchanged since it was read; a file that differs is never linked, and a
#   store file that no longer holds what its name says is dropped from the store.
# * Hard links on Linux only. macOS's sandbox and Windows's ACLs are given per path or per
#   file, so there two installations' names for one file could carry a grant from one to the
#   other: macOS gets clones (APFS) or nothing, Windows nothing.
# A linked file keeps the mode it had (a program that copies its own files gets the copies it
# always got); the one thing it shares with the files it is linked to is their times.
#
# HASKAP_SHARE_FILES=0 turns it off; what is already shared stays shared.

from __future__ import annotations

import contextlib
import hashlib
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import file_lock

# The folder under the toolchains' root that holds the store: each shared file under its
# content's name (objects/), the places shared whole (places.json) and the lock.
FOLDER = ".shared-files"
OBJECTS = "objects"
PLACES = "places.json"
# The folder of the store that records, for each place shared, the store's files it uses: a
# store file made as a clone has no link count to say whether anything still uses it (prune).
USES = "uses"
# The smallest file worth sharing, in bytes (an empty file takes no block).
MIN_BYTES = 1
# The names of the files Haskap itself writes into an installation (its markers, the .pth
# files of layered environments): never shared, so writing one never reaches another.
OWN_PREFIXES = (".haskap", "_haskap")
# The temporary name a clone or link is made at before it is renamed over the file.
TEMP_PREFIX = ".haskap-share-"
# Linux's ioctl that makes a file share the blocks of another (FICLONE, linux/fs.h).
FICLONE = 0x40049409
# macOS clonefile(2) flags: do not follow a link, do not copy the owner.
CLONE_NOFOLLOW, CLONE_NOOWNERCOPY = 0x0001, 0x0002
# The marker of a finished entry installation (harness.entries.install.MARKER, kept here so a
# jail's check does not import the installer).
ENTRY_MARKER = ".haskap-entry.json"
# Writable bubblewrap options whose source is a path (confine_check.jailed).
WRITABLE_BINDS = ("--bind", "--bind-try", "--dev-bind", "--dev-bind-try")


# What a share pass did: files looked at, files replaced by a clone or a link, the bytes those
# took (now taken once), and why files were left (reason to count).
@dataclass
class Report:
    files: int = 0
    cloned: int = 0
    linked: int = 0
    saved: int = 0
    left: dict[str, int] = field(default_factory=dict)
    # The store's files (objects/<2>/<name>) the files read now use.
    used: set[str] = field(default_factory=set)

    def leave(self, why: str) -> None:
        self.left[why] = self.left.get(why, 0) + 1

    def add(self, other: Report) -> None:
        self.files += other.files
        self.cloned += other.cloned
        self.linked += other.linked
        self.saved += other.saved
        for k, v in other.left.items():
            self.left[k] = self.left.get(k, 0) + v
        self.used |= other.used


# Returns: Whether files are shared on this computer: on Linux and macOS, unless
#   HASKAP_SHARE_FILES is 0, off, no or false.
def enabled() -> bool:
    from harness.paths import env

    off = (env("SHARE_FILES") or "").strip().lower() in ("0", "off", "no", "false")
    return not off and (sys.platform.startswith("linux") or sys.platform == "darwin")


# Returns: Whether a file may be a hard link to another here (Linux only, see the top).
def _links_allowed() -> bool:
    return sys.platform.startswith("linux")


# Returns: What reads, compares and replaces the files (harness/platform/shared/native/src/
#   entries/shared.rs). Loaded when files are shared: a machine's copy of this file has none.
def _rules():
    from harness.platform import native

    return native.part("shared")


def _root() -> Path:
    from harness.runtime import toolchains

    return toolchains.install_root()


# Returns: The folder holding every entry's installations (toolchains/entries).
def entries_root() -> Path:
    return _root() / "entries"


# Returns: The folders of the pinned toolchains whose files may be shared: the plain unpacked
#   ones whose installer replaces the whole folder (Node, uv, the entries' Pythons, the pinned
#   tools, FFmpeg), each only when its sha256 marker is there.
def toolchain_homes() -> list[Path]:
    from harness.runtime import toolchains

    decl = toolchains.declared()
    homes: list[Path] = []
    with contextlib.suppress(Exception):
        homes.append(toolchains.node_home())
    with contextlib.suppress(Exception):
        homes.append(toolchains.uv_home_dir())
    with contextlib.suppress(Exception):
        homes.append(toolchains.ffmpeg_home_dir())
    for key, d in decl.items():
        if key.startswith("entry_python_") and isinstance(d, dict) and d.get("version"):
            homes.append(toolchains.entry_python_home_dir(d))
    for name in toolchains.PINNED_TOOLS:
        if isinstance(decl.get(name), dict) and decl[name].get("version"):
            homes.append(toolchains.pinned_tool_home(name, decl[name]))
    return [h for h in homes if (h / toolchains.MARKER).is_file() and not h.is_symlink()]


def _real(path) -> Path:
    return Path(os.path.realpath(path))


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


# Returns: The installation or toolchain folder (real path) whose files may be shared that
#   ``path`` is in (or is), or None: an entry's toolchains/entries/<id>/<pin>/ holding its marker,
#   or a folder of toolchain_homes().
def place_of(path, homes: list[Path] | None = None) -> Path | None:
    p = _real(path)
    entries = _real(entries_root())
    if entries in p.parents:
        parts = p.relative_to(entries).parts
        if len(parts) >= 2 and not parts[0].startswith(".") and not parts[1].startswith(".") \
                and not writable_in_entry(parts[1]):
            folder = entries / parts[0] / parts[1]
            marker = folder / ENTRY_MARKER
            if marker.is_file() and not marker.is_symlink():
                return folder
        return None
    for h in (homes if homes is not None else toolchain_homes()):
        rh = _real(h)
        if _under(p, rh):
            return rh
    return None


# The folders under an entry's own folder (toolchains/entries/<id>/) that Haskap gives a
# confined process writable, the only places under the toolchains' root it ever does: the
# entry's cache (harness.entries.entry_cache, bound into its runs), an install's staging
# folders (tmp*: harness.entries.install._staging and its builds' TemporaryDirectory, where
# harness.entries.source_build and py_source_build build) and a GPU environment's temporary
# folder (haskap-gpu-<id>-*). None of them is an installation, and none is ever shared.
WRITABLE_IN_ENTRY = ("cache",)
WRITABLE_IN_ENTRY_PREFIXES = ("tmp", "haskap-gpu-")


# Returns: Whether ``name``, a folder directly in an entry's folder, is one a confined process
#   may be given writable (WRITABLE_IN_ENTRY(_PREFIXES)). Such a folder is never an installation,
#   even holding a marker a process wrote there: writable_refusal, place_of and places all
#   decide by this one test so that they cannot disagree.
def writable_in_entry(name: str) -> bool:
    return name in WRITABLE_IN_ENTRY or name.startswith(WRITABLE_IN_ENTRY_PREFIXES)


# Returns: Why ``path`` may not be made writable for a jailed or confined process ("" when it
#   may), checked whether or not files are shared here (or ever were):
#   * it is the toolchains' root or anything under it, other than the folders of
#     WRITABLE_IN_ENTRY(_PREFIXES) in an entry's folder: every installation, every pinned
#     toolchain, the data store and the store of shared files are there, and none is ever
#     writable; or
#   * ``ancestors`` (a bubblewrap jail's binds) and it holds the toolchains' root, once files
#     were shared here (the store's folder is there). A jail binds the installations it shows
#     read-only over such a folder, but a hard link's other names (another installation's, the
#     store's) would stay writable beneath it. A Landlock or Seatbelt grant (``ancestors``
#     False) of such a folder makes everything in it writable in any case, so a link widens
#     nothing there; and before anything was shared, no file under it has a second name.
#   "" too when the toolchains' root cannot be named (a machine's copy of Haskap,
#   harness.entries.remote, ships no harness.runtime.toolchains: nothing is installed there).
def writable_refusal(path, *, ancestors: bool = True) -> str:
    try:
        root = _real(_root())
    except Exception:  # noqa: BLE001 - no toolchains root known: nothing installed to protect
        return ""
    p = _real(path)
    if _under(p, root):
        parts = p.relative_to(root).parts
        if len(parts) >= 3 and parts[0] == "entries" and not parts[1].startswith(".") \
                and writable_in_entry(parts[2]):
            return ""
        return (f"{path} is in Haskap's installed tools and installations ({root}), which are "
                "never writable")
    if ancestors and p in root.parents and (root / FOLDER).is_dir():
        return (f"{path} holds Haskap's installed tools and installations ({root}), whose files "
                "installations may share, so it is never writable in a jail: give a folder "
                "inside it that does not hold them, or keep Haskap's data elsewhere "
                "(HASKAP_HOME or HASKAP_TOOLCHAINS)")
    return ""


# Returns: Whether the files at ``a`` and ``b`` hold the same bytes (neither followed as a link).
def _same_bytes(a: str, b: str) -> bool:
    return _rules().same_bytes(a, b)


# macOS gives every file a process writes com.apple.provenance (which app made it, for
# Gatekeeper), so every file of every installation there carries it and none would be shared.
# It says nothing about the bytes and a clone carries the store file's own, so it is not
# counted; any other attribute still leaves the file as it is. On Linux with SELinux every file
# carries security.selinux (its label), so the same holds there: without ignoring it nothing
# would be shared. The label says nothing about the bytes, and files of one installation
# folder tree get the label of the folder they are made in.
IGNORED_XATTRS = (frozenset({"com.apple.provenance"}) if sys.platform == "darwin"
                  else frozenset({"security.selinux"}) if sys.platform.startswith("linux")
                  else frozenset())


# Returns: Whether the file at ``path`` has extended attributes other than IGNORED_XATTRS (or
#   they cannot be read).
def _has_xattrs(path: str) -> bool:
    if hasattr(os, "listxattr"):
        try:
            return bool(set(os.listxattr(path, follow_symlinks=False)) - IGNORED_XATTRS)
        except OSError:
            return True
    if sys.platform == "darwin":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        listxattr = libc.listxattr
        listxattr.restype = ctypes.c_ssize_t
        listxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
        name = os.fsencode(path)
        n = listxattr(name, None, 0, 0x0001)  # XATTR_NOFOLLOW
        if n <= 0:
            return n != 0
        buf = ctypes.create_string_buffer(n)
        got = listxattr(name, buf, n, 0x0001)
        if got < 0 or got > n:
            return True
        names = {x.decode("utf-8", "replace") for x in buf.raw[:got].split(b"\0") if x}
        return bool(names - IGNORED_XATTRS)
    return True


# Makes ``dst`` (not there yet) a copy-on-write clone of ``src``.
# Returns: True, or False when this file system cannot clone (nothing is left at ``dst``).
def _clone(src: str, dst: str) -> bool:
    if sys.platform == "darwin":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        fn = getattr(libc, "clonefile", None)
        if fn is None:
            return False
        return fn(os.fsencode(src), os.fsencode(dst),
                  ctypes.c_uint32(CLONE_NOFOLLOW | CLONE_NOOWNERCOPY)) == 0
    if not sys.platform.startswith("linux"):
        return False
    import fcntl

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    s = os.open(src, flags | getattr(os, "O_BINARY", 0))
    try:
        d = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            fcntl.ioctl(d, FICLONE, s)
            return True
        except OSError:
            os.unlink(dst)
            return False
        finally:
            os.close(d)
    finally:
        os.close(s)


# Holds the store's lock (an flock on .shared-files/lock) while the block runs, so two share
# passes or a pass and a prune never work on the store at once.
@contextlib.contextmanager
def _locked():
    from harness.runtime import file_lock

    folder = _root() / FOLDER
    file_lock.mkdir_private(folder, parents=True, exist_ok=True)
    fd = os.open(folder / "lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield folder
    finally:
        os.close(fd)


# Returns: The store's name for the content ``digest`` with mode ``mode``
#   (.shared-files/objects/<2>/<sha256>-<mode>).
def _object(digest: str, mode: int) -> Path:
    return _root() / FOLDER / OBJECTS / digest[:2] / f"{digest}-{mode:o}"


# Shares the files of ``folder`` (an installation, an environment in one, or a toolchain folder
# of toolchain_homes()) through the store: see the top. A folder that is not in such a place is
# left whole. Never raises for a file: one that cannot be read or replaced is left as it is
# (and counted in the report).
# Returns: A Report.
def share(folder, *, _held: bool = False, _homes: list[Path] | None = None) -> Report:
    report = Report()
    if not enabled():
        report.leave("off")
        return report
    homes = toolchain_homes() if _homes is None else _homes
    top = _real(folder)
    if place_of(top, homes) is None or not top.is_dir():
        report.leave("not an installation")
        return report
    if not _held:
        with _locked():
            return share(folder, _held=True, _homes=homes)
    # (Windows has no uid: a stat says 0 for every file, all in Haskap's owner-only folder.)
    uid = os.getuid() if hasattr(os, "getuid") else 0
    report = Report(**_rules().share(sys.modules[__name__], top, {
        "objects": _root() / FOLDER / OBJECTS, "uid": uid, "smallest": MIN_BYTES,
        "own": OWN_PREFIXES, "temporary": TEMP_PREFIX}))
    place = place_of(top, homes)
    if place is not None:
        _record_uses(place, report.used, whole=place == top)
    return report


# Returns: The file that records which of the store's files ``place`` uses.
def _uses_file(place: Path) -> Path:
    return _root() / FOLDER / USES / (hashlib.sha256(str(place).encode()).hexdigest()[:32]
                                      + ".json")


# Records ``used`` as the store's files ``place`` uses: all of them (``whole``, the place was
# read whole), else besides those recorded already (an environment in it).
def _record_uses(place: Path, used: set[str], *, whole: bool) -> None:
    import json

    f = _uses_file(place)
    have: set[str] = set()
    if not whole:
        with contextlib.suppress(OSError, ValueError, TypeError):
            have = set(json.loads(f.read_text(encoding="utf-8"))["objects"])
    file_lock.mkdir_private(f.parent, parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}")
    tmp.write_text(json.dumps({"place": str(place), "objects": sorted(have | used)}) + "\n",
                   encoding="utf-8")
    tmp.replace(f)


# Removes each of the store's files that nothing uses any more, after an installation was
# removed: a store file that is a hard link is used while another name for it is there (its
# link count); one that is a clone, while a place there still is records it (_record_uses; the
# clones keep their blocks). A store file whose mode is no longer the one its name says (a
# chmod reached it through an installation's name for it) goes too, as does a temporary name a
# stopped pass left.
# Returns: How many were removed.
def prune(*, _held: bool = False) -> int:
    objects = _root() / FOLDER / OBJECTS
    if not objects.is_dir():
        return 0
    if not _held:
        with _locked():
            return prune(_held=True)
    from harness.runtime import toolchains

    return _rules().prune(objects, _root() / FOLDER / USES, [ENTRY_MARKER, toolchains.MARKER],
                          TEMP_PREFIX)


# Returns: Each installation folder there is now (toolchains/entries/<id>/<pin>/ with its
#   marker), then each toolchain folder of toolchain_homes().
def places() -> list[Path]:
    return _rules().installations(entries_root(), ENTRY_MARKER, writable_in_entry) \
        + toolchain_homes()


# Returns: A stamp of what ``place`` holds as installed (its marker's text): a place shared
#   whole with this stamp is not read again.
def _stamp(place: Path) -> str:
    from harness.runtime import toolchains

    for m in (ENTRY_MARKER, toolchains.MARKER):
        with contextlib.suppress(OSError):
            st = (place / m).lstat()
            return hashlib.sha256((place / m).read_bytes()).hexdigest() + f":{st.st_mtime_ns}"
    return ""


# Returns: The places shared whole, with the stamp each had then (.shared-files/places.json).
def _done() -> dict:
    import json

    try:
        got = json.loads((_root() / FOLDER / PLACES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _record(done: dict) -> None:
    import json

    folder = _root() / FOLDER
    tmp = folder / f"{PLACES}.{os.getpid()}"
    tmp.write_text(json.dumps(done, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(folder / PLACES)


# Shares every place there is (places()), each one not shared whole since it was installed
# (``again``: every one), after the store's files nothing names any more are removed.
# ``say`` (when given) gets each place's path before it is read.
# Returns: A Report of them all.
def share_all(say=None, *, again: bool = False) -> Report:
    total = Report()
    if not enabled():
        total.leave("off")
        return total
    homes = toolchain_homes()
    with _locked():
        prune(_held=True)
        done = _done()
        for place in places():
            key, stamp = str(_real(place)), _stamp(place)
            if not again and stamp and done.get(key) == stamp:
                continue
            if say is not None:
                say(place)
            total.add(share(place, _held=True, _homes=homes))
            done[key] = stamp
            _record(done)
    return total


# Shares ``folder`` (a new installation or environment) after it is installed, and records a
# whole installation as shared. Never fails the install: an installation is correct either way.
# Returns: The Report, or None when it could not run.
def after_install(folder) -> Report | None:
    if not enabled():
        return None
    try:
        homes = toolchain_homes()
        with _locked():
            report = share(folder, _held=True, _homes=homes)
            place = place_of(folder, homes)
            if place is not None and place == _real(folder):
                done = _done()
                done[str(place)] = _stamp(place)
                _record(done)
            return report
    except Exception:  # noqa: BLE001 - sharing saves space; it never decides an install
        return None


# Removes the store's files nothing names any more, after an installation was removed. Never
# fails the removal.
def after_uninstall() -> None:
    with contextlib.suppress(Exception):  # what is left goes at the next share pass
        prune()
