# tests/entries/test_install_pack_parts.py
# Purpose: Checks the install parts a pack with programs of its own uses: a download that is a
#   tar archive of Debian packages (Download.debs: each package's data only, never its scripts),
#   Node packages from the adapter's own lock (install.node_packages, found by require() through
#   its Node's global folder), tools on some platforms only (pack.platform_tools), settings on
#   some platforms only (pack.platform_env), and the one path a pack's env may set
#   (Playwright's browsers folder, inside its installation).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import os
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from harness.entries import install, manifest


def _tar(members: dict[str, bytes], mode: str = "w:gz") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith("soffice") else 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _deb(files: dict[str, bytes]) -> bytes:
    def member(name: str, data: bytes) -> bytes:
        head = f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode()
        return head + data + (b"\n" if len(data) % 2 else b"")

    data = _tar(files)
    return b"!<arch>\n" + member("debian-binary", b"2.0\n") \
        + member("control.tar.gz", _tar({"./postinst": b"#!/bin/sh\nrm -rf /\n"})) \
        + member("data.tar.gz", data)


def test_a_tar_of_debian_packages_is_unpacked_from_their_data_alone(tmp_path):
    got = tmp_path / "set.tar.gz"
    got.write_bytes(_tar({
        "Office_1/DEBS/core.deb": _deb({"./opt/office1/program/soffice": b"#!/bin/sh\n"}),
        "Office_1/DEBS/writer.deb": _deb({"./opt/office1/program/libwriter.so": b"ELF",
                                          "./usr/share/applications/x.desktop": b"[x]"}),
        "Office_1/readmes/README": b"read me"}))
    d = manifest.Download(url="https://example.org/set.tar.gz", sha256="0" * 64,
                          unpack="tar.gz", to="office", strip=2, only=("opt/office1",),
                          debs=True)
    install._place(d, got, tmp_path / "work")
    out = tmp_path / "work" / "office"
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == [
        "program/libwriter.so", "program/soffice"]
    assert not list((tmp_path / "work").rglob("postinst"))
    with pytest.raises(ValueError, match="debs"):
        manifest.Download(url="https://example.org/x.zip", sha256="0" * 64, unpack="zip",
                          debs=True)
    empty = tmp_path / "empty.tar.gz"
    empty.write_bytes(_tar({"README": b"x"}))
    with pytest.raises(install.InstallError, match="no Debian package"):
        install._place(d, empty, tmp_path / "work2")


# Two such archives unpacked at the same time beside each other, also where something was left by an unpacking that was
# stopped: each holds its own files, and nothing is left between them.
def test_packages_unpacked_at_the_same_time_do_not_meet(tmp_path):
    work = tmp_path / "work"
    (work / f".package-{os.getpid()}.deb").mkdir(parents=True)
    got, held = [], []
    for k in range(4):
        held.append({f"f{n}": bytes([65 + k]) * (90_000 + n) for n in range(40)})
        got.append(tmp_path / f"set{k}.tar.gz")
        got[k].write_bytes(_tar({f"{name}.deb": _deb({f"./{name}": data}) for name, data in held[k].items()}))

    def place(k: int) -> dict[str, bytes]:
        d = manifest.Download(url="https://example.org/set.tar.gz", sha256="0" * 64, unpack="tar.gz", to=f"to{k}", debs=True)
        install._place(d, got[k], work)
        return {p.name: p.read_bytes() for p in (work / f"to{k}").iterdir()}

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(place, range(4))) == held
    assert sorted(p.name for p in work.iterdir()) == [f".package-{os.getpid()}.deb", "to0", "to1", "to2", "to3"]


def test_node_packages_are_an_adapter_lock_for_an_environment_or_a_release():
    base = {"method": "pip-venv", "lockfile": "requirements.lock", "python": "3.12"}
    assert manifest.Install(**base, node_packages="package-lock.json").node_packages
    for bad, why in (({"node_packages": "deps.json"}, "package-lock.json"),
                     ({"node_packages": "../package-lock.json"}, ""),):
        with pytest.raises(ValueError, match=why):
            manifest.Install(**base, **bad)
    with pytest.raises(ValueError, match="pip-venv and release only"):
        manifest.Install(method="npm-ci", lockfile="package-lock.json",
                         node_packages="package-lock.json")


