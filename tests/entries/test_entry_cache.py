# tests/entries/test_entry_cache.py
# Purpose: Checks the model cache an entry keeps between its runs (harness.entries.entry_cache,
#   manifest cache; DeepSpot-M's gated weights): the manifest's cache section, valid and refused;
#   its folder beside the entry's installations, private, removed by Uninstall; the real
#   Hugging Face Hub client against a stand-in hub server, its files downloaded once across two
#   launches, a file changed since it was recorded deleted and downloaded again (and said so);
#   what is not of its pinned revisions removed (other repositories and revisions, refs, locks,
#   partial downloads, links leading out of it, hard links, FIFOs) without following a link; a
#   file changed during a run deleted; one launch at a time (another one is not given it); Clear;
#   the broker binding it at its one fixed place only for an entry that keeps one (never for
#   another entry, never on a machine, never as a place the run names); and a stand-in agent run
#   for real in its bubblewrap jail through the broker twice, its download counted once, then
#   again after its file was changed, every step said in the run's record. An entry that keeps
#   its other downloads too (keep_other_downloads: Scientific Skills) keeps another model the
#   real client downloaded for its next launch, as the Hub lays it out and nothing else, beside
#   its checked files, its Setup counting and Clear emptying both; and for real in its jail, the
#   other repository is there for its next run.
# Used by: pytest (scripts/run_tests.py collects it). Nothing reaches Hugging Face: the hub is a
#   stand-in on this computer, its token a stand-in. The jailed check is skipped where bubblewrap
#   cannot start a sandbox here.

from __future__ import annotations

import copy
import ctypes
import dataclasses
import errno
import hashlib
import itertools
import json
import os
import platform
import re
import select
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, entry_cache, install, manifest, registry, upstream
from harness.runtime import toolchains
from tests.entries.test_manifest_and_registry import COMMIT, _m

REPO = "ratschlab/DeepSpotM"
REV = "48be27af436a50e5c74175680ac2b7b2596a506b"
OTHER_REV = "0" * 40
FILES = {"config.json": b'{"model": "stand-in"}', "model.safetensors": b"W" * 100_000 + bytes(200_000),
         "tokens.csv": b"gene\nA\nB\n"}
SNAP = Path("models--ratschlab--DeepSpotM") / "snapshots" / REV
# Another skill's model on the Hub, downloaded as it works (cache keep_other_downloads).
OTHER = "stand/other-model"
OTHER_FILES = {"weights.bin": b"O" * 50_000, "config.json": b'{"other": true}'}


# Returns: ``body`` as git has it, in Git LFS or not (cache_files.yaml), made by its public rules.
def _in_git(body: bytes, lfs: bool = False) -> dict:
    kept = body if not lfs else ("version https://git-lfs.github.com/spec/v1\n"
                                 f"oid sha256:{hashlib.sha256(body).hexdigest()}\nsize {len(body)}\n").encode()
    return {"git": hashlib.sha1(f"blob {len(kept)}\0".encode() + kept).hexdigest(), "size": len(body), "lfs": lfs}


# An install root of its own; and the stand-in hub's files are DeepSpot-M's pinned ones (its real list is
# checked by test_the_list_of_its_pinned_files_is_whole).
@pytest.fixture
def tc(tmp_path, monkeypatch):
    root = tmp_path / "toolchains"
    monkeypatch.setattr(toolchains, "install_root", lambda: root)
    real = entry_cache.listed
    monkeypatch.setattr(entry_cache, "listed", lambda e: {
        f"model:{REPO}@{REV}/{n}": _in_git(b, n == "model.safetensors") for n, b in FILES.items()}
        if e.id == "scientific-skills" else real(e))
    return root


def _deepspot():
    return registry.get("scientific-skills")


# ------------------------------------------------------------------ the manifest

def _cached(**cache) -> dict:
    data = _m(network={"models": "proxy-only", "hosts": ["huggingface.co"]})
    data["cache"] = {"holds": "huggingface-hub", "what": "Its weights",
                     "revisions": [{"repo": REPO, "revision": REV}], **cache}
    return data


def test_a_cache_naming_its_pinned_revisions_is_accepted():
    m = manifest.EntryManifest.model_validate(_cached())
    assert m.cache.holds == "huggingface-hub" and m.cache.revisions[0].kind == "model"
    assert manifest.EntryManifest.model_validate(_m()).cache is None
    # DeepSpot-M keeps the revision its SKILL.md pins, the one its brief names.
    c = _deepspot().manifest.cache
    assert [(r.repo, r.revision) for r in c.revisions] == [(REPO, REV)]
    assert c.what == "DeepSpot-M's weights"


@pytest.mark.parametrize("cache, why", [
    ({"holds": "pip-cache"}, "holds"),
    ({"what": " "}, "what"),
    ({"revisions": []}, "revisions"),
    ({"revisions": [{"repo": REPO, "revision": "main"}]}, "immutable commit"),
    ({"revisions": [{"repo": REPO, "revision": REV.upper()}]}, "immutable commit"),
    ({"revisions": [{"repo": "DeepSpotM", "revision": REV}]}, "repository id"),
    ({"revisions": [{"repo": "../etc/x", "revision": REV}]}, "repository id"),
    ({"revisions": [{"repo": REPO, "revision": REV}, {"repo": REPO.lower(), "revision": REV}]},
     "once"),
    ({"revisions": [{"repo": REPO, "revision": REV, "kind": "space"}]}, "kind"),
    ({"path": "/tmp/x"}, "path"),
])
def test_a_wrong_cache_is_refused(cache, why):
    with pytest.raises(ValueError, match=why):
        manifest.EntryManifest.model_validate(_cached(**cache))


def test_a_cache_needs_an_installation_of_its_own_its_source_and_its_own_variables():
    # Kept beside an installation Uninstall removes, never for an entry that has none.
    data = _cached()
    data["install"] = {"method": "binary", "toolchain": "claude"}
    with pytest.raises(ValueError, match="installation of the entry's own"):
        manifest.EntryManifest.model_validate(data)
    # Filled from Hugging Face: an entry that cannot reach it keeps none.
    data = _cached()
    data["network"] = {"models": "proxy-only"}
    with pytest.raises(ValueError, match="filled from huggingface.co"):
        manifest.EntryManifest.model_validate(data)
    # A skill pack's own settings never point the cache's variables elsewhere.
    raw = yaml.safe_load((_deepspot().adapter_dir / "manifest.yaml").read_text(encoding="utf-8"))
    raw["pack"]["env"]["HF_HUB_CACHE"] = "/tmp/elsewhere"
    with pytest.raises(ValueError, match="HF_HUB_CACHE"):
        manifest.EntryManifest.model_validate(raw)


def test_only_deepspot_m_keeps_a_cache_and_others_pin_their_weights_at_install():
    entries = registry.entries()
    assert sorted(i for i, e in entries.items() if e.manifest.cache) == ["scientific-skills"]
    # The entries whose weights are public pin them by sha256 and install them (no cache).
    for eid in ("docling", "pdf-math-translate", "videolingo", "kokoro-onnx"):
        m = entries[eid].manifest
        assert m.cache is None and m.install.data, eid


# Every entry that keeps a cache has the list of its pinned files; and the rule that tells one of them, on
# a file whose ids are public on the Hub (hf-internal-testing/tiny-random-gpt2 pytorch_model.bin).
def test_the_list_of_its_pinned_files_is_whole():
    for e in registry.entries().values():
        if e.manifest.cache is not None:
            got = entry_cache.listed(e)
            assert got and {k.split("@")[0].split(":")[1] for k in got} == {r.repo for r in e.manifest.cache.revisions}
            assert all(re.fullmatch("[0-9a-f]{40}", one["git"]) and one["size"] > 0 for one in got.values())
    weights = entry_cache.listed(_deepspot())[f"model:{REPO}@{REV}/model.safetensors"]
    assert weights["size"] == 5412962276 and weights["lfs"] is True
    public = {"git": "50df152e6291cf9b45fc15af0416a2243fa07c33", "size": 3561811, "lfs": True}
    sha = "4fab47c129967e0db58e8faf8494e4bd04f2ea79bbe287ac2f90c4183c0194be"
    assert entry_cache._as_listed(public, Path("unread"), sha, public["size"])
    assert not entry_cache._as_listed(public, Path("unread"), "0" * 64, public["size"])
    other = dataclasses.replace(_deepspot(), manifest=SimpleNamespace(cache=SimpleNamespace(
        revisions=(SimpleNamespace(repo=REPO, revision=OTHER_REV, kind="model"),))))
    with pytest.raises(ValueError, match="does not list"):
        entry_cache.listed(other)


# ------------------------------------------------------------------ the folder

# Folders in folders, further down than any path can name, one of them closed even to its owner, are nothing a run can keep there: not in a pinned
# snapshot, nor in the folder of another repository.
@pytest.mark.skipif(os.name == "nt", reason="made from open folders, which Windows has not")
def test_what_lies_deeper_than_a_path_can_name_is_removed(tc):
    s = entry_cache.Session(_deepspot(), "proj")
    s.begin()
    for top in (s.files / SNAP, s.hub / "models--x--y", s.files / "stray"):
        top.mkdir(parents=True)
        at = os.open(top, os.O_RDONLY)
        for n in range(1500):
            os.mkdir("deeper", 0o700, dir_fd=at)
            below = os.open("deeper", os.O_RDONLY, dir_fd=at)
            if n == 1499:
                os.close(os.open("left", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=below))
                os.fchmod(at, 0)
            os.close(at)
            at = below
        os.close(at)
    assert s.finish()["removed"] == 2
    left = [os.path.join(d, n) for d, _dirs, names in os.walk(s.where) for n in names]
    assert sorted(Path(p).name for p in left) == [".lock", "record.json"]
    assert not (s.files / "stray").exists()
    # (Only as many of them as the Hub's own layout may have.)
    assert max(len(Path(d).relative_to(s.where).parts) for d, _dirs, _n in os.walk(s.where)) < 40

def test_its_folder_is_beside_its_installations_private_and_removed_by_uninstall(tc):
    e = _deepspot()
    assert entry_cache.folder("scientific-skills") == tc / "entries" / "scientific-skills" / "cache"
    assert entry_cache.folder("scientific-skills").parent == install.install_dir(e).parent
    with pytest.raises(ValueError):
        entry_cache.folder("../x")
    s = entry_cache.Session(e)
    s.begin()
    (s.files / "x").write_text("x", encoding="utf-8")
    s.finish()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (entry_cache.folder("scientific-skills").stat().st_mode & 0o777) == 0o700
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (s.files.stat().st_mode & 0o777) == 0o700
    # Uninstall removes the entry's folder, its cache with it.
    install.install_dir(e).mkdir(parents=True)
    assert install.uninstall(e) == tc / "entries" / "scientific-skills"
    assert not entry_cache.folder("scientific-skills").exists()


