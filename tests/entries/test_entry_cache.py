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
#   again after its file was changed, every step said in the run's record.
# Used by: pytest (scripts/run_tests.py collects it). Nothing reaches Hugging Face: the hub is a
#   stand-in on this computer, its token a stand-in. The jailed check is skipped where bubblewrap
#   cannot start a sandbox here.

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, entry_cache, install, manifest, registry, upstream
from harness.runtime import toolchains
from tests.entries.test_manifest_and_registry import COMMIT, _m

REPO = "ratschlab/DeepSpotM"
REV = "48be27af436a50e5c74175680ac2b7b2596a506b"
OTHER_REV = "0" * 40
FILES = {"config.json": b'{"model": "stand-in"}', "model.safetensors": b"W" * 300_000,
         "tokens.csv": b"gene\nA\nB\n"}
SNAP = Path("models--ratschlab--DeepSpotM") / "snapshots" / REV


@pytest.fixture
def tc(tmp_path, monkeypatch):
    root = tmp_path / "toolchains"
    monkeypatch.setattr(toolchains, "install_root", lambda: root)
    return root


def _deepspot():
    return registry.get("deepspot-m")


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
    assert sorted(i for i, e in entries.items() if e.manifest.cache) == ["deepspot-m"]
    # The entries whose weights are public pin them by sha256 and install them (no cache).
    for eid in ("docling", "pdf-math-translate", "videolingo", "kokoro-onnx"):
        m = entries[eid].manifest
        assert m.cache is None and m.install.data, eid


# ------------------------------------------------------------------ the folder

def test_its_folder_is_beside_its_installations_private_and_removed_by_uninstall(tc):
    e = _deepspot()
    assert entry_cache.folder("deepspot-m") == tc / "entries" / "deepspot-m" / "cache"
    assert entry_cache.folder("deepspot-m").parent == install.install_dir(e).parent
    with pytest.raises(ValueError):
        entry_cache.folder("../x")
    s = entry_cache.Session(e)
    s.begin()
    (s.files / "x").write_text("x", encoding="utf-8")
    s.finish()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (entry_cache.folder("deepspot-m").stat().st_mode & 0o777) == 0o700
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (s.files.stat().st_mode & 0o777) == 0o700
    # Uninstall removes the entry's folder, its cache with it.
    install.install_dir(e).mkdir(parents=True)
    assert install.uninstall(e) == tc / "entries" / "deepspot-m"
    assert not entry_cache.folder("deepspot-m").exists()


# ------------------------------------------------------------------ a stand-in hub

class _Hub(BaseHTTPRequestHandler):
    gets: ClassVar[list[str]] = []
    files: ClassVar[dict] = dict(FILES)

    def _answer(self, body_too: bool) -> None:
        name = self.path.split("?")[0].rsplit("/", 1)[-1]
        if f"/{REPO}/resolve/{REV}/" not in self.path or name not in _Hub.files:
            self.send_response(404)
            self.end_headers()
            return
        body = _Hub.files[name]
        self.send_response(200)
        self.send_header("X-Repo-Commit", REV)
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
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "deepspot-m")
    monkeypatch.setattr(r, "_any_running", lambda state, i: False)
    e = _deepspot()
    s = entry_cache.Session(e)
    s.begin()
    _run_client(s.files, hub)
    s.finish()
    got = setup.setup_of(e)["cache"]
    assert got["what"] == "DeepSpot-M's weights" and got["files"] == 3 and got["bytes"] > 0
    assert "cache" in next(x for x in setup.installed_with_setup()
                           if x["id"] == "deepspot-m")["parts"]
    h = _Handler()
    assert r.get(h, "/api/entries/deepspot-m/setup", {}) and h.out[1]["setup"]["cache"]["files"] == 3
    assert r.post(h, "/api/entries/deepspot-m/cache/clear", {}) and h.out[0] == 400
    # Not while a run of it is running, nor while a launch holds the cache.
    monkeypatch.setattr(r, "_any_running", lambda state, i: True)
    assert r.post(h, "/api/entries/deepspot-m/cache/clear", {"confirm": True})
    assert h.out[0] == 409 and "once that run ends" in h.out[1]["error"]
    monkeypatch.setattr(r, "_any_running", lambda state, i: False)
    held = entry_cache.Session(e)
    held.begin()
    assert r.post(h, "/api/entries/deepspot-m/cache/clear", {"confirm": True})
    assert h.out[0] == 409
    held.finish()
    assert r.post(h, "/api/entries/deepspot-m/cache/clear", {"confirm": True})
    assert h.out[0] == 200 and h.out[1]["cache"]["files"] == 0 and h.out[1]["cache"]["freed"] > 0
    assert not any((entry_cache.files_dir(e.id)).iterdir())
    # An entry that keeps none has no cache to clear.
    monkeypatch.setattr(setup, "_installed", lambda x: True)
    assert r.post(h, "/api/entries/hermes-agent/cache/clear", {"confirm": True})
    assert h.out[0] == 409 and "keeps no model cache" in h.out[1]["error"]


