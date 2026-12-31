# tests/entries/test_release_install.py
# Purpose: Checks the release install method (a project's own published build, pinned by URL
#   and sha256 per platform, plus pinned data files): it installs into a folder named by the
#   pin, marked with what it holds, its program executable and never run; a download whose
#   sha256 differs, an archive holding a path or a link that leads out, a program missing
#   from the download, a platform it is not pinned for and an edited upstream copy are each
#   refused with nothing installed; a zip's chain of links never carries a member out, the
#   marker and the program's mode are never written through a link, and two processes
#   installing one entry take turns. Also checks the manifest's release fields.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No real release is downloaded: a local stand-in serves the files at their URL paths
# (tests/support/release_standin.py) and the install is pointed at it with ``index_url``.

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import time
from pathlib import Path

import pytest
import yaml

from harness.entries import install, manifest, registry, upstream
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.support.release_standin import Releases, tar_gz, zip_bytes

# How a tar's link leading out is refused: by tarfile's filter, as an archive that could not be
# unpacked; on Windows, which makes no link, by install._untar_plain itself, naming the link.
LINK_OUT = "a link that leads out" if sys.platform == "win32" else "could not be unpacked"

BASE = "https://example.org/tool/releases/download/v1"
# A program that would leave a mark if it were ever run (it never is while installing).
PROGRAM = b"#!/bin/sh\ntouch \"$HOME/ran-at-install\"\necho tool 1.0\n"
DATA = b'{"rules": []}\n'


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# The install section of a release manifest whose downloads are ``program`` (a tar.gz for
# this platform) and ``data`` (a plain file).
def _release(program_sha: str, data_sha: str, *, platform_key: str | None = None) -> dict:
    return {"method": "release", "program": "tool-1.0/tool",
            "release": {platform_key or install.platform_key(): {
                "url": f"{BASE}/tool-linux.tar.gz", "sha256": program_sha,
                "unpack": "tar.gz"}},
            "data": [{"url": f"{BASE}/rules.json", "sha256": data_sha, "unpack": "file",
                      "to": "data/rules.json"}]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    archive = tar_gz({"tool-1.0/tool": (PROGRAM, 0o644), "tool-1.0/LICENSE": (b"MIT\n", 0o644)})
    co = tmp_path / "co"
    adapters = co / "adapters"
    (adapters / "echo_agent_adapter").mkdir(parents=True)
    (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "tool.go").write_text("package main\n", encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/example/echo", commit=COMMIT,
                          tag="v1", licence="MIT", imported="2026-11-13")

    def write(install_section: dict):
        data = _m(install=install_section)
        (adapters / "echo_agent_adapter" / "manifest.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        return registry.entries(co)["echo-agent"]

    with Releases(tmp_path / "served") as rel:
        rel.put("/tool/releases/download/v1/tool-linux.tar.gz", archive)
        rel.put("/tool/releases/download/v1/rules.json", DATA)
        yield {"write": write, "rel": rel, "archive": archive, "src": src, "tmp": tmp_path}


def test_installs_the_pinned_release_into_a_folder_named_by_the_pin(world):
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    assert install.installed(entry) is None
    line = install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert dest is not None and dest == install.install_dir(entry)
    assert dest.name == f"{COMMIT[:12]}-{install.lock_sha256(entry)[:12]}"
    assert "checked against its pinned sha256" in line
    prog = install.program(entry, dest)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert prog.read_bytes() == PROGRAM and prog.stat().st_mode & 0o111
    assert (dest / "data" / "rules.json").read_bytes() == DATA
    marker = json.loads((dest / install.MARKER).read_text(encoding="utf-8"))
    assert marker["platform"] == install.platform_key()
    assert marker["downloads"] == [_sha(world["archive"]), _sha(DATA)]
    # Fetched from the stand-in at the pinned URLs' paths, and never run.
    assert world["rel"].requests == ["/tool/releases/download/v1/tool-linux.tar.gz",
                                     "/tool/releases/download/v1/rules.json"]
    assert not (world["tmp"] / "home" / "ran-at-install").exists()
    assert "installed as pinned" in install.install(entry, index_url=world["rel"].url)
    assert len(world["rel"].requests) == 2


def test_a_download_whose_sha256_differs_is_refused_and_nothing_is_installed(world):
    entry = world["write"](_release(_sha(world["archive"]), "0" * 64))
    with pytest.raises(InstallError, match="not the pinned"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    assert not install.install_dir(entry).exists()
    assert list(install.install_dir(entry).parent.iterdir()) == []


@pytest.mark.parametrize("bad", [
    {"files": {"../escape": (b"x", 0o644)}},
    {"files": {"/abs/escape": (b"x", 0o644)}},
    {"links": {"tool-1.0/tool": "/etc/passwd"}},
    {"links": {"tool-1.0/up": "../../.."}},
], ids=["dotdot", "absolute", "link-to-absolute", "link-leading-out"])
def test_a_tar_holding_a_path_or_link_that_leads_out_is_refused(world, bad):
    archive = tar_gz({"tool-1.0/LICENSE": (b"MIT\n", 0o644), **bad.get("files", {})},
                     bad.get("links"))
    world["rel"].put("/tool/releases/download/v1/tool-linux.tar.gz", archive)
    entry = world["write"](_release(_sha(archive), _sha(DATA)))
    with pytest.raises(InstallError):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    assert not (world["tmp"] / "toolchains" / "escape").exists()
    assert not (world["tmp"] / "toolchains" / "entries" / "escape").exists()


@pytest.mark.parametrize("name,mode", [("../escape", 0o100644), ("/abs/escape", 0o100644),
                                       ("tool-1.0/tool", 0o120777)],
                         ids=["dotdot", "absolute", "symlink"])
def test_a_zip_holding_a_path_or_link_that_leads_out_is_refused(world, name, mode):
    archive = zip_bytes({"tool-1.0/LICENSE": (b"MIT\n", 0o100644), name: (b"/etc/passwd", mode)})
    world["rel"].put("/tool/releases/download/v1/tool.zip", archive)
    section = _release(_sha(archive), _sha(DATA))
    rel = section["release"][install.platform_key()]
    rel.update(url=f"{BASE}/tool.zip", unpack="zip")
    entry = world["write"](section)
    with pytest.raises(InstallError, match="not a plain file inside it|a link that leads out"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None


@pytest.mark.parametrize("target", ["../../../outside", "/etc", "../../..", "a/../../../.."])
def test_a_zip_link_leading_out_of_what_it_unpacks_is_refused(world, target):
    archive = zip_bytes({"tool-1.0/LICENSE": (b"MIT\n", 0o100644),
                         "tool-1.0/lib/up": (target.encode(), 0o120777)})
    world["rel"].put("/tool/releases/download/v1/tool.zip", archive)
    section = _release(_sha(archive), _sha(DATA))
    section["release"][install.platform_key()].update(url=f"{BASE}/tool.zip", unpack="zip")
    entry = world["write"](section)
    with pytest.raises(InstallError, match="a link that leads out"):
        install.install(entry, index_url=world["rel"].url)


def test_a_zip_keeps_a_link_that_stays_inside_as_a_mac_app_carries_it(world):
    archive = zip_bytes({"tool-1.0/tool": (PROGRAM, 0o100755),
                         "tool-1.0/F.framework/Versions/A/lib": (b"lib\n", 0o100644),
                         "tool-1.0/F.framework/Versions/Current": (b"A", 0o120777),
                         "tool-1.0/F.framework/lib": (b"Versions/Current/lib", 0o120777)})
    world["rel"].put("/tool/releases/download/v1/tool.zip", archive)
    section = _release(_sha(archive), _sha(DATA))
    section["release"][install.platform_key()].update(url=f"{BASE}/tool.zip", unpack="zip")
    entry = world["write"](section)
    install.install(entry, index_url=world["rel"].url)
    root = install.installed(entry)
    assert root is not None
    link = next(root.rglob("F.framework"))
    assert (link / "Versions" / "Current").is_symlink()
    assert os.readlink(link / "Versions" / "Current") == "A"
    assert (link / "lib").read_text(encoding="utf-8") == "lib\n"


def _inside(root, p) -> bool:
    real, root = os.path.realpath(p), os.path.realpath(root)
    return real == root or real.startswith(root + os.sep)


def test_a_chain_of_zip_links_never_carries_a_member_out(tmp_path):
    archive = zip_bytes({"tool-1.0/tool": (PROGRAM, 0o100755),
                         "tool-1.0/a/readme": (b"hi\n", 0o100644),
                         "tool-1.0/a/b": (b"..", 0o120777),
                         "tool-1.0/a/b/c": (b"..", 0o120777),
                         "tool-1.0/a/b/c/planted": (b"readme", 0o120777)})
    up = tmp_path / "up"
    dest = up / "dest"
    dest.mkdir(parents=True)
    zp = tmp_path / "x.zip"
    zp.write_bytes(archive)
    with pytest.raises(InstallError, match="leads out of it|carries out of it"):
        install._unzip(zp, dest, strip=1)
    assert sorted(p.name for p in up.iterdir()) == ["dest"]
    assert all(_inside(dest, p) for p in dest.rglob("*"))


def test_a_zip_never_makes_the_marker_land_outside_the_installation(world, tmp_path):
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    work = tmp_path / "entries_id" / "tmpXYZ" / "env"
    work.mkdir(parents=True)
    victim = tmp_path / "entries_id" / "victim"
    victim.write_text("ORIGINAL\n", encoding="utf-8")
    zp = tmp_path / "rel.zip"
    zp.write_bytes(zip_bytes({"bin/tool": (PROGRAM, 0o100755), "a/b": (b"..", 0o120777),
                              "a/b/c": (b"..", 0o120777), "a/b/c/d": (b"..", 0o120777),
                              install.MARKER: (b"a/b/c/d/victim", 0o120777)}))
    with pytest.raises(InstallError):
        install._unzip(zp, work)
        install._write_marker(entry, work, {})
    assert victim.read_text(encoding="utf-8") == "ORIGINAL\n"


def test_the_marker_is_never_written_through_a_link(world, tmp_path):
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    work = tmp_path / "work"
    work.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("ORIGINAL\n", encoding="utf-8")
    (work / install.MARKER).symlink_to(victim)
    with pytest.raises(InstallError, match="is a link"):
        install._write_marker(entry, work, {})
    install._note_source(work, "mirror")
    assert victim.read_text(encoding="utf-8") == "ORIGINAL\n"


def test_a_program_is_never_made_executable_through_a_link_leading_out(world, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "tool").write_text("x", encoding="utf-8")
    (outside / "tool").chmod(0o600)
    (work / "bin").symlink_to(outside)
    with pytest.raises(InstallError, match="leads out"):
        install._chmod_inside(work, work / "bin" / "tool", 0o755)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (outside / "tool").stat().st_mode & 0o777 == 0o600


def test_an_installation_waits_for_another_process_installing_the_same_entry(world):
    import threading

    from harness.runtime import file_lock

    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    lock = install.install_dir(entry).parent.parent / f".lock-{entry.id}"
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT)        # another process's hold on it
    file_lock.flock(fd, file_lock.LOCK_EX)
    failed: list[BaseException] = []

    def run():
        try:
            install.install(entry, index_url=world["rel"].url)
        except BaseException as exc:  # noqa: BLE001
            failed.append(exc)

    t = threading.Thread(target=run)
    t.start()
    t.join(3)
    try:
        assert t.is_alive() and install.installed(entry) is None
    finally:
        os.close(fd)
        t.join(30)
    assert not failed and install.installed(entry) == install.install_dir(entry)


def test_an_installation_another_process_finished_meanwhile_is_kept(world, monkeypatch):
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    dest = install.install_dir(entry)
    marker = install._write_marker

    def theirs_first(e, work, fetched):
        marker(e, work, fetched)
        shutil.copytree(work, dest, symlinks=True)       # the other process's rename
        (dest / "theirs").write_text("in use\n", encoding="utf-8")

    monkeypatch.setattr(install, "_write_marker", theirs_first)
    install.install(entry, index_url=world["rel"].url)
    assert (dest / "theirs").read_text(encoding="utf-8") == "in use\n"
    assert install.installed(entry) == dest


def test_a_zip_release_keeps_its_executable_bits(world):
    archive = zip_bytes({"tool-1.0/tool": (PROGRAM, 0o100755),
                         "tool-1.0/README": (b"read me\n", 0o100644)})
    world["rel"].put("/tool/releases/download/v1/tool.zip", archive)
    section = _release(_sha(archive), _sha(DATA))
    section["release"][install.platform_key()].update(url=f"{BASE}/tool.zip", unpack="zip")
    entry = world["write"](section)
    install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert dest is not None
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert install.program(entry, dest).stat().st_mode & 0o111
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert not (dest / "tool-1.0" / "README").stat().st_mode & 0o111


def test_a_download_without_its_program_is_refused(world):
    archive = tar_gz({"tool-1.0/LICENSE": (b"MIT\n", 0o644)})
    world["rel"].put("/tool/releases/download/v1/tool-linux.tar.gz", archive)
    entry = world["write"](_release(_sha(archive), _sha(DATA)))
    with pytest.raises(InstallError, match="holds no tool-1.0/tool"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None


def test_a_platform_it_is_not_pinned_for_is_refused_before_anything_is_fetched(world):
    other = "darwin-arm64" if install.platform_key() != "darwin-arm64" else "linux-x64"
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA), platform_key=other))
    with pytest.raises(InstallError, match="not published for this computer"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    assert world["rel"].requests == []


def test_an_edited_upstream_copy_is_refused_before_anything_is_fetched(world):
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    (world["src"] / "tool.go").write_text("package patched\n", encoding="utf-8")
    with pytest.raises(InstallError, match="changed since it was imported"):
        install.install(entry, index_url=world["rel"].url)
    assert world["rel"].requests == []


def test_another_pinned_download_is_another_installation(world):
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    install.install(entry, index_url=world["rel"].url)
    first = install.install_dir(entry)
    data2 = b'{"rules": [1]}\n'
    world["rel"].put("/tool/releases/download/v1/rules.json", data2)
    moved = world["write"](_release(_sha(world["archive"]), _sha(data2)))
    assert install.install_dir(moved) != first
    assert install.installed(moved) is None
    install.install(moved, index_url=world["rel"].url)
    assert install.installed(moved) == install.install_dir(moved)


def test_a_removed_program_is_not_installed(world):
    entry = world["write"](_release(_sha(world["archive"]), _sha(DATA)))
    install.install(entry, index_url=world["rel"].url)
    install.program(entry, install.install_dir(entry)).unlink()
    assert install.installed(entry) is None


# ------------------------------------------------------------------ the manifest's fields

def _ok() -> dict:
    return _release("a" * 64, "b" * 64, platform_key="linux-x64")


@pytest.mark.parametrize("change,why", [
    (lambda s: s["release"]["linux-x64"].update(url="http://example.org/t.tar.gz"),
     "https URL"),
    (lambda s: s["release"]["linux-x64"].update(sha256="abc"), "sha256"),
    (lambda s: s["release"].update({"plan9-mips": s["release"]["linux-x64"]}),
     "unknown release platforms"),
    (lambda s: s.update(release={}), "needs a download"),
    (lambda s: s.update(program=""), "install.program"),
    (lambda s: s.update(program="../outside"), "install.program"),
    (lambda s: s["data"][0].update(to="../../etc/x"), "'to'"),
    (lambda s: s["data"][0].update(to=""), "'to'"),
    (lambda s: s["data"][0].update(to=".haskap-entry.json"), "'to'"),
], ids=["http", "sha256", "platform", "no-download", "no-program", "program-out", "to-out",
        "file-without-to", "marker"])
def test_a_release_manifest_is_checked(change, why):
    section = _ok()
    change(section)
    with pytest.raises(ValueError, match=why):
        manifest.EntryManifest.model_validate(_m(install=section))


def test_release_fields_belong_to_the_release_method_only():
    with pytest.raises(ValueError, match="for install.method release only"):
        manifest.EntryManifest.model_validate(_m(install={
            "method": "pip-venv", "lockfile": "requirements.lock", "python": "3.12",
            "program": "tool"}))
    assert manifest.EntryManifest.model_validate(_m(install=_ok())).install.program


# ------------------------------------------------------------------ an archive's top folder

def _stripped(world, archive: bytes, *, unpack: str = "tar.gz") -> object:
    name = "tool.zip" if unpack == "zip" else "tool-linux.tar.gz"
    world["rel"].put(f"/tool/releases/download/v1/{name}", archive)
    section = _release(_sha(archive), _sha(DATA))
    section["program"] = "tool"
    section["release"][install.platform_key()].update(url=f"{BASE}/{name}", unpack=unpack,
                                                       strip=1)
    return world["write"](section)


@pytest.mark.parametrize("unpack", ["tar.gz", "zip"])
def test_an_archives_top_folder_can_be_left_out(world, unpack):
    files = {"tool-1.0-x86_64-linux/tool": (PROGRAM, 0o100755),
             "tool-1.0-x86_64-linux/docs/README": (b"read me\n", 0o100644)}
    archive = zip_bytes(files) if unpack == "zip" else tar_gz(
        {k: (v, m & 0o777) for k, (v, m) in files.items()})
    entry = _stripped(world, archive, unpack=unpack)
    install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert dest is not None
    assert (dest / "tool").read_bytes() == PROGRAM
    assert (dest / "docs" / "README").read_bytes() == b"read me\n"
    assert not (dest / "tool-1.0-x86_64-linux").exists()


def test_a_link_that_leads_out_once_its_top_folder_is_left_out_is_refused(world):
    # Inside the archive "top/out" -> "../escape" stays inside; stripped, it would not.
    archive = tar_gz({"top/tool": (PROGRAM, 0o755)}, {"top/out": "../escape"})
    entry = _stripped(world, archive)
    with pytest.raises(InstallError, match=LINK_OUT):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None


@pytest.mark.parametrize("unpack", ["tar.gz", "zip"])
def test_members_of_an_archive_can_be_skipped(world, unpack):
    files = {"tool-1.0-x86_64-linux/tool": (PROGRAM, 0o100755),
             "tool-1.0-x86_64-linux/bin/flang-23": (b"big\n", 0o100755),
             "tool-1.0-x86_64-linux/lib/libMLIRIR.a": (b"big\n", 0o100644),
             "tool-1.0-x86_64-linux/lib/libclang.so": (b"keep\n", 0o100644)}
    archive = zip_bytes(files) if unpack == "zip" else tar_gz(
        {k: (v, m & 0o777) for k, (v, m) in files.items()})
    entry = _stripped(world, archive, unpack=unpack)
    section = entry.manifest.install.model_dump(exclude_defaults=True, mode="json")
    section["release"][install.platform_key()]["skip"] = ["*/bin/flang*", "*/lib/libMLIR*"]
    entry = world["write"](section)
    install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert dest is not None
    assert (dest / "tool").read_bytes() == PROGRAM
    assert (dest / "lib" / "libclang.so").read_bytes() == b"keep\n"
    assert not (dest / "bin" / "flang-23").exists()
    assert not (dest / "lib" / "libMLIRIR.a").exists()


def test_only_an_archive_is_stripped():
    section = _ok()
    section["data"][0]["strip"] = 1
    with pytest.raises(ValueError, match="only an archive's folders can be stripped"):
        manifest.EntryManifest.model_validate(_m(install=section))


# ------------------------------------------------------------------ pinned sizes, data files

def test_a_download_whose_pinned_size_differs_is_refused(world):
    section = _release(_sha(world["archive"]), _sha(DATA))
    section["data"][0]["size"] = len(DATA) + 1
    entry = world["write"](section)
    with pytest.raises(InstallError, match="not the pinned"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    section["data"][0]["size"] = len(DATA) - 1
    entry = world["write"](section)
    with pytest.raises(InstallError, match="larger than its pinned"):
        install.install(entry, index_url=world["rel"].url)
    section["data"][0]["size"] = len(DATA)
    entry = world["write"](section)
    install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is not None


def test_a_pinned_size_moves_the_pin_only_when_it_is_given(world):
    section = _release(_sha(world["archive"]), _sha(DATA))
    bare = install.lock_sha256(world["write"](section))
    section["data"][0]["size"] = len(DATA)
    assert install.lock_sha256(world["write"](section)) != bare


def _env(method: str, **extra) -> dict:
    base = {"method": method, "lockfile": "requirements.lock" if method != "npm-ci"
            else "package-lock.json", **({"python": "3.12"} if method == "pip-venv" else {})}
    return {**base, **extra}


def test_an_environment_may_pin_data_files_beside_it():
    data = [{"url": f"{BASE}/model.onnx", "sha256": "c" * 64, "size": 10, "unpack": "file",
             "to": "assets/model.onnx"}]
    for method in ("pip-venv", "npm-ci"):
        m = manifest.EntryManifest.model_validate(_m(install=_env(method, data=data)))
        assert m.install.data[0].size == 10


@pytest.mark.parametrize("method,to,why", [
    ("binary", "assets/x", "data is for install.method release, pip-venv and npm-ci"),
    ("pip-venv", "venv/bin/python", "installation's own environment"),
    ("npm-ci", "node_modules/x/index.js", "installation's own environment"),
    ("pip-venv", "", "names where it lands"),
], ids=["binary", "into-venv", "into-node-modules", "no-to"])
def test_an_environments_data_files_are_checked(method, to, why):
    data = [{"url": f"{BASE}/rules.tar.gz", "sha256": "c" * 64, "unpack": "tar.gz", "to": to}]
    section = (_env(method, data=data) if method != "binary"
               else {"method": "binary", "toolchain": "codex", "data": data})
    with pytest.raises(ValueError, match=why):
        manifest.EntryManifest.model_validate(_m(install=section))


# ------------------------------------------------------------------ a wheel's build archive

# A wheel (a zip) carrying a build as a tar.gz member, beside its own files.
def _wheel(build: bytes) -> bytes:
    return zip_bytes({"pkg/build.tar.gz": (build, 0o100644), "pkg/__init__.py": (b"", 0o100644),
                      "pkg-1.0.dist-info/RECORD": (b"", 0o100644)})


def _with_member(world, wheel: bytes, **extra) -> registry.Entry:
    world["rel"].put("/tool/releases/download/v1/pkg-1.0-py3-none-any.whl", wheel)
    section = _release(_sha(world["archive"]), _sha(DATA))
    section["data"].append({"url": f"{BASE}/pkg-1.0-py3-none-any.whl", "sha256": _sha(wheel),
                            "unpack": "zip", "member": "pkg/build.tar.gz", "to": "ffmpeg/bin",
                            **extra})
    return world["write"](section)


def test_a_wheels_build_archive_is_unpacked_from_its_member(world):
    build = tar_gz({"ffmpeg": (PROGRAM, 0o755), "ffprobe": (PROGRAM, 0o755),
                    "LICENSE.txt": (b"GPL\n", 0o644), "NOTICES.txt": (b"big\n", 0o644)})
    entry = _with_member(world, _wheel(build), only=["ffmpeg", "ffprobe", "LICENSE.txt"])
    install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert dest is not None
    got = sorted(p.name for p in (dest / "ffmpeg" / "bin").iterdir())
    # Only the chosen members of the build, none of the wheel's own files, nothing left over.
    assert got == ["LICENSE.txt", "ffmpeg", "ffprobe"]
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (dest / "ffmpeg" / "bin" / "ffprobe").stat().st_mode & 0o111
    assert not (dest / "pkg").exists() and not list(dest.glob("**/member"))
    assert not (world["tmp"] / "home" / "ran-at-install").exists()


def test_a_wheels_build_archive_leading_out_or_missing_is_refused(world):
    entry = _with_member(world, _wheel(tar_gz({"ffmpeg": (PROGRAM, 0o755)},
                                              {"evil": "/etc/passwd"})))
    with pytest.raises(InstallError, match=LINK_OUT):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    entry = _with_member(world, zip_bytes({"pkg/other.tar.gz": (b"x", 0o100644)}))
    with pytest.raises(InstallError, match="holds no pkg/build.tar.gz"):
        install.install(entry, index_url=world["rel"].url)
    entry = _with_member(world, _wheel(tar_gz({"ffmpeg": (PROGRAM, 0o755)})), only=["ffprobe"])
    with pytest.raises(InstallError, match="holds none of ffprobe"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None


@pytest.mark.parametrize("unpack,member", [("tar.gz", "pkg/build.tar.gz"),
                                           ("zip", "pkg/build.zip"), ("zip", "../build.tar.xz")])
def test_a_member_is_a_tar_inside_a_zip(unpack, member):
    section = _ok()
    section["data"][0].update(unpack=unpack, member=member, to="ffmpeg")
    with pytest.raises(ValueError, match="member"):
        manifest.EntryManifest.model_validate(_m(install=section))


def test_a_download_moved_to_another_address_keeps_the_pin_but_other_bytes_move_it(world):
    # The pin is the files' content: the same bytes at a new address (Ubuntu's archive
    # superseding a package, a project moving its downloads) are the same installation.
    section = _release(_sha(world["archive"]), _sha(DATA))
    pinned = install.lock_sha256(world["write"](section))
    section["release"][install.platform_key()]["url"] = "https://mirror.example/tool-linux.tar.gz"
    section["data"][0]["url"] = "https://mirror.example/rules.json"
    assert install.lock_sha256(world["write"](section)) == pinned
    section["data"][0]["sha256"] = "0" * 64
    assert install.lock_sha256(world["write"](section)) != pinned


# A source that could not be restored says what git said last (its own reason, such as a path
# too long for Windows), and nothing for a failure that is not git's.
def test_a_restore_refusal_quotes_git():
    import subprocess as sp

    failed = sp.CalledProcessError(128, ["git", "checkout"],
                                   stderr="warning: x\nfatal: cannot create directory: Filename too long\n")
    assert install._git_said(failed) == " (git: fatal: cannot create directory: Filename too long)"
    assert install._git_said(ValueError("fetched another commit")) == ""


# Returns: A tar of the members ``more`` adds, compressed as ``how`` ("gz", "xz", "bz2").
def _packed(how: str, more) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=f"w:{how}") as tar:
        more(tar)
    return out.getvalue()


def _unpacked(archive: bytes, dest: Path) -> None:
    dest.mkdir(parents=True)
    kept = dest.with_name("tool.tar")
    kept.write_bytes(archive)
    install._UNPACK.untar(kept, dest, "", install._how(0, (), (), "tool.tar"))


# Links that each go twice through the one before are followed once each: a small archive cannot keep an
# installation busy without end.
def test_doubled_links_are_unpacked_at_once(tmp_path):
    def links(tar):
        for n in range(60):
            link = tarfile.TarInfo(f"l{n}")
            link.type, link.linkname = tarfile.SYMTYPE, f"l{n - 1}/l{n - 1}" if n else "."
            tar.addfile(link)

    began = time.monotonic()
    _unpacked(_packed("gz", links), tmp_path / "out")
    assert (tmp_path / "out" / "l59").readlink() == Path("l58/l58")
    assert time.monotonic() - began < 5


# A gzip archive made of several gzip files one after the other, zeros after the last, is one archive (as gzip
# and Python read it), however it is cut.
def test_a_gzip_in_several_parts_is_one_archive(tmp_path):
    def files(tar):
        for n in range(30):
            info = tarfile.TarInfo(f"f{n}")
            info.size = 5000
            tar.addfile(info, io.BytesIO(bytes([n]) * 5000))

    plain = gzip.decompress(_packed("gz", files))
    parts = [plain[at:at + 40_000] for at in range(0, len(plain), 40_000)]
    _unpacked(b"".join(map(gzip.compress, parts)) + bytes(700), tmp_path / "out")
    assert {p.name: p.read_bytes() for p in (tmp_path / "out").iterdir()} == {
        f"f{n}": bytes([n]) * 5000 for n in range(30)}


# What follows an archive's own end does not matter, as it does not to tar; an archive damaged inside is
# refused in words Haskap shows, whatever compressed it.
@pytest.mark.parametrize("how", ["gz", "xz", "bz2"])
def test_an_archive_with_a_bad_end_is_unpacked_and_a_damaged_one_refused(tmp_path, how):
    def files(tar):
        for n in range(40):
            info = tarfile.TarInfo(f"f{n}")
            data = hashlib.sha512(str(n).encode()).digest() * 100
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    sound = _packed(how, files)
    _unpacked(sound[:-4] if how != "gz" else sound + b"something else", tmp_path / "out")
    assert len(list((tmp_path / "out").iterdir())) == 40
    with pytest.raises((tarfile.TarError, OSError)):
        _unpacked(sound[:len(sound) // 2], tmp_path / "cut")
    if how != "gz":   # (gzip notices only at its end, which is not read; a download is checked by its sha256)
        with pytest.raises((tarfile.TarError, OSError)):
            _unpacked(sound[:1000] + bytes(200) + sound[1200:], tmp_path / "damaged")