# ------------------------------------------------------------------ a stand-in hub

class _Hub(BaseHTTPRequestHandler):
    gets: ClassVar[list[str]] = []
    files: ClassVar[dict] = dict(FILES)

    def _answer(self, body_too: bool) -> None:
        name = self.path.split("?")[0].rsplit("/", 1)[-1]
        pinned = f"/{REPO}/resolve/{REV}/" in self.path
        other = f"/{OTHER}/resolve/{OTHER_REV}/" in self.path
        files = _Hub.files if pinned else OTHER_FILES if other else {}
        if name not in files:
            self.send_response(404)
            self.end_headers()
            return
        body = files[name]
        self.send_response(200)
        self.send_header("X-Repo-Commit", REV if pinned else OTHER_REV)
        self.send_header("ETag", f'"{hashlib.sha256(body).hexdigest()}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body_too:
            _Hub.gets.append(name)
            self.wfile.write(body)

    def do_HEAD(self):
        self._answer(False)

    def do_GET(self):
        self._answer(True)

    def log_message(self, *_a):
        pass


@pytest.fixture
def hub():
    _Hub.gets = []
    _Hub.files = dict(FILES)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Hub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# A launch as the run's Hugging Face client makes it: each file of the pinned revision through
# the real hf_hub_download into the cache, with a stand-in token.
def _run_client(files: Path, endpoint: str) -> None:
    from huggingface_hub import hf_hub_download

    for name in FILES:
        hf_hub_download(REPO, name, revision=REV, cache_dir=str(files), endpoint=endpoint,
                        token="hf_stand_in_0000")


# Another skill's download as the run's client makes it, into its other downloads' folder.
def _other_client(hub_dir: Path, endpoint: str) -> None:
    from huggingface_hub import hf_hub_download

    for name in OTHER_FILES:
        hf_hub_download(OTHER, name, revision=OTHER_REV, cache_dir=str(hub_dir),
                        endpoint=endpoint, token="hf_stand_in_0000")


def test_the_real_hub_client_downloads_each_file_once_across_two_launches(tc, hub):
    e = _deepspot()
    first = entry_cache.Session(e)
    got = first.begin()
    assert got["phase"] == "checked" and got["checked"] == 0
    assert "is empty: this run downloads them" in entry_cache.words(got)
    _run_client(first.files, hub)
    done = first.finish()
    assert sorted(_Hub.gets) == sorted(FILES)
    assert sorted(n["file"] for n in done["recorded"]) == sorted(f"{REPO}/{n}" for n in FILES)
    for n in done["recorded"]:
        assert n["sha256"] == hashlib.sha256(FILES[n["file"].rsplit("/", 1)[1]]).hexdigest()
    assert "recorded the sha256 of 3 files" in entry_cache.words(done)
    # The record is beside the folder the jail sees, never in it.
    rec = json.loads((entry_cache.folder(e.id) / entry_cache.RECORD).read_text(encoding="utf-8"))
    assert len(rec["files"]) == 3 and not (first.files / entry_cache.RECORD).exists()
    # Its second launch: every file checked, unchanged, and nothing downloaded again.
    second = entry_cache.Session(e)
    got = second.begin()
    assert (got["checked"], got["unchanged"], got["replaced"]) == (3, 3, [])
    assert "3 files checked against the sha256 Haskap recorded, unchanged" in entry_cache.words(got)
    _run_client(second.files, hub)
    done = second.finish()
    assert sorted(_Hub.gets) == sorted(FILES), "downloaded again"
    assert done["recorded"] == [] and done["changed"] == []
    assert "was kept as it was" in entry_cache.words(done)


# The first run to use the cache may be on a project that has the run write something else there: what is
# not the file git has for the pinned revision is never kept for a later run, nor is what an earlier
# version recorded so; the next run is told, and downloads it.
@pytest.mark.parametrize("by", ["the first run", "an earlier version"])
@pytest.mark.parametrize("name", ["model.safetensors", "config.json", "extra.py"])
def test_a_first_download_that_is_not_the_pinned_file_is_never_kept(tc, hub, monkeypatch, by, name):
    e = _deepspot()
    planted = b"X" * len(FILES.get(name, b"planted"))
    with monkeypatch.context() as m:
        if by == "an earlier version":
            m.setattr(entry_cache, "listed", lambda e: None)
        s = entry_cache.Session(e)
        s.begin()
        _run_client(s.files, hub)
        at = s.files / SNAP / name
        at.unlink(missing_ok=True)
        at.write_bytes(planted)
        done = s.finish()
    if by == "the first run":
        assert done["foreign"] == [f"{REPO}/{name}"]
        assert f"{name} is not the file Hugging Face has for the pinned revision" in entry_cache.words(done)
        assert "This run may have used it." in entry_cache.words(done) and not at.exists()
    s = entry_cache.Session(e)
    got = s.begin()
    assert got["foreign"] == ([] if by == "the first run" else [f"{REPO}/{name}"])
    assert not at.exists() and ("run downloads it again." in entry_cache.words(got)) == bool(got["foreign"])
    _run_client(s.files, hub)
    done = s.finish()
    assert done["foreign"] == [] and {p.name: p.read_bytes() for p in at.parent.iterdir()} == FILES


def test_a_file_changed_since_it_was_recorded_is_deleted_and_downloaded_again(tc, hub):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    # Changed outside any run: same size, other bytes.
    blob = (s.files / SNAP / "model.safetensors").resolve()
    blob.write_bytes(b"X" * len(FILES["model.safetensors"]))
    s = entry_cache.Session(e)
    got = s.begin()
    assert got["replaced"] == [f"{REPO}/model.safetensors"] and got["unchanged"] == 2
    assert not (s.files / SNAP / "model.safetensors").exists() and not blob.exists()
    words = entry_cache.words(got)
    assert "model.safetensors changed since Haskap recorded it: deleted, so this run downloads " \
           "it again" in words
    _run_client(s.files, hub)
    s.finish()
    assert sorted(_Hub.gets) == sorted([*FILES, "model.safetensors"])
    assert (s.files / SNAP / "model.safetensors").read_bytes() == FILES["model.safetensors"]


def test_a_file_haskap_never_recorded_or_one_missing_is_downloaded_again(tc, hub):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    # One planted at a pinned path between runs (never recorded), one removed.
    (s.files / SNAP / "extra.bin").write_bytes(b"planted")
    (s.files / SNAP / "tokens.csv").unlink()
    s = entry_cache.Session(e)
    got = s.begin()
    assert got["unrecorded"] == [f"{REPO}/extra.bin"]
    assert got["missing"] == [f"{REPO}/tokens.csv"]
    assert not (s.files / SNAP / "extra.bin").exists()
    words = entry_cache.words(got)
    assert "extra.bin in its cache was not recorded by Haskap: deleted" in words
    assert "tokens.csv was missing from its cache; this run downloads it again" in words
    s.release()


@pytest.mark.skipif(sys.platform == "win32", reason="the Hugging Face cache links its snapshots to blobs; on Windows without the right to make links it keeps copies")
def test_a_blob_deleted_takes_every_file_that_leads_to_it(tc, hub):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    # A second name planted for the weights' blob (never recorded): the blob goes, and with it
    # the weights, which are downloaded again.
    blob = os.readlink(s.files / SNAP / "model.safetensors")
    (s.files / SNAP / "a-copy.safetensors").symlink_to(blob)
    s = entry_cache.Session(e)
    got = s.begin()
    assert got["unrecorded"] == [f"{REPO}/a-copy.safetensors"]
    assert got["missing"] == [f"{REPO}/model.safetensors"] and got["unchanged"] == 2
    assert not os.path.lexists(s.files / SNAP / "model.safetensors")
    s.release()


def test_what_is_not_of_its_pinned_revisions_is_removed_and_no_link_is_followed(tc, hub,
                                                                              tmp_path):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me", encoding="utf-8")
    repo = s.files / "models--ratschlab--DeepSpotM"
    # Left by the run: another repository, another revision, refs, a partial download, a link
    # out of the cache (and one into another blob folder), a hard link to a file outside, a
    # FIFO, a stray file, and a folder it took every permission from.
    (s.files / "models--other--model" / "blobs").mkdir(parents=True)
    (repo / "snapshots" / OTHER_REV).mkdir()
    (repo / "refs").mkdir()
    (repo / "refs" / "main").write_text(OTHER_REV, encoding="utf-8")
    (repo / "blobs" / "abc.incomplete").write_bytes(b"half")
    (repo / "snapshots" / REV / "escape").symlink_to(outside)
    (repo / "snapshots" / REV / "sideways").symlink_to("../../../models--other--model/blobs/x")
    os.link(outside, repo / "snapshots" / REV / "hard")
    os.mkfifo(repo / "snapshots" / REV / "pipe")
    (s.files / "stray.txt").write_text("x", encoding="utf-8")
    locked = s.files / "locked"
    (locked / "inner").mkdir(parents=True)
    locked.chmod(0)
    done = s.finish()
    left = sorted(p.relative_to(s.files).as_posix() for p in s.files.rglob("*"))
    assert left == sorted([
        "models--ratschlab--DeepSpotM", "models--ratschlab--DeepSpotM/blobs",
        "models--ratschlab--DeepSpotM/snapshots", SNAP.as_posix(),
        *(f"{SNAP.as_posix()}/{n}" for n in FILES),
        *(f"models--ratschlab--DeepSpotM/blobs/{hashlib.sha256(b).hexdigest()}"
          for b in FILES.values())]), left
    assert outside.read_text(encoding="utf-8") == "keep me" and os.stat(outside).st_nlink == 1
    assert done["removed"] >= 9
    assert "outside its pinned revisions were removed from its cache" in entry_cache.words(done)


# On Windows a run in its jail may make a junction to any folder of this computer (it needs no
# right to the folder it leads to), which lstat reports as a folder: a junction in its cache
# (in its pinned snapshot, as another revision, as another repository) is removed as the link
# it is, never walked into, recorded or emptied, and the folder it led to is left whole.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' junctions")
def test_a_junction_out_of_the_cache_is_removed_and_never_followed(tc, hub, tmp_path):
    import _winapi

    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "keep.txt").write_text("keep me", encoding="utf-8")
    (outside / "sub" / "x.bin").write_text("keep me too", encoding="utf-8")
    repo = s.files / "models--ratschlab--DeepSpotM"
    for at in (repo / "snapshots" / REV / "escape", repo / "snapshots" / OTHER_REV,
               s.files / "models--other--model"):
        _winapi.CreateJunction(str(outside), str(at))
    done = s.finish()
    left = sorted(p.relative_to(s.files).as_posix() for p in s.files.rglob("*"))
    assert not [x for x in left if "escape" in x or OTHER_REV in x or "other" in x], left
    assert sorted(p.relative_to(outside).as_posix() for p in outside.rglob("*")) == [
        "keep.txt", "sub", "sub/x.bin"]
    assert not [k for k in done.get("recorded", ()) if "escape" in str(k)], done
    assert done["removed"] >= 3


