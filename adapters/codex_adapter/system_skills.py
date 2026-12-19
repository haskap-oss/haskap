# adapters/codex_adapter/system_skills.py
# Purpose: Puts the pinned Codex's own bundled ("system") skills in place for a run, read-only,
#   exactly as Codex installs them itself. Codex 0.171.0 embeds them (codex-rs/skills/src/
#   lib.rs, SYSTEM_SKILLS_DIR: codex-rs/skills/src/assets/samples) and, at every start,
#   writes them into $CODEX_HOME/skills/.system unless the marker file there holds the
#   fingerprint of the embedded set (install_system_skills). Haskap binds $CODEX_HOME/skills
#   read-only (so no skill can be added to it during a run), where Codex could not write
#   them: Haskap copies them from the pinned source, the same commit the binary is built
#   from, and writes the marker Codex computes (embedded_system_skills_fingerprint, std's
#   DefaultHasher: SipHash-1-3 with zero keys), so Codex finds them installed and reads them
#   as its own. tests/entries/test_codex_skill_roots.py checks the fingerprint against the
#   one the pinned binary wrote, and that a jailed Codex lists these skills.
# Used by: adapters/codex_adapter/runner.py (a run offered no skills of Haskap's).

from __future__ import annotations

import os
import stat
import struct
import sys
from pathlib import Path

from harness.runtime import file_lock

# Where the embedded skills are in the pinned source, and Codex's names for their folder and
# marker (codex-rs/skills/src/lib.rs).
SAMPLES = ("codex-rs", "skills", "src", "assets", "samples")
FOLDER = ".system"
MARKER = ".codex-system-skills.marker"
SALT = "v1"
# Whether the pinned build embeds its text files with CRLF line ends: the official Windows
# builds do (they are built from a checkout whose Git writes text files so, the pinned
# 0.171.0's win32-x64 build among them: every one of its 77 bundled entries is the source's
# with LF made CRLF, a file holding a NUL byte left as it is, as Git decides what is text),
# the Linux and Mac builds do not. Its marker is over the bytes it embeds, so Haskap writes
# and hashes those.
EMBEDDED_CRLF = sys.platform == "win32"

_M = (1 << 64) - 1


def _rotl(x: int, b: int) -> int:
    return ((x << b) | (x >> (64 - b))) & _M


# Returns: SipHash-1-3 of ``data`` with keys (0, 0), as Rust's DefaultHasher::new() hashes
#   the bytes written to it.
def siphash13(data: bytes) -> int:
    v0, v1, v2, v3 = 0x736F6D6570736575, 0x646F72616E646F6D, 0x6C7967656E657261, \
        0x7465646279746573

    def rnd():
        nonlocal v0, v1, v2, v3
        v0 = (v0 + v1) & _M
        v1 = _rotl(v1, 13) ^ v0
        v0 = _rotl(v0, 32)
        v2 = (v2 + v3) & _M
        v3 = _rotl(v3, 16) ^ v2
        v0 = (v0 + v3) & _M
        v3 = _rotl(v3, 21) ^ v0
        v2 = (v2 + v1) & _M
        v1 = _rotl(v1, 17) ^ v2
        v2 = _rotl(v2, 32)

    n = len(data)
    end = n - n % 8
    for i in range(0, end, 8):
        m = struct.unpack_from("<Q", data, i)[0]
        v3 ^= m
        rnd()
        v0 ^= m
    last = ((n & 0xFF) << 56) | int.from_bytes(data[end:], "little")
    v3 ^= last
    rnd()
    v0 ^= last
    v2 ^= 0xFF
    for _ in range(3):
        rnd()
    return v0 ^ v1 ^ v2 ^ v3


# Returns: The samples folder of the pinned source ``source`` (catalog_upstream/codex).
def samples(source: Path) -> Path:
    return Path(source).joinpath(*SAMPLES)


# Returns: ``data`` as the pinned build embeds the file (EMBEDDED_CRLF): a text file's line ends
#   CRLF where it embeds them so, anything else as it is.
def _embedded(data: bytes) -> bytes:
    if not EMBEDDED_CRLF or b"\0" in data[:8000]:
        return data
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


# Returns: ``(relative path, bytes or None for a folder)`` of every entry under ``root``,
#   sorted by path as Codex sorts them.
# Errors: ValueError for a link or anything but a folder or a regular file.
def _entries(root: Path) -> list[tuple[str, bytes | None]]:
    out = []
    for here, dirs, files in os.walk(root, followlinks=False):
        rel = Path(here).relative_to(root)
        for name in (*dirs, *files):
            p = Path(here) / name
            st = os.lstat(p)
            if stat.S_ISDIR(st.st_mode):
                out.append(((rel / name).as_posix(), None))
            elif stat.S_ISREG(st.st_mode):
                out.append(((rel / name).as_posix(), _embedded(p.read_bytes())))
            else:
                raise ValueError(f"{p} in the pinned Codex's bundled skills is not a file")
    return sorted(out, key=lambda e: e[0].encode())


# Returns: The marker Codex writes for the bundled skills under ``root``
#   (embedded_system_skills_fingerprint: each folder's path, each file's path and the hash
#   of its contents, after the salt).
def fingerprint(root: Path) -> str:
    def text(s: str) -> bytes:
        return s.encode() + b"\xff"

    buf = text(SALT)
    for rel, data in _entries(root):
        buf += text(rel)
        if data is None:
            buf += struct.pack("<q", 0)
        else:
            buf += struct.pack("<qQ", 1, siphash13(struct.pack("<Q", len(data)) + data))
    return format(siphash13(buf), "x")


# Puts the bundled skills of the pinned source ``source`` in ``skills``/.system (made afresh),
# with Codex's marker, its files read-only.
# Errors: ValueError when the pinned source has no bundled skills.
def install(source: Path | None, skills: Path) -> Path:
    src = samples(source) if source is not None else None
    if src is None or not src.is_dir():
        raise ValueError("the pinned Codex source (catalog_upstream/codex) is not there to give Codex "
                         "its own bundled skills")
    dest = Path(skills) / FOLDER
    if dest.is_symlink():
        dest.unlink()
    elif dest.exists():
        # (Its files are read-only, which Windows deletes only through file_lock.rmtree.)
        file_lock.rmtree(dest)
    dest.mkdir(parents=True)
    for rel, data in _entries(src):
        p = dest / rel
        if data is None:
            p.mkdir()
        else:
            p.write_bytes(data)
            p.chmod(0o444)
    (dest / MARKER).write_text(fingerprint(src) + "\n", encoding="utf-8")
    return dest
