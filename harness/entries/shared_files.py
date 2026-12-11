# harness/entries/shared_files.py
# Purpose: Keeps a file that several installations hold byte for byte (the same torch, numpy or
#   Node package in two entries' environments, the same pinned runtime unpacked twice) on disk
#   once. After an installation is made, each of its files is looked up by its content in a
#   store beside the installations (toolchains/.shared-files/objects/, named by sha256 and
#   mode, as the data store names its files); the first file of a content becomes the store's
#   (a second name for it there), and each later one is replaced by a copy-on-write clone of it
#   (a reflink: btrfs or XFS on Linux, APFS on macOS) or, where the file system has none (ext4),
#   on Linux only, by a hard link to it. Removing an installation removes its own names only: a
#   file another installation still names stays (the file system counts its links), and the
#   store's name for a file nothing else names any more is removed (prune).
# Used by: harness.entries.install (each new installation and environment; prune after an
#   uninstall), harness.cli (`harness entries share`), harness.runtime.confine_check.jailed and
#   harness.runtime.confine.command (writable_refusal), tests/entries/test_shared_files.py.
#
# Why this is safe. A clone is a file of its own: a write to it, or a chmod, never reaches the
# file it was cloned from. A hard link is the same file under two names, so it is made only
# where nothing can write it, and each condition is checked here, never assumed:
# * Only inside a finished installation (an entry's folder under toolchains/entries/<id>/ that
#   holds its marker, or a pinned toolchain's folder that holds its sha256 marker), and only
#   to the store's file. Every jail binds an installation read-only (bubblewrap's --ro-bind:
#   the kernel refuses a write and a chmod there) and never shows the store.
#   writable_refusal is the other half: a jail (confine_check.jailed) or a Landlock or Seatbelt
#   confinement (confine.command) that would make an installation, the store, a folder holding
#   them or any folder above them writable is refused before it starts, so no writable path
#   ever reaches a linked file.
# * Only a regular file of this user, not set-user-ID, set-group-ID or sticky, with no
#   extended attributes and with one link (a file the installer already linked, such as a
#   data file of the shared data store, is left as it is); only to a store file of the same
#   mode, owner, size and device; never a file Haskap itself writes into an installation
#   (.haskap*, _haskap*).
# * The two files are compared byte for byte just before, and the file is replaced by a rename
#   only when it is unchanged since it was read; a file that differs is never linked, and a
#   store file that no longer holds what its name says is dropped from the store.
# * Installations share hard links on Linux only. macOS's sandbox and Windows's ACLs are given
#   per path or per file, so there two installations' names for one file could carry a grant
#   from one to the other: macOS gets clones (APFS) or nothing, Windows nothing. (On macOS the
#   store's name for the first file is still a link: no jail is ever given the store.)
# A linked file keeps the mode it had (a program that copies its own files gets the copies it
# always got); the one thing it shares with the files it is linked to is their times.
#
# HASKAP_SHARE_FILES=0 turns it off; what is already shared stays shared.

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

# The folder under the toolchains' root that holds the store: each shared file under its
# content's name (objects/), the places shared whole (places.json) and the lock.
FOLDER = ".shared-files"
OBJECTS = "objects"
PLACES = "places.json"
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

    def leave(self, why: str) -> None:
        self.left[why] = self.left.get(why, 0) + 1

    def add(self, other: Report) -> None:
        self.files += other.files
        self.cloned += other.cloned
        self.linked += other.linked
        self.saved += other.saved
        for k, v in other.left.items():
            self.left[k] = self.left.get(k, 0) + v


# Returns: Whether files are shared on this computer: on Linux and macOS, unless
#   HASKAP_SHARE_FILES is 0, off, no or false.
def enabled() -> bool:
    from harness.paths import env

    off = (env("SHARE_FILES") or "").strip().lower() in ("0", "off", "no", "false")
    return not off and (sys.platform.startswith("linux") or sys.platform == "darwin")


# Returns: Whether a file may be a hard link to another here (Linux only, see the top).
def _links_allowed() -> bool:
    return sys.platform.startswith("linux")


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
    from harness.entries.install import MARKER

    p = _real(path)
    entries = _real(entries_root())
    if entries in p.parents:
        parts = p.relative_to(entries).parts
        if len(parts) >= 2 and not parts[0].startswith(".") and not parts[1].startswith(".") \
                and not parts[1].startswith("tmp"):
            folder = entries / parts[0] / parts[1]
            marker = folder / MARKER
            if marker.is_file() and not marker.is_symlink():
                return folder
        return None
    for h in (homes if homes is not None else toolchain_homes()):
        rh = _real(h)
        if _under(p, rh):
            return rh
    return None


