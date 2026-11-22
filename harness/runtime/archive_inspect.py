# harness/runtime/archive_inspect.py
# Purpose: Lists a ZIP archive's entries and reads a bounded excerpt of one, without extracting anything.
# Used by: harness.agents.archive_tool and harness.haskap_agents.tools (imported), and
#   harness.runtime.archive_reader (run by file path as a confined worker process).
# Looks inside a ZIP archive without extracting it: lists its entries and reads a
# bounded excerpt of one entry. harness.agents.archive_tool uses it to show agents what
# an input archive holds. Standard library only.
# Guarantees enforced here: nothing is extracted or written (entries are read into memory
# in chunks, so an entry name never chooses a path on disk) and nothing is executed (bytes
# are returned as text or a hex head). An entry is never read when its name is unsafe
# (NUL, backslash, drive letter, absolute, '..'), when it is a symbolic link, a folder or
# encrypted, or when it is at least RATIO_FLOOR bytes with a declared ratio above MAX_RATIO.
# Every read stops at its byte cap whatever the entry declares. An archive with more than
# MAX_ENTRIES_TOTAL entries or more than MAX_TOTAL_DECLARED declared bytes is refused.
# Nested archives are opened in memory only up to MAX_NESTED_BYTES and MAX_DEPTH levels.
# Run as a program it lowers its own rlimits first (_limit_self); archive_tool launches it
# under harness.runtime.confine with only a scratch directory writable. Which archive may
# be opened is decided by the caller before this runs (resolve_archive).

from __future__ import annotations

import io
import json
import os
import stat
import sys
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

MAX_ENTRIES_TOTAL = 100_000        # an archive with more is refused outright
MAX_ENTRIES_LISTED = 500           # one listing shows at most this many
MAX_TOTAL_DECLARED = 64 * 1024**3  # what all entries may claim together
MAX_RATIO = 200                    # declared size / compressed size of one entry
RATIO_FLOOR = 1024 * 1024          # entries smaller than this are not judged by ratio
MAX_EXCERPT = 256 * 1024           # the most one read returns
DEFAULT_EXCERPT = 16 * 1024
MAX_NESTED_BYTES = 32 * 1024 * 1024
MAX_DEPTH = 3                      # the outer archive and two levels inside it
NESTED = "!"                       # outer.zip -> entry "inner.zip!data/part.step"
MEMORY_BYTES = 768 * 1024 * 1024
CPU_SECONDS = 30


# A refusal whose message is a sentence the agent can act on.
# A ValueError subclass; every refusal in this module raises it, and main() turns it into
# {"refused": message}.
class ArchiveRefused(ValueError):
    pass


# ------------------------------------------------------------------ names

# Says why an entry name would leave the archive's root.
# Returns: A reason (NUL byte, backslash, drive letter, absolute path, '..' part), or "" when
# the name is safe. Only the name is checked; links are checked by _is_link.
def unsafe_name(name: str) -> str:
    if "\x00" in name:
        return "it contains a NUL byte"
    if "\\" in name:
        return "it uses a backslash"
    if len(name) > 1 and name[1] == ":":
        return "it names a drive"
    p = PurePosixPath(name)
    if p.is_absolute():
        return "it is an absolute path"
    if ".." in p.parts:
        return "it climbs out with '..'"
    return ""


# Returns whether the entry's Unix mode bits (high 16 bits of external_attr) mark a symbolic link.
def _is_link(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF)


# Returns the entry's recorded date as ISO text without a zone, or "" when the stored date is invalid.
def _date(info: zipfile.ZipInfo) -> str:
    try:
        # A ZIP's own local time, as recorded: no zone is stored to convert.
        return datetime(*info.date_time).isoformat(timespec="seconds")  # noqa: DTZ001
    except (TypeError, ValueError):
        return ""


# Returns the entry's declared size divided by its compressed size (a compressed size of 0 counts as 1).
def _ratio(info: zipfile.ZipInfo) -> float:
    return info.file_size / max(1, info.compress_size)


# Says why an entry is not read as a possible decompression bomb.
# Returns: A reason when the declared size is at least RATIO_FLOOR and the ratio is above
# MAX_RATIO, else "". Entries below RATIO_FLOOR are never judged by ratio.
def _bomb(info: zipfile.ZipInfo) -> str:
    if info.file_size >= RATIO_FLOOR and _ratio(info) > MAX_RATIO:
        return (f"it claims {info.file_size:,} bytes from {info.compress_size:,} compressed "
                f"(ratio {_ratio(info):.0f}, above {MAX_RATIO}): a possible zip bomb")
    return ""