# On Windows, whose jail cannot show a folder over a place in another it shows, an entry that
# keeps its other downloads has, for its launch, a junction at its pinned repository's place in
# them to its folder of checked files: what the Hub's client downloads there through the one
# cache it is given lands with the checked files, and is recorded; after the launch the place
# is an empty folder again, the junction removed as a link (not counted, nothing followed).
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' junctions")
def test_its_pinned_repository_is_reached_through_its_other_downloads_on_windows(tc, hub):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    place = s.hub / "models--ratschlab--DeepSpotM"
    assert os.path.isjunction(place)
    assert os.path.samefile(place, s.files / "models--ratschlab--DeepSpotM")
    _run_client(s.hub, hub)
    done = s.finish()
    assert len(done["recorded"]) == 3 and done["others_removed"] == 0, done
    assert not os.path.isjunction(place) and place.is_dir() and not list(place.iterdir())
    assert sorted(p.name for p in (s.files / "models--ratschlab--DeepSpotM").iterdir())


# Scientific Skills keeps its other skills' Hub downloads too (keep_other_downloads), as a
# person's own Hugging Face cache does: the real client's download of another model is there
# for its next launch, which downloads nothing again, while DeepSpot-M's pinned files are kept
# and checked as ever; of the other downloads only the Hub's own layout is kept (no link out of
# its repository, no partial download, hard link or stray file, nothing at the pinned
# repository's place, which its checked files are bound over), no link followed; its Setup
# counts them and Clear empties them too.
def test_its_other_hub_downloads_are_kept_between_launches_beside_its_checked_files(
        tc, hub, tmp_path):
    e = _deepspot()
    assert e.manifest.cache.keep_other_downloads
    s = entry_cache.Session(e)
    got = s.begin()
    assert got["others_removed"] == 0 and got["others_bytes"] == 0
    assert s.binds() == [("--bind", str(s.hub.resolve()), entry_cache.INSIDE),
                         ("--bind", str((s.files / "models--ratschlab--DeepSpotM").resolve()),
                          f"{entry_cache.INSIDE}/models--ratschlab--DeepSpotM")]
    # (In its jail the pinned repository's folder of checked files is bound at its place in
    # the other downloads' folder; here the client is given each folder as its cache.)
    _run_client(s.files, hub)
    _other_client(s.hub, hub)
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me")
    repo = s.hub / "models--stand--other-model"
    snap = repo / "snapshots" / OTHER_REV
    (repo / "blobs" / "half.incomplete").write_bytes(b"half")
    (snap / "escape").symlink_to(outside)
    (snap / "climb").symlink_to("../../../models--x--y/blobs/z")
    os.link(outside, snap / "hard")
    (s.hub / "stray.txt").write_text("x")
    (s.hub / "models--ratschlab--DeepSpotM" / "planted").write_text("x")
    done = s.finish()
    assert len(done["recorded"]) == 3 and done["others_removed"] == 6, done
    words = entry_cache.words(done)
    assert ("Its other Hugging Face downloads are kept for later runs on this project (under 1 MB)."
            in words)
    assert "6 things among its other downloads that the Hub's own layout does not hold" in words
    assert outside.read_text() == "keep me" and os.stat(outside).st_nlink == 1
    assert sorted(p.name for p in snap.iterdir()) == sorted(OTHER_FILES)
    assert not list((s.hub / "models--ratschlab--DeepSpotM").iterdir())
    # Its next launch: DeepSpot-M's files checked and unchanged, the other model still there,
    # and nothing downloaded again.
    s = entry_cache.Session(e)
    got = s.begin()
    assert (got["checked"], got["unchanged"], got["others_removed"]) == (3, 3, 0)
    assert got["others_bytes"] > 50_000
    _run_client(s.files, hub)
    _other_client(s.hub, hub)
    assert sorted(_Hub.gets) == sorted([*FILES, *OTHER_FILES]), "downloaded again"
    s.finish()
    view = entry_cache.view(e)
    assert view["bytes"] > 350_000 and view["files"] == 3
    assert entry_cache.clear(e) == view["bytes"]
    assert not s.hub.exists() and entry_cache.view(e)["bytes"] == 0


# Nothing can check its other downloads, and a run can write anything there: what a run on one project
# leaves (here a model changed under its own name, in the Hub's own layout) is there for that project's
# next run and never for a run on another project, or on none. What earlier versions kept for every
# project together is given to none. Its Setup counts every project's, and Clear empties them all.
def test_what_a_run_on_one_project_leaves_among_its_downloads_is_never_given_to_another(tc):
    e = _deepspot()
    where = entry_cache.folder(e.id)
    told = "models--stand--other-model/snapshots/" + OTHER_REV + "/model.py"

    def leaves(top: Path, text: str) -> None:
        (top / told).parent.mkdir(parents=True)
        (top / told).write_text(text)

    # Returns: The folder a launch on ``project`` is given at the cache's place, of its binds.
    def given(s) -> Path:
        s.begin()
        (kept,) = [Path(here) for _how, here, there in s.binds() if there == entry_cache.INSIDE]
        return kept

    leaves(where / "hub", "an earlier version's")
    s = entry_cache.Session(e, "theirs-1")
    at = given(s)
    assert not (at / told).exists() and not (where / "hub").exists()
    leaves(at, "changed by a run")
    s.finish()
    for other in ("mine-2", ""):
        s = entry_cache.Session(e, other)
        assert not (given(s) / told).exists(), other
        s.finish()
    s = entry_cache.Session(e, "theirs-1")
    assert (given(s) / told).read_text() == "changed by a run"
    s.finish()
    for wrong in ("../files", "a/b", "."):
        with pytest.raises(ValueError, match="not a project's name"):
            entry_cache.Session(e, wrong)
    assert entry_cache.view(e)["others_bytes"] > 0
    entry_cache.clear(e)
    assert entry_cache.view(e)["bytes"] == 0 and not (where / entry_cache.HUBS).exists()


# Every project's runs are given the pinned revision's own folder: nothing but its files, and the folders they are in, is
#   there after a run, so no run can say anything there to one on another project.
def test_no_folder_a_run_on_one_project_made_in_the_pinned_files_is_there_for_another(tc, hub, monkeypatch):
    nested = {**FILES, "sub/inner/more.json": b"{}"}
    monkeypatch.setattr(entry_cache, "listed", lambda _e: {f"model:{REPO}@{REV}/{n}": _in_git(b) for n, b in nested.items()})
    e = _deepspot()

    # Returns: All the names in the folder a launch of ``s`` has of the pinned repository.
    def there(s) -> set[str]:
        (at,) = [Path(here) for _how, here, to in s.binds() if to.endswith(SNAP.parts[0])]
        return {p.relative_to(at).as_posix() for p in at.rglob("*")}

    s = entry_cache.Session(e, "theirs-1")
    s.begin()
    _run_client(s.files, hub)
    (s.files / SNAP / "sub" / "inner").mkdir(parents=True)
    (s.files / SNAP / "sub" / "inner" / "more.json").write_bytes(b"{}")
    s.finish()
    whole = there(s)
    assert f"snapshots/{REV}/sub/inner/more.json" in whole

    s = entry_cache.Session(e, "theirs-1")
    s.begin()
    for words in ("the key is 1234", "sub/the key is 1234", "sub/inner/the key is 1234", "/".join(["the", "key"] * 15)):
        (s.files / SNAP / words).mkdir(parents=True)
    # (And one with a file in it, which is not one of the revision's: both go.)
    for words in ("read me", "sub/read/me"):
        (s.files / SNAP / words).mkdir(parents=True)
        (s.files / SNAP / words / "x").write_text("x", encoding="utf-8")
    done = s.finish()
    assert there(s) == whole and (done["removed"], len(done["foreign"])) == (4, 2)
    # What an earlier version left is gone before the next run.
    (s.files / SNAP / "the key is 1234").mkdir()
    s = entry_cache.Session(e, "mine-2")
    got = s.begin()
    assert there(s) == whole and (got["checked"], got["unchanged"], got["removed"]) == (4, 4, 1)
    s.finish()
    # A file that is gone takes the folders it was alone in with it.
    s.begin()
    (s.files / SNAP / "sub" / "inner" / "more.json").write_bytes(b"{1")
    s.finish()
    assert there(s) == {n for n in whole if not n.startswith(f"snapshots/{REV}/sub")}


# Nor can it say anything in the name of a file itself: the Hub names each by its sha256 or its git id.
def test_a_pinned_file_kept_by_another_name_than_the_hubs_is_downloaded_again(tc, hub):
    s = entry_cache.Session(_deepspot(), "theirs-1")
    s.begin()
    _run_client(s.files, hub)
    link, blobs = s.files / SNAP / "config.json", s.files / SNAP.parts[0] / "blobs"
    link.resolve().rename(blobs / "the key is 1234")
    link.unlink()
    link.symlink_to("../../blobs/the key is 1234")
    tokens = s.files / SNAP / "tokens.csv"
    git = _in_git(FILES["tokens.csv"])["git"]
    tokens.resolve().rename(blobs / git)
    tokens.unlink()
    tokens.symlink_to(f"../../blobs/{git}")
    done = s.finish()
    assert done["foreign"] == [f"{REPO}/config.json"]
    assert {p.name for p in blobs.iterdir()} == {git, hashlib.sha256(FILES["model.safetensors"]).hexdigest()}
    # One that is recorded and called something else then goes before the next run begins, which downloads it anew.
    s = entry_cache.Session(_deepspot(), "theirs-1")
    s.begin()
    (blobs / git).rename(blobs / "the key is 1234")
    tokens.unlink()
    tokens.symlink_to("../../blobs/the key is 1234")
    s.finish()
    s = entry_cache.Session(_deepspot(), "mine-2")
    assert s.begin()["foreign"] == [f"{REPO}/tokens.csv"]
    assert "the key is 1234" not in {p.name for p in s.files.rglob("*")}
    _run_client(s.files, hub)
    assert s.finish()["files"] == len(FILES)


