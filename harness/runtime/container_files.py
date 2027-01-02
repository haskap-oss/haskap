# harness/runtime/container_files.py
# Purpose: Copies files into a container and out of its own writable layer (docker cp) while the
#   container's programs may be changing it, never reaching anything outside it.
# Used by: harness.runtime.container_engine (its archive calls and its containers' /tmp);
#   tests/runtime/test_container_files.py. Linux only, standard library only: it goes to a
#   machine with the engine (harness.entries.remote's kit).
#
# What is copied in goes through the container's mounted files, its image with the layer over it
# (harness.runtime.container_mount); everything else works on the layer alone. Both are called
# the layer below.
# The layer is a folder of this computer that code nobody trusts writes to: a name looked at and
# then used by its path can be a link to the person's own files by the time it is used. So
# everything here starts from an open handle of the layer and goes down one name at a time from
# the handle before it, no link ever followed by the system. A link is read and walked here
# instead: a relative one that stays in the layer is gone through, as it is inside the
# container; an absolute one, or one that climbs out, is refused. One the image itself has there
# is its own, not the container's: it is gone through as in the container, from the layer on.

from __future__ import annotations

import contextlib
import errno
import io
import os
import posixpath
import shutil
import stat
import tarfile
from pathlib import Path

_FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) \
    | getattr(os, "O_CLOEXEC", 0)
_FILE = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
# How many links one path may go through (the kernel's own number), a name changed while it is
# opened counted with them.
_LINKS = 40
# How deep a path or a folder copied out may go: each level holds an open handle of this process.
_DEEPEST = 200


# A path that leaves the layer, or something there that is not what its path needs.
class Refused(OSError):
    pass


# A place in the layer, which is a path or open as a number: the open handle of every folder from
# the layer down to it, and their names. ``image``: where the image is unpacked, of whose links the
# layer's are told. Use it as a context manager, which closes them.
class _Place:

    def __init__(self, root: Path | int, image: Path | None = None) -> None:
        self.image = image
        if isinstance(root, int):
            self.names, self.fds = [""], [os.open(".", _FOLDER, dir_fd=root)]
        else:
            self.names, self.fds = [Path(root).name], [os.open(root, _FOLDER)]

    # Returns: Whether the image has the link ``name`` to ``to`` in the folder held.
    def _images(self, name: str, to: str) -> bool:
        if self.image is None:
            return False
        with contextlib.suppress(OSError):
            return os.readlink(Path(self.image, *self.names[1:], name)) == to
        return False

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        for fd in self.fds:
            os.close(fd)
        self.fds = []

    @property
    def fd(self) -> int:
        return self.fds[-1]

    # Goes down ``path`` from here, making the folders that are missing with ``create``.
    # Returns: With ``last``, the last name, which is not gone into: it may be missing, and it
    #   was no link when it was looked at, but for one of the image's own with ``over`` (None when
    #   the path ends at the folder now held).
    #   Else None, every name a folder gone into.
    # Errors: Refused for a path that leaves the layer or goes deeper than _DEEPEST, or a name
    #   that is no folder;
    #   FileNotFoundError for a missing one; other OSError.
    def go(self, path: str, *, create: bool = False, last: bool = False, over: bool = False) -> str | None:
        todo = [*reversed(path.split("/"))]
        links = 0
        while todo:
            name = todo.pop()
            if name in ("", "."):
                continue
            if name == "..":
                if len(self.fds) == 1:
                    raise Refused(errno.EXDEV, "path outside the container", path)
                os.close(self.fds.pop())
                self.names.pop()
                continue
            try:
                kind = os.stat(name, dir_fd=self.fd, follow_symlinks=False).st_mode
            except FileNotFoundError:
                kind = 0
            if stat.S_ISLNK(kind):
                links += 1
                if links > _LINKS:
                    raise Refused(errno.ELOOP, "too many links", path)
                to = os.readlink(name, dir_fd=self.fd)
                images = self._images(name, to)
                if images and over and not any(x not in ("", ".") for x in todo):
                    return name
                if to.startswith("/"):
                    if not images:
                        raise Refused(errno.EXDEV, "path outside the container", path)
                    while len(self.fds) > 1:
                        os.close(self.fds.pop())
                        self.names.pop()
                todo += reversed(to.split("/"))
                continue
            if last and not any(x not in ("", ".") for x in todo):
                return name
            if len(self.fds) > _DEEPEST:
                raise Refused(errno.ENAMETOOLONG, "too many folders", path[:200])
            if not kind:
                if not create:
                    raise FileNotFoundError(errno.ENOENT, "no such path", path)
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=self.fd)
            try:
                self.fds.append(os.open(name, _FOLDER, dir_fd=self.fd))
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise Refused(errno.ENOTDIR, "not a folder", path) from None
                raise
            self.names.append(name)
        return None


