# harness/custom_entries/archive.py
# Purpose: A custom entry as one file (a zip) to send, save or open, and the unpacking of one
#   somebody else made.
# Used by: harness.custom_entries.sharing.
#
# It holds the entry's own files and nothing else: no date, no owner, no folder names of this
# computer, so the same entry always makes the same file. One that comes in is read as hostile:
# every name is checked before anything is written, only plain files are written, into a new
# folder, and never more than the limits say, whatever the archive claims.

from __future__ import annotations

import io
import stat
import zipfile
import zlib
from pathlib import Path

from harness.custom_entries import folder
from harness.custom_entries.refusals import CustomRefused

SUFFIX = ".haskap-entry"
# The largest archive read: the entry's own limit, and what the zip adds for each file.
MAX_ARCHIVE = folder.MAX_BYTES + (1 << 20)
_CHUNK = 1 << 16


# Returns: The entry in ``where`` as one file's bytes.
# Errors: CustomRefused when the folder is no entry's.
def pack(where: Path) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for i in folder.files(where):
            info = zipfile.ZipInfo(i.rel, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if i.executable else 0o644)) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, folder.read(where, i.rel))
    return out.getvalue()


# Writes the entry in archive ``data`` into the new folder ``dest``.
# Errors: CustomRefused naming the first thing in it that may not be there; nothing it wrote
#   counts then (the caller removes ``dest``).
def unpack(data: bytes, dest: Path) -> None:
    if len(data) > MAX_ARCHIVE:
        raise folder.refused(SUFFIX, "size")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            rows = z.infolist()
            if len(rows) > folder.MAX_FILES:
                raise folder.refused(SUFFIX, "size")
            names = [_checked(i) for i in rows]
            if len({n.casefold() for n in names}) != len(names):
                raise CustomRefused("That file is not a custom entry.")
            Path(dest).mkdir(parents=True, mode=0o700)
            total = 0
            for i, rel in zip(rows, names, strict=True):
                got = bytearray()
                with z.open(i) as f:
                    # (By what comes out, never by the size the archive claims.)
                    while chunk := f.read(_CHUNK):
                        got += chunk
                        total += len(chunk)
                        if len(got) > folder.MAX_FILE or total > folder.MAX_BYTES:
                            raise folder.refused(rel, "size")
                folder.write(dest, rel, bytes(got), bool((i.external_attr >> 16) & 0o100))
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError,
            UnicodeError, ValueError, FileExistsError, NotADirectoryError, IsADirectoryError,
            FileNotFoundError) as exc:
        if isinstance(exc, CustomRefused):
            raise
        raise CustomRefused("That file is not a custom entry.") from exc
    folder.files(dest)


# Returns: The path in the entry of archive member ``i``.
# Errors: CustomRefused for anything but a plain file inside the folder: an absolute path, "..",
#   a link, a device, a folder, an encrypted file or a file a tool leaves behind.
def _checked(i: zipfile.ZipInfo) -> str:
    rel, mode = i.orig_filename, i.external_attr >> 16
    if stat.S_IFMT(mode) not in (0, stat.S_IFREG) or i.flag_bits & 0x1 \
            or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise folder.refused(rel, "link")
    parts = rel.split("/")
    if len(rel) > 400 or not all(folder.name_ok(p) for p in parts):
        raise folder.refused(rel, "name")
    if len(parts) > folder.MAX_DEPTH or any(p in folder.IGNORED for p in parts):
        raise folder.refused(rel, "layout")
    return rel
