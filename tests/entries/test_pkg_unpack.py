# tests/entries/test_pkg_unpack.py
# Purpose: Checks unpacking a macOS installer package (harness.entries.pkg_unpack, manifest
#   unpack "pkg"): each Payload's files (gzip or pbzx cpio, odc and newc) written into the
#   target with ``strip`` and ``only``, a link inside kept, a hard link kept as a copy, and a
#   path or link leading out, or a special file, refused; its scripts never read.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import lzma
import struct
import zlib

import pytest

from harness.entries import pkg_unpack


def _odc(entries) -> bytes:
    out = b""
    for name, mode, data, ino, nlink in entries:
        nm = name.encode() + b"\0"
        out += (b"070707" + b"%06o" % 1 + b"%06o" % ino + b"%06o" % mode + b"%06o" % 0
                + b"%06o" % 0 + b"%06o" % nlink + b"%06o" % 0 + b"%011o" % 0
                + b"%06o" % len(nm) + b"%011o" % len(data) + nm + data)
    nm = b"TRAILER!!!\0"
    return out + b"070707" + b"0" * 42 + b"%011o" % 0 + b"%06o" % len(nm) + b"%011o" % 0 + nm


def _newc(entries) -> bytes:
    out = b""

    def one(name, mode, data, ino, nlink):
        nm = name.encode() + b"\0"
        h = b"070701" + b"".join(b"%08x" % v for v in (ino, mode, 0, 0, nlink, 0, len(data),
                                                         0, 1, 0, 0, len(nm), 0))
        body = h + nm
        body += b"\0" * ((4 - len(body) % 4) % 4)
        return body + data + b"\0" * ((4 - len(data) % 4) % 4)

    for e in entries:
        out += one(*e)
    return out + one("TRAILER!!!", 0, b"", 0, 1)


def _xar(payloads: list[bytes], scripts: bytes = b"#!/bin/sh\nrm -rf /\n") -> bytes:
    heap, files, off = b"", "", 0
    for i, p in enumerate([scripts, *payloads]):
        name = "Scripts" if i == 0 else "Payload"
        files += (f'<file id="{i + 1}"><data><length>{len(p)}</length><offset>{off}</offset>'
                  f'<size>{len(p)}</size><encoding style="application/octet-stream"/></data>'
                  f'<type>file</type><name>{name}</name></file>')
        heap += p
        off += len(p)
    toc = zlib.compress(f'<?xml version="1.0"?><xar><toc>{files}</toc></xar>'.encode())
    return b"xar!" + struct.pack(">HHQQI", 28, 1, len(toc), 0, 1) + toc + heap


def _pbzx(raw: bytes) -> bytes:
    chunk = lzma.compress(raw)
    return b"pbzx" + struct.pack(">Q", 1 << 24) + struct.pack(">QQ", 0, len(chunk)) + chunk


FILE, DIR, LINK = 0o100755, 0o040755, 0o120777


def test_each_payload_is_unpacked_with_strip_and_only(tmp_path):
    a = gzip.compress(_odc([("./Editor", DIR, b"", 1, 1),
                            ("./Editor/Unity", FILE, b"ELF", 2, 2),
                            ("./Editor/Unity-copy", FILE, b"", 2, 2),
                            ("./Editor/Current", LINK, b"Unity", 3, 1),
                            ("./Docs/readme", FILE, b"hi", 4, 1)]))
    b = _pbzx(_newc([("./Editor/Data/x.txt", FILE, b"newc", 5, 1)]))
    pkg = tmp_path / "a.pkg"
    pkg.write_bytes(_xar([a, b]))
    n = pkg_unpack.unpack(pkg, tmp_path / "out", strip=1, only=("Unity", "Current", "Data",
                                                                 "Unity-copy"))
    out = tmp_path / "out"
    assert (out / "Unity").read_bytes() == b"ELF" and (out / "Unity-copy").read_bytes() == b"ELF"
    assert (out / "Current").is_symlink() and (out / "Current").read_bytes() == b"ELF"
    assert (out / "Data/x.txt").read_text() == "newc"
    assert not (out / "readme").exists() and not (out / "Scripts").exists()
    assert n == 3


@pytest.mark.parametrize("entry", [
    ("../escape", FILE, b"x", 1, 1),
    ("/etc/passwd", FILE, b"x", 1, 1),
    ("./out-link", LINK, b"../../etc", 1, 1),
    ("./abs-link", LINK, b"/etc/passwd", 1, 1),
    ("./fifo", 0o010644, b"", 1, 1),
])
def test_what_leads_out_or_is_special_is_refused(tmp_path, entry):
    pkg = tmp_path / "b.pkg"
    pkg.write_bytes(_xar([gzip.compress(_odc([entry]))]))
    with pytest.raises(pkg_unpack.PkgError):
        pkg_unpack.unpack(pkg, tmp_path / "out")


def test_a_file_that_is_not_a_package_is_refused(tmp_path):
    f = tmp_path / "c.pkg"
    f.write_bytes(b"PK\x03\x04 not a xar")
    with pytest.raises(pkg_unpack.PkgError, match="xar"):
        pkg_unpack.unpack(f, tmp_path / "out")