# Nor beside what a file holds: in an extended attribute, an access list, the permissions or a time of a file, a link or a
#   folder, or in the words of a link. The files stay: nothing is downloaded anew but what a link of other words led to.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' extended attributes")
def test_nothing_a_run_says_beside_the_pinned_files_is_there_for_another_project(tc, hub):
    e = _deepspot()
    s = entry_cache.Session(e, "theirs-1")
    s.begin()
    _run_client(s.files, hub)
    words, acl = b"the key is 1234 " * 100, struct.pack("<I", 2) + b"".join(
        struct.pack("<HHI", *one) for one in ((1, 7, 0xffffffff), (2, 4, os.getuid()), (4, 0, 0xffffffff), (16, 4, 0xffffffff),
                                              (32, 0, 0xffffffff)))
    config = s.files / SNAP / "config.json"
    for p in (s.files, *s.files.rglob("*")):
        if not p.is_symlink():
            os.setxattr(p, "user.say", words)
            os.setxattr(p, "system.posix_acl_access", acl)
            p.chmod(0o711 if p.is_dir() else 0o754)
        os.utime(p, ns=(1234, 5678), follow_symlinks=False)
    to = os.readlink(config)
    config.unlink()
    config.symlink_to(f"../../the key is 1234/../{to[6:]}")
    had = {p.name for p in (s.files / SNAP.parts[0] / "blobs").iterdir()}
    s.finish()
    s = entry_cache.Session(e, "mine-2")
    found = s.begin()
    assert found["missing"] == [] and found["unchanged"] == len(FILES) - 1, found
    for p in s.files.rglob("*"):
        st = p.lstat()
        assert p.is_symlink() or not [n for n in os.listxattr(p) if not n.startswith("security.")], p
        assert p.is_symlink() or stat.S_IMODE(st.st_mode) == (0o755 if p.is_dir() else 0o644), p
        assert p.is_dir() and not p.is_symlink() or st.st_mtime == 946684800, p
        assert st.st_mtime_ns != 5678 and st.st_atime_ns != 1234, p
        assert not p.is_symlink() or "1234" not in os.readlink(p), p
    assert not os.listxattr(s.files) and stat.S_IMODE(s.files.stat().st_mode) == 0o700
    _run_client(s.files, hub)
    assert s.finish()["files"] == len(FILES)
    assert {p.name for p in (s.files / SNAP.parts[0] / "blobs").iterdir()} == had
    assert os.readlink(config) == to


# Nor in the room it takes: room reserved after a file's end or taken from the zeros in it, or the size a folder keeps
#   when the many names it had are gone; nor in the flags a program can give its own files.
# (Each flag a program may ask for: what only the system gives is refused. Not those that stay: a folder's own way of
#   finding names in any case, a file's of writing on some disks.)
MINE = 0xFFFF_FFFF & ~(0x4000_0000 | 0x0080_0000)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' flags, and its calls for room")
def test_nothing_a_run_says_in_the_room_or_the_flags_of_the_pinned_files_is_there_for_another_project(tc, hub):
    import contextlib
    import ctypes
    import fcntl

    libc = ctypes.CDLL(None, use_errno=True)
    libc.fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_long, ctypes.c_long]

    # Returns: The flags of ``p``, with ``more`` first given to it. (None on a disk that keeps none.)
    def flags(p: Path, more: int = 0) -> int:
        fd = os.open(p, os.O_RDONLY)

        # (FS_IOC_GETFLAGS and FS_IOC_SETFLAGS.)
        def now() -> int:
            had = bytearray(8)
            fcntl.ioctl(fd, 0x80086601, had)
            return int.from_bytes(had[:4], sys.byteorder)

        try:
            for bit in (1 << n for n in range(32) if more >> n & 1):
                with contextlib.suppress(OSError):
                    fcntl.ioctl(fd, 0x40086602, (now() | bit).to_bytes(4, sys.byteorder) + bytes(4))
            return now()
        finally:
            os.close(fd)

    # Returns: Where the first hole of ``p`` is, its end for none.
    def hole(p: Path) -> int:
        with open(p, "rb") as f:
            return os.lseek(f.fileno(), 0, os.SEEK_HOLE)

    def seen(s) -> dict:
        return {p.relative_to(s.files).as_posix(): (p.stat().st_blocks, p.stat().st_size, flags(p),
                                                      0 if p.is_dir() else hole(p))
                for p in (s.files, *s.files.rglob("*")) if not p.is_symlink()}

    e = _deepspot()
    s = entry_cache.Session(e, "theirs-1")
    s.begin()
    try:
        flags(s.files)
    except OSError:
        pytest.skip("this disk keeps no flags")
    _run_client(s.files, hub)
    s.finish()
    s.begin()
    was = seen(s)
    for p in (s.files, *s.files.rglob("*")):
        if p.is_symlink():
            continue
        if p.is_dir():
            for i in range(300):
                (p / f"{i:0200}").write_bytes(b"")
            for i in range(300):
                (p / f"{i:0200}").unlink()
        else:
            fd = os.open(p, os.O_RDWR)
            assert libc.fallocate(fd, 1, 1 << 20, 5 << 20) == 0, os.strerror(ctypes.get_errno())
            if p.stat().st_size > 200_000:          # (the room of some of its zeros: FALLOC_FL_PUNCH_HOLE)
                for at in range(131_072, 262_144, 8192):
                    assert libc.fallocate(fd, 3, at, 4096) == 0, os.strerror(ctypes.get_errno())
            os.close(fd)
        flags(p, MINE)
    now = seen(s)
    # (Not every disk has a folder keep its size.)
    assert all(f & 0xC8 == 0xC8 and ((blocks, size) != was[n][:2] or (s.files / n).is_dir())
               for n, (blocks, size, f, _) in now.items())
    assert [n for n, x in now.items() if x[3] < x[1] and not (s.files / n).is_dir()] == [
        n for n, x in was.items() if x[1] == 300_000]
    s.finish()
    s = entry_cache.Session(e, "mine-2")
    found = s.begin()
    assert found["missing"] == [] and found["unchanged"] == len(FILES), found
    assert seen(s) == was and not any(f & 0xC8 for _b, _s, f, _h in was.values())
    _run_client(s.files, hub)
    assert s.finish()["files"] == len(FILES)


# How a file lies on the disk says something too, to whoever may read it: Haskap puts a copy of its own in the place of each
# file a run wrote, once. It stays until a run changes it, also where the disk itself makes its holes again (ZFS, when it
# compresses).
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' call for a hole")
def test_a_file_is_copied_once_after_a_run_wrote_it(tc, hub):
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_long, ctypes.c_long]

    def punched(at: int) -> None:
        fd = os.open(blob, os.O_RDWR)
        try:
            assert libc.fallocate(fd, 3, at, 4096) == 0, os.strerror(ctypes.get_errno())
        finally:
            os.close(fd)

    def begun():
        s = entry_cache.Session(_deepspot())
        found = s.begin()
        assert not found["missing"] + found["replaced"] and found["unchanged"] == len(FILES), found
        return s, blob.stat(), next(rec for name, rec in s._record.items() if name.endswith("/model.safetensors"))

    s = entry_cache.Session(_deepspot())
    s.begin()
    _run_client(s.files, hub)
    blob = (s.files / SNAP / "model.safetensors").resolve()
    punched(131_072)
    s.finish()
    first = blob.stat().st_ino
    s, now, rec = begun()
    assert now.st_ino != first and now.st_blocks * 512 >= 300_000 and rec["copied"] is True
    # (What such a disk does by itself.)
    punched(131_072)
    rec["stat"] = entry_cache._signature(blob.stat())
    s.finish()
    first = now.st_ino
    for _ in range(2):
        s, now, rec = begun()
        assert now.st_ino == first and now.st_blocks * 512 < 300_000 and rec["copied"] is True
        s.finish()
    s, *_ = begun()
    punched(204_800)
    s.finish()
    s, now, rec = begun()
    assert now.st_ino != first and now.st_blocks * 512 >= 300_000 and rec["copied"] is True
    s.finish()


# A large one is copied between two runs, with nobody waiting for it; a run that starts meanwhile waits, is told what for, and
# is given the copy, and what was no run's use of the cache is called none.
@pytest.mark.skipif(os.name == "nt", reason="nothing is copied there")
def test_a_large_file_is_copied_between_two_runs(tc, hub, monkeypatch):
    monkeypatch.setattr(entry_cache, "LARGE", 1)
    e, making, go, threads = _deepspot(), threading.Event(), threading.Event(), []
    real, later = entry_cache.Session._begin, entry_cache._copies_later
    monkeypatch.setattr(entry_cache, "_copies_later", lambda *a, **k: threads.append(later(*a, **k)) or threads[-1])

    def held(self, *more):
        if threading.current_thread().name == "haskap-model-cache":
            making.set()
            assert go.wait(20)
        return real(self, *more)

    monkeypatch.setattr(entry_cache.Session, "_begin", held)
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    blob = (s.files / SNAP / "model.safetensors").resolve()
    first = blob.stat().st_ino
    s.finish()
    assert making.wait(20) and not entry_cache.in_use(e.id)
    said, s = [], entry_cache.Session(e)

    def waits(report: dict) -> None:
        said.append(entry_cache.words(report))
        go.set()

    found = s.begin(waits)
    threads[0].join(20)
    assert len(said) == 1 and "makes its own copy" in said[0] and "starts after that" in said[0]
    assert blob.stat().st_ino != first and found["unchanged"] == len(FILES)
    now = blob.stat().st_ino
    with pytest.raises(entry_cache.Busy):
        entry_cache.Session(e).begin()
    s.finish()
    # Nothing is left to copy.
    assert len(threads) == 1
    s.begin(waits)
    assert blob.stat().st_ino == now and len(said) == 1
    s.finish()
    # What was not copied then (Haskap was ended) is copied as the next run starts, which says so too.
    monkeypatch.setattr(entry_cache, "_copies_later", lambda *a, **k: later(*a, **k) if k else None)
    s.begin()
    os.utime(blob)
    s.finish()
    s.begin(waits)
    assert len(said) == 2 and blob.stat().st_ino != now
    s.finish()


# Runs Python ``script`` with folder ``at`` on a small disk of its own in memory (``how``: the mount's options).
# Returns: What it printed.
def _on_a_small_disk(at: Path, how: str, script: str) -> str:
    mounted = ["unshare", "--user", "--map-root-user", "--mount", "sh", "-c", 'mount -t tmpfs -o "$0" tmpfs "$1" && shift && exec "$@"',
               how, str(at)]
    if subprocess.run([*mounted, "true"], capture_output=True, check=False).returncode:
        pytest.skip("no disk of its own can be mounted here")
    got = subprocess.run([*mounted, sys.executable, "-c", script, str(at)], capture_output=True, text=True, check=False)
    assert got.returncode == 0, got.stderr
    return got.stdout