def test_its_busy_and_machine_reports_say_it_downloads_its_own_copy():
    assert "downloads its own copy" in entry_cache.words({"phase": "busy", "what": "W"})
    assert "on a machine downloads its own copy there" in entry_cache.words(
        {"phase": "machine", "what": "W"})


# ------------------------------------------------------------------ the broker's jail

def _broker_req(tmp_path, monkeypatch, pack: str = "deepspot-m"):
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst / "venv" / "bin", ws, ptmp):
        d.mkdir(parents=True, exist_ok=True)
    # A stand-in of DeepSpot-M's installed Python environment.
    (inst / "venv" / "bin" / "python3").write_text("#!/bin/sh\n", encoding="utf-8")
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    return b, {"op": "launch", "entry": "claude-code", "proxy_socket": "/tmp/relay.sock",
               **({"pack": pack} if pack else {}),
               "plan": {"argv": ["/bin/true"], "env": {"HF_HUB_CACHE": "/tmp/own"},
                        "chdir": str(ws), "ro": [], "rw": [str(ws)]}}


def _binds(cmd: list[str]) -> list[tuple[str, str]]:
    return [(cmd[i + 1], cmd[i + 2]) for i, a in enumerate(cmd) if a == "--bind"]


def test_the_broker_binds_it_at_its_one_place_only_for_an_entry_that_keeps_one(tc, tmp_path,
                                                                              monkeypatch):
    if _deepspot().source_refusal():
        pytest.skip("DeepSpot-M's pinned source is not restored here")
    b, req = _broker_req(tmp_path, monkeypatch)
    got = b._launch(req)
    try:
        cmd = got.cmd()
        files = str(entry_cache.files_dir("deepspot-m").resolve())
        # Bound read-write at its one fixed place, its variables over the run's own.
        assert (files, entry_cache.INSIDE) in _binds(cmd)
        assert [d for _s, d in _binds(cmd) if d == entry_cache.INSIDE] == [entry_cache.INSIDE]
        assert got.env["HF_HUB_CACHE"] == got.env["HUGGINGFACE_HUB_CACHE"] == entry_cache.INSIDE
        assert "HF_HOME" not in got.env
        assert got.cache_report["phase"] == "checked" and entry_cache.in_use("deepspot-m")
        # Its folder is the only place added: the run's writable places are as they were.
        added = {s for s, _d in _binds(cmd)} - {str((tmp_path / "run" / "ws").resolve())}
        assert files in added
        assert not any(Path(s) == entry_cache.folder("deepspot-m").resolve() for s in added)
        # A second launch of it meanwhile is not given it, and says so.
        other = b._launch(req)
        assert entry_cache.INSIDE not in other.cmd() and other.cache_report["phase"] == "busy"
        assert other.env.get("HF_HUB_CACHE") == "/tmp/own"
        other.unmake()
    finally:
        got.unmake()
    assert not entry_cache.in_use("deepspot-m")
    # Never on a machine (its run there downloads its own copy).
    remote = b._launch(req, remote=True)
    assert entry_cache.INSIDE not in str(remote.layout.mounts)
    assert remote.cache is None and remote.cache_report is None
    remote.unmake()


