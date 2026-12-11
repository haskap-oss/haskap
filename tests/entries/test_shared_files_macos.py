# tests/entries/test_shared_files_macos.py
# Purpose: Files shared between installations on a Mac (harness.entries.shared_files): APFS
#   clones, and com.apple.provenance, which macOS puts on every file a process writes, not
#   keeping a file from being shared, while any other extended attribute still does.
# Used by: pytest on macOS (the hard-link cases are in test_shared_files.py, Linux only).

from __future__ import annotations

import ctypes
import os
import sys

import pytest

from harness.entries import shared_files
from tests.entries.test_shared_files import NUMPY, TORCH, _ino, _site, two  # noqa: F401,F811

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")

_real_clone = shared_files._clone  # taken before the `two` fixture stands clones in


def _setxattr(path, name: str, value: bytes) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    rc = libc.setxattr(os.fsencode(str(path)), name.encode(), value, ctypes.c_size_t(len(value)),
                       ctypes.c_uint32(0), ctypes.c_int(0x0001))
    if rc != 0:
        raise OSError(ctypes.get_errno(), f"setxattr {name}")


def test_provenance_alone_is_not_counted_but_another_attribute_is(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(NUMPY)
    _setxattr(f, "com.apple.provenance", b"\x01\x02\x00\x00")
    assert not shared_files._has_xattrs(str(f))
    _setxattr(f, "user.haskap.test", b"x")
    assert shared_files._has_xattrs(str(f))


def test_installations_whose_files_carry_provenance_are_shared_as_clones(two, monkeypatch):  # noqa: F811
    # `two` stands clones in with nothing; here the real clonefile is used.
    monkeypatch.setattr(shared_files, "_clone", _real_clone)
    probe_src, probe_dst = two["toolchains"] / "probe-a", two["toolchains"] / "probe-b"
    probe_src.write_bytes(b"probe")
    if not _real_clone(str(probe_src), str(probe_dst)):
        pytest.skip("this file system makes no clones")
    for p in (probe_src, probe_dst):
        p.unlink()
    for name in ("echo", "talk"):
        for f in (_site(two[name]) / "numpy.py", _site(two[name]) / "torch" / "_C.so"):
            _setxattr(f, "com.apple.provenance", b"\x01\x02\x00\x00")
    report = shared_files.share_all()
    assert report.cloned >= 2 and report.linked == 0
    for rel in ("numpy.py", "torch/_C.so"):
        a, b = _site(two["echo"]) / rel, _site(two["talk"]) / rel
        assert a.read_bytes() == b.read_bytes() and _ino(a) != _ino(b)
    assert (_site(two["echo"]) / "numpy.py").read_bytes() == NUMPY
    assert (_site(two["talk"]) / "torch" / "_C.so").read_bytes() == TORCH

