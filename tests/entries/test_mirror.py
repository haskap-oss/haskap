# tests/entries/test_mirror.py
# Purpose: Checks Haskap's mirror of pinned upstream code and release files
#   (scripts/build_mirror.py) and the installers' fallback to it (harness.runtime.mirror,
#   harness.entries.upstream.fetch, harness.entries.install._fetch,
#   harness.runtime.toolchain_install): a mirror built for two small stand-in entries keeps
#   each pinned commit with its original id, authors and history under an annotated tag
#   that names its repository and claims no authorship; a non-redistributable file is
#   recorded with its reason and never copied; an install uses the original while it is
#   there, the mirror only once the original is gone (and records which), and refuses a
#   tampered mirror file by its pinned sha256. Also the licence decisions on real URLs and
#   the dry run, which writes nothing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing here touches the internet: the upstream repositories are local git repositories,
# the release host and the mirror are tests/support/release_standin.py serving local folders.

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from harness.entries import install, registry, upstream
from harness.runtime import mirror, toolchain_install, toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import InstallError
from scripts import build_mirror
from tests.entries.test_manifest_and_registry import _m
from tests.support.release_standin import Releases, tar_gz

PROGRAM = b"#!/bin/sh\necho tool 1.0\n"
CFT = "https://cdn.playwright.dev/builds/cft/1.0/linux64/chrome-headless-shell-linux64.zip"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _git(cwd: Path, *a: str, who: tuple[str, str] = ("t", "t@t")) -> str:
    env = {**subprocess_env(harness_tools=False), "GIT_AUTHOR_NAME": who[0],
           "GIT_AUTHOR_EMAIL": who[1], "GIT_COMMITTER_NAME": who[0],
           "GIT_COMMITTER_EMAIL": who[1]}
    return subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


# Makes an upstream stand-in: a git repository with two commits by ``who`` and a LICENSE.
# Returns: (its file:// URL, the pinned commit, the first commit).
def _origin(path: Path, who: tuple[str, str], licence: str) -> tuple[str, str, str]:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    (path / "LICENSE").write_text(f"{licence}\n\nCopyright (c) 2026 {who[0]}\n")
    (path / "tool.py").write_text("print('one')\n")
    _git(path, "add", ".", who=who)
    _git(path, "commit", "-qm", "first", who=who)
    first = _git(path, "rev-parse", "HEAD")
    (path / "tool.py").write_text("print('two')\n")
    _git(path, "commit", "-qam", "second", who=who)
    _git(path, "config", "uploadpack.allowFilter", "true")
    _git(path, "config", "uploadpack.allowAnySHA1InWant", "true")
    return f"file://{path}", _git(path, "rev-parse", "HEAD"), first


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    for name in ("HASKAP_MIRROR", "HASKAP_MIRROR_FILES", "HASKAP_MIRROR_GIT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(mirror, "_configured", dict)
    ada = ("Ada Upstream", "ada@example.org")
    bo = ("Bo Upstream", "bo@example.org")
    repo_a, commit_a, first_a = _origin(tmp_path / "origins" / "echo-a", ada, "MIT")
    repo_b, commit_b, _ = _origin(tmp_path / "origins" / "echo-b", bo, "Apache-2.0")
    archive = tar_gz({"tool-1.0/tool": (PROGRAM, 0o644), "tool-1.0/LICENSE": (b"MIT\n", 0o644)})
    release = "https://github.com/example/echo-a/releases/download/v1/tool-linux.tar.gz"

    co = tmp_path / "co"
    (co / "adapters").mkdir(parents=True)
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-a",
                                                                           "echo-b"]}))
    for eid, repo, commit, licence, inst in (
            ("echo-a", repo_a, commit_a, "MIT", {
                "method": "release", "program": "tool-1.0/tool",
                "release": {install.platform_key(): {
                    "url": release, "sha256": _sha(archive), "unpack": "tar.gz"}}}),
            ("echo-b", repo_b, commit_b, "Apache-2.0", {
                "method": "release", "program": "tool-1.0/tool",
                "release": {install.platform_key(): {
                    "url": "https://github.com/example/echo-b/releases/download/v1/b.tar.gz",
                    "sha256": _sha(archive), "unpack": "tar.gz"}},
                "data": [{"url": CFT, "sha256": "c" * 64, "unpack": "zip", "to": "browser"}]})):
        adapter = co / "adapters" / f"{eid.replace('-', '_')}_adapter"
        adapter.mkdir()
        data = _m(id=eid, name=eid, source__path=f"catalog_upstream/{eid}", install=inst,
                  upstream__repo=f"https://github.com/example/{eid}",
                  upstream__commit=commit, upstream__licence=licence)
        (adapter / "manifest.yaml").write_text(yaml.safe_dump(data))
        # The checkout keeps only each entry's pin record, as the real one does.
        fetched = tmp_path / "import" / eid
        fetched.mkdir(parents=True)
        upstream.fetch(repo, commit, fetched)
        upstream.write_record(fetched, repo=repo, commit=commit, tag="v1", licence=licence,
                              imported="2026-11-15")
        (co / "catalog_upstream" / eid).mkdir(parents=True)
        shutil.copy2(fetched / upstream.RECORD, co / "catalog_upstream" / eid / upstream.RECORD)

    with Releases(tmp_path / "served") as rel:
        rel.put("/example/echo-a/releases/download/v1/tool-linux.tar.gz", archive)
        rel.put("/example/echo-b/releases/download/v1/b.tar.gz", archive)
        out = tmp_path / "mirror-out"
        code = build_mirror.main(["--build", "--checkout", str(co), "--out", str(out),
                                  "--index-url", rel.url, "--only", "echo-a", "echo-b"])
        assert code == 0
        yield {"co": co, "out": out, "rel": rel, "archive": archive, "tmp": tmp_path,
               "origin_a": tmp_path / "origins" / "echo-a", "commit_a": commit_a,
               "first_a": first_a, "commit_b": commit_b, "ada": ada, "bo": bo,
               "monkeypatch": monkeypatch}