# ------------------------------------------------------------------ opening

# Opens a ZIP from a path or a file object and applies the archive-wide caps.
# Returns: The open ZipFile; the caller closes it.
# Errors: ArchiveRefused when it is not a readable ZIP (BadZipFile or OSError), has more than
# MAX_ENTRIES_TOTAL entries, or its entries declare more than MAX_TOTAL_DECLARED bytes
# together (the file is closed before the raise).
def _open_zip(data_or_path) -> zipfile.ZipFile:
    try:
        zf = zipfile.ZipFile(data_or_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveRefused(f"not a readable ZIP archive: {exc}") from exc
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES_TOTAL:
        zf.close()
        raise ArchiveRefused(f"the archive has {len(infos):,} entries, more than the "
                             f"{MAX_ENTRIES_TOTAL:,} Haskap opens")
    declared = sum(i.file_size for i in infos)
    if declared > MAX_TOTAL_DECLARED:
        zf.close()
        raise ArchiveRefused(f"its entries claim {declared:,} bytes together, more than "
                             f"{MAX_TOTAL_DECLARED:,}: a possible zip bomb")
    return zf


# Reads at most limit bytes of an entry, decompressing as a stream in 64 KiB chunks.
# Returns: The bytes read; an entry that declares a false size still yields no more than limit.
# Errors: ArchiveRefused when the entry is encrypted (flag bit 0), uses a compression method
# zipfile cannot decode, or fails to read (BadZipFile, OSError, EOFError, ValueError).
def _read_capped(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    if info.flag_bits & 0x1:
        raise ArchiveRefused(f"{info.filename} is encrypted; it is not read")
    try:
        with zf.open(info) as fh:
            out = bytearray()
            while len(out) < limit:
                chunk = fh.read(min(64 * 1024, limit - len(out)))
                if not chunk:
                    break
                out += chunk
            return bytes(out)
    except NotImplementedError as exc:
        raise ArchiveRefused(f"{info.filename} uses a compression Haskap does not read: "
                             f"{exc}") from exc
    except (zipfile.BadZipFile, OSError, EOFError, ValueError) as exc:
        raise ArchiveRefused(f"{info.filename} could not be read: {exc}") from exc


# Looks up an entry and checks that it may be read.
# Returns: The entry's ZipInfo.
# Errors: ArchiveRefused when the entry is missing, has an unsafe name, is a symbolic link or
# a folder, or looks like a bomb (_bomb). Encryption is checked later by _read_capped.
def _entry(zf: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    try:
        info = zf.getinfo(name)
    except KeyError:
        raise ArchiveRefused(f"there is no entry {name!r} in the archive; list it to see "
                             "the names") from None
    why = unsafe_name(info.filename)
    if why:
        raise ArchiveRefused(f"{info.filename!r} is not read: {why}, outside the archive's root")
    if _is_link(info):
        raise ArchiveRefused(f"{info.filename!r} is a symbolic link; links are not followed")
    if info.is_dir():
        raise ArchiveRefused(f"{info.filename!r} is a folder; list it instead")
    bomb = _bomb(info)
    if bomb:
        raise ArchiveRefused(f"{info.filename!r} is not read: {bomb}")
    return info


# Opens each nested archive named in chain, in order, starting inside zf.
# Inputs: chain is the list of entry names to walk through (outer to inner); may be empty.
# Returns: (innermost ZipFile, names walked). With an empty chain, (zf, []).
# Errors: ArchiveRefused when the walk would exceed MAX_DEPTH levels including the outer
# archive, when a nested entry declares or actually has more than MAX_NESTED_BYTES, and
# through _entry, _read_capped and _open_zip for each level.
# Each nested archive is read fully into memory (capped at MAX_NESTED_BYTES + 1 bytes to
# detect an entry larger than declared). Each intermediate archive is closed once the next
# one is open, and the nested one open when an error is raised is closed; the caller closes
# the innermost one it gets back (when it is not zf).
def _descend(zf: zipfile.ZipFile, chain: list[str]) -> tuple[zipfile.ZipFile, list[str]]:
    walked: list[str] = []
    opened: zipfile.ZipFile | None = None
    try:
        for name in chain:
            if len(walked) + 2 > MAX_DEPTH:
                raise ArchiveRefused(f"archives nested more than {MAX_DEPTH - 1} levels deep "
                                     "are not opened")
            info = _entry(zf, name)
            if info.file_size > MAX_NESTED_BYTES:
                raise ArchiveRefused(f"the nested archive {name!r} is {info.file_size:,} "
                                     f"bytes; nested archives are opened up to "
                                     f"{MAX_NESTED_BYTES:,}")
            data = _read_capped(zf, info, MAX_NESTED_BYTES + 1)
            if len(data) > MAX_NESTED_BYTES:
                raise ArchiveRefused(f"the nested archive {name!r} is larger than it claims; "
                                     "not opened")
            nxt = _open_zip(io.BytesIO(data))
            if opened is not None:
                opened.close()
            zf = opened = nxt
            walked.append(name)
    except BaseException:
        if opened is not None:
            opened.close()
        raise
    return zf, walked


# ------------------------------------------------------------------ the two operations

# Lists an archive's entries, or those of a nested archive.
# Inputs: entry is "" for the outer archive, or a "!"-separated chain such as
# inner.zip!deeper.zip; limit is clamped to 1..MAX_ENTRIES_LISTED.
# Returns: A dict with archive, inside (names walked), count, shown, total declared size,
# total compressed size and entries (name, size, compressed, date, folder, and flags when
# an entry has an unsafe name, is a link, is encrypted, may be a bomb or ends in .zip).
# Errors: ArchiveRefused through _open_zip and _descend; ValueError when limit is not an int.
def list_entries(path: str | Path, entry: str = "", limit: int = MAX_ENTRIES_LISTED) -> dict:
    limit = max(1, min(int(limit or MAX_ENTRIES_LISTED), MAX_ENTRIES_LISTED))
    with _open_zip(path) as outer:
        zf, walked = _descend(outer, [p for p in entry.split(NESTED) if p]) if entry else (outer, [])
        try:
            infos = zf.infolist()
            rows = []
            for info in infos[:limit]:
                flags = [f for f in (
                    unsafe_name(info.filename) and "unsafe name: " + unsafe_name(info.filename),
                    "symbolic link" if _is_link(info) else "",
                    "encrypted" if info.flag_bits & 0x1 else "",
                    _bomb(info) and "possible zip bomb",
                    "nested archive" if info.filename.lower().endswith(".zip") else "") if f]
                rows.append({"name": info.filename, "size": info.file_size,
                             "compressed": info.compress_size, "date": _date(info),
                             "folder": info.is_dir(), **({"flags": flags} if flags else {})})
            return {"archive": str(path), "inside": walked, "count": len(infos),
                    "shown": len(rows), "size": sum(i.file_size for i in infos),
                    "compressed": sum(i.compress_size for i in infos), "entries": rows}
        finally:
            if zf is not outer:
                zf.close()


# Returns whether the first 8 KiB look binary: a NUL byte, or not valid UTF-8 and
# under 85% printable ASCII. A UTF-8 error only in the last 4 bytes counts as text.
def _looks_binary(data: bytes) -> bool:
    head = data[:8192]
    if b"\x00" in head:
        return True
    if not head:
        return False
    try:
        head.decode("utf-8")
        return False
    except UnicodeDecodeError as exc:
        # Cut in the middle of a character at the end is still text.
        if exc.start >= len(head) - 4:
            return False
    printable = sum(1 for b in head if 32 <= b < 127 or b in (9, 10, 13))
    return printable / len(head) < 0.85


# Reads the first max_bytes of one entry.
# Inputs: entry names the entry, with "!" separating nested archives (inner.zip!part.step);
# max_bytes is clamped to 1..MAX_EXCERPT.
# Returns: A dict with archive, inside, entry, size, compressed, date, read (bytes read),
# complete (read >= declared size), binary, and text (UTF-8 with replacement) or head_hex
# (the first 64 bytes) when binary.
# Errors: ArchiveRefused when entry is empty or only "!" separators, and through _open_zip,
# _descend, _entry and _read_capped.
def read_entry(path: str | Path, entry: str, max_bytes: int = DEFAULT_EXCERPT) -> dict:
    parts = [p for p in (entry or "").split(NESTED) if p]
    if not parts:
        raise ArchiveRefused("name the entry to read (list the archive to see its entries)")
    max_bytes = max(1, min(int(max_bytes or DEFAULT_EXCERPT), MAX_EXCERPT))
    with _open_zip(path) as outer:
        zf, walked = _descend(outer, parts[:-1])
        try:
            info = _entry(zf, parts[-1])
            data = _read_capped(zf, info, max_bytes)
        finally:
            if zf is not outer:
                zf.close()
    out = {"archive": str(path), "inside": walked, "entry": info.filename,
           "size": info.file_size, "compressed": info.compress_size, "date": _date(info),
           "read": len(data), "complete": len(data) >= info.file_size}
    if _looks_binary(data):
        return {**out, "binary": True, "head_hex": data[:64].hex(" ")}
    return {**out, "binary": False, "text": data.decode("utf-8", "replace")}


# Resolves the archive path a tool call names to a file inside root.
# Inputs: raw is the path from the tool call (relative to root or absolute inside it, ~ is
# expanded); root is the repository or the agent's copy of it.
# Returns: The resolved absolute path (symbolic links followed).
# Errors: ArchiveRefused when the resolved path is outside root (through '..' or a link:
# harness.runtime.tool_paths.in_copy, whose sentence says what is accepted) or is not a
# regular file (an empty raw names root itself, which is refused as not a file).
# The check is made once, at call time; the worker opens the path later.
def resolve_archive(raw: str, root: Path) -> Path:
    from harness.runtime.tool_paths import in_copy

    root = Path(root).resolve()
    rel = in_copy(root, str(Path(raw).expanduser()) if raw else "", what="The archive",
                  example="inputs/parts.zip")
    if rel.startswith("!"):
        raise ArchiveRefused(rel[1:])
    p = (root / rel).resolve()
    if not p.is_file():
        raise ArchiveRefused(f"{raw} is not a file in the repository")
    return p


# Formats a list_entries or read_entry result as the text the agent reads.
# Returns: For a listing, a summary line and one tab-separated row per entry; for a read,
# a summary line and the text or the hex head.
def render(result: dict) -> str:
    where = result["archive"] + "".join(f" ! {w}" for w in result.get("inside") or [])
    if "entries" in result:
        lines = [f"{where}: {result['count']} entr{'y' if result['count'] == 1 else 'ies'}, "
                 f"{result['size']:,} bytes ({result['compressed']:,} compressed)"
                 + (f"; the first {result['shown']} are listed" if result["shown"] < result["count"]
                    else "") + ".", "size\tcompressed\tdate\tname"]
        for e in result["entries"]:
            lines.append(f"{e['size']}\t{e['compressed']}\t{e['date']}\t{e['name']}"
                         + (f"\t[{'; '.join(e['flags'])}]" if e.get("flags") else ""))
        return "\n".join(lines)
    head = (f"{where} ! {result['entry']}: {result['size']:,} bytes, read "
            f"{result['read']:,}" + ("" if result["complete"] else " (an excerpt)") + ".")
    if result["binary"]:
        return head + " It is binary; the first bytes are:\n" + result["head_hex"]
    return head + "\n" + result["text"]


# ------------------------------------------------------------------ as a confined program

# Lowers this process's rlimits before anything is read: address space to MEMORY_BYTES,
# CPU time to CPU_SECONDS, file size to 0 (no file can grow) and process count to 0 (no new
# processes for this user, unless privileged). Soft and hard limits are both set, so they
# cannot be raised again.
# Side effects: Changes the current process's resource limits.
# A limit the system refuses (ValueError or OSError) is skipped silently: this fails open
# for that limit, and the confinement applied by the caller still holds.
def _limit_self() -> None:
    import resource

    for which, value in ((resource.RLIMIT_AS, MEMORY_BYTES), (resource.RLIMIT_CPU, CPU_SECONDS),
                         (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_NPROC, 0)):
        try:
            _soft, hard = resource.getrlimit(which)
            v = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(which, (v, v))
        except (ValueError, OSError):
            pass


# Answers one request when run as a program: archive_inspect.py REQUEST_JSON.
# Inputs: argv[1] is JSON with command ("read", anything else lists), path, entry and max_bytes.
# Returns: 0 always. The answer goes to stdout as JSON: {"result": ...} or {"refused": reason}.
# Side effects: Lowers this process's rlimits first (_limit_self); writes to stdout.
# Every exception, including MemoryError, a missing argument and bad JSON, becomes a
# {"refused"} answer.
def main(argv: list[str]) -> int:
    _limit_self()
    try:
        req = json.loads(argv[1])
        if req.get("command") == "read":
            res = read_entry(req["path"], str(req.get("entry") or ""),
                             int(req.get("max_bytes") or DEFAULT_EXCERPT))
        else:
            res = list_entries(req["path"], str(req.get("entry") or ""))
        out = {"result": res}
    except ArchiveRefused as exc:
        out = {"refused": str(exc)}
    except MemoryError:
        out = {"refused": "reading it needed more memory than allowed; not read"}
    except Exception as exc:  # noqa: BLE001 - every request gets an answer
        out = {"refused": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main(sys.argv))