def test_its_node_finds_them_through_its_global_folder(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    work = tmp_path / "work"
    # Its own Node where this platform's build keeps it (node/node.exe on Windows).
    (work / install.PINNED_NODE).parent.mkdir(parents=True)
    (work / install.PINNED_NODE).write_text("", encoding="utf-8")
    adapter = tmp_path / "adapter"
    adapter.mkdir()
    (adapter / "package.json").write_text("{}", encoding="utf-8")
    (adapter / "package-lock.json").write_text("{}", encoding="utf-8")

    class E:
        adapter_dir = adapter

        class manifest:
            name = "Demo"

            class install:
                node_packages = "package-lock.json"

    calls = []

    class Proc:
        returncode = 0
        stderr = ""

    def fake_ci(dest, node_bin, tmp, optional=False):
        calls.append((dest, optional))
        (dest / "node_modules" / "docx").mkdir(parents=True)
        return Proc()

    monkeypatch.setattr(toolchains, "node", lambda: {"bin": "/pinned/node"})
    monkeypatch.setattr(install, "npm_ci", fake_ci)
    install._adapter_node_packages(E, work, tmp_path)
    assert calls == [(work / install.NODE_PACKAGES, True)]
    link = work / install.NODE_GLOBAL
    if sys.platform == "win32":
        # Windows makes no link without a privilege: a copy of the packages, in Node's global
        # folder there too (node.exe's own folder is its prefix).
        assert not link.is_symlink() and (link / "docx").is_dir()
        return
    assert link.is_symlink() and (link / "docx").is_dir()
    assert Path(link.readlink()) == Path("..", "..", "node-packages", "node_modules")


def test_platform_tools_name_known_platforms_and_commands_of_their_own():
    pack = {"hosts": ["claude-code"], "brief": "brief.md", "tools": {"node": "node/bin/node"}}
    ok = manifest.Pack(**pack, platform_tools={"linux-x64": {"soffice": "lo/program/soffice"}})
    assert ok.tier == "R1"
    for bad in ({"plan9": {"soffice": "x"}}, {"linux-x64": {"node": "x"}},
                {"linux-x64": {"soffice": "/opt/x"}}):
        with pytest.raises(ValueError):
            manifest.Pack(**pack, platform_tools=bad)


def test_a_packs_env_sets_a_path_only_into_its_own_installation():
    pack = {"hosts": ["claude-code"], "brief": "brief.md"}
    manifest.Pack(**pack, env={"PLAYWRIGHT_BROWSERS_PATH": "{install}/browsers"})
    for bad in ({"PLAYWRIGHT_BROWSERS_PATH": "/home/me/.cache"},
                {"NODE_PATH": "{install}/node_modules"}):
        with pytest.raises(ValueError, match="may not set"):
            manifest.Pack(**pack, env=bad)



# A setting on one platform alone is over env's there and nowhere else, and is checked as env's.
def test_a_packs_platform_env_is_its_platforms_alone_and_checked_the_same():
    pack = {"hosts": ["claude-code"], "brief": "brief.md", "env": {"A_SWITCH": "1", "B": "x"}}
    ok = manifest.Pack(**pack, platform_env={"windows-x64": {"B": "y", "C_NAME": "python"}})
    assert ok.env_on("windows-x64") == {"A_SWITCH": "1", "B": "y", "C_NAME": "python"}
    assert ok.env_on("linux-x64") == {"A_SWITCH": "1", "B": "x"}
    with pytest.raises(ValueError, match="platforms Haskap has not"):
        manifest.Pack(**pack, platform_env={"plan9": {"B": "y"}})
    for bad in ({"windows-x64": {"PATH": "C:/x"}}, {"windows-x64": {"HTTPS_PROXY": "x"}}):
        with pytest.raises(ValueError, match="may not set"):
            manifest.Pack(**pack, platform_env=bad)

def test_no_chain_of_links_carries_a_tar_member_out(tmp_path):
    # What got past tarfile's own filter before its patch releases (CVE-2025-4517, CVE-2025-4138): a path so long that
    # its links are no longer followed, and a link whose name is changed after it was checked.
    long = "d" * 247
    archive = tmp_path / "a.tar"
    with tarfile.open(archive, "w") as tar:
        def add(name, kind, to=""):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, to
            tar.addfile(info)

        at = ""
        for step in "abcdefghijklmnop":
            add(at + long, tarfile.DIRTYPE)
            add(at + step, tarfile.SYMTYPE, long)
            at += step + "/"
        add(at + "l" * 254, tarfile.SYMTYPE, "../" * 16)
        add("escape", tarfile.SYMTYPE, at + "l" * 254 + "/../../out")
        add("escape/new", tarfile.DIRTYPE)
    (tmp_path / "in" / "here").mkdir(parents=True)
    with pytest.raises((tarfile.TarError, OSError)):
        install._UNPACK.untar(archive, tmp_path / "in" / "here", "",
                              install._how(0, (), (), archive.name))
    assert not (tmp_path / "in" / "out").exists() and not (tmp_path / "out").exists()