# A folder's open handle in the form tarfile asks a file's facts of; closed with its block.
class _Held:

    name = ""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def fileno(self) -> int:
        return self._fd

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        os.close(self._fd)


# Returns: ``path`` as the container names it, as a path from the layer ("" for its root). Any
#   ".." at its start stays at the root, as in the container.
def _inside(path: str) -> str:
    if "\0" in path:
        raise Refused(errno.EINVAL, "not a path", path.replace("\0", "?"))
    return posixpath.normpath("/" + path).lstrip("/")


# Makes sure the layer ``upper`` has a /tmp of its own, a folder and no link.
# Returns: Its path, to be bound. It stays that folder: the engine binds it at /tmp in every
#   command it runs in the container, and a folder something is mounted on cannot be moved or
#   removed there.
# Errors: Refused when what is there is a link (the container would be given whatever it names)
#   or no folder; other OSError.
def own_tmp(upper: Path) -> Path:
    with _Place(upper) as at:
        with contextlib.suppress(FileExistsError):
            os.mkdir("tmp", dir_fd=at.fd)
        if not stat.S_ISDIR(os.stat("tmp", dir_fd=at.fd, follow_symlinks=False).st_mode):
            raise Refused(errno.ENOTDIR, "the container's /tmp is not a folder", "/tmp")
    return Path(upper) / "tmp"


# Makes ``path`` and every folder on the way to it real ones of the layer ``upper``, no link, so
#   that what is mounted there is mounted in the container and nowhere else: bubblewrap goes
#   through a link while it still sees this computer's own files, and makes what is missing where
#   the link leads. A new folder has the mode the image ``rootfs`` gives it. ``folder``: whether
#   ``path`` is a folder, else a file (an empty one).
# Errors: Refused when a link or something else is there; other OSError.
def hold(upper: Path, rootfs: Path, path: str, *, folder: bool = True) -> None:
    from harness.runtime.container import _resolve

    names = [n for n in _inside(path).split("/") if n]
    with _Place(upper) as at:
        for i, name in enumerate(names):
            as_folder = folder or i + 1 < len(names)
            try:
                if as_folder:
                    os.mkdir(name, dir_fd=at.fd)
                else:
                    os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE, 0o644,
                                     dir_fd=at.fd))
                new = True
            except FileExistsError:
                new = False
            kind = os.stat(name, dir_fd=at.fd, follow_symlinks=False).st_mode
            if not (stat.S_ISDIR(kind) if as_folder else stat.S_ISREG(kind)):
                raise Refused(errno.ENOTDIR, "something else is where a place is mounted",
                              "/" + "/".join(names[:i + 1]))
            if not as_folder:
                return
            at.fds.append(os.open(name, _FOLDER, dir_fd=at.fd))
            at.names.append(name)
            own = _resolve(Path(rootfs), names[:i + 1])
            if new and own.is_dir():
                # (Always its owner's to go into, as an image's own folders are.)
                os.fchmod(at.fd, stat.S_IMODE(own.stat().st_mode) | 0o700)