def _manifest(world) -> dict:
    return json.loads((world["out"] / "manifest.json").read_text())


def _entry(world, eid: str):
    return registry.entries(world["co"])[eid]


# Points the installers at the mirror built in ``world``, served from a stand-in host.
def _serve_mirror(world, srv: Releases) -> None:
    world["monkeypatch"].setenv("HASKAP_MIRROR", srv.url)


def _reset_source(world, eid: str) -> None:
    src = world["co"] / "catalog_upstream" / eid
    for p in src.iterdir():
        if p.name != upstream.RECORD:
            shutil.rmtree(p) if p.is_dir() else p.unlink()


def test_the_tags_carry_the_original_commits_authors_and_history(world):
    bare = world["out"] / mirror.GIT
    tag = f"echo-a/{world['commit_a'][:12]}"
    assert _git(bare, "rev-parse", f"{tag}^{{commit}}") == world["commit_a"]
    assert _git(bare, "cat-file", "-t", tag) == "tag"              # annotated
    # The commit is upstream's own: same id, same author, its whole history kept.
    assert _git(bare, "log", "--format=%an <%ae>", "-1", world["commit_a"]) == \
        "Ada Upstream <ada@example.org>"
    assert _git(bare, "rev-list", world["commit_a"]).split() == [world["commit_a"],
                                                                 world["first_a"]]
    message = _git(bare, "tag", "-l", "--format=%(contents)", tag)
    assert "an unmodified mirror of" in message and str(world["origin_a"]) in message
    assert world["commit_a"] in message and "Upstream tag:        v1" in message
    assert "Licence:             MIT (LICENSE in the commit)" in message
    assert "Copyright (c) 2026 Ada Upstream" in message
    assert "claims no authorship" in message
    tag_b = f"echo-b/{world['commit_b'][:12]}"
    assert _git(bare, "log", "--format=%an", "-1", f"{tag_b}^{{commit}}") == "Bo Upstream"
    # Only the tags are refs: no branch, no remote to push to.
    assert set(_git(bare, "for-each-ref", "--format=%(refname)").split()) == {
        f"refs/tags/{tag}", f"refs/tags/{tag_b}"}
    assert _git(bare, "remote") == ""


def test_a_release_file_is_kept_under_its_sha256_with_its_licence(world):
    sha = _sha(world["archive"])
    assert (world["out"] / "files" / sha).read_bytes() == world["archive"]
    items = {i["url"]: i for i in _manifest(world)["items"]}
    row = items["https://github.com/example/echo-a/releases/download/v1/tool-linux.tar.gz"]
    assert row["status"] == "mirror" and row["licence"] == "MIT"
    assert row["file"] == f"files/{sha}" and row["size"] == len(world["archive"])
    assert row["kind"] == "github-release" and set(row["entries"]) == {"echo-a", "echo-b"}
    sums = (world["out"] / "files" / "SHA256SUMS").read_text()
    assert f"{sha}  {sha}\n" in sums


