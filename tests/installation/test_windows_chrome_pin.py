# tests/installation/test_windows_chrome_pin.py
# Purpose: Checks Google Chrome's pin and install on Windows (config/toolchains.yaml browser,
#   win32-x64 and win32-arm64): pinned by the versioned URL, size and sha256 Google's update
#   server gives for its offline installer; its Chrome archive found among the installer's
#   resources and kept as it downloads; the installer never run; nothing installed for a download
#   that is not the pinned one, has no Chrome archive, or holds a program or library that fails
#   the signature check; nothing downloaded when the person's own Chrome passes or nothing is
#   pinned; and the pinned Chrome found, checked, once it is installed.
# Used by: pytest (scripts/run_tests.py collects it). The download, 7-Zip and the signature check
#   are stood in for (tests/native_runtime/test_windows_chrome.py checks the real ones and runs
#   the real Chrome in Windows' sandbox).

from __future__ import annotations

import hashlib
import io
import struct
from pathlib import Path

import pytest
import yaml

from harness.runtime import toolchain_install as ti
from harness.runtime import toolchains, windows_signature
from tests.native_runtime import test_windows_chrome as found
from tests.native_runtime.test_windows_chrome import VERSION, _chrome_at

# The faked Windows PC (its own fixture there): this user's and every user's folders, the
# declaration and the signatures.
pc = found.pc

ROOT = Path(__file__).resolve().parents[2]
BROWSER = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text(encoding="utf-8"))["browser"]