# Unpacks the tar ``body`` (compressed or not) at ``path`` of the layer ``upper``, making the
#   folders that are missing. What a member may be, its mode and its links are tarfile's "data"
#   rules; one with an absolute name or a ".." is left out. ``held``: the paths in the layer
#   where something is mounted, or on the way there (hold), which nothing may replace.
#   ``mounted``: the container's files, open as a folder, its ``image`` with the layer over it: it
#   is written there, and a file or link of the image's is replaced in the container as tar does.
# Errors: tarfile.TarError, KeyError or OSError (Refused among them) at the first member that
#   cannot be unpacked; those before it stay.
def put(upper: Path, path: str, body: bytes, held=frozenset(), mounted: int | None = None,
        image: Path | None = None) -> None:
    inside = _inside(path)
    root = upper if mounted is None else mounted
    with _Place(root, image) as at:
        at.go(inside, create=True)
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:*") as tar:
        for member in tar:
            if ".." in member.name.split("/") or member.name.startswith("/"):
                continue
            # (Its refusals and the mode it gives; where it is written is held to the layer
            # below, whatever this found by path.)
            ruled = tarfile.data_filter(member, str(Path(upper) / inside))
            if ruled is not None:
                _put_one(root, image, inside, tar, member, ruled, held)


# Removes ``own``, a file or a link, from the folder ``at`` holds, so that another can be there.
# Errors: Refused where something is mounted or on the way there (``held``).
def _clear(at: _Place, own: str, held, said: str) -> None:
    if "/".join([*at.names[1:], own]) in held:
        raise Refused(errno.EBUSY, "something is mounted there", said)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(own, dir_fd=at.fd)


# Writes one member (``ruled``: as the rules leave it) below ``inside`` of the layer ``root``.
def _put_one(root: Path | int, image: Path | None, inside: str, tar, member, ruled, held) -> None:
    name = ruled.name.rstrip("/")
    with _Place(root, image) as at:
        at.go(inside)
        if ruled.isdir():
            at.go(name, create=True)
            _settle(at.fd, ruled)
            return
        if ruled.issym():
            # The link itself, so its own folder is gone to and its name taken as it is.
            folder, _, own = name.rpartition("/")
            at.go(folder, create=True)
            _clear(at, own, held, member.name)
            os.symlink(ruled.linkname, own, dir_fd=at.fd)
            return
        own = at.go(name, create=True, last=True, over=True)
        if own is None:
            raise Refused(errno.EISDIR, "a folder is there", member.name)
        with contextlib.suppress(FileNotFoundError):
            kind = os.stat(own, dir_fd=at.fd, follow_symlinks=False).st_mode
            if image is not None and (stat.S_ISLNK(kind) or (stat.S_ISREG(kind) and ruled.islnk())):
                _clear(at, own, held, member.name)
        linked = ruled.islnk() and _linked(root, image, inside, ruled.linkname, at.fd, own)
        # Not O_TRUNC: what is there may be no file, which is refused before it is changed.
        how = (os.O_RDONLY if linked else os.O_WRONLY | os.O_CREAT) | _FILE
        try:
            fd = os.open(own, how, 0o666, dir_fd=at.fd)
        except PermissionError:
            if image is None or linked:
                raise
            # (One nobody may write, as images have them.)
            _clear(at, own, held, member.name)
            fd = os.open(own, how, 0o666, dir_fd=at.fd)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Refused(errno.EINVAL, "not a file", member.name)
            if not linked:
                os.ftruncate(fd, 0)
                # (A hard link to a member that is not there now: that member's bytes.)
                src = tar.extractfile(member)
                if src is None:
                    raise Refused(errno.EINVAL, "not a link to a file", member.name)
                with src, os.fdopen(fd, "wb", closefd=False) as out:
                    shutil.copyfileobj(src, out)
            _settle(fd, ruled)
        finally:
            os.close(fd)