def test_a_non_redistributable_file_is_recorded_and_not_copied(world):
    m = _manifest(world)
    row = next(i for i in m["items"] if i["url"] == CFT)
    assert row["status"] == "refused" and "file" not in row
    assert "no right to redistribute" in row["reason"]
    assert not (world["out"] / "files" / ("c" * 64)).exists()
    assert sorted(p.name for p in (world["out"] / "files").iterdir()) == sorted(
        [_sha(world["archive"]), "SHA256SUMS"])
    lic = next(r for r in m["licences"] if r["item"] == CFT)
    assert lic["redistributable"] is False and lic["decision"] == "refused"
    # Its entry's tag says what is not here and why.
    message = _git(world["out"] / mirror.GIT, "tag", "-l", "--format=%(contents)",
                   f"echo-b/{world['commit_b'][:12]}")
    assert "Not redistributed here" in message and "chrome-headless-shell-linux64.zip" in message


def test_upstream_is_used_while_it_is_there(world):
    entry = _entry(world, "echo-a")
    with Releases(world["out"]) as srv:
        _serve_mirror(world, srv)
        line = install.install(entry, index_url=world["rel"].url)
        assert "installed at" in line and "mirror" not in line
        assert srv.requests == []                   # the mirror was never asked
    marker = json.loads((install.installed(entry) / install.MARKER).read_text())
    assert marker["fetched_from"] == {"source": "upstream",
                                      "downloads": {_sha(world["archive"]): "upstream"}}


def test_the_mirror_is_used_once_upstream_is_gone(world):
    shutil.rmtree(world["origin_a"])                                  # the repository is gone
    (world["rel"].folder / "example" / "echo-a").rename(world["tmp"] / "pruned")  # its release
    entry = _entry(world, "echo-a")
    # The stand-in is plain http on loopback (the suite allows git only file:// otherwise).
    world["monkeypatch"].setenv("GIT_ALLOW_PROTOCOL", "file:http")
    with Releases(world["out"]) as srv:
        _serve_mirror(world, srv)
        line = install.install(entry, index_url=world["rel"].url)
        # The code over git's plain-files protocol, the release by its sha256.
        assert f"/files/{_sha(world['archive'])}" in srv.requests
        assert any(r.startswith("/upstream-mirror.git/") for r in srv.requests)
    assert "came from Haskap's mirror" in line
    dest = install.installed(entry)
    assert dest is not None and install.program(entry, dest).read_bytes() == PROGRAM
    marker = json.loads((dest / install.MARKER).read_text())
    assert marker["fetched_from"] == {"source": "mirror",
                                      "downloads": {_sha(world["archive"]): "mirror"}}
    assert upstream.refusal(entry.source_dir, world["commit_a"]) == ""


def test_a_tampered_mirror_file_is_refused_by_its_fingerprint(world):
    (world["rel"].folder / "example" / "echo-a").rename(world["tmp"] / "pruned")
    kept = world["out"] / "files" / _sha(world["archive"])
    kept.write_bytes(world["archive"][:-1] + b"X")
    entry = _entry(world, "echo-a")
    with Releases(world["out"]) as srv:
        _serve_mirror(world, srv)
        with pytest.raises(InstallError, match="mirror could not serve it either.*not the pinned"):
            install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None
    assert not install.install_dir(entry).exists()


def test_a_mirror_without_the_commit_is_refused(world, tmp_path):
    shutil.rmtree(world["origin_a"])
    _reset_source(world, "echo-a")
    empty = tmp_path / "empty.git"
    _git(tmp_path, "init", "-q", "--bare", str(empty))
    world["monkeypatch"].setenv("HASKAP_MIRROR_GIT", f"file://{empty}")
    with pytest.raises(InstallError, match="neither could the mirror"):
        install.install(_entry(world, "echo-a"), index_url=world["rel"].url)
    assert upstream.missing_source(world["co"] / "catalog_upstream" / "echo-a")


def test_a_toolchain_download_falls_back_to_the_mirror(world, monkeypatch, tmp_path):
    archive = tar_gz({"uv-x/uv": (b"#!/bin/sh\n", 0o755)})
    decl = {"version": "0.0.1", "url": f"{world['rel'].url}/gone/uv.tar.gz",
            "sha256": _sha(archive), "binary": "uv-x/uv"}
    monkeypatch.setattr(toolchains, "declared", lambda: {"uv": decl})
    served = tmp_path / "toolchain-mirror"
    (served / "files").mkdir(parents=True)
    (served / "files" / _sha(archive)).write_bytes(archive)
    with Releases(served) as srv:
        monkeypatch.setenv("HASKAP_MIRROR", srv.url)
        assert "installed" in toolchain_install.install_uv()
        assert srv.requests == [f"/files/{_sha(archive)}"]
    home = toolchains.install_root() / toolchains.uv_home_dir(decl).name
    assert json.loads((home / toolchain_install.FETCHED_FROM).read_text()) == {
        "url": decl["url"], "source": "mirror"}
    # Without a mirror the original's own error stands, as before.
    shutil.rmtree(home)
    monkeypatch.delenv("HASKAP_MIRROR")
    with pytest.raises(OSError):
        toolchain_install.install_uv()