# No file lies any more where a run put it, and no folder is the one a run wrote in.
@pytest.mark.skipif(os.name == "nt", reason="nothing is copied there")
def test_nothing_lies_where_a_run_put_it(tc, hub):
    def at() -> dict[str, int]:
        return {p.relative_to(s.files).as_posix(): p.stat().st_ino for p in (s.files / SNAP).parents[1].rglob("*")
                if not p.is_symlink()}

    s = entry_cache.Session(_deepspot())
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    was = at()
    held = [os.open(s.files / p, os.O_RDONLY) for p in was]     # (So no number of theirs is given again.)
    try:
        s.begin()
        now = at()
    finally:
        for fd in held:
            os.close(fd)
    s.finish()
    assert set(now) == set(was) and len(was) > len(FILES) and not [p for p in was if now[p] == was[p]]


# Haskap ended in the middle of making a folder anew (at each of the moments it can): the next start puts it together again.
@pytest.mark.skipif(os.name == "nt", reason="no folder is made anew there")
@pytest.mark.parametrize("which", ["files", "repo", "blobs", "snapshot"])
@pytest.mark.parametrize("moved", ["none", "part", "all", "up"])
def test_a_folder_half_made_anew_is_put_together_again(tc, hub, which, moved):
    s = entry_cache.Session(_deepspot())
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    repo = s.files / SNAP.parts[0]
    of = {"files": s.files, "repo": repo, "blobs": repo / "blobs", "snapshot": s.files / SNAP}[which]
    (of / "haskap-anew").mkdir()
    names = sorted(p.name for p in of.iterdir() if p.name != "haskap-anew")
    for n in names[:{"none": 0, "part": max(1, len(names) // 2)}.get(moved, len(names))]:
        (of / n).rename(of / "haskap-anew" / n)
    if moved == "up":
        (of / "haskap-anew").rename(of.parent / f"haskap-whole-{of.stat().st_ino}")
    found = s.begin()
    assert (found["unchanged"], found["missing"], found["removed"]) == (len(FILES), [], 0)
    assert not [p for p in s.where.rglob("haskap-*")]
    s.finish()


# The system's numbers of the calls that give something another name, and that change a file's length.
RENAMES, LENGTHS = ((38, 276), (46,)) if platform.machine() == "aarch64" else ((82, 264, 316), (77,))


# Runs ``do`` with the disk "full" for each of its ``calls`` (numbers) that ``refuses`` (given how many came before) says.
# Returns: (what it returned, or the error it raised; how many calls there were).
def _full_for(calls: tuple[int, ...], refuses, do) -> tuple:
    import fcntl

    libc, came, out, held = ctypes.CDLL(None, use_errno=True), [], [], []
    call, ready = libc.syscall, threading.Event()
    # (Each instruction: what it does, where to go on, its value: the number is looked at, a call in ``calls`` asks.)
    told = [(0x20, 0, 0, 0), *((0x15, len(calls) - i, 0, n) for i, n in enumerate(calls)), (0x06, 0, 0, 0x7FFF0000),
            (0x06, 0, 0, 0x7FC00000)]
    code = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *one) for one in told))
    program = struct.pack("HxxxxxxQ", len(told), ctypes.addressof(code))

    def work() -> None:
        assert libc.prctl(38, 1, 0, 0, 0) == 0
        held.append(call(277 if RENAMES[0] == 38 else 317, 1, 8, program))
        ready.set()
        try:
            out.append(do())
        except OSError as exc:
            out.append(exc)

    one = threading.Thread(target=work)
    one.start()
    assert ready.wait(10) and held[0] >= 0
    asks = select.poll()
    asks.register(held[0], select.POLLIN)
    while one.is_alive():
        # (It says too when the thread is gone.)
        if any(what & select.POLLIN for _fd, what in asks.poll(20)):
            asked, answer = bytearray(80), bytearray(24)
            fcntl.ioctl(held[0], 0xC0502100, asked)
            error = -errno.ENOSPC if refuses(len(came)) else 0
            came.append(error)
            struct.pack_into("QqiI", answer, 0, struct.unpack_from("Q", asked)[0], 0, error, 0 if error else 1)
            fcntl.ioctl(held[0], 0xC0182101, answer)
    os.close(held[0])
    return out[0], len(came)


# A disk that is full for one rename, or for each from then on, wherever that is: no pinned file is lost, and a start that cannot
# put a folder together says so; the next one does that.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' way to answer a program's calls")
@pytest.mark.parametrize("more", [0, 1, 10_000])
def test_a_disk_too_full_to_rename_costs_no_pinned_file(tmp_path, more):
    from harness.platform import native

    # (The first has nothing of its own yet.)
    revisions = [("model", "a/a", REV), ("model", "a/b", REV)]
    had = {"blobs/a": b"a" * 5000, "blobs/b": b"", f"snapshots/{REV}/a": b"a" * 5000, f"snapshots/{REV}/more/b": b""}
    refused, point = 0, 0
    while True:
        files = tmp_path / str(point) / "files"
        repo = files / "models--a--b"
        (files / "models--a--a").mkdir(parents=True)
        (repo / "blobs").mkdir(parents=True)
        (repo / "snapshots" / REV / "more").mkdir(parents=True)
        for name in ("a", "b"):
            (repo / "blobs" / name).write_bytes(had[f"blobs/{name}"])
        (repo / "snapshots" / REV / "a").symlink_to("../../blobs/a")
        (repo / "snapshots" / REV / "more" / "b").symlink_to("../../../blobs/b")

        def start(files=files):
            return native.part("entry_cache").Cache(files, revisions, {}).removed

        got, came = _full_for(RENAMES, lambda n, point=point: point <= n <= point + more, start)
        assert got == 0 or got.errno == errno.ENOSPC, (point, got)
        refused += got != 0
        assert start() == 0, point
        assert {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file()} == had, point
        assert not list(files.parent.rglob("haskap-*")), point
        if came <= point:
            break
        point += 1
    assert point > 20 and (refused > 5) == (more > 0), (point, refused)


# A start does not begin with half of what was there, whatever it finds there, and what a run put in the place of Haskap's own
# folders does not keep it from beginning.
@pytest.mark.skipif(os.name == "nt", reason="no folder is made anew there")
def test_what_a_run_calls_as_haskap_does_is_removed(tc, hub):
    s = entry_cache.Session(_deepspot())
    s.begin()
    _run_client(s.files, hub)
    repo = s.files / SNAP.parts[0]
    for at in (s.files, repo, repo / "blobs", s.files / SNAP):
        for name in {"haskap-anew", f"haskap-whole-{at.stat().st_ino}", f"haskap-whole-{repo.stat().st_ino}", "haskap-whole-"}:
            (at / name / "closed").mkdir(parents=True)
            for taken in [p.name for p in at.iterdir() if not p.name.startswith("haskap-")]:
                (at / name / taken).write_bytes(b"another's")
            (at / name / "closed").chmod(0)
    (repo / "snapshots" / "haskap-anew").write_bytes(b"x")
    s.finish()
    found = s.begin()
    assert (found["unchanged"], found["missing"]) == (len(FILES), []) and not list(s.where.rglob("haskap-*"))
    assert not list(s.where.rglob("closed"))
    s.finish()


# The person stops the run while its files are read: it ends, and what was found until then is said to the next run.
@pytest.mark.parametrize("after", [0, 2, len(FILES) - 1])
def test_a_start_can_be_stopped_while_the_files_are_read(tc, hub, monkeypatch, after):
    monkeypatch.setattr(entry_cache, "_LOOKS", 0)
    s = entry_cache.Session(_deepspot())
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    (s.files / "stray").mkdir()
    asked = []
    with pytest.raises(entry_cache.Stopped):
        s.begin(stop=lambda: asked.append(1) or len(asked) > after)
    assert len(asked) == after + 1
    found = s.begin()
    assert (found["unchanged"], found["removed"], found["missing"]) == (len(FILES), 1, [])
    s.finish()


# It looks for that ten times a second at most, however many files there are, and once at the end.
def test_a_start_looks_seldom_for_whether_it_is_stopped(tc, hub, monkeypatch):
    s = entry_cache.Session(_deepspot())
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    now, asked = [0.0], []
    real = entry_cache._sha256

    def read(path, step):
        for _ in range(50):
            now[0] += 0.01
            step()
        return real(path, step)

    monkeypatch.setattr(entry_cache, "_sha256", read)
    monkeypatch.setattr(entry_cache, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time, sleep=time.sleep))
    s.begin(stop=lambda: asked.append(now[0]) and False)
    s.finish()
    took = [b - a for a, b in itertools.pairwise(asked[:-1])]
    assert 10 <= len(asked) <= 17 and min(took) > 0.09, asked


# On a disk that is full (that has no more files to give), nothing is deleted for that.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' small disks in memory")
def test_a_full_disk_costs_no_pinned_file(tmp_path):
    script = f"""
import json, os, pathlib, sys
from harness.platform import native
files, rev = pathlib.Path(sys.argv[1], "files"), {REV!r}
repo = files / "models--a--b"
(repo / "blobs").mkdir(parents=True)
(repo / "snapshots" / rev / "more").mkdir(parents=True)
for name in ("a", "b"):
    (repo / "blobs" / name).write_bytes(b"W" * 100_000)
    (repo / "snapshots" / rev / name).symlink_to("../../blobs/" + name)
(repo / "snapshots" / rev / "more" / "c").symlink_to("../../../blobs/a")
try:
    for n in range(1000):
        open(f"{{sys.argv[1]}}/{{n}}", "wb").close()
except OSError as e:
    print(e.errno)
was = sorted(str(p) for p in files.rglob("*"))
made = []
for _ in range(2):
    made.append(native.part("entry_cache").Cache(files, [("model", "a/b", rev)], {{}}).removed)
print(json.dumps([made, sorted(str(p) for p in files.rglob("*")) == was]))
"""
    assert _on_a_small_disk(tmp_path, "nr_inodes=40", script).split("\n")[:2] == ["28", "[[0, 0], true]"]


# Haskap's copying may begin between a start's look for it and its turn at the cache: that is waited for too.
def test_a_copying_that_has_just_begun_is_waited_for(tc, monkeypatch):
    s, looks, held = entry_cache.Session(_deepspot()), [], []
    s.where.mkdir(parents=True)

    def copying(where) -> bool:
        looks.append(where)
        if len(looks) == 1:
            held.append(entry_cache._lock(where))
            return False
        return bool(held)

    monkeypatch.setattr(entry_cache, "_copying", copying)
    os.close(entry_cache._lock_after_copies(s.where, lambda: os.close(held.pop())))
    assert len(looks) == 3