# Makes ``own`` in the folder ``fd`` a hard link to ``to``, a path below ``inside``.
# Returns: Whether it did: False when ``to`` is not there (never a link itself: gone through), or
#   where it cannot be one file with it (the container's /tmp is mounted in it on its own).
def _linked(root: Path | int, image: Path | None, inside: str, to: str, fd: int, own: str) -> bool:
    with _Place(root, image) as src:
        try:
            src.go(inside)
            name = src.go(to, last=True)
            if name is None:
                raise Refused(errno.EISDIR, "a folder is there", to)
            os.link(name, own, src_dir_fd=src.fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError as exc:
            if exc.errno != errno.EXDEV or isinstance(exc, Refused):
                raise
            return False
    return True


# Gives what is open as ``fd`` the mode (when the rules leave one) and time of its member.
def _settle(fd: int, ruled) -> None:
    if ruled.mode is not None:
        os.fchmod(fd, ruled.mode)
    if ruled.mtime is not None:
        os.utime(fd, (ruled.mtime, ruled.mtime))


# Returns: ``path`` of the layer ``upper`` with all it holds as a tar (docker cp's form: its
#   last name the top of the archive), links as links.
# Errors: FileNotFoundError when it is not there; Refused for a path that leaves the layer or
#   folders deeper than _DEEPEST; other OSError or tarfile.TarError.
def get(upper: Path, path: str) -> bytes:
    buf = io.BytesIO()
    with _Place(upper) as at, tarfile.open(fileobj=buf, mode="w") as tar:
        name = at.go(_inside(path), last=True)
        if name is None:
            _add_folder(tar, os.dup(at.fd), at.names[-1], 0)
        else:
            _add(tar, at.fd, name, name, 0)
    return buf.getvalue()


# Adds ``name`` of the folder ``fd`` to ``tar`` as ``arcname``.
def _add(tar, fd: int, name: str, arcname: str, deep: int) -> None:
    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if stat.S_ISDIR(st.st_mode):
        _add_folder(tar, os.open(name, _FOLDER, dir_fd=fd), arcname, deep)
    elif stat.S_ISREG(st.st_mode):
        with os.fdopen(os.open(name, os.O_RDONLY | _FILE, dir_fd=fd), "rb") as f:
            if stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                tar.addfile(tar.gettarinfo(arcname=arcname, fileobj=f), f)
    elif not stat.S_ISSOCK(st.st_mode):
        info = tarfile.TarInfo(arcname)
        info.mode, info.mtime = st.st_mode, st.st_mtime
        info.uid, info.gid = st.st_uid, st.st_gid
        if stat.S_ISLNK(st.st_mode):
            info.type, info.linkname = tarfile.SYMTYPE, os.readlink(name, dir_fd=fd)
        elif stat.S_ISFIFO(st.st_mode):
            info.type = tarfile.FIFOTYPE
        else:
            info.type = tarfile.BLKTYPE if stat.S_ISBLK(st.st_mode) else tarfile.CHRTYPE
            info.devmajor, info.devminor = os.major(st.st_rdev), os.minor(st.st_rdev)
        tar.addfile(info)


# Adds the folder open as ``fd`` (closed here) and all it holds to ``tar`` as ``arcname``.
def _add_folder(tar, fd: int, arcname: str, deep: int) -> None:
    if deep >= _DEEPEST:
        os.close(fd)
        raise Refused(errno.ENAMETOOLONG, "its folders are too deep to copy out", arcname)
    with _Held(fd) as held:
        tar.addfile(tar.gettarinfo(arcname=arcname, fileobj=held))
        for child in sorted(os.listdir(fd)):
            # (One removed since it was listed is left out.)
            with contextlib.suppress(FileNotFoundError):
                _add(tar, fd, child, f"{arcname}/{child}", deep + 1)
