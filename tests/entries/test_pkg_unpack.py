# tests/entries/test_pkg_unpack.py
# Purpose: Checks unpacking a macOS installer package (harness.entries.pkg_unpack, manifest
#   unpack "pkg"): each Payload's files (gzip or pbzx cpio, odc and newc) written into the
#   target with ``strip`` and ``only`` (named before ``strip``; one it holds none of refused),
#   a link inside kept, a hard link kept as a copy (its data on its first name, odc, or its
#   last, newc), and a path or link leading out (by a chain of links too), or a special file,
#   refused; its scripts never read.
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
    n = pkg_unpack.unpack(pkg, tmp_path / "out", strip=1,
                          only=("Editor/Unity", "./Editor/Current", "Editor/Data",
                                "Editor/Unity-copy"))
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


def test_only_names_members_before_strip_and_one_it_holds_none_of_is_refused(tmp_path):
    pkg = tmp_path / "d.pkg"
    pkg.write_bytes(_xar([gzip.compress(_odc([("./Editor/Unity", FILE, b"ELF", 1, 1),
                                              ("./Unity", FILE, b"top", 2, 1)]))]))
    out = tmp_path / "out"
    assert pkg_unpack.unpack(pkg, out, strip=1, only=("Editor/Unity",)) == 1
    assert (out / "Unity").read_bytes() == b"ELF"
    with pytest.raises(pkg_unpack.PkgError, match="none of"):
        pkg_unpack.unpack(pkg, tmp_path / "out2", strip=1, only=("Editor/Nothing",))


def test_a_newc_hard_link_gets_its_data_from_its_last_name(tmp_path):
    pkg = tmp_path / "e.pkg"
    pkg.write_bytes(_xar([gzip.compress(_newc([("first", FILE, b"", 7, 2),
                                               ("second", FILE, b"payload", 7, 2),
                                               ("empty-a", FILE, b"", 8, 2),
                                               ("empty-b", FILE, b"", 8, 2)]))]))
    out = tmp_path / "out"
    assert pkg_unpack.unpack(pkg, out) == 4
    assert (out / "first").read_bytes() == b"payload" == (out / "second").read_bytes()
    assert (out / "empty-a").read_bytes() == b"" == (out / "empty-b").read_bytes()


@pytest.mark.parametrize("last", [("a/b/c/evil", FILE, b"pwned", 4, 1),
                                  ("a/b/c/link", LINK, b"evil", 4, 1),
                                  ("a/b/c/dir", DIR, b"", 4, 1)])
def test_a_chain_of_links_never_carries_a_member_out(tmp_path, last):
    pkg = tmp_path / "f.pkg"
    pkg.write_bytes(_xar([gzip.compress(_odc([("a", DIR, b"", 1, 1),
                                              ("a/b", LINK, b"..", 2, 1),
                                              ("a/b/c", LINK, b"..", 3, 1), last]))]))
    target = tmp_path / "out" / "target"
    with pytest.raises(pkg_unpack.PkgError):
        pkg_unpack.unpack(pkg, target)
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["target"]


def test_a_link_turned_out_by_a_later_link_is_refused(tmp_path):
    pkg = tmp_path / "g.pkg"
    pkg.write_bytes(_xar([gzip.compress(_odc([("L", LINK, b"x/..", 1, 1),
                                              ("x", LINK, b".", 2, 1),
                                              ("L2", LINK, b"L/..", 3, 1)]))]))
    with pytest.raises(pkg_unpack.PkgError, match="leads outside"):
        pkg_unpack.unpack(pkg, tmp_path / "out")