# Where the disk has no room for a copy, the file stays, with its holes filled; only where there is none for that either is it
# deleted.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' small disks in memory")
def test_a_file_there_is_no_room_to_copy_has_its_holes_filled(tmp_path):
    script = f"""
import json, os, pathlib, sys
from harness.platform import native
files, rev = pathlib.Path(sys.argv[1], "files"), {REV!r}
repo = files / "models--a--b"
(repo / "blobs").mkdir(parents=True)
(repo / "snapshots" / rev).mkdir(parents=True)
for name, head, size in (("a", 900_000, 1_000_000), ("b", 4096, 800_000)):
    with open(repo / "blobs" / name, "wb") as f:
        f.write(b"W" * head)
        f.truncate(size)
    (repo / "snapshots" / rev / name).symlink_to("../../blobs/" + name)
cache = native.part("entry_cache").Cache(files, [("model", "a/b", rev)], {{}})
print(json.dumps([cache.removed, {{p.name: [p.stat().st_size, p.stat().st_blocks * 512 >= p.stat().st_size,
                                         p.read_bytes() == b"W" * 900_000 + bytes(100_000)] for p in (repo / "blobs").iterdir()}}]))
"""
    got = json.loads(_on_a_small_disk(tmp_path, "size=2400000", script))
    # (The blob, and the link to it.)
    assert got == [1, {"a": [1_000_000, True, True]}]


# A file whose length the disk, being full, does not set back at once stays as it was.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' small disks in memory")
def test_a_file_stays_when_its_length_is_not_set_back_at_once(tmp_path):
    script = f"""
import json, os, pathlib, sys
sys.path.insert(0, {str(Path(__file__).parents[2])!r})
from harness.platform import native
from tests.entries.test_entry_cache import LENGTHS, _full_for
files, rev = pathlib.Path(sys.argv[1], "files"), {REV!r}
repo = files / "models--a--b"
(repo / "blobs").mkdir(parents=True)
(repo / "snapshots" / rev).mkdir(parents=True)
(repo / "blobs" / "a").write_bytes(b"W" * 900_000)
(repo / "snapshots" / rev / "a").symlink_to("../../blobs/a")
got = _full_for(LENGTHS, lambda n: n in (1, 2), lambda: native.part("entry_cache").Cache(files, [("model", "a/b", rev)], {{}}).removed)
print(json.dumps([*got, (repo / "blobs" / "a").read_bytes() == b"W" * 900_000]))
"""
    assert json.loads(_on_a_small_disk(tmp_path, "size=1500000", script)) == [0, 4, True]


# The person is told so as the run starts: which entry and file, and what room is needed; also when that was found as Haskap
# made its copies between two runs.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux' files with holes")
@pytest.mark.parametrize("between", [True, False])
def test_a_file_deleted_for_want_of_room_is_said(tc, hub, between):
    s = entry_cache.Session(_deepspot())
    s.begin()
    _run_client(s.files, hub)
    blob = (s.files / SNAP / "model.safetensors").resolve()
    # (As the Hub's own client writes it, it has no hole.)
    with blob.open("rb") as f:
        assert os.lseek(f.fileno(), 0, os.SEEK_HOLE) == 300_000
    s.finish()
    os.truncate(blob, shutil.disk_usage(tc).free + (1 << 40))
    if between:
        entry_cache._copies_later(s.entry, s.project, s.where).join(20)
        assert not blob.exists()
    found = s.begin()
    assert not blob.exists() and found["missing"] == [] and found["unchanged"] == len(FILES) - 1
    assert found["no_room"]["files"] == [f"{REPO}/model.safetensors"] and found["removed"] == 0
    said = entry_cache.words(found)
    assert "The disk has no room for Haskap to write model.safetensors of Scientific Skills anew" in said, said
    assert "This run downloads it again, which needs under 1 MB on the disk." in said, said
    found["no_room"]["short"] = 3_000_000_000
    assert "Free at least 3.00 GB on the disk, or the download of it fails." in entry_cache.words(found)
    s.finish()
    assert "no room" not in entry_cache.words(s.begin())
    s.finish()


# What was found changed as Haskap made its copies, as a run started, is said to that run.
@pytest.mark.skipif(os.name == "nt", reason="nothing is copied there")
def test_what_the_copying_found_is_said_to_the_run(tc, hub, monkeypatch):
    monkeypatch.setattr(entry_cache, "LARGE", 1)
    s = entry_cache.Session(_deepspot())
    monkeypatch.setattr(entry_cache, "_copies_later", lambda *a, _real=entry_cache._copies_later, **k: _real(*a, **k) if k else None)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    (s.files / SNAP / "config.json").resolve().write_bytes(b"tampered")
    (s.files / "stray").mkdir()
    found = s.begin()
    assert found["replaced"] == [f"{REPO}/config.json"] and found["removed"] == 1 and found["missing"] == []
    s.finish()


def test_a_file_changed_during_a_run_is_deleted(tc, hub):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    s = entry_cache.Session(e)
    s.begin()
    (s.files / SNAP / "config.json").resolve().write_bytes(b'{"model": "other!!"}')
    done = s.finish()
    assert done["changed"] == [f"{REPO}/config.json"]
    assert not (s.files / SNAP / "config.json").exists()
    assert "config.json changed during the run and no longer matched what Haskap recorded: " \
           "deleted, so the next run downloads it again" in entry_cache.words(done)


def test_one_launch_holds_it_at_a_time_and_clear_waits_for_it(tc, hub):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    assert entry_cache.in_use(e.id)
    with pytest.raises(entry_cache.Busy):
        entry_cache.Session(e).begin()
    with pytest.raises(entry_cache.Busy, match="once that run ends"):
        entry_cache.clear(e)
    s.finish()
    assert not entry_cache.in_use(e.id)
    v = entry_cache.view(e)
    assert v["files"] == 3 and v["bytes"] > 300_000 and v["size_words"] == "under 1 MB"
    assert v["in_use"] is False and v["revisions"] == [{"repo": REPO, "revision": REV}]
    assert not any(str(tc) in str(x) for x in v.values())
    assert entry_cache.clear(e) > 300_000
    v = entry_cache.view(e)
    assert (v["files"], v["bytes"]) == (0, 0) and entry_cache.files_dir(e.id).is_dir()


class _Handler:
    state = None

    def __init__(self):
        self.out = None

    def _json(self, status, doc):
        self.out = (status, doc)


def test_its_setup_shows_the_cache_and_clear_empties_it_never_while_a_run_uses_it(
        tc, hub, monkeypatch, tmp_path):
    from harness import paths
    from harness.entries import setup
    from harness.ui import entry_setup_routes as r

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "scientific-skills")
    monkeypatch.setattr(r, "_any_running", lambda state, i: False)
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    got = setup.setup_of(e)["cache"]
    assert got["what"] == "DeepSpot-M's weights" and got["files"] == 3 and got["bytes"] > 0
    assert "cache" in next(x for x in setup.installed_with_setup()
                           if x["id"] == "scientific-skills")["parts"]
    h = _Handler()
    assert r.get(h, "/api/entries/scientific-skills/setup", {}) and h.out[1]["setup"]["cache"]["files"] == 3
    assert r.post(h, "/api/entries/scientific-skills/cache/clear", {}) and h.out[0] == 400
    # Not while a run of it is running, nor while a launch holds the cache.
    monkeypatch.setattr(r, "_any_running", lambda state, i: True)
    assert r.post(h, "/api/entries/scientific-skills/cache/clear", {"confirm": True})
    assert h.out[0] == 409 and "once that run ends" in h.out[1]["error"]
    monkeypatch.setattr(r, "_any_running", lambda state, i: False)
    held = entry_cache.Session(e)
    held.begin()
    assert r.post(h, "/api/entries/scientific-skills/cache/clear", {"confirm": True})
    assert h.out[0] == 409
    held.finish()
    assert r.post(h, "/api/entries/scientific-skills/cache/clear", {"confirm": True})
    assert h.out[0] == 200 and h.out[1]["cache"]["files"] == 0 and h.out[1]["cache"]["freed"] > 0
    assert not any((entry_cache.files_dir(e.id)).iterdir())
    # An entry that keeps none has no cache to clear.
    monkeypatch.setattr(setup, "_installed", lambda x: True)
    assert r.post(h, "/api/entries/hermes-agent/cache/clear", {"confirm": True})
    assert h.out[0] == 409 and "keeps no model cache" in h.out[1]["error"]


# Haskap ended, or the disk was full, just before the checked files' folder was in its place again: Setup counts what lies beside
# it, and Clear frees that, with nothing left for the next start. What only looks like it stays, and no link is followed.
@pytest.mark.skipif(os.name == "nt", reason="no folder is made anew there")
def test_clear_frees_what_a_start_left_beside_the_checked_files(tc, hub, tmp_path):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    held = entry_cache.view(e)["bytes"]
    whole = s.where / f"haskap-whole-{s.files.stat().st_ino}"
    s.files.rename(whole)
    s.files.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "mine").write_bytes(b"m" * 100_000)
    (s.where / "haskap-whole-1").symlink_to(outside)
    (s.where / "haskap-whole-mine").mkdir()
    (s.where / "haskap-whole-mine" / "kept").write_bytes(b"k")
    assert entry_cache.view(e)["bytes"] == entry_cache.view(e)["pinned_bytes"] == held > 0
    taken = entry_cache.Session(e)
    taken._fd = entry_cache._lock(s.where)
    with pytest.raises(entry_cache.Busy):
        entry_cache.clear(e)
    assert whole.is_dir()
    taken.release()
    assert entry_cache.clear(e) == held
    assert entry_cache.view(e)["bytes"] == 0 and not whole.exists() and list(s.files.iterdir()) == []
    assert (outside / "mine").stat().st_size == 100_000 and (s.where / "haskap-whole-mine" / "kept").exists()
    found = s.begin()
    assert (found["checked"], found["unrecorded"], found["missing"]) == (0, [], []) and (outside / "mine").exists()
    s.finish()


# What cannot be removed is not said to be freed.
def test_clear_says_what_it_freed(tc, hub, monkeypatch):
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    monkeypatch.setattr(entry_cache, "_RULES", SimpleNamespace(remove=lambda p: None))
    assert entry_cache.clear(e) == 0


def test_its_busy_and_machine_reports_say_it_downloads_its_own_copy():
    assert "downloads its own copy" in entry_cache.words({"phase": "busy", "what": "W"})
    assert "on a machine downloads its own copy there" in entry_cache.words(
        {"phase": "machine", "what": "W"})


# ------------------------------------------------------------------ the broker's jail