def test_the_dry_run_writes_nothing(world, tmp_path, capsys):
    out = tmp_path / "never-written"
    assert build_mirror.main(["--checkout", str(world["co"]), "--out", str(out),
                              "--no-probe", "--only", "echo-a", "echo-b"]) == 0
    text = capsys.readouterr().out
    assert "2 pins to mirror" in text and "chrome-headless-shell" not in text.split(
        "Not redistributable")[0]
    assert "Google's own build of Chrome" in text and "nothing was downloaded" in text
    assert not out.exists()


def test_the_mirror_is_built_only_outside_the_repository(world):
    inside = build_mirror.ROOT / "mirror-out-test"
    assert build_mirror.main(["--build", "--checkout", str(world["co"]), "--out",
                              str(inside), "--only", "echo-a"]) == 2
    assert not inside.exists()


@pytest.mark.parametrize(("url", "status", "licence"), [
    ("https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/c-2.1.296.tgz",
     "refused", "proprietary"),
    ("https://registry.npmjs.org/pnpm/-/pnpm-10.34.7.tgz", "registry", "per package"),
    ("https://files.pythonhosted.org/packages/x/y.whl", "registry", "per package"),
    (CFT, "refused", "Google Chrome for Testing terms"),
    ("https://nodejs.org/dist/v24.21.0/node-v24.21.0-linux-x64.tar.xz", "mirror", "MIT"),
    ("https://example.net/unknown.tar.gz", "held", "not determined"),
])
def test_licence_decisions(url, status, licence):
    item = build_mirror.Item(url=url, sha256="a" * 64, size=0, kind=build_mirror.kind_of(url))
    build_mirror.decide(item, {})
    assert (item.status, item.licence) == (status, licence)


def test_a_gpl_deb_mirrors_its_ubuntu_source_package():
    url = ("https://archive.ubuntu.com/ubuntu/pool/main/p/poppler/"
           "poppler-utils_26.01.0-2ubuntu0.3_amd64.deb")
    item = build_mirror.Item(url=url, sha256="a" * 64, size=0, kind=build_mirror.kind_of(url))
    build_mirror.decide(item, {})
    assert item.kind == "ubuntu-deb" and item.licence == "GPL-2.0-or-later"
    assert item.source_fetch == [("https://archive.ubuntu.com/ubuntu/pool/main/p/poppler/"
                                  "poppler_26.01.0-2ubuntu0.3.dsc")]
    assert "launchpad.net/ubuntu/+source/poppler/26.01.0-2ubuntu0.3" in item.source_at


def test_the_catalog_plan_refuses_the_proprietary_entry_and_chrome():
    pins, items, _ = build_mirror.collect(only=("claude-code", "playwright-test"))
    claude = next(p for p in pins if p.entry == "claude-code")
    assert claude.status == "refused" and not claude.commit
    chrome = next(i for i in items if "chrome-headless-shell" in i.url)
    assert chrome.status == "refused"
    assert all(i.status in ("mirror", "registry", "refused") for i in items)


def test_the_ffmpeg_pins_come_from_a_registry_and_are_not_copied():
    _pins, items, _ = build_mirror.collect(only=("toolchains", "videolingo", "podcastfy"))
    ffmpeg = [i for i in items if "portable_ffmpeg_full" in i.url]
    # Haskap's own FFmpeg (both machines) and the same wheel the two entries pin.
    assert len(ffmpeg) == 2
    assert all(i.kind == "registry" and i.status == "registry" for i in ffmpeg)
    assert not [i for i in items if i.kind == "dated-build"]


def test_the_mirror_setting_is_unset_by_default(monkeypatch):
    for name in ("HASKAP_MIRROR", "HASKAP_MIRROR_FILES", "HASKAP_MIRROR_GIT"):
        monkeypatch.delenv(name, raising=False)
    assert mirror.files_base() == "" and mirror.git_url() == ""
    assert mirror.file_url("a" * 64) == ""
    monkeypatch.setenv("HASKAP_MIRROR", "https://m.example/x/")
    assert mirror.file_url("a" * 64) == "https://m.example/x/files/" + "a" * 64
    assert mirror.git_url() == "https://m.example/x/upstream-mirror.git"
    monkeypatch.setenv("HASKAP_MIRROR_GIT", "https://github.com/o/upstream-mirror.git")
    assert mirror.git_url() == "https://github.com/o/upstream-mirror.git"
    assert mirror.file_url("not-a-sha") == ""