# Returns: Why ``path`` may not be made writable for a jailed or confined process ("" when it
#   may): it is in an installation or toolchain folder whose files may be shared (place_of), or
#   it holds one (the entries' folder, an entry's folder holding an installation, the
#   toolchains' root or any folder above it), or it is in the store. A hard-linked file is then
#   never reachable by a writable path. Checked whether or not sharing is on now, once files
#   were shared here.
def writable_refusal(path) -> str:
    p = _real(path)
    try:
        root = _real(_root())
    except Exception:  # noqa: BLE001 - no toolchains root known: nothing installed to protect
        return ""
    # Until files were first shared here (the store's folder is made before the first link and
    # never removed by Haskap), no installation holds a link this module made.
    if not (root / FOLDER).is_dir():
        return ""
    entries = root / "entries"
    if _under(root, p) or p == entries:
        return f"{path} holds Haskap's installations, which are never writable"
    if _under(p, root / FOLDER):
        return f"{path} is in the store of files installations share, which is never writable"
    if entries in p.parents:
        parts = p.relative_to(entries).parts
        if len(parts) == 1 and (entries / parts[0]).is_dir():
            from harness.entries.install import MARKER

            if any((c / MARKER).is_file() for c in (entries / parts[0]).iterdir()
                   if c.is_dir() and not c.is_symlink()):
                return f"{path} holds an installation, which is never writable"
    if root in p.parents and place_of(p) is not None:
        return f"{path} is in an installation, which is never writable"
    return ""


# Returns: The sha256 of the regular file at ``path`` (hex), read without following a link.
def _sha256(path: str) -> str:
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Returns: Whether the files at ``a`` and ``b`` hold the same bytes (neither followed as a link).
def _same_bytes(a: str, b: str) -> bool:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(a, flags), "rb") as fa, os.fdopen(os.open(b, flags), "rb") as fb:
        while True:
            x, y = fa.read(1 << 20), fb.read(1 << 20)
            if x != y:
                return False
            if not x:
                return True


# Returns: Whether the file at ``path`` has extended attributes (or they cannot be read).
def _has_xattrs(path: str) -> bool:
    if hasattr(os, "listxattr"):
        try:
            return bool(os.listxattr(path, follow_symlinks=False))
        except OSError:
            return True
    if sys.platform == "darwin":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        n = libc.listxattr(os.fsencode(path), None, ctypes.c_size_t(0), ctypes.c_int(0x0001))
        return n != 0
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

    flags = os.O_RDONLY | os.O_NOFOLLOW
    s = os.open(src, flags)
    try:
        d = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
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
    import fcntl

    folder = _root() / FOLDER
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield folder
    finally:
        os.close(fd)


# Returns: The store's name for the content ``digest`` with mode ``mode``
#   (.shared-files/objects/<2>/<sha256>-<mode>).
def _object(digest: str, mode: int) -> Path:
    return _root() / FOLDER / OBJECTS / digest[:2] / f"{digest}-{mode:o}"


# Returns: Why the store's file ``obj`` cannot stand for a file as ``st`` ("" when it can): it
#   must be a regular file of the same device, owner, mode and size.
def _unfit(obj: os.stat_result, st: os.stat_result) -> str:
    if not stat.S_ISREG(obj.st_mode):
        return "not a file"
    if (obj.st_dev, obj.st_uid, stat.S_IMODE(obj.st_mode), obj.st_size) != \
            (st.st_dev, st.st_uid, stat.S_IMODE(st.st_mode), st.st_size):
        return "not the same"
    return ""


# Makes the file at ``path`` the store's file ``obj`` (a second name for it, in the store).
# Returns: True, or False when it could not be linked there.
def _adopt(path: str, obj: Path) -> bool:
    obj.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.link(path, obj, follow_symlinks=False)
        return True
    except OSError:
        return False


