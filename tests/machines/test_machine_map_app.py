# tests/machines/test_machine_map_app.py
# Purpose: The program the map of the machines is drawn with (harness.machines.map_app): installed
#   only as pinned, from Haskap's mirror when its own address fails, its failure told in plain
#   words and tried again; at one pin with its source in system_upstream/ and with the catalog
#   entry of the same project; and an id kept in two folders only at one commit.
# Used by: scripts/run_tests.py.

from __future__ import annotations

import hashlib
import io
import time
import urllib.error
import zipfile
from pathlib import Path

import pytest

from harness.entries import registry, upstream
from harness.machines import map_app
from harness.runtime import toolchain_install, toolchains

ROOT = Path(__file__).resolve().parents[2]


# Returns: A zip of ``files`` ({name: bytes}) as its bytes.
def _zip(files: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


# Pins a small build of the test's own and serves it: ``served[url]`` is the bytes at url (none: no
# connection). Returns: (served, the pin).
@pytest.fixture
def build(tmp_path, monkeypatch):
    data = _zip({"hd/index.html": b"<html>", "hd/LICENSE": b"MIT", "hd/js/editor.js": b"x" * 100,
                 "hd/js/editor.js.br": b"b", "hd/js/editor.js.gz": b"g", "hd/js/editor.js.map": b"m"})
    decl = {"name": "Homelab Diagram", "version": "v1", "url": "https://example.test/web.zip",
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "folder": "hd"}
    served = {decl["url"]: data}

    # Stands in for urllib's urlopen.
    def urlopen(url, timeout=0):
        if url not in served:
            raise urllib.error.URLError("no route")
        return io.BytesIO(served[url])

    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "tc"))
    monkeypatch.setattr(map_app, "declared", lambda: decl)
    monkeypatch.setattr("harness.voice.install.urllib.request.urlopen", urlopen)
    monkeypatch.setattr("harness.runtime.mirror.file_url", lambda sha: "")
    map_app._INSTALL.clear()
    yield served, decl
    map_app._INSTALL.clear()


# Waits until the background install has ended. Returns: its state.
def _ended() -> dict:
    for _ in range(200):
        if map_app.state()["state"] != "installing":
            break
        time.sleep(0.02)
    return map_app.state()


def test_the_pinned_build_is_installed_without_its_server_copies(build):
    served, decl = build
    assert map_app.find() is None and map_app.state()["state"] == "not_installed"
    seen = []
    assert "sha256 checked" in map_app.install(progress=seen.append)
    home = map_app.find()
    assert {p.name for p in home.rglob("*") if p.is_file()} == {
        "index.html", "LICENSE", "editor.js", toolchains.MARKER, toolchain_install.FETCHED_FROM}
    assert (home / "LICENSE").read_bytes() == b"MIT" and seen[-1] == decl["size"]
    served.clear()                                # nothing is fetched once it is there
    assert "is installed at" in map_app.install()
    assert map_app.start_install()["state"] == "ready"


def test_another_file_is_never_installed(build):
    from harness.runtime.toolchain_install import InstallError

    served, decl = build
    served[decl["url"]] = _zip({"hd/index.html": b"changed"})
    with pytest.raises(InstallError):
        map_app.install()
    assert map_app.find() is None and not list(map_app.home_dir().parent.glob("machine-map-*"))


def test_the_mirror_s_copy_is_used_when_the_release_is_gone(build, monkeypatch):
    served, decl = build
    monkeypatch.setattr("harness.runtime.mirror.file_url", lambda sha: f"https://mirror.test/{sha}")
    served[f"https://mirror.test/{decl['sha256']}"] = served.pop(decl["url"])
    map_app.install()
    assert map_app.find() is not None


def test_a_failed_download_says_so_and_can_be_tried_again(build):
    served, decl = build
    data = served.pop(decl["url"])
    map_app.start_install()
    failed = _ended()
    assert failed["state"] == "failed" and "internet connection" in failed["error"]
    served[decl["url"]] = data
    map_app.start_install()
    assert _ended()["state"] == "ready"


def test_a_build_that_climbs_out_is_refused(build):
    from harness.runtime.toolchain_install import InstallError

    served, decl = build
    data = _zip({"hd/index.html": b"<html>", "../out.txt": b"no"})
    served[decl["url"]] = data
    decl.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
    with pytest.raises(InstallError):
        map_app.install()


# The build, its source and the catalog entry are one release of one project.
def test_the_map_its_source_and_the_entry_are_one_pin():
    decl = toolchains.declared()["machine_map"]
    entry = registry.entries()["homelab-diagram"].manifest.upstream
    ours = upstream.read_record(ROOT / upstream.SYSTEM / "homelab-diagram")
    theirs = upstream.read_record(ROOT / upstream.CATALOG / "homelab-diagram")
    assert decl["version"] == entry.tag == ours["tag"] == theirs["tag"]
    assert entry.commit == ours["commit"] == theirs["commit"] and entry.repo == ours["repo"]
    assert f"/releases/download/{decl['version']}/" in decl["url"] and decl["url"].startswith(entry.repo)
    assert "LICENSE" in ours["paths"] and decl["licence"] == entry.licence == ours["licence"]


def test_an_id_is_kept_in_two_folders_only_at_one_commit(tmp_path, monkeypatch):
    from scripts import upstream_import as imp

    monkeypatch.setattr(imp, "ROOT", tmp_path)
    at = tmp_path / upstream.CATALOG / "demo"
    at.mkdir(parents=True)
    (at / "LICENSE").write_text("MIT", encoding="utf-8")
    upstream.write_record(at, repo="https://x.test/demo", commit="a" * 40, tag="", licence="MIT",
                          imported="2026-12-24", paths=[])
    assert imp._taken("demo", upstream.SYSTEM, "https://x.test/demo", "a" * 40) == ""
    assert "one id names one pinned source" in imp._taken("demo", upstream.SYSTEM, "https://x.test/demo", "b" * 40)
    assert imp._taken("demo", upstream.NONFREE, "https://x.test/demo", "a" * 40)
    assert imp._taken("other", upstream.SYSTEM, "https://x.test/other", "a" * 40) == ""