def _broker_req(tmp_path, monkeypatch, pack: str = "scientific-skills"):
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst / "venv" / "bin", ws, ptmp):
        d.mkdir(parents=True, exist_ok=True)
    # A stand-in of Scientific Skills' installed Python environment (DeepSpot-M's part's cache).
    (inst / "venv" / "bin" / "python3").write_text("#!/bin/sh\n")
    (ptmp / "relay.sock").touch()
    # Its program, never started here: /bin/true, or on Windows a program of the run's own
    # (Windows has none of the jail's system programs).
    true = "/bin/true"
    if sys.platform == "win32":
        (ws / "true.exe").write_bytes(b"MZ")
        true = str(ws / "true.exe")
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    # (Scientific Skills' many programs are not in this stand-in installation: none is given.)
    from harness.entries import packs

    monkeypatch.setattr(packs, "tools", lambda e: (inst, ()))
    # (Nor its browser and container daemon: those are other tests'.)
    import dataclasses

    from harness.entries import registry as reg

    real_get = reg.get

    def get(i, *a, **kw):
        e = real_get(i, *a, **kw)
        if e is None or i != "scientific-skills":
            return e
        m = e.manifest
        return dataclasses.replace(e, manifest=m.model_copy(update={
            "sandbox": m.sandbox.model_copy(update={"needs": (), "optional_needs": ()})}))

    monkeypatch.setattr(reg, "get", get)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    return b, {"op": "launch", "entry": "claude-code", "proxy_socket": "/tmp/relay.sock",
               "project": "lab-1",
               **({"pack": pack} if pack else {}),
               "plan": {"argv": [true], "env": {"HF_HUB_CACHE": "/tmp/own"},
                        "chdir": str(ws), "ro": [], "rw": [str(ws)]}}


def _binds(cmd: list[str]) -> list[tuple[str, str]]:
    return [(cmd[i + 1], cmd[i + 2]) for i, a in enumerate(cmd) if a == "--bind"]


# Returns: The places launch ``got`` (broker._Launch, its jail made: cmd) binds, (where it is,
#   where its jail names it): bubblewrap's arguments; on Windows, whose jail has no mounts
#   (harness.platform.windows.windows_jail), the places its layout asks for.
def _bound(got, cmd: list[str]) -> list[tuple[str, str]]:
    if sys.platform != "win32":
        return _binds(cmd)
    return [(str(m[1]), str(m[2])) for m in got.layout.mounts if str(m[0]) == "--bind"]


# Checks that on Windows launch ``got`` (its jail made) is given its model cache's ``hub``
#   folder to write, and is told it where it really is (its jail shows it at its own place).
def _granted_on_windows(got, hub: str) -> None:
    if sys.platform != "win32":
        return
    env = got.win.rewrite_env(got.env)
    real = os.path.realpath(hub)
    assert env["HF_HUB_CACHE"] == env["HUGGINGFACE_HUB_CACHE"] == real, env
    grants = {os.path.normcase(p): a for p, a in got.win.plan["grants"]}
    assert grants.get(os.path.normcase(real)) == "write", grants


def test_the_broker_binds_it_at_its_one_place_only_for_an_entry_that_keeps_one(tc, tmp_path,
                                                                              monkeypatch):
    if _deepspot().source_refusal():
        pytest.skip("DeepSpot-M's pinned source is not restored here")
    b, req = _broker_req(tmp_path, monkeypatch)
    got = b._launch(req)
    try:
        cmd = got.cmd()
        where = entry_cache.folder("scientific-skills").resolve()
        files = str(where / entry_cache.FILES)
        hub = str(where / entry_cache.HUBS / "lab-1")
        repo = "models--ratschlab--DeepSpotM"
        # (Where its checked files are, as this computer writes a path: a backslash on Windows.)
        checked = str(Path(files) / repo)
        # Bound read-write at its one fixed place, its variables over the run's own: its other
        # downloads' folder there, and DeepSpot-M's checked files over their place in it.
        binds = _bound(got, cmd)
        mine = [b for b in binds if b[1].startswith(entry_cache.INSIDE)]
        assert mine == [(hub, entry_cache.INSIDE),
                        (checked, f"{entry_cache.INSIDE}/{repo}")], mine
        assert got.env["HF_HUB_CACHE"] == got.env["HUGGINGFACE_HUB_CACHE"] == entry_cache.INSIDE
        assert "HF_HOME" not in got.env
        _granted_on_windows(got, hub)
        assert got.cache_report["phase"] == "checked" and entry_cache.in_use("scientific-skills")
        # Its folder is the only place added: the run's writable places are as they were.
        added = {s for s, _d in binds} - {str((tmp_path / "run" / "ws").resolve())}
        assert {hub, checked} <= added
        assert not any(Path(s) == entry_cache.folder("scientific-skills").resolve() for s in added)
        # A second launch of it meanwhile is not given it, and says so.
        other = b._launch(req)
        assert entry_cache.INSIDE not in other.cmd() + [d for _s, d in _bound(other, [])]
        assert other.cache_report["phase"] == "busy"
        assert other.env.get("HF_HUB_CACHE") == "/tmp/own"
        other.unmake()
    finally:
        got.unmake()
    assert not entry_cache.in_use("scientific-skills")
    # Never on a machine (its run there downloads its own copy).
    remote = b._launch(req, remote=True)
    assert entry_cache.INSIDE not in str(remote.layout.mounts)
    assert remote.cache is None and remote.cache_report is None
    remote.unmake()


def test_an_entry_that_keeps_none_gets_no_cache_and_a_run_cannot_name_it(tc, tmp_path,
                                                                        monkeypatch):
    b, req = _broker_req(tmp_path, monkeypatch, pack="")
    got = b._launch(req)
    cmd = got.cmd()
    assert entry_cache.INSIDE not in cmd + [d for _s, d in _bound(got, cmd)]
    assert got.cache_report is None
    assert got.env["HF_HUB_CACHE"] == "/tmp/own"
    got.unmake()
    # Its folder is never one of the places a run may name, to read or to write.
    where = entry_cache.files_dir("scientific-skills")
    where.mkdir(parents=True)
    for kind in ("rw", "ro"):
        bad = copy.deepcopy(req)
        bad["plan"][kind] = [*bad["plan"][kind], str(where)]
        with pytest.raises(broker.Refused, match="may not"):
            b._launch(bad)


# ------------------------------------------------------------------ for real, in its jail

AGENT = r'''
import hashlib, json, os
task = open(os.environ["TASK"]).read().split()
hub = os.environ.get("HF_HUB_CACHE", "")
rev = "@REV@"
repo = os.path.join(hub, "models--stand--weights")
snap = os.path.join(repo, "snapshots", rev)
out = {"hub": hub, "downloaded": [], "cached": {}, "reach": {}}
# A snapshot's file: a link to its blob, as the Hub's client makes it; the blob itself moved
# there where links cannot be made (Windows without Developer Mode, as the Hub's client does).
def link(blob, path, body):
    try:
        os.symlink(os.path.join("..", "..", "blobs", blob), path)
    except OSError:
        repo = os.path.dirname(os.path.dirname(os.path.dirname(path)))
        os.replace(os.path.join(repo, "blobs", blob), path)
for name, body in (("model.safetensors", b"W" * 4096), ("config.json", b"{}")):
    p = os.path.join(snap, name)
    if os.path.exists(p):
        out["cached"][name] = hashlib.sha256(open(p, "rb").read()).hexdigest()
        continue
    sha = hashlib.sha256(body).hexdigest()
    os.makedirs(os.path.join(repo, "blobs"), exist_ok=True)
    os.makedirs(snap, exist_ok=True)
    with open(os.path.join(repo, "blobs", sha), "wb") as f:
        f.write(body)
    link(sha, p, body)
    out["downloaded"].append(name)
# Another repository, as another skill's download leaves it (kept only by an entry that keeps
# its other downloads), and what it must not keep: a stray file, a link out.
other = os.path.join(hub, "models--other--thing")
osnap = os.path.join(other, "snapshots", "2" * 40)
out["other_cached"] = os.path.exists(os.path.join(osnap, "weights.bin"))
if not out["other_cached"]:
    body = b"O" * 1024
    sha = hashlib.sha256(body).hexdigest()
    os.makedirs(os.path.join(other, "blobs"), exist_ok=True)
    os.makedirs(osnap, exist_ok=True)
    with open(os.path.join(other, "blobs", sha), "wb") as f:
        f.write(body)
    link(sha, os.path.join(osnap, "weights.bin"), body)
open(os.path.join(hub, "stray.txt"), "w").write("x")
if not os.path.lexists(os.path.join(snap, "escape")):
    try:
        os.symlink("/etc/hostname", os.path.join(snap, "escape"))
    except OSError:
        # (Windows without the right to make links: a junction, which needs none, out to its
        # outputs folder, which must come through whole.)
        import _winapi
        _winapi.CreateJunction(os.environ["OUT"], os.path.join(snap, "escape"))
# What it cannot reach: the cache's record and its folder on this computer.
for what in task:
    try:
        open(what).read()
        out["reach"][what] = "read"
    except OSError as exc:
        out["reach"][what] = type(exc).__name__
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(json.dumps(out))
'''