# Returns: A Windows program's bytes whose resources hold ``payload`` as type ``kind``, name
#   ``name``, language 1033 (as Chrome's installer holds CHROME.7Z), its .rsrc section at 0x200.
def _pe(payload: bytes, kind: str = "BN", name: str = "CHROME.7Z") -> bytes:
    def label(text: str) -> bytes:
        return struct.pack("<H", len(text)) + text.encode("utf-16-le")

    kind_at, name_at = 88, 88 + len(label(kind))
    data_at = 128
    rsrc = bytearray(data_at)
    struct.pack_into("<IIHHHH", rsrc, 0, 0, 0, 0, 0, 1, 0)
    struct.pack_into("<II", rsrc, 16, 0x80000000 | kind_at, 0x80000000 | 24)
    struct.pack_into("<IIHHHH", rsrc, 24, 0, 0, 0, 0, 1, 0)
    struct.pack_into("<II", rsrc, 40, 0x80000000 | name_at, 0x80000000 | 48)
    struct.pack_into("<IIHHHH", rsrc, 48, 0, 0, 0, 0, 0, 1)
    struct.pack_into("<II", rsrc, 64, 1033, 72)
    struct.pack_into("<IIII", rsrc, 72, 0x1000 + data_at, len(payload), 0, 0)
    rsrc[kind_at:name_at] = label(kind)
    rsrc[name_at:name_at + len(label(name))] = label(name)
    rsrc += payload
    head = bytearray(0x200)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x40)
    head[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", head, 0x44, 0x8664, 1, 0, 0, 0, 0, 0)
    struct.pack_into("<8sIIIIIIHHI", head, 0x58, b".rsrc", len(rsrc), 0x1000, len(rsrc), 0x200,
                     0, 0, 0, 0, 0)
    return bytes(head + rsrc)


# Google Chrome stable for Windows x64 and ARM64 is pinned at a versioned address of Google's, by
# the size and sha256 Google's update server gives for that package, and what it holds by Google
# LLC's signature (Microsoft's for a library Chrome carries from it).
@pytest.mark.parametrize("tag", ["win32-x64", "win32-arm64"])
def test_windows_chrome_is_pinned_by_googles_own_sha256(tag):
    got = toolchains.resolve(BROWSER, tag)
    assert got["url"].startswith("https://dl.google.com/release2/chrome/")
    assert got["url"].endswith(f"_{got['version']}/{got['version']}_chrome_installer_uncompressed.exe")
    assert len(got["sha256"]) == 64 and int(got["size"]) > 100_000_000
    assert got["signer"] == "Google LLC" and got["binary"] == "Chrome-bin/chrome.exe"
    assert got["also_signed_by"] == ["Microsoft Corporation"]
    assert "install_args" not in got and not toolchains.unavailable(got)
    # Linux's apt route and the Mac's disk image are unchanged.
    assert BROWSER["chrome"] == "google-chrome-stable"
    assert "url" not in toolchains.resolve(BROWSER, "linux-x64")


# The Chrome archive is found among the installer's resources, by its name, and nothing else.
def test_the_chrome_archive_is_found_among_the_installers_resources():
    exe = _pe(b"7z-archive")
    off, size = ti._pe_resource(exe, "CHROME.7Z")
    assert exe[off:off + size] == b"7z-archive"
    assert ti._pe_resource(exe, "SETUP.EXE") is None
    assert ti._pe_resource(b"MZ" + bytes(100), "CHROME.7Z") is None


class _Body(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# An installation of Chrome from stand-ins, on the faked Windows PC ``pc``: the installer ``exe``
# served for the pinned URL (pinned as itself unless ``pin`` names another sha256), 7-Zip writing
# a Chrome-bin folder whose chrome.exe holds what the archive held, and running anything else
# refused (the installer is never run). Returns (the declaration, what 7-Zip was given,
# the URLs fetched).
@pytest.fixture
def stand_ins(pc, monkeypatch):
    def setup(exe: bytes, *, pin: str = ""):
        pc.decl.update(sha256=pin or hashlib.sha256(exe).hexdigest(), size=len(exe))
        monkeypatch.setattr(ti, "install_seven_zip", lambda: Path("7z.exe"))
        fetched = []
        monkeypatch.setattr(ti.urllib.request, "urlopen",
                            lambda url, timeout: (fetched.append(url), _Body(exe))[1])
        monkeypatch.setattr(ti.mirror, "file_url", lambda sha: "")
        monkeypatch.setattr(ti, "_inherit", lambda dest: None)
        unpacked = []

        def seven(argv, writable, readable, what, timeout=3600):
            archive = Path(argv[-1])
            unpacked.append(archive.read_bytes())
            app = Path(writable[0]) / "Chrome-bin"
            (app / VERSION).mkdir(parents=True)
            (app / "chrome.exe").write_bytes(archive.read_bytes())
            for name in ("chrome.dll", "chrome_elf.dll"):
                (app / VERSION / name).write_bytes(b"MZ " + name.encode())

        def never(*a, **k):
            raise AssertionError("Google's installer is never run")

        monkeypatch.setattr(ti, "run_confined", seven)
        monkeypatch.setattr(ti.subprocess, "run", never)
        monkeypatch.setattr(ti.subprocess, "Popen", never)
        return dict(pc.decl), unpacked, fetched

    return setup


# Only the archive is kept and unpacked, the installer never run, every program and library
# checked, the installation marked with the pinned sha256, and then found as this PC's Chrome.
def test_only_its_chrome_archive_is_kept_and_unpacked(pc, stand_ins):
    decl, unpacked, _ = stand_ins(_pe(b"chrome-archive" * 1000))
    said = ti.install_chrome()
    assert unpacked == [b"chrome-archive" * 1000]
    home = ti.windows_chrome_home(decl)
    assert (home / "Chrome-bin" / "chrome.exe").read_bytes() == b"chrome-archive" * 1000
    assert (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == decl["sha256"]
    assert "Google LLC" in said and not list(home.parent.glob(".chrome-*"))
    assert sorted(pc.calls) == ["chrome.dll", "chrome.exe", "chrome_elf.dll"]
    assert ti.resolve_chrome_app() == home / "Chrome-bin" and ti.chrome_installed()
    assert ti.install_chrome().startswith("Google Chrome is installed at")


# A download that is not the pinned one, an installer with no Chrome archive, or a program in it
# not signed by Google installs nothing.
@pytest.mark.parametrize("case", ["other sha256", "no archive", "not Google's", "not accepted"])
def test_nothing_is_installed_unless_it_is_googles_pinned_chrome(pc, stand_ins, case):
    exe = _pe(b"x" * 10, name="SETUP.EXE") if case == "no archive" else _pe(b"x" * 10)
    if case == "not Google's":
        pc.signers["chrome.exe"] = windows_signature.Signer("Evil LLC", "Evil LLC")
    elif case == "not accepted":
        pc.signers["chrome_elf.dll"] = windows_signature.SignatureError("bad digest")
    decl, _, _ = stand_ins(exe, pin="0" * 64 if case == "other sha256" else "")
    with pytest.raises(ti.InstallError):
        ti.install_chrome()
    assert not ti.windows_chrome_home(decl).exists() and not ti.chrome_installed()


# Nothing is downloaded when the person's own Chrome passes its check, or when nothing is pinned
# for this PC.
@pytest.mark.parametrize("case", ["the person's", "unpinned"])
def test_nothing_is_downloaded(pc, stand_ins, case):
    _, unpacked, fetched = stand_ins(_pe(b"x" * 10))
    if case == "the person's":
        mine = _chrome_at(pc.user)
        assert ti.install_chrome() == f"Google Chrome is installed at {mine}"
    else:
        pc.decl["unavailable"] = "config/toolchains.yaml pins no win32-arm64 build of this"
        with pytest.raises(ti.InstallError, match="nothing was downloaded"):
            ti.install_chrome()
    assert fetched == [] and unpacked == []
