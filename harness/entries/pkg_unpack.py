# harness/entries/pkg_unpack.py
# Purpose: Unpacks a macOS installer package (.pkg: a xar archive) the way a release download is
#   unpacked (manifest Download unpack "pkg"), never running anything of it: each component's
#   Payload (a gzip-compressed or pbzx/xz-compressed cpio archive, odc or newc) is read as a
#   stream and its files written into the target folder, with the download's ``strip`` and
#   ``only``. Its scripts (preinstall, postinstall), Distribution and Bom are never read. Paths
#   that lead out of the target, absolute paths, device and other special files are refused;
#   a symbolic link is kept only when it leads to a place inside the target (a framework's
#   Versions/Current); a hard link is kept as a copy. Vendors publish some cross-platform
#   modules only as .pkg (Unity's Android, Windows and Mac build support, for every editor).
# Used by: harness.entries.install (_place), tests/entries/test_pkg_unpack.py.

from __future__ import annotations

import gzip
import io
import lzma
import os
import shutil
import struct
import zlib
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

CHUNK = 1 << 20


class PkgError(ValueError):
    pass


# A read-only window of ``length`` bytes from ``offset`` in file ``f``.
class _Window(io.RawIOBase):
    def __init__(self, f, offset: int, length: int) -> None:
        self.f, self.pos, self.end = f, offset, offset + length

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        n = min(len(b), self.end - self.pos)
        if n <= 0:
            return 0
        self.f.seek(self.pos)
        got = self.f.readinto(memoryview(b)[:n])
        self.pos += got or 0
        return got or 0


# Returns: Each Payload of xar archive ``f`` as (its offset, length, encoding), in the order
#   of its table of contents.
# Errors: PkgError when ``f`` is not a xar archive.
def _payloads(f) -> list[tuple[int, int, str]]:
    head = f.read(28)
    if len(head) < 28 or head[:4] != b"xar!":
        raise PkgError("it is not a macOS installer package (no xar header)")
    size, _ver, toc_len, _toc_raw, _alg = struct.unpack(">HHQQI", head[4:28])
    f.seek(size)
    try:
        toc = ElementTree.fromstring(zlib.decompress(f.read(toc_len)))
    except (zlib.error, ElementTree.ParseError) as exc:
        raise PkgError(f"its table of contents cannot be read: {exc}") from exc
    heap = size + toc_len
    out = []
    for node in toc.iter("file"):
        if (node.findtext("name") or "") != "Payload" or node.find("data") is None:
            continue
        data = node.find("data")
        enc = data.find("encoding")
        out.append((heap + int(data.findtext("offset") or 0), int(data.findtext("length") or 0),
                    enc.get("style", "") if enc is not None else ""))
    if not out:
        raise PkgError("it holds no Payload")
    return out


# A stream of pbzx (Apple's chunked xz) as one decompressed byte stream.
class _Pbzx(io.RawIOBase):
    def __init__(self, raw) -> None:
        self.raw, self.buf = raw, b""
        if raw.read(4) != b"pbzx":
            raise PkgError("its Payload is not pbzx")
        raw.read(8)

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self.buf:
            head = self.raw.read(16)
            if len(head) < 16:
                return 0
            _flags, length = struct.unpack(">QQ", head)
            chunk = self.raw.read(length)
            self.buf = (lzma.decompress(chunk) if chunk[:6] == b"\xfd7zXZ\x00" else chunk)
        n = min(len(b), len(self.buf))
        b[:n] = self.buf[:n]
        self.buf = self.buf[n:]
        return n


# Returns: Payload ``window`` decompressed, as a readable stream.
def _decompressed(window: io.RawIOBase):
    buffered = io.BufferedReader(window, CHUNK)
    magic = buffered.peek(6)[:6]
    if magic[:2] == b"\x1f\x8b":
        return gzip.GzipFile(fileobj=buffered)
    if magic[:4] == b"pbzx":
        return io.BufferedReader(_Pbzx(buffered), CHUNK)
    if magic[:6] == b"\xfd7zXZ\x00":
        return lzma.LZMAFile(buffered)
    if magic[:6] in (b"070707", b"070701", b"070702"):
        return buffered
    raise PkgError("its Payload is in a format Haskap does not unpack")