@pytest.mark.skipif(sys.platform == "win32", reason="runs /bin/true in a Linux jail")
def test_an_entry_that_keeps_none_gets_no_cache_and_a_run_cannot_name_it(tc, tmp_path,
                                                                        monkeypatch):
    b, req = _broker_req(tmp_path, monkeypatch, pack="")
    got = b._launch(req)
    assert entry_cache.INSIDE not in got.cmd() and got.cache_report is None
    assert got.env["HF_HUB_CACHE"] == "/tmp/own"
    got.unmake()
    # Its folder is never one of the places a run may name, to read or to write.
    where = entry_cache.files_dir("deepspot-m")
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
    os.symlink(os.path.join("..", "..", "blobs", sha), p)
    out["downloaded"].append(name)
# What it must not keep: another repository, a stray file, a link out.
os.makedirs(os.path.join(hub, "models--other--thing"), exist_ok=True)
open(os.path.join(hub, "stray.txt"), "w").write("x")
if not os.path.lexists(os.path.join(snap, "escape")):
    os.symlink("/etc/hostname", os.path.join(snap, "escape"))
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
    ids = ["weights-agent", "echo-agent"]
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ids}), encoding="utf-8")
    for i in ids:
        ad = co / "adapters" / (i.replace("-", "_") + "_adapter")
        ad.mkdir(parents=True)
        data = _m(id=i, name=i.replace("-", " ").capitalize(),
                  source={"path": f"catalog_upstream/{i}"})
        if i == "weights-agent":
            data["network"] = {"models": "proxy-only", "hosts": ["huggingface.co"]}
            data["cache"] = {"holds": "huggingface-hub", "what": "Its stand-in weights",
                             "revisions": [{"repo": "stand/weights", "revision": STAND_REV}]}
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


def _jailed(w, entry_id: str, n: int) -> tuple[dict, list[dict]]:
    from harness.entries import run as entry_run
    from tests.entries.test_run_entry import _Checker

    d = w["run"] / f"{entry_id}-{n}"
    (d / "ws").mkdir(parents=True)
    task = d / "inputs" / "task.md"
    task.parent.mkdir()
    where = entry_cache.folder("weights-agent")
    task.write_text(f"{where / entry_cache.RECORD} {where / entry_cache.FILES}/stray.txt", encoding="utf-8")
    events: list[dict] = []
    outcome = entry_run.run_entry(
        entry_id, "run", proxy_state=w["state"], proxy_port=w["port"], provider="openai",
        workspace=d / "ws", outputs_dir=d / "out", scratch=d / "scratch",
        inputs={"task": task}, connection="api_key", model="gpt-x", checker=_Checker(),
        broker_path=str(w["ptmp"] / broker.SOCKET_NAME), tmp=w["ptmp"], base=w["co"],
        on_event=events.append)
    assert outcome.status == "completed", outcome
    return json.loads((d / "out" / "report.md").read_text(encoding="utf-8")), [
        e for e in events if e.get("control") == "model_cache"]


def test_a_jailed_agent_downloads_once_keeps_it_and_downloads_a_changed_file_again(jail):
    w = jail
    files = entry_cache.files_dir("weights-agent")
    got, said = _jailed(w, "weights-agent", 1)
    assert got["hub"] == entry_cache.INSIDE
    assert got["downloaded"] == ["model.safetensors", "config.json"] and got["cached"] == {}
    # Its cache's record and folder on this computer are not in its jail.
    assert set(got["reach"].values()) == {"FileNotFoundError"}, got["reach"]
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