# Replaces the file at ``path`` (as ``st`` when read) by a clone of, or a hard link to, the
# store's file ``obj``: made at a temporary name beside it, then renamed over it only if it is
# unchanged. A clone gets the file's own mode and times.
# Returns: "cloned", "linked", or why it was left.
def _swap(obj: str, path: str, st: os.stat_result, clones: dict) -> str:
    tmp = os.path.join(os.path.dirname(path), TEMP_PREFIX + os.urandom(6).hex())
    how = ""
    if clones.get(st.st_dev, True):
        try:
            if _clone(obj, tmp):
                how = "cloned"
                os.chmod(tmp, stat.S_IMODE(st.st_mode))
                os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns), follow_symlinks=False)
            else:
                clones[st.st_dev] = False
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            return "error"
    if not how:
        if not _links_allowed():
            return "no clones here"
        try:
            os.link(obj, tmp, follow_symlinks=False)
        except OSError:
            return "error"
        how = "linked"
    try:
        now = os.lstat(path)
        if (now.st_ino, now.st_size, now.st_mtime_ns, now.st_nlink) != \
                (st.st_ino, st.st_size, st.st_mtime_ns, 1):
            os.unlink(tmp)
            return "changed"
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        return "error"
    return how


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
    uid = os.getuid()
    clones: dict[int, bool] = {}
    for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
        # A GPU environment being made (envs/.<name>.partial) is not finished: left.
        dirnames[:] = [d for d in dirnames if not d.endswith(".partial")]
        for name in filenames:
            path = os.path.join(dirpath, name)
            if name.startswith(TEMP_PREFIX):
                # Left by a pass that was stopped between its link and its rename.
                with contextlib.suppress(OSError):
                    os.unlink(path)
                continue
            if name.startswith(OWN_PREFIXES):
                continue
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            report.files += 1
            why = ("small" if st.st_size < MIN_BYTES else
                   "not this user's" if st.st_uid != uid else
                   "special mode" if st.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX)
                   else "already linked" if st.st_nlink != 1 else "")
            if why:
                report.leave(why)
                continue
            if _has_xattrs(path):
                report.leave("extended attributes")
                continue
            try:
                obj = _object(_sha256(path), stat.S_IMODE(st.st_mode))
            except OSError:
                report.leave("unreadable")
                continue
            try:
                ost = os.lstat(obj)
            except FileNotFoundError:
                ost = None
            except OSError:
                report.leave("error")
                continue
            if ost is not None:
                why = _unfit(ost, st)
                if not why:
                    try:
                        why = "" if _same_bytes(str(obj), path) and not _has_xattrs(str(obj)) \
                            else "differs"
                    except OSError:
                        why = "differs"
                if why:
                    # The store's file is not what its name says (changed since it was kept):
                    # never linked to; this file is kept in its place.
                    report.leave("differs")
                    with contextlib.suppress(OSError):
                        os.unlink(obj)
                    ost = None
            if ost is None:
                if not _adopt(path, obj):
                    report.leave("error")
                continue
            done = _swap(str(obj), path, st, clones)
            if done in ("cloned", "linked"):
                setattr(report, done, getattr(report, done) + 1)
                report.saved += st.st_blocks * 512
            else:
                report.leave(done)
    return report


# Removes each of the store's files that nothing else names any more (one link: the store's
# own), after an installation was removed. A clone's source kept in the store goes too: the
# clones keep their blocks.
# Returns: How many were removed.
def prune(*, _held: bool = False) -> int:
    objects = _root() / FOLDER / OBJECTS
    if not objects.is_dir():
        return 0
    if not _held:
        with _locked():
            return prune(_held=True)
    n = 0
    for sub in objects.iterdir():
        if sub.is_symlink() or not sub.is_dir():
            continue
        for f in sub.iterdir():
            try:
                st = f.lstat()
                if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                    f.unlink()
                    n += 1
            except OSError:
                continue
    return n


# Returns: Each installation folder there is now (toolchains/entries/<id>/<pin>/ with its
#   marker), then each toolchain folder of toolchain_homes().
def places() -> list[Path]:
    from harness.entries.install import MARKER

    out: list[Path] = []
    entries = entries_root()
    if entries.is_dir():
        for e in sorted(entries.iterdir()):
            if e.name.startswith(".") or not e.is_dir() or e.is_symlink():
                continue
            out += [p for p in sorted(e.iterdir()) if p.is_dir() and not p.is_symlink()
                    and not p.name.startswith((".", "tmp")) and (p / MARKER).is_file()]
    return out + toolchain_homes()


# Returns: A stamp of what ``place`` holds as installed (its marker's text): a place shared
#   whole with this stamp is not read again.
def _stamp(place: Path) -> str:
    from harness.entries.install import MARKER
    from harness.runtime import toolchains

    for m in (MARKER, toolchains.MARKER):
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