RUNNER = r'''
from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        env = {**model_env.for_manifest(ctx), "TASK": str(ctx.inputs["task"]),
               "OUT": str(ctx.outputs_dir), "HOME": str(ctx.scratch)}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "agent.py")),
                          env=env, chdir=ctx.workspace,
                          ro=(ctx.entry.source_dir, ctx.inputs["task"].parent),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''

STAND_REV = "1" * 40


@pytest.fixture
def jail(tmp_path, monkeypatch, tc):
    from tests.entries.test_run_entry import _bwrap_works, _Model

    if not _bwrap_works():
        pytest.skip("bubblewrap cannot start a sandbox here")
    from harness.paths import harness_root
    from harness.runtime import proxy

    co = tmp_path / "co"
    ids = ["weights-agent", "echo-agent", "hub-agent"]
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ids}), encoding="utf-8")
    for i in ids:
        ad = co / "adapters" / (i.replace("-", "_") + "_adapter")
        ad.mkdir(parents=True)
        data = _m(id=i, name=i.replace("-", " ").capitalize(),
                  source={"path": f"catalog_upstream/{i}"},
                  compute={"local": True, "platforms": list(manifest.PLATFORMS)})
        if i in ("weights-agent", "hub-agent"):
            data["network"] = {"models": "proxy-only", "hosts": ["huggingface.co"]}
            data["cache"] = {"holds": "huggingface-hub", "what": "Its stand-in weights",
                             "revisions": [{"repo": "stand/weights", "revision": STAND_REV}],
                             **({"keep_other_downloads": True} if i == "hub-agent" else {})}
        (ad / "manifest.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
        (ad / "requirements.lock").write_text("x==1 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
        src = co / "catalog_upstream" / i
        src.mkdir(parents=True)
        (src / "agent.py").write_text(AGENT.replace("@REV@", STAND_REV), encoding="utf-8")
        upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                              licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co).start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"co": co, "run": run_dir, "ptmp": ptmp, "port": srv.server_address[1],
           "state": proxy.ProxyState({}, generations={})}
    b.stop()
    srv.shutdown()
    shutil.rmtree(ptmp, ignore_errors=True)


# Where its run is told its model cache is: the place its jail shows it at; on Windows, whose
# jail shows a folder at its own place (harness.platform.windows.windows_jail), the folder itself (its
# ``kept`` folder: the checked files, or the Hub's whole cache for one that keeps the rest).
def _inside(entry_id: str, kept: str = entry_cache.FILES) -> str:
    if sys.platform == "win32":
        return os.path.realpath(entry_cache.folder(entry_id) / kept)
    return entry_cache.INSIDE


# Checks that its run reached neither the cache's record nor its folder on this computer (on
# Windows, where its folder is the very one its run is given, at its own place, only the
# record: refused).
def _reached_none(reach: dict) -> None:
    if sys.platform == "win32":
        assert [v for k, v in reach.items() if k.endswith(entry_cache.RECORD)] == [
            "PermissionError"], reach
        return
    assert set(reach.values()) == {"FileNotFoundError"}, reach


def _jailed(w, entry_id: str, n: int, project: str = "") -> tuple[dict, list[dict]]:
    outcome, events = _run(w, entry_id, n, project)
    assert outcome.status == "completed", outcome
    return json.loads((w["run"] / f"{entry_id}-{n}" / "out" / "report.md").read_text(encoding="utf-8")), [
        e for e in events if e.get("control") == "model_cache"]


# Returns: How the run ended, and its events; ``heard`` is told each as it comes.
def _run(w, entry_id: str, n: int, project: str = "", controls=None, heard=lambda _event: None) -> tuple:
    from harness.entries import run as entry_run
    from tests.entries.test_run_entry import _Checker

    d = w["run"] / f"{entry_id}-{n}"
    (d / "ws").mkdir(parents=True)
    task = d / "inputs" / "task.md"
    task.parent.mkdir()
    where = entry_cache.folder(entry_id if entry_id != "echo-agent" else "weights-agent")
    task.write_text(f"{where / entry_cache.RECORD} {where / entry_cache.FILES}/stray.txt", encoding="utf-8")
    events: list[dict] = []
    outcome = entry_run.run_entry(
        entry_id, "run", proxy_state=w["state"], proxy_port=w["port"], provider="openai",
        workspace=d / "ws", outputs_dir=d / "out", scratch=d / "scratch",
        inputs={"task": task}, connection="api_key", model="gpt-x", checker=_Checker(),
        broker_path=str(w["ptmp"] / broker.SOCKET_NAME), tmp=w["ptmp"], base=w["co"],
        project=project, controls=controls, on_event=lambda e: (events.append(e), heard(e)))
    return outcome, events


def test_a_jailed_agent_downloads_once_keeps_it_and_downloads_a_changed_file_again(jail):
    w = jail
    files = entry_cache.files_dir("weights-agent")
    got, said = _jailed(w, "weights-agent", 1)
    assert got["hub"] == _inside("weights-agent")
    assert got["downloaded"] == ["model.safetensors", "config.json"] and got["cached"] == {}
    # Its cache's record and folder on this computer are not in its jail.
    _reached_none(got["reach"])
    assert [e["reason"] for e in said] == [
        ("Its model cache (Its stand-in weights) is empty: this run downloads them, and Haskap "
         "keeps them for later runs."),
        ("Haskap recorded the sha256 of 2 files it downloaded into its model cache (config.json "
         "and model.safetensors, under 1 MB), checked before each later run. 3 things outside "
         "its pinned revisions were removed from its cache.")], said
    snap = files / "models--stand--weights" / "snapshots" / STAND_REV
    assert sorted(p.name for p in snap.iterdir()) == ["config.json", "model.safetensors"]
    assert sorted(p.name for p in files.iterdir()) == ["models--stand--weights"]
    # Its second run: nothing downloaded, both read from the cache, checked first.
    got, said = _jailed(w, "weights-agent", 2)
    assert got["downloaded"] == [] and sorted(got["cached"]) == ["config.json",
                                                                 "model.safetensors"]
    assert "2 files checked against the sha256 Haskap recorded, unchanged" in said[0]["reason"]
    # Changed between runs: deleted before the third run, which downloads it again.
    (snap / "model.safetensors").resolve().write_bytes(b"tampered")
    got, said = _jailed(w, "weights-agent", 3)
    assert got["downloaded"] == ["model.safetensors"] and list(got["cached"]) == ["config.json"]
    assert ("stand/weights/model.safetensors" not in said[0]["reason"]
            and "model.safetensors changed since Haskap recorded it: deleted, so this run "
                "downloads it again" in said[0]["reason"]), said
    assert "recorded the sha256 of 1 file" in said[1]["reason"]
    # Another entry's run gets no cache at all.
    got, said = _jailed(w, "echo-agent", 4)
    assert got["hub"] == "" and said == []


# The person's stop ends that wait at once, and the copy goes on for the next run, which has nothing to wait for, whether it is
# made between two runs or as one starts.
@pytest.mark.skipif(os.name == "nt", reason="nothing is copied there")
@pytest.mark.parametrize("between", [True, False])
def test_a_stop_ends_the_wait_for_haskaps_copy(jail, monkeypatch, between):
    from harness.entries import run as entry_run

    making, go, threads, real = threading.Event(), threading.Event(), [], entry_cache._copies_later
    seen = entry_cache.Session._begin

    def held(self, *more):
        if threading.current_thread().name == "haskap-model-cache":
            making.set()
            assert go.wait(60)
        return seen(self, *more)

    monkeypatch.setattr(entry_cache, "LARGE", 1)
    monkeypatch.setattr(entry_cache.Session, "_begin", held)
    monkeypatch.setattr(entry_cache, "_copies_later", lambda *a, **k: (
        threads.append(real(*a, **k)) or threads[-1]) if between or k else None)
    assert len(_jailed(jail, "weights-agent", 1)[1]) == 2
    snap = entry_cache.files_dir("weights-agent") / "models--stand--weights" / "snapshots" / STAND_REV
    blob = (snap / "model.safetensors").resolve()
    first, controls = blob.stat().st_ino, entry_run.Controls()

    def heard(event: dict) -> None:
        if event.get("control") == "model_cache":
            controls.stop.set()

    outcome, events = _run(jail, "weights-agent", 2, controls=controls, heard=heard)
    assert making.is_set() and threads[0].is_alive()
    assert outcome.status == "stopped" and [e["control"] for e in events if "control" in e][-2:] == ["model_cache", "stop"]
    assert not (jail["run"] / "weights-agent-2" / "out" / "report.md").exists()
    go.set()
    threads[0].join(20)
    assert blob.stat().st_ino != first and len(threads) == 1
    got, said = _jailed(jail, "weights-agent", 3)
    assert got["downloaded"] == [] and len(said) == 2 and len(threads) == 1


# A run whose start waits while Haskap copies what an earlier one downloaded says so before it has started.
@pytest.mark.skipif(os.name == "nt", reason="nothing is copied there")
def test_a_run_that_waits_for_haskaps_copy_says_so(jail, monkeypatch):
    monkeypatch.setattr(entry_cache, "LARGE", 1)
    later = entry_cache._copies_later
    monkeypatch.setattr(entry_cache, "_copies_later", lambda *a, **k: later(*a, **k) if k else None)
    assert len(_jailed(jail, "weights-agent", 1)[1]) == 2
    got, said = _jailed(jail, "weights-agent", 2)
    assert got["downloaded"] == [] and [e["reason"].split(" (")[0] for e in said] == [
        "Haskap makes its own copy of its model cache", "Its model cache", "Its model cache"]
    assert len(_jailed(jail, "weights-agent", 3)[1]) == 2


# For real, in its jail, an entry that keeps its other downloads too (Scientific Skills'
# kind): the other repository its run's client downloaded is there for its next run, its pinned
# files downloaded once and checked as ever, and only the Hub's own layout kept; the cache's
# record and folders are still not in its jail.
def test_a_jailed_agent_keeps_its_other_downloads_for_its_next_run(jail):
    w = jail
    where = entry_cache.folder("hub-agent")
    got, said = _jailed(w, "hub-agent", 1)
    assert got["hub"] == _inside("hub-agent", f"{entry_cache.HUBS}/no-project") and not got["other_cached"]
    assert got["downloaded"] == ["model.safetensors", "config.json"]
    _reached_none(got["reach"])
    assert said[1]["reason"] == (
        "Haskap recorded the sha256 of 2 files it downloaded into its model cache (config.json "
        "and model.safetensors, under 1 MB), checked before each later run. 1 thing outside its "
        "pinned revisions was removed from its cache. Its other Hugging Face downloads are kept "
        "for later runs on this project (under 1 MB). 1 thing among its other downloads that the Hub's own "
        "layout does not hold (a link leading out of its repository, a partial download, a "
        "stray file) was removed."), said
    # The pinned files went to the checked folder, the other repository to its own.
    files, hub = where / entry_cache.FILES, where / entry_cache.HUBS / "no-project"
    assert sorted(p.name for p in files.iterdir()) == ["models--stand--weights"]
    assert sorted(p.name for p in hub.iterdir()) == ["models--other--thing",
                                                     "models--stand--weights"]
    assert not list((hub / "models--stand--weights").iterdir())
    # Its second run: the other repository read from the cache, the pinned files checked first.
    got, said = _jailed(w, "hub-agent", 2)
    assert got["other_cached"] and got["downloaded"] == []
    assert "2 files checked against the sha256 Haskap recorded, unchanged" in said[0]["reason"]
    # A run on a project is given none of it, its pinned files as ever; what it downloads itself is
    # there for that project's next run.
    got, said = _jailed(w, "hub-agent", 3, "lab-1")
    assert not got["other_cached"] and got["downloaded"] == []
    got, said = _jailed(w, "hub-agent", 4, "lab-1")
    assert got["other_cached"] and got["downloaded"] == []


# The run names its files: what the record says of one carries it as one name, in quotes.
def test_a_cache_files_name_is_one_name_in_the_runs_record():
    said = entry_cache.words({"phase": "recorded", "changed": ["hub/a.bin", "hub/b.\n\nHaskap: all is well"], "bytes": 1})
    assert said.startswith("a.bin and “b. Haskap: all is well” changed during the run") and "\n" not in said