def _exactly(s, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        b = s.read(n - len(out))
        if not b:
            raise PkgError("its Payload ends early")
        out += b
    return bytes(out)


# Yields: (name, mode, size, nlink, (dev, ino)) of each cpio entry of stream ``s``, its data
#   read by the caller (``size`` bytes, then the padding ``pad`` reports).
def _entries(s):
    while True:
        magic = _exactly(s, 6)
        if magic == b"070707":
            h = _exactly(s, 70)
            dev, ino, mode = int(h[0:6], 8), int(h[6:12], 8), int(h[12:18], 8)
            nlink = int(h[30:36], 8)
            namesize, size = int(h[53:59], 8), int(h[59:70], 8)
            name = _exactly(s, namesize).rstrip(b"\0").decode("utf-8", "surrogateescape")
            pad = 0
        elif magic in (b"070701", b"070702"):
            h = _exactly(s, 104)
            f = [int(h[i:i + 8], 16) for i in range(0, 104, 8)]
            ino, mode, nlink, size = f[0], f[1], f[4], f[6]
            dev, namesize = (f[7] << 32) | f[8], f[11]
            name = _exactly(s, namesize).rstrip(b"\0").decode("utf-8", "surrogateescape")
            _exactly(s, (4 - (110 + namesize) % 4) % 4)
            pad = (4 - size % 4) % 4
        else:
            raise PkgError("its Payload is not a cpio archive")
        if name == "TRAILER!!!":
            return
        yield name, mode, size, nlink, (dev, ino), pad


# Returns: Archive path ``name`` with "./" and its first ``strip`` folders left out ("" when
#   nothing is left), or None when it must be refused (absolute, leading out).
def _relative(name: str, strip: int) -> str | None:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts:
        return None
    parts = [x for x in p.parts if x != "."]
    return "/".join(parts[strip:])


# Returns: Whether ``rel`` (before ``strip``) is one of ``only`` or inside one.
def _wanted(rel: str, only: tuple[str, ...]) -> bool:
    parts = PurePosixPath(rel).parts
    return not only or any(parts[:len(PurePosixPath(o).parts)] == PurePosixPath(o).parts
                           for o in only)


# Returns: Whether ``path``, every link on its way followed, is ``target`` or inside it.
def _inside(target: Path, path) -> bool:
    real = os.path.realpath(path)
    return real == str(target) or real.startswith(str(target) + os.sep)


# Refuses ``dest`` (member ``name``) when its folder, every link already made on its way
# followed, is not inside ``target``: a link made by an earlier member never carries a
# later one out.
# Errors: PkgError.
def _check_parent(target: Path, dest: Path, name: str) -> None:
    if not _inside(target, dest.parent):
        raise PkgError(f"it names a path outside its folder (through a link): {name!r}")


# Writes file ``dest`` (member ``name``) with mode ``mode`` from ``size`` bytes of stream
# ``s``, or, with ``copy_of``, as a copy of that file written before; its folder checked
# (_check_parent), and never written through a link at ``dest`` itself.
# Errors: PkgError.
def _write(target: Path, dest: Path, name: str, mode: int, s=None, size: int = 0,
           copy_of: Path | None = None) -> None:
    _check_parent(target, dest, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _check_parent(target, dest, name)
    if dest.is_symlink():
        dest.unlink()
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        if copy_of is not None:
            with open(copy_of, "rb") as src:
                shutil.copyfileobj(src, out, CHUNK)
        else:
            left = size
            while left:
                b = s.read(min(CHUNK, left))
                if not b:
                    raise PkgError("its Payload ends early")
                out.write(b)
                left -= len(b)
        os.fchmod(out.fileno(), (mode & 0o755) | 0o600)


# Unpacks every Payload of package ``pkg`` into ``target``, each path with its first ``strip``
# folders left out and only the members ``only`` names (paths as the package names them,
# before ``strip``; () is all). Every folder, link and file is placed only where the folder
# it goes in, links followed, is inside ``target``, and a link only when it leads inside from
# there. A hard link's data comes on its first name (odc) or its last (newc): a name without
# it waits for the one with it.
# Returns: The number of files written.
# Errors: PkgError for a package that cannot be read, a path or file it refuses, or an
#   ``only`` it holds none of.
def unpack(pkg: Path, target: Path, strip: int = 0, only: tuple[str, ...] = ()) -> int:
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    written = 0
    matched = False
    links: dict[tuple[int, int], Path] = {}
    waiting: dict[tuple[int, int], list[tuple[Path, str, int]]] = {}
    made: list[tuple[Path, str]] = []
    with pkg.open("rb") as f:
        for offset, length, _enc in _payloads(f):
            s = _decompressed(_Window(f, offset, length))
            for name, mode, size, nlink, key, pad in _entries(s):
                rel = _relative(name, strip)
                if rel is None:
                    raise PkgError(f"it names a path outside its folder: {name!r}")
                kind = mode & 0o170000
                if not _wanted(_relative(name, 0), only):
                    _skip(s, size + pad)
                    continue
                matched = True
                if not rel:
                    _skip(s, size + pad)
                    continue
                dest = target / rel
                if target not in dest.parents:
                    raise PkgError(f"it names a path outside its folder: {name!r}")
                if kind == 0o040000:
                    if not _inside(target, dest):
                        raise PkgError(f"it names a path outside its folder (through a link): "
                                       f"{name!r}")
                    dest.mkdir(parents=True, exist_ok=True)
                    _skip(s, size + pad)
                elif kind == 0o120000:
                    link = _exactly(s, size).decode("utf-8", "surrogateescape")
                    _skip(s, pad)
                    _check_parent(target, dest, name)
                    lead = Path(os.path.realpath(dest.parent)) / link
                    if link.startswith("/") or not _inside(target, lead):
                        raise PkgError(f"its link {name!r} leads outside its folder")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    _check_parent(target, dest, name)
                    if dest.is_symlink() or dest.is_file():
                        dest.unlink()
                    elif dest.exists():
                        raise PkgError(f"its link {name!r} is also a folder")
                    dest.symlink_to(link)
                    made.append((dest, name))
                elif kind == 0o100000:
                    if size == 0 and nlink > 1 and key in links:
                        _write(target, dest, name, mode, copy_of=links[key])
                    elif size == 0 and nlink > 1:
                        # newc: its data comes on a later name of the same file.
                        waiting.setdefault(key, []).append((dest, name, mode))
                        _skip(s, pad)
                        continue
                    else:
                        _write(target, dest, name, mode, s, size)
                        if nlink > 1:
                            links[key] = dest
                            for w_dest, w_name, w_mode in waiting.pop(key, ()):
                                _write(target, w_dest, w_name, w_mode, copy_of=dest)
                                written += 1
                    _skip(s, pad)
                    written += 1
                else:
                    raise PkgError(f"it holds a special file, which is refused: {name!r}")
    # A hard link whose every name came without data is an empty file.
    for names in waiting.values():
        for w_dest, w_name, w_mode in names:
            _write(target, w_dest, w_name, w_mode)
            written += 1
    if only and not matched:
        raise PkgError(f"it holds none of {', '.join(only)}")
    # Each link, once all are made, still leads inside (a later link never turns it out).
    for dest, name in made:
        if dest.is_symlink() and not _inside(target, dest):
            raise PkgError(f"its link {name!r} leads outside its folder")
    return written


def _skip(s, n: int) -> None:
    while n > 0:
        b = s.read(min(CHUNK, n))
        if not b:
            raise PkgError("its Payload ends early")
        n -= len(b)
